"""The name of the server the site runs on: how it is made and set (deploy/configure.py), the sign-in and admin pages that
show it, and no text with a server's name written into it."""

import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_auth  # first: it names this server
import server
import sessions

REPO = test_auth.APP.parent
LABEL = "VIZHUB_SERVER_LABEL"
WITH_LABEL = {"vizhub-hub", "genome-canvas", "vizhub-great", "vizhub-auth", "vizhub-workbench"}


def host(name):
    return mock.patch("socket.gethostname", return_value=name)


def label(name):
    return mock.patch.dict(os.environ, {LABEL: name})


class NameTests(unittest.TestCase):
    def test_made_from_the_host_name(self):
        for name, expected in (("THOR-cvmed", "THOR"), ("CVMED-bordeaux", "BORDEAUX"), ("cvmed-freya", "FREYA"), ("lab1", "LAB1"),
                               ("THOR-cvmed.stanford.edu", "THOR"), ("a-b-c", "A"), ("cvmed", "CVMED"), ("-cvmed-", "-CVMED-")):
            with self.subTest(name=name), host(name), label(" "):
                self.assertEqual(sessions.server_label(), expected)
                os.environ.pop(LABEL)
                self.assertEqual(sessions.server_label(), expected)

    def test_the_setting_wins(self):
        with host("THOR-cvmed"), label("BORDEAUX"):
            self.assertEqual((sessions.server_label(), sessions.host_label()), ("BORDEAUX", "THOR"))

    def test_the_reason_in_the_sign_in_log(self):
        out = subprocess.run([sys.executable, "-B", "-c", "import verify; print(verify.NO_LOGIN)"], cwd=str(test_auth.APP),
                             env=dict(os.environ, **{LABEL: "BORDEAUX"}), capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout, "login disabled on BORDEAUX\n", out.stderr)

    def test_messages(self):
        import logs
        with tempfile.TemporaryDirectory() as folder, label("BORDEAUX"):
            store = sessions.Store(folder)
            store.set_account_disabled("bob", True)
            for changes in ({"disabledAccounts": []}, {"admins": ["bob"]}):
                with self.assertRaisesRegex(ValueError, "under BORDEAUX accounts"):
                    store.update_settings(changes)
            self.assertIn("clear it on BORDEAUX with", logs.Logs.journal()["detail"])


class ConfigureTests(unittest.TestCase):
    """configure.py in a copy of the files it reads."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for name in ("deploy/configure.py", "deploy/site.env.example", "gateway/apache.conf.in", "hub/config.example.json"):
            (self.root / name).parent.mkdir(exist_ok=True)
            shutil.copy(str(REPO / name), str(self.root / name))
        shutil.copytree(str(REPO / "deploy" / "systemd"), str(self.root / "deploy" / "systemd"))
        self.site = self.root / "deploy" / "site.env"
        spec = importlib.util.spec_from_file_location("configure_under_test", str(self.root / "deploy" / "configure.py"))
        self.module = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "path", list(sys.path)):
            spec.loader.exec_module(self.module)

    def configure(self, *options, hostname="CVMED-bordeaux"):
        # what vizhubctl exports from site.env must not count as an answer
        with host(hostname), label("EXPORTED"), mock.patch.object(sys, "argv", ["configure.py", "--yes"] + list(options)), \
                contextlib.redirect_stdout(io.StringIO()):
            self.module.main()

    def units(self):
        """{unit: its VIZHUB_SERVER_LABEL lines}"""
        folder = self.root / "deploy" / "generated" / "systemd"
        found = {f.stem: re.findall("^Environment=VIZHUB_SERVER_LABEL=(.*)$", f.read_text(), re.M) for f in folder.glob("*.service")}
        self.assertEqual(len(found), 7)
        return {unit: names for unit, names in found.items() if names}

    def setting(self):
        return re.findall("^VIZHUB_SERVER_LABEL=(.*)$", self.site.read_text(), re.M)

    def test_empty_is_made_from_the_host_name(self):
        for hostname, expected in (("CVMED-bordeaux", "BORDEAUX"), ("THOR-cvmed", "THOR")):
            self.configure(hostname=hostname)
            self.assertEqual(self.units(), {unit: [expected] for unit in WITH_LABEL})
            self.assertEqual(self.setting(), [""])  # still the host's when the folder moves to another server

    def test_a_site_env_from_before_the_setting(self):
        old = "".join(line for line in (self.root / "deploy" / "site.env.example").read_text().splitlines(True) if LABEL not in line)
        self.site.write_text(old.replace("VIZHUB_PORT=8892", "VIZHUB_PORT=9892"))
        self.configure()
        self.assertEqual(self.units(), {unit: ["BORDEAUX"] for unit in WITH_LABEL})
        self.assertIn("\nVIZHUB_PORT=9892\n", self.site.read_text())
        self.assertEqual(self.setting(), [""])

    def test_the_setting(self):
        self.configure("--server-label", "Lab_1.b-c")
        self.configure()  # kept
        self.assertEqual((self.units(), self.setting()), ({unit: ["Lab_1.b-c"] for unit in WITH_LABEL}, ["Lab_1.b-c"]))
        self.configure("--server-label", "")
        self.assertEqual((self.units()["vizhub-hub"], self.setting()), (["BORDEAUX"], [""]))

    def test_refused_values(self):
        for value in ("a b", "a\"", "a'", "a%h", "a$HOME", "a\\", "a\nExecStart=x", "A\n", "<b>", "a&b", "a;b", "a`b", "@VIZHUB_DIR@",
                      "é", "-a", "x" * 33):
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, "VIZHUB_SERVER_LABEL"):
                self.configure("--server-label=" + value)
        self.assertFalse(self.site.exists())
        with self.assertRaisesRegex(SystemExit, "--server-label"):  # no usable name in the host's
            self.configure(hostname="-cvmed-")


class PageTests(unittest.TestCase):
    setUp = test_auth.ServerTests.setUp
    tearDown = test_auth.ServerTests.tearDown
    request = test_auth.ServerTests.request
    sign_in = test_auth.ServerTests.sign_in

    def pages(self, name):
        self.httpd.host_name = "HOST.example.org"
        jar = {"Cookie": self.sign_in("alice", "a-secret")[1].split(";")[0]}
        with label(name):
            return self.request("GET", "/auth/login")[2], self.request("GET", "/admin/", headers=jar)[2]

    def test_they_name_this_server(self):
        for name in ("THOR", "BORDEAUX"):
            with self.subTest(name=name):
                login, admin = self.pages(name)
                for text in ("<p>{} · Quertermous lab</p>", ">{} account</button>", "for people without a {} account."):
                    self.assertIn(text.format(name), login)
                for text in ('<html lang="en" data-server="{}">', "<h2>{} accounts</h2>", "logging in to {} itself does not change",
                             ">sendmail on {}</option>", "{}'s postfix delivers"):
                    self.assertIn(text.format(name), admin)
                self.assertIn("&lt;account@HOST.example.org&gt;", admin)
                for page in (login, admin):
                    self.assertEqual("THOR" in page, name == "THOR")
                    self.assertNotRegex(page, "__[A-Z]+__")

    def test_a_name_with_markup_is_escaped(self):
        for page in self.pages("\"><script>'&"):
            self.assertIn("&quot;&gt;&lt;script&gt;&#x27;&amp;", page)
            self.assertNotIn("\"><script>'", page)

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_the_admin_script_takes_it_from_the_page(self):
        source = (test_auth.APP / "web" / "admin.mjs").read_text(encoding="utf-8")
        top = source[source.index("const $ = "):source.index("async function call")]
        middle = source[source.index("const SIGNIN_HELP"):source.index("// ---------------------------------------------------------------- GREAT")]
        logs = source[source.index("function renderLogs"):].split("\n  for (const button")[0] + "\n}"
        account = {"user": "aa", "name": "", "uid": 1, "allowed": True, "disabled": False, "last": None, "sessions": 0, "login": False, "missing": True}
        session = {"user": "aa", "method": "account", "id": "1", "agent": ""}
        script = """
          const nodes = {};
          const name = process.argv[1];
          globalThis.document = {documentElement: {dataset: {server: name}}, querySelectorAll: () => [],
            querySelector: (s) => (nodes[s] ||= {value: '', querySelectorAll: () => []})};
          const browser = String, size = String, ACTIONS = {};
          const overview = {me: {user: 'aa'}, verifier: 'ssh', passwords: [], sessions: [%s], log: [%s], settings: {admins: [], allowedAccounts: []}};
          const call = async (url) => (url.endsWith('overview') ? overview : {accounts: [%s], total: 1});
          %s
          await loadSignin();
          const first = nodes['#ad-accounts'].innerHTML;
          accounts = {accounts: [], total: 0}; renderAccounts();
          renderLogs([{id: 'journal', name: 'x', command: 'y'}]);
          process.stdout.write(first + Object.values(nodes).map((n) => n.innerHTML || '').join('\\n'));
        """ % (json.dumps(session), json.dumps(dict(session, time=1, ok=True)), json.dumps(account), top + middle + logs)
        for name, shown in (("THOR", "THOR"), ("BORDEAUX", "BORDEAUX"), ("<i>\"x", "&lt;i&gt;&quot;x")):
            with self.subTest(name=name):
                out = subprocess.run(["node", "--input-type=module", "-e", script, name], capture_output=True, text=True, timeout=60)
                self.assertEqual(out.returncode, 0, out.stderr)
                for text in ("{} passwords are checked by a local SSH login. For PAM, run once on {}: ", "login disabled on {}</span>", "no longer on {}</span>",
                             "Login disabled on {} (its", "{} lists no accounts.", "<td>{} account</td>", "Administrators ({} accounts)", "only these {} accounts",
                             "On {}: <code>y"):
                    self.assertIn(text.replace("{}", shown), out.stdout)
                self.assertEqual("THOR" in out.stdout, name == "THOR")
                self.assertNotIn("<i>", out.stdout)


class GuardTests(unittest.TestCase):
    """A server's name written into a text is wrong on the other servers: use server_label() (Python), __SERVER__ (pages) or
    <html data-server> (scripts). Comments may name THOR."""

    NAMED = re.compile(r"\b(THOR|BORDEAUX)\b")

    def web_files(self):
        for folder in ("auth/web", "great/web", "alphagenome/web", "hub/web/pages", "hub/web/src"):
            files = [f for f in (REPO / folder).rglob("*") if f.suffix in (".html", ".mjs", ".js", ".ts", ".css", ".svg")]
            self.assertTrue(files, folder)
            yield from files
        yield REPO / "genome-canvas" / "index.html"
        for pattern in ("*.js", "*.mjs", "*.css"):
            yield from (REPO / "genome-canvas").glob(pattern)

    def named(self, text):
        """The lines of a page, script or stylesheet that name a server outside comments."""
        blank = lambda match: "\n" * match.group().count("\n")
        text = re.sub(r"<!--.*?-->|(?<!\S)/\*.*?\*/", blank, text, flags=re.S)
        text = re.sub(r"(?m)(?<!\S)//.*$", "", text)
        return [n for n, line in enumerate(text.split("\n"), 1) if self.NAMED.search(line)]

    def test_what_it_finds(self):
        self.assertEqual(self.named("<!-- THOR\n -->\n<p>a THOR account</p>\n// THOR\n/* THOR */ x('https://a/THOR')\n`accept=\"image/*\" THOR` /** b */"), [3, 5, 6])

    def test_pages_and_scripts(self):
        for path in self.web_files():
            with self.subTest(file=str(path.relative_to(REPO))):
                self.assertEqual(self.named(path.read_text(encoding="utf-8")), [], "lines that name a server")

    def test_the_helper_script(self):
        path = REPO / "auth" / "install-pam-helper.sh"
        code = [line for line in path.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#")]
        self.assertEqual([line for line in code if self.NAMED.search(line)], [])
        self.assertEqual(subprocess.run(["sh", "-n", str(path)]).returncode, 0)

    def test_messages_of_the_servers(self):
        for folder in ("auth", "hub", "hub/converters", "great", "genome-canvas", "workbench", "alphagenome", "gateway", "deploy"):
            for path in (REPO / folder).glob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                notes = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}  # docstrings
                lines = [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Constant) and id(node) not in notes
                         and isinstance(node.value, str) and self.NAMED.search(node.value)]
                with self.subTest(file=str(path.relative_to(REPO))):
                    self.assertEqual(lines, [], "strings that name a server")


if __name__ == "__main__":
    unittest.main()
