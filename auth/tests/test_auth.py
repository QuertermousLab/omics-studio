import base64
import contextlib
import hashlib
import hmac
import http.client
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

# the texts name this server: not the machine the tests run on
os.environ["VIZHUB_SERVER_LABEL"] = "THOR"

import rsa  # noqa: E402
import server  # noqa: E402
import sessions  # noqa: E402
import verify  # noqa: E402

APP = Path(__file__).resolve().parent.parent
KEY = rsa.KeyPair(1024)  # smaller and faster for tests; the server uses 2048


class RSATests(unittest.TestCase):
    def test_round_trip_and_tampering(self):
        cipher = KEY.encrypt("{\"p\": \"pässwörd\"}".encode("utf-8"))
        self.assertEqual(KEY.decrypt(cipher).decode("utf-8"), "{\"p\": \"pässwörd\"}")
        with self.assertRaises(ValueError):
            KEY.decrypt(cipher[:-1])
        with self.assertRaises(ValueError):
            KEY.decrypt(bytes(len(cipher)))

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_pages_javascript_encrypts_for_the_server(self):
        script = ("import('{}').then(({{ encrypt }}) => process.stdout.write(encrypt(process.argv[1], JSON.parse(process.argv[2]))))"
                  .format((APP / "web" / "login.mjs").as_uri()))
        # login.mjs touches the page at import time: give it a minimal document
        shim = ("globalThis.document = {querySelector: () => ({addEventListener() {}, hidden: false, focus() {}, value: '', "
                "setAttribute() {}, required: false}), querySelectorAll: () => []}; globalThis.localStorage = {getItem: () => null};"
                "globalThis.location = {search: ''};")
        message = "{\"u\": \"alice\", \"p\": \"päss wörd ✓\", \"nonce\": \"n1\"}"
        result = subprocess.run(["node", "--input-type=module", "-e", shim + script, message, json.dumps(KEY.public())],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(KEY.decrypt(base64.b64decode(result.stdout)).decode("utf-8"), message)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_pages_next_follows_the_servers_rule(self):
        cases = ["/genome-canvas/?locus=chr1", "/\u00fc/", "//evil.example", "/\t/evil.example", "/\\evil.example",
                 "/x\r\nSet-Cookie: a=b", "/x\u007f", "https://evil.example", "/auth/login", " /great/ ", ""]
        script = ("import('{}').then(({{ safeNext }}) => process.stdout.write(JSON.stringify(JSON.parse(process.argv[1])"
                  ".map(safeNext))))".format((APP / "web" / "login.mjs").as_uri()))
        shim = ("globalThis.document = {querySelector: () => ({addEventListener() {}, hidden: false, focus() {}, value: '', "
                "setAttribute() {}, required: false}), querySelectorAll: () => []}; globalThis.localStorage = {getItem: () => null};"
                "globalThis.location = {search: ''};")
        result = subprocess.run(["node", "--input-type=module", "-e", shim + script, json.dumps(cases)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [server.safe_next(c) for c in cases])
        self.assertEqual(json.loads(result.stdout)[:4], ["/genome-canvas/?locus=chr1", "/\u00fc/", "/", "/"])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = sessions.Store(self.temporary.name)
        self.store.update_settings({"admins": ["alice"]})

    def tearDown(self):
        self.temporary.cleanup()

    def test_sessions_remembered_or_idle(self):
        kept = self.store.create_session("alice", "account", True)
        brief = self.store.create_session("bob", "account", False)
        self.assertTrue(self.store.session(kept)["admin"])
        self.assertFalse(self.store.session(brief)["admin"])
        with self.store.connect() as db:  # 13 hours idle: the brief one has ended, the remembered one has not
            db.execute("UPDATE sessions SET last_seen = last_seen - 13 * 3600")
        self.assertIsNone(self.store.session(brief))
        self.assertIsNotNone(self.store.session(kept))
        with self.store.connect() as db:
            db.execute("UPDATE sessions SET last_seen = last_seen - 366 * 86400")
        self.assertIsNone(self.store.session(kept))
        self.assertIsNone(self.store.session("x" * 40))

    def test_access_passwords_end_their_sessions(self):
        password_id = self.store.add_password("visitor", "correct horse", time.time() + 86400)
        with self.assertRaises(ValueError):
            self.store.add_password("again", "correct horse")
        with self.assertRaises(ValueError):
            self.store.add_password("short", "1234567")
        self.assertIsNone(self.store.match_password("wrong horse"))
        match = self.store.match_password("correct horse")
        token = self.store.create_session("guest: visitor", "password", True, password_id=match["id"])
        self.assertFalse(self.store.session(token)["admin"])
        self.store.update_password(password_id, disabled=True)
        self.assertIsNone(self.store.session(token))
        self.assertIsNone(self.store.match_password("correct horse"))
        self.store.update_password(password_id, disabled=False, expires=time.time() - 1)
        self.assertIsNone(self.store.match_password("correct horse"))
        self.assertEqual(self.store.passwords()[0]["state"], "expired")
        self.assertEqual(self.store.delete_password(password_id), 1)

    def test_lockout(self):
        for _ in range(5):
            self.store.log("10.0.0.5", "alice", "account", False)
        self.assertGreater(self.store.locked("10.0.0.5"), 0)
        self.assertGreater(self.store.locked("10.0.0.9", "alice"), 0)  # the account too, from anywhere
        self.assertEqual(self.store.locked("10.0.0.9", "bob"), 0)
        self.store.log("10.0.0.5", "alice", "account", True)  # a success resets the count
        self.assertEqual(self.store.locked("10.0.0.5", "alice"), 0)

    def test_settings_are_checked(self):
        with self.assertRaises(ValueError):
            self.store.update_settings({"rememberDays": 0})
        with self.assertRaises(ValueError):
            self.store.update_settings({"admins": ["Not An Account!"]})
        self.assertEqual(self.store.update_settings({"lockoutAttempts": 3})["lockoutAttempts"], 3)

    def test_gate(self):
        gate = sessions.Gate(self.temporary.name, "hub")
        token = self.store.create_session("alice", "account", True)
        cookie = {"Cookie": "other=1; {}={}".format(sessions.COOKIE, token), "X-Forwarded-For": "10.0.0.1"}
        self.assertEqual(gate.identity(cookie, "127.0.0.1")["user"], "alice")
        self.assertIsNone(gate.identity({"X-Forwarded-For": "10.0.0.1"}, "127.0.0.1"))  # through the gateway
        self.assertEqual(gate.identity(gate.internal_headers("hub"), "127.0.0.1")["method"], "internal")  # a backend calling another
        self.assertIsNone(gate.identity({}, "127.0.0.1"))  # anyone else on this machine
        self.assertIsNone(gate.identity({}, "10.0.0.7"))
        self.assertEqual(sessions.login_location("/genome-canvas/?locus=chr1:1-2"),
                         "/auth/login?next=%2Fgenome-canvas%2F%3Flocus%3Dchr1%3A1-2")


class InternalCallTests(unittest.TestCase):
    """The calls the backends make to each other: signed with a key only the site's account can read."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.log = io.StringIO()  # what the service's log says
        redirect = contextlib.redirect_stderr(self.log)
        redirect.__enter__()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(redirect.__exit__, None, None, None)
        self.gate = sessions.Gate(self.folder, "hub")
        self.key = self.folder / "internal.key"

    def header(self, seconds=0):
        """The header as it was made `seconds` from now."""
        now = time.time()
        with mock.patch.object(sessions.time, "time", lambda: now + seconds):
            return self.gate.internal_headers("hub")[sessions.INTERNAL_HEADER]

    def method(self, value=None, address="127.0.0.1", gate=None, **more):
        headers = dict({} if value is None else {sessions.INTERNAL_HEADER: value}, **more)
        return ((gate or self.gate).identity(headers, address) or {}).get("method")

    def test_only_a_signature_proves_it(self):
        self.assertIsNone(self.method())  # from this machine, but unsigned
        value = self.header()
        self.assertRegex(value, r"^[0-9]{10}\.[0-9a-f]{64}$")
        self.assertEqual(self.method(value), "internal")
        self.assertEqual(self.method(value, "127.8.9.10"), "internal")
        self.assertEqual(self.method(value, "::1"), "internal")
        self.assertEqual(self.method(value, gate=sessions.Gate(self.folder, "hub")), "internal")  # another process's Gate
        with tempfile.TemporaryDirectory() as other:
            self.assertIsNone(self.method(value, gate=sessions.Gate(other, "hub")))  # another site's key
        self.assertNotIn(self.key.read_bytes().hex(), value)

    def test_a_signature_is_for_one_service(self):
        gates = {name: sessions.Gate(self.folder, name) for name in sessions.INTERNAL_SERVICES}
        nameless = sessions.Gate(self.folder)
        cookie = "{}={}".format(sessions.COOKIE, nameless.store.create_session("alice", "account", True))
        for signer in list(gates.values()) + [nameless]:  # whoever signs, also a nameless one
            for target in gates:
                value = signer.internal_headers(target)[sessions.INTERNAL_HEADER]
                for name, gate in gates.items():
                    self.assertEqual(self.method(value, gate=gate), "internal" if name == target else None, (target, name))
                self.assertIsNone(self.method(value, gate=nameless))
                self.assertEqual(self.method(value, gate=nameless, Cookie=cookie), "account")
        stamp = str(int(time.time()))  # the time alone, as the first version signed it, or no name
        key = self.key.read_bytes()
        for message in ("omics-studio internal call v1\n" + stamp, "omics-studio internal call v2\n\n" + stamp,
                        "omics-studio internal call v2\nNone\n" + stamp, stamp):
            value = "{}.{}".format(stamp, hmac.new(key, message.encode(), hashlib.sha256).hexdigest())
            for gate in list(gates.values()) + [nameless]:
                self.assertIsNone(self.method(value, gate=gate))
        self.key.chmod(0o644)  # a wrong name is an error even when nothing could be signed
        for name in ("workbench", "Hub", "", None, "hub\n"):
            with self.assertRaises(ValueError):
                nameless.internal_headers(name)
            if name is not None:
                with self.assertRaises(ValueError):
                    sessions.Gate(self.folder, name)
        with self.assertRaises(TypeError):
            nameless.internal_headers()

    def test_not_through_the_gateway_nor_from_elsewhere(self):
        value = self.header()
        for forwarded in ("10.0.0.8", "127.0.0.1", ""):
            self.assertIsNone(self.method(value, **{"X-Forwarded-For": forwarded}))
        for address in ("10.0.0.7", "192.168.1.1", "2001:db8::1", "", "localhost", None):
            self.assertIsNone(self.method(value, address))

    def test_times_and_forgeries(self):
        for seconds in (-55, 55):
            self.assertEqual(self.method(self.header(seconds)), "internal")
        for seconds in (-65, 65, -86400, 86400):
            self.assertIsNone(self.method(self.header(seconds)), seconds)
        stamp, digest = self.header().split(".")
        flipped = ("0" if digest[0] != "0" else "1") + digest[1:]
        later = str(int(stamp) + 1)
        for value in ("{}.{}".format(stamp, flipped), "{}.{}".format(later, digest), "0{}.{}".format(stamp, digest),
                      "{}.{}".format(stamp, digest.upper()), "{}.{}".format(stamp, digest[:-1]), "{}.{}0".format(stamp, digest),
                      " {}.{}".format(stamp, digest), "{}.{}\n".format(stamp, digest), "-{}.{}".format(stamp, digest),
                      "{}.{}".format(stamp, "0" * 64), stamp, digest, stamp + ".", "." + digest, "", ".", "x", "None", "nan." + digest,
                      "1e9." + digest, "\u0661" * 10 + "." + digest, stamp + "." + "\u0660" * 64, stamp + ".\xe9" + digest[1:],
                      "\udcff" + digest, "\x00", "9" * 13 + "." + digest, "9" * 100000 + "." + digest, stamp + "." + "a" * 1000000,
                      b"bytes", 5):
            self.assertIsNone(self.method(value), repr(value)[:90])

    def test_a_bad_signature_leaves_the_cookie_to_decide(self):
        cookie = "{}={}".format(sessions.COOKIE, self.gate.store.create_session("alice", "account", True))
        for value in (None, "garbage", self.header(-3600)):
            self.assertEqual(self.method(value, Cookie=cookie), "account")

    def test_the_key_is_private_whatever_the_umask(self):
        self.key.unlink()
        for mask in (0, 0o777):
            before = os.umask(mask)
            try:
                self.gate.key.create()
            finally:
                os.umask(before)
            self.assertEqual(stat.S_IMODE(self.key.stat().st_mode), 0o600)
            self.assertEqual(self.key.stat().st_size, 32)
            self.key.unlink()

    def test_one_key_for_services_that_start_together(self):
        self.key.unlink()
        script = ("import sys, time, sessions; print('ready', flush=True); sys.stdin.readline(); "
                  "gate = sessions.Gate(sys.argv[1]); print(gate.key.read().hex())")
        services = [subprocess.Popen([sys.executable, "-B", "-c", script, str(self.folder)], cwd=str(APP), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, universal_newlines=True) for _ in range(8)]
        for service in services:
            self.assertEqual(service.stdout.readline(), "ready\n")
        for service in services:
            service.stdin.write("\n")
            service.stdin.flush()
        keys = {service.communicate(timeout=60)[0].strip() for service in services}
        self.assertEqual(keys, {self.key.read_bytes().hex()})
        # each of these finds no key and makes one: the first to name it wins
        self.key.unlink()
        gates, found, barrier = [sessions.InternalKey(self.folder) for _ in range(8)], [], threading.Barrier(8)

        def start(key):
            barrier.wait()
            key.create()
            found.append(key.read())

        with mock.patch.object(sessions.os.path, "lexists", lambda path: False):
            threads = [threading.Thread(target=start, args=(key,)) for key in gates]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((len(found), set(found)), (8, {self.key.read_bytes()}))
        self.assertEqual(sorted(p.name for p in self.folder.iterdir() if "internal" in p.name), ["internal.key"])

    def test_a_key_others_could_know_is_refused(self):
        value, good = self.header(), self.key.read_bytes()
        cookie = "{}={}".format(sessions.COOKIE, self.gate.store.create_session("alice", "account", True))

        def refused(words):
            gate = sessions.Gate(self.folder, "hub")  # a restart does not fail, and does not replace it
            for g in (self.gate, gate):
                self.assertIsNone(self.method(value, gate=g))
                self.assertEqual(g.internal_headers("genome-canvas"), {})
                self.assertEqual(self.method(value, gate=g, Cookie=cookie), "account")  # people still sign in
            self.assertIn(words, self.log.getvalue())
            self.assertIn(str(self.key), self.log.getvalue())
            self.assertNotIn(good.hex(), self.log.getvalue())

        for mode in (0o640, 0o604, 0o620, 0o602, 0o610, 0o666):
            self.key.chmod(mode)
            refused("open to other accounts (mode {:o})".format(mode))
        self.key.chmod(0o600)
        self.assertEqual(self.method(value), "internal")  # repaired: no restart needed
        with mock.patch.object(sessions.os, "geteuid", lambda: os.getuid() + 1):
            refused("belongs to another account")
        for short in (b"", good[:31]):
            self.key.write_bytes(short)
            refused("too short")
        self.key.unlink()
        self.key.symlink_to(self.folder / "elsewhere")
        (self.folder / "elsewhere").write_bytes(good)
        (self.folder / "elsewhere").chmod(0o600)
        refused("could not be read")
        self.key.unlink()
        self.key.mkdir(mode=0o700)
        refused("not a regular file")
        lines = self.log.getvalue().count("\n")
        for _ in range(20):
            self.method(value)
        self.assertEqual(self.log.getvalue().count("\n"), lines)  # said once, not for every request

    def test_a_folder_that_takes_no_key(self):
        self.key.unlink()
        with mock.patch.object(sessions.tempfile, "mkstemp", side_effect=PermissionError(13, "Permission denied")):
            gate = sessions.Gate(self.folder, "hub")
            self.assertEqual(gate.internal_headers("hub"), {})
        self.assertIn("could not be made (Permission denied)", self.log.getvalue())
        self.assertIn(sessions.INTERNAL_HEADER, gate.internal_headers("hub"))  # made as soon as it can be

    def test_the_command_line_prints_a_header_never_the_key(self):
        run = lambda *arguments: subprocess.run([sys.executable, "-B", str(APP / "sessions.py")] + list(arguments),
                                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
        done = run("internal-header", "hub", str(self.folder))
        self.assertEqual((done.returncode, done.stderr, done.stdout.count("\n")), (0, "", 1))
        name, value = done.stdout.rstrip("\n").split(": ")
        self.assertEqual((name, self.method(value)), ("X-Omics-Internal", "internal"))
        self.assertNotIn(self.key.read_bytes().hex(), done.stdout)
        self.key.chmod(0o644)
        done = run("internal-header", "hub", str(self.folder))
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("open to other accounts", done.stderr)
        with tempfile.TemporaryDirectory() as empty:  # only the services make a key
            self.assertEqual(run("internal-header", "hub", empty).returncode, 1)
            self.assertEqual(os.listdir(empty), [])
        for arguments in ((), ("internal-header",), ("internal-header", str(self.folder)), ("internal-header", "workbench"),
                          ("internal-header", "HUB", str(self.folder)), ("header", "hub"), ("internal-header", "hub", "a", "b")):
            done = run(*arguments)
            self.assertEqual((done.returncode, done.stdout), (2, ""), arguments)
            self.assertIn("internal-header hub|genome-canvas|great|alphagenome", done.stderr)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        store = sessions.Store(self.temporary.name)
        store.update_settings({"admins": ["alice"]})
        self.previous = (verify.check_password, verify.account_allowed, rsa.KeyPair)
        verify.check_password = lambda user, password, state_dir, how=None: (user, password) in (("alice", "a-secret"), ("bob", "b-secret"))
        verify.account_allowed = lambda user, settings: None if user in ("alice", "bob") else "no such account"
        rsa.KeyPair = lambda: KEY
        (Path(self.temporary.name) / "home" / "alice").mkdir(parents=True)  # bob has no Home folder
        self.httpd = server.AuthServer(("127.0.0.1", 0), store, home_root=str(Path(self.temporary.name) / "home"))
        self.httpd.verifier = lambda: "pam"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        verify.check_password, verify.account_allowed, rsa.KeyPair = self.previous
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=30)
        connection.request(method, path, body=json.dumps(body) if isinstance(body, dict) else body,
                           headers=dict({"Content-Type": "application/json"}, **(headers or {})))
        response = connection.getresponse()
        data = response.read().decode("utf-8")
        connection.close()
        try:
            payload = json.loads(data)
        except ValueError:
            payload = data
        return response.status, response.getheader("Set-Cookie") or "", payload, response

    def sign_in(self, user, password, mode="account", remember=True, next_path="/"):
        _, _, key, _ = self.request("GET", "/auth/api/key")
        cipher = base64.b64encode(KEY.encrypt(json.dumps({"u": user, "p": password, "nonce": key["nonce"]}).encode())).decode()
        return self.request("POST", "/auth/api/login", {"mode": mode, "cipher": cipher, "remember": remember, "next": next_path},
                            {"X-Forwarded-For": "10.1.1.1"})

    def test_sign_in_with_an_account(self):
        status, cookie, payload, _ = self.sign_in("alice", "a-secret", next_path="/genome-canvas/?locus=x")
        self.assertEqual((status, payload["next"]), (200, "/genome-canvas/?locus=x"))
        self.assertIn("Max-Age=31536000", cookie)
        self.assertIn("HttpOnly", cookie)
        jar = {"Cookie": cookie.split(";")[0]}
        status, _, me, _ = self.request("GET", "/auth/api/me", headers=jar)
        self.assertEqual((status, me["user"], me["admin"]), (200, "alice", True))
        status, cookie, _, _ = self.sign_in("bob", "b-secret", remember=False, next_path="//evil.example/")
        self.assertNotIn("Max-Age", cookie.split(", genome_canvas_workspace=")[0])
        status, _, _, _ = self.request("GET", "/admin/api/overview", headers={"Cookie": cookie.split(";")[0]})
        self.assertEqual(status, 403)  # bob is not an administrator
        status, _, _, _ = self.request("POST", "/auth/api/logout", headers=jar)
        self.assertEqual(self.request("GET", "/auth/api/me", headers=jar)[0], 401)

    def test_admin_logs(self):
        import logs
        self.httpd.logs = logs.Logs(self.httpd.store, self.temporary.name)  # an empty layout, never this checkout's logs
        _, cookie, _, _ = self.sign_in("alice", "a-secret")
        jar = {"Cookie": cookie.split(";")[0]}
        status, _, payload, _ = self.request("GET", "/admin/api/logs", headers=jar)
        self.assertEqual(status, 200)
        signin = {i["id"]: i for i in payload["logs"]}["signin"]
        self.assertEqual(signin["entries"], 1)  # alice's sign-in
        status, _, payload, _ = self.request("POST", "/admin/api/logs/signin/clear", {}, jar)
        self.assertEqual((status, payload["removed"]), (200, 1))
        self.assertEqual(self.request("POST", "/admin/api/logs/nothing/clear", {}, jar)[0], 400)
        _, bob, _, _ = self.sign_in("bob", "b-secret")
        self.assertEqual(self.request("GET", "/admin/api/logs", headers={"Cookie": bob.split(";")[0]})[0], 403)

    def test_workspace_at_sign_in(self):
        # a THOR account opens in its Home workspace (Genome Canvas's id); access passwords and sign-outs choose again
        cookies = lambda response: response.msg.get_all("Set-Cookie")
        home = Path(self.temporary.name) / "home" / "alice"
        _, _, _, response = self.sign_in("alice", "a-secret")
        workspace = [c for c in cookies(response) if c.startswith("genome_canvas_workspace=")]
        self.assertEqual(workspace, ["genome_canvas_workspace={}; Path=/genome-canvas/; HttpOnly; SameSite=Lax; Max-Age=31536000"
                                     .format(server.home_workspace_id(home))])
        self.assertEqual(server.home_workspace_id("/home/quanyiz"), "home-e65e0844ab1d421fe5")  # as genome-canvas/server.py
        jar = {"Cookie": cookies(response)[0].split(";")[0]}
        _, _, _, response = self.sign_in("bob", "b-secret")
        self.assertIn("genome_canvas_workspace=; Path=/genome-canvas/; HttpOnly; SameSite=Lax; Max-Age=0", cookies(response))
        _, _, created, _ = self.request("POST", "/admin/api/passwords", {"label": "visitor"}, jar)
        _, _, _, response = self.sign_in("", created["password"], mode="password")
        self.assertIn("genome_canvas_workspace=; Path=/genome-canvas/; HttpOnly; SameSite=Lax; Max-Age=0", cookies(response))
        status, _, _, response = self.request("GET", "/auth/logout?next=%2Fspatial%2F%3Fdesktop%3D1", headers=jar)
        self.assertEqual((status, response.getheader("Location")), (302, "/auth/login?next=%2Fspatial%2F%3Fdesktop%3D1"))
        self.assertIn("genome_canvas_workspace=; Path=/genome-canvas/; HttpOnly; SameSite=Lax; Max-Age=0", cookies(response))
        self.assertEqual(self.request("GET", "/auth/logout", headers=jar)[3].getheader("Location"), "/auth/login")

    def test_wrong_passwords_lock_out_and_old_forms_fail(self):
        for _ in range(5):
            status, _, _, _ = self.sign_in("alice", "wrong")
            self.assertEqual(status, 401)
        status, _, payload, _ = self.sign_in("alice", "a-secret")
        self.assertEqual(status, 429)
        self.assertIn("Too many", payload["error"])
        _, _, key, _ = self.request("GET", "/auth/api/key")
        cipher = base64.b64encode(KEY.encrypt(json.dumps({"u": "bob", "p": "b-secret", "nonce": "made-up"}).encode())).decode()
        status, _, _, _ = self.request("POST", "/auth/api/login", {"cipher": cipher})
        self.assertEqual(status, 400)  # a nonce the server did not issue (or one used before)

    def test_admin_manages_access_passwords_and_sessions(self):
        _, cookie, _, _ = self.sign_in("alice", "a-secret")
        jar = {"Cookie": cookie.split(";")[0]}
        status, _, created, _ = self.request("POST", "/admin/api/passwords", {"label": "visitor", "expires": "2099-12-31"}, jar)
        self.assertEqual(status, 200)
        status, guest_cookie, _, _ = self.sign_in("", created["password"], mode="password")
        self.assertEqual(status, 200)
        guest = {"Cookie": guest_cookie.split(";")[0]}
        self.assertEqual(self.request("GET", "/auth/api/me", headers=guest)[2]["user"], "guest: visitor")
        _, _, overview, _ = self.request("GET", "/admin/api/overview", headers=jar)
        self.assertEqual(overview["passwords"][0]["sessions"], 1)
        guest_session = next(s for s in overview["sessions"] if s["method"] == "password")
        self.assertEqual(self.request("DELETE", "/admin/api/sessions/" + guest_session["id"], headers=jar)[0], 200)
        self.assertEqual(self.request("GET", "/auth/api/me", headers=guest)[0], 401)
        self.assertEqual(self.request("DELETE", "/admin/api/sessions/" + overview["me"]["session"], headers=jar)[0], 400)
        status, _, _, _ = self.request("POST", "/admin/api/settings", {"admins": ["bob"]}, jar)
        self.assertEqual(status, 400)  # not without yourself
        status, _, _, _ = self.request("POST", "/admin/api/passwords", {"label": "x"}, dict(jar, Origin="http://evil.example"))
        self.assertEqual(status, 403)

    def test_pages(self):
        status, _, page, _ = self.request("GET", "/auth/login?next=%2Fgreat%2F")
        self.assertEqual(status, 200)
        self.assertIn("Sign in", page)
        status, _, _, response = self.request("GET", "/admin/", headers={"Accept": "text/html"})
        self.assertEqual((status, response.getheader("Location")), (302, "/auth/login?next=%2Fadmin%2F"))
        self.assertEqual(server.safe_next("/auth/login"), "/")
        self.assertEqual(server.safe_next("https://evil.example"), "/")
        # browsers drop tabs and newlines from an address: "/\t/evil.example" would lead to //evil.example
        for value in ("/\t/evil.example", "/\n/evil.example", "/x\r\nSet-Cookie: a=b", "/x\x00", "/x\x7f",
                      "/\\evil.example", "//evil.example", None, 5, ["/x"]):
            self.assertEqual(server.safe_next(value), "/", repr(value))
        self.assertEqual(server.safe_next("/great/?q=a b"), "/great/?q=a b")
        self.assertEqual(server.safe_next("/\u00fc/"), "/\u00fc/")

    def test_next_after_signing_in_stays_on_this_site(self):
        status, _, payload, _ = self.sign_in("alice", "a-secret", next_path="/\t/evil.example")
        self.assertEqual((status, payload["next"]), (200, "/"))
        _, cookie, payload, _ = self.sign_in("alice", "a-secret", next_path=5)
        self.assertEqual(payload["next"], "/")
        jar = {"Cookie": cookie.split(";")[0]}
        for query, location in (("/%09/evil.example", "/"), ("/x%0d%0aSet-Cookie:%20a=b", "/"),
                                ("%2Fspatial%2F%C3%BC", "/spatial/%C3%BC"), ("%2Fgreat%2F", "/great/")):
            status, _, _, response = self.request("GET", "/auth/login?next=" + query, headers=jar)
            self.assertEqual((status, response.getheader("Location")), (302, location), query)
            self.assertIsNone(response.getheader("Set-Cookie"))

    def test_malformed_sign_in_forms(self):
        for secret in ([1, 2], "text", {"u": "alice", "p": "a-secret", "nonce": ["x"]}):
            cipher = base64.b64encode(KEY.encrypt(json.dumps(secret).encode())).decode()
            status, _, payload, _ = self.request("POST", "/auth/api/login", {"cipher": cipher})
            self.assertEqual(status, 400, secret)
            self.assertIn("out of date", payload["error"])

    def raw(self, data):
        """Every byte the server sends back on one connection, until it closes it (or 5 s of silence)."""
        connection = socket.create_connection(("127.0.0.1", self.httpd.server_address[1]), timeout=5)
        connection.sendall(data)
        reply, closed = b"", False
        try:
            while True:
                chunk = connection.recv(65536)
                if not chunk:
                    closed = True
                    break
                reply += chunk
        except socket.timeout:
            pass
        connection.close()
        return reply, closed

    def test_unread_bodies_are_never_a_second_request(self):
        hidden = b"GET /auth/api/me HTTP/1.1\r\nHost: x\r\n\r\n"
        for head in (b"GET /auth/api/health HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(hidden),
                     b"POST /admin/api/settings HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n" % len(hidden),
                     b"POST /auth/api/login HTTP/1.1\r\nHost: x\r\nContent-Length: 999999\r\n\r\n",
                     b"POST /auth/api/login HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n"):
            reply, closed = self.raw(head + hidden)
            self.assertTrue(closed, head)
            self.assertEqual(reply.count(b"HTTP/1.1 "), 1, reply)
            self.assertIn(b"Connection: close", reply)
        # a body that was read keeps the connection open for the next request
        body = b'{"cipher": ""}'
        reply, closed = self.raw(b"POST /auth/api/login HTTP/1.1\r\nHost: x\r\nContent-Length: %d\r\n\r\n%s%s"
                                 % (len(body), body, hidden))
        self.assertEqual(reply.count(b"HTTP/1.1 "), 2, reply)


class VerifyTests(unittest.TestCase):
    def test_account_rules(self):
        settings = dict(sessions.DEFAULT_SETTINGS)
        self.assertEqual(verify.account_allowed("root", settings), "a system account")
        self.assertEqual(verify.account_allowed("Robert'); --", settings), "not an account name")
        self.assertEqual(verify.account_allowed("no-such-user-xyz", settings), "no such account")


if __name__ == "__main__":
    unittest.main()
