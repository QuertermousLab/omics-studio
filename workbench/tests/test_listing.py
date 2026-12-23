"""Large and mixed deliveries: the whole list is kept on the server, the page gets it folder by folder, and folders can be
chosen with every transport. The names are invented. The scripts run for real where the programs are installed, against
servers on this machine (rclone and aws against a small S3)."""

import functools
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

import bcl  # noqa: E402
import download  # noqa: E402
import server  # noqa: E402

GUEST = {"user": "guest", "admin": False}
MB = 10**6


def delivery(interop=6000, samples=52):
    """Sorted by path, the upper-case InterOp files come before fastq/."""
    files = {"InterOp/C{}.1/Metric{}Out.bin".format(i // 20 + 1, i % 20): 1000 for i in range(interop)}
    files.update({"RunInfo.xml": 5000, "RunParameters.xml": 9000, "reports/summary.html": 100})
    files.update({"fastq/Sample{:02d}_S{}_L001_R{}_001.fastq.gz".format(s, s, r): 7 * MB for s in range(1, samples + 1) for r in (1, 2)})
    return files


def entries(files):
    dirs = {p.rsplit("/", i)[0] for p in files for i in range(1, p.count("/") + 1)}
    return sorted([{"path": d, "bytes": None, "dir": True} for d in dirs] + [{"path": p, "bytes": n, "dir": False} for p, n in files.items()],
                  key=lambda e: e["path"])


def only(text):
    return download.parse_input(text)["sources"][0]


class Listings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-listing-")
        os.environ.pop("OMICS_CANVAS_AUTH", None)
        self.app = server.App(self.tmp + "/state", "", 60)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def tool(self, name, text):
        folder = Path(self.tmp, "bin")
        folder.mkdir(exist_ok=True)
        (folder / name).write_text(text)
        os.chmod(str(folder / name), 0o755)
        return mock.patch.dict(os.environ, {"PATH": "{}:{}".format(folder, os.environ["PATH"])})

    def listed(self, files, **listing):
        """A source this server has listed."""
        src = only("s3://some-bucket/run7/")
        self.app.remember_source(GUEST, src)
        with mock.patch.object(download, "list_remote", return_value=dict({"entries": entries(files), "truncated": False, "transport_used": "x",
                                                                           "transport_index": 0, "errors": []}, **listing)):
            return src, self.app.download("list", {"source": src["id"]}, GUEST)

    def test_everything_is_listed(self):
        files = delivery()
        Path(self.tmp, "rows.json").write_text(json.dumps([{"Path": e["path"], "Size": e["bytes"] or 0, "IsDir": e["dir"]} for e in entries(files)]))
        with self.tool("rclone", "#!/bin/bash\ncat {}/rows.json\n".format(self.tmp)):
            r = download.list_remote(dict(only("s3://some-bucket/run7/"), region="us-east-1"))
        self.assertFalse(r["truncated"])
        self.assertEqual(sum(not e["dir"] for e in r["entries"]), len(files))
        self.assertEqual(bcl.contents(r["entries"])["fastq"], 104)
        with self.tool("rclone", "#!/bin/bash\nexit 1\n"), self.tool("aws", "#!/bin/bash\n" + "".join(
                "echo '2026-01-01 00:00:00 {} run7/{}'\n".format(n, p) for p, n in (("b/x", 5), ("b/", 0), ("a.txt", 7)))):
            r = download.list_remote(dict(only("s3://some-bucket/run7/"), region="us-east-1"))
        self.assertEqual([e["path"] for e in r["entries"]], ["a.txt", "b", "b/x"])

    def test_the_page_gets_folders(self):
        files = delivery()
        src, r = self.listed(files)
        self.assertNotIn("entries", r)
        self.assertLess(len(json.dumps(r)), 3000)
        self.assertEqual((r["totals"]["files"], r["totals"]["bytes"], r["contents"]["fastq"]), (len(files), sum(files.values()), 104))
        top = r["folder"]["entries"]
        self.assertEqual([e["name"] for e in top], ["fastq", "InterOp", "reports", "RunInfo.xml", "RunParameters.xml"])  # FASTQ first
        self.assertEqual(top[0], {"name": "fastq", "dir": True, "files": 104, "bytes": 104 * 7 * MB, "fastq": 104})
        self.assertEqual((top[1]["files"], top[1]["fastq"]), (6000, 0))
        ask = lambda path, offset=0: self.app.download("folder", {"source": src["id"], "path": path, "offset": offset}, GUEST)
        self.assertEqual(len(ask("fastq")["entries"]), 104)
        self.assertEqual(ask("InterOp")["total"], 300)
        self.assertEqual(ask("InterOp/C1.1")["total"], 20)  # not C10.1 ...
        self.assertEqual(ask("nothing")["total"], 0)
        with self.assertRaises(KeyError):  # another person's source
            self.app.download("folder", {"source": src["id"], "path": ""}, {"user": "other", "admin": False})
        # in parts, each entry once
        src, r = self.listed({"big/f{:05d}".format(i): 1 for i in range(1234)})
        got = [ask("big", o) for o in (0, 500, 1000)]
        self.assertEqual([len(g["entries"]) for g in got], [500, 500, 234])
        self.assertEqual(len({e["name"] for g in got for e in g["entries"]}), 1234)

    def test_sizes_and_selection(self):
        files = delivery()
        src, _ = self.listed(files)
        plan = lambda selection: self.app.download("plan", {"source": src["id"], "dest": "/M/x", "selection": selection}, GUEST)
        r = plan(None)
        self.assertEqual((r["count"], r["bytes"], len(r["files"])), (len(files), sum(files.values()), 200))
        for selection in (["fastq"], [{"path": "fastq", "dir": True}], [{"path": "fastq", "dir": True}, "fastq/Sample01_S1_L001_R1_001.fastq.gz"]):
            r = plan(selection)
            self.assertEqual((r["count"], r["bytes"]), (104, 104 * 7 * MB))
        self.assertEqual(plan(["RunInfo.xml", "reports"])["count"], 2)
        self.assertEqual(plan(["fast"])["count"], 0)  # a name, not the beginning of one

    def test_a_cut_list(self):
        files = delivery()
        src, r = self.listed(files, truncated=True)
        self.assertTrue(r["truncated"])
        self.assertTrue(r["contents"]["truncated"])
        options = lambda **k: self.app.download_options({"server": "", "options": k}, src, True)
        for selection, size in ((None, 0), (["fastq"], 0), (["RunInfo.xml"], 5000), (["fastq", "RunInfo.xml"], 0)):
            plan = download.plan(src, {}, selection, "/M/x", options())
            self.assertEqual(server.plan_size(plan), size, selection)  # a folder may hold more than was listed
            self.assertEqual(any("Only the first 6107 files" in n for n in plan["notes"]), not size)
        # file by file, what was not listed would be left out without a word
        with mock.patch.object(download, "guard", lambda *a: {}):
            sftp = only("sftp://u:pw@example.org/d/")
            script = lambda cut, sel=None: download.plan(sftp, {}, sel, "/M/x", dict(options(), entries=entries(files), truncated=cut))["script"]
            self.assertIn("wb_scp 22 PASSWORD 'u@example.org:/d/*' .", script(True))
            self.assertIn("wb_scp 22 PASSWORD 'u@example.org:/d/fastq/*' ./fastq/ -r", script(True, ["fastq"]))
            self.assertIn("RunInfo.xml ./RunInfo.xml", script(True, ["RunInfo.xml"]))
            self.assertNotIn(" -r || return 1", script(False, ["fastq"]))  # 104 files, all known
            self.assertLess(len(script(False)), 200000)  # 6,107 files: by folders
            web = only("https://example.org/d/")
            for cut, usable in ((False, True), (True, False)):
                text = download.plan(web, {}, ["fastq"], "/M/x", dict(options(), entries=entries(files), truncated=cut))["script"]
                self.assertEqual("wb_curl_0()" in text, usable)
            with self.assertRaisesRegex(ValueError, "curl copies files"):
                download.plan(web, {}, None, "/M/x", dict(options(), entries=entries(files), method="curl"))

    def test_what_arrived_before_the_time_limit(self):
        """A listing stopped by its time limit gives what it has, marked as cut."""
        with mock.patch.object(download, "_tcp_ok", return_value=True), \
                self.tool("lftp", "#!/bin/bash\ncat > /dev/null\necho '-rw-r--r-- u/g 12 2026-01-01 00:00 /d/a.txt'\nprintf -- '-rw-r--r-- u/g 12 2026-01-01 00:00 /d/cut'\nexec sleep 30\n"):
            r = download.list_remote(only("ftp://example.org/d/"), timeout=1)
        self.assertTrue(r["truncated"], r)
        self.assertEqual([e["path"].split("/")[-1] for e in r["entries"]], ["a.txt"])

    def test_two_hundred_thousand(self):
        files = {"L{:03d}/T{:02d}/f{:03d}.bin".format(i // 10000, i // 500 % 20, i % 500): 10 for i in range(199800)}
        files.update({"fastq/s{}.fastq.gz".format(i): 10 for i in range(200)})
        started = time.time()
        src, r = self.listed(files)
        self.assertEqual(r["totals"]["files"], 200000)
        self.app.download("folder", {"source": src["id"], "path": "L001/T03"}, GUEST)
        r = self.app.download("plan", {"source": src["id"], "dest": "/M/x", "selection": None}, GUEST)
        self.assertLess(len(json.dumps(r)), 200000)
        self.app.download("plan", {"source": src["id"], "dest": "/M/x", "selection": [{"path": "fastq", "dir": True}]}, GUEST)
        self.assertLess(time.time() - started, 60)  # some 6 s here

    def test_memory_is_bounded(self):
        with mock.patch.object(server, "LISTED_MAX", 250):
            held = []
            for i in range(4):
                src = only("s3://some-bucket/run{}/".format(i))
                self.app.remember_source(GUEST, src)
                self.app.keep_listing(src, {"entries": [{"path": "x", "bytes": 1, "dir": False}] * 100})
                held.append(src)
        self.assertEqual([bool(s.get("listing")) for s in held], [False, False, True, True])
        with self.assertRaisesRegex(ValueError, "List the files again"):
            self.app.download("folder", {"source": held[0]["id"], "path": ""}, GUEST)


class S3(http.server.BaseHTTPRequestHandler):
    """ListObjectsV2 and GetObject of one bucket, for rclone and aws."""
    protocol_version = "HTTP/1.1"
    objects = {}

    def log_message(self, *args):
        pass

    def answer(self, status, body=b"", **headers):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        if "Content_Length" not in headers:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        key = urllib.parse.unquote(url.path).partition("/some-bucket")[2].lstrip("/")
        if not key:
            enc = lambda k: urllib.parse.quote(k, safe="/")
            keys = [k for k in sorted(self.objects) if k.startswith(query.get("prefix", ""))]
            cut, common = query.get("delimiter"), []
            if cut:
                n = len(query.get("prefix", ""))
                common = sorted({k[:k.index(cut, n) + 1] for k in keys if cut in k[n:]})
                keys = [k for k in keys if cut not in k[n:]]
            rows = "".join("<Contents><Key>{}</Key><LastModified>2026-01-01T00:00:00.000Z</LastModified><ETag>&quot;x&quot;</ETag><Size>{}</Size>"
                           "<StorageClass>STANDARD</StorageClass></Contents>".format(enc(k), len(self.objects[k])) for k in keys)
            rows += "".join("<CommonPrefixes><Prefix>{}</Prefix></CommonPrefixes>".format(enc(c)) for c in common)
            return self.answer(200, ('<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Name>some-bucket</Name><EncodingType>url'
                                     "</EncodingType><KeyCount>{}</KeyCount><MaxKeys>1000</MaxKeys><IsTruncated>false</IsTruncated>{}</ListBucketResult>").format(
                                         len(keys), rows).encode(), Content_Type="application/xml")
        if key not in self.objects:
            return self.answer(404)
        data = self.objects[key]
        self.answer(200, data, Last_Modified="Thu, 01 Jan 2026 00:00:00 GMT", ETag='"x"', Content_Type="application/octet-stream", Content_Length=str(len(data)))

    do_HEAD = do_GET


class FolderSelection(unittest.TestCase):
    """fastq/ and one more file of a delivery, with each tool that is installed."""

    FILES = {"InterOp/a.bin": b"i", "InterOp/fastq/no.bin": b"n", "RunInfo.xml": b"xml", "fastq/s1_R1.fastq.gz": b"r1" * 9, "fastq/deep/er/s2 [x]*.fastq.gz": b"r2",
             "fastq2/other.fastq.gz": b"o", "x[1]y.txt": b"glob", "x1y.txt": b"not this"}
    CHOSEN = {"fastq/s1_R1.fastq.gz", "fastq/deep/er/s2 [x]*.fastq.gz", "x[1]y.txt"}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-select-")
        self.job = self.tmp + "/job"
        os.makedirs(self.job)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def serve(self, handler):
        s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (s.shutdown(), s.server_close()))
        return s.server_address[1]

    def got(self, src, method, env=None):
        listing = entries({p: len(d) for p, d in self.FILES.items()})
        dest = self.tmp + "/dest-" + method
        p = download.plan(src, {}, [{"path": "fastq", "dir": True}, {"path": "x[1]y.txt", "dir": False}], dest, {"entries": listing, "method": method, "keep_levels": 0})
        self.assertEqual({f["dest"][len(dest) + 1:] for f in p["files"]}, self.CHOSEN)
        r = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", p["script"]], env=dict(os.environ, WB_JOB_DIR=self.job, WB_RETRY_DELAY="0", **(env or {})),
                           cwd=self.job, capture_output=True, text=True, timeout=200)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        found = {str(f.relative_to(dest)): f.read_bytes() for f in Path(dest).rglob("*") if f.is_file()}
        self.assertEqual(found, {k: self.FILES[k] for k in self.CHOSEN}, method)

    def test_http(self):
        for rel, data in self.FILES.items():
            f = Path(self.tmp, "served", "d", rel)
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass
        port = self.serve(functools.partial(Quiet, directory=self.tmp + "/served"))
        for tool in ("wget", "curl"):
            if shutil.which(tool):
                with self.subTest(tool=tool):
                    self.got(only("http://127.0.0.1:{}/d/".format(port)), tool)

    def test_s3(self):
        S3.objects = {"run7/" + k: v for k, v in self.FILES.items()}
        url = "http://127.0.0.1:{}".format(self.serve(S3))
        Path(self.tmp, ".aws").mkdir()
        Path(self.tmp, ".aws", "credentials").write_text("[default]\naws_access_key_id = test\naws_secret_access_key = test\n")
        env = {"HOME": self.tmp, "AWS_ENDPOINT_URL": url, "RCLONE_S3_ENDPOINT": url, "RCLONE_S3_FORCE_PATH_STYLE": "true", "AWS_EC2_METADATA_DISABLED": "true",
               "AWS_MAX_ATTEMPTS": "1", "RCLONE_CONFIG": "/dev/null"}
        src = dict(only("s3://some-bucket/run7/"), region="us-east-1", profile="default")
        for tool in ("rclone", "aws"):
            if shutil.which(tool) and not (tool == "rclone" and "v1.5" in subprocess.run(["rclone", "version"], capture_output=True, text=True).stdout[:12]):
                with self.subTest(tool=tool):
                    self.got(src, tool, env)

    def test_ssh_and_ftp_scripts(self):
        sel, o = ["fastq", "x[1]y.txt"], {"entries": entries({p: len(d) for p, d in self.FILES.items()})}
        s = download.plan(only("sftp://u:pw@example.org/d/"), {}, sel, "/M/x", o)["script"]
        self.assertIn('mirror -c --parallel=4 --use-pget-n=8 --verbose "/d/fastq" "/M/x/d/fastq"', s)
        self.assertIn('pget -c -n 8 "/d/x[1]y.txt" -o "/M/x/d/x[1]y.txt"', s)
        self.assertIn("get -a -r /d/fastq/* /M/x/d/fastq/", s)
        self.assertIn("mkdir -p -- /M/x/d /M/x/d/fastq", s)
        self.assertNotIn("InterOp", s)
        s = download.plan(only("ftp://example.org/d/"), {}, sel, "/M/x", o)["script"]
        self.assertIn('mirror -c --parallel=4 --use-pget-n=8 --verbose "/d/fastq" "/M/x/d/fastq"', s)
        self.assertRegex(s, r"--cut-dirs=2 .* -P /M/x/d/fastq -- ftp://example.org/d/fastq/")


if __name__ == "__main__":
    unittest.main()
