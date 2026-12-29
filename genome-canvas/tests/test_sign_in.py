import http.client
import importlib.util
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import server
from workspace_store import WorkspaceStore, manual_workspace_id

AUTH = Path(server.APP_DIR).parent / "auth" / "sessions.py"
# the texts name this server: not the machine the tests run on
os.environ["VIZHUB_SERVER_LABEL"] = "THOR"


@unittest.skipUnless(AUTH.is_file(), "needs ../auth (the Omics Canvas repository)")
class SignInTests(unittest.TestCase):
    """With Omics Canvas sign-in on, pages send people to sign in and the API and data answer 401."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        spec = importlib.util.spec_from_file_location("omics_canvas_sessions", str(AUTH))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.previous = (server.SIGN_IN, server.SIGN_IN_MODULE)
        server.SIGN_IN, server.SIGN_IN_MODULE = self.module.Gate(root / "auth", "genome-canvas"), self.module
        self.token = server.SIGN_IN.store.create_session("alice", "account", True)
        self.httpd = server.GenomeCanvasHTTPServer(("127.0.0.1", 0), server.GenomeCanvasHandler,
                                                   WorkspaceStore(root / "workspaces.sqlite3"), root)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        server.SIGN_IN, server.SIGN_IN_MODULE = self.previous
        self.temporary.cleanup()

    def request(self, path, headers=None, method="GET"):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        # through the gateway: X-Forwarded-For set
        connection.request(method, path, headers=dict({"X-Forwarded-For": "10.0.0.8", "X-Forwarded-Prefix": "/genome-canvas"},
                                                      **(headers or {})))
        response = connection.getresponse()
        response.read()
        connection.close()
        return response.status, response.getheader("Location")

    def test_pages_api_and_data(self):
        self.assertEqual(self.request("/?locus=chr1:1-100", {"Accept": "text/html"}),
                         (302, "/auth/login?next=%2Fgenome-canvas%2F%3Flocus%3Dchr1%3A1-100"))
        self.assertEqual(self.request("/api/workspaces")[0], 401)
        self.assertEqual(self.request("/data/root/x.bam", {"Range": "bytes=0-10"})[0], 401)
        self.assertEqual(self.request("/api/sessions", method="POST")[0], 401)
        self.assertEqual(self.request("/api/health")[0], 200)
        cookie = {"Cookie": "{}={}".format(self.module.COOKIE, self.token)}
        self.assertEqual(self.request("/api/workspaces", cookie)[0], 200)
        self.assertEqual(self.request("/", dict(cookie, Accept="text/html"))[0], 200)
        server.SIGN_IN.store.delete_session(self.token)
        server.SIGN_IN.cache.clear()
        self.assertEqual(self.request("/api/workspaces", cookie)[0], 401)

    def test_the_server_names_itself(self):
        folder = str(Path(self.temporary.name) / "auth")
        with mock.patch.dict(server.os.environ, {"OMICS_CANVAS_AUTH": folder}), mock.patch.object(server, "LOCAL_MODE", False):
            gate = server.load_sign_in()[0]
        self.assertEqual(gate.service, "genome-canvas")
        for by in (gate, self.module.Gate(folder, "hub"), self.module.Gate(folder, "great")):
            self.assertEqual(gate.identity(by.internal_headers("genome-canvas"), "127.0.0.1")["method"], "internal")
        self.assertIsNone(gate.identity(gate.internal_headers("hub"), "127.0.0.1"))

    def test_calls_from_this_machine_need_a_signature(self):
        def direct(method, path, headers=None):  # not through the gateway: no X-Forwarded-For
            connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
            connection.request(method, path, body="{}" if method == "POST" else None, headers=headers or {})
            response = connection.getresponse()
            response.read()
            connection.close()
            return response.status

        workspace = self.httpd.workspace_store.create("Lab", "alice")["id"]
        name = self.module.INTERNAL_HEADER
        signed = server.SIGN_IN.internal_headers("genome-canvas")
        for headers in ({}, {name: "garbage"}, {name: signed[name][:-1]}, {name: "\xe9" * 75}, {name: "1" * 60000},
                        server.SIGN_IN.internal_headers("hub"), server.SIGN_IN.internal_headers("great"),
                        dict(signed, **{"X-Forwarded-For": "10.0.0.8"})):
            for method, path in (("GET", "/api/workspaces"), ("GET", "/data/root/x.bam"), ("POST", "/api/profiles"),
                                 ("POST", "/api/workspaces/restore"), ("DELETE", "/api/workspaces/" + workspace)):
                with self.subTest(method=method, path=path, headers=str(headers)[:80]):
                    self.assertEqual(direct(method, path, headers), 401)
        self.assertIsNotNone(self.httpd.workspace_store.get_manual(workspace))
        self.assertEqual(direct("GET", "/api/health"), 200)
        self.assertEqual(direct("GET", "/api/workspaces", signed), 200)
        self.assertEqual(direct("DELETE", "/api/workspaces/" + workspace, signed), 200)

    def test_access_password_workspaces_last_one_browser_session(self):
        # THOR accounts keep their workspace for a year; people with an access password choose it on each visit
        password_id = server.SIGN_IN.store.add_password("visitor", "a long access password")
        guest = server.SIGN_IN.store.create_session("guest: visitor", "password", True, password_id=password_id)

        def create(token, name):
            connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
            connection.request("POST", "/api/workspaces", body=json.dumps({"name": name}), headers={
                "Content-Type": "application/json", "X-Forwarded-For": "10.0.0.8", "X-Forwarded-Prefix": "/genome-canvas",
                "Cookie": "{}={}".format(self.module.COOKIE, token)})
            response = connection.getresponse()
            response.read()
            connection.close()
            return response.status, response.getheader("Set-Cookie")

        status, cookie = create(self.token, "Alice lab")
        self.assertEqual(status, 201)
        self.assertIn("Max-Age=31536000", cookie)
        status, cookie = create(guest, "Visitor")
        self.assertEqual(status, 201)
        self.assertTrue(cookie.startswith("genome_canvas_workspace="))
        self.assertNotIn("Max-Age", cookie)


@unittest.skipUnless(AUTH.is_file(), "needs ../auth (the Omics Canvas repository)")
class RightsTests(unittest.TestCase):
    """What each kind of sign-in may delete, hide or replace: the shared access password nothing; workspaces only by an
    administrator, their creator or the Home's own account."""

    WHO = ("guest", "alice", "bob", "carol", "admin", "internal", "none")

    def setUp(self):
        SignInTests.setUp(self)
        self.root = Path(self.temporary.name)
        homes = self.root / "homes"
        for name in ("alice", "bob"):
            (homes / name).mkdir(parents=True)
        self.httpd.home_root = homes
        self.homes = {name: server.home_workspace_id(homes / name) for name in ("alice", "bob")}
        self.workspaces = self.httpd.workspace_store
        (self.root / "a.bed").write_text("chr1\t1\t2\n")
        self.patches = [mock.patch.object(server, "DATA_ROOTS", {"test": {"path": self.root, "label": "Test"}}),
                        mock.patch.object(server, "PROFILE_DIR", self.root / "profiles")]
        for patch in self.patches:
            patch.start()
        store = server.SIGN_IN.store
        store.update_settings({"admins": ["root"]})
        # the worst case: an access password whose name is an account's
        password_id = store.add_password("alice", "a long access password")
        self.tokens = {"alice": self.token, "bob": store.create_session("bob", "account", True),
                       "carol": store.create_session("carol", "account", True),
                       "admin": store.create_session("root", "account", True),
                       "guest": store.create_session("alice", "password", True, password_id=password_id)}

    def tearDown(self):
        for patch in self.patches:
            patch.stop()
        SignInTests.tearDown(self)

    def ask(self, who, method, path, body=None, workspace=None):
        headers = {"Content-Type": "application/json", "Cookie": "genome_canvas_workspace=" + (workspace or self.homes["alice"])}
        if who == "internal":  # the hub or GREAT
            headers.update(server.SIGN_IN.internal_headers("genome-canvas"))
        else:
            headers["X-Forwarded-For"] = "10.0.0.8"
        if who in self.tokens:
            headers["Cookie"] += "; {}={}".format(self.module.COOKIE, self.tokens[who])
        gate = None if who == "none" else server.SIGN_IN
        with mock.patch.object(server, "SIGN_IN", gate):
            connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
            connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            payload = json.loads(response.read())
            connection.close()
        return response.status, payload

    def check(self, who, allowed, answer, words="Sign in with your THOR account to "):
        self.assertEqual(answer[0], 200 if allowed else 403, (who, answer))
        if not allowed:
            self.assertIn(words, answer[1]["error"])

    def listed(self, who, key="workspaces"):
        return {item["id"]: item["mayManage"] for item in self.ask(who, "GET", "/api/workspaces")[1][key]}

    def test_deleting_a_manual_workspace(self):
        # made by: who may delete it
        cases = {"alice": {"alice", "admin", "internal", "none"}, "admin": {"admin", "internal", "none"},
                 "guest": {"admin", "internal", "none"}, "none": {"admin", "internal", "none"}}
        for maker, may in cases.items():
            for who in self.WHO:
                with self.subTest(maker=maker, who=who):
                    name = "{} {}".format(maker, who)
                    status, made = self.ask(maker, "POST", "/api/workspaces", {"name": name, "creator": "bob", "user": "bob"})
                    self.assertEqual(status, 201)
                    self.assertEqual(set(made["workspace"]), {"id", "name", "kind"})  # who made it is not shown
                    key = made["workspace"]["id"]
                    self.assertEqual(self.listed(who)[key], who in may)
                    self.check(who, who in may, self.ask(who, "DELETE", "/api/workspaces/" + key),
                               "THOR account to" if who == "guest" else "Only its creator or an administrator can delete")
                    self.assertEqual(self.workspaces.get_manual(key) is None, who in may)

    def test_a_refusal_names_this_server(self):
        key = self.ask("alice", "POST", "/api/workspaces", {"name": "Lab"})[1]["workspace"]["id"]
        with mock.patch.dict(os.environ, {"VIZHUB_SERVER_LABEL": "BORDEAUX"}):
            status, answer = self.ask("guest", "DELETE", "/api/workspaces/" + key)
        self.assertEqual(status, 403)
        self.assertIn("Sign in with your BORDEAUX account to ", answer["error"])
        self.assertNotIn("THOR", answer["error"])

    def test_made_again_keeps_its_creator(self):
        key = self.ask("alice", "POST", "/api/workspaces", {"name": "Lab"})[1]["workspace"]["id"]
        for _ in range(2):
            self.assertEqual(self.ask("admin", "DELETE", "/api/workspaces/" + key)[0], 200)
            self.assertEqual(self.ask("bob", "POST", "/api/workspaces", {"name": "LAB"})[1]["workspace"]["id"], key)
            self.assertEqual(self.ask("bob", "DELETE", "/api/workspaces/" + key)[0], 403)
        self.assertEqual(self.ask("alice", "DELETE", "/api/workspaces/" + key)[0], 200)
        # one that nobody was known to have made
        self.ask("guest", "POST", "/api/workspaces", {"name": "Guests"})
        key = manual_workspace_id("Guests")
        self.ask("admin", "DELETE", "/api/workspaces/" + key)
        self.ask("bob", "POST", "/api/workspaces", {"name": "Guests"})
        self.assertEqual(self.ask("bob", "DELETE", "/api/workspaces/" + key)[0], 403)

    def test_hiding_and_restoring_a_home_workspace(self):
        may = {"alice", "admin", "internal", "none"}
        home = self.homes["alice"]
        words = {"guest": "THOR account to"}
        for who in self.WHO:
            with self.subTest(who=who):
                self.assertEqual(self.listed(who)[home], who in may)
                self.check(who, who in may, self.ask(who, "DELETE", "/api/workspaces/" + home), words.get(who, "Only alice or an administrator"))
                self.assertEqual(bool(self.workspaces.hidden_homes()), who in may)
                if who not in may:
                    self.workspaces.hide_home(home, "alice")
                self.assertEqual(self.listed(who, "hiddenHomeWorkspaces"), {home: who in may})
                self.check(who, who in may, self.ask(who, "POST", "/api/workspaces/restore", {"id": home}), words.get(who, "Only alice or an administrator"))
                self.assertEqual(self.workspaces.hidden_homes() == [], who in may)
                if who not in may:
                    self.workspaces.restore_home(home)

    def test_favorites_tracksets_and_the_shared_list(self):
        members = [{"root": "test", "path": "a.bed"}]
        for who in self.WHO:
            with self.subTest(who=who):  # each their own, in alice's Home
                may = who != "guest"
                self.assertEqual(self.ask(who, "GET", "/api/workspaces")[1]["mayChange"], may)
                # Favorites: a new name is saved and shared by everyone, one that exists is replaced by THOR accounts
                status, made = self.ask(who, "POST", "/api/profiles", {"name": "View " + who, "state": {"locus": "chr1"}})
                self.assertEqual(status, 201)
                at = "/api/profiles/" + made["profile"]["id"]
                self.check(who, may, self.ask(who, "POST", "/api/profiles", {"name": "view " + who, "state": {"locus": "chr2"}}))
                self.assertEqual(self.ask(who, "GET", at)[1]["state"]["locus"], "chr2" if may else "chr1")
                self.assertEqual(self.ask(who, "POST", at + "/share", {"shared": True})[0], 200)
                self.check(who, may, self.ask(who, "POST", at + "/share", {"shared": False}))
                self.check(who, may, self.ask(who, "DELETE", at))
                # tracksets
                status, made = self.ask(who, "POST", "/api/tracksets", {"name": "Set", "members": members})
                self.assertEqual(status, 201)
                at = "/api/tracksets/" + made["trackset"]["id"]
                self.check(who, may, self.ask(who, "POST", at, {"name": "Changed", "members": members}))
                self.assertEqual(self.workspaces.get_trackset(at.split("/")[-1])["name"], "Changed" if may else "Set")
                self.check(who, may, self.ask(who, "DELETE", at))
                self.assertEqual(self.workspaces.get_trackset(at.split("/")[-1]) is None, may)
                # the shared track list
                self.assertEqual(self.ask(who, "GET", "/api/track?root=test&path=a.bed")[0], 200)
                self.check(who, may, self.ask(who, "POST", "/api/shared-tracks/hide", {"root": "test", "path": "a.bed"}))
                self.assertEqual(len(self.workspaces.list_shared_tracks()), 0 if may else 1)
                self.workspaces.delete_shared_tracks([("test", "a.bed")])

    def content(self):
        """(made by, workspace, the THOR accounts it is, what a refusal names): "none" makes something without a recorded
        account, as before 2026-12-22."""
        lab = self.ask("alice", "POST", "/api/workspaces", {"name": "Lab"})[1]["workspace"]["id"]
        old = self.ask("none", "POST", "/api/workspaces", {"name": "Old"})[1]["workspace"]["id"]
        home = self.homes["alice"]
        return [("bob", home, {"alice", "bob"}, "Only bob, alice or an administrator can "),
                ("none", home, {"alice"}, "Only alice or an administrator can "),
                ("guest", home, {"alice"}, "Only alice or an administrator can "),
                ("bob", lab, {"alice", "bob"}, "Only bob, the creator of workspace Lab or an administrator can "),
                ("none", lab, {"alice"}, "Only the creator of workspace Lab or an administrator can "),
                ("bob", old, {"bob"}, "Only bob or an administrator can "), ("none", old, set(), "Only an administrator can ")]

    def test_a_favorite_is_its_makers_or_its_workspaces(self):
        for maker, workspace, own, words in self.content():
            for who in self.WHO:
                with self.subTest(maker=maker, workspace=workspace, who=who):
                    def ask(person, method, path, body=None):
                        return self.ask(person, method, path, body, workspace)

                    may = who in own or who in ("admin", "internal", "none")
                    refusal = "Sign in with your THOR account to " if who == "guest" else words
                    save = {"name": "View", "state": {"locus": "chr1"}, "account": "carol", "owner": "carol"}
                    status, made = ask(maker, "POST", "/api/profiles", save)
                    self.assertEqual(status, 201)
                    at = "/api/profiles/" + made["profile"]["id"]
                    listed = ask(who, "GET", "/api/profiles")[1]["profiles"][0]
                    self.assertEqual((listed["mayChange"], "account" in listed), (may, False))
                    self.check(who, may, ask(who, "POST", "/api/profiles", dict(save, state={"locus": "chr2"})), refusal)
                    record = ask(who, "GET", at)[1]
                    self.assertEqual((record["state"]["locus"], "account" in record), ("chr2" if may else "chr1", False))
                    self.assertEqual(ask(who, "POST", "/api/profiles", dict(save, name="Another " + who))[0], 201)  # another name
                    ask("admin", "DELETE", "/api/profiles/" + server.profile_id_for_name("Another " + who))
                    self.assertEqual(ask(who, "POST", at + "/share", {"shared": True})[0], 200)
                    shared = self.ask("carol", "GET", "/api/profiles", None, self.homes["bob"])[1]["shared"][0]
                    self.assertNotIn("account", shared)
                    self.assertNotIn("account", self.ask("carol", "GET", "/api/shared-profiles/{ownerKey}/{id}".format(**shared), None, self.homes["bob"])[1])
                    self.check(who, may, ask(who, "POST", at + "/share", {"shared": False}), refusal)
                    self.check(who, may, ask(who, "DELETE", at), refusal)  # replaced by others who may: still its maker's
                    if not may:
                        self.assertEqual(ask("admin", "DELETE", at)[0], 200)

    def test_tracksets_and_shared_tracks_are_their_makers_or_their_workspaces(self):
        members = [{"root": "test", "path": "a.bed"}]
        for maker, workspace, own, words in self.content():
            for who in self.WHO:
                with self.subTest(maker=maker, workspace=workspace, who=who):
                    def ask(person, method, path, body=None):
                        return self.ask(person, method, path, body, workspace)

                    may = who in own or who in ("admin", "internal", "none")
                    refusal = "Sign in with your THOR account to " if who == "guest" else words
                    status, made = ask(maker, "POST", "/api/tracksets", {"name": "Set", "members": members, "account": "carol"})
                    self.assertEqual((status, "account" in made["trackset"]), (201, False))
                    listed = ask(who, "GET", "/api/tracksets")[1]["tracksets"][0]
                    self.assertEqual((listed["mine"], listed["mayChange"], "account" in listed), (True, may, False))
                    self.assertFalse(self.ask(who, "GET", "/api/tracksets", None, self.homes["bob"])[1]["tracksets"][0]["mayChange"])
                    at = "/api/tracksets/" + made["trackset"]["id"]
                    self.check(who, may, ask(who, "POST", at, {"name": "Changed", "members": members}), refusal)
                    self.check(who, may, ask(who, "DELETE", at), refusal)
                    self.assertEqual(self.workspaces.get_trackset(at.split("/")[-1]) is None, may)
                    self.workspaces.connect().execute("DELETE FROM tracksets").connection.commit()
                    self.assertEqual(ask(maker, "GET", "/api/track?root=test&path=a.bed&account=carol")[0], 200)
                    ask("carol", "GET", "/api/track?root=test&path=a.bed")  # loading it again makes it nobody else's
                    listed = ask(who, "GET", "/api/shared-tracks")[1]["tracks"][0]
                    self.assertEqual((listed["removable"], "account" in listed), (may, False))
                    self.check(who, may, ask(who, "POST", "/api/shared-tracks/hide", {"root": "test", "path": "a.bed"}), refusal)
                    self.assertEqual(self.workspaces.list_shared_tracks() == [], may)
                    self.workspaces.delete_shared_tracks([("test", "a.bed")])

    def test_a_shared_track_of_no_workspace(self):
        # from a view saved before the list existed: anyone could take it off, now administrators
        for who in self.WHO:
            with self.subTest(who=who):
                may = who in ("admin", "internal", "none")
                self.workspaces.seed_shared_track("test", "a.bed", "a.bed", "bed", "track", 9, 1, "hg38", None, "2026-01-01")
                self.assertEqual(self.ask(who, "GET", "/api/shared-tracks?refresh=1")[1]["tracks"][0]["removable"], may)
                self.check(who, may, self.ask(who, "POST", "/api/shared-tracks/hide", {"root": "test", "path": "a.bed"}),
                           "Sign in with your THOR account to " if who == "guest" else "Only an administrator can ")
                self.workspaces.delete_shared_tracks([("test", "a.bed")])

    def test_only_the_other_servers_are_told_who_created_a_workspace(self):
        key = self.ask("alice", "POST", "/api/workspaces", {"name": "Lab"})[1]["workspace"]["id"]
        for who in self.WHO:
            listed = next(item for item in self.ask(who, "GET", "/api/workspaces")[1]["workspaces"] if item["id"] == key)
            self.assertEqual(listed.get("creator", "not told"), "alice" if who == "internal" else "not told", who)


class WorkspaceColumnTests(unittest.TestCase):
    def test_a_database_from_before_creators_were_recorded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "workspaces.sqlite3"
            old = sqlite3.connect(str(path))  # the running server of before, still connected
            old.execute("PRAGMA journal_mode = WAL")
            old.execute("CREATE TABLE workspaces (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,"
                        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
            insert = "INSERT INTO workspaces(id, name, created_at, updated_at) VALUES (?, ?, 'then', 'then')"
            old.execute(insert, (manual_workspace_id("Old"), "Old"))
            old.execute("CREATE TABLE tracksets (id TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', mode TEXT NOT NULL,"
                        " genome TEXT NOT NULL DEFAULT '', members TEXT NOT NULL, workspace_id TEXT, workspace_name TEXT,"
                        " created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
            old.execute("CREATE TABLE shared_tracks (root_id TEXT NOT NULL, path TEXT NOT NULL, name TEXT NOT NULL, format TEXT NOT NULL,"
                        " kind TEXT NOT NULL, size INTEGER, mtime INTEGER, genomes TEXT NOT NULL DEFAULT '[]', workspace_id TEXT,"
                        " workspace_name TEXT, users TEXT NOT NULL DEFAULT '[]', loads INTEGER NOT NULL DEFAULT 0,"
                        " hidden INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, loaded_at TEXT NOT NULL, updated_at TEXT NOT NULL,"
                        " PRIMARY KEY (root_id, path))")
            add_set = "INSERT INTO tracksets(id, name, mode, members, created_at, updated_at) VALUES (?, 'Set', 'separate', '[]', 'then', 'then')"
            add_track = ("INSERT INTO shared_tracks(root_id, path, name, format, kind, created_at, loaded_at, updated_at)"
                         " VALUES ('r', ?, 'n', 'bed', 'track', 'then', 'then', 'then')")
            old.execute(add_set, ("a",))
            old.execute(add_track, ("a",))
            old.commit()
            for _ in range(2):  # opened again: nothing to add
                store = WorkspaceStore(path)
            self.assertEqual(store.list_manual()[0]["creator"], None)
            self.assertEqual(store.create("New", "alice")["creator"], "alice")
            workspace = {"id": manual_workspace_id("New"), "name": "New"}
            values = {"name": "S", "description": "", "mode": "separate", "genome": "", "members": []}
            store.save_trackset("b", values, workspace, "alice")
            store.record_shared_track("r", "b", "n", "bed", "track", 1, 1, "", workspace, "alice")
            old.execute(insert, (manual_workspace_id("Older"), "Older"))  # the old server goes on reading and writing
            old.execute(add_set, ("c",))
            old.execute(add_track, ("c",))
            old.execute("UPDATE tracksets SET name = 'T' WHERE id = 'b'")
            old.commit()
            self.assertEqual([row[1] for row in old.execute("SELECT id, name, created_at FROM workspaces ORDER BY name")], ["New", "Old", "Older"])
            old.close()
            store.invalidate_catalog()
            self.assertEqual([item["creator"] for item in store.list_manual()], ["alice", None, None])
            makers = {"a": None, "b": "alice", "c": None}
            self.assertEqual({item["id"]: item["account"] for item in store.list_tracksets()}, makers)
            self.assertEqual({item["path"]: item["account"] for item in store.list_shared_tracks()}, makers)


if __name__ == "__main__":
    unittest.main()
