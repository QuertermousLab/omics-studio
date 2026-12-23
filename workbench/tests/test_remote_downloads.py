"""Downloads on any server: who may run, look and check where; the folder picker's answers; what a download needs; and
downloads without an account, which never replace a file, never show a key, stay out of homes and leave space free.

The jobs run for real on this machine, also those of the "other server": its commands are run here, in a temporary home,
with a wget that writes known files (no network is needed).
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import download  # noqa: E402
import folders  # noqa: E402
import jobs  # noqa: E402
import remote  # noqa: E402
import server  # noqa: E402

ADMIN, GUEST = {"user": "boss", "admin": True}, {"user": "guest", "admin": False}

MOUNTS = """proc /proc proc rw 0 0
/dev/mapper/vg-root / ext4 rw,relatime 0 0
tmpfs /dev/shm tmpfs rw 0 0
/dev/loop3 /snap/core/17284 squashfs ro 0 0
/dev/sdb1 /boot/efi vfat rw 0 0
/dev/sda /data ext4 rw 0 0
/dev/mapper/scratch /scratch ext4 rw 0 0
/dev/mapper/scratch /home ext4 rw 0 0
systemd-1 /proc/sys/fs/binfmt_misc autofs rw 0 0
/etc/auto.people /home/ann/BIG autofs rw 0 0
192.0.2.1:/volume1/BIG /BIG nfs4 rw,vers=4.1 0 0
192.0.2.1:/volume1/BIG /home/ann/BIG nfs4 rw 0 0
192.0.2.2:/volume1/Two\\040Words /mnt/two\\040words nfs4 rw 0 0
/etc/auto.nfs /nfs/lazy autofs rw 0 0
192.0.2.3:/volume2/M /M nfs4 rw 0 0
192.0.2.3:/volume2/M /M nfs rw 0 0
portal /run/user/1000/doc fuse.portal rw 0 0
"""


class Picker(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-folders-")
        self.root = os.path.realpath(self.tmp)

    def tearDown(self):
        subprocess.run(["chmod", "-R", "u+rwx", self.tmp])
        shutil.rmtree(self.tmp)

    def test_hostile_names(self):
        names = [b"plain", b"two  words", b"it's \"quoted\" $(touch x) `y`;&|", b"line\nbreak", b"tab\there", b"\xff\xfenot-utf8",
                 "é中文".encode(), b"-rf", b"WB-FOLDERS {}"]
        for n in names:
            os.mkdir(os.path.join(os.fsencode(self.root), n))
        Path(self.root, "file.txt").write_text("12345")
        Path(self.root, ".hidden").mkdir()
        os.symlink("plain", os.path.join(self.root, "link"))
        os.symlink("nowhere", os.path.join(self.root, "broken"))
        here = remote.Target({"name": "x", "host": "127.0.0.1"})
        for files in (False, True):
            r = folders.run_on(here, self.root, files)  # through a shell, python3 - and JSON, as on another server
            self.assertEqual(r, folders.list_folder(self.root, files))
            self.assertEqual({os.fsencode(e["name"]) for e in r["entries"] if e["dir"]}, set(names) | {b"link"})
            self.assertEqual([e for e in r["entries"] if not e["dir"]], [{"name": "file.txt", "dir": False, "size": 5}] if files else [])
        for n in names:  # and into each of them
            p = os.path.join(self.root, os.fsdecode(n))
            self.assertEqual(folders.run_on(here, p)["path"], p)
        self.assertFalse(os.path.exists(os.path.join(self.root, "x")))

    def test_problems_and_limits(self):
        for i in range(12):
            Path(self.root, "d%02d" % i).mkdir()
        with mock.patch.object(folders, "LIMIT", 5):
            r = folders.list_folder(self.root, limit=5)
        self.assertTrue(r["truncated"])
        self.assertEqual(len(r["entries"]), 5)
        Path(self.root, "f").write_text("")
        self.assertEqual(folders.answer(self.root + "/none")["problem"], "missing")
        self.assertEqual(folders.answer(self.root + "/f")["problem"], "file")
        if os.geteuid():
            os.chmod(self.root + "/d00", 0)
            self.assertEqual(folders.answer(self.root + "/d00")["problem"], "denied")

    def test_a_storage_that_hangs(self):
        started = time.time()
        with mock.patch.object(folders, "list_folder", side_effect=lambda *a, **k: time.sleep(20)):
            r = folders.answer("/x", want_places=True, wait=0.5)
        self.assertEqual(r["problem"], "timeout")
        self.assertIn("places", r)
        self.assertLess(time.time() - started, 10)
        got = folders.in_time(lambda x: time.sleep(20) if x == "bad" else x.upper(), ["a", "bad", "b"], 0.5)
        self.assertEqual(got, {"a": "A", "b": "B"})

    def test_mount_table(self):
        self.assertEqual([(m["path"], m["kind"]) for m in folders.storage_mounts(MOUNTS)],
                         [("/BIG", "network"), ("/M", "network"), ("/mnt/two words", "network"), ("/data", "disk"), ("/scratch", "disk")])
        table = folders.mount_table(MOUNTS)
        for path, mount in (("/BIG/a/b", "/BIG"), ("/M", "/M"), ("/BIGGER", None), ("/", None), ("/tmp/x", None), ("/data/x", None),
                            ("/dev/shm/x", None), ("/home/ann/BIG/x", None), ("/nfs/lazy", None), ("/home/ann", None)):
            self.assertEqual(folders.open_mount(path, table), mount, path)


def tmp_type(path):
    table = folders.mount_table(folders.read_mounts())
    return table[max((m for m in table if folders.below(path, m)), key=len)][1]


class OpenFolders(unittest.TestCase):
    """What someone without an account may see and write to; the temporary folder stands for a network mount."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-open-")
        self.root = os.path.realpath(self.tmp)
        self.mount, self.home = self.root + "/BIG", self.root + "/people/ann"
        for p, mode in ((self.mount, 0o777), (self.mount + "/lab", 0o777), (self.mount + "/read", 0o755), (self.mount + "/closed", 0o700),
                        (self.mount + "/closed/in", 0o777), (self.mount + "/annhome", 0o777), (self.home, 0o777), (self.root + "/disk", 0o777)):
            os.makedirs(p)
            os.chmod(p, mode)
        Path(self.mount, "lab", "secret-name.txt").write_text("")
        os.symlink(self.root + "/disk", self.mount + "/lab/out")
        os.symlink(self.mount + "/read", self.mount + "/lab/in")
        os.symlink(self.mount, self.root + "/alias")
        table = "/dev/sda / ext4 rw 0 0\n192.0.2.1:/BIG {} nfs4 rw 0 0\n".format(self.mount)
        self.patches = [mock.patch.object(folders, "read_mounts", lambda: table), mock.patch.object(folders, "NOT_STORAGE", re.compile(r"/$")),
                        mock.patch.object(folders, "homes", lambda: {self.home, self.mount + "/annhome"})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp)

    def test_browsing(self):
        see = lambda p: folders.answer(p, files=True, open_only=True)
        r = see(self.mount + "/lab")
        self.assertEqual([e["name"] for e in r["entries"]], ["in"])  # no file names, no link that leads out
        self.assertEqual(see(self.mount)["parent"], "")
        self.assertEqual(see(self.root + "/alias")["path"], self.mount)  # resolved on the server
        for p in ("/", "/etc", "/etc/none", self.root, self.root + "/disk", self.home, self.mount + "/annhome", self.mount + "/closed",
                  self.mount + "/closed/in", self.mount + "/closed/none", self.mount + "/lab/out", self.mount + "/../disk", self.root + "/none"):
            self.assertEqual(see(p).get("problem"), "closed", p)
        self.assertEqual(see(self.mount + "/lab/none")["problem"], "missing")
        self.assertEqual([p["path"] for p in folders.answer("", want_places=True, open_only=True)["places"]], [self.mount])
        self.assertEqual(see("")["entries"], [{"name": self.mount[1:], "dir": True, "size": None}])
        for roots, problem in (((self.mount + "/",), None), ((self.root + "/other/",), "closed")):  # here: below /nfs only
            r = folders.answer(self.mount + "/lab", open_only=True, roots=roots)
            self.assertEqual(r.get("problem"), problem)

    def test_writing(self):
        ok = lambda p, need=0: folders.open_folder(p, need)["refused"]
        with mock.patch.object(folders, "space", lambda p: (1000, 100)):
            self.assertIsNone(ok(self.mount + "/lab/new/deeper"))
            self.assertIsNone(ok(self.mount + "/new", 50))
            self.assertIn("5 %", ok(self.mount + "/new", 51))
            for p, why in ((self.root + "/disk/x", "network"), ("/tmp/x", "network"), ("/etc/x", "network"), (self.home + "/x", "network"),
                           (self.mount + "/annhome/x", "home"), (self.mount + "/read/x", "everyone can write"), (self.mount + "/closed/in/x", "not open"),
                           (self.mount + "/lab/out/x", "symbolic link"), (self.root + "/alias/x", "symbolic link"),
                           (self.mount + "/lab/../../disk/x", "plain"), (self.mount + "//lab", "plain"), ("relative", "plain"), ("/", "plain"),
                           (self.mount + "/lab/secret-name.txt/x", "not a folder")):
                self.assertIn(why, ok(p) or "accepted", p)
            self.assertIn(self.mount + "/x", ok(self.root + "/alias/x"))  # the real path is named


class Matrix(unittest.TestCase):
    """browse, check, plan, run: administrator or not, with and without a password, on this machine and on another."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        self.app = server.App(self.tmp.name, "", 60)
        self.app.servers.save([{"id": "here", "name": "HERE", "host": "127.0.0.1", "user": remote.SERVICE_USER},
                               {"id": "far", "name": "FAR", "host": "192.0.2.9", "user": "labuser"},
                               {"id": "off", "name": "OFF", "host": "192.0.2.10", "user": "labuser", "enabled": False}])
        self.calls = []
        test = self

        def run(target, command, input=None, timeout=60, check=False):
            test.calls.append((target, command))
            return 0, folders.MARK + json.dumps({"path": "/M", "parent": None, "entries": [], "writable": True, "truncated": False,
                                                 "refused": None, "exists": False, "base": "/M", "home": "/data/labuser", "home_open": False,
                                                 "total": 100, "free": 90}) + "\noutput\t0\tok\t1T\t/M\n", ""
        self.patches = [mock.patch.object(remote.Target, "run", run), mock.patch.object(self.app.jobs, "_launch", lambda job, files: None)]
        for p in self.patches:
            p.start()
        self.src = download.parse_input("https://example.org/delivery/")["sources"][0]
        for who in (ADMIN, GUEST):
            self.app.remember_source(who, self.src)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def as_whom(self):
        """(server, account, key or password) of the remote commands so far."""
        return {(t.server["id"], t.user, "password" if t.password else "key") for t, _ in self.calls}

    def calls_of(self, **b):
        b = dict({"path": "/M", "params": {"output": "/M/x"}, "kind": "download", "source": self.src["id"], "dest": "/M/x"}, **b)
        return {"browse": lambda who: self.app.browse(b, who), "check": lambda who: self.app.check(b, who),
                "run": lambda who: self.app.download("run", b, who)}

    def test_other_server(self):
        login = {"server": "far", "account": "ann", "password": "pw"}
        for who, b, expect in ((ADMIN, {"server": "far"}, ("far", "labuser", "key")), (ADMIN, login, ("far", "ann", "password")),
                               (GUEST, login, ("far", "ann", "password")), (ADMIN, {"server": "far", "account": "ann"}, ("far", "ann", "key"))):
            for name, call in self.calls_of(**b).items():
                self.calls.clear()
                r = call(who)
                if name == "run":  # its commands run in the starting thread (not here): the record says as whom
                    job = self.app.jobs.get(r["id"])
                    t = self.app.jobs.target(job)
                    self.assertFalse(job["shared"])
                    self.assertEqual((job["server"], t.user, job["auth"]), expect)
                    self.assertEqual(job["job_dir"], "/M/x/.omics-workbench/" + job["id"])
                else:
                    self.assertEqual(self.as_whom(), {expect}, name)
        self.assertFalse(any('"open": true' in c for _t, c in self.calls))

    def test_other_server_without_an_account(self):
        calls = self.calls_of(server="far", setup="touch /tmp/mine", files=True)
        r = calls["browse"](GUEST)
        self.assertTrue(r["open"])
        self.assertEqual(r["account"], "")
        self.assertIn('"open": true', self.calls[-1][1])  # only what everyone sees there
        self.assertIn('"files": false', self.calls[-1][1])
        calls["check"](GUEST)
        job = self.app.jobs.get(calls["run"](GUEST)["id"])
        self.assertEqual(self.as_whom(), {("far", "labuser", "key")})
        self.assertTrue(any('"write": "/M/x/delivery"' in c for _t, c in self.calls))
        self.assertEqual((job["shared"], job["server"], job["account"], job["auth"]), (True, "far", "labuser", "key"))
        self.assertEqual(job["job_dir"], "/data/labuser/.omics-workbench/runs/" + job["id"])
        self.assertEqual(job["setup"], "")  # the person's own commands never run in that account
        with self.assertRaises(PermissionError):
            self.app.jobs.read_file(job, "delivery/x")
        # a name without its password is no download without an account
        for call in self.calls_of(server="far", account="labuser").values():
            with self.assertRaises(PermissionError):
                call(GUEST)
        with self.assertRaises(PermissionError):
            self.calls_of(server="off")["run"](GUEST)
        for b in ({"server": "nope"}, {"server": ["far"]}, {"server": {"id": "far"}}):
            for call in self.calls_of(**b).values():
                with self.assertRaises(KeyError):
                    call(GUEST)

    def test_pipelines_always_need_an_account(self):
        for s in ("here", "far"):
            for call in (lambda b: self.app.scan(b, GUEST), lambda b: self.app.check(dict(b, kind="bulk", params={}), GUEST),
                         lambda b: self.app.start_job(b, GUEST, "bulk", "t", "/M/x", "true\n")):
                with self.assertRaises(PermissionError):
                    call({"server": s, "folder": "/M", "setup": ""})
        self.assertEqual(self.calls, [])

    def test_this_machine(self):
        for b in ({}, {"server": "here"}, {"server": "here", "account": "ann"}):
            calls = self.calls_of(**b)
            # this service's account can read these, a person without an account sees only what is open to everyone
            for path in (self.tmp.name, "/", "/etc", os.path.expanduser("~"), str(APP)[:5] + "/../etc", "/nfs/../etc"):
                r = self.app.browse(dict(b, path=path, places=True), GUEST)
                self.assertTrue(r["open"])
                self.assertIn("not open to everyone", r["error"])
                self.assertNotIn("entries", r)
            r = self.app.api("GET", "browse", {"path": self.tmp.name, "files": "1"}, dict, GUEST)
            self.assertIn("error", r)
            for path in ("", "/nfs", "/nfs/"):  # the storages below /nfs, as folders
                r = self.app.browse(dict(b, path=path, files=True), GUEST)
                self.assertEqual(r["path"], "")
                self.assertTrue(all(e["dir"] and e["name"].startswith("nfs/") for e in r["entries"]))
            with self.assertRaises(PermissionError):  # /M/x is no shared folder of this machine
                calls["run"](GUEST)
            self.assertFalse(calls["check"](GUEST)["ok"])
        self.assertEqual(self.calls, [])
        r = self.app.browse({"path": self.tmp.name}, ADMIN)
        self.assertIn("jobs", [e["name"] for e in r["entries"]])
        login = {"server": "here", "account": "ann", "password": "pw"}
        for call in list(self.calls_of(**login).values())[:2]:
            self.calls.clear()
            call(GUEST)
            self.assertEqual(self.as_whom(), {("here", "ann", "password")})
        self.assertEqual(self.app.jobs.get(self.calls_of(**login)["run"](GUEST)["id"])["auth"], "password")

    def test_refusals_of_the_other_server(self):
        for answer, error in (({"refused": "it is a home"}, PermissionError), ({"exists": True}, ValueError), ({"home_open": True}, PermissionError)):
            r = dict({"refused": None, "exists": False, "base": "/M", "home": "/h", "home_open": False}, **answer)
            with mock.patch.object(folders, "open_folder_on", return_value=r), self.assertRaises(error):
                self.calls_of(server="far")["run"](GUEST)
        self.assertEqual(self.app.jobs.jobs, {})
        with mock.patch.object(folders, "ask", return_value={"problem": "timeout"}), self.assertRaises(PermissionError):  # not testable: no
            self.calls_of(server="far")["run"](GUEST)

    def test_guarded_on_every_server(self):
        """Without an account the service's keys and settings are not used, whatever the page says."""
        seen = []
        real = download.plan
        with mock.patch.object(download, "plan", lambda s, x, y, z, o: (seen.append(dict(o)), real(s, x, y, z, o))[1]):
            for s in ("here", "far"):
                calls = self.calls_of(server=s, options={"guarded": False, "no_links": False, "incoming": False, "elsewhere": 7})
                self.app.download("plan", {"server": s, "source": self.src["id"], "dest": "/M/x",
                                           "options": {"guarded": False, "_refused": {0: ""}, "_python": [1], "final_root": "/etc", "lookup": 1, "entries": 2}}, GUEST)
                self.assertEqual(set(seen[0]), {"no_links", "guarded", "incoming", "elsewhere", "other_account"})
                calls["check"](GUEST)
                for o in seen:
                    self.assertEqual((o["guarded"], o["no_links"], o["incoming"], o["elsewhere"]), (True, True, True, s == "far"))
                seen.clear()
                self.app.download("plan", {"server": s, "source": self.src["id"], "dest": "/M/x"}, ADMIN)
                self.assertEqual((seen[0]["guarded"], seen[0]["no_links"], seen[0]["incoming"]), (False, False, False))
                seen.clear()
        for text in ("sftp://root@192.0.2.9/etc/", "http://127.0.0.1:8893/hub/", "http://10.0.0.1/"):
            src = download.parse_input(text)["sources"][0]
            self.app.remember_source(GUEST, src)
            with self.assertRaises(PermissionError):
                self.app.download("run", {"server": "far", "source": src["id"], "dest": "/M/x"}, GUEST)
        self.assertEqual(self.app.jobs.jobs, {})

    def test_reference_runs_in_the_persons_account(self):
        path = "/M/ref.rds"
        for s in ("here", "far"):
            for b in ({}, {"account": "labuser"}):
                for start in (False, True):
                    with self.assertRaises(PermissionError):
                        self.app.reference(dict(b, server=s, path=path, start=start), GUEST)
        self.assertEqual(self.calls, [])
        ask = lambda password, start, who=GUEST, **k: self.app.reference(dict({"server": "far", "account": "ann", "password": password, "path": path,
                                                                               "start": start}, **k), who)
        answers = {"stat": "17\n", "bash": 'noise\n{"cells": 3}\n'}

        def run(target, command, input=None, timeout=60, check=False):
            self.calls.append((target, command))
            return 0, answers["bash" if "--inspect-reference" in command else "stat"], ""
        with mock.patch.object(remote.Target, "run", run):
            self.assertEqual(ask("pw", False)["state"], "none")
            ask("pw", True, setup="conda activate r4")
            for _ in range(100):
                r = ask("pw", False)
                if r["state"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual((r["state"], r["result"]), ("done", {"cells": 3}))
            self.assertEqual(self.as_whom(), {("far", "ann", "password")})
            self.assertTrue(any("conda activate r4" in c for _t, c in self.calls))
            self.assertEqual(ask("wrong", False)["state"], "none")  # someone who does not know the password
            self.assertEqual(ask("", False, ADMIN)["state"], "none")
            answers["stat"] = "18\n"
            self.assertEqual(ask("pw", False)["state"], "none")  # the file has changed
            answers.update(bash="WB-NO-R\n")
            for text, why in (("WB-NO-R\n", "not installed on FAR for ann"), ("Error: there is no package called 'SeuratObject'\n", "package SeuratObject")):
                answers["bash"] = text
                ask("pw", True)
                for _ in range(100):
                    r = ask("pw", False)
                    if r["state"] != "running":
                        break
                    time.sleep(0.02)
                self.assertIn(why, r["error"])

    def test_paths_of_another_server_are_not_read_here(self):
        """The same path may be another file on this machine."""
        self.app.servers.get("far")["user"] = remote.SERVICE_USER
        out = Path(self.tmp.name) / "out"
        out.mkdir()
        (out / "f.txt").write_text("this machine's")
        job = {"id": "abcdefabcdef", "server": "far", "auth": "key", "account": "", "folder": str(out), "job_dir": str(out / ".omics-workbench" / "abcdefabcdef"),
               "state": "running", "step": "", "shared": False}
        self.app.jobs.jobs[job["id"]] = job
        with mock.patch.object(remote.Target, "run", lambda *a, **k: (0, "dGhlcmU=", "")):
            self.assertEqual(self.app.jobs.read_file(job, "f.txt"), b"there")
        self.assertEqual(self.app.jobs.read_file(dict(job, server="here", account=remote.SERVICE_USER), "f.txt"), b"this machine's")
        # after a restart a job with a password asks for it; its folder is not on this machine
        job.update(auth="password", account="ann")
        self.app.jobs.poll(job)
        self.assertTrue(job["needs_password"])
        for read in (lambda: self.app.jobs.log(job), lambda: self.app.jobs.cancel(job)):
            with self.assertRaises(PermissionError):
                read()
        self.app.jobs.passwords[job["id"]] = "pw"
        with mock.patch.object(remote.Target, "run", lambda *a, **k: (0, "exit=0\nfinished=5\nalive=0\nsize=9\n", "")):
            self.app.jobs.poll(job)
        self.assertEqual((job["state"], job["exit_code"], job["needs_password"]), ("done", 0, False))


class Needs(unittest.TestCase):
    def needs(self, text, selection=None, **options):
        return download.needs(download.parse_input(text)["sources"][0], selection, options)

    def test_per_source(self):
        prog = lambda *groups: {"what": "program", "any": [g.split() for g in groups]}
        self.assertEqual(self.needs("sftp://u:pw@example.org/d/"), [prog("lftp", "sftp sshpass", "scp sshpass")])
        self.assertEqual(self.needs("sftp://u@example.org/d/"), [prog("lftp", "sftp", "scp")])
        self.assertEqual(self.needs("ftp://example.org/d/"), [prog("lftp", "wget")])  # curl copies files, not folders
        self.assertEqual(self.needs("https://example.org/a.fastq.gz"), [prog("wget", "lftp", "curl")])
        self.assertEqual(self.needs("https://example.org/a.fastq.gz", method="curl"), [prog("curl")])
        self.assertEqual(self.needs("s3://some-bucket/run/"), [prog("rclone", "aws"), {"what": "profile", "profile": "default"}])
        self.assertEqual(self.needs("GSE123456"), [prog("wget", "curl")])
        info = {"samples": [{"gsm": "GSM1", "title": "t", "runs": [{"run": "SRR000001", "layout": "SINGLE", "fastq": []}], "supplementary": []}],
                "series_supplementary": []}
        guarded = download.needs(download.parse_input("https://192.0.2.1/a.txt")["sources"][0], None, {"incoming": True})
        self.assertEqual(guarded, [prog("python3"), prog("wget", "lftp", "curl")])
        self.assertEqual(self.needs("GSE123456", [{"type": "fastq", "run": "SRR000001"}], lookup=info), [prog("prefetch fasterq-dump")])

    def test_check_and_script_agree(self):
        with tempfile.TemporaryDirectory() as tmp:
            home, bin_ = Path(tmp, "home"), Path(tmp, "bin")
            (home / ".aws").mkdir(parents=True)
            bin_.mkdir()
            (home / ".aws" / "credentials").write_text("[default]\naws_secret_access_key = [fake]\n  [ lab one ]\n[a.b]\n")
            (home / ".aws" / "config").write_text("[profile sso]\nregion = x\n[default]\n")
            for t in ("bash", "timeout", "sed", "sort", "hostname", "whoami", "mktemp", "rm", "dirname"):
                os.symlink(shutil.which(t), str(bin_ / t))
            (bin_ / "rclone").write_text("#!/bin/bash\necho rclone v1.50.2\n")
            os.chmod(str(bin_ / "rclone"), 0o755)
            env = {"HOME": str(home), "PATH": str(bin_), "WB_JOB_DIR": tmp}
            here = remote.Target({"name": "HERE", "host": "127.0.0.1"})
            with mock.patch.dict(os.environ, env, clear=True):
                needs = self.needs("s3://some-bucket/run/")
                rows = download.check_needs(here, needs + [{"what": "profile", "profile": p} for p in ("lab one", "sso", "profile sso", "a.b", "axb", "fake", "it's")])
                self.assertEqual([r["ok"] for r in rows], [False, True, True, True, False, True, False, False, False], rows)
                self.assertIn("rclone is too old (v1.50", rows[0]["detail"])
                self.assertIn("aws is not installed", rows[0]["detail"])
                self.assertIn("[axb]", rows[6]["detail"])
                src = download.parse_input("s3://some-bucket/run/")["sources"][0]
                run = lambda s: subprocess.run(["bash", "-Eeuo", "pipefail", "-c", download.plan(s, {}, None, tmp + "/d", {})["script"]],
                                               capture_output=True, text=True, timeout=60)
                p = run(src)
                self.assertEqual(p.returncode, 1)
                self.assertIn("needs rclone or aws", p.stderr)
                (bin_ / "aws").symlink_to("/bin/false")
                self.assertTrue(download.check_needs(here, needs)[0]["ok"])
                p = run(dict(src, profile="nobody"))
                self.assertIn("AWS profile 'nobody' is not in ~/.aws/credentials", p.stderr)
                self.assertFalse(Path(tmp, "d").exists())  # stopped before anything was made

    def test_listing_order_is_not_kept_elsewhere(self):
        src = download.parse_input("Server: example.org\nUser: eve\nPassword: abc123\nPort: 2222\nBrowser: https://example.org/delivery/")["sources"][0]
        self.assertEqual(len(src["transports"]), 2)
        first = lambda o: re.search(r"WB_UP_(\d)", download.plan(src, {}, None, "/d", o)["script"]).group(1)
        self.assertEqual(first({"transport": 1}), "1")
        self.assertEqual(first({"transport": 1, "elsewhere": True}), "0")

    def test_keys_are_hidden(self):
        for text in ("key AKIAABCDEFGHIJKLMNOP end", "aws_secret_access_key = abc/DEF+123", '{"e":"aws_session_token=abcdef"}',
                     "-----BEGIN OPENSSH PRIVATE KEY-----\nabcdef\n-----END OPENSSH PRIVATE KEY-----",
                     json.dumps({"t": "-----BEGIN RSA PRIVATE KEY-----\nabcdef\nabcdef"})):
            out = remote.hide_keys(text)
            self.assertIn("(key hidden)", out)
            self.assertNotRegex(out, r"(?i)abcdef|abc/DEF")
            if text.startswith("{"):
                json.loads(out)
        self.assertEqual(remote.hide_keys("s3://bucket/AKIA run"), "s3://bucket/AKIA run")


WGET = r'''#!/bin/bash
# writes what @HOME@/remote holds, as "wget -r ... -P DIR" would; @HOME@/act is run at the end (the job's HOME is empty)
dir=.; while [ $# -gt 0 ]; do case "$1" in -P) dir=$2; shift ;; esac; shift; done
cp -r "@HOME@/remote/." "$dir/"
. "@HOME@/act"
'''


class OnThisMachine(unittest.TestCase):
    """Downloads without an account: each rule here and (OnAnotherServer) there; the storage is a temporary folder."""

    SERVER = "here"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-shared-")
        root = os.path.realpath(self.tmp)
        self.lab, self.home = root + "/nfs/lab", root + "/home/labuser"
        os.makedirs(self.lab)
        os.makedirs(self.home + "/remote/sub")
        os.makedirs(self.home + "/bin")
        os.chmod(self.home, 0o755)
        for p in (root, root + "/nfs", self.lab):
            os.chmod(p, 0o777 if p == self.lab else 0o755)
        self.content = {"a.txt": "remote a\n", "sub/b.txt": "remote b\n"}
        for name, text in self.content.items():
            Path(self.home, "remote", name).write_text(text)
            os.chmod(os.path.join(self.home, "remote", name), 0o666)
        Path(self.home, "bin", "wget").write_text(WGET.replace("@HOME@", self.home))
        os.chmod(self.home + "/bin/wget", 0o755)
        Path(self.home, "act").write_text("")
        Path(self.home, ".bashrc").write_text('echo a greeting\nexport PATH="$HOME/bin:$PATH"\n')
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        source_text = self.real_text = folders.source_text()
        network = "NETWORK = {"
        nowhere = re.compile(r"(?!)")
        text = source_text.replace(network, network + '"%s", ' % tmp_type(root), 1)
        text = re.sub(r'(?m)^NOT_STORAGE = .*$', 'NOT_STORAGE = re.compile(r"(?!)")', text)
        self.assertEqual(text.count(tmp_type(root)) > source_text.count(tmp_type(root)), True)
        self.patches = [
            mock.patch.dict(os.environ, {"HOME": self.home, "WB_RETRY_DELAY": "0", "WB_SPACE_EVERY": "1"}),
            mock.patch.object(server, "SHARED_ROOTS", (root + "/nfs/",)), mock.patch.object(jobs, "PRIVATE_RUNS", Path(root, "runs")),
            mock.patch.object(folders, "NETWORK", folders.NETWORK | {tmp_type(root)}), mock.patch.object(folders, "NOT_STORAGE", nowhere),
            mock.patch.object(folders, "source_text", lambda: text),
            mock.patch.object(download, "guard", lambda source, secrets: {}),  # it refuses this machine, and is tested in test_download.py
            mock.patch.object(folders, "KEEP_FREE", 0.0),
            mock.patch.object(remote.Target, "local", True)]
        text = text.replace("KEEP_FREE = 0.05", "KEEP_FREE = 0.0")
        for p in self.patches:
            p.start()
        self.app = server.App(root + "/state", "", 60)
        self.app.servers.save([{"id": "here", "name": "HERE", "host": "127.0.0.1", "user": remote.SERVICE_USER},
                               {"id": "far", "name": "FAR", "host": "192.0.2.9", "user": "labuser"}])
        self.sources = {}
        for name in ("one", "two"):
            s = download.parse_input("http://127.0.0.1:9/{}/".format(name))["sources"][0]  # nothing answers there: wget is ours
            s["listing"] = {"transport_index": 0, "entries": [{"path": p, "bytes": len(t), "dir": False} for p, t in self.content.items()]}
            self.sources[name] = s
            self.app.remember_source(GUEST, s)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def each(self):
        return [(self.SERVER, "{}/{}".format(self.lab, self.SERVER))]

    def start(self, s, dest, source="one", **options):
        return self.app.jobs.get(self.app.download("run", {"server": s, "source": self.sources[source]["id"], "dest": dest,
                                                            "options": dict({"method": "wget"}, **options), "setup": "touch ~/setup-ran"}, GUEST)["id"])

    def finish(self, job, states=("done", "failed", "cancelled")):
        for _ in range(240):
            if job["state"] in ("running", "cancelling"):
                self.app.jobs.poll(job)
            if job["state"] in states:
                return self.app.jobs.log(job)[0]
            time.sleep(0.25)
        self.fail("job stayed {}".format(job["state"]))

    def run_job(self, *a, **k):
        job = self.start(*a, **k)
        return job, self.finish(job)

    def tree(self, folder):
        return {str(p.relative_to(folder)): p.read_text() for p in Path(folder).rglob("*") if p.is_file()}

    def test_new_folder_and_its_resume(self):
        for s, dest in self.each():
            Path(self.home, "act").write_text("echo broken > a.txt; exit 4\n")
            job, log = self.run_job(s, dest)
            self.assertEqual((job["state"], job["exit_code"]), ("failed", 1), log)
            self.assertEqual(os.listdir(dest + "/one"), [".wb-incoming"])  # nothing incomplete under its name
            self.assertEqual(stat.S_IMODE(os.stat(dest + "/one/.wb-incoming").st_mode), 0o700)
            Path(self.home, "act").write_text("")
            failed = job
            job, log = self.run_job(s, dest)
            self.assertEqual(job["state"], "done", log)
            self.app.jobs.remove(failed)  # the finished run's folder is another record's
            self.assertEqual(self.tree(dest + "/one"), self.content)
            self.assertFalse(os.path.exists(dest + "/one/.wb-incoming"))
            self.assertEqual(stat.S_IMODE(os.stat(dest + "/one/sub/b.txt").st_mode), 0o666)
            self.assertEqual(stat.S_IMODE(os.stat(dest + "/one/sub").st_mode), 0o777)
            before = os.stat(dest + "/one/a.txt")
            job, log = self.run_job(s, dest)  # once more: the same files stay as they are
            self.assertEqual(job["state"], "done", log)
            self.assertIn("2 were there already", log)
            self.assertEqual(os.stat(dest + "/one/a.txt"), before)
            self.assertFalse(os.path.exists(self.home + "/setup-ran"))
            self.assertEqual(os.path.dirname(job["job_dir"]), str(jobs.PRIVATE_RUNS) if s == "here" else self.home + "/.omics-workbench/runs")
            self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(job["job_dir"])).st_mode), 0o700)
            self.app.jobs.remove(job)
            self.assertEqual(os.path.exists(job["job_dir"]), s == "here")

    def test_removing_the_record_tidies_up(self):
        for s, dest in self.each():
            Path(self.home, "act").write_text("exit 4\n")
            for foreign in (False, True):
                job, log = self.run_job(s, dest)
                incoming = dest + "/one/.wb-incoming"
                self.assertEqual(sorted(os.listdir(incoming)), ["a.txt", "sub"], log)
                if foreign:
                    Path(dest, "one", "mine.txt").write_text("mine")
                self.app.jobs.remove(job)
                self.assertEqual(self.tree(dest), {"one/mine.txt": "mine"} if foreign else {})
                self.assertEqual(os.path.isdir(dest + "/one"), foreign)
            # a link in its place is not followed
            job, log = self.run_job(s, dest, subfolder="b")
            os.rename(dest + "/b/one/.wb-incoming", dest + "/moved")
            os.symlink(self.home + "/remote", dest + "/b/one/.wb-incoming")
            self.app.jobs.remove(job)
            self.assertEqual(self.tree(self.home + "/remote"), self.content)

    def test_existing_folders_are_refused(self):
        for s, dest in self.each():
            os.makedirs(dest + "/one")
            os.chmod(dest, 0o777)
            os.chmod(dest + "/one", 0o777)
            for content in ({}, {"a.txt": "mine"}):
                for name, text in content.items():
                    Path(dest, "one", name).write_text(text)
                for d, o in ((dest, {}), (self.lab, {"keep_levels": 0})):  # also straight into an existing shared folder
                    with self.assertRaisesRegex(ValueError, "Subfolder"):
                        self.start(s, d, **o)
                row = self.app.check({"server": s, "kind": "download", "params": {"output": dest, "source": self.sources["one"]["id"]}}, GUEST)["results"][0]
                self.assertFalse(row["ok"])
                self.assertIn("exists already", row["detail"])
                self.assertEqual(self.tree(dest), {"one/" + k: v for k, v in content.items()})
            job, log = self.run_job(s, dest, subfolder="new")
            self.assertEqual(job["state"], "done", log)
            with self.assertRaisesRegex(ValueError, "exists already"):  # another source, the same folder
                self.start(s, dest + "/new/one", "two", keep_levels=0)
            self.assertEqual(Path(dest, "one", "a.txt").read_text(), "mine")

    def test_made_by_someone_else_meanwhile(self):
        for s, dest in self.each():
            real = self.app.open_place
            with mock.patch.object(self.app, "open_place", lambda *a: (real(*a), os.makedirs(dest + "/one"), os.chmod(dest, 0o777), os.chmod(dest + "/one", 0o777), Path(dest, "one", "other.txt").write_text("mine"))[0]):
                job, log = self.run_job(s, dest)
            self.assertEqual((job["state"], job["exit_code"]), ("failed", folders.REFUSED), log)
            self.assertEqual(self.tree(dest), {"one/other.txt": "mine"})
            self.assertEqual(os.listdir(dest + "/one"), ["other.txt"])
            with self.assertRaisesRegex(ValueError, "exists already"):  # that run did not make it: no resume
                self.start(s, dest)

    def test_foreign_files_in_our_folder(self):
        for s, dest in self.each():
            # one that appears while the job runs, under the name of one of ours; and a link in place of a folder
            Path(self.home, "act").write_text("echo mine > ../a.txt; ln -s {} ../sub\n".format(self.home))
            job, log = self.run_job(s, dest)
            self.assertEqual(job["state"], "failed")
            self.assertEqual(Path(dest, "one", "a.txt").read_text(), "mine\n")
            self.assertRegex(log, r"a\.txt was there already and is another file.* is a\.txt\.wb-[0-9a-f]{8}")
            self.assertEqual([p.read_text() for p in Path(dest, "one").glob("a.txt.wb-*")], ["remote a\n"])
            self.assertFalse(os.path.exists(self.home + "/b.txt"))  # not through the link
            self.assertEqual(Path(dest, "one", ".wb-incoming", "sub", "b.txt").read_text(), "remote b\n")
            # and between a run and its resume: stopped at once, nothing changed
            Path(self.home, "act").write_text("")
            job, log = self.run_job(s, dest)
            self.assertEqual((job["state"], job["exit_code"]), ("failed", folders.REFUSED), log)
            self.assertIn("a.txt exists already and is not what this download would write", log)
            self.assertEqual(Path(dest, "one", "a.txt").read_text(), "mine\n")

    def test_keys_are_not_shown(self):
        key = "AKIAABCDEFGHIJKLMNOP"
        for s, dest in self.each():
            Path(self.home, "act").write_text("echo 'InvalidAccessKeyId {} aws_secret_access_key=abc/DEF' >&2\n".format(key))
            job, log = self.run_job(s, dest)
            self.assertIn(key, log)  # the program printed it; what leaves this server is send_json's
            sent = []
            handler = server.Handler.__new__(server.Handler)
            handler.send_body = lambda body, *a, **k: sent.append(body)
            handler.send_json(self.app.api("GET", "jobs/{}/log".format(job["id"]), {}, dict, GUEST))
            self.assertIn("InvalidAccessKeyId", sent[0])
            self.assertNotRegex(sent[0], key + "|abc/DEF")
            self.assertFalse([p for p in Path(dest).rglob("*") if ".omics-workbench" in str(p)])  # no scripts, no log there

    def test_homes_and_system_folders(self):
        for s, _dest in self.each():
            with mock.patch.object(folders, "homes", lambda: {self.lab + "/ann"}), mock.patch.object(folders, "source_text", lambda: self.real_text):
                os.makedirs(self.lab + "/ann", exist_ok=True)
                os.chmod(self.lab + "/ann", 0o777)
                for d in ([self.lab + "/ann/x"] if s == "here" else []) + ["/etc/x", "/home/x", "/tmp/x", self.home + "/x"]:
                    with self.assertRaises(PermissionError, msg=d):
                        self.start(s, d)
        self.assertEqual(self.app.jobs.jobs, {})

    def test_space(self):
        for s, dest in self.each():
            Path(self.home, "act").write_text("exec sleep 60\n")
            with mock.patch.object(server, "SPACE_WATCH", server.SPACE_WATCH.replace("@SHARE@", "2")):  # never enough
                started = time.time()
                job, log = self.run_job(s, dest)
            self.assertLess(time.time() - started, 45)
            self.assertEqual((job["state"], job["exit_code"]), ("failed", 75), log)
            self.assertIn("5 % of the volume", job["step"])
            self.assertEqual(os.listdir(dest + "/one"), [])  # what had arrived is gone, nothing else
            with mock.patch.object(folders, "too_full", lambda *a, **k: "full"), \
                    mock.patch.object(folders, "open_folder_on", lambda t, p, n: folders.try_folder(p, n)), self.assertRaisesRegex(PermissionError, "full"):
                self.start(s, dest + "/other")


class OnAnotherServer(OnThisMachine):
    SERVER = "far"


if __name__ == "__main__":
    unittest.main()
