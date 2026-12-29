"""The admin page's THOR accounts: the list, switching accounts off and on, and who may do it."""

import contextlib
import io
import json
import pwd
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import test_auth  # first: it names this server
import rsa
import server
import sessions
import verify


def entry(name, uid, gecos="", shell="/bin/bash"):
    return pwd.struct_passwd((name, "x", uid, uid, gecos, "/home/" + name, shell))


class FakePwd:
    """Invented accounts in place of this machine's."""

    def __init__(self, *entries):
        self.entries = list(entries)

    def getpwall(self):
        return list(self.entries)

    def getpwnam(self, name):
        for e in self.entries:
            if e.pw_name == name:
                return e
        raise KeyError(name)


class AccountTests(unittest.TestCase):
    request = test_auth.ServerTests.request
    sign_in = test_auth.ServerTests.sign_in

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.pwd = FakePwd(entry("root", 0), entry("alice", 1001, " Alice Admin ,Room 1,555"),
                           entry("bob", 1002, "<b>Bob</b>\x1b‮"), entry("carol", 1003), entry("bob", 1002, "twice"),
                           entry("robot", 1004, "Robot", "/usr/sbin/nologin"), entry("nobody", 65534), entry("Upper", 1005))
        self.checks = []  # (account, password) handed to the password check

        def check(user, password, state_dir, how=None):
            self.checks.append((user, password))
            return password == user + "-secret"
        for patch in (mock.patch.object(verify, "pwd", self.pwd), mock.patch.object(verify, "check_password", check),
                      mock.patch.object(rsa, "KeyPair", lambda: test_auth.KEY), mock.patch.object(server.time, "sleep"),
                      mock.patch.object(server.AuthServer, "verifier", lambda s: "pam")):
            patch.start()
            self.addCleanup(patch.stop)
        self.store = sessions.Store(self.temporary.name)
        self.store.update_settings({"admins": ["alice"], "lockoutAttempts": 100})
        self.httpd = server.AuthServer(("127.0.0.1", 0), self.store, home_root=self.temporary.name)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.admin = self.jar("alice")

    def jar(self, user):
        status, cookie, _, _ = self.sign_in(user, user + "-secret")
        self.assertEqual(status, 200)
        return {"Cookie": cookie.split(";")[0]}

    def listed(self, query=""):
        status, _, payload, _ = self.request("GET", "/admin/api/accounts" + query, headers=self.admin)
        self.assertEqual(status, 200, payload)
        return {a["user"]: a for a in payload["accounts"]}

    def switch(self, user, disabled, headers=None):
        status, _, payload, _ = self.request("POST", "/admin/api/accounts/" + user, {"disabled": disabled},
                                             self.admin if headers is None else headers)
        return status, payload

    def test_the_list(self):
        self.jar("bob")
        self.jar("bob")
        rows = self.listed()
        self.assertEqual(sorted(rows), ["alice", "bob", "carol", "robot"])  # no system accounts, no nobody, bob once
        self.assertEqual([rows[u]["name"] for u in ("alice", "bob")], ["Alice Admin", "<b>Bob</b>"])  # the page escapes it
        self.assertEqual([u for u in rows if rows[u]["admin"]], ["alice"])
        self.assertEqual([u for u in rows if not rows[u]["login"]], ["robot"])
        self.assertEqual((rows["bob"]["sessions"], rows["carol"]["sessions"], rows["carol"]["last"]), (2, 0, None))
        self.assertAlmostEqual(rows["bob"]["last"], time.time(), delta=60)
        self.assertTrue(all(r["allowed"] and not r["disabled"] for r in rows.values()))
        self.store.clear_log()  # the sessions still tell
        self.assertAlmostEqual(self.listed()["bob"]["last"], time.time(), delta=60)

    def test_long_and_empty_lists(self):
        self.jar("carol")
        with mock.patch.object(server, "ACCOUNTS_MAX", 2):
            _, _, payload, _ = self.request("GET", "/admin/api/accounts", headers=self.admin)
            self.assertEqual(([a["user"] for a in payload["accounts"]], payload["total"]), (["alice", "carol"], 4))
            self.assertEqual(list(self.listed("?q=ROBO")), ["robot"])
        self.pwd.entries = []
        self.assertEqual(self.listed(), {})

    def test_switching_off_ends_sessions_and_refuses_like_a_wrong_password(self):
        bob, carol = self.jar("bob"), self.jar("carol")
        self.jar("bob")
        with contextlib.redirect_stderr(io.StringIO()) as log:
            self.assertEqual(self.switch("bob", True), (200, {"user": "bob", "disabled": True, "ended": 2}))
        self.assertIn("admin alice: switched THOR account bob off (2 sessions ended)", log.getvalue())
        with self.store.connect() as db:  # gone from the store itself, which every backend reads
            self.assertEqual([r["user"] for r in db.execute("SELECT user FROM sessions ORDER BY user")], ["alice", "carol"])
        self.assertEqual(self.request("GET", "/auth/api/me", headers=bob)[0], 401)
        self.assertEqual(self.request("GET", "/auth/api/me", headers=carol)[0], 200)
        self.assertEqual([u for u, a in self.listed().items() if a["disabled"]], ["bob"])

        wrong = self.sign_in("carol", "wrong")
        self.checks.clear()
        for password in ("bob-secret", "wrong"):
            answer = self.sign_in("bob", password)
            self.assertEqual((answer[0], answer[1], answer[2]), (401, wrong[1], wrong[2]))
            self.assertEqual(self.store.recent_log(1)[0]["detail"], "disabled on the admin page")
        # the check runs as for anyone, but never with the right password: its duration would tell
        self.assertEqual([(u, len(p)) for u, p in self.checks], [("bob", 10), ("bob", 5)])
        self.assertNotIn(("bob", "bob-secret"), self.checks)

    def test_a_sign_in_under_way_ends_too(self):
        self.switch("bob", True)
        token = self.store.create_session("bob", "account", True)
        self.assertIsNone(self.store.session(token))
        self.switch("bob", False)
        self.assertIsNone(self.store.session(token))

    def test_switching_on_again_needs_a_new_sign_in(self):
        bob = self.jar("bob")
        self.switch("bob", True)
        self.assertEqual(self.switch("bob", False), (200, {"user": "bob", "disabled": False, "ended": 0}))
        self.assertEqual(self.request("GET", "/auth/api/me", headers=bob)[0], 401)
        self.assertEqual(self.request("GET", "/auth/api/me", headers=self.jar("bob"))[0], 200)

    def test_who_and_what_can_be_switched_off(self):
        self.store.update_settings({"admins": ["alice", "carol"]})
        self.assertIn("own account", self.switch("alice", True)[1]["error"])
        self.assertIn("administrator", self.switch("carol", True)[1]["error"])
        for user in ("zoe", "root", "nobody", "Upper", "..", "bob/x", ""):
            for disabled in (True, False):
                self.assertEqual(self.switch(user, disabled)[0], 400, (user, disabled))
        for value in (None, "true", 1):
            self.assertEqual(self.switch("bob", value)[0], 400, value)
        self.assertEqual(self.store.settings()["disabledAccounts"], [])
        # nor through the settings, which would skip these checks; nor can a disabled account become an administrator
        self.assertEqual(self.request("POST", "/admin/api/settings", {"disabledAccounts": ["carol"]}, self.admin)[0], 400)
        self.assertEqual(self.switch("bob", True)[0], 200)
        self.assertEqual(self.request("POST", "/admin/api/settings", {"admins": ["alice", "bob"]}, self.admin)[0], 400)
        self.assertEqual(self.store.settings()["admins"], ["alice", "carol"])

    def test_administrators_only(self):
        _, _, made, _ = self.request("POST", "/admin/api/passwords", {"label": "visitor"}, self.admin)
        _, guest, _, _ = self.sign_in("", made["password"], mode="password")
        for jar, status in ((self.jar("bob"), 403), ({"Cookie": guest.split(";")[0]}, 403), ({}, 401),
                            (dict(self.admin, Origin="http://evil.example"), 403)):
            self.assertEqual(self.switch("carol", True, jar)[0], status)
            if "Origin" not in jar:
                self.assertEqual(self.request("GET", "/admin/api/accounts", headers=jar)[0], status)
        self.assertEqual(self.store.settings()["disabledAccounts"], [])

    def test_together_with_the_allowed_list(self):
        self.assertEqual(self.request("POST", "/admin/api/settings", {"allowedAccounts": ["alice", "bob"]}, self.admin)[0], 200)
        self.assertEqual({u: a["allowed"] for u, a in self.listed().items()},
                         {"alice": True, "bob": True, "carol": False, "robot": False})
        self.assertEqual(self.sign_in("carol", "carol-secret")[0], 401)
        self.assertEqual(self.store.recent_log(1)[0]["detail"], "not in the allowed accounts")
        self.jar("bob")
        self.switch("bob", True)  # on the list, and switched off
        self.assertEqual(self.sign_in("bob", "bob-secret")[0], 401)
        self.store.update_settings({"allowedAccounts": []})
        self.jar("carol")
        self.assertEqual(self.sign_in("bob", "bob-secret")[0], 401)

    def test_accounts_created_and_deleted_later(self):
        self.switch("bob", True)
        self.pwd.entries = [e for e in self.pwd.entries if e.pw_name != "bob"] + [entry("dave", 1010)]
        self.jar("dave")
        rows = self.listed()
        self.assertTrue(rows["bob"]["missing"])
        self.assertEqual(self.switch("bob", False)[0], 200)
        self.assertNotIn("bob", self.listed())
        self.assertEqual(self.switch("bob", True)[0], 400)

    def set_shell(self, user, shell):
        self.pwd.entries = [e if e.pw_name != user else entry(user, e.pw_uid, e.pw_gecos, shell) for e in self.pwd.entries]

    def test_login_disabled_on_thor_is_refused_like_a_wrong_password(self):
        self.pwd.entries.append(entry("robot2", 1006, "", "/bin/false"))
        wrong = self.sign_in("carol", "wrong")
        self.checks.clear()
        for user in ("robot", "robot2"):
            answer = self.sign_in(user, user + "-secret")
            self.assertEqual(answer[:3], (401, wrong[1], wrong[2]))
            self.assertEqual(self.store.recent_log(1)[0]["detail"], "login disabled on THOR")
        self.assertEqual([(u, len(p)) for u, p in self.checks], [("robot", 12), ("robot2", 13)])  # the check runs ...
        self.assertFalse([p for u, p in self.checks if p == u + "-secret"])  # ... never with the right password
        self.set_shell("robot", "/bin/bash")
        self.jar("robot")

    def test_login_disabled_after_signing_in_ends_the_sessions(self):
        with mock.patch.object(server, "LOGIN_CHECK_SECONDS", 0.05):
            httpd = server.AuthServer(("127.0.0.1", 0), self.store)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.server_close)
            self.addCleanup(httpd.shutdown)
            bob, carol = self.jar("bob"), self.jar("carol")
            with contextlib.redirect_stderr(io.StringIO()) as log:
                self.set_shell("bob", "/usr/sbin/nologin")
                deadline = time.monotonic() + 10
                while self.request("GET", "/auth/api/me", headers=bob)[0] == 200 and time.monotonic() < deadline:
                    threading.Event().wait(0.05)  # time.sleep is patched
                self.assertEqual(self.request("GET", "/auth/api/me", headers=bob)[0], 401)
                self.assertEqual(self.request("GET", "/auth/api/me", headers=carol)[0], 200)
                httpd.closed.set()
        self.assertIn("auth: login disabled on THOR of bob: 1 sessions ended", log.getvalue())

    def test_a_failed_lookup_signs_nobody_out(self):
        bob = self.jar("bob")
        guest = self.store.create_session("robot", "password", True)  # a label, not the account
        for error in (KeyError("bob"), OSError("directory service away")):
            with mock.patch.object(self.pwd, "getpwnam", side_effect=error):
                self.httpd.end_disabled_logins()
        self.httpd.end_disabled_logins()
        self.assertEqual(self.request("GET", "/auth/api/me", headers=bob)[0], 200)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sessions WHERE token_hash = ?",
                                        (sessions.token_hash(guest),)).fetchone()[0], 1)

    def test_login_disabled_in_the_list_and_the_switch(self):
        self.jar("bob")
        self.jar("carol")
        self.switch("carol", True)
        self.set_shell("bob", "/bin/false")
        self.set_shell("carol", "/bin/false")
        with contextlib.redirect_stderr(io.StringIO()):
            rows = self.listed()  # ends bob's session: the row never shows one that is about to go
        self.assertEqual((rows["bob"]["login"], rows["bob"]["disabled"], rows["bob"]["sessions"]), (False, False, 0))
        for user in ("robot", "bob", "carol"):
            for disabled in (True, False):
                status, answer = self.switch(user, disabled)
                self.assertEqual((status, answer["error"]), (400, "This account cannot be changed: login disabled on THOR"))
        self.assertEqual(self.store.settings()["disabledAccounts"], ["carol"])  # stays for when THOR lets it in again

    def test_an_administrator_with_login_disabled(self):
        def save(**changes):
            return self.request("POST", "/admin/api/settings", changes, self.admin)[0]
        self.assertEqual(save(admins=["alice", "robot"]), 400)
        self.assertEqual(save(admins=["alice", "carol"]), 200)
        carol = self.jar("carol")
        self.set_shell("carol", "/usr/sbin/nologin")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual([self.listed()["carol"][k] for k in ("admin", "login")], [True, False])
        self.assertEqual(self.request("GET", "/admin/api/overview", headers=carol)[0], 401)
        self.assertEqual(self.sign_in("carol", "carol-secret")[0], 401)
        self.assertEqual(save(admins=["alice", "carol"], idleHours=10), 200)  # does not block the other settings
        with mock.patch.object(sessions, "default_admin", lambda: "robot"):  # an empty list means that account
            self.assertEqual(save(admins=[]), 400)
        with mock.patch.object(sessions, "default_admin", lambda: "alice"):
            self.assertEqual(save(admins=[]), 200)

    def test_a_store_without_the_setting(self):
        with self.store.connect() as db:
            db.execute("DELETE FROM settings WHERE key = 'disabledAccounts'")
            db.execute("INSERT OR REPLACE INTO settings VALUES ('allowedAccounts', ?)", (json.dumps([]),))
        old = sessions.Store(self.temporary.name)
        self.assertEqual(old.settings()["disabledAccounts"], [])
        self.jar("bob")
        self.assertEqual(old.set_account_disabled("bob", True), 1)

    def test_switches_at_the_same_time(self):
        self.pwd.entries += [entry("user{}".format(i), 2000 + i) for i in range(12)]
        threads = [threading.Thread(target=self.store.set_account_disabled, args=("user{}".format(i), True)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.store.settings()["disabledAccounts"]), 12)


class PageTests(unittest.TestCase):
    def test_the_card(self):
        page = (Path(server.WEB_DIR) / "admin.html").read_text(encoding="utf-8")
        order = [page.index("<h2>{}</h2>".format(h)) for h in ("Access passwords", "__SERVER__ accounts", "Signed-in sessions")]
        self.assertEqual(order, sorted(order))

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_switch_of_an_account_with_login_disabled(self):
        source = (Path(server.WEB_DIR) / "admin.mjs").read_text(encoding="utf-8")
        table = source[source.index("let accounts = "):source.index("async function switchAccount")]
        base = {"name": "", "uid": 1, "allowed": True, "disabled": False, "last": None, "sessions": 0}
        rows = [dict(base, user="aa", admin=True, login=False), dict(base, user="bb", admin=False, login=True)]
        script = ("const SERVER = 'THOR'; const nodes = {}; const $ = (s) => (nodes[s] ||= {value: ''}); const $$ = () => []; const document = {};"
                  "const esc = String, number = String, day = String;" + table +
                  "accounts = {accounts: JSON.parse(process.argv[1]), total: 2}; renderAccounts();"
                  "process.stdout.write(nodes['#ad-accounts'].innerHTML);")
        result = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(rows)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        first, last = result.stdout.split("<tbody>")[1].split("</tr>")[:2]
        self.assertIn('data-account="bb"', first)
        self.assertRegex(first, r'checked\s*>')
        self.assertIn('<tr class="ad-dim"><td><b>aa</b>', last)
        self.assertIn("login disabled on THOR</span>", last)
        self.assertRegex(last, r'may sign in" \s*disabled title="Login disabled on THOR')


if __name__ == "__main__":
    unittest.main()
