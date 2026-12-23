#!/usr/bin/env python3
"""Omics Workbench server: the analysis part of Omics Studio (downloads, bulk and single-cell pipelines, server load).

    python3 server.py --host 127.0.0.1 --port 8896

The gateway routes /workbench/ here. Pages (one page, hub/static/workbench.html, built with the hub's pages):
  /workbench/                 overview: your jobs and the servers' load
  /workbench/download/        FASTQ / processed data download (links, delivery e-mails, s3://, GEO / SRA)
  /workbench/bcl/             BCL to FASTQ (Illumina bcl-convert)
  /workbench/bulk/            RNA-seq, ChIP-seq, CUT&RUN, CUT&Tag, ATAC-seq (Pipelines-Wrappers)
  /workbench/single-cell/     Cell Ranger (GEX, ATAC, multiome) and the Seurat analysis
  /workbench/jobs/<id>/       a job: state, live log, files
API under /workbench/api/ (JSON). Administrators (the sign-in's) also manage the servers, their SSH keys and the
e-mail settings (the admin page's Servers section calls this API).

Who runs what: a job runs in the account the person names on the chosen server, with that account's password (kept in
memory only, never written); administrators may leave the password out, and the job then runs with this service's
SSH key in the account set for the server (Admin → Servers). Reading folders and checking paths on a server follow the
same rule. The one exception: downloads into folders that everyone can write to (App.shared_download). Sign-in as everywhere: ../auth/sessions.py.
Standard library only (Python 3.8+); the scripts it starts need the lab's tools on the chosen server.
"""

import argparse
import importlib.util
import json
import os
import re
import secrets
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

import bcl  # noqa: E402
import fastq  # noqa: E402
import folders  # noqa: E402
import jobs as jobs_module  # noqa: E402
import pipelines  # noqa: E402
import remote  # noqa: E402
import servers as servers_module  # noqa: E402

try:
    import download  # noqa: E402
except ImportError:  # written separately; the download page says so
    download = None
# the download module's own bucket table, before any settings: what a bucket removed from the settings falls back to
BUILTIN_BUCKETS = {k: dict(v) for k, v in (getattr(download, "DEFAULT_BUCKETS", None) or {}).items()}

REPO = APP_DIR.parent
PAGE = REPO / "hub" / "static" / "workbench.html"
PAGES = re.compile(r"/workbench/(?:(?:download|bcl|bulk|single-cell|jobs|servers)/(?:[a-z0-9]{12}/)?)?")
DEFAULT_SETTINGS = {
    "wrappers": "/nfs/baldar/quanyiz/app/Pipelines-Wrappers",
    "setup": "",                    # environment lines run before every job (e.g. conda activate ...)
    "mail": {"method": "sendmail", "from": "", "host": "", "port": 25, "starttls": False, "user": "", "password": "", "server": ""},
    "buckets": {},                  # extra s3 bucket -> {profile, region}
    "defaultServer": "",
    "cellranger": "",               # Cell Ranger folder whose 10x index names (SI-...) are used; empty: `cellranger` on PATH
}


def load_rsa():
    """The sign-in's RSA helper (auth/rsa.py): passwords typed into the pages are encrypted with this server's key."""
    spec = importlib.util.spec_from_file_location("omics_canvas_rsa", str(REPO / "auth" / "rsa.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.KeyPair()


def decrypt_passwords(value, key):
    """Every "password" field sent as "rsa:<base64>" (the pages always do) becomes the plain password."""
    import base64
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k == "password" and isinstance(v, str) and v.startswith("rsa:"):
                try:
                    v = key.decrypt(base64.b64decode(v[4:])).decode("utf-8")
                except ValueError:
                    raise ValueError("The password could not be decrypted: reload the page and try again")
            else:
                v = decrypt_passwords(v, key)
            out[k] = v
        return out
    if isinstance(value, list):
        return [decrypt_passwords(v, key) for v in value]
    return value


SHARED_ROOTS = ("/nfs/",)  # where the lab's shared (777) folders are


def shared_folder(path):
    """Whether `path` is in the lab's shared space: under /nfs, its nearest existing folder writable by everyone (the
    shared folders are 777; homes are not) and reached through no symbolic link."""
    p = os.path.normpath(path or "")
    if not p.startswith(SHARED_ROOTS) or p != (path or "").rstrip("/"):
        return False
    q = p
    while q != "/" and not os.path.lexists(q):
        q = os.path.dirname(q)
    try:
        info = os.lstat(q)
    except OSError:
        return False
    return os.path.realpath(q) == q and stat.S_ISDIR(info.st_mode) and bool(info.st_mode & stat.S_IWOTH)


def inside_destination(dest, plan):
    """Refuse a download plan whose folder or files are not below the destination (compared as normalised paths)."""
    base = os.path.normpath(dest or "/")
    for path in [plan.get("root")] + [f.get("dest") for f in plan.get("files") or []]:
        if not path:
            continue
        p = os.path.normpath(path)
        if p != base and not p.startswith(base.rstrip("/") + "/"):
            raise PermissionError("The download would write outside {}: {}".format(base, path))


LISTED_MAX = 600000  # entries of the sources' listings kept in memory, all together


def plan_size(plan):
    """Bytes a download plan will write; 0 when not known (not listed, or the list was cut: the space is then only
    watched while the job runs)."""
    if plan.get("sized") is False:
        return 0
    return sum(int(f.get("bytes") or 0) for f in plan.get("files") or [])


# a download without an account stops when its volume has less than KEEP_FREE left (its size may not be known, and others
# write there too). The watcher is no job of the script's shell (whose "wait" would wait for it); it ends the programs
# the script runs, and the shell then removes what had arrived: only in the folder it works in, by its current path.
SPACE_WATCH = r"""
wb_full() {
  echo "##WB step Stopped: less than 5 % of the volume is free"
  echo "FAILED: less than 5 % of the volume is free: downloads without an account stop there. What had arrived was removed" >&2
  if [ "$(pwd -P)" = @INCOMING@ ]; then find . -mindepth 1 -delete; rmdir ../.wb-incoming; fi
  exit 75
}
trap wb_full USR1
wb_tree() { local c; for c in $(pgrep -P "$1"); do echo "$c"; wb_tree "$c"; done; }
wb_low() { df -Pk . 2>/dev/null | awk 'NR == 2 && $2 > 0 {low = $4 < $2 * @SHARE@} END {exit !low}'; }
( { set +e; trap - USR1
    while sleep "${WB_SPACE_EVERY:-15}" && kill -0 $$ 2>/dev/null && [ ! -e "$WB_JOB_DIR/moving" ]; do
      if wb_low; then all=$(wb_tree $$); kill -USR1 $$; kill -TERM $all; sleep 3; kill -KILL $all; exit; fi
    done; } >/dev/null 2>&1 </dev/null & )
""".strip("\n")


def load_gate():
    folder = os.environ.get("OMICS_CANVAS_AUTH", "").strip()
    if not folder:
        return None
    path = REPO / "auth" / "sessions.py"
    spec = importlib.util.spec_from_file_location("omics_canvas_sessions", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Gate(folder), module


class Settings:
    def __init__(self, state_dir):
        self.file = Path(state_dir) / "settings.json"
        self.lock = threading.Lock()
        self.values = json.loads(json.dumps(DEFAULT_SETTINGS))
        try:
            saved = json.loads(self.file.read_text())
            for k, v in saved.items():
                if isinstance(v, dict) and isinstance(self.values.get(k), dict):
                    self.values[k].update(v)
                else:
                    self.values[k] = v
        except (OSError, ValueError):
            pass

    def get(self, key, default=None):
        return self.values.get(key, default)

    def public(self):
        """For administrators: everything but the SMTP password."""
        out = json.loads(json.dumps(self.values))
        out["mail"]["password"] = "" if not self.values["mail"].get("password") else "(set)"
        return out

    def update(self, changes):
        with self.lock:
            for k, v in changes.items():
                if k not in DEFAULT_SETTINGS:
                    continue
                if k == "mail" and isinstance(v, dict):
                    if v.get("password") == "(set)":
                        v = dict(v, password=self.values["mail"].get("password", ""))
                    self.values["mail"].update({x: v[x] for x in DEFAULT_SETTINGS["mail"] if x in v})
                elif k == "buckets" and isinstance(v, dict):
                    self.values[k] = {str(b): {"profile": str(c.get("profile") or "default"), "region": str(c.get("region") or "")}
                                      for b, c in v.items() if isinstance(c, dict)}
                else:
                    self.values[k] = str(v or "")
            self.file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.values, indent=2))
            os.chmod(tmp, 0o600)  # the SMTP password
            tmp.replace(self.file)
        return self.public()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "OmicsWorkbench/1.0"

    def log_message(self, fmt, *args):
        if "/api/jobs/" in (self.path or "") and " 200 " in (fmt % args):
            return  # the job pages poll every few seconds
        print("{} - {}".format(self.address_string(), fmt % args), flush=True)

    @property
    def app(self):
        return self.server.app

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_body(self, body, content_type, status=200, headers=None):
        body = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, payload, status=200):
        self.send_body(remote.hide_keys(json.dumps(payload, separators=(",", ":"), default=str)), "application/json; charset=utf-8", status)

    def read_json(self, maximum=4 * 2**20):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > maximum:
            raise ValueError("Request too large")
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Send a JSON object")
        return payload

    def identity(self):
        gate = self.app.gate
        if gate is None:
            return {"user": remote.SERVICE_USER, "method": "local", "admin": True}
        return gate[0].identity(self.headers, self.client_address)

    def do_HEAD(self):
        self.route("GET")

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")

    def route(self, method):
        parsed = urlparse(self.path)
        path, query = unquote(parsed.path), {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        try:
            if path == "/workbench/api/health":
                return self.send_json({"ok": True})
            if path == "/workbench":
                self.send_response(302)
                self.send_header("Location", "/workbench/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            who = self.identity()
            if who is None:
                if method == "GET" and not path.startswith("/workbench/api/"):
                    self.send_response(302)
                    self.send_header("Location", self.app.gate[1].login_location(self.path))
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                return self.send_json({"error": "Sign in first"}, 401)
            if method in ("POST", "DELETE"):
                origin = self.headers.get("Origin")
                if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                    raise PermissionError("Cross-site requests are not allowed")
            if method == "GET" and PAGES.fullmatch(path):
                try:
                    return self.send_body(PAGE.read_text(encoding="utf-8"), "text/html; charset=utf-8")
                except OSError:
                    return self.send_body("Build the pages first: ./vizhubctl build", "text/plain; charset=utf-8", 503)
            if not path.startswith("/workbench/api/"):
                return self.send_json({"error": "Not found"}, 404)
            result = self.app.api(method, path[len("/workbench/api/"):], query, self.read_json if method == "POST" else dict, who)
            if isinstance(result, tuple):  # (bytes, content type[, more headers])
                return self.send_body(result[0], result[1], headers=result[2] if len(result) > 2 else None)
            self.send_json(result)
        except PermissionError as error:
            self.send_json({"error": str(error)}, 403)
        except KeyError as error:
            self.send_json({"error": str(error).strip("'\"")}, 404)
        except (ValueError, FileNotFoundError, remote.RemoteError) as error:
            self.send_json({"error": str(error)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as error:  # noqa: BLE001 - the page shows it
            import traceback
            traceback.print_exc()
            self.send_json({"error": "{}: {}".format(type(error).__name__, error)}, 500)


class App:
    def __init__(self, state_dir, public_url, interval):
        self.state = Path(state_dir)
        self.state.mkdir(parents=True, exist_ok=True)
        self.gate = load_gate()
        self.settings = Settings(self.state)
        self.servers = servers_module.Servers(self.state, interval)
        self.jobs = jobs_module.Jobs(self.state, self.servers, self.settings, public_url)
        self.sources = {}        # (user, source id) -> (time, source with secrets)
        self.inspections = {}    # reference path -> {"state", "result" | "error"}
        self.lock = threading.Lock()
        self.key = load_rsa()

    def start(self):
        self.servers.start()
        self.jobs.start()

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def require_admin(who):
        if not who.get("admin"):
            raise PermissionError("Only administrators can do this")

    def target(self, payload, who):
        """The server and account a request names. Without a password only administrators (the service's key)."""
        server = self.servers.get(payload.get("server") or self.servers.default()["id"])
        account = (payload.get("account") or "").strip()
        password = payload.get("password") or ""
        if account and not re.fullmatch(r"[a-z_][a-z0-9_.-]{0,31}", account):
            raise ValueError("Not an account name: {}".format(account))
        if not password and not who.get("admin"):
            raise PermissionError("Give your account and password on {} (only administrators run without one)".format(server["name"]))
        if password and not account:
            raise ValueError("Give the account name for the password")
        return remote.Target(server, account or None, password or None), account, password

    def on_this_machine(self, payload):
        """Whether a request names the default server (or none) and that is this machine (THOR)."""
        default = self.servers.default()
        return (payload.get("server") or default["id"]) == default["id"] and default["host"].lower() in remote.LOCAL

    def shared_download(self, payload, who):
        """Whether a download runs without an account, into a folder everyone can write to: someone signed in who is no
        administrator and gave no password. Here in this service's account (shared_folder() decides where); on another
        server only with the account empty too, in the account set for it in Admin → Servers (open_place() decides)."""
        if payload.get("password") or who.get("admin"):
            return False
        return self.on_this_machine(payload) or not (payload.get("account") or "")

    def open_place(self, payload, dest, root, size, source):
        """A download without an account to `root` (in `dest`), tested on the server it names: a shared folder with enough
        space, and `root` is new, or an earlier download of the same source made it (known from the job records only,
        never from a file in a folder everyone can write to; source None, before one was read: not tested). Returns what jobs.create() needs to know: {home: the
        account's home on another server or None here, base: the nearest existing folder, new: whether to make root}."""
        server = self.servers.get(payload.get("server") or self.servers.default()["id"])
        here = self.on_this_machine(payload)
        if here and not shared_folder(dest):
            raise PermissionError("{} is not a shared folder (one under /nfs that everyone can write to, reached "
                                  "through no link): give your {} account and password to download there".format(dest or "The folder", server["name"]))
        if not here and not server.get("enabled", True):
            raise PermissionError("{} is switched off in Admin → Servers".format(server["name"]))
        place = folders.try_folder(root, size) if here else folders.open_folder_on(remote.Target(server), root, size)
        if not place["refused"] and not here and place["home_open"]:  # the job's own folder is kept there
            place["refused"] = "the home folder of the account set for this server is writable by everyone"
        if place["refused"]:
            raise PermissionError("Without an account a download on {} goes into a shared folder of its network storage: {}. "
                                  "Or give your {} account and password".format(server["name"], place["refused"], server["name"]))
        if source is None:
            return dict(place, new=not place["exists"], home=None)
        made = [j for j in list(self.jobs.jobs.values()) if j["kind"] == "download" and j.get("shared") and j["server"] == server["id"]
                and j["params"].get("root") == root and (j["params"].get("source") or {}).get("id") == source.get("id")
                and (j.get("pid") or j["state"] in jobs_module.ACTIVE) and j.get("exit_code") != folders.REFUSED]
        if any(j["state"] in jobs_module.ACTIVE | {"cancelling"} for j in made):
            raise ValueError("The same download into {} is still running".format(root))
        if place["exists"] and not made:
            raise ValueError("{} exists already on {}: without an account a download never writes into an existing folder. Give a "
                             "new name in the Subfolder field".format(root, server["name"]))
        return dict(place, new=not place["exists"], home=None if here else place["home"])

    def account_less_body(self, plan, new):
        """The script of a download without an account: it makes its folder itself (mkdir fails when someone else made it
        meanwhile), enters <root>/.wb-incoming and works there; see folders.py for how nothing is ever replaced. The
        folder is tested again first (open_folder), and the space on its volume while the job runs."""
        q, stop = pipelines.q, " || exit {}".format(folders.REFUSED)
        root, incoming = plan["root"], plan["root"].rstrip("/") + "/" + folders.INCOMING
        run = 'python3 -I "$WB_JOB_DIR/folders.py" '
        lines = ["umask 0000  # the shared folders are writable by everyone: so are the files",
                 run + q(json.dumps({"write": root, "need": plan_size(plan), "script": True})) + stop]
        if new:
            lines.append("mkdir -p -- {} && mkdir -- {}{}".format(q(os.path.dirname(root)), q(root), stop))
        lines += ["cd -P -- {0} && [ \"$(pwd -P)\" = {0} ]{1}".format(q(root), stop),
                  "mkdir -m 700 {0} 2>/dev/null || {1}{2}".format(
                      folders.INCOMING, "false" if new else "{{ [ -d {0} ] && [ ! -L {0} ]; }}".format(folders.INCOMING), stop),
                  "cd -P {} && [ \"$(pwd -P)\" = {} ]{}".format(folders.INCOMING, q(incoming), stop),
                  "chmod 700 . 2>/dev/null || true",
                  run + '"{\\"planned\\": \\"$WB_JOB_DIR/planned.json\\"}"' + stop,
                  "WB_PUBLISH={}".format(q(json.dumps({"publish": root, "tag": "wb-" + secrets.token_hex(4)}))),
                  SPACE_WATCH.replace("@INCOMING@", q(incoming)).replace("@SHARE@", str(folders.KEEP_FREE))]
        return "\n".join(lines) + "\n" + plan["script"]

    def wrappers(self):
        return self.settings.get("wrappers") or DEFAULT_SETTINGS["wrappers"]

    # ---------------------------------------------------------------- API

    def api(self, method, route, query, body, who):
        b = decrypt_passwords(body(), self.key) if method == "POST" else {}
        parts = route.strip("/").split("/")
        head = parts[0]
        if route == "key":
            return self.key.public()
        if route == "me":
            return {"user": who["user"], "admin": bool(who.get("admin")), "method": who.get("method"),
                    "serviceUser": remote.SERVICE_USER, "wrappers": self.wrappers(), "setup": self.settings.get("setup") or "",
                    "download": download is not None}
        if head == "servers":
            return self.api_servers(method, parts[1:], b, who)
        if route == "settings":
            self.require_admin(who)
            return self.settings.update(b) if method == "POST" else self.settings.public()
        if route == "mail-test" and method == "POST":
            self.require_admin(who)
            jobs_module.send_mail(self.settings.get("mail"), self.servers, b.get("to"), "[Omics Workbench] test",
                                  "This is a test message from Omics Workbench ({}).".format(self.jobs.public_url or "THOR"))
            return {"ok": True}
        if route == "browse":
            return self.browse(b if method == "POST" else {"path": query.get("path"), "files": query.get("files") == "1"}, who)
        if route == "scan" and method == "POST":
            return self.scan(b, who)
        if route == "check" and method == "POST":
            return self.check(b, who)
        if head == "bcl" and method == "POST":
            return self.bcl(parts[1] if len(parts) > 1 else "", b, who)
        if head == "bulk" and method == "POST":
            return self.bulk(parts[1] if len(parts) > 1 else "", b, who)
        if head == "singlecell" and method == "POST":
            return self.singlecell(parts[1] if len(parts) > 1 else "", b, who)
        if head == "download" and method == "POST":
            return self.download(parts[1] if len(parts) > 1 else "", b, who)
        if head == "reference":
            return self.reference(b if method == "POST" else query, who)
        if head == "jobs":
            return self.api_jobs(method, parts[1:], query, b, who)
        raise KeyError("Not found")

    def api_servers(self, method, rest, b, who):
        if not rest:
            if method == "POST":
                self.require_admin(who)
                return {"servers": self.servers.save(b.get("servers") or [])}
            self.servers.viewed = time.time()
            return {"servers": self.servers.summary(), "interval": self.servers.interval}
        if rest == ["history"] and method == "POST":
            # Admin → Logs: forget the load history (two hours at most, in memory); the next samples start it again
            self.require_admin(who)
            with self.servers.lock:
                samples = sum(len(h) for h in self.servers.history.values())
                self.servers.history.clear()
            return {"removed": samples}
        if rest == ["details"]:
            self.require_admin(who)
            return {"servers": self.servers.details(), "interval": self.servers.interval, "serviceUser": remote.SERVICE_USER}
        server = self.servers.get(rest[0])
        action = rest[1] if len(rest) > 1 else ""
        if action == "key" and method == "POST":
            self.require_admin(who)
            if not b.get("password"):
                raise ValueError("Give the account's password (used once, not kept)")
            ok = remote.install_key(server, (b.get("account") or server["user"]).strip(), b["password"])
            threading.Thread(target=self.servers.collect, args=(server,), daemon=True).start()
            return {"ok": ok}
        if action == "test" and method == "POST":
            target, _, _ = self.target(dict(b, server=server["id"]), who)
            code, out, err = target.run("echo \"$(whoami)@$(hostname)\"; nproc", timeout=30)
            if code != 0:
                raise remote.RemoteError((err or out).strip()[-300:])
            who_host, ncpu = (out.strip().splitlines() + ["", ""])[:2]
            return {"ok": True, "as": who_host, "ncpu": ncpu}
        if action == "refresh" and method == "POST":
            self.require_admin(who)
            return self.servers.collect(server)
        raise KeyError("Not found")

    def browse(self, b, who):
        """The folder picker: {server, path ("" for the account's home), files, places, account, password} -> the
        folder's listing, or "error" in the answer when it cannot be read (with places, the server's storage, the page
        still offers a way on). As the account a job would run in (target()'s rule); without one, only folders that are
        open to everyone on that server's network mounts (folders.list_open; here below /nfs), and no file names."""
        path, files, places = b.get("path") or "", bool(b.get("files")), bool(b.get("places"))
        if not isinstance(path, str) or "\0" in path:
            raise ValueError("Not a folder: {}".format(path))
        if path and not path.startswith("/"):
            path = "/" + path
        here, open_only = self.on_this_machine(b), self.shared_download(b, who)
        if open_only:
            target = remote.Target(self.servers.get(b.get("server") or self.servers.default()["id"]))
        else:
            target = self.target(b, who)[0]
        name, user = target.server["name"], target.user
        if open_only and here:
            r = folders.answer(path, False, places, open_only=True, roots=SHARED_ROOTS)
        elif open_only:
            r = folders.run_on(target, path, False, places, open_only=True)
        elif target.local:
            r = folders.answer(path or "/nfs", files, places)
        else:
            r = folders.run_on(target, path, files, places)
        problem = r.pop("problem", None)
        if problem:
            where = r.get("path") or "the home folder"
            r["error"] = {"denied": "{} cannot read {} on {}".format(user, where, name),
                          "missing": "There is no folder {} on {}".format(where, name),
                          "file": "{} is a file".format(where),
                          "closed": "{} is not open to everyone on {}: give your account and password to see it".format(where, name),
                          "timeout": "{} did not answer in time on {}: its storage may be down".format(where, name),
                          }.get(problem, "{}: {}".format(where, problem))
        r.update(server=target.server["id"], serverName=name, account="" if open_only else user, open=open_only)
        return r

    def scan(self, b, who):
        target, _, _ = self.target(b, who)
        folder = (b.get("folder") or "").strip()
        if not folder.startswith("/"):
            raise ValueError("Give the folder's full path")
        kind = b.get("kind") or "bulk"
        if kind == "outs":
            return {"runs": self.scan_outs(target, folder)}
        files = fastq.scan(target, folder)
        for extra in b.get("folders") or []:  # multiome: GEX and ATAC in separate folders
            extra = (extra or "").strip()
            if extra.startswith("/") and extra.rstrip("/") != folder.rstrip("/"):
                seen = {f["path"] for f in files}
                files += [f for f in fastq.scan(target, extra) if f["path"] not in seen]
        if kind == "10x":
            samples = fastq.group_10x(files)
            fastq.check_index2(target, samples)
            return {"files": len(files), "samples": samples, "pairs": fastq.pair_multiome(samples)}
        samples = fastq.group_bulk(files)
        for s in samples:
            s["group"] = fastq.guess_group(s["name"])
            s["is_control"] = fastq.is_control(s["name"])
        controls = fastq.find_controls(samples)
        for s in samples:
            s["control"] = controls.get(s["name"], "")
        groups = [s["group"] for s in samples]
        return {"files": len(files), "samples": samples, "comparisons": pipelines.comparisons_all(groups),
                "paired": all(s["paired"] for s in samples) if samples else True}

    @staticmethod
    def scan_outs(target, folder):
        """Cell Ranger output folders under folder (for the Seurat analysis of existing runs)."""
        import shlex
        code, out, err = target.run(
            "find -L {} -maxdepth 4 -type d -name outs 2>/dev/null | head -n 500 | while read d; do "
            "k=; [ -e \"$d/atac_fragments.tsv.gz\" ] && k=multiome; [ -z \"$k\" ] && [ -e \"$d/fragments.tsv.gz\" ] && k=atac; "
            "[ -z \"$k\" ] && [ -e \"$d/filtered_feature_bc_matrix.h5\" ] && k=gex; [ -n \"$k\" ] && printf '%s\\t%s\\n' \"$k\" \"$d\"; done".format(
                shlex.quote(folder)), timeout=90)
        runs = []
        for line in out.splitlines():
            kind, _, path = line.partition("\t")
            if path:
                name = Path(path).parent.name
                runs.append({"kind": kind, "outs": path, "name": fastq.safe_name(name), "aggr": name.startswith("aggr")})
        return runs

    def check(self, b, who):
        p = b.get("params") or {}
        if b.get("kind") == "download" and not (p.get("output") or "").startswith("/"):
            raise ValueError("Give the destination folder's full path")
        if b.get("kind") == "download" and self.shared_download(b, who):
            return self.check_open_place(b, p, who)
        target, _, _ = self.target(b, who)
        if b.get("kind") == "singlecell":
            need, tools = pipelines.singlecell_requirements(p, self.wrappers())
            inputs = sorted({d for s in p.get("samples") or [] if s.get("include", True) for d in s.get("dirs", [])} |
                            {d for pr in p.get("pairs") or [] if pr.get("include", True) for lib in (pr.get("gex"), pr.get("atac")) if lib for d in lib.get("dirs", [])} |
                            {r["outs"] for r in p.get("existing") or []})
        elif b.get("kind") == "bcl":
            (need, tools), inputs = bcl.requirements(p), []
        elif b.get("kind") == "download":
            need, tools, inputs = [], [], []
        else:
            need, tools = pipelines.bulk_requirements(p, self.wrappers())
            inputs = sorted({f for s in p.get("samples") or [] if s.get("include", True) for f in (s.get("r1") or []) + (s.get("r2") or [])})
        output = (p.get("output") or "").strip() or None
        needs = self.download_needs(b, p, who) if b.get("kind") == "download" else []
        results = pipelines.check_paths(target, need, tools, inputs[:400], output)
        if b.get("kind") == "download":
            for r in results:
                if r.get("mount") == "/":  # e.g. a folder below /nfs/... of a storage this server does not mount
                    r["detail"] += ": on the system disk of {}, not on a storage".format(target.server["name"])
        if needs:
            results += download.check_needs(target, needs)
        if b.get("kind") == "bcl":
            results += bcl.check(target, p, *self.index_tables())
        return {"server": target.server["name"], "as": target.describe(), "results": results,
                "ok": all(r["ok"] for r in results if r["what"] != "program" or r["path"] not in ("fastqc",))}

    def check_open_place(self, b, p, who):
        """check() of a download without an account: nothing is made (the download makes its folder itself)."""
        server = self.servers.get(b.get("server") or self.servers.default()["id"])
        target = remote.Target(server)
        dest = p["output"].rstrip("/")
        root, size, source, needs = os.path.normpath(p["output"]), 0, None, []
        if p.get("source"):
            source = self.source(who, p["source"])
            needs = self.download_needs(b, p, who)
            if p.get("selection") or source.get("kind") not in ("geo", "sra"):
                plan = download.plan(source, source.get("secrets") or {}, p.get("selection") or None, dest,
                                     self.download_options(dict(b, options=p.get("options")), source, True))
                inside_destination(dest, plan)
                root, size = plan["root"], plan_size(plan)
        row = {"what": "output folder", "path": root, "ok": False}
        try:
            place = self.open_place(b, dest, root, size, source)
            row = dict(pipelines.check_paths(target, [], [], [], place["base"], shared=True)[0], path=root)
            row["detail"] += " in a shared folder" + ("; this folder is new" if place["new"] else "; made by an earlier download of this source" if source else "")
        except (PermissionError, ValueError) as error:
            row["detail"] = str(error)
        results = [row] + (download.check_needs(target, needs) if needs else [])
        return {"server": server["name"], "as": target.describe(), "results": results, "ok": all(r["ok"] for r in results)}

    def start_job(self, b, who, kind, title, folder, body, shared=False, **extra):
        if not folder or not folder.startswith("/"):
            raise ValueError("Give the output folder's full path")
        own_setup = b.get("setup") or ""
        if shared:
            # a download without an account: this service's account here, the account set for another server there (see
            # download()). The person's environment lines are commands, which they may run in their own account only
            here = self.on_this_machine(b)
            server = self.servers.default() if here else self.servers.get(b["server"])
            account, password, own_setup = "" if here else remote.Target(server).user, "", ""
        else:
            target, account, password = self.target(b, who)
            server = target.server
        return self.jobs.public(self.jobs.create(
            who, kind, title, server["id"], account, password, folder, body,
            setup=(self.settings.get("setup") or "") + "\n" + own_setup, email=b.get("email") or "",
            shared=shared, job_setup=own_setup, **extra))

    def bulk(self, action, b, who):
        p = b.get("params") or {}
        p["output"] = (p.get("output") or "").rstrip("/")
        body = pipelines.bulk_script(p, self.wrappers())
        if action == "preview":
            return {"script": body}
        if action == "run":
            names = {"rnaseq": "RNA-seq", "chipseq": "ChIP-seq", "cutrun": "CUT&RUN", "cuttag": "CUT&Tag", "atacseq": "ATAC-seq"}
            n = len([s for s in p["samples"] if s.get("include", True)])
            title = b.get("title") or "{}: {} samples → {}".format(names.get(p["assay"], p["assay"]), n, Path(p["output"]).name)
            return self.start_job(b, who, "bulk", title, p["output"], body, params=p)
        raise KeyError("Not found")

    # ---------------------------------------------------------------- BCL to FASTQ

    def index_tables(self):
        """(10x index names, "") or (None, why they are not available): sequences can always be given instead."""
        try:
            return bcl.index_tables(self.settings.get("cellranger") or ""), ""
        except (OSError, ValueError, SyntaxError) as error:
            return None, str(error)

    def bcl(self, action, b, who):
        if action == "inspect":
            # read on the chosen server in the person's account, as scan(): never as this service for someone else
            target, _, _ = self.target(b, who)
            found = bcl.inspect(target, b.get("folder"))
            return dict(found, tables=self.index_tables()[1])
        if action == "sheet":
            return bcl.parse_sheet(b.get("text") or "")
        p = b.get("params") or {}
        tables, why = self.index_tables()
        if action == "table":
            return bcl.build(p, tables, why)
        body = bcl.script(p, tables, why)
        if action == "preview":
            return {"script": body}
        if action == "run":
            run, output, test, as_is = bcl.job_params(p)
            target, _, _ = self.target(b, who)
            problem = bcl.guard(target, run, output, test)  # before the job folder is made in the output folder
            if problem:
                raise ValueError(problem)
            name = Path(run).name if Path(run).name.lower() not in ("bcl", "bcls", "raw", "data") else Path(run).parent.name
            title = b.get("title") or "BCL to FASTQ{}: {} → {}".format(" (one tile test)" if test else "", name, Path(output).name)
            return self.start_job(b, who, "bcl", title, output, body, params=dict(p, output=output),
                                  outputs=[] if test else [output], extra_files={"bcl_summary.py": bcl.SUMMARY.read_text(encoding="utf-8")})
        raise KeyError("Not found")

    def singlecell(self, action, b, who):
        p = b.get("params") or {}
        p["output"] = (p.get("output") or "").rstrip("/")
        if action == "continue":
            # the full Seurat analysis after reviewing the thresholds of a QC job
            parent = self.jobs.get(b.get("job") or "")
            if not self.jobs.allowed(parent, who):
                raise PermissionError("Not your job")
            p = json.loads(json.dumps(parent["params"]))
            s = p.setdefault("seurat", {})
            rows = b.get("thresholds") or []
            if not rows:
                raise ValueError("No thresholds")
            columns = list(rows[0].keys())
            tsv = "\t".join(columns) + "\n" + "".join("\t".join("" if r.get(c) in (None, "") else str(r[c]) for c in columns) + "\n" for r in rows)
            if not re.fullmatch(r"[\w.\-\t\n ]*", tsv):
                raise ValueError("Thresholds may hold numbers and sample names only")
            out = s.get("output") or "{}/seurat".format(p["output"])
            s.update(stage="full", review=False, thresholds_file="{}/thresholds_reviewed.tsv".format(out))
            p["skip_count"] = True
            p["existing"] = parent_runs(parent)
            p["aggr"] = False
            body = ("printf '%s' {} > {}\n".format(pipelines.q(tsv), pipelines.q(s["thresholds_file"])) +
                    pipelines.singlecell_script(p, self.wrappers()))
            # the QC job's own environment lines (e.g. conda activate ...) again, unless the request gives others
            setup = b.get("setup") or parent.get("setup") or ""
            return self.start_job(dict(b, server=parent["server"], account=parent["account"], setup=setup), who, "singlecell",
                                  "Seurat analysis (reviewed QC): {}".format(Path(p["output"]).name), p["output"], body,
                                  params=p, parent=parent["id"], extra_files=pipelines.singlecell_files(p))
        body = pipelines.singlecell_script(p, self.wrappers())
        if action == "preview":
            return {"script": body}
        if action == "run":
            labels = {"gex": "Cell Ranger GEX", "atac": "Cell Ranger ATAC", "multiome": "Cell Ranger ARC"}
            title = b.get("title") or ("Seurat analysis" if p.get("skip_count") else labels[p["mode"]]) + " → " + Path(p["output"]).name
            return self.start_job(b, who, "singlecell", title, p["output"], body, params=p,
                                  extra_files=pipelines.singlecell_files(p))
        raise KeyError("Not found")

    # ---------------------------------------------------------------- downloads

    def remember_source(self, who, source):
        with self.lock:
            cutoff = time.time() - 86400
            self.sources = {k: v for k, v in self.sources.items() if v[0] > cutoff}
            self.sources[(who["user"], source["id"])] = (time.time(), source)

    def keep_listing(self, source, listing):
        """Remember what a source holds, for the page's folders and the plan. A long list takes memory (200,000 files:
        some 60 MB): of all sources together LISTED_MAX entries are kept, the oldest listings go first."""
        with self.lock:
            source["listing"] = dict(listing, time=time.time())
            held = sorted((s for _t, s in self.sources.values() if s.get("listing") and s is not source), key=lambda s: -s["listing"]["time"])
            room = LISTED_MAX - len(listing.get("entries") or [])
            for s in held:
                room -= len(s["listing"].get("entries") or [])
                if room < 0:
                    s.pop("listing", None)

    def source(self, who, sid):
        hit = self.sources.get((who["user"], sid))
        if not hit:
            raise KeyError("Paste the source again (it was not found or has expired)")
        return hit[1]

    def download_options(self, b, source, shared):
        """The options of download.plan(): the page's, and what this server knows (never the page's to say)."""
        options = dict(b.get("options") or {})
        # what the listing and the GEO lookup found is this server's to give, never the page's: a listing or lookup
        # sent with the request could name files anywhere
        for key in [k for k in options if k.startswith("_") or k in (
                "entries", "truncated", "lookup", "no_links", "guarded", "elsewhere", "other_account", "incoming", "final_root")]:
            del options[key]
        if source.get("listing"):
            options["entries"] = source["listing"].get("entries")
            options["transport"] = source["listing"].get("transport_index")
            options["truncated"] = source["listing"].get("truncated")
        # shared: a download without an account, on any server. Anyone can make links in a shared folder: the script never writes through one
        options["no_links"] = shared
        options["guarded"] = shared  # nor uses this account's keys and settings, or reaches the inside network
        options["incoming"] = shared  # and it replaces no file: see account_less_body()
        # the listing was made here, in this service's account: another server may reach other addresses, and another
        # account has its own AWS profiles
        options["elsewhere"] = not self.on_this_machine(b)
        options["other_account"] = options["elsewhere"] or bool(b.get("password")) or (
            not shared and (b.get("account") or "").strip() not in ("", remote.SERVICE_USER))
        return options

    def download_needs(self, b, p, who):
        """What a download needs on its server besides the folder; nothing before a source has been read."""
        if not p.get("source") or not hasattr(download, "plan"):
            return []
        source = self.source(who, p["source"])
        options = self.download_options(dict(b, options=p.get("options")), source, self.shared_download(b, who))
        return download.needs(source, p.get("selection") or None, options)

    def download(self, action, b, who):
        if download is None:
            raise ValueError("The download module is not installed yet")
        if hasattr(download, "DEFAULT_BUCKETS"):
            # the settings decide on every request (a bucket changed or removed in Admin → Workbench applies at once);
            # rebinding the name, never changing the module's own table, keeps its built-in entries as the fallback
            buckets = {k: dict(v) for k, v in BUILTIN_BUCKETS.items()}
            for bucket, conf in (self.settings.get("buckets") or {}).items():
                if isinstance(conf, dict):
                    buckets[bucket] = dict(buckets.get(bucket, {}), **conf)
            download.DEFAULT_BUCKETS = buckets
        if action == "parse":
            result = download.parse_input(b.get("text") or "")
            out = []
            for s in result.get("sources", []):
                self.remember_source(who, s)
                out.append({k: v for k, v in s.items() if k != "secrets"})
            return {"sources": out, "warnings": result.get("warnings", [])}
        if action == "geo":
            lookup = download.geo_lookup((b.get("accession") or "").strip())
            hit = self.sources.get((who["user"], b.get("source") or ""))
            if hit:
                hit[1]["lookup"] = lookup  # plan() uses it instead of looking it up again
            return lookup
        source = self.source(who, b.get("source") or "")
        secrets_ = source.get("secrets") or {}
        if action == "list":
            # in this service's account, for everybody: guarded unless an administrator asks
            listing = download.list_remote(source, secrets_, guarded=not who.get("admin"))
            self.keep_listing(source, listing)  # the exact preview, and which transport worked
            # the page gets the totals and the top folder, the other folders when they are opened
            return dict({k: v for k, v in listing.items() if k != "entries"}, totals=download.listing_totals(listing),
                        contents=bcl.contents(listing.get("entries"), listing.get("truncated")),
                        folder=download.listing_folder(listing, "", bcl.FASTQ.search))
        if action == "folder":
            if not source.get("listing"):
                raise ValueError("List the files again (the list is no longer kept)")
            return download.listing_folder(source["listing"], str(b.get("path") or ""), bcl.FASTQ.search, max(0, int(b.get("offset") or 0)))
        dest = (b.get("dest") or "").rstrip("/")
        # no account given: the lab's shared folders are writable by everyone, so the download runs in this service's
        # account, or the one set for another server (files writable by everyone too, as the folders); a home folder
        # needs your account
        shared = self.shared_download(b, who)
        options = self.download_options(b, source, shared)
        plan = download.plan(source, secrets_, b.get("selection"), dest, options)
        inside_destination(dest, plan)
        if action == "plan":
            if shared:
                plan["script"] = self.account_less_body(plan, True)
            files = plan.get("files") or []
            return dict({k: v for k, v in plan.items() if k not in ("secrets", "planned")}, files=files[:200], count=len(files),
                        bytes=plan_size(plan), bcl_runs=bcl.downloaded_runs(files))
        if action == "run":
            env = {"WB_SECRET_" + k if not k.startswith("WB_SECRET_") else k: v for k, v in (plan.get("secrets") or {}).items()}
            title = b.get("title") or "Download {} → {}".format(source.get("label") or source.get("kind"), plan.get("root") or b.get("dest"))
            params = {"source": {k: v for k, v in source.items() if k not in ("secrets", "listing", "lookup")}, "dest": b.get("dest"),
                      "options": b.get("options") or {}, "root": plan.get("root"), "files": len(plan.get("files") or []),
                      "bcl_runs": bcl.downloaded_runs(plan.get("files"))}  # known when the files were listed first
            body, extra = plan["script"], {}
            if shared:
                place = self.open_place(b, dest, plan["root"], plan_size(plan), source)
                body = self.account_less_body(plan, place["new"])
                extra = {"home": place["home"], "extra_files": {"folders.py": folders.source_text(), "planned.json": json.dumps(plan["planned"])}}
            return self.start_job(b, who, "download", title, dest, body, shared=shared,
                                  secrets_env=env, params=params, outputs=[plan.get("root")] if plan.get("root") else [], **extra)
        raise KeyError("Not found")

    # ---------------------------------------------------------------- label reference columns

    def reference(self, b, who):
        """The label columns of a Seurat .rds, read on the chosen server in the person's account (target()'s rule): an
        .rds can carry code that readRDS runs, so never in this service's account for someone else."""
        path = (b.get("path") or "").strip()
        if not path.startswith("/") or not path.lower().endswith(".rds"):
            # the analysis reads the reference with readRDS: .h5ad / .h5seurat files would fail there
            raise ValueError("Give the full path of a reference .rds (Seurat) file: .h5ad and .h5seurat cannot be read")
        target, _, _ = self.target(b, who)
        # per server, account and password (as the connections): a result is seen only by who could read the file
        key = (target.server["id"], target.control_path(), path)
        start = b.get("start") in (True, "1", 1)
        entry = self.inspections.get(key)
        if entry and entry["state"] == "done" and entry["mtime"] != reference_mtime(target, path):
            entry = None
        with self.lock:
            if start and not (entry and entry["state"] in ("done", "running")):
                entry = self.inspections[key] = {"state": "running", "started": time.time()}
                setup = (self.settings.get("setup") or "") + "\n" + (b.get("setup") or "")
                threading.Thread(target=self._inspect, args=(key, target, path, setup), daemon=True).start()
        return entry or {"state": "none"}

    def _inspect(self, key, target, path, setup):
        try:
            mtime = reference_mtime(target, path)
            if not mtime:
                raise RuntimeError("{} cannot read {} on {}".format(target.user, path, target.server["name"]))
            # the script goes with the command: not every server sees this checkout. Read in the environment a job has
            inner = ("{}\ncommand -v Rscript >/dev/null 2>&1 || {{ echo WB-NO-R; exit 3; }}\n"
                     "Rscript \"$WB_R\" --inspect-reference {}").format(setup.strip(), pipelines.q(path))
            code, out, err = target.run("set -e; d=$(mktemp -d); trap 'rm -rf -- \"$d\"' EXIT; export WB_R=\"$d/sc_analysis.R\"; cat > \"$WB_R\"; "
                                        "timeout 1800 bash -ic {} </dev/null".format(pipelines.q(inner)),
                                        input=pipelines.SC_SCRIPT.read_bytes(), timeout=1830)
            where = "{} for {}".format(target.server["name"], target.user)
            lines = out.splitlines()
            if "WB-NO-R" in lines:
                raise RuntimeError("R (Rscript) is not installed on {}: add an environment line that brings it, e.g. conda activate …".format(where))
            package = re.search(r"there is no package called .(\w[\w.]*)", out + err)
            if package:
                raise RuntimeError("The R package {} is not installed on {}: it is needed to read the reference".format(package.group(1), where))
            line = next((l for l in reversed(lines) if l.startswith("{")), None)
            if code != 0 or not line:
                raise RuntimeError((err or out).strip()[-400:] or "Rscript failed")
            self.inspections[key] = {"state": "done", "result": json.loads(line), "mtime": mtime}
        except Exception as error:  # noqa: BLE001 - shown on the page
            self.inspections[key] = {"state": "failed", "error": str(error)}

    # ---------------------------------------------------------------- jobs

    def api_jobs(self, method, rest, query, b, who):
        if not rest or rest == [""]:
            everyone = query.get("all") == "1"
            return {"jobs": [self.jobs.public(j) for j in self.jobs.visible(who, everyone)]}
        job = self.jobs.get(rest[0])
        if not self.jobs.allowed(job, who):
            raise PermissionError("Not your job")
        action = rest[1] if len(rest) > 1 else ""
        if not action:
            if method == "DELETE":
                self.jobs.remove(job)
                return {"ok": True}
            return {"job": self.jobs.public(job), "passwordKnown": job["auth"] == "key" or job["id"] in self.jobs.passwords}
        if action == "log":
            text, offset, size = self.jobs.log(job, int(query.get("offset") or 0))
            return {"text": text, "offset": offset, "size": size, "state": job["state"], "step": job.get("step"),
                    "progress": job.get("progress")}
        if action == "cancel" and method == "POST":
            self.jobs.cancel(job, b.get("password"))
            return {"job": self.jobs.public(job)}
        if action == "password" and method == "POST":
            target = self.jobs.target(job, b.get("password"))
            code, out, err = target.run("true", timeout=30)
            self.jobs.passwords[job["id"]] = b.get("password")
            self.jobs.poll(job)
            return {"job": self.jobs.public(job)}
        if action == "file":
            name = query.get("name") or ""
            data = self.jobs.read_file(job, name, limit=20 * 2**20)
            types = {".png": "image/png", ".svg": "image/svg+xml", ".pdf": "application/pdf", ".json": "application/json",
                     ".html": "text/html; charset=utf-8"}
            ctype = types.get(Path(name).suffix.lower(), "text/plain; charset=utf-8")
            if ctype.startswith("text/html"):
                ctype = "text/plain; charset=utf-8"  # never render job output as a page of this site
            if ctype == "image/svg+xml":
                # an SVG opened by itself is a document that can run scripts: shown, but sandboxed (no scripts)
                return data, ctype, {"Content-Security-Policy": "sandbox"}
            return data, ctype
        if action == "poll" and method == "POST":
            self.jobs.poll(job)
            return {"job": self.jobs.public(job)}
        raise KeyError("Not found")


def parent_runs(job):
    p = job["params"]
    if p.get("skip_count"):
        return p.get("existing") or []
    items = p.get("pairs") if p.get("mode") == "multiome" else p.get("samples")
    return [{"name": s["name"], "outs": "{}/{}/outs".format(p["output"], s["name"])} for s in items or [] if s.get("include", True)]


def reference_mtime(target, path):
    """When the file was last changed, "" when the target's account cannot read it."""
    return target.run("f={}; [ -r \"$f\" ] && stat -Lc %Y -- \"$f\"".format(pipelines.q(path)), timeout=40)[1].strip()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


def main():
    ap = argparse.ArgumentParser(description="Omics Workbench server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8896)
    ap.add_argument("--state", default=str(REPO / "state" / "workbench"))
    ap.add_argument("--public-url", default=os.environ.get("VIZHUB_PUBLIC_URL", ""))
    ap.add_argument("--interval", type=int, default=20, help="seconds between server load samples")
    a = ap.parse_args()
    app = App(a.state, a.public_url, a.interval)
    app.start()
    server = Server((a.host, a.port), Handler)
    server.app = app
    print("Omics Workbench on http://{}:{}/workbench/ (state {}, sign-in {})".format(
        a.host, a.port, a.state, "on" if app.gate else "off"), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
