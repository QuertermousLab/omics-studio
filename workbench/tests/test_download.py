"""Tests of workbench/download.py (python -m unittest discover workbench/tests).

Offline by default. Tests that reach GEO / ENA / NCBI run only with WB_NET_TESTS=1.
The end-to-end tests run generated scripts against a local HTTP server (wget / curl must be installed).
"""

import base64
import functools
import hashlib
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import download  # noqa: E402

NET = os.environ.get("WB_NET_TESTS") == "1"

NOVOGENE = """Dear Customer,

Your sequencing data are ready for download.

HOST:sftp://usftp23.novogene.com  PORT:3022  Account:X000SC00000000-Z01-F001  Password:Xy12abCD

Linux / Mac users:
lftp -c 'set sftp:auto-confirm yes;set net:max-retries 20;open sftp://X000SC00000000-Z01-F001:[Xy12abCD@usftp23.novogene.com](mailto:Xy12abCD@usftp23.novogene.com); mirror --verbose --use-pget-n=8 -c'

Windows users: FileZilla https://urldefense.com/v3/__https://filezilla-project.org/download.php__;!!Nmw4Hv0!xyz$
Check the progress of your project: http://data-deliver.novogeneusa.com/login/X000SC00000000-Z01-F001
Best regards
"""

MEDGENOME = """Hi,

Please find the data access details below.

 * Host: *sftp://portal-us.medgenome.com*
 * Port: *2424*
 * Enter Data Access User ID: *P0000000_01012026*
 * Enter Data Access Password: *q1W2e3R4t5Y6*
 * Browser URL: *https://portal-us.medgenome.com/P0000000_01012026/*

To download one file:
wget --user=P0000000_01012026 --password='q1W2e3R4t5Y6' https://portal-us.medgenome.com/P0000000_01012026/FASTQ/09-1328_-_Replicate_1_R1.fastq.gz
To download the folder:
wget --user=P0000000_01012026 --password='q1W2e3R4t5Y6' -r -np -nH --cut-dirs=1 --reject "index.html*" https://portal-us.medgenome.com/P0000000_01012026/FASTQ/
"""

# the lab's buckets live in its settings (Admin → Workbench); these stand in for them
download.DEFAULT_BUCKETS.update({"example-delivery": {"region": "us-east-2", "profile": "default"},
                                 "partner-bucket": {"region": "us-east-1", "profile": "partner-bucket"}})
S3_EXAMPLE = "s3://example-delivery/WALKUP-00000/260101_SL-EXD_0000_A00000AAAA/1234_1000000000"

GEO_FIXTURE = {
    "accession": "GSE100118", "title": "Test series", "summary": "", "warnings": [],
    "samples": [
        {"gsm": "GSM2672119", "title": "C9.2 (RNA-Seq)", "characteristics": {"stage": "Blastocyst"},
         "runs": [{"run": "SRR5710433", "layout": "PAIRED", "bytes": 144271, "reads": 1266, "fastq": [
             {"url": "https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR571/003/SRR5710433/SRR5710433_1.fastq.gz",
              "ftp_url": "ftp://ftp.sra.ebi.ac.uk/vol1/fastq/SRR571/003/SRR5710433/SRR5710433_1.fastq.gz",
              "name": "SRR5710433_1.fastq.gz", "bytes": 75524, "md5": "fc34b5486452908dec22f1da243113b3"},
             {"url": "https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR571/003/SRR5710433/SRR5710433_2.fastq.gz",
              "ftp_url": "ftp://ftp.sra.ebi.ac.uk/vol1/fastq/SRR571/003/SRR5710433/SRR5710433_2.fastq.gz",
              "name": "SRR5710433_2.fastq.gz", "bytes": 68747, "md5": "ee5133d2fd77aa56dc0d83238cf34bc2"}]}],
         "supplementary": [{"name": "GSM2672119_counts.txt.gz",
                            "url": "https://ftp.ncbi.nlm.nih.gov/geo/samples/GSM2672nnn/GSM2672119/suppl/GSM2672119_counts.txt.gz",
                            "bytes": None}]},
        {"gsm": "GSM2672120", "title": "C9.3 / odd: name", "characteristics": {},
         "runs": [{"run": "SRR5710434", "layout": "SINGLE", "bytes": None, "fastq": [], "source": "SRA"},
                  {"run": "SRR5710435", "layout": "SINGLE", "bytes": 10, "fastq": [
                      {"url": "https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR571/005/SRR5710435/SRR5710435.fastq.gz",
                       "ftp_url": "ftp://ftp.sra.ebi.ac.uk/vol1/fastq/SRR571/005/SRR5710435/SRR5710435.fastq.gz",
                       "name": "SRR5710435.fastq.gz", "bytes": 10, "md5": None}]}],
         "supplementary": []},
    ],
    "series_supplementary": [{"name": "GSE100118_rpkm.csv.gz",
                              "url": "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE100nnn/GSE100118/suppl/GSE100118_rpkm.csv.gz",
                              "bytes": 3984588, "bytes_approx": True}],
}


def bash_syntax_ok(script):
    proc = subprocess.run(["bash", "-n"], input=script, capture_output=True, text=True)
    return proc.returncode == 0, proc.stderr


def only(text):
    result = download.parse_input(text)
    assert len(result["sources"]) == 1, result
    return result["sources"][0], result["warnings"]


class ParseEmails(unittest.TestCase):
    def test_novogene(self):
        src, warnings = only(NOVOGENE)
        self.assertEqual(src["kind"], "remote")
        self.assertEqual(len(src["transports"]), 1)
        t = src["transports"][0]
        self.assertEqual((t["scheme"], t["host"], t["port"], t["user"]),
                         ("sftp", "usftp23.novogene.com", 3022, "X000SC00000000-Z01-F001"))
        self.assertTrue(t["has_password"])
        self.assertEqual(t["secret_ref"], "PASSWORD")
        self.assertEqual(src["secrets"], {"PASSWORD": "Xy12abCD"})
        self.assertEqual(src["secret_refs"], ["PASSWORD"])
        public = json.dumps(download.public_source(src)) + json.dumps(warnings)
        self.assertNotIn("Xy12abCD", public)
        self.assertTrue(any("data-deliver.novogeneusa.com" in w for w in warnings))
        self.assertNotIn("filezilla", json.dumps(src))

    def test_medgenome(self):
        src, warnings = only(MEDGENOME)
        self.assertEqual(src["kind"], "remote")
        schemes = [(t["scheme"], t["host"], t["port"], t["path"], t["user"]) for t in src["transports"]]
        self.assertEqual(schemes, [("sftp", "portal-us.medgenome.com", 2424, "", "P0000000_01012026"),
                                   ("https", "portal-us.medgenome.com", 443, "/P0000000_01012026/",
                                    "P0000000_01012026")])
        self.assertTrue(all(t["has_password"] and t["secret_ref"] == "PASSWORD" for t in src["transports"]))
        self.assertEqual(src["secrets"], {"PASSWORD": "q1W2e3R4t5Y6"})
        self.assertNotIn("q1W2e3R4t5Y6", json.dumps(download.public_source(src)) + json.dumps(warnings))

    def test_several_sources_in_one_paste(self):
        result = download.parse_input(NOVOGENE + "\n\n" + MEDGENOME + "\n" + S3_EXAMPLE + "\nGEO: GSE100118\n")
        kinds = [s["kind"] for s in result["sources"]]
        self.assertEqual(kinds, ["remote", "remote", "s3", "geo"])
        hosts = [s["transports"][0]["host"] for s in result["sources"][:2]]
        self.assertEqual(hosts, ["usftp23.novogene.com", "portal-us.medgenome.com"])
        self.assertEqual(result["sources"][0]["secrets"]["PASSWORD"], "Xy12abCD")
        self.assertEqual(result["sources"][1]["secrets"]["PASSWORD"], "q1W2e3R4t5Y6")
        self.assertEqual(len({s["id"] for s in result["sources"]}), 4)

    def test_ids_are_stable(self):
        a = download.parse_input(MEDGENOME)["sources"][0]["id"]
        b = download.parse_input(MEDGENOME)["sources"][0]["id"]
        self.assertEqual(a, b)

    def test_generic_labels(self):
        src, _ = only("**Server:** ftp.example.org\nProtocol: FTP\nUsername = bob\nPwd: `p@ss:w0rd!`\n")
        t = src["transports"][0]
        self.assertEqual((t["scheme"], t["host"], t["port"], t["user"]), ("ftp", "ftp.example.org", 21, "bob"))
        self.assertEqual(src["secrets"]["PASSWORD"], "p@ss:w0rd!")

    def test_chinese_labels(self):
        src, _ = only("主机：sftp.example.cn\n端口：2222\n用户名：alice\n密码：Secr3t\n")
        t = src["transports"][0]
        self.assertEqual((t["scheme"], t["host"], t["port"], t["user"]), ("sftp", "sftp.example.cn", 2222, "alice"))
        self.assertEqual(src["secrets"]["PASSWORD"], "Secr3t")

    def test_sshpass_sftp_command(self):
        src, _ = only("sshpass -p 'x1y2' sftp -P 2200 bob@data.example.org:/outgoing/run1")
        t = src["transports"][0]
        self.assertEqual((t["scheme"], t["host"], t["port"], t["user"], t["path"]),
                         ("sftp", "data.example.org", 2200, "bob", "/outgoing/run1"))
        self.assertEqual(src["secrets"]["PASSWORD"], "x1y2")

    def test_curl_user(self):
        src, _ = only("curl -u ann:pw9 -O https://files.example.com/run/a_R1.fastq.gz")
        t = src["transports"][0]
        self.assertEqual((t["scheme"], t["user"], t["path"]), ("https", "ann", "/run/a_R1.fastq.gz"))
        self.assertTrue(src["is_file"])
        self.assertEqual(src["secrets"]["PASSWORD"], "pw9")

    def test_url_with_credentials(self):
        src, _ = only("sftp://carol:p%40ss@seq.example.edu:2222/deliveries/2026/")
        t = src["transports"][0]
        self.assertEqual((t["host"], t["port"], t["user"], t["path"]),
                         ("seq.example.edu", 2222, "carol", "/deliveries/2026/"))
        self.assertEqual(src["secrets"]["PASSWORD"], "p@ss")
        self.assertNotIn("p@ss", json.dumps(download.public_source(src)))

    def test_plain_urls(self):
        result = download.parse_input("ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1000/suppl/GSE1000_RAW.tar\n"
                                      "https://example.org/data/run1/")
        a, b = result["sources"]
        self.assertEqual((a["kind"], a["is_file"]), ("url", True))
        self.assertEqual((b["kind"], b["is_file"], b["transports"][0]["path"]), ("url", False, "/data/run1/"))
        self.assertFalse(a["secrets"])

    def test_accessions(self):
        result = download.parse_input("GSE12345 GSM555 SRP000001 SRR1234567, ERR7654321 DRR000123 PRJNA172563 "
                                      "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE99nnn/GSE99999/suppl/")
        acc = [(s["kind"], s.get("accession")) for s in result["sources"] if s["kind"] in ("geo", "sra")]
        self.assertEqual(acc, [("geo", "GSE12345"), ("geo", "GSM555"), ("sra", "SRP000001"), ("sra", "SRR1234567"),
                               ("sra", "ERR7654321"), ("sra", "DRR000123"), ("sra", "PRJNA172563")])

    def test_nothing(self):
        result = download.parse_input("hello, nothing here")
        self.assertEqual(result["sources"], [])
        self.assertTrue(result["warnings"])

    def test_invalid_host_skipped(self):
        result = download.parse_input("https://exa$(id)mple.com/x.fastq.gz")
        self.assertFalse(any(s["kind"] in ("url", "remote") and "$" in s["transports"][0]["host"]
                             for s in result["sources"]))


class ParseS3(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(download, "aws_profiles", return_value={"default"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_known_bucket(self):
        src, warnings = only(S3_EXAMPLE)
        self.assertEqual((src["kind"], src["bucket"], src["key"], src["profile"], src["region"]),
                         ("s3", "example-delivery", "WALKUP-00000/260101_SL-EXD_0000_A00000AAAA/1234_1000000000",
                          "default", "us-east-2"))
        self.assertFalse(src["is_file"])
        self.assertEqual(warnings, [])

    def test_missing_profile_is_a_warning(self):
        src, warnings = only("s3://partner-bucket/project/run7/")
        self.assertEqual((src["profile"], src["region"]), ("partner-bucket", "us-east-1"))
        self.assertTrue(src["profile_missing"])
        self.assertTrue(any("partner-bucket" in w and "credentials" in w for w in warnings))

    def test_unknown_bucket(self):
        src, warnings = only("s3://some-other-bucket/a/b.fastq.gz")
        self.assertEqual((src["profile"], src["region"], src["is_file"]), ("default", None, True))
        self.assertTrue(any("some-other-bucket" in w for w in warnings))

    def test_buckets_extendable(self):
        with mock.patch.dict(download.DEFAULT_BUCKETS, {"lab-bucket": {"profile": "lab", "region": "us-west-2"}}):
            src, _ = only("s3://lab-bucket/x/")
            self.assertEqual((src["profile"], src["region"]), ("lab", "us-west-2"))
        download.configure({"buckets": {"cfg-bucket": {"profile": "p2", "region": "eu-west-1"}}})
        try:
            self.assertEqual(download.bucket_settings("cfg-bucket")["region"], "eu-west-1")
        finally:
            download.DEFAULT_BUCKETS.pop("cfg-bucket", None)

    def test_destination_levels(self):
        src, _ = only(S3_EXAMPLE)
        root = lambda **o: download.destination_preview(src, "/data/x", None, o)["root"]  # noqa: E731
        self.assertEqual(root(), "/data/x/1234_1000000000")
        self.assertEqual(root(keep_levels=2), "/data/x/260101_SL-EXD_0000_A00000AAAA/1234_1000000000")
        self.assertEqual(root(strip_levels=1), "/data/x/260101_SL-EXD_0000_A00000AAAA/1234_1000000000")
        self.assertEqual(root(strip_levels=0), "/data/x/WALKUP-00000/260101_SL-EXD_0000_A00000AAAA/1234_1000000000")
        self.assertEqual(root(strip_levels=3), "/data/x")
        self.assertEqual(root(strip_levels=9), "/data/x")
        self.assertEqual(root(subfolder="broad/run1"), "/data/x/broad/run1/1234_1000000000")
        with self.assertRaises(ValueError):
            root(subfolder="../etc")
        with self.assertRaises(ValueError):
            download.destination_preview(src, "relative/dir", None, {})

    def test_plan_s3(self):
        src, _ = only(S3_EXAMPLE)
        entries = [{"path": "a", "bytes": None, "dir": True}, {"path": "a/x_R1.fastq.gz", "bytes": 10, "dir": False},
                   {"path": "md5sum.txt", "bytes": 5, "dir": False}]
        p = download.plan(src, {}, None, "/data/x", {"entries": entries})
        self.assertEqual(p["root"], "/data/x/1234_1000000000")
        self.assertEqual([f["dest"] for f in p["files"]], ["/data/x/1234_1000000000/a/x_R1.fastq.gz",
                                                           "/data/x/1234_1000000000/md5sum.txt"])
        s = p["script"]
        self.assertIn("rclone copy :s3,env_auth:example-delivery/WALKUP-00000/260101_SL-EXD_0000_A00000AAAA/"
                      "1234_1000000000 \"$WB_ROOT\"", s)
        self.assertIn("--s3-no-check-bucket --fast-list --transfers 16 --multi-thread-streams 16", s)
        self.assertIn("export AWS_PROFILE=default", s)
        self.assertIn("WB_REGION=us-east-2", s)
        self.assertIn("aws s3 sync", s)
        self.assertEqual(p["secrets"], {})
        self.assertTrue(bash_syntax_ok(s)[0], bash_syntax_ok(s)[1])
        sel = download.plan(src, {}, ["a"], "/data/x", {"method": "rclone", "entries": entries})
        self.assertIn("--filter-from", sel["script"])
        self.assertNotIn("aws s3 sync", sel["script"].split("WB_DONE=0")[1])
        self.assertEqual([f["dest"] for f in sel["files"]], ["/data/x/1234_1000000000/a/x_R1.fastq.gz"])
        self.assertTrue(bash_syntax_ok(sel["script"])[0])

    def test_plan_s3_unknown_region(self):
        src, _ = only("s3://some-other-bucket/run/")
        p = download.plan(src, {}, None, "/data/y", {})
        self.assertIn("get-bucket-location --bucket some-other-bucket", p["script"])
        self.assertTrue(bash_syntax_ok(p["script"])[0])

    def test_rclone_log_without_the_sdk_checksum_lines(self):
        src, _ = only(S3_EXAMPLE)
        script = download.plan(src, {}, None, "/data/x", {"method": "rclone"})["script"]
        functions = "\n".join(line for line in script.splitlines()
                              if line.startswith(("wb_progress() {", "wb_rclone_progress() {")))
        noise = "SDK 2026/12/23 12:36:57 DEBUG Response has no supported checksum. Not validating response payload."
        progress = "2026/12/23 12:37:25 NOTICE:     1.500 GiB / 10 GiB, 15%, 50.000 MiB/s, ETA 2m54s"
        kept = ["2026/12/23 12:36:58 ERROR : a\\b  x.fastq.gz: Failed to copy: 100% *",
                "SDK 2026/12/23 12:36:58 DEBUG Request attempt 2",
                "SDK 2026/12/23 12:36:58 WARN Response has no supported checksum. Not validating response payload.",
                noise + " More", "x " + noise]
        lines = [noise, kept[0], noise, noise] + kept[1:] + [progress, noise]
        for status in (0, 3):  # the producer's own exit status is the pipeline's
            with self.subTest(status=status):
                proc = subprocess.run(
                    ["bash", "-c", "set -Eeuo pipefail\n%s\nproducer() { printf '%%s\\n' \"$@\"; return %d; }\n"
                     "producer \"$@\" 2>&1 | wb_rclone_progress" % (functions, status), "test"] + lines,
                    capture_output=True, text=True, timeout=30)
                self.assertEqual(proc.stdout.splitlines(), kept + [progress, "##WB progress 15"])
                self.assertEqual((proc.returncode, proc.stderr), (status, ""))


class PlanRemote(unittest.TestCase):
    def test_novogene_plan(self):
        src, _ = only(NOVOGENE)
        p = download.plan(src, src["secrets"], None, "/nfs/lab/deliveries", {})
        self.assertEqual(p["root"], "/nfs/lab/deliveries/X000SC00000000-Z01-F001")
        self.assertEqual(p["secrets"], {"PASSWORD": "Xy12abCD"})
        s = p["script"]
        self.assertNotIn("Xy12abCD", s)
        self.assertIn("wb_probe usftp23.novogene.com 3022", s)
        self.assertIn("open --env-password -u", s)
        self.assertIn("mirror -c --parallel=4 --use-pget-n=8", s)
        self.assertIn("wb_sftp 3022 PASSWORD X000SC00000000-Z01-F001@usftp23.novogene.com", s)
        self.assertIn("wb_scp_0", s)
        self.assertIn(': "${WB_SECRET_PASSWORD:?', s)
        ok, err = bash_syntax_ok(s)
        self.assertTrue(ok, err)

    def test_medgenome_plan_and_preview(self):
        src, _ = only(MEDGENOME)
        entries = [{"path": "FASTQ", "bytes": None, "dir": True},
                   {"path": "FASTQ/09-1328_-_Replicate_1_R1.fastq.gz", "bytes": 100, "dir": False},
                   {"path": "FASTQ/09-1328_-_Replicate_1_R2.fastq.gz", "bytes": 100, "dir": False},
                   {"path": "MD5.txt", "bytes": 10, "dir": False}]
        p = download.plan(src, src["secrets"], None, "/data/d", {"entries": entries})
        self.assertEqual(p["root"], "/data/d/P0000000_01012026")
        self.assertEqual([f["dest"] for f in p["files"]],
                         ["/data/d/P0000000_01012026/FASTQ/09-1328_-_Replicate_1_R1.fastq.gz",
                          "/data/d/P0000000_01012026/FASTQ/09-1328_-_Replicate_1_R2.fastq.gz",
                          "/data/d/P0000000_01012026/MD5.txt"])
        s = p["script"]
        self.assertNotIn("q1W2e3R4t5Y6", s)
        self.assertIn("wb_probe portal-us.medgenome.com 2424", s)
        self.assertIn("wb_probe portal-us.medgenome.com 443", s)
        self.assertIn("--cut-dirs=1", s)
        self.assertIn("https://portal-us.medgenome.com/P0000000_01012026/", s)
        self.assertLess(s.index("wb_try_0; then"), s.index("wb_try_1; then"))
        self.assertTrue(bash_syntax_ok(s)[0])
        # https first when chosen (the listing came from it)
        p2 = download.plan(src, src["secrets"], ["FASTQ"], "/data/d", {"transport": 1, "strip_levels": 1,
                                                                        "entries": entries})
        self.assertEqual(p2["root"], "/data/d")
        self.assertEqual(len(p2["files"]), 2)
        self.assertLess(p2["script"].index("wb_try_1; then"), p2["script"].index("wb_try_0; then"))
        self.assertTrue(bash_syntax_ok(p2["script"])[0])

    def test_methods(self):
        src, _ = only(NOVOGENE)
        for method in ("lftp", "sftp", "scp"):
            p = download.plan(src, src["secrets"], None, "/data/d", {"method": method})
            body = p["script"].split("wb_try_0() {")[1]
            self.assertIn("Trying", body)
            self.assertTrue(bash_syntax_ok(p["script"])[0])
        with self.assertRaises(ValueError):
            download.plan(src, src["secrets"], None, "/data/d", {"method": "wget"})
        with self.assertRaises(ValueError):
            download.plan(src, src["secrets"], None, "/data/d", {"method": "nonsense"})

    def test_missing_secret(self):
        src, _ = only(NOVOGENE)
        src = download.public_source(src)
        with self.assertRaises(ValueError):
            download.plan(src, {}, None, "/data/d", {})

    def test_quoting_of_odd_paths(self):
        src, _ = only("ftp://ftp.example.org/pub/run 1/")  # the URL stops at the space
        self.assertEqual(src["transports"][0]["path"], "/pub/run")
        entries = [{"path": "it's $(id) `x`.fastq.gz", "bytes": 1, "dir": False}]
        p = download.plan(src, {}, None, "/data/a b", {"entries": entries})
        self.assertEqual(p["files"][0]["dest"], "/data/a b/run/it's $(id) `x`.fastq.gz")
        self.assertTrue(bash_syntax_ok(p["script"])[0])
        self.assertIn("'/data/a b/run'", p["script"])
        with self.assertRaises(ValueError):
            download.plan(src, {}, None, "/data/x\ny", {})

    def test_single_file_url(self):
        src, _ = only("ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1000/suppl/filelist.txt")
        p = download.plan(src, {}, None, "/data/f", {})
        self.assertEqual(p["root"], "/data/f")
        self.assertEqual(p["files"][0]["dest"], "/data/f/filelist.txt")
        p = download.plan(src, {}, None, "/data/f", {"keep_levels": 1})
        self.assertEqual(p["files"][0]["dest"], "/data/f/suppl/filelist.txt")
        self.assertIn("pget -c -n 8", p["script"])
        self.assertTrue(bash_syntax_ok(p["script"])[0])

    def test_list_remote_unreachable_redacts(self):
        src, _ = only("sftp://dan:VerySecret1@127.0.0.1:1/x/")
        out = download.list_remote(src, src["secrets"], timeout=5)
        self.assertEqual(out["entries"], [])
        self.assertTrue(out["errors"])
        self.assertNotIn("VerySecret1", json.dumps(out))


class PlanGeo(unittest.TestCase):
    def setUp(self):
        self.src = download.parse_input("GSE100118")["sources"][0]

    def test_all_run_names(self):
        p = download.plan(self.src, {}, None, "/data/geo", {"lookup": GEO_FIXTURE})
        dests = [f["dest"] for f in p["files"]]
        self.assertEqual(p["root"], "/data/geo/GSE100118")
        self.assertEqual(dests, ["/data/geo/GSE100118/fastq/SRR5710433_1.fastq.gz",
                                 "/data/geo/GSE100118/fastq/SRR5710433_2.fastq.gz",
                                 "/data/geo/GSE100118/fastq/SRR5710434.fastq.gz",
                                 "/data/geo/GSE100118/fastq/SRR5710435.fastq.gz",
                                 "/data/geo/GSE100118/supplementary/GSE100118_rpkm.csv.gz"])
        s = p["script"]
        self.assertIn("fc34b5486452908dec22f1da243113b3", s)
        self.assertIn("wb_sra_dump SRR5710434 '' /data/geo/GSE100118/fastq/SRR5710434.fastq.gz", s)
        self.assertIn("printf '%s\\n' SRR5710434 >> \"$WB_TMP/sra_runs\"", s)
        # approximate GEO sizes are not used as an exact size check
        self.assertNotIn("3984588", s)
        self.assertTrue(bash_syntax_ok(s)[0], bash_syntax_ok(s)[1])

    def test_gsm_title_names_and_selection(self):
        sel = [{"type": "fastq", "run": "SRR5710433"}, {"type": "fastq", "run": "SRR5710434"},
               {"type": "fastq", "run": "SRR5710435"},
               {"type": "supplementary", "url": GEO_FIXTURE["samples"][0]["supplementary"][0]["url"]}]
        p = download.plan(self.src, {}, sel, "/data/geo", {"lookup": GEO_FIXTURE, "rename": "gsm_title",
                                                           "strip_levels": 1})
        self.assertEqual([f["dest"] for f in p["files"]],
                         ["/data/geo/fastq/GSM2672119_C9.2_RNA-Seq_R1.fastq.gz",
                          "/data/geo/fastq/GSM2672119_C9.2_RNA-Seq_R2.fastq.gz",
                          "/data/geo/supplementary/GSM2672119_counts.txt.gz",
                          "/data/geo/fastq/GSM2672120_C9.3_odd_name_SRR5710434_R1.fastq.gz",
                          "/data/geo/fastq/GSM2672120_C9.3_odd_name_SRR5710435_R1.fastq.gz"])
        self.assertTrue(bash_syntax_ok(p["script"])[0])

    def test_methods(self):
        p = download.plan(self.src, {}, ["SRR5710433"], "/data/geo", {"lookup": GEO_FIXTURE, "method": "curl"})
        self.assertEqual(len(p["files"]), 2)
        self.assertTrue(bash_syntax_ok(p["script"])[0])
        with self.assertRaises(ValueError):
            download.plan(self.src, {}, None, "/data/geo", {"lookup": GEO_FIXTURE, "method": "lftp"})
        with self.assertRaises(ValueError):
            download.plan(self.src, {}, [{"type": "fastq", "run": "SRR000000"}], "/data/geo",
                          {"lookup": GEO_FIXTURE})


class PathSafety(unittest.TestCase):
    """No local path leaves the destination: '..' in the source path, in a listing, in a selection, in GEO names."""

    def test_kept_source_folders_with_dotdot(self):
        for text, opts in (("http://example.org/../../outside/", {"strip_levels": 0}),
                           ("http://example.org/x/../../outside/..", {"keep_levels": 3}),
                           ("http://example.org/%2e%2e/%2E%2E/outside/", {"strip_levels": 0}),
                           ("s3://example-delivery/../../outside/", {"strip_levels": 0})):
            src, _ = only(text)
            with self.assertRaises(ValueError, msg=text):
                download.plan(src, {}, None, "/data/dest", opts)
        # only the delivered folder kept (the default): the '..' above it never becomes a local folder
        src, _ = only("http://example.org/../../outside/")
        p = download.plan(src, {}, None, "/data/dest", {})
        self.assertEqual(p["root"], "/data/dest/outside")
        # wget resolves '..' in the URL before cutting folders: the cut counts what it keeps
        self.assertIn("--cut-dirs=1 ", p["script"])

    def test_listing_and_selection(self):
        src, _ = only("ftp://ftp.example.org/pub/run/")
        for bad in ("../../x.fastq.gz", "/etc/x", "a/../../x", "a/.."):
            with self.assertRaises(ValueError, msg=bad):
                download.plan(src, {}, None, "/data/dest", {"entries": [{"path": bad, "bytes": 1, "dir": False}]})
        with self.assertRaises(ValueError):
            download.plan(src, {}, ["../x"], "/data/dest", {})
        ok = download.plan(src, {}, None, "/data/dest", {"entries": [{"path": "a/..b/c.fastq.gz", "bytes": 1,
                                                                      "dir": False}]})
        self.assertEqual(ok["files"][0]["dest"], "/data/dest/run/a/..b/c.fastq.gz")

    def test_geo_names(self):
        info = json.loads(json.dumps(GEO_FIXTURE))
        info["samples"][0]["runs"][0]["fastq"][0]["name"] = ".."
        info["samples"][0]["supplementary"][0]["name"] = "../../x.txt"
        info["series_supplementary"][0]["name"] = ".."
        src = download.parse_input("GSE100118")["sources"][0]
        p = download.plan(src, {}, None, "/data/geo", {"lookup": info})
        for f in p["files"]:
            self.assertTrue(f["dest"].startswith("/data/geo/GSE100118/"), f["dest"])
            self.assertNotIn("..", f["dest"].split("/"))
        sel = download.plan(src, {}, [{"type": "supplementary", "gsm": "GSM2672119"}], "/data/geo", {"lookup": info})
        self.assertEqual([f["dest"] for f in sel["files"]], ["/data/geo/GSE100118/supplementary/x.txt"])
        info["samples"][1]["runs"][0]["run"] = "../../SRR1"
        with self.assertRaises(ValueError):
            download.plan(src, {}, None, "/data/geo", {"lookup": info})

    def test_recursion_depth_and_link_guard(self):
        src, _ = only("https://example.org/delivery/")
        s = download.plan(src, {}, None, "/data/d", {"method": "wget"})["script"]
        self.assertIn(" -r -l inf -np ", s)  # wget's default depth (5) left deeper files out
        self.assertNotIn("wb_no_link", s)  # only for downloads into shared folders
        guarded = download.plan(src, {}, None, "/data/d", {"method": "wget", "no_links": True})["script"]
        self.assertLess(guarded.index("wb_no_link_above /data/d/delivery"), guarded.index("wb_step 'Preparing /data/d/delivery'"))
        self.assertTrue(bash_syntax_ok(guarded)[0], bash_syntax_ok(guarded)[1])
        s3, _ = only(S3_EXAMPLE)
        self.assertIn("wb_no_link_below", download.plan(s3, {}, None, "/data/d", {"no_links": True})["script"])
        geo = download.parse_input("GSE100118")["sources"][0]
        g = download.plan(geo, {}, None, "/data/geo", {"lookup": GEO_FIXTURE, "no_links": True})["script"]
        self.assertIn("wb_no_link_below /data/geo/GSE100118", g)
        self.assertTrue(bash_syntax_ok(g)[0])


class Guarded(unittest.TestCase):
    """Requests in the service's account for someone who is not an administrator (see download.guard)."""

    HOSTS = {"delivery.example.org": "93.184.216.34", "lab.example.org": "10.20.30.40", "loop.example.org": "127.0.0.1", "localhost": "127.0.0.1",
             "loop6.example.org": "::1", "mapped.example.org": "::ffff:127.0.0.1", "meta.example.org": "169.254.169.254",
             "zero.example.org": "0.0.0.0", "ula.example.org": "fd00::1", "cgnat.example.org": "100.64.0.1",
             "ena.example.org": "2001:41d8::1"}

    def setUp(self):
        real = socket.getaddrinfo

        def fake(host, port, *args, **kwargs):
            if host in self.HOSTS or str(host).endswith(".example.org"):
                if host not in self.HOSTS:
                    raise socket.gaierror("unknown name")
                host = self.HOSTS[host]
            return real(host, port, *args, **dict(kwargs, flags=socket.AI_NUMERICHOST))
        patch = mock.patch("socket.getaddrinfo", fake)
        patch.start()
        self.addCleanup(patch.stop)

    def plan(self, text, guarded=True, **options):
        src, _ = only(text)
        return download.plan(src, None, None, "/nfs/lab/x", dict(options, guarded=guarded, no_links=guarded))

    def test_ssh_without_a_password_is_refused(self):
        for text in ("sftp://labuser@10.20.30.40/data/x/private.txt", "sftp://labuser:@lab.example.org/data/",
                     "sftp://lab.example.org/data/", "scp -P 22 labuser@10.20.30.40:/data/f.gz .",
                     "scp -o ProxyJump=a@b -i ~/.ssh/id_rsa quanyi@lab.example.org:f.gz .", "sftp quanyi@lab.example.org"):
            with self.subTest(text):
                with self.assertRaisesRegex(PermissionError, "no password in it.*your own account"):
                    self.plan(text)
                with mock.patch.object(download, "_tcp_ok", side_effect=AssertionError("connected")), \
                        self.assertRaisesRegex(PermissionError, "no password in it"):
                    download.list_remote(only(text)[0], guarded=True)
                self.assertIn("wb_sftp", self.plan(text, guarded=False)["script"])  # an own account, an administrator

    def test_inside_addresses_are_refused(self):
        for scheme in ("http", "https", "ftp", "ftps", "sftp"):
            for host in ("loop.example.org", "loop6.example.org", "mapped.example.org", "meta.example.org",
                         "zero.example.org", "127.0.0.1", "127.9.9.9", "localhost", "169.254.169.254"):
                with self.subTest(scheme + host), self.assertRaises(PermissionError):
                    self.plan("%s://me:pw@%s:8000/data/f.gz" % (scheme, host))
        for host in ("lab.example.org", "ula.example.org", "cgnat.example.org", "10.0.0.1", "172.16.3.4", "192.168.1.1"):
            for scheme in ("http", "https", "ftp", "ftps"):
                with self.subTest(scheme + host), self.assertRaisesRegex(PermissionError, "not a public address"):
                    self.plan("%s://%s/data/f.gz" % (scheme, host))
        self.assertIn("http://127.0.0.1:8000/f.gz", self.plan("http://127.0.0.1:8000/f.gz", guarded=False)["script"])

    def test_this_machines_own_addresses(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            try:
                s.connect(("93.184.216.34", 9))  # sends nothing: which address this machine uses
            except OSError:
                self.skipTest("no network")
            own = s.getsockname()[0]
        for scheme in ("http", "sftp"):
            with self.assertRaisesRegex(PermissionError, "this server itself"):
                self.plan("%s://me:pw@%s/f.gz" % (scheme, own))

    def test_real_deliveries_are_untouched(self):
        for text in ("sftp://me:pw@delivery.example.org:3022/data/", "sftp://me:pw@lab.example.org/data/",
                     "https://me:pw@delivery.example.org/run/f.fastq.gz", "https://ena.example.org/f.fastq.gz",
                     "ftp://delivery.example.org/pub/f.fastq.gz", S3_EXAMPLE):
            with self.subTest(text):
                a, b = self.plan(text), self.plan(text, guarded=False)
                self.assertTrue(bash_syntax_ok(a["script"])[0])
                self.assertEqual((a["root"], a["files"], a["secrets"], a["notes"]), (b["root"], b["files"], b["secrets"], b["notes"]))
        src, _ = only("GSE100118")
        texts = [download.plan(src, None, None, "/d", {"lookup": GEO_FIXTURE, "guarded": g})["script"] for g in (True, False)]
        self.assertEqual(*[t.split("WB_ROOT=", 1)[1] for t in texts])

    def test_only_some_transports_can_be_used(self):
        good, bad = ({"scheme": "sftp", "host": "delivery.example.org", "port": 22, "path": "/d/", "user": "u",
                      "has_password": True, "secret_ref": "PASSWORD"},
                     {"scheme": "sftp", "host": "10.20.30.40", "port": 22, "path": "/d/", "user": "labuser",
                      "has_password": False, "secret_ref": None})
        for order, pick in (([good, bad], 1), ([bad, good], 0), ([bad, good], None)):
            src = {"kind": "remote", "transports": order, "secrets": {"PASSWORD": "pw"}}
            p = download.plan(src, None, None, "/d", {"guarded": True, "transport": pick})
            self.assertNotIn("10.20.30.40", p["script"])
            self.assertIn("delivery.example.org", p["script"])
            self.assertTrue([n for n in p["notes"] if n.startswith("Left out: sftp://labuser@10.20.30.40")])
            with mock.patch.object(download, "_tcp_ok", return_value=False) as asked:
                listing = download.list_remote(src, guarded=True)
            self.assertEqual([c[0][0] for c in asked.call_args_list], ["delivery.example.org"])
            self.assertIn("no password in it", " ".join(listing["errors"]))

    def test_ssh_commands_use_no_key(self):
        """Also when the check above were passed over: what ssh makes of the options, in the listing and the script."""
        text = "sftp://me:pw@delivery.example.org/data/"
        script, own = self.plan(text)["script"], self.plan(text, guarded=False)["script"]
        options = " ".join(download._q(o) for o in download.GUARD_SSH_OPTS)
        self.assertIn("WB_SSH_OPTS+=(%s)" % options, script)
        self.assertIn('set sftp:connect-program "ssh -a -x %s"' % " ".join(download.GUARD_SSH_OPTS), script)
        self.assertLess(script.rindex("connect-program"), script.rindex("open --env-password"))
        self.assertEqual(download._ssh_opts(22, True, True), download._ssh_opts(22, True) + download.GUARD_SSH_OPTS)
        for plain in (own, " ".join(download._ssh_opts(22, True)), " ".join(download._lftp_settings(True))):
            self.assertNotIn("PubkeyAuthentication", plain)
            self.assertNotIn("connect-program", plain)
        calls = []
        with mock.patch.object(download, "_run", side_effect=lambda cmd, **kw: calls.append((cmd, kw)) or
                               subprocess.CompletedProcess(cmd, 1, "", "no")), \
                mock.patch.object(download, "_tcp_ok", return_value=True), \
                mock.patch.object(shutil, "which", return_value="/bin/true"), \
                mock.patch.dict(os.environ, {"SSH_AUTH_SOCK": "/agent", "WGETRC": "/rc"}):
            download.list_remote(only(text)[0], guarded=True)
        self.assertEqual([c[0][0] for c in calls], ["lftp", "sshpass"])
        self.assertIn("set sftp:connect-program", calls[0][1]["stdin"])
        self.assertEqual([o for o in calls[1][0] if o in download.GUARD_SSH_OPTS], download.GUARD_SSH_OPTS)
        for _cmd, kw in calls:
            self.assertEqual(kw["env"]["HOME"], "/nonexistent")
            self.assertFalse({"SSH_AUTH_SOCK", "WGETRC"} & set(kw["env"]))
        if shutil.which("ssh"):
            proc = subprocess.run(["ssh", "-G"] + download.GUARD_SSH_OPTS + ["me@delivery.example.org"], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            got = dict(line.split(" ", 1) for line in proc.stdout.splitlines() if " " in line)
            for key, value in {"pubkeyauthentication": "false", "hostbasedauthentication": "no", "gssapiauthentication": "no",
                               "identityagent": "none", "identityfile": "none", "controlmaster": "false",
                               "preferredauthentications": "password,keyboard-interactive"}.items():
                self.assertEqual(got.get(key), value, key)
            self.assertNotIn("proxycommand", got)
            self.assertNotIn("controlpath", got)

    def test_http_script_only_reaches_public_addresses(self):
        """With the check passed over (as after a changed DNS answer), nothing reaches this machine's own services."""
        hits = []

        class Inside(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_response(200)
                self.end_headers()
            do_HEAD = do_GET

            def log_message(self, *args):
                pass
        inside = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Inside)
        threading.Thread(target=inside.serve_forever, daemon=True).start()
        self.addCleanup(inside.server_close)
        self.addCleanup(inside.shutdown)
        port = inside.server_address[1]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(download, "guard", return_value={}):
            src, _ = only("http://127.0.0.1:%d/f.gz" % port)
            listing = download.list_remote(src, guarded=True)
            self.assertIsNone(listing["transport_used"])
            self.assertIn("this server itself", " ".join(listing["errors"]))
            p = download.plan(src, None, None, tmp, {"guarded": True})
            script = p["script"].replace("wb_retry 4", "wb_retry 1").replace("wb_retry 3", "wb_retry 1")
            proc = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", script], capture_output=True, text=True, timeout=120,
                                  env=dict(os.environ, WB_JOB_DIR=tmp, NO_PROXY="*", no_proxy="*"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("this server itself", proc.stdout)
        self.assertEqual(hits, [])

    def test_proxy_passes_public_and_stops_redirects_inside(self):
        class Site(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                there = {"/in": "http://lab.example.org/x", "/file": "file:///etc/passwd", "/ftp": "ftp://lab.example.org/x",
                         "/moved": "http://delivery.example.org:%d/data?a=1" % self.server.server_address[1]}.get(self.path)
                self.send_response(302 if there else 200)
                body = b"" if there else ("%s %s" % (self.path, self.headers.get("Host"))).encode()
                if there:
                    self.send_header("Location", there)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        base = "http://delivery.example.org:%d" % site.server_address[1]
        real = download._vetted_addresses

        def vetted(host, port, lab=False):  # the "public" site of this test is here
            return [("127.0.0.1", port)] if host == "delivery.example.org" else real(host, port, lab)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(download, "_vetted_addresses", vetted):
            self.assertEqual(download._open_url(base + "/moved", 10, guarded=True)[0], b"/data?a=1 " + base[7:].encode())
            for path in ("/in", "/file", "/ftp"):
                with self.assertRaises(OSError):
                    download._open_url(base + path, 10, guarded=True)
            port_file = os.path.join(tmp, "port")
            threading.Thread(target=download._guard_proxy, args=(port_file,), daemon=True).start()
            while not (os.path.exists(port_file) and os.path.getsize(port_file)):
                time.sleep(0.05)
            proxy = "http://127.0.0.1:" + open(port_file).read().strip()
            env = dict(os.environ, http_proxy=proxy, https_proxy=proxy, ftp_proxy=proxy, no_proxy="", NO_PROXY="")
            for tool in (["wget", "-q", "--tries=1", "-O", "-"], ["curl", "-fsSL"]):
                if not shutil.which(tool[0]):
                    continue
                run = [subprocess.run(tool + [base + path], env=env, capture_output=True, text=True, timeout=30)
                       for path in ("/moved", "/in", "/file", "/ftp")]
                self.assertEqual(run[0].stdout, "/data?a=1 " + base[7:], (tool, run[0].stderr))
                for r in run[1:]:
                    self.assertNotEqual(r.returncode, 0, r.args)

    def test_what_the_tools_would_take_for_commands(self):
        """For every request, guarded or not: a line break in a path or password, a leading '-'."""
        for text in ("sftp://u:pw@delivery.example.org/%0A!id%0A", "sftp://u%0A:pw@delivery.example.org/x",
                     "https://u:pw%0Aurl=x@delivery.example.org/f.gz", "sftp://-oProxyCommand=x:pw@delivery.example.org/x",
                     "sshpass -p pw scp u@delivery.example.org:--on-change=!id x"):
            for guarded in (True, False):
                with self.subTest(text), mock.patch.object(download, "_run", side_effect=AssertionError("ran")):
                    with self.assertRaises(ValueError):
                        self.plan(text, guarded=guarded)
                    with self.assertRaises(ValueError):
                        download.list_remote(only(text)[0], guarded=guarded)
        src, _ = only("sftp://u:pw@delivery.example.org")  # the home folder: names have nothing before them
        script = download.plan(src, None, ["--on-change=!id"], "/d", {})["script"]
        self.assertIn('"./--on-change=!id"', script)

    def test_links_of_a_delivery_arrive_as_files(self):
        self.assertIn("--verbose -L ", self.plan("sftp://u:pw@delivery.example.org/d/")["script"])
        self.assertNotIn(" -L ", self.plan("sftp://u:pw@delivery.example.org/d/", guarded=False)["script"])


class _Handler(http.server.SimpleHTTPRequestHandler):
    auth = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.auth and self.headers.get("Authorization") != "Basic " + self.auth:
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="test"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        return super().do_GET()

    do_HEAD = do_GET


@unittest.skipUnless(shutil.which("wget") and shutil.which("curl"), "wget and curl are needed")
class EndToEndLocalHttp(unittest.TestCase):
    """Generated scripts run for real against a local web server (with basic auth)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wb-dl-test-")
        self.served = os.path.join(self.tmp, "served")
        run = os.path.join(self.served, "delivery", "run 1")
        os.makedirs(run)
        self.files = {"run 1/a_R1.fastq.gz": b"@r1\nACGT\n+\nIIII\n" * 50,
                      "run 1/a_R2.fastq.gz": b"@r2\nTGCA\n+\nIIII\n" * 50}
        lines = []
        for rel, data in self.files.items():
            with open(os.path.join(self.served, "delivery", rel), "wb") as handle:
                handle.write(data)
            lines.append("%s  %s" % (hashlib.md5(data).hexdigest(), rel.split("/")[-1]))
        with open(os.path.join(run, "MD5.txt"), "w") as handle:
            handle.write("\n".join(lines) + "\n")
        handler = functools.partial(_Handler, directory=self.served)
        _Handler.auth = base64.b64encode(b"eve:pa ss\"w").decode()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        _Handler.auth = None
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_plan(self, p):
        job = os.path.join(self.tmp, "job")
        os.makedirs(job, exist_ok=True)
        env = dict(os.environ, WB_JOB_DIR=job, WB_RETRY_DELAY="1")
        env.update({download.SECRET_ENV_PREFIX + k: v for k, v in p["secrets"].items()})
        return subprocess.run(["bash", "-Eeuo", "pipefail", "-c", p["script"]], env=env, cwd=job,
                              capture_output=True, text=True, timeout=300)

    def source(self):
        text = ("Server: 127.0.0.1\nUser: eve\nPassword: *pa ss\"w*\n"
                "Browser: http://127.0.0.1:%d/delivery/\n" % self.port)
        src, _ = only(text.replace("pa ss\"w", "PLACEHOLDER"))
        src["secrets"]["PASSWORD"] = "pa ss\"w"   # a password with a space cannot be pasted as a label value
        return src

    def test_listing_download_and_md5(self):
        src = self.source()
        http_index = next(i for i, t in enumerate(src["transports"]) if t["scheme"] == "http")
        listing = download.list_remote({"kind": "remote", "transports": [src["transports"][http_index]]},
                                       src["secrets"], timeout=20)
        self.assertEqual(listing["errors"], [], listing)
        paths = sorted(e["path"] for e in listing["entries"] if not e["dir"])
        self.assertEqual(paths, ["run 1/MD5.txt", "run 1/a_R1.fastq.gz", "run 1/a_R2.fastq.gz"])
        dest = os.path.join(self.tmp, "dest")
        p = download.plan(src, src["secrets"], None, dest, {"transport": http_index, "entries": listing["entries"],
                                                            "method": "wget"})
        self.assertNotIn('pa ss"w', p["script"])
        proc = self.run_plan(p)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("md5: 2 ok, 0 mismatched", proc.stdout)
        for f in p["files"]:
            self.assertTrue(os.path.isfile(f["dest"]), f["dest"])
        with open(os.path.join(p["root"], "run 1", "a_R1.fastq.gz"), "rb") as handle:
            self.assertEqual(handle.read(), self.files["run 1/a_R1.fastq.gz"])
        # curl, file by file from the listing, resumes / skips complete files
        p2 = download.plan(src, src["secrets"], ["run 1/a_R2.fastq.gz"], os.path.join(self.tmp, "dest2"),
                           {"transport": http_index, "entries": listing["entries"], "method": "curl"})
        proc = self.run_plan(p2)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(len(p2["files"]), 1)
        self.assertTrue(os.path.isfile(p2["files"][0]["dest"]))

    def test_md5_mismatch_fails(self):
        with open(os.path.join(self.served, "delivery", "run 1", "a_R1.fastq.gz"), "ab") as handle:
            handle.write(b"corrupt")
        src = self.source()
        http_index = next(i for i, t in enumerate(src["transports"]) if t["scheme"] == "http")
        p = download.plan(src, src["secrets"], None, os.path.join(self.tmp, "dest"),
                          {"transport": http_index, "method": "wget"})
        proc = self.run_plan(p)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("md5 MISMATCH", proc.stdout)

    def test_deep_folders(self):
        deep = os.path.join(self.served, "delivery", "run 1", "a", "b", "c", "d", "e", "f")
        os.makedirs(deep)
        with open(os.path.join(deep, "deep.fastq.gz"), "wb") as handle:
            handle.write(b"deep")
        src = self.source()
        http_index = next(i for i, t in enumerate(src["transports"]) if t["scheme"] == "http")
        p = download.plan(src, src["secrets"], None, os.path.join(self.tmp, "dest"),
                          {"transport": http_index, "method": "wget", "verify_md5": False})
        proc = self.run_plan(p)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(os.path.isfile(os.path.join(p["root"], "run 1", "a", "b", "c", "d", "e", "f", "deep.fastq.gz")))

    def test_shared_folder_refuses_links(self):
        src = self.source()
        http_index = next(i for i, t in enumerate(src["transports"]) if t["scheme"] == "http")
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        dest = os.path.join(self.tmp, "dest")
        opts = {"transport": http_index, "method": "wget", "no_links": True, "verify_md5": False}
        root = download.plan(src, src["secrets"], None, dest, opts)["root"]
        os.makedirs(root)
        os.symlink(outside, os.path.join(root, "run 1"))  # planted inside the folder the download writes to
        proc = self.run_plan(download.plan(src, src["secrets"], None, dest, opts))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("is a symbolic link", proc.stderr)
        self.assertEqual(os.listdir(outside), [])
        os.unlink(os.path.join(root, "run 1"))
        os.rmdir(root)
        os.symlink(outside, root)  # the folder itself
        proc = self.run_plan(download.plan(src, src["secrets"], None, dest, opts))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("is a symbolic link", proc.stderr)
        self.assertEqual(os.listdir(outside), [])
        os.unlink(root)
        proc = self.run_plan(download.plan(src, src["secrets"], None, dest, opts))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_wrong_password_fails(self):
        src = self.source()
        src["secrets"]["PASSWORD"] = "wrong"
        http_index = next(i for i, t in enumerate(src["transports"]) if t["scheme"] == "http")
        p = download.plan(src, src["secrets"], None, os.path.join(self.tmp, "dest"),
                          {"transport": http_index, "method": "wget"})
        p["script"] = p["script"].replace("wb_retry 4 ", "wb_retry 1 ")
        proc = self.run_plan(p)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("every transport and tool failed", proc.stdout + proc.stderr)


@unittest.skipUnless(NET, "set WB_NET_TESTS=1 to reach GEO / ENA / NCBI")
class Network(unittest.TestCase):
    def test_geo_sample(self):
        info = download.geo_lookup("GSM2672119")
        self.assertEqual(info["accession"], "GSM2672119")
        runs = info["samples"][0]["runs"]
        self.assertEqual(runs[0]["run"], "SRR5710433")
        self.assertEqual([f["md5"] for f in runs[0]["fastq"]],
                         ["fc34b5486452908dec22f1da243113b3", "ee5133d2fd77aa56dc0d83238cf34bc2"])

    def test_geo_series(self):
        info = download.geo_lookup("GSE100118")
        self.assertTrue(info["title"])
        self.assertGreater(len(info["samples"]), 10)
        self.assertTrue(any(s["runs"] for s in info["samples"]))
        self.assertTrue(info["series_supplementary"])
        self.assertTrue(info["series_supplementary"][0]["url"].startswith("https://ftp.ncbi.nlm.nih.gov/geo/"))

    def test_sra_run(self):
        info = download.geo_lookup("SRR390728")
        run = info["samples"][0]["runs"][0]
        self.assertEqual(run["layout"], "PAIRED")
        self.assertEqual(len(run["fastq"]), 2)

    def test_list_public_ftp(self):
        src, _ = only("ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1000/")
        out = download.list_remote(src, {}, timeout=60)
        paths = {e["path"] for e in out["entries"]}
        self.assertIn("suppl/GSE1000_RAW.tar", paths, out)


if __name__ == "__main__":
    unittest.main()
