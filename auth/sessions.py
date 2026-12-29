"""Sign-in sessions of Omics Canvas, shared by every backend (hub, Genome Canvas, GREAT) and the auth server.

One cookie for the whole site, `omics_canvas_session` (Path=/, HttpOnly, SameSite=Lax), holds a random token; the
server keeps only its SHA-256 in <state>/auth/auth.sqlite3 with who signed in (a THOR account, or an access password
set in the admin page), when, and until when. "Remember me" sessions last `rememberDays` (default 365) after their
last use; others end with the browser and after `idleHours` without use. Sessions of an access password end when the
password expires, is disabled or deleted.

Backends call `Gate(state_dir, their name).identity(headers, client_address)`: the signed-in identity, or None. Results
are cached a few seconds, so a revoked session stops working within CACHE_SECONDS.

Coming from this machine proves nothing (every local user can reach the backends' ports). A backend that calls another
signs the call with `Gate.internal_headers(the other's name)`: X-Omics-Internal, a time and the HMAC of that name and time
under <state>/auth/internal.key, which only the account running the site can read. Such a call, made on 127.0.0.1 and not
through the gateway (no X-Forwarded-For), is "internal" to the backend it names, and to no other: nothing is limited. For
the command line, one such header line (never the key):

    python3 auth/sessions.py internal-header hub [the auth state folder] | curl -s -H @- http://127.0.0.1:8893/hub/api/...

It also has the name the pages and messages give this server (server_label).

Standard library only (Python 3.8+): Genome Canvas and GREAT import it from ../auth.
"""

import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import sqlite3
import stat
import sys
import tempfile
import threading
import time
from http.cookies import SimpleCookie
from pathlib import Path

COOKIE = "omics_canvas_session"
CACHE_SECONDS = 15
TOUCH_SECONDS = 600  # how often a session's last use is written back
DEFAULT_SETTINGS = {
    "admins": [],            # THOR accounts that see the admin page (empty: the account that runs the server)
    "rememberDays": 365,     # "Remember me": signed in this long after the last use
    "idleHours": 12,         # without "Remember me": signed out after this long without use (and when the browser closes)
    "lockoutAttempts": 5,    # failed sign-ins from one address or for one account ...
    "lockoutMinutes": 15,    # ... within this window lock it for this long
    "minUid": 1000,          # THOR accounts below this uid (system accounts) cannot sign in
    "allowedAccounts": [],   # if set, only these THOR accounts can sign in
    "disabledAccounts": [],  # THOR accounts that may not sign in (set_account_disabled; the admin page's switches)
}
PBKDF2_ROUNDS = 200000
INTERNAL_HEADER = "X-Omics-Internal"  # <unix seconds>.<HMAC-SHA256, hex>; the gateways drop a client's
INTERNAL_SECONDS = 60  # how far a signature's time may be from now, either way
INTERNAL_KEY_BYTES = 32
INTERNAL_SERVICES = ("hub", "genome-canvas", "great", "alphagenome")  # who takes such calls (Omics Workbench takes none)
THIS_MACHINE = (ipaddress.ip_network("127.0.0.0/8"), ipaddress.ip_network("::1/128"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY, user TEXT NOT NULL, method TEXT NOT NULL, password_id TEXT,
    created REAL NOT NULL, last_seen REAL NOT NULL, remember INTEGER NOT NULL, ip TEXT, agent TEXT);
CREATE TABLE IF NOT EXISTS passwords (
    id TEXT PRIMARY KEY, label TEXT NOT NULL, salt TEXT NOT NULL, hash TEXT NOT NULL, created REAL NOT NULL,
    expires REAL, disabled INTEGER NOT NULL DEFAULT 0, last_used REAL, uses INTEGER NOT NULL DEFAULT 0, note TEXT);
CREATE TABLE IF NOT EXISTS log (
    time REAL NOT NULL, ip TEXT, user TEXT, method TEXT, ok INTEGER NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def host_label():
    """This server's name made from its host name: the first part that is not "cvmed" (THOR-cvmed: THOR, CVMED-bordeaux:
    BORDEAUX, lab1: LAB1)."""
    host = socket.gethostname().split(".")[0]
    parts = [part for part in host.split("-") if part and part.lower() != "cvmed"]
    return (parts[0] if parts else host).upper()


def server_label():
    """What pages and messages call this server ("your THOR account"): VIZHUB_SERVER_LABEL (deploy/site.env, through the
    units), else made from the host name. Escape it in HTML."""
    return os.environ.get("VIZHUB_SERVER_LABEL", "").strip() or host_label()


def token_hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_digest(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS).hex()


def default_admin():
    return os.environ.get("USER") or Path.home().name


def cookie_token(cookie_header):
    if not cookie_header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(cookie_header)
    except Exception:  # a malformed cookie from another site on the host: no session
        return None
    morsel = jar.get(COOKIE)
    token = morsel.value if morsel else ""
    return token if re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token or "") else None


def set_cookie_header(token, remember, days):
    parts = ["{}={}".format(COOKIE, token), "Path=/", "HttpOnly", "SameSite=Lax"]
    if remember:
        parts.append("Max-Age={}".format(int(days * 86400)))
    return "; ".join(parts)


def clear_cookie_header():
    return "{}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0".format(COOKIE)


class InternalKey:
    """<state>/auth/internal.key: what the backends sign their calls to each other with. One that others could have read
    or written is refused, not repaired: no call is internal then (the reason is in the log), people still sign in."""

    def __init__(self, state_dir):
        self.path = Path(state_dir) / "internal.key"
        self.reported = set()

    def refuse(self, why):
        if why not in self.reported:  # once, not for every request
            self.reported.add(why)
            print("Sign-in: the backends' calls to each other are refused: {} {}".format(self.path, why),
                  file=sys.stderr, flush=True)

    def create(self):
        """Make the key unless there is one. Services that start together all end up with the first one's: it gets its
        name by a link, which never replaces a file and never shows an unfinished one."""
        if os.path.lexists(str(self.path)):
            return
        temporary = None
        try:
            handle, temporary = tempfile.mkstemp(prefix=".internal.key.", dir=str(self.path.parent))
            with os.fdopen(handle, "wb") as out:
                os.fchmod(out.fileno(), 0o600)
                out.write(secrets.token_bytes(INTERNAL_KEY_BYTES))
                out.flush()
                os.fsync(out.fileno())
            os.link(temporary, str(self.path))
        except FileExistsError:
            pass  # another service was first
        except OSError as error:
            self.refuse("could not be made ({})".format(error.strerror or error))
        finally:
            if temporary:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def read(self):
        """The key, or None. Read each time (only signed calls need it): a repaired or new file counts at once."""
        try:
            handle = os.open(str(self.path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as error:
            return self.refuse("could not be read ({})".format(error.strerror or error))
        try:
            facts = os.fstat(handle)
            if not stat.S_ISREG(facts.st_mode):
                return self.refuse("is not a regular file")
            if facts.st_uid != os.geteuid():
                return self.refuse("belongs to another account")
            if facts.st_mode & 0o077:
                return self.refuse("is open to other accounts (mode {:o}): delete it, a new one is made".format(
                    stat.S_IMODE(facts.st_mode)))
            key = os.read(handle, 1024)
        except OSError as error:
            return self.refuse("could not be read ({})".format(error.strerror or error))
        finally:
            os.close(handle)
        if len(key) < INTERNAL_KEY_BYTES:
            return self.refuse("is too short: delete it, a new one is made")
        self.reported.clear()
        return key

    @staticmethod
    def signature(key, service, stamp):
        message = "omics-studio internal call v2\n{}\n{}".format(service, stamp)
        return hmac.new(key, message.encode("ascii"), hashlib.sha256).hexdigest()

    def header(self, service):
        """The header's value for a call to `service` made now, or None without a usable key."""
        internal_service(service)
        key = self.read()
        stamp = str(int(time.time()))
        return "{}.{}".format(stamp, self.signature(key, service, stamp)) if key else None

    def signed(self, value, service):
        """Whether `value` is a header signed with the key for `service` within INTERNAL_SECONDS of now."""
        match = re.fullmatch(r"([0-9]{1,12})\.([0-9a-f]{64})", value) if isinstance(value, str) else None
        if not match or abs(time.time() - int(match.group(1))) > INTERNAL_SECONDS:
            return False
        key = self.read()
        return bool(key) and hmac.compare_digest(self.signature(key, service, match.group(1)), match.group(2))


def internal_service(name):
    if name not in INTERNAL_SERVICES:
        raise ValueError("{!r} is not a service that takes internal calls: {}".format(name, ", ".join(INTERNAL_SERVICES)))
    return name


def is_trusted_internal(client_address, headers, key, service):
    """A request one backend sends `service` directly on this machine (not through the gateway), signed with `key` for it."""
    value = headers.get(INTERNAL_HEADER)
    if not service or not value or headers.get("X-Forwarded-For") is not None:
        return False
    try:
        address = ipaddress.ip_address(client_address)
    except ValueError:
        return False
    return any(address in network for network in THIS_MACHINE) and key.signed(value, service)


class Store:
    """<state>/auth/auth.sqlite3: sessions, access passwords, the sign-in log and settings."""

    def __init__(self, state_dir):
        self.state_dir = Path(state_dir)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.state_dir / "auth.sqlite3"
        self.lock = threading.Lock()
        with self.connect() as db:
            db.executescript(SCHEMA)

    def connect(self):
        db = sqlite3.connect(str(self.path), timeout=15)
        db.row_factory = sqlite3.Row
        return db

    # ---------- settings

    def settings(self):
        values = dict(DEFAULT_SETTINGS)
        with self.connect() as db:
            for row in db.execute("SELECT key, value FROM settings"):
                if row["key"] in values:
                    values[row["key"]] = json.loads(row["value"])
        if not values["admins"]:
            values["admins"] = [default_admin()]
        return values

    def update_settings(self, changes):
        limits = {"rememberDays": (1, 3650), "idleHours": (0.1, 720), "lockoutAttempts": (1, 1000),
                  "lockoutMinutes": (1, 10080), "minUid": (0, 1 << 31)}
        clean = {}
        for key, value in changes.items():
            if key not in DEFAULT_SETTINGS:
                raise ValueError("Unknown setting {}".format(key))
            if key == "disabledAccounts":  # set_account_disabled has the checks, and ends the sessions
                raise ValueError("Accounts are switched off one at a time, under {} accounts".format(server_label()))
            if isinstance(DEFAULT_SETTINGS[key], list):
                if isinstance(value, str):
                    value = [v for v in re.split(r"[\s,]+", value) if v]
                if not isinstance(value, list) or not all(re.fullmatch(r"[a-z_][a-z0-9_.-]{0,31}", str(v)) for v in value):
                    raise ValueError("{} must be a list of account names".format(key))
            else:
                value = float(value)
                low, high = limits[key]
                if not low <= value <= high:
                    raise ValueError("{} must be between {:g} and {:g}".format(key, low, high))
                if key in ("lockoutAttempts", "minUid"):
                    value = int(value)
            clean[key] = value
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")  # nobody switches an account off between this check and the write
            if "admins" in clean:
                blocked = set(clean["admins"] or [default_admin()]) & set(self.settings()["disabledAccounts"])
                if blocked:
                    raise ValueError("{} may not sign in: switch the account on under {} accounts first".format(
                        ", ".join(sorted(blocked)), server_label()))
            for key, value in clean.items():
                db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
        return self.settings()

    def set_account_disabled(self, user, disabled):
        """Switch a THOR account's sign-in off (its sessions end) or on again; returns how many live sessions ended."""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")  # two switches at the same time must not undo each other
            settings = self.settings()
            names = set(settings["disabledAccounts"])
            ended = 0
            if disabled:
                if user in settings["admins"]:
                    raise ValueError("{} is an administrator: take the account off the administrators first".format(user))
                names.add(user)
                ended = self.account_activity().get(user, {}).get("sessions", 0)
                db.execute("DELETE FROM sessions WHERE method = 'account' AND user = ?", (user,))
            else:
                names.discard(user)
            db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('disabledAccounts', ?)",
                       (json.dumps(sorted(names)),))
        return ended

    def end_account_sessions(self, barred):
        """End the sessions of the THOR accounts for which `barred(user)` is true; returns {account: sessions ended}."""
        with self.connect() as db:
            users = [r["user"] for r in db.execute("SELECT DISTINCT user FROM sessions WHERE method = 'account'")]
        users = [user for user in users if barred(user)]  # may ask a directory service: not while the database is open
        if not users:
            return {}
        with self.connect() as db:
            return {user: db.execute("DELETE FROM sessions WHERE method = 'account' AND user = ?", (user,)).rowcount
                    for user in users}

    def account_activity(self):
        """{THOR account: {"last": its last sign-in in the log or the sessions, "sessions": live ones}}."""
        with self.connect() as db:
            activity = {r["user"]: {"last": r["last"], "sessions": 0} for r in db.execute(
                "SELECT user, MAX(time) AS last FROM (SELECT user, time FROM log WHERE ok = 1 AND method = 'account' "
                "UNION ALL SELECT user, created FROM sessions WHERE method = 'account') GROUP BY user")}
        for s in self.sessions():
            if s["method"] == "account" and s["user"] in activity:
                activity[s["user"]]["sessions"] += 1
        return activity

    # ---------- sessions

    def create_session(self, user, method, remember, ip="", agent="", password_id=None):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.connect() as db:
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (token_hash(token), user, method, password_id, now, now, 1 if remember else 0, ip, agent[:300]))
        return token

    def session(self, token, touch=False):
        """The live session of a token as a dict, or None (expired ones are deleted)."""
        if not token:
            return None
        key = token_hash(token)
        now = time.time()
        settings = self.settings()
        with self.connect() as db:
            row = db.execute("SELECT s.*, p.label AS password_label, p.expires AS password_expires, "
                             "p.disabled AS password_disabled, p.id AS password_exists FROM sessions s "
                             "LEFT JOIN passwords p ON p.id = s.password_id WHERE s.token_hash = ?", (key,)).fetchone()
            if row is None:
                return None
            lifetime = settings["rememberDays"] * 86400 if row["remember"] else settings["idleHours"] * 3600
            dead = now - row["last_seen"] > lifetime
            if row["method"] == "account":  # also a sign-in that was under way when the account was switched off
                dead = dead or row["user"] in settings["disabledAccounts"]
            if row["method"] == "password":
                dead = dead or not row["password_exists"] or row["password_disabled"] or \
                    (row["password_expires"] is not None and now > row["password_expires"])
            if dead:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (key,))
                return None
            if touch and now - row["last_seen"] > TOUCH_SECONDS:
                db.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (now, key))
        record = dict(row)
        record["admin"] = record["method"] == "account" and record["user"] in settings["admins"]
        record["expires"] = record["last_seen"] + lifetime
        return record

    def delete_session(self, token=None, key=None):
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (key or token_hash(token or ""),))

    def sessions(self):
        settings = self.settings()
        with self.connect() as db:
            rows = [dict(r) for r in db.execute(
                "SELECT s.token_hash, s.user, s.method, s.created, s.last_seen, s.remember, s.ip, s.agent, "
                "p.label AS password_label FROM sessions s LEFT JOIN passwords p ON p.id = s.password_id "
                "ORDER BY s.last_seen DESC")]
        now = time.time()
        out = []
        for r in rows:
            lifetime = settings["rememberDays"] * 86400 if r["remember"] else settings["idleHours"] * 3600
            if now - r["last_seen"] <= lifetime:
                r["id"] = r.pop("token_hash")[:16]  # enough to name it, not to use it
                r["expires"] = r["last_seen"] + lifetime
                out.append(r)
        return out

    def delete_session_by_id(self, short_id):
        if not re.fullmatch(r"[0-9a-f]{16}", short_id or ""):
            raise ValueError("Unknown session")
        with self.connect() as db:
            return db.execute("DELETE FROM sessions WHERE substr(token_hash, 1, 16) = ?", (short_id,)).rowcount

    # ---------- access passwords

    def add_password(self, label, password, expires=None, note=""):
        label = (label or "").strip()[:80]
        if not label:
            raise ValueError("Give the access password a name")
        if len(password or "") < 8:
            raise ValueError("Access passwords need at least 8 characters")
        if expires is not None and expires <= time.time():
            raise ValueError("The expiry date is in the past")
        salt = secrets.token_hex(16)
        digest = password_digest(password, salt)
        with self.connect() as db:
            for row in db.execute("SELECT id, salt, hash FROM passwords"):
                if hmac.compare_digest(password_digest(password, row["salt"]), row["hash"]):
                    raise ValueError("This access password is already in use")
            password_id = secrets.token_hex(6)
            db.execute("INSERT INTO passwords (id, label, salt, hash, created, expires, note) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (password_id, label, salt, digest, time.time(), expires, (note or "")[:300]))
        return password_id

    def passwords(self):
        now = time.time()
        with self.connect() as db:
            rows = [dict(r) for r in db.execute(
                "SELECT p.id, p.label, p.created, p.expires, p.disabled, p.last_used, p.uses, p.note, "
                "(SELECT COUNT(*) FROM sessions s WHERE s.password_id = p.id) AS sessions FROM passwords p "
                "ORDER BY p.created DESC")]
        for r in rows:
            r["state"] = "disabled" if r["disabled"] else "expired" if r["expires"] and now > r["expires"] else "active"
        return rows

    def update_password(self, password_id, disabled=None, expires="keep", label=None, note=None):
        with self.connect() as db:
            if db.execute("SELECT 1 FROM passwords WHERE id = ?", (password_id,)).fetchone() is None:
                raise ValueError("Unknown access password")
            if disabled is not None:
                db.execute("UPDATE passwords SET disabled = ? WHERE id = ?", (1 if disabled else 0, password_id))
            if expires != "keep":
                db.execute("UPDATE passwords SET expires = ? WHERE id = ?", (expires, password_id))
            if label is not None and label.strip():
                db.execute("UPDATE passwords SET label = ? WHERE id = ?", (label.strip()[:80], password_id))
            if note is not None:
                db.execute("UPDATE passwords SET note = ? WHERE id = ?", (note[:300], password_id))

    def delete_password(self, password_id):
        with self.connect() as db:
            db.execute("DELETE FROM sessions WHERE password_id = ?", (password_id,))
            return db.execute("DELETE FROM passwords WHERE id = ?", (password_id,)).rowcount

    def match_password(self, password):
        """The live access password matching `password` (dict), or None."""
        now = time.time()
        with self.connect() as db:
            for row in db.execute("SELECT * FROM passwords WHERE disabled = 0"):
                if row["expires"] is not None and now > row["expires"]:
                    continue
                if hmac.compare_digest(password_digest(password, row["salt"]), row["hash"]):
                    db.execute("UPDATE passwords SET last_used = ?, uses = uses + 1 WHERE id = ?", (now, row["id"]))
                    return dict(row)
        return None

    # ---------- the sign-in log and lockout

    def log(self, ip, user, method, ok, detail=""):
        with self.connect() as db:
            db.execute("INSERT INTO log VALUES (?, ?, ?, ?, ?, ?)", (time.time(), ip, user, method, 1 if ok else 0, detail[:200]))
            db.execute("DELETE FROM log WHERE time < ?", (time.time() - 180 * 86400,))

    def recent_log(self, limit=300):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM log ORDER BY time DESC LIMIT ?", (limit,))]

    def log_stats(self):
        """(rows, time of the oldest) of the sign-in log."""
        with self.connect() as db:
            rows, first = db.execute("SELECT COUNT(*), MIN(time) FROM log").fetchone()
        return rows, first

    def clear_log(self, before=None):
        """Remove the sign-in log (only rows older than `before` when given); returns how many rows went. Lockouts
        count failed attempts in this log, so clearing it also ends them."""
        with self.connect() as db:
            if before is None:
                removed = db.execute("DELETE FROM log").rowcount
            else:
                removed = db.execute("DELETE FROM log WHERE time < ?", (before,)).rowcount
        with self.connect() as db:
            db.execute("VACUUM")
        return removed

    def locked(self, ip, user=None):
        """Seconds until a locked address (or account) may try again; 0 when it is not locked."""
        settings = self.settings()
        window = settings["lockoutMinutes"] * 60
        since = time.time() - window
        with self.connect() as db:
            checks = [("ip = ?", ip)] + ([("user = ?", user)] if user else [])
            wait = 0
            for clause, value in checks:
                rows = db.execute("SELECT time FROM log WHERE ok = 0 AND time > ? AND {} ORDER BY time DESC".format(clause),
                                  (since, value)).fetchall()
                last_ok = db.execute("SELECT MAX(time) FROM log WHERE ok = 1 AND {}".format(clause), (value,)).fetchone()[0] or 0
                failures = [r["time"] for r in rows if r["time"] > last_ok]
                if len(failures) >= settings["lockoutAttempts"]:
                    wait = max(wait, int(failures[settings["lockoutAttempts"] - 1] + window - time.time()) + 1)
        return max(0, wait)


class Gate:
    """What a backend asks for each request: who is signed in (cached), or None. `service`: the backend's name, one of
    INTERNAL_SERVICES; without it the backend takes no internal calls."""

    def __init__(self, state_dir, service=None):
        self.service = None if service is None else internal_service(service)
        self.store = Store(state_dir)
        self.key = InternalKey(state_dir)
        self.key.create()
        self.cache = {}
        self.lock = threading.Lock()

    def internal_headers(self, service):
        """The header of a call to `service`, another backend on this machine: make it for each call. Only for that
        backend's configured address, never for one someone gave, nor along a redirect (urllib: add_unredirected_header).
        {} without a usable key: the other backend then answers 401."""
        internal_service(service)
        self.key.create()
        value = self.key.header(service)
        return {INTERNAL_HEADER: value} if value else {}

    def identity(self, headers, client_address):
        if is_trusted_internal(client_address, headers, self.key, self.service):
            return {"user": "(internal)", "method": "internal", "admin": False}
        token = cookie_token(headers.get("Cookie"))
        if not token:
            return None
        now = time.time()
        with self.lock:
            hit = self.cache.get(token)
            if hit and now - hit[0] < CACHE_SECONDS:
                return hit[1]
        try:
            record = self.store.session(token, touch=True)
        except sqlite3.Error:
            record = hit[1] if hit else None  # a busy database: keep the last answer
        identity = {"user": record["user"], "method": record["method"], "admin": record["admin"],
                    "label": record.get("password_label")} if record else None
        with self.lock:
            if len(self.cache) > 5000:
                self.cache.clear()
            self.cache[token] = (now, identity)
        return identity


def gate_from_environment():
    """The Gate of OMICS_CANVAS_AUTH (the auth state folder), or None when sign-in is not required."""
    folder = os.environ.get("OMICS_CANVAS_AUTH", "").strip()
    return Gate(folder) if folder else None


def wants_html(method, headers):
    return method in ("GET", "HEAD") and "text/html" in (headers.get("Accept") or "")


def login_location(next_path):
    from urllib.parse import quote
    return "/auth/login?next=" + quote(next_path or "/", safe="")


def main(arguments):
    if not 2 <= len(arguments) <= 3 or arguments[0] != "internal-header" or arguments[1] not in INTERNAL_SERVICES:
        print("usage: python3 sessions.py internal-header {} [auth state folder; default: state/auth beside auth/]".format(
            "|".join(INTERNAL_SERVICES)), file=sys.stderr)
        return 2
    folder = arguments[2] if len(arguments) > 2 else Path(__file__).resolve().parent.parent / "state" / "auth"
    value = InternalKey(folder).header(arguments[1])  # the services make the key, this only uses it
    if not value:
        return 1
    print("{}: {}".format(INTERNAL_HEADER, value))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
