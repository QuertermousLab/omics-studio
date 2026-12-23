"""Tests of BCL to FASTQ: run folders, sample sheets, indexes, the generated sheet and job, the summary. The index
names and sequences are made up (10x's tables are never in this repository).

    python3 -m unittest discover workbench/tests
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
sys.path.insert(0, str(APP / "scripts"))

import bcl  # noqa: E402
import bcl_summary  # noqa: E402
import fastq  # noqa: E402
import remote  # noqa: E402
import server  # noqa: E402

LOCAL = remote.Target({"host": "localhost", "name": "HERE"})
INDEX_SOURCE = '''
import sys
SI_NA_Z1 = SI_OLD_Z1 = ["AAAACCCC", "CCCCGGGG", "GGGGTTTT", "TTTTAAAA"]
SI_TT_Z1 = ["ACGTACGTAC", "AACCGGTTAC"]
SI_TT_Z1_9 = [x[:-1] for x in SI_TT_Z1]
raise_if_run = open("/nonexistent/never-executed")
SAMPLE_INDEX_MAP = {"SI-NA-Z1": SI_NA_Z1, "SI-TT-Z1": SI_TT_Z1, **{sys.intern("x"): globals()["y"]}}
SAMPLE_SINGLE_INDEX_MAP = SAMPLE_INDEX_MAP
SAMPLE_DUAL_INDEX_MAP = {"SI-TT-Z1": SI_TT_Z1}
'''
TABLES = bcl.parse_index_source(INDEX_SOURCE)


def run_info(reads=((28, "N"), (10, "Y"), (10, "Y"), (90, "N")), rc=None, lanes=4, instrument="NB500001"):
    rows = "".join('<Read Number="{}" NumCycles="{}" IsIndexedRead="{}"{}/>'.format(
        i + 1, n, x, ' IsReverseComplement="{}"'.format(rc if x == "Y" and i == 2 else "N") if rc else "") for i, (n, x) in enumerate(reads))
    return ('<?xml version="1.0"?><RunInfo Version="4"><Run Id="240101_{0}_0001_AFLOW" Number="1"><Flowcell>FLOW</Flowcell><Instrument>{0}</Instrument>'
            '<Date>240101</Date><Reads>{1}</Reads><FlowcellLayout LaneCount="{2}"/></Run></RunInfo>').format(instrument, rows, lanes)


def parsed(**kw):
    lanes, reads = kw.get("lanes", 4), kw.get("reads", ((28, "N"), (10, "Y"), (10, "Y"), (90, "N")))
    return bcl.parse_run({"path": "/r/run", "run_info": run_info(**kw), "copy_complete": True, "rta_complete": True, "base_calls": True,
                          "lanes": {str(i + 1): sum(n for n, _ in reads) for i in range(lanes)}, "bytes": 10})


def row(sid="a", i7="ACGTACGTAC", i5="AACCGGTTAC", lanes="", **kw):
    return dict({"id": sid, "i7": i7, "i5": i5, "lanes": lanes, "project": ""}, **kw)


def build(rows, run=None, **settings):
    return bcl.build({"run": run or parsed(), "rows": rows, "settings": dict({"preset": "standard"}, **settings)}, TABLES)


def data(sheet):
    lines = sheet.splitlines()
    return lines[lines.index("[BCLConvert_Data]") + 1:]


def problems(result):
    return " | ".join(result["errors"] + [e for r in result["rows"] for e in r["errors"]])


class Sheets(unittest.TestCase):
    def test_v1(self):
        s = bcl.parse_sheet("[Header],,,\r\nIEMFileVersion,4,,\r\n,,,\r\n[Settings],,,\r\nOverrideCycles,Y150N1;I8N2;N2I8;Y150N1,,\r\nFoo,bar,,\r\n[Data],,,\r\n"
                            "Sample_ID,Sample_Name,Lane,Index,Index2,\r\ns_1,name1,5,TTCTGGCG,CTAGACAA,\r\ns_2,name2,6,CAAAAGTC,AACAACCG,\r\n")
        self.assertEqual(s["format"], "v1")
        self.assertEqual(s["rows"][1], {"lanes": "6", "id": "s_2", "i7": "CAAAAGTC", "i5": "AACAACCG", "project": ""})
        self.assertEqual(s["settings"]["override_cycles"], "Y150N1;I8N2;N2I8;Y150N1")  # its semicolons are not separators
        self.assertIn("Foo=bar", s["notes"][0])

    def test_v2(self):
        s = bcl.parse_sheet("[Header]\nFileFormatVersion,2\n\n[BCLConvert_Settings]\nCreateFastqForIndexReads,1\nTrimUMI,0\nBarcodeMismatchesIndex1,0\n"
                            "OverrideCycles,Y50;I8;U16;Y50\n\n[BCLConvert_Data]\nSample_ID,index\nA,AAAACCCC\nA,CCCCGGGG\n")
        self.assertEqual((s["format"], len(s["rows"]), s["preset"]), ("v2", 2, "10x_atac"))
        self.assertEqual(s["settings"], {"index_fastq": True, "trim_umi": False, "mm1": 0, "override_cycles": "Y50;I8;U16;Y50"})

    def test_cell_ranger_csv(self):
        s = bcl.parse_sheet("Lane,Sample,Index\n*,A,SI-NA-Z1\n1-2,B,SI-TT-Z1\n")
        self.assertEqual([(r["lanes"], r["id"], r["i7"]) for r in s["rows"]], [("", "A", "SI-NA-Z1"), ("1-2", "B", "SI-TT-Z1")])
        self.assertEqual((s["format"], s["preset"]), ("cellranger", "10x_gex"))
        self.assertEqual(bcl.parse_sheet("Lane,Sample,Index\n*,A,SI-NA-Z1\n")["preset"], "10x_atac")

    def test_pasted_cells_and_refusals(self):
        s = bcl.parse_sheet("a\tACGTACGT\tAACCGGTT\nb\tTTTTCCCC\tGGGGAAAA\n")
        self.assertEqual((s["format"], s["rows"][1]), ("cells", ["b", "TTTTCCCC", "GGGGAAAA"]))
        self.assertEqual(bcl.parse_sheet("Sample ID\tIndex\tIndex2\nx\tACGT\tCCCC")["rows"][0]["i5"], "CCCC")
        for bad in ("", " \n ", "PK\0\3", "[Header]\nx,1\n", "[Data]\nLane,index\n1,ACGT\n", "a,b\n" * (bcl.ROWS_MAX + 1)):
            with self.assertRaises(ValueError):
                bcl.parse_sheet(bad)


class Indexes(unittest.TestCase):
    def test_tables_are_read_not_run(self):
        self.assertEqual(TABLES["SI-NA-Z1"], {"i7": ["AAAACCCC", "CCCCGGGG", "GGGGTTTT", "TTTTAAAA"], "i5": ""})
        self.assertEqual(TABLES["SI-TT-Z1"], {"i7": ["ACGTACGTAC"], "i5": "AACCGGTTAC"})  # dual, not two i7 indexes
        with self.assertRaises(ValueError):
            bcl.parse_index_source("x = 1")

    def test_found_through_the_program_and_kept_until_it_changes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(os.path.realpath(d))
            f = root / "cr-1/lib/python/tenkit/sample_index.py"
            f.parent.mkdir(parents=True)
            (root / "cr-1/bin").mkdir()
            (root / "cr-1/bin/cellranger").write_text("")
            (root / "cellranger").symlink_to(root / "cr-1/bin/cellranger")
            f.write_text(INDEX_SOURCE)
            for given in (root / "cellranger", root / "cr-1", root / "cr-1/bin/cellranger"):
                self.assertEqual(bcl.index_file(str(given)), f)
            self.assertIs(bcl.index_tables(str(root / "cr-1")), bcl.index_tables(str(root / "cr-1")))
            f.write_text(INDEX_SOURCE.replace("SI-NA-Z1", "SI-NA-Y9"))
            os.utime(f, (1, 1))
            self.assertIn("SI-NA-Y9", bcl.index_tables(str(root / "cr-1")))
            with self.assertRaisesRegex(FileNotFoundError, "Cell Ranger"):
                bcl.index_file(str(root / "nothing"))

    def test_unavailable_tables_are_explained(self):
        r = bcl.build({"run": parsed(), "rows": [row(i7="SI-TT-Z1", i5="")], "settings": {}}, None, "Cell Ranger was not found")
        self.assertIn("Cell Ranger was not found", problems(r))
        self.assertIsNone(r["sheet"])
        self.assertIsNotNone(bcl.build({"run": parsed(), "rows": [row()], "settings": {}}, None, "x")["sheet"])  # sequences work

    def test_expansion(self):
        r = build([row("A", "SI-NA-Z1", ""), row("B", "si_tt_z1", "")])
        self.assertEqual([x["i7"] for x in r["rows"][0]["indexes"]], TABLES["SI-NA-Z1"]["i7"])
        self.assertEqual(r["rows"][1]["indexes"], [{"i7": "ACGTACGTAC", "i5": bcl.revcomp("AACCGGTTAC")}])
        self.assertIn("not among", problems(build([row("A", "SI-TT-H77", "")])))


class I5Orientation(unittest.TestCase):
    """The rule in bcl.py's docstring (measured with bcl-convert 4.4.6)."""
    FORWARD, TURNED = "AACCGGTTAC", "GTAACCGGTT"

    def i5(self, run, seq7="SI-TT-Z1", seq5="", **settings):
        return data(build([row("B", seq7, seq5)], run, **settings)["sheet"])[1].split(",")[2]

    def test_known_orientation_follows_the_run(self):
        self.assertEqual(self.i5(parsed()), self.TURNED)                                  # NextSeq 550: attribute absent
        self.assertEqual(self.i5(parsed(rc="Y", instrument="LH00001")), self.FORWARD)     # bcl-convert turns it itself
        self.assertEqual(self.i5(parsed(rc="N", instrument="VH00001")), self.FORWARD)
        self.assertEqual(self.i5(parsed(instrument="M00001")), self.FORWARD)              # MiSeq reads i5 forward
        self.assertFalse(parsed(instrument="A00001")["i5"]["sure"])                       # NovaSeq 6000: depends on the reagents
        r = build([row("B", "SI-TT-Z1", "")], parsed(instrument="A00001"))
        self.assertIn("Test on one tile", " ".join(r["warnings"]))

    def test_given_sequences_stay_unless_asked(self):
        self.assertEqual(self.i5(parsed(), "ACGTACGTAC", self.FORWARD), self.FORWARD)
        self.assertEqual(self.i5(parsed(), "ACGTACGTAC", self.FORWARD, i5="typed"), self.TURNED)
        self.assertEqual(self.i5(parsed(), i5="typed"), self.TURNED)  # names: as before
        self.assertEqual(self.i5(parsed(), i5="all"), self.FORWARD)

    def test_short_i5_is_masked_at_its_end(self):
        short = [row(i7="ACGTACGT", i5="AACCGGTT")]
        self.assertEqual(build(short)["override_cycles"], "Y28;I8N2;I8N2;Y90")
        self.assertEqual(build(short, parsed(rc="Y", instrument="LH00001"))["override_cycles"], "Y28;I8N2;N2I8;Y90")


class Validation(unittest.TestCase):
    def test_names(self):
        for bad in ("a b", "a.b", "é", "", "Undetermined", "undetermined", "x" * 101, "a,b", "a\nb"):
            self.assertTrue(problems(build([row(bad)])), bad)
        self.assertIn("another case", problems(build([row("a"), row("A", "TTTTTTTTTT")])))
        self.assertIn("(e.g. a_b)", problems(build([row("a b")])))

    def test_sequences(self):
        self.assertIn("i7: only A, C, G, T", problems(build([row(i7="ACGN")])))
        self.assertIn("i7 has 12 bases, the run's index read 10", problems(build([row(i7="ACGTACGTACGT")])))
        self.assertEqual(build([row(i7="acgtacgtac+aaccggttac", i5="")])["rows"][0]["indexes"], [{"i7": "ACGTACGTAC", "i5": "AACCGGTTAC"}])
        single = parsed(reads=((50, "N"), (8, "Y")))
        r = build([row(i7="ACGTACGT")], single)
        self.assertIn("not used", r["rows"][0]["warnings"][0])
        self.assertEqual(data(r["sheet"]), ["Sample_ID,index", "a,ACGTACGT"])

    def test_collisions(self):
        near = [row("a", "AAAAAAAAAA", "CCCCCCCCCC"), row("b", "AAAAAAAATT", "CCCCCCCCCC")]
        self.assertIn("too close to a (row 1) in lane 1", problems(build(near)))
        self.assertEqual(problems(build(near, mm1=0)), "")
        self.assertEqual(problems(build([near[0], row("b", "AAAAAAATTT", "CCCCCCCCCC")])), "")  # 3 apart: one mismatch each is safe
        self.assertEqual(problems(build([near[0], row("b", "AAAAAAAAAA", "CCCCCCCTTT")])), "")  # i5 tells them apart
        self.assertEqual(problems(build([dict(near[0], lanes="1"), dict(near[1], lanes="2-4")])), "")
        self.assertIn("same index", problems(build([near[0], dict(near[0], id="b")])))
        self.assertIn("same index", problems(build([near[0], near[0]])))  # bcl-convert refuses it within one sample too
        self.assertEqual(problems(build([dict(near[0]), dict(near[0], id="b", include=False)])), "")

    def test_many_collisions_as_pairs_say(self):
        import itertools
        import random
        random.seed(1)
        for mm, length in ((0, 2), (1, 5), (2, 8)):
            seqs = ["".join(random.choice("ACGT") for _ in range(length)) for _ in range(60)]
            entries = [{"row": i, "id": "s{}".format(i), "lanes": [1], "i7": s, "i5": seqs[-i - 1]} for i, s in enumerate(seqs)]
            rows = [{"errors": []} for _ in seqs]
            bcl.collisions(entries, rows, [mm, mm])
            want = {b["row"] for a, b in itertools.combinations(entries, 2) if bcl.distance(a["i7"], b["i7"]) <= 2 * mm and bcl.distance(a["i5"], b["i5"]) <= 2 * mm}
            got = {i for i, r in enumerate(rows) if r["errors"]}
            self.assertEqual(got, want)
            self.assertGreater(len(want), 3)

    def test_lanes(self):
        self.assertEqual(bcl.parse_lanes("1-3,5", 8), [1, 2, 3, 5])
        self.assertEqual(bcl.parse_lanes("*", 2), [1, 2])
        for bad in ("0", "9", "3-1", "x", "1;rm"):
            with self.assertRaises(ValueError):
                bcl.parse_lanes(bad, 8)

    def test_override_cycles(self):
        self.assertIn("adds up to 9 cycles, the run has 10", problems(build([row()], override_cycles="Y28;I9;I10;Y90")))
        self.assertIn("has 3 reads, the run has 4", problems(build([row()], override_cycles="Y28;I10;Y90")))
        self.assertIn("not made of", problems(build([row()], override_cycles="Y28;I10;I*;Y90")))
        self.assertIn("i7 has 10 bases, OverrideCycles reads 8", problems(build([row()], override_cycles="Y28;I8N2;I10;Y90")))
        self.assertIn("not an index read", problems(build([row()], override_cycles="I28;I10;I10;Y90")))
        self.assertEqual(build([row()], override_cycles=" y26n2;i10;i10;y90 ")["override_cycles"], "Y26N2;I10;I10;Y90")

    def test_atac(self):
        run = parsed(reads=((50, "N"), (8, "Y"), (16, "Y"), (50, "N")), rc="Y", instrument="LH00001")
        r = build([row("A", "SI-NA-Z1", "")], run, preset="10x_atac", index_fastq=True)
        self.assertEqual(r["override_cycles"], "Y50;I8;U16;Y50")
        self.assertIn("CreateFastqForIndexReads,1\nTrimUMI,0\n", r["sheet"])
        self.assertEqual(data(r["sheet"])[1:], ["A," + x for x in TABLES["SI-NA-Z1"]["i7"]])
        self.assertIn("I2 file", problems(build([row("A", "SI-NA-Z1", "")], run, preset="10x_atac")))  # the barcodes would be lost
        self.assertIn("16 cycles) is not used", " ".join(build([row("A", "SI-NA-Z1", "")], run)["warnings"]))
        self.assertIn("ATAC run?", " ".join(build([row("A", "ACGTACGT", "")], preset="10x_atac", index_fastq=True)["warnings"]))


class Sheet(unittest.TestCase):
    def test_plain(self):
        s = build([row("a"), row("b", "TTTTTTTTTT", "GGGGGGGGGG")])["sheet"]
        self.assertEqual(s, "[Header]\nFileFormatVersion,2\n\n[BCLConvert_Settings]\nOverrideCycles,Y28;I10;I10;Y90\nCreateFastqForIndexReads,0\n\n"
                            "[BCLConvert_Data]\nSample_ID,index,index2\na,ACGTACGTAC,AACCGGTTAC\nb,TTTTTTTTTT,GGGGGGGGGG\n")
        self.assertNotIn("TrimUMI", s)  # refused by bcl-convert when nothing is a UMI

    def test_lanes_projects_and_settings(self):
        r = build([row("a", lanes="1,3", project="p"), row("b", "TTTTTTTTTT", "GGGGGGGGGG")], lanes="1-3", mm2=0, adapter1="acgt", no_lane_splitting=True)
        self.assertEqual(data(r["sheet"])[:4], ["Lane,Sample_ID,index,index2,Sample_Project", "1,a,ACGTACGTAC,AACCGGTTAC,p", "3,a,ACGTACGTAC,AACCGGTTAC,p", "1,b,TTTTTTTTTT,GGGGGGGGGG,"])
        for line in ("BarcodeMismatchesIndex2,0", "AdapterRead1,ACGT", "NoLaneSplitting,true"):
            self.assertIn("\n" + line + "\n", r["sheet"])
        self.assertNotIn("BarcodeMismatchesIndex1", r["sheet"])

    def test_mixed_lengths_get_their_own_cycles(self):
        r = build([row("a"), row("b", "TTTTTTTT", "")], mm2=0)
        self.assertTrue(r["per_row"])
        self.assertEqual(data(r["sheet"]), ["Sample_ID,index,index2,OverrideCycles,BarcodeMismatchesIndex2", "a,ACGTACGTAC,AACCGGTTAC,Y28;I10;I10;Y90,0",
                                            "b,TTTTTTTT,,Y28;I8N2;N10;Y90,na"])
        self.assertNotIn("\nOverrideCycles,Y", r["sheet"])


class Folders(unittest.TestCase):
    """COLLECTOR on made-up folders."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, name="run", bcl_files=True, cycles=138, lanes=1, info=None):
        run = self.root / name
        run.mkdir(parents=True)
        (run / "RunInfo.xml").write_text(info or run_info(lanes=lanes))
        if bcl_files:
            for lane in range(1, lanes + 1):
                d = run / "Data/Intensities/BaseCalls/L00{}".format(lane)
                d.mkdir(parents=True)
                for c in range(1, cycles + 1):
                    (d / "{:04d}.bcl.bgzf".format(c)).write_text("x")
            (run / "RTAComplete.txt").write_text("")
        return run

    def test_a_run_its_sheets_and_the_folder_above(self):
        run = self.make()
        (self.root / "sample.csv").write_text("Lane,Sample,Index\n1,A,SI-TT-Z1\n")
        (run / "delivery_manifest.csv").write_text("file,md5\nindex,sample\n")
        (run / "sheet.csv").write_text("[Data]\nSample_ID,index\nA,ACGT\n")
        for folder in (run, self.root):
            r = bcl.inspect(LOCAL, str(folder))
            self.assertEqual((r["kind"], r["run"]["path"]), ("bcl", str(run)))
            self.assertEqual([(s["name"], s["format"]) for s in r["sheets"]], [("sheet.csv", "v1"), ("sample.csv", "cellranger")])
        self.assertEqual((r["run"]["platform"], r["run"]["lanes"], r["run"]["bytes"], r["run"]["format"]), ("NextSeq 500/550", 1, 138, "bcl.bgzf"))
        self.assertEqual([w for w in r["run"]["warnings"] if "ten minutes" not in w], [])

    def test_unfinished_copies(self):
        run = self.make(cycles=100, lanes=2)
        (run / "RTAComplete.txt").unlink()
        calls = run / "Data/Intensities/BaseCalls"
        shutil.rmtree(calls / "L002")
        (calls / "L001/0005.bcl.bgzf").write_text("")
        (calls / "L001/0101.bcl.bgzf.part").write_text("x")
        text = " ".join(bcl.inspect(LOCAL, str(run))["run"]["warnings"])
        for part in ("Lane 2 is missing", "lane 1: 100 of 138", "Neither CopyComplete.txt", "0101.bcl.bgzf.part", "Empty BCL files", "ten minutes"):
            self.assertIn(part, text)

    def test_a_delivery_that_is_already_fastq(self):
        run = self.make(bcl_files=False)
        (run / "fastq").mkdir()
        for n in ("a_S1_L005_R1_001.fastq.gz", "a_S1_L005_R2_001.fastq.gz"):
            (run / "fastq" / n).write_text("x")
        r = bcl.inspect(LOCAL, str(run))
        self.assertEqual((r["kind"], r["run"], r["fastq_folder"]), ("fastq", None, str(run / "fastq")))
        self.assertEqual(r["message"], "This delivery is already FASTQ (2 files in fastq/); there are no BCL files to convert.")
        shutil.rmtree(run / "fastq")
        self.assertEqual(bcl.inspect(LOCAL, str(run))["kind"], "none")

    def test_several_runs_none_and_missing(self):
        self.make("one", cycles=1)
        self.make("two", bcl_files=False)
        r = bcl.inspect(LOCAL, str(self.root))
        self.assertEqual((r["kind"], [(x["name"], x["bcl"]) for x in r["runs"]]), ("choose", [("one", True), ("two", False)]))
        empty = self.root / "it's; $(touch x) empty"
        empty.mkdir()
        self.assertEqual(bcl.inspect(LOCAL, str(empty))["kind"], "none")
        with self.assertRaises(FileNotFoundError):
            bcl.inspect(LOCAL, str(self.root / "no"))
        with self.assertRaises(ValueError):
            bcl.inspect(LOCAL, "relative")

    def test_hostile_xml(self):
        bomb = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><RunInfo><Run Id="&a;"/></RunInfo>'
        run = self.make(info=bomb, cycles=1)
        with self.assertRaisesRegex(ValueError, "document type"):
            bcl.inspect(LOCAL, str(run))
        with self.assertRaises(ValueError):
            bcl.parse_run({"path": "/r", "run_info": "<RunInfo><Run/></RunInfo>"})
        with self.assertRaises(ValueError):
            bcl.parse_run({"path": "/r", "run_info": None})


FAKE = r'''#!/bin/bash
# stands in for bcl-convert: records its arguments, writes Reports/ and FASTQ files
printf '%s\n' "$@" > "$FAKE_ARGS"
while [ $# -gt 0 ]; do case $1 in --output-directory) out=$2;; --bcl-validate-sample-sheet-only) check=1;; esac; shift; done
[ -n "$check" ] && { [ "$FAKE_FAIL" = sheet ] && { echo "ERROR: Sample Sheet Error: made up"; exit 1; }; exit 0; }
mkdir -p "$out/Reports" "$out/Logs"
[ "$FAKE_FAIL" = early ] && { echo "ERROR: 2026 thread 1 ERROR: Something is wrong"; echo "ERROR: Assertion failed in x.cpp"; exit 3; }
echo x > "$out/a_S1_L001_R1_001.fastq.gz"
printf 'Lane,SampleID,Index,# Reads,# Perfect Index Reads\n1,a,ACGT,90,80\n1,Undetermined,,10,0\n' > "$out/Reports/Demultiplex_Stats.csv"
echo "Lane 1 Post-run Information:"
'''


class Job(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self.tmp.name)) / "o'dd $(touch pwned) \"dir\"; x"
        self.run_ = self.root / "run"
        (self.run_ / "Data/Intensities/BaseCalls").mkdir(parents=True)
        (self.run_ / "RunInfo.xml").write_text("x")
        self.out = self.root / "out"
        self.job = self.root / "job"
        self.job.mkdir()
        shutil.copy(str(bcl.SUMMARY), str(self.job / "bcl_summary.py"))
        (self.root / "bin").mkdir()
        fake = self.root / "bin/bcl-convert"
        fake.write_text(FAKE)
        fake.chmod(0o755)

    def tearDown(self):
        self.tmp.cleanup()

    def params(self, **kw):
        return dict({"run": dict(parsed(), path=str(self.run_)), "output": str(self.out), "rows": [row()], "settings": {"threads": 16}, "mode": "table"}, **kw)

    def execute(self, p, fail=""):
        text = bcl.script(p, TABLES).replace("d=/var/log/bcl-convert", "d={}".format(bcl.q(str(self.root / "log"))))
        env = dict(os.environ, PATH="{}:{}".format(self.root / "bin", os.environ["PATH"]), WB_JOB_DIR=str(self.job), FAKE_ARGS=str(self.root / "args"), FAKE_FAIL=fail)
        proc = subprocess.run(["bash", "-Eeuo", "pipefail", "-c", text], cwd=str(self.job), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        args = (self.root / "args").read_text().splitlines() if (self.root / "args").exists() else []
        return proc.returncode, proc.stdout.decode(), args

    def test_converts_with_hostile_names(self):
        code, out, args = self.execute(self.params())
        self.assertEqual(code, 0, out)
        self.assertEqual(args[args.index("--bcl-input-directory") + 1], str(self.run_))
        self.assertEqual(args[args.index("--output-directory") + 1], str(self.out))
        self.assertIn("--force", args)
        self.assertNotIn("--first-tile-only", args)
        self.assertEqual((self.job / "SampleSheet.csv").read_text(), build([row()])["sheet"])
        self.assertEqual(json.loads((self.job / "bcl_summary.json").read_text())["samples"][0]["reads"], 90)
        self.assertIn("##WB step Finished: 1 sample, 90.0% of the reads assigned", out)
        self.assertTrue((self.out / "a_S1_L001_R1_001.fastq.gz").exists())
        self.assertEqual([p for p in Path(self.tmp.name).rglob("pwned")] + [p for p in APP.glob("pwned")], [])
        self.assertEqual(sorted(p.name for p in self.run_.iterdir()), ["Data", "RunInfo.xml"])

    def test_refuses_an_earlier_conversion_but_not_for_a_test(self):
        self.assertEqual(self.execute(self.params())[0], 0)
        code, out, _ = self.execute(self.params())
        self.assertNotEqual(code, 0)
        self.assertIn("##WB step {} already holds Reports/".format(self.out), out)
        shutil.rmtree(self.out / "Reports")
        self.assertIn("already holds FASTQ files (a_S1_L001_R1_001.fastq.gz)", self.execute(self.params())[1])
        self.assertIn("already holds FASTQ", bcl.guard(LOCAL, str(self.run_), str(self.out), False))
        code, out, args = self.execute(self.params(test=True))
        self.assertEqual(code, 0, out)
        test = self.out / "one-tile-test-job"
        self.assertEqual(args[args.index("--first-tile-only") + 1], "true")
        self.assertTrue((test / "Reports").is_dir())
        self.assertEqual(list(test.rglob("*.gz")), [])  # one tile's files are never taken for samples
        self.assertTrue((self.out / "a_S1_L001_R1_001.fastq.gz").exists())

    def test_a_test_never_blocks_the_conversion(self):
        self.assertEqual(self.execute(self.params(test=True))[0], 0)
        self.assertEqual(self.execute(self.params())[0], 0)

    def test_failures_say_why_and_can_be_repeated(self):
        code, out, _ = self.execute(self.params(), "sheet")
        self.assertNotEqual(code, 0)
        self.assertIn("##WB step bcl-convert refuses the sample sheet: Sample Sheet Error: made up", out)
        self.assertFalse(self.out.exists())
        code, out, _ = self.execute(self.params(), "early")
        self.assertEqual(code, 3)
        self.assertIn("##WB step bcl-convert failed: Something is wrong", out)
        self.assertEqual(self.execute(self.params())[0], 0)  # Reports/ of the failure do not block the next attempt

    def test_output_never_touches_the_run(self):
        for bad in (self.run_, self.run_ / "Data/fastq", str(self.run_) + "/x/../Data/y"):
            with self.assertRaises(ValueError):
                bcl.script(self.params(output=str(bad)), TABLES)
        link = self.root / "link"
        link.symlink_to(self.run_ / "Data")
        self.assertIn("own Data/ folder", bcl.guard(LOCAL, str(self.run_), str(link / "fastq"), False))
        self.assertIn("own InterOp/", bcl.guard(LOCAL, str(self.run_), str(self.run_ / "InterOp"), True))
        self.assertIn("is the run folder", bcl.guard(LOCAL, str(self.run_), str(self.run_) + "/.", True))
        self.assertEqual(bcl.guard(LOCAL, str(self.run_), str(self.run_ / "fastq"), False), "")

    def test_a_sheet_as_it_is(self):
        text = "[Data]\r\nanything, 'goes' $(touch pwned)\r\n"
        p = self.params(mode="sheet", sheet_text=text, settings={"lanes": "2"}, rows=None)
        code, out, args = self.execute(p)
        self.assertEqual(code, 0, out)
        self.assertEqual((self.job / "SampleSheet.csv").read_bytes().decode(), text)
        self.assertEqual(args[args.index("--bcl-only-lane") + 1], "2")
        with self.assertRaisesRegex(ValueError, "one lane or all"):
            bcl.script(dict(p, settings={"lanes": "1-2"}), TABLES)
        self.assertIn("cp -- '/x/it'\"'\"'s.csv' ", bcl.script(dict(p, sheet_path="/x/it's.csv"), TABLES))

    def test_test_uses_one_lane_when_all_are_alike(self):
        self.assertIn("\n1,a,", bcl.script(self.params(test=True), TABLES))
        self.assertNotIn("\n2,a,", bcl.script(self.params(test=True), TABLES))
        two = [row(lanes="1"), row("b", "TTTTTTTTTT", lanes="3")]
        self.assertIn("\n3,b,", bcl.script(self.params(test=True, rows=two), TABLES))

    def test_threads_are_bounded(self):
        for n, tiles in ((1, 1), (8, 1), (16, 1), (64, 4), (9999, 16)):
            a = bcl.thread_args(n)
            t, conversion, compression, decompression = (int(x) for x in a[1::2])
            self.assertEqual(t, tiles)
            self.assertLessEqual(t * max(conversion, compression), max(2, min(n, 256)) / 2 + 1)
            self.assertGreaterEqual(min(conversion, compression, decompression), 1)

    def test_errors_stop_the_script(self):
        with self.assertRaisesRegex(ValueError, "Row 1: i7"):
            bcl.script(self.params(rows=[row(i7="XX")]), TABLES)
        for bad in ("relative", "/a\nb", ""):
            with self.assertRaises(ValueError):
                bcl.script(self.params(output=bad), TABLES)


class Summary(unittest.TestCase):
    def summary(self, stats, unknown=()):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "Demultiplex_Stats.csv").write_text("Lane,SampleID,Index,# Reads,# Perfect Index Reads\n" + "".join("{},{},{},{},{}\n".format(*r) for r in stats))
            (Path(d) / "Top_Unknown_Barcodes.csv").write_text("Lane,index,index2,# Reads\n" + "".join("{},{},{},{}\n".format(*r) for r in unknown))
            return bcl_summary.summarise(d)

    def test_shares_over_lanes_and_indexes(self):
        s = self.summary([(1, "a", "AAAA", 30, 30), (1, "a", "CCCC", 20, 10), (2, "a", "AAAA", 25, 20), (1, "b", "GGGG", 20, 20), (1, "Undetermined", "", 3, 0), (2, "Undetermined", "", 2, 0)])
        self.assertEqual([(x["id"], x["reads"], x["share"]) for x in s["samples"]], [("a", 75, 0.75), ("b", 20, 0.2)])
        self.assertEqual((s["total"], s["undetermined"], s["undetermined_share"], s["warnings"], s["hints"]), (100, 5, 0.05, [], []))

    def test_wrong_orientation_is_named(self):
        a7, a5 = "ACGTTACGGA", "AACCGGTTAC"
        cases = {"i5 reverse-complemented": (a7, bcl.revcomp(a5)), "i7 reverse-complemented": (bcl.revcomp(a7), a5), "both indexes reverse-complemented": (bcl.revcomp(a7), bcl.revcomp(a5)),
                 "i7 and i5 swapped": (a5, a7), "i5 read one or two": (a7, a5[1:] + "G"), "i7 read one or two": ("TT" + a7[:-2], a5)}
        for words, (u7, u5) in cases.items():
            s = self.summary([(1, "a", a7 + "-" + a5, 0, 0), (1, "b", "TTTTTTTTTT-GGGGGGGGGG", 50, 50), (1, "Undetermined", "", 50, 0)], [(1, u7, u5, 45)])
            self.assertEqual(len(s["hints"]), 1, words)
            self.assertIn(words, s["hints"][0])
            self.assertIn("without a single read: a", s["warnings"][0])
            self.assertIn("50.0% of the reads belong to no sample", s["warnings"][1])
        other = self.summary([(1, "a", a7 + "-" + a5, 0, 0), (1, "Undetermined", "", 50, 0)], [(1, "GATTACAGAT", "CATCATCATC", 45)])
        self.assertEqual(other["hints"], [])
        fine = self.summary([(1, "a", a7 + "-" + a5, 90, 90), (1, "Undetermined", "", 10, 0)], [(1, a7, bcl.revcomp(a5), 5)])
        self.assertEqual((fine["hints"], fine["warnings"]), ([], []))  # the sample has its reads: nothing is the wrong way round

    def test_single_index(self):
        s = self.summary([(1, "a", "ACGTTACG", 0, 0), (1, "Undetermined", "", 50, 0)], [(1, bcl.revcomp("ACGTTACG"), "", 45)])
        self.assertIn("i7 reverse-complemented", s["hints"][0])


class Permissions(unittest.TestCase):
    def test_runs_are_read_and_converted_in_the_persons_account_only(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ.pop("OMICS_CANVAS_AUTH", None)
            app = server.App(d, "", 3600)
            guest = {"user": "guest", "admin": False}
            for action in ("inspect", "run"):
                body = {"folder": d, "params": {"run": dict(parsed(), path=d), "output": d + "/out", "rows": [row()], "settings": {}}}
                with self.assertRaisesRegex(PermissionError, "account and password"):
                    app.bcl(action, body, guest)
                with self.assertRaisesRegex(PermissionError, "account and password"):
                    app.check(dict(body, kind="bcl"), guest)
            self.assertEqual(app.jobs.jobs, {})
            # the same request by an administrator reaches the folder, and is refused for what it holds, before a job is made
            with self.assertRaisesRegex(ValueError, "There is no RunInfo.xml"):
                app.bcl("run", body, {"user": remote.SERVICE_USER, "admin": True})
            self.assertEqual((app.jobs.jobs, os.path.exists(d + "/out")), ({}, False))


class Neighbours(unittest.TestCase):
    """The FASTQ pages and the download page."""

    def test_what_a_listing_holds(self):
        def files(*names):
            return [{"path": n, "dir": n.endswith("/"), "bytes": 1} for n in names]
        self.assertEqual(bcl.contents(files("d/a_R1.fastq.gz", "d/a_R2.fq.gz", "md5.txt")), {"fastq": 2, "runs": [], "truncated": False})
        run = files("x/run1/RunInfo.xml", "x/run1/Data/Intensities/BaseCalls/L001/C1.1/L001_1.cbcl", "x/run1/Data/Intensities/s.locs")
        self.assertEqual(bcl.contents(run)["runs"], ["x/run1"])
        self.assertEqual(bcl.contents(files("RunInfo.xml", "Data/Intensities/BaseCalls/L001/s_1.filter"))["runs"], [""])  # the delivery is the run
        self.assertEqual(bcl.contents(files("RunInfo.xml", "InterOp/x.bin", "fastq/a_R1.fastq.gz")), {"fastq": 1, "runs": [], "truncated": False})
        self.assertEqual(bcl.contents(files("a.txt"), True), {"fastq": 0, "runs": [], "truncated": True})
        self.assertEqual(bcl.downloaded_runs([{"dest": "/nfs/x/run1/Data/Intensities/BaseCalls/L001/a.cbcl"}, {"dest": "/nfs/x/a.fastq.gz"}, {"dest": None}]), ["/nfs/x/run1"])

    def test_atac_libraries_named_by_bcl_convert(self):
        with tempfile.TemporaryDirectory() as d:
            files = []
            for sample, barcode in (("nuclei", "A" * 16), ("cells", "A" * 10)):
                for r, seq in (("R1", "C" * 50), ("R2", "C" * 50), ("I1", "G" * 8), ("I2", barcode)):
                    p = os.path.join(d, "{}_S1_L001_{}_001.fastq.gz".format(sample, r))
                    subprocess.run("printf '@r\\n{0}\\n+\\n{0}\\n' | gzip > {1}".format(seq, p), shell=True, check=True)
                    files.append({"path": p, "size": 1})
            found = fastq.group_10x(files)
            fastq.check_index2(LOCAL, found)
            self.assertEqual({s["key"]: s["kind"] for s in found}, {"nuclei": "atac", "cells": "gex"})
            self.assertNotIn("index2", found[0])

    def test_undetermined_reads_are_listed_not_chosen(self):
        files = [{"path": "/f/{}_S{}_L001_{}_001.fastq.gz".format(n, i, r), "size": 1} for i, n in enumerate(("Undetermined", "a")) for r in ("R1", "R2")]
        for group in (fastq.group_bulk, fastq.group_10x):
            self.assertEqual({s["prefix"]: s["include"] for s in group(files)}, {"Undetermined": False, "a": True})
        self.assertEqual([p["name"] for p in fastq.pair_multiome(fastq.group_10x(files))], ["a"])


if __name__ == "__main__":
    unittest.main()
