"""Tests of Omics Workbench without servers: FASTQ grouping, job scripts (bash -n), permissions, passwords, a local job.

    python3 -m unittest discover workbench/tests
"""

import base64
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import fastq  # noqa: E402
import folders  # noqa: E402
import jobs  # noqa: E402
import pipelines  # noqa: E402
import remote  # noqa: E402
import server  # noqa: E402
import servers  # noqa: E402


def bash_ok(text):
    proc = subprocess.run(["bash", "-n"], input=text.encode(), capture_output=True)
    return proc.returncode == 0, proc.stderr.decode()


def files(*names):
    return [{"path": n, "size": 100} for n in names]


class Grouping(unittest.TestCase):
    def test_lanes_flowcells_and_names(self):
        samples = fastq.group_bulk(files(
            "/d/raw/WT_1/WT_1_CKDL230_H7K_L1_1.fq.gz", "/d/raw/WT_1/WT_1_CKDL230_H7K_L1_2.fq.gz",
            "/d/raw/WT_1/WT_1_CKDL230_H8Z_L3_1.fq.gz", "/d/raw/WT_1/WT_1_CKDL230_H8Z_L3_2.fq.gz",
            "/d/f/KO-rep2_S3_L001_R1_001.fastq.gz", "/d/f/KO-rep2_S3_L001_R2_001.fastq.gz",
            "/d/f/KO-rep2_S3_L002_R1_001.fastq.gz", "/d/f/KO-rep2_S3_L002_R2_001.fastq.gz",
            "/d/f/KO-rep2_S3_L001_I1_001.fastq.gz"))
        by = {s["name"]: s for s in samples}
        self.assertEqual(set(by), {"WT_1", "KO-rep2"})
        self.assertEqual(by["WT_1"]["lanes"], 2)
        self.assertTrue(by["KO-rep2"]["paired"])
        self.assertEqual(len(by["KO-rep2"]["r1"]), 2)  # the index read is left out
        self.assertEqual(fastq.guess_group("KO-rep2"), "KO")
        self.assertEqual(fastq.guess_group("WT_1"), "WT")

    def test_single_end_and_controls(self):
        samples = fastq.group_bulk(files("/c/H3K27ac_rep1.fastq.gz", "/c/Input_rep1.fastq.gz", "/c/H3K27ac_rep2.fastq.gz", "/c/Input_rep2.fastq.gz"))
        self.assertFalse(any(s["paired"] for s in samples))
        controls = fastq.find_controls(samples)
        self.assertEqual(controls, {"H3K27ac_rep1": "Input_rep1", "H3K27ac_rep2": "Input_rep2"})
        self.assertTrue(fastq.is_control("IgG_A"))
        self.assertFalse(fastq.is_control("Inputless_H3K4me3"))

    def test_multiome_runs_indexes_and_merged_copies(self):
        # IGVF13 layout: 10x index and flowcell in the prefix, a second sequencing round, a merged/ copy
        r = "/d/IGVF13/"
        libs = fastq.group_10x(files(
            r + "ATAC/Mult_1/Mult_1-SI_3A_F8_22W32GLT4_S1_L006_R1_001.fastq.gz", r + "ATAC/Mult_1/Mult_1-SI_3A_F8_22W32GLT4_S1_L006_R3_001.fastq.gz",
            r + "ATAC/Sequence_Round2/Mult_1/Mult_1-SI_3A_F8_22J7FKLT4_S1_L004_R1_001.fastq.gz",
            r + "ATAC/merged/Mult_1_S1_L001_R1_001.fastq.gz", r + "ATAC/merged/Mult_1_S1_L001_R3_001.fastq.gz",
            r + "RNA/Mult_1_RNA/Mult_1_RNA-SI_TT_E1_22V7L7LT4_S1_L001_R1_001.fastq.gz",
            r + "RNA/Sequence_Round2/Mult_1_RNA/Mult_1_RNA-SI_TT_E1_22JC23LT4_S1_L001_R2_001.fastq.gz"))
        by = {(l["key"], l["merged"]): l for l in libs}
        self.assertEqual(by[("Mult_1", False)]["runs"], 2)
        self.assertEqual(by[("Mult_1_RNA", False)]["runs"], 2)
        self.assertIn(("Mult_1", True), by)
        pairs = fastq.pair_multiome(libs)
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["atac"], by[("Mult_1", False)]["id"])  # the raw runs, not the merged copy
        self.assertEqual(pairs[0]["name"], "Mult_1")
        p = {"mode": "multiome", "output": "/o", "genome": "hg38",
             "pairs": [{"name": "Mult_1", "gex": by[("Mult_1_RNA", False)], "atac": by[("Mult_1", False)]}]}
        text = pipelines.singlecell_script(p, "/w")
        self.assertIn("Mult_1-SI_3A_F8_22J7FKLT4,Chromatin Accessibility", text)
        self.assertIn("Mult_1_RNA-SI_TT_E1_22V7L7LT4,Gene Expression", text)

    def test_10x_and_multiome_pairs(self):
        libs = fastq.group_10x(files("/x/PBMC_GEX_S1_L001_R1_001.fastq.gz", "/x/PBMC_GEX_S1_L001_R2_001.fastq.gz",
                                     "/y/PBMC_ATAC_S2_L001_R1_001.fastq.gz", "/y/PBMC_ATAC_S2_L001_R3_001.fastq.gz"))
        self.assertEqual([l["kind"] for l in libs], ["gex", "atac"])
        self.assertEqual(fastq.pair_multiome(libs), [{"gex": "x1", "atac": "x2", "name": "PBMC"}])


def bulk(assay, **extra):
    p = {"assay": assay, "output": "/tmp/wb out", "genome": "hg38", "threads": 4, "paired": True,
         "samples": [{"name": "A_1", "r1": ["/in/a b_R1.fq.gz"], "r2": ["/in/a b_R2.fq.gz"], "group": "A", "control": "IN"},
                     {"name": "B_1", "r1": ["/in/b_R1.fq.gz", "/in/b2_R1.fq.gz"], "r2": ["/in/b_R2.fq.gz", "/in/b2_R2.fq.gz"], "group": "B", "control": "IN"},
                     {"name": "IN", "r1": ["/in/i_R1.fq.gz"], "r2": ["/in/i_R2.fq.gz"], "group": "C", "is_control": True}]}
    p.update(extra)
    return pipelines.bulk_script(p, "/wrappers")


class Scripts(unittest.TestCase):
    def test_bulk_scripts_parse(self):
        for assay in ("rnaseq", "chipseq", "cutrun", "cuttag", "atacseq"):
            text = bulk(assay, peaks={"call": True, "broad": assay == "cuttag"}, comparisons=[["B", "A"]] if assay == "rnaseq" else [])
            ok, err = bash_ok(text)
            self.assertTrue(ok, "{}: {}".format(assay, err))
        rna = bulk("rnaseq", comparisons=[["B", "A"]])
        self.assertIn("-c comparisons.txt", rna)
        self.assertIn("'/in/a b_R1.fq.gz'", rna)  # quoted
        chip = bulk("chipseq", peaks={"call": True})
        self.assertIn("-c IN_filtered.bam", chip)
        self.assertNotIn("-n IN ", chip.split("macs2 callpeak", 1)[1])  # controls are not peak-called
        atac = bulk("atacseq", macs2="--nomodel -q 0.01")
        self.assertIn("-M '--nomodel -q 0.01'", atac)

    def test_bad_names_and_comparisons(self):
        with self.assertRaises(ValueError):
            bulk("rnaseq", samples=[{"name": "a;rm -rf ~", "r1": ["x"], "r2": ["y"], "group": "A"}])
        with self.assertRaises(ValueError):
            bulk("rnaseq", comparisons=[["A", "Z"]])

    def test_singlecell_scripts_parse(self):
        gex = {"mode": "gex", "output": "/o", "genome": "hg38", "aggr": True,
               "samples": [{"name": "s1", "prefix": "S1", "dirs": ["/f"]}, {"name": "s2", "prefix": "S2", "dirs": ["/f", "/g"]}],
               "seurat": {"run": True, "review": True, "formats": ["rds", "h5ad"], "ref": "/r.rds"}}
        multi = {"mode": "multiome", "output": "/o", "genome": "mm10",
                 "pairs": [{"name": "m1", "gex": {"prefix": "G", "dirs": ["/g"]}, "atac": {"prefix": "A", "dirs": ["/a"]}}],
                 "seurat": {"run": True, "formats": ["h5mu"]}}
        for p in (gex, multi):
            text = pipelines.singlecell_script(p, "/wrappers")
            ok, err = bash_ok(text)
            self.assertTrue(ok, err)
        self.assertIn("--stage qc", pipelines.singlecell_script(gex, "/w"))
        self.assertIn("Chromatin Accessibility", pipelines.singlecell_script(multi, "/w"))

    def test_wrapper_parses(self):
        self.assertTrue(bash_ok(jobs.WRAPPER)[0])


class Permissions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        self.app = server.App(self.tmp.name, "", 60)

    def tearDown(self):
        self.tmp.cleanup()

    def test_key_only_for_admins(self):
        here = self.app.servers.default()["id"]  # the lab's list is in state/ (not in git): this machine
        with self.assertRaises(PermissionError):
            self.app.target({"server": here}, {"user": "guest", "admin": False})
        target, account, password = self.app.target({"server": here, "account": "someone", "password": "pw"}, {"user": "x", "admin": False})
        self.assertFalse(target.local)  # a password always goes through SSH, never this account
        argv = target.ssh_argv("true")
        self.assertIn("PubkeyAuthentication=no", argv)  # a wrong password never falls back to the key
        self.assertNotIn("pw", " ".join(argv))
        with self.assertRaises(ValueError):
            self.app.target({"server": here, "account": "bad name", "password": "x"}, {"user": "x", "admin": True})

    def test_encrypted_password(self):
        cipher = "rsa:" + base64.b64encode(self.app.key.encrypt("s3cret é".encode())).decode()
        out = server.decrypt_passwords({"a": [{"password": cipher}], "password": cipher, "other": "rsa:x"}, self.app.key)
        self.assertEqual(out["password"], "s3cret é")
        self.assertEqual(out["a"][0]["password"], "s3cret é")
        self.assertEqual(out["other"], "rsa:x")

    def test_other_accounts_cannot_read_this_accounts_files(self):
        d = Path(self.tmp.name) / "out" / ".omics-workbench" / "abcdefabcdef"
        d.mkdir(parents=True)
        secret = Path(self.tmp.name) / "secret"
        secret.write_text("private")
        os.chmod(secret, 0o600)
        (d / "log").symlink_to(secret)
        (d / "run.sh").write_text("")
        job = {"id": "abcdefabcdef", "auth": "password", "account": "someone", "job_dir": str(d), "folder": str(d.parent.parent)}
        self.assertIsNone(self.app.jobs.open_here(job, d / "log"))  # a link
        self.assertIsNone(self.app.jobs.open_here(job, secret))  # this account's file
        with self.assertRaises(PermissionError):
            self.app.jobs.read_file(job, "secret")
        mine = dict(job, auth="key", account="")
        self.assertEqual(self.app.jobs.open_here(mine, secret).read(), b"private")  # the service's own jobs

    def test_control_sockets_differ_by_password(self):
        s = {"id": "x", "name": "X", "host": "10.0.0.1", "port": 22, "user": "u"}
        self.assertNotEqual(remote.Target(s, "u", "a").control_path(), remote.Target(s, "u", "b").control_path())
        self.assertNotEqual(remote.Target(s, "u").control_path(), remote.Target(s, "u", "a").control_path())


class ThisServer(unittest.TestCase):
    """The name of this machine until Admin → Servers saves a list."""

    def listed(self, folder, host, label):
        with mock.patch("socket.gethostname", return_value=host), mock.patch.dict(os.environ, {"VIZHUB_SERVER_LABEL": label}):
            app = server.App(folder, "", 60)
            with mock.patch.object(server.jobs_module, "send_mail") as send:
                app.api("POST", "mail-test", {}, lambda: {"to": "a@example.org"}, {"user": "x", "admin": True})
            return [(s["id"], s["name"]) for s in app.servers.list], send.call_args[0][-1]

    def test_default_list_and_test_mail(self):
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        for host, label, sid, name in (("THOR-cvmed", "", "thor", "THOR"), ("THOR-cvmed", "THOR", "thor", "THOR"),
                                       ("CVMED-bordeaux", "", "bordeaux", "BORDEAUX"), ("lab1.example.org", "Lab-One", "lab1", "Lab-One")):
            with self.subTest(host=host, label=label), tempfile.TemporaryDirectory() as folder:
                servers, mail = self.listed(folder, host, label)
                self.assertEqual(servers, [(sid, name)])
                self.assertEqual(mail, "This is a test message from Omics Workbench ({}).".format(name))

    def test_a_saved_list_stays(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "servers.json").write_text(json.dumps([{"id": "cvmed", "name": "CVMED", "host": "127.0.0.1"}]))
            self.assertEqual(self.listed(folder, "CVMED-bordeaux", "")[0], [("cvmed", "CVMED")])


class SignIn(unittest.TestCase):
    def test_calls_from_this_machine_are_not_signed_in(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {"OMICS_CANVAS_AUTH": os.path.join(folder, "auth")}):
                app = server.App(os.path.join(folder, "state"), "", 60)
            httpd = server.Server(("127.0.0.1", 0), server.Handler)
            httpd.app = app
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            try:
                for method, path, status in (("GET", "/workbench/api/health", 200), ("GET", "/workbench/api/jobs", 401),
                                             ("POST", "/workbench/api/jobs", 401), ("DELETE", "/workbench/api/jobs/abcdefabcdef", 401)):
                    connection = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
                    connection.request(method, path)
                    self.assertEqual(connection.getresponse().status, status, path)
                    connection.close()
                gate = app.gate[0]
                self.assertIsNone(gate.service)  # it takes no internal calls, whoever they are signed for
                for service in app.gate[1].INTERNAL_SERVICES:
                    signed = gate.internal_headers(service)
                    self.assertIsNone(gate.identity(signed, "127.0.0.1"))
                    connection = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
                    connection.request("GET", "/workbench/api/jobs", headers=signed)
                    self.assertEqual(connection.getresponse().status, 401, service)
                    connection.close()
            finally:
                httpd.shutdown()
                httpd.server_close()


class LocalJob(unittest.TestCase):
    """A real job on this machine, in this account: start, follow the log, finish, stop."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        self.app = server.App(self.tmp.name, "", 60)
        self.me = {"user": remote.SERVICE_USER, "admin": True}
        self.server = self.app.servers.default()["id"]

    def tearDown(self):
        self.tmp.cleanup()

    def wait(self, job, states, seconds=30):
        for _ in range(seconds * 2):
            if job["state"] in ("running", "cancelling"):
                self.app.jobs.poll(job)
            if job["state"] in states:
                return
            time.sleep(0.5)
        self.fail("job stayed {} ({})".format(job["state"], job.get("error")))

    def test_run_and_cancel(self):
        if not self.app.servers.default()["host"] in remote.LOCAL:
            self.skipTest("not on a configured server")
        out = Path(self.tmp.name) / "out"
        job = self.app.jobs.create(self.me, "test", "echo", self.server, "", "", str(out),
                                   "echo \"##WB step counting\"\necho \"secret=$WB_SECRET_X\"\nfor i in 1 2 3; do echo line $i; done\n",
                                   secrets_env={"WB_SECRET_X": "hidden", "WB_LOGIN_ENV": "0"})
        self.wait(job, {"done", "failed"})
        self.assertEqual(job["state"], "done", job.get("error"))
        text, offset, size = self.app.jobs.log(job, 0)
        self.assertIn("line 3", text)
        self.assertIn("secret=hidden", text)
        self.assertFalse((Path(job["job_dir"]) / "secrets.env").exists())
        self.assertEqual(job["step"], "counting")
        slow = self.app.jobs.create(self.me, "test", "sleep", self.server, "", "", str(out), "sleep 120\n")
        self.wait(slow, {"running"})
        time.sleep(1)
        self.app.jobs.cancel(slow)
        self.wait(slow, {"cancelled", "failed"})
        self.assertEqual(slow["state"], "cancelled")


class SharedDownloads(unittest.TestCase):
    """A download into a shared (777) folder runs in this service's account without a password; a home folder needs one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        root = Path(self.tmp.name)
        self.saved = (server.SHARED_ROOTS, jobs.PRIVATE_RUNS, server.download)
        server.SHARED_ROOTS = (str(root / "nfs") + "/",)
        jobs.PRIVATE_RUNS = root / "private" / "runs"
        self.lab, self.home = root / "nfs" / "lab", root / "nfs" / "home"
        self.lab.mkdir(parents=True)
        self.home.mkdir()
        os.chmod(self.lab, 0o777)
        os.chmod(self.home, 0o755)
        (root / "nfs" / "link").symlink_to(self.lab)
        self.app = server.App(self.tmp.name, "", 60)
        self.guest = {"user": "guest", "admin": False}

    def tearDown(self):
        server.SHARED_ROOTS, jobs.PRIVATE_RUNS, server.download = self.saved
        self.tmp.cleanup()

    def test_which_folders_are_shared(self):
        nfs = Path(self.tmp.name) / "nfs"
        self.assertTrue(server.shared_folder(str(self.lab)))
        self.assertTrue(server.shared_folder(str(self.lab / "new" / "deeper")))  # its nearest existing folder is shared
        self.assertFalse(server.shared_folder(str(self.home / "x")))  # not writable by everyone (a home)
        self.assertFalse(server.shared_folder(str(nfs / "link" / "x")))  # through a link
        self.assertFalse(server.shared_folder(str(self.lab) + "/../home/x"))
        self.assertFalse(server.shared_folder("/tmp/x"))  # outside /nfs
        self.assertFalse(server.shared_folder(""))

    def test_download_without_an_account(self):
        dest = self.lab / "run1"
        script = "mkdir -p {0} && echo data > {0}/f.txt\n".format(dest)
        server.download = type("FakeDownload", (), {"plan": staticmethod(lambda *a: {"script": script, "root": str(dest), "files": []})})
        self.app.remember_source(self.guest, {"id": "s1", "kind": "https", "label": "example"})
        with self.assertRaises(PermissionError):
            self.app.download("run", {"source": "s1", "dest": str(self.home / "x")}, self.guest)
        self.assertFalse(self.app.check({"kind": "download", "params": {"output": str(self.home / "x")}}, self.guest)["ok"])
        # a shared folder, but on this machine's own disk (test_remote_downloads.py runs such downloads for real)
        with mock.patch("folders.open_mount", return_value=None):
            with self.assertRaises(PermissionError):
                self.app.download("run", {"source": "s1", "dest": str(dest)}, self.guest)
        with mock.patch("folders.open_mount", return_value=str(self.lab)):
            row = self.app.check({"kind": "download", "params": {"output": str(dest)}}, self.guest)["results"][0]
        self.assertTrue(row["ok"] or "5 %" in row["detail"], row)
        self.assertFalse(dest.exists())  # the check makes nothing: the download makes its folder itself
        self.assertEqual(self.app.jobs.jobs, {})

    def test_nothing_of_this_account_without_an_account(self):
        """Whoever gives no account gets a download, not this service's SSH keys, inside network or shell."""
        import download
        admin = {"user": "boss", "admin": True}
        dest = str(self.lab / "run3")
        for text in ("sftp://labuser@10.20.30.40/home/labuser/private.txt", "http://127.0.0.1:8000/f.gz",
                     "http://10.20.30.40/f.gz", "sftp://me:pw@127.0.0.1/x"):
            src = download.parse_input(text)["sources"][0]
            for who in (self.guest, admin):
                self.app.remember_source(who, src)
            # what the page sends cannot switch the checks off
            req = {"source": src["id"], "dest": dest, "options": {"guarded": False, "_refused": {}, "no_links": False}}
            with self.subTest(text), mock.patch.object(download, "_tcp_ok", return_value=False) as connected:
                for action in ("list", "plan", "run"):
                    with self.assertRaises(PermissionError):
                        self.app.download(action, req, self.guest)
                self.assertFalse(connected.called)
                self.assertNotIn("wb_guard_proxy", self.app.download("plan", dict(req, account="guest", password="pw"), self.guest)["script"])
                self.assertNotIn("wb_guard_proxy", self.app.download("plan", req, admin)["script"])
                self.assertIsNone(self.app.download("list", req, admin)["transport_used"])
                self.assertTrue(connected.called)
        self.assertEqual(self.app.jobs.jobs, {})

    def test_environment_lines_need_an_account(self):
        """They are commands: in a shared download they would run in this service's account."""
        made = []
        with mock.patch.object(self.app.jobs, "create", side_effect=lambda *a, **k: made.append(k) or {"id": "x"}):
            b = {"setup": "cat ~/.aws/credentials", "account": "guest", "password": "pw"}
            self.app.start_job({"setup": b["setup"]}, self.guest, "download", "t", str(self.lab), "true", shared=True)
            self.app.start_job(b, self.guest, "download", "t", str(self.lab), "true")
        self.assertNotIn("cat", made[0]["setup"] + made[0]["job_setup"])
        self.assertIn("cat", made[1]["setup"])

    def test_plans_stay_inside_the_destination(self):
        import download
        patch = mock.patch.object(download, "guard", return_value={})  # no name lookups here
        patch.start()
        self.addCleanup(patch.stop)
        src = download.parse_input("http://example.org/../../delivery/")["sources"][0]
        self.app.remember_source(self.guest, src)
        dest = self.lab / "run2"
        # a listing sent by the page is not used: only this server's own listing is
        req = {"source": src["id"], "dest": str(dest),
               "options": {"entries": [{"path": "../../../x.txt", "bytes": 1, "dir": False}]}}
        plan = self.app.download("plan", req, self.guest)
        self.assertEqual(plan["root"], str(dest / "delivery"))
        self.assertIn("wb_no_link_above", plan["script"])  # a shared download: never through a link
        with self.assertRaises(ValueError):  # '..' kept as a local folder
            self.app.download("plan", dict(req, options={"strip_levels": 0}), self.guest)
        # a symbolic link in the way (anyone can make one in a shared folder): refused before the job starts
        dest.mkdir()
        os.chmod(str(dest), 0o777)
        (dest / "delivery").symlink_to(self.home)
        with self.assertRaises(PermissionError):
            self.app.download("run", dict(req, options={}), self.guest)
        self.assertEqual(self.app.jobs.jobs, {})
        # whatever the planner says, nothing is written outside the destination
        seen = {}

        def fake_plan(source, secrets_, selection, dest_, options):
            seen.update(options)
            return {"script": "true\n", "root": str(self.home), "files": []}
        server.download = type("FakeDownload", (), {"plan": staticmethod(fake_plan)})
        with self.assertRaises(PermissionError):
            self.app.download("plan", dict(req, options={"lookup": {"samples": []}, "no_links": False}), self.guest)
        self.assertNotIn("lookup", seen)
        self.assertIs(seen["no_links"], True)
        self.assertEqual(self.app.jobs.jobs, {})


class WritableFolders(unittest.TestCase):
    """The lab's Synology NFSv4 servers answer access(W_OK) with "no" for folders where writing works: Check must try to
    create a file, and the folder picker must not take that "no" for an answer."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.target = remote.Target({"name": "local", "host": "127.0.0.1"})

    def tearDown(self):
        for p in self.root.iterdir():
            if p.is_dir():
                p.chmod(0o755)
        self.tmp.cleanup()

    def check(self, folder):
        results = pipelines.check_paths(self.target, [], [], [], str(folder))
        self.assertEqual([(r["what"], r["path"]) for r in results], [("output folder", str(folder))])
        return results[0]["ok"], results[0]["detail"]

    def folder(self, name, mode):
        p = self.root / name
        p.mkdir()
        p.chmod(mode)
        return p

    def test_check_does_not_ask_access(self):
        seen = []

        class Fake:
            def run(self, command, timeout=60):
                seen.append(command)
                return 0, "", ""

        pipelines.check_paths(Fake(), [], ["wget"], ["/d/in"], "/d/it's out", shared=True)
        self.assertNotRegex(seen[0], r"(\[|test)\s+(!\s+)?-w\s")
        self.assertEqual(bash_ok(seen[0]), (True, ""))

    def test_check_writable_and_missing_folders(self):
        for p in (self.folder("it's a folder: here", 0o755), self.root / "new" / "deeper"):  # a missing one is made
            ok, detail = self.check(p)
            self.assertTrue(ok, detail)
            self.assertRegex(detail, r"^writable, \S+ free$")
            self.assertEqual(os.listdir(str(p)), [])  # nothing left behind

    def test_check_says_why(self):
        (self.root / "file").write_text("")
        self.assertEqual(self.check(self.root / "file" / "x"), (False, "not writable: Not a directory"))
        if os.geteuid() == 0:
            self.skipTest("root writes everywhere")
        locked = self.folder("locked: a\tb", 0o555)
        self.assertEqual(self.check(locked), (False, "not writable: Permission denied"))  # mktemp's reason
        self.assertEqual(self.check(locked / "x" / "y"), (False, "not writable: Permission denied"))  # mkdir's
        self.assertEqual(os.listdir(str(locked)), [])

    def test_picker_note(self):
        with mock.patch("folders.os.access", return_value=False):  # as on /nfs/Zeus
            self.assertTrue(folders.looks_writable(self.folder("open", 0o777)))
            self.assertTrue(folders.looks_writable(self.folder("own", 0o700)))
            self.assertFalse(folders.looks_writable(self.folder("locked", 0o555)))
            self.assertFalse(folders.looks_writable(self.folder("others", 0o577)))  # the owner's bits count, not the others'
            self.assertFalse(folders.looks_writable(self.root / "missing"))
            self.assertIs(folders.list_folder(str(self.root / "open"))["writable"], True)
        self.assertEqual(os.listdir(str(self.root / "open")), [])  # browsing writes nothing


class Fixes(unittest.TestCase):
    """Bulk and single-cell job scripts, job records and the API."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        self.app = server.App(self.tmp.name, "", 60)
        self.admin = {"user": remote.SERVICE_USER, "admin": True}
        self.local = self.app.servers.default()["host"] in remote.LOCAL

    def tearDown(self):
        self.tmp.cleanup()

    def test_rnaseq_again_with_other_samples(self):
        root = Path(self.tmp.name)
        (root / "src").mkdir()
        (root / "wrap").mkdir()
        (root / "wrap" / "RNAseq.sh").write_text('echo "RNAseq.sh $*"; ls fastq | tr "\\n" " "; echo\n')
        for n in ("WT_1", "WT_2", "KO_1", "KO_2"):
            for r in ("R1", "R2"):
                (root / "src" / "{}_{}.fastq.gz".format(n, r)).write_text(n)

        def run(names, lanes=()):
            samples = [{"name": n, "group": n[:2], "r1": [str(root / "src" / "{}_R1.fastq.gz".format(n))] * (2 if n in lanes else 1),
                        "r2": [str(root / "src" / "{}_R2.fastq.gz".format(n))] * (2 if n in lanes else 1)} for n in names]
            body = pipelines.bulk_script({"assay": "rnaseq", "output": str(root / "out"), "samples": samples}, str(root / "wrap"))
            return subprocess.run(["bash", "-Eeuo", "pipefail", "-c", body], capture_output=True, text=True)
        self.assertEqual(run(["WT_1", "WT_2", "KO_1", "KO_2"]).returncode, 0)
        proc = run(["WT_1", "KO_1", "KO_2"])  # WT_2 left out: its link from the first run is gone, not a sample
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(sorted(os.listdir(str(root / "out" / "fastq"))),
                         sorted("{}_{}.fastq.gz".format(n, r) for n in ("WT_1", "KO_1", "KO_2") for r in ("R1", "R2")))
        self.assertEqual((root / "out" / "meta.txt").read_text(), "Sample\tGroup\nKO_1\tKO\nKO_2\tKO\nWT_1\tWT\n")
        self.assertEqual(run(["WT_1", "KO_1"], lanes=("KO_1",)).returncode, 0)  # KO_1 joined: a file, not a link
        proc = run(["WT_1", "KO_2"])  # the joined KO_1 file is not removed: the run stops and says why
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not samples of this run", proc.stderr)
        self.assertTrue((root / "src" / "WT_2_R1.fastq.gz").exists())  # sources are never touched

    def test_cutrun_cuttag_options(self):
        for assay in ("cutrun", "cuttag"):
            with self.assertRaises(ValueError):
                bulk(assay, aligner="chromap")
            with self.assertRaises(ValueError):
                bulk(assay, paired=False)
            self.assertTrue(bash_ok(bulk(assay))[0])
        self.assertIn(" -c ", bulk("chipseq", aligner="chromap"))
        self.assertIn(" -s ", bulk("chipseq", paired=False))

    def test_cellranger_names(self):
        def sc(mode, names, **extra):
            p = {"mode": mode, "output": "/o", "genome": "hg38", "samples": [{"name": n, "prefix": "P", "dirs": ["/f"]} for n in names],
                 "pairs": [{"name": n, "gex": {"prefix": "G", "dirs": ["/g"]}, "atac": {"prefix": "A", "dirs": ["/a"]}} for n in names]}
            p.update(extra)
            return pipelines.singlecell_script(p, "/w")
        with self.assertRaises(ValueError):
            sc("gex", ["HCASMC_0.5pct"])
        with self.assertRaises(ValueError):
            sc("atac", ["a" * 65])
        with self.assertRaises(ValueError):
            sc("multiome", ["a" * 65])
        self.assertIn("--id " + "a" * 70, sc("gex", ["a" * 70]))  # the wrapper limits ATAC / ARC names only
        self.assertIn("--id HCASMC_0_5pct", sc("gex", ["HCASMC_0_5pct"]))
        with self.assertRaises(ValueError):  # Seurat on existing outputs: duplicated sample names
            sc("gex", [], skip_count=True, existing=[{"name": "a", "outs": "/x/outs"}, {"name": "a", "outs": "/y/outs"}],
               seurat={"run": True})
        libs = fastq.group_10x(files("/x/HCASMC_0.5pct_S1_L001_R1_001.fastq.gz", "/x/HCASMC_0.5pct_S1_L001_R2_001.fastq.gz"))
        self.assertEqual(libs[0]["name"], "HCASMC_0_5pct")
        self.assertEqual(fastq.pair_multiome([dict(libs[0], kind="gex")])[0]["name"], "HCASMC_0_5pct")
        self.assertEqual(fastq.run_name("x" * 80), "x" * 64)
        need, tools = pipelines.singlecell_requirements({"mode": "gex", "rna_version": 9, "skip_count": True,
                                                         "seurat": {"run": True}}, "/w")
        self.assertEqual(tools, ["Rscript"])  # no Cell Ranger for the Seurat analysis of existing outputs

    def test_reference_is_rds(self):
        for path in ("/x/ref.h5ad", "/x/ref.h5seurat", "x/ref.rds"):
            with self.assertRaises(ValueError):
                self.app.reference({"path": path}, self.admin)
        self.assertEqual(self.app.reference({"path": "/x/ref.RDS"}, self.admin), {"state": "none"})
        with self.assertRaises(PermissionError):  # an .rds can carry code: never in this service's account for others
            self.app.reference({"path": "/x/ref.rds", "start": True}, {"user": "guest", "admin": False})

    def test_buckets_from_the_settings(self):
        import download
        saved = (download.DEFAULT_BUCKETS, server.BUILTIN_BUCKETS)
        try:
            server.BUILTIN_BUCKETS = {"lab-b": {"profile": "builtin", "region": "us-west-1"}}
            parse = lambda: self.app.download("parse", {"text": "s3://lab-b/run/"}, self.admin)["sources"][0]  # noqa: E731
            self.assertEqual((parse()["profile"], parse()["region"]), ("builtin", "us-west-1"))
            self.app.settings.update({"buckets": {"lab-b": {"profile": "lab", "region": "us-east-2"}}})
            self.assertEqual((parse()["profile"], parse()["region"]), ("lab", "us-east-2"))  # no restart needed
            self.app.settings.update({"buckets": {}})
            self.assertEqual((parse()["profile"], parse()["region"]), ("builtin", "us-west-1"))  # back to the built-in
            self.assertEqual(server.BUILTIN_BUCKETS, {"lab-b": {"profile": "builtin", "region": "us-west-1"}})
        finally:
            download.DEFAULT_BUCKETS, server.BUILTIN_BUCKETS = saved

    def test_continue_keeps_the_environment_lines(self):
        started = []
        self.app.jobs._launch = lambda job, files: started.append((job, files))  # nothing runs
        qc = {"mode": "gex", "output": str(Path(self.tmp.name) / "sc"), "genome": "hg38",
              "samples": [{"name": "s1", "prefix": "S1", "dirs": ["/f"]}], "seurat": {"run": True, "review": True}}
        parent = self.app.singlecell("run", {"params": qc, "setup": "conda activate sc"}, self.admin)
        self.assertEqual(self.app.jobs.get(parent["id"])["setup"], "conda activate sc")
        self.app.singlecell("continue", {"job": parent["id"], "thresholds": [{"sample_id": "s1", "min_features": "200"}]},
                            self.admin)
        job, files = started[-1]
        self.assertEqual(job["parent"], parent["id"])
        self.assertIn("conda activate sc", files["setup.sh"][0].decode())
        self.assertEqual(job["setup"], "conda activate sc")

    def test_job_left_starting_by_a_restart(self):
        if not self.local:
            self.skipTest("not on a configured server")
        record = {"id": "abcdefabcdef", "kind": "test", "title": "t", "owner": "x", "created": time.time(),
                  "server": self.app.servers.default()["id"], "server_name": "here", "account": "", "auth": "key",
                  "folder": self.tmp.name, "job_dir": str(Path(self.tmp.name) / "never-made"), "state": "starting",
                  "step": "Starting", "pid": None, "email": "", "notified": False, "params": {}}
        (Path(self.tmp.name) / "jobs" / "abcdefabcdef.json").write_text(json.dumps(record))
        app = server.App(self.tmp.name, "", 60)  # the service started again
        job = app.jobs.get("abcdefabcdef")
        app.jobs.launching.add(job["id"])
        app.jobs.tick()
        self.assertEqual(job["state"], "starting")  # its start is under way: left alone
        app.jobs.launching.clear()
        app.jobs.tick()
        self.assertEqual(job["state"], "failed")  # it never started (no job folder)
        app.jobs.remove(job)
        self.assertNotIn("abcdefabcdef", app.jobs.jobs)

    def test_remote_log_offsets_count_bytes(self):
        if not self.local:
            self.skipTest("not on a configured server")
        d = Path(self.tmp.name) / "job"
        d.mkdir()
        (d / "log").write_bytes(b"ok \xff\xfe bad\n\xc3\xa9t\xc3\xa9\n")  # no run.sh: read on the server, not here
        job = {"id": "abcdefabcdef", "auth": "key", "account": "", "server": self.app.servers.default()["id"], "job_dir": str(d)}
        text, offset, size = self.app.jobs.log(job, 0)
        self.assertEqual((offset, size), (16, 16))
        self.assertTrue(text.endswith("été\n"))
        self.assertEqual(self.app.jobs.log(job, offset)[:2], ("", 16))

    def test_svg_is_sandboxed(self):
        out = Path(self.tmp.name) / "out"
        out.mkdir()
        (out / "fig.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>")
        job = {"id": "abcdefabcdef", "owner": self.admin["user"], "auth": "key", "account": "", "folder": str(out),
               "job_dir": str(out / ".omics-workbench" / "abcdefabcdef"), "server": self.app.servers.default()["id"]}
        self.app.jobs.jobs[job["id"]] = job
        data, ctype, headers = self.app.api_jobs("GET", [job["id"], "file"], {"name": "fig.svg"}, {}, self.admin)
        self.assertEqual((ctype, headers), ("image/svg+xml", {"Content-Security-Policy": "sandbox"}))
        self.assertEqual(len(self.app.api_jobs("GET", [job["id"], "file"], {"name": "fig.svg"}, {}, self.admin)), 3)


class Gateway(unittest.TestCase):
    def test_routes_and_forwarded_for(self):
        import http.server
        import threading
        import urllib.request
        seen = []

        class Backend(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.server.name, self.path, self.headers.get("X-Forwarded-For"), self.headers.get("X-Forwarded-Prefix"),
                             self.headers.get("X-Remote-User")))
                body = json.dumps({"ok": True}).encode() * 2000
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        backends = {}
        for name in ("hub", "canvas", "workbench", "auth", "great", "alphagenome"):
            b = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Backend)
            b.name = name
            threading.Thread(target=b.serve_forever, daemon=True).start()
            backends[name] = b
        sys.path.insert(0, str(APP.parent / "gateway"))
        import gateway as gw
        g = gw.Server(("127.0.0.1", 0), gw.Gateway)
        g.ports = {k: v.server_address[1] for k, v in backends.items()}
        g.ports["jupyter"] = 0
        g.server_name_, g.log, g.log_lock = "test", None, threading.Lock()
        threading.Thread(target=g.serve_forever, daemon=True).start()
        base = "http://127.0.0.1:{}".format(g.server_address[1])
        for path in ("/", "/workbench/api/x", "/genome-canvas/api/y?z=1", "/auth/login", "/alphagenome/api/genes?c=1"):
            req = urllib.request.Request(base + path, headers={"X-Remote-User": "evil", "X-Forwarded-Prefix": "/evil"})
            data = urllib.request.urlopen(req).read()
            self.assertEqual(len(data), len(json.dumps({"ok": True})) * 2000)
        names = [s[0] for s in seen]
        self.assertEqual(names, ["hub", "workbench", "canvas", "auth", "alphagenome"])
        self.assertEqual(seen[4][1], "/alphagenome/api/genes?c=1")  # the path stays: the Atlas has basePath /alphagenome
        self.assertEqual(seen[2][1], "/api/y?z=1")
        self.assertEqual(seen[2][3], "/genome-canvas")
        self.assertIsNone(seen[0][3])
        self.assertTrue(all(s[2] == "127.0.0.1" and s[4] is None for s in seen))
        r = urllib.request.urlopen(urllib.request.Request(base + "/great"), timeout=5)
        self.assertTrue(r.geturl().endswith("/great/"))
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/lab")  # no JupyterLab configured
        # the access log: the lab dashboard's checks are served but not written down
        import io
        g.log = io.StringIO()
        urllib.request.urlopen(urllib.request.Request(base + "/", headers={"User-Agent": "LabDashboard"})).read()
        urllib.request.urlopen(urllib.request.Request(base + "/", headers={"User-Agent": "Mozilla/5.0"})).read()
        time.sleep(0.2)
        lines = g.log.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn('"Mozilla/5.0"', lines[0])
        for b in backends.values():
            b.shutdown()
        g.shutdown()


class GpuMonitor(unittest.TestCase):
    """The collector with a fake nvidia-smi on PATH: GPUs, the processes holding their memory and the history columns."""

    def test_gpus_and_their_processes(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "nvidia-smi"
            fake.write_text("#!/bin/sh\n"
                            "case \"$1\" in --query-gpu=*) echo '0, NVIDIA L4, 97, 7179, 23034, 61, GPU-a'; "
                            "echo '1, NVIDIA L4, 3, 0, 23034, 40, GPU-b';;\n"
                            "--query-compute-apps=*) echo \"GPU-a, $PPID, 7172\";; esac\n")
            fake.chmod(0o755)
            env = dict(os.environ, PATH="{}:{}".format(d, os.environ["PATH"]))
            out = subprocess.run([sys.executable, "-"], input=servers.COLLECTOR, capture_output=True, text=True, env=env, timeout=60)
        data = json.loads(out.stdout.strip().splitlines()[-1])
        first, second = data["gpus"]
        self.assertEqual((first["index"], first["util"], first["mem_total"]), (0, 97.0, 23034 * 2**20))
        self.assertEqual(len(first["processes"]), 1)
        self.assertEqual(first["processes"][0]["mem"], 7172 * 2**20)
        self.assertNotEqual(first["processes"][0]["user"], "?")  # the collector's own pid, found by ps
        self.assertEqual(second["processes"], [])
        self.assertEqual(servers.gpu_sample(data["gpus"]), [50.0, round(100 * 7179 / 46068, 1)])
        self.assertEqual(servers.gpu_sample([]), [None, None])


if __name__ == "__main__":
    unittest.main()
