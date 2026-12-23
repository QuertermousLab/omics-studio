"""Folders of a lab server for the pages' folder picker: what a folder holds, and the server's storage as shortcuts.

server.py imports this module for the machine it runs on, and sends this same file to python3 on another server
(run_on), in the account the person gave: they see what their job will see. One command per request, whatever the
folder holds; it always ends: a storage that does not answer costs a few seconds, not the request.

Without an account everything here runs in this service's account, or in the one set for another server, so it shows and
accepts only what is open to everyone there: folders below its network mounts (open_mount, open_to_all,
open_folder), never homes, system disks or temporary folders. A download's script runs open_folder again as it starts.

Names go through JSON in ASCII with surrogateescape: spaces, quotes, line breaks and bytes that are not UTF-8 arrive
as they are. Standard library only, Python 3.6+ (it runs on every lab server).
"""

import json
import os
import pwd
import re
import shutil
import stat
import sys
import threading
import time

LIMIT = 3000          # entries shown
SCAN_LIMIT = 200000   # names looked at
MARK = "WB-FOLDERS "  # before the answer: a login may print things first

NETWORK = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "glusterfs", "fuse.glusterfs", "lustre", "beegfs", "ceph", "gpfs",
           "fuse.sshfs", "afs"}
DISKS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "jfs", "f2fs"}
BIG_DISK = 200 * 10**9
# mounts here belong to the system or to one person (automounts in homes); /home itself is the account's own shortcut
NOT_STORAGE = re.compile(r"/(?:$|(?:home|root|boot|run|var|snap|proc|sys|dev|usr|etc|tmp)(?:/|$))")


KEEP_FREE = 0.05  # of a volume: downloads without an account leave at least this much
REFUSED = 64      # the exit code of a script that open_folder stopped


def looks_writable(folder):
    """Whether this account can probably create files in `folder`, for the folder picker's note; nothing is written.
    The lab's Synology NFSv4 servers (/nfs/Zeus, /nfs/boz) answer os.access with "no" for folders where writing works,
    so after a "no" the folder's owner, group and mode decide. The Check button tries for real."""
    if os.access(folder, os.W_OK | os.X_OK):
        return True
    try:
        info = os.stat(folder)
        if os.statvfs(folder).f_flag & os.ST_RDONLY:
            return False
    except OSError:
        return False
    if info.st_uid == os.geteuid():
        bits = info.st_mode >> 6
    elif info.st_gid == os.getegid() or info.st_gid in os.getgroups():
        bits = info.st_mode >> 3
    else:
        bits = info.st_mode
    return bits & 3 == 3  # write and enter


def in_time(fn, items, seconds, workers=16):
    """{item: fn(item)} of the items that answered within `seconds`. A call that hangs (a storage that is down) holds
    only its own thread."""
    todo, done, lock = list(items), {}, threading.Lock()
    if not todo:
        return done
    end = time.time() + seconds

    def work():
        while time.time() < end:
            with lock:
                if not todo:
                    return
                item = todo.pop()
            try:
                value = fn(item)
            except OSError:
                value = None
            with lock:
                done[item] = value

    threads = [threading.Thread(target=work, daemon=True) for _ in range(min(workers, len(todo)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(0, end - time.time()))
    with lock:
        return dict(done)


def list_folder(path, files=False, limit=LIMIT, wait=8, leads_to=None):
    """{path, parent, entries: [{name, dir, size}], writable, truncated}: the folders (and files) of `path`, without
    hidden ones. OSError when it cannot be read. leads_to: tells whether a link (its path) counts as a folder."""
    p = os.path.realpath(path)
    leads_to = leads_to or (lambda link: stat.S_ISDIR(os.stat(link).st_mode))
    dirs, plain, links, truncated = [], [], [], False
    with os.scandir(p) as it:
        for n, e in enumerate(it):
            if n >= SCAN_LIMIT:
                truncated = True
                break
            if e.name.startswith("."):
                continue
            try:
                if e.is_symlink():
                    links.append(e.name)
                elif e.is_dir(follow_symlinks=False):
                    dirs.append(e.name)
                elif files:
                    plain.append(e.name)
            except OSError:
                continue
    # where links lead: asked together, as one of them may lead to a storage that does not answer (kept, as a folder)
    kinds = in_time(lambda name: leads_to(os.path.join(p, name)), links, wait)
    for name in links:
        kind = kinds.get(name, True)
        if kind:
            dirs.append(name)
        elif kind is False and files:
            plain.append(name)
    shown = [(True, n) for n in sorted(dirs, key=str.lower)] + [(False, n) for n in sorted(plain, key=str.lower)]
    truncated = truncated or len(shown) > limit
    shown = shown[:limit]
    sizes = in_time(lambda name: os.stat(os.path.join(p, name)).st_size, [n for d, n in shown if not d], wait)
    parent = os.path.dirname(p)
    return {"path": p, "parent": parent if parent != p else None, "writable": looks_writable(p), "truncated": truncated,
            "entries": [{"name": n, "dir": d, "size": None if d else sizes.get(n)} for d, n in shown]}


def mount_table(mounts):
    """{path: (source, type)} of the text of /proc/mounts."""
    table = {}
    for line in mounts.splitlines():
        parts = line.split(" ")
        if len(parts) < 3:
            continue
        source, path = (re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), x) for x in parts[:2])
        table[path] = (source, parts[2])  # a later mount on the same path covers the earlier one
    return table


def read_mounts():
    with open("/proc/self/mounts", encoding="utf-8", errors="surrogateescape") as f:
        return f.read()


def storage_mounts(mounts):
    """[{path, kind: "network" | "disk", source}] of the storage in a mount table (the text of /proc/mounts): network
    mounts and disks, once each (the shortest path), without system mounts, snaps, automounter entries and homes."""
    table = mount_table(mounts)
    out, seen = [], set()
    for path in sorted(table, key=lambda p: (len(p), p)):
        source, kind = table[path]
        network = kind in NETWORK
        if NOT_STORAGE.match(path) or source in seen or not (
                network or kind == "zfs" or (kind in DISKS and source.startswith("/dev/") and not source.startswith("/dev/loop"))):
            continue
        seen.add(source)
        out.append({"path": path, "kind": "network" if network else "disk", "source": source})
    return sorted(out, key=lambda m: (m["kind"] == "disk", m["path"].lower()))


def space(path):
    s = os.statvfs(path)
    return s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize


def places(wait=3):
    """Shortcuts: [{path, kind: "home" | "nfs" | "network" | "disk", total, free}] (total: None when it does not answer)."""
    try:
        mounts = storage_mounts(read_mounts())
    except OSError:
        mounts = []
    sizes = in_time(space, [m["path"] for m in mounts], wait)
    out = [{"path": os.path.expanduser("~"), "kind": "home"}]
    if in_time(os.listdir, ["/nfs"], wait).get("/nfs"):
        out.append({"path": "/nfs", "kind": "nfs"})
    for m in mounts:
        total, free = sizes.get(m["path"]) or (None, None)
        if m["kind"] == "network" or (total or 0) >= BIG_DISK:
            out.append({"path": m["path"], "kind": m["kind"], "total": total, "free": free})
    return out


# ---------------------------------------------------------------- what is open to everyone (no account given)

def below(path, folder):
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def open_mount(path, table):
    """The network mount that holds `path` (a real path), or None: a system disk, a temporary folder, a mount in a home."""
    mount = max((m for m in table if below(path, m)), key=len, default=None)
    return mount if mount and table[mount][1] in NETWORK and not NOT_STORAGE.match(mount) else None


def homes():
    """The people's home folders (and this account's own), by their real paths too: some are links or on a storage."""
    found = {os.path.normpath(p.pw_dir) for p in pwd.getpwall()
             if p.pw_uid >= 1000 and p.pw_dir.count("/") > 1 and p.pw_dir != "/nonexistent"}
    found.add(os.path.expanduser("~"))
    real = in_time(os.path.realpath, found, 3)
    return found | {r for r in real.values() if r}


def closed_part(path, mount):
    """The first folder from `mount` down to `path` that others cannot enter, or None. From the top, so that nothing is
    said about what a closed folder holds."""
    p = mount
    for part in [""] + [x for x in path[len(mount):].split("/") if x]:
        p = os.path.join(p, part) if part else p
        if not os.stat(p).st_mode & stat.S_IXOTH:
            return p
    return None


def open_to_all(path, table, home_folders):
    """Whether everyone on the server can read the folder `path` (a real path): on a network mount that everyone can
    write to, each folder down to it open to others."""
    mount = open_mount(path, table)
    if not mount or any(below(path, h) for h in home_folders) or not os.stat(mount).st_mode & stat.S_IWOTH or closed_part(path, mount):
        return False
    mode = os.stat(path).st_mode
    return stat.S_ISDIR(mode) and bool(mode & stat.S_IROTH)


def in_roots(path, roots):
    return not roots or any(below(path, r.rstrip("/")) for r in roots)


def list_open(path, roots=()):
    """list_folder() for someone without an account here: folders only, and only where everyone can look (roots: below
    these folders only). "" or a root itself: the open storages, as folders."""
    if not path or path.rstrip("/") in [r.rstrip("/") for r in roots]:
        return {"path": "", "parent": None, "writable": False, "truncated": False,
                "entries": [{"name": p["path"].lstrip("/"), "dir": True, "size": None} for p in open_places(roots)]}
    p = os.path.realpath(path)
    table, home_folders = mount_table(read_mounts()), homes()
    if not in_roots(p, roots) or not open_to_all(p, table, home_folders):
        return {"problem": "closed"}
    r = list_folder(p, leads_to=lambda link: open_to_all(os.path.realpath(link), table, home_folders))
    if p in table:
        r["parent"] = ""
    r["writable"] = bool(os.stat(p).st_mode & stat.S_IWOTH)
    return r


def open_places(roots=(), wait=3):
    """places() for someone without an account here."""
    table, home_folders = mount_table(read_mounts()), homes()
    mounts = [m["path"] for m in storage_mounts(read_mounts()) if m["kind"] == "network" and in_roots(m["path"], roots)]
    opened = in_time(lambda p: open_to_all(p, table, home_folders), mounts, wait)
    sizes = in_time(space, [p for p in mounts if opened.get(p)], wait)
    return [{"path": p, "kind": "network", "total": (sizes.get(p) or (None,))[0], "free": (sizes.get(p) or (None, None))[1]}
            for p in mounts if opened.get(p)]


def open_folder(path, need=0):
    """Whether a download of `need` bytes without an account may write to the folder `path` (made if missing):
    {refused: why or None, exists, base: its nearest existing folder, total, free, home: this account's, home_open: whether
    everyone can write there}. The nearest existing folder must be one everyone can write to, on a network mount, reached through no link."""
    out = {"refused": None, "exists": os.path.lexists(path), "home": os.path.realpath(os.path.expanduser("~"))}
    if not path.startswith("/") or path == "/" or os.path.normpath(path) != path or path.startswith("//"):
        return dict(out, refused="{} is not a plain full path".format(path))
    base = path
    while base != "/" and not os.path.lexists(base):
        base = os.path.dirname(base)
    out["base"] = base
    real = os.path.realpath(base)
    if real != base:
        other = os.path.normpath(real + path[len(base):])
        return dict(out, refused="{} is reached through a symbolic link: give its real path, {}".format(path, other))
    info = os.lstat(base)
    if not stat.S_ISDIR(info.st_mode):
        return dict(out, refused="{} is not a folder".format(base))
    mount = open_mount(base, mount_table(read_mounts()))
    if not mount:
        return dict(out, refused="{} is not on a network storage of this server".format(base))
    closed = closed_part(base, mount)
    if closed:
        return dict(out, refused="{} is not open to everyone".format(closed))
    if any(below(base, h) for h in homes()):
        return dict(out, refused="{} is in a home folder".format(base))
    if not info.st_mode & stat.S_IWOTH:
        return dict(out, refused="{} is not a shared folder (one everyone can write to)".format(base))
    out["home_open"] = bool(os.stat(out["home"]).st_mode & stat.S_IWOTH)
    out["total"], out["free"] = space(base)
    return dict(out, refused=too_full(out["total"], out["free"], need))


def too_full(total, free, need):
    """Why a download of `need` bytes without an account does not fit (it leaves KEEP_FREE of the volume), or None."""
    if free - need >= KEEP_FREE * total:
        return None
    return "only {:.1f} TB of {:.1f} TB are free there{}: downloads without an account leave at least {:.0f} % free".format(
        free / 1e12, total / 1e12, " and this one has {:.1f} TB".format(need / 1e12) if need >= 5e10 else "", KEEP_FREE * 100)


# ---------------------------------------------------------------- a download without an account: never over a file
#
# Such a download works in <root>/.wb-incoming, a folder it made itself (mode 700 where the storage keeps modes) and has
# entered, so that no name anyone puts in the shared root is one it writes to. Its files get their names in the root at
# the end with link(2), which fails when the name is taken. Nothing in the root is opened for writing, renamed or deleted.

INCOMING = ".wb-incoming"


def begin(planned):
    """As the script starts, in <root>/.wb-incoming: a message when this download cannot go on without touching what is
    not its own, or None. planned: [[path, bytes or None]]."""
    own = os.stat(".").st_uid
    for top, dirs, names in os.walk("."):
        for name in dirs + names:
            p = os.path.join(top, name)
            info = os.lstat(p)
            if stat.S_ISLNK(info.st_mode) or info.st_uid != own or (stat.S_ISREG(info.st_mode) and info.st_nlink > 1):
                return "{}/{} was not put there by this download: remove it, or choose a new Subfolder".format(INCOMING, p[2:])
    root = os.open("..", os.O_RDONLY | os.O_DIRECTORY)
    there = set(os.listdir(root))  # in a new folder nothing: no question per file
    for path, size in planned:
        if path.split("/", 1)[0] not in there:
            continue
        try:
            info = os.stat(path, dir_fd=root, follow_symlinks=False)
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode) or (size is not None and info.st_size != size):
            return "{} exists already and is not what this download would write: nothing was changed. Choose a new Subfolder".format(path)
    return None


def folder_in(root, parts):
    """A descriptor of the folder root/parts, made when missing, through no link."""
    fd = os.dup(root)
    for part in parts:
        try:
            os.mkdir(part, 0o777, dir_fd=fd)
        except FileExistsError:
            pass
        try:
            step = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
        fd = step
    return fd


def same_file(a, b, b_dir):
    """Whether the file a and the regular file b (in the folder b_dir) have the same content."""
    try:
        fd = os.open(b, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=b_dir)
    except OSError:
        return False
    with os.fdopen(fd, "rb") as g, open(a, "rb") as f:
        info = os.fstat(g.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size != os.fstat(f.fileno()).st_size:
            return False
        while True:
            x, y = f.read(4 << 20), g.read(4 << 20)
            if x != y:
                return False
            if not x:
                return True


def place_file(path, name, folder):
    """Give the file `path` the name `name` in `folder` (a descriptor); FileExistsError when it is taken."""
    try:
        os.link(path, name, dst_dir_fd=folder, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError:  # a storage without hard links: a copy into a file that must be new
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=folder)
        with os.fdopen(fd, "wb") as g, open(path, "rb") as f:
            info = os.fstat(f.fileno())
            shutil.copyfileobj(f, g, 4 << 20)
            g.flush()
            os.utime(g.fileno(), ns=(info.st_atime_ns, info.st_mtime_ns))
    os.unlink(path)


def publish(final, tag, skip=(), kept=False):
    """In <root>/.wb-incoming, at the end: every file there gets its place in the root. Returns the problems. A name that
    is taken: the same content is left as it is; otherwise the file stays and this download's gets the name with .<tag>."""
    problems, done, same = [], 0, 0
    root = os.open("..", os.O_RDONLY | os.O_DIRECTORY)
    if not os.path.isdir(final) or not os.path.samestat(os.fstat(root), os.lstat(final)):
        return ["{} was moved or replaced while the download ran: its files are in {} of that folder".format(final, INCOMING)]
    for top, dirs, names in os.walk("."):
        dirs[:] = [d for d in dirs if not d.startswith(".wb-")]
        folder = why = None  # opened for its first file
        for name in sorted(names):
            path = os.path.join(top, name)
            if path in skip or name.endswith(".md5-mismatch"):
                continue
            rel = path[2:]
            if os.path.islink(path):
                problems.append("{} is a symbolic link of the source: left out".format(rel))
                os.unlink(path)
                continue
            if folder is None and why is None:
                try:
                    folder = folder_in(root, [p for p in top.split("/") if p != "."])
                except OSError as error:
                    why = error.strerror
            if folder is None:
                problems.append("{}: its folder cannot be made ({}); the file is in {}".format(rel, why, INCOMING))
                continue
            try:
                place_file(path, name, folder)
                done += 1
            except FileExistsError:
                if same_file(path, name, folder):
                    os.unlink(path)
                    same += 1
                    continue
                other = "{}.{}".format(name, tag)
                try:
                    place_file(path, other, folder)
                    problems.append("{} was there already and is another file: it was left alone, this download's is {}".format(rel, other))
                except OSError as error:
                    problems.append("{}: {}; the file is in {}".format(rel, error.strerror, INCOMING))
            except OSError as error:
                problems.append("{}: {}; the file is in {}".format(rel, error.strerror, INCOMING))
        if folder is not None:
            os.close(folder)
    print("Files moved to {}: {}{}".format(final, done, ", {} were there already".format(same) if same else ""), flush=True)
    if not done and not same and not problems and not kept:
        problems.append("nothing was downloaded (is the address or the selection right?)")
    for top, _dirs, _names in os.walk(".", topdown=False):
        if top != ".":
            try:
                os.rmdir(top)
            except OSError:
                pass
    try:
        os.rmdir("../" + INCOMING)
    except OSError:
        pass  # what did not arrive completely is kept for the next run
    return problems


def lines_of(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as f:
            return f.read().splitlines()
    except OSError:
        return []


def answer(path, files=False, want_places=False, wait=15, open_only=False, roots=()):
    """The picker's answer: {listing} or {problem, path}, and {places} when wanted (also when the folder is a problem).
    open_only: for someone without an account here (list_open)."""
    out, listing = {}, {}

    def look():
        try:
            if open_only:
                listing.update(list_open(path, roots))
            else:
                listing.update(list_folder(path or os.path.expanduser("~"), files))
        except PermissionError:
            listing["problem"] = "denied"
        except FileNotFoundError:
            listing["problem"] = "missing"
        except NotADirectoryError:
            listing["problem"] = "file"
        except (OSError, ValueError) as error:
            listing["problem"] = str(getattr(error, "strerror", None) or error)

    thread = threading.Thread(target=look, daemon=True)
    thread.start()
    if want_places:
        out["places"] = open_places(roots) if open_only else places()
    thread.join(wait)
    out.update(dict(listing) if listing else {"problem": "timeout"})
    if "problem" in out:
        out["path"] = path
    return out


def source_text():
    with open(os.path.abspath(__file__), encoding="utf-8") as f:
        return f.read()


def ask(target, request):
    """This file's answer to a request on another server (a remote.Target), in the target's account."""
    import shlex  # not needed where this file runs through python3 -
    import remote
    path = request.get("path")
    code, out, err = target.run("timeout -k 3 30 python3 -I - {}".format(shlex.quote(json.dumps(request))),
                                input=source_text().encode("utf-8"), timeout=50)
    line = next((l for l in reversed(out.splitlines()) if l.startswith(MARK)), None)
    if line is None:
        if code in (124, 137):
            return {"problem": "timeout", "path": path}
        raise remote.RemoteError("{}: {}".format(target.describe(), (err or out).strip()[-300:] or "no answer (exit {})".format(code)))
    return json.loads(line[len(MARK):])


def run_on(target, path, files=False, want_places=False, open_only=False):
    """answer() on another server."""
    return ask(target, {"path": path, "files": bool(files), "places": bool(want_places), "open": bool(open_only)})


def try_folder(path, need=0):
    """open_folder(), a storage that does not answer or cannot be read being a reason to refuse."""
    try:
        return open_folder(path, need)
    except OSError as error:
        return {"refused": "{}: {}".format(path, error.strerror or error)}


def open_folder_on(target, path, need=0):
    """open_folder() on another server; what cannot be tested is refused."""
    r = ask(target, {"write": path, "need": int(need or 0), "path": path})
    if "refused" not in r:
        r["refused"] = "{} did not answer in time: its storage may be down".format(path)
    return r


def main(request, folder=""):
    if "planned" in request:  # the download's script, as it starts: planned.json is in its job folder
        with open(request["planned"], encoding="utf-8") as f:
            refused = begin(json.load(f))
        if refused:
            print("FAILED: {}".format(refused), file=sys.stderr, flush=True)
        return REFUSED if refused else 0
    if "publish" in request:  # and at its end; folder: its WB_TMP
        skip = set(lines_of(folder + "/incomplete")) - set(lines_of(folder + "/complete"))
        problems = publish(request["publish"], request["tag"], skip, bool(lines_of(folder + "/kept") or lines_of(folder + "/failed")))
        with open(folder + "/failed", "a", encoding="utf-8", errors="surrogateescape") as f:
            f.writelines(p + "\n" for p in problems)
        for p in problems:
            print("FAILED: {}".format(p).encode("utf-8", "replace").decode(), file=sys.stderr, flush=True)
        return 0
    if "write" in request:
        r = try_folder(request["write"], request.get("need") or 0)
        if request.get("script"):  # the download's script, as it starts
            if r["refused"]:
                print("FAILED: {}".format(r["refused"]), file=sys.stderr, flush=True)
            return REFUSED if r["refused"] else 0
        print(MARK + json.dumps(r), flush=True)
        return 0
    print(MARK + json.dumps(answer(request["path"], request["files"], request["places"], open_only=request.get("open", False))), flush=True)
    return 0


if __name__ == "__main__":
    os._exit(main(json.loads(sys.argv[1]), *sys.argv[2:]))  # not waiting for a thread that hangs
