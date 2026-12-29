import contextlib
import gzip
import hashlib
import http.client
import http.server
import io
import json
import math
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import great
import great_service
import server

# A small assembly worked out by hand. chrA (100 kb, a gap at 90-100 kb) holds g1 (+, TSS 10 kb), g2 (-, 30 kb) and
# g3 (+, 60 kb); chrB (50 kb) holds g4 (-, 20 kb) with a curated domain over all of chrB.
GENES = [("G1", "GENE1", "chrA", 10000, "+"), ("G2", "GENE2", "chrA", 30000, "-"),
         ("G3", "GENE3", "chrA", 60000, "+"), ("G4", "GENE4", "chrB", 20000, "-")]
SIZES = {"chrA": 100000, "chrB": 50000}


def write_assembly(folder, name="hg38", label=""):
    """data/<name>/ in folder; label starts the GO term names (GREAT 3.0.0's data in data/v3/ get "v3 ")."""
    folder = Path(folder) / name
    folder.mkdir(parents=True)
    (folder / "genes.tsv").write_text("#id\tchrom\ttss\tstrand\tsymbol\n" + "".join(
        "{}\t{}\t{}\t{}\t{}\n".format(g[0], g[2], g[3], g[4], g[1]) for g in GENES))
    (folder / "chrom.sizes").write_text("".join("{}\t{}\n".format(c, s) for c, s in SIZES.items()))
    (folder / "gaps.bed").write_text("chrA\t90000\t100000\n")
    (folder / "curated.tsv").write_text("#chrom\tstart\tend\tgene_id\tnote\nchrB\t0\t50000\tG4\ttest\n")
    ontologies = [("GOBiologicalProcess", "GO Biological Process", "GO",
                   [["T:1", label + "term one"], ["T:2", label + "term two"], ["T:3", label + "term three"]],
                   [[0, 1], [2], [3]]),
                  ("EnsemblGenes", "Ensembl Genes", "Genes", [[g[0], g[1]] for g in GENES], [[0], [1], [2], [3]])]
    extra = [("MSigPathway", "MSigDB Pathway", "Pathway Data", [["PATHWAY_A", "pathway a"]], [[0, 3]])]
    for key, title, category, terms, genes in ontologies + extra:
        with gzip.open(str(folder / (key + ".json.gz")), "wt") as handle:
            json.dump({"key": key, "name": title, "category": category, "version": "test", "terms": terms,
                       "genes": genes}, handle)
    info = lambda items: [{"key": o[0], "name": o[1], "category": o[2], "terms": len(o[3]), "version": "test"}
                          for o in items]
    (folder / "manifest.json").write_text(json.dumps({
        "assembly": name, "built": "2026-11-05", "genes": len(GENES), "ontologies": info(ontologies),
        "extraOntologies": info(extra)}))
    return folder.parent


def write_versions(folder):
    """GREAT 4.0.4's hg38 and GREAT 3.0.0's hg19 (data/v3/hg19)."""
    write_assembly(Path(folder) / "v3", "hg19", label="v3 ")
    return write_assembly(folder)


def binomial_exact(n, k, p):
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1))


def hypergeometric_exact(total, successes, draws, k):
    return sum(math.comb(successes, i) * math.comb(total - successes, draws - i)
               for i in range(k, min(successes, draws) + 1)) / math.comb(total, draws)


class StatisticsTests(unittest.TestCase):
    def test_binomial_tail_matches_the_exact_sum(self):
        for n, k, p in ((4, 2, 55 / 140), (100, 10, 0.03), (1000, 40, 0.02), (20, 20, 0.5), (50, 1, 0.001)):
            self.assertAlmostEqual(great.binomial_upper(n, k, p) / binomial_exact(n, k, p), 1.0, places=5)
        self.assertEqual(great.binomial_upper(10, 0, 0.3), 1.0)
        self.assertEqual(great.binomial_upper(10, 3, 0.0), 0.0)

    def test_hypergeometric_tail_matches_the_exact_sum(self):
        for args in ((18549, 13, 1418, 5), (18549, 400, 3000, 30), (100, 20, 30, 2), (100, 20, 30, 15), (50, 50, 10, 10)):
            self.assertAlmostEqual(great.hypergeometric_upper(*args), hypergeometric_exact(*args), places=12)
        self.assertEqual(great.hypergeometric_upper(100, 5, 10, 6), 0.0)
        self.assertEqual(great.hypergeometric_upper(100, 5, 10, 0), 1.0)

    def test_corrections_are_great_style(self):
        ranks, bonferroni, fdr = great.corrections([0.01, 0.001, 0.5])
        self.assertEqual(ranks, [2, 1, 3])
        self.assertAlmostEqual(bonferroni[0], 0.03)
        self.assertAlmostEqual(fdr[0], 0.015)  # m p / rank, not forced monotone
        self.assertEqual(bonferroni[2], 1.0)


class DomainTests(unittest.TestCase):
    def test_basal_plus_extension_follows_create_regulatory_domains(self):
        domains = great.regulatory_domains(GENES, SIZES, "basalPlusExt", 5000, 1000, 1000000)
        # g1 stops at g2's basal domain (g2 is minus: 30 kb - 1 kb); g2 starts after g1's (10 kb + 1 kb) and stops
        # at g3's (60 kb - 5 kb); g3 starts after g2's basal domain (30 kb + 5 kb upstream of a minus gene)
        self.assertEqual(domains, [(0, 29000), (11000, 55000), (35000, 100000), (0, 50000)])

    def test_two_nearest_and_single_nearest(self):
        self.assertEqual(great.regulatory_domains(GENES, SIZES, "twoClosest", extension=1000000),
                         [(0, 30000), (10000, 60000), (30000, 100000), (0, 50000)])
        self.assertEqual(great.regulatory_domains(GENES, SIZES, "oneClosest", extension=1000000),
                         [(0, 20000), (20000, 45000), (45000, 100000), (0, 50000)])
        self.assertEqual(great.regulatory_domains(GENES, SIZES, "oneClosest", extension=4000)[0], (6000, 14000))

    def test_parameters_take_rgreat_kilobases(self):
        params = great.normalized_params({"rule": "basalPlusExt", "adv_upstream": "10", "adv_downstream": "2.5",
                                          "adv_span": "500", "includeCuratedRegDoms": "0"})
        self.assertEqual((params["upstream"], params["downstream"], params["extension"]), (10000, 2500, 500000))
        self.assertFalse(params["curated"])
        with self.assertRaises(great.InputError):
            great.normalized_params({"rule": "closest"})


class ReadRegionsTests(unittest.TestCase):
    sizes = {"chr1": 1000000, "chr2": 500000, "chrX": 300000, "chrM": 16569}

    def read(self, text, **options):
        data = text if isinstance(text, bytes) else text.encode()
        return great.read_regions(data, self.sizes, **options)

    def test_bed_with_track_lines_comments_and_dot_names(self):
        regions, report = self.read("track name=x\n# comment\nchr1\t100\t200\t.\t0\t+\nchr2\t5\t9\tpeak2\t3\t-\n")
        self.assertEqual(regions, [("chr1", 100, 200, "", None), ("chr2", 5, 9, "peak2", None)])
        self.assertIn("BED6", report["notes"][0])

    def test_chromosome_names_contigs_and_bad_lines_are_reported(self):
        regions, report = self.read("1\t10\t20\nMT\t1\t5\nchrUn_gl000220\t1\t5\nx\t30\t20\nchr1\tten\t20\nchr2\t400000\t600000\n")
        self.assertEqual([r[:3] for r in regions], [("chr1", 10, 20), ("chrM", 1, 5), ("chrX", 20, 30), ("chr2", 400000, 500000)])
        kinds = {issue["kind"]: issue["count"] for issue in report["issues"]}
        self.assertEqual(kinds, {"unknownChromosome": 1, "swapped": 1, "badCoordinates": 1, "clipped": 1})
        self.assertIn(["1", "chr1"], report["renamed"])

    def test_granges_csv_with_header_is_one_based(self):
        regions, report = self.read('seqnames,start,end,width,strand,peak\n"chr1",1001,2000,1000,*,p1\n2,"1,001","1,500",500,*,p2\n')
        self.assertEqual(regions, [("chr1", 1000, 2000, "p1", None), ("chr2", 1000, 1500, "p2", None)])
        self.assertEqual(report["columns"]["chrom"], "seqnames")

    def test_columns_found_by_name_anywhere(self):
        regions, _ = self.read("gene\tscore\tChromosome\tStart\tEnd\nABC\t1.5\tchr1\t100\t200\n")
        self.assertEqual(regions[0][:3], ("chr1", 100, 200))

    def test_narrowpeak_summit_and_macs_xls(self):
        regions, report = self.read("chr1\t100\t300\tp1\t50\t.\t5.1\t3.2\t2.1\t40\n")
        self.assertEqual(regions[0][4], 140)
        self.assertEqual(report["summits"], 1)
        xls = ("# This file is generated by MACS\n\nchr\tstart\tend\tlength\tabs_summit\tpileup\t-log10(pvalue)\t"
               "fold_enrichment\t-log10(qvalue)\tname\nchr1\t101\t300\t200\t150\t12\t8\t4\t6\tpeak_1\n")
        regions, report = self.read(xls)
        self.assertEqual(regions, [("chr1", 100, 300, "peak_1", 149)])
        self.assertIn("MACS", report["notes"][0])

    def test_region_strings_and_positions(self):
        regions, _ = self.read("chr1:1,001-2,000\nchr2-501-600 myname\n")
        self.assertEqual([r[:4] for r in regions], [("chr1", 1000, 2000, ""), ("chr2", 500, 600, "myname")])
        regions, _ = self.read("chr1 12345\nchrX 99\n")
        self.assertEqual([r[:3] for r in regions], [("chr1", 12344, 12345), ("chrX", 98, 99)])

    def test_scientific_notation_and_compressed_files(self):
        regions, _ = self.read(gzip.compress(b"chr1\t1e+05\t100500\n"))
        self.assertEqual(regions[0][:3], ("chr1", 100000, 100500))
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as handle:
            handle.writestr("peaks.bed", "chr2\t10\t20\n")
        self.assertEqual(self.read(archive.getvalue())[0][0][:3], ("chr2", 10, 20))

    def test_coordinates_can_be_forced(self):
        self.assertEqual(self.read("chr1\t100\t200\n", coordinates="one")[0][0][1], 99)
        self.assertEqual(self.read("seqnames,start,end\nchr1,100,200\n", coordinates="bed")[0][0][1], 100)

    def test_nothing_usable_is_an_input_error(self):
        with self.assertRaises(great.InputError):
            self.read("# only a comment\n")
        with self.assertRaises(great.InputError):
            self.read("chrZ\t1\t10\n")

    def test_only_ten_columns_are_narrowpeak(self):
        # BED12 and gappedPeak hold an integer in column 10 too (blockCount): no summit from it
        bed12 = "".join("chr1\t{}\t{}\ttx{}\t0\t+\t{}\t{}\t0\t3\t100,100,100\t0,2000,9900\n".format(
            s, s + 10000, i, s + 50, s + 9000) for i, s in enumerate(range(1000, 100000, 20000)))
        regions, report = self.read(bed12)
        self.assertIn("BED12", report["notes"][0])
        self.assertEqual((report["summits"], regions[0][4]), (0, None))
        gapped = "chr1\t100\t5000\tg1\t0\t.\t100\t5000\t0\t2\t50,50\t0,4850\t3.5\t4.1\t2.2\n"
        regions, report = self.read(gapped)
        self.assertEqual((report["summits"], regions[0][4]), (0, None))
        regions, report = self.read("chr1\t100\t300\tp1\t50\t.\t5.1\t3.2\t2.1\t40 \t\nchr1\t500\t900\tp2\t50\t.\t5\t3\t2\t7\n")
        self.assertIn("narrowPeak", report["notes"][0])  # trailing whitespace does not change it
        self.assertEqual([r[4] for r in regions], [140, 507])

    def test_header_without_an_end_column_says_so(self):
        for text in ("chrom,start,name\nchr1,100,a\nchr2,200,b\n", "chr\tstart\tscore\nchr1\t100\t5\n"):
            with self.assertRaises(great.InputError) as raised:
                self.read(text)
            self.assertIn("no end column", str(raised.exception))

    def test_damaged_archives_are_input_errors(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as handle:
            handle.writestr("peaks.bed", "chr2\t10\t20\n" * 200)
        damaged = (gzip.compress(b"chr1\t10\t20\n" * 200)[:-12],  # truncated gzip
                   b"PK\x03\x04" + b"not a zip file" * 10,  # not a zip archive
                   archive.getvalue()[:60],  # truncated zip
                   b"BZh91AY&SY" + b"\x00" * 20,  # broken bzip2
                   b"\xfd7zXZ\x00" + b"\x00" * 20)  # broken xz
        for data in damaged:
            with self.assertRaises(great.InputError, msg=repr(data[:12])) as raised:
                self.read(data)
            self.assertIn("could not be decompressed", str(raised.exception))


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.data = write_assembly(self.temporary.name)
        self.engine = great.Engine(self.data)

    def tearDown(self):
        self.temporary.cleanup()

    def job(self, regions, params=None):
        folder = Path(self.temporary.name) / "job"
        folder.mkdir(exist_ok=True)
        (folder / "job.json").write_text(json.dumps({"assembly": "hg38", "params": great.normalized_params(params or {})}))
        great.write_job_regions(folder, "fg.tsv.gz", regions)
        return folder

    def test_whole_genome_test_by_hand(self):
        regions = [("chrA", 5000, 5010, "r1", None), ("chrA", 20000, 20002, "r2", None),
                   ("chrA", 70000, 70001, "r3", None), ("chrB", 100, 200, "r4", None)]
        folder = self.job(regions)
        summary = great.analyze(self.engine, folder)
        self.assertEqual(summary["genesHit"], 4)
        self.assertEqual(summary["graphs"]["genesPerRegion"], [0, 3, 1, 0])
        rows = {r[0]: r for r in great.read_json_gz(folder / "GOBiologicalProcess.json.gz")}
        non_gap = 140000
        term_one = rows["T:1"]
        self.assertAlmostEqual(term_one[2], 55000 / non_gap)  # [0, 55 kb) of chrA
        self.assertEqual(term_one[4], 2)
        self.assertAlmostEqual(term_one[7] / binomial_exact(4, 2, 55000 / non_gap), 1.0, places=5)
        self.assertAlmostEqual(rows["T:2"][2], 55000 / non_gap)  # [35, 100 kb) minus the 10 kb gap
        self.assertEqual(len(term_one), 15)  # rGREAT's column count
        associations = great.read_associations(folder)
        self.assertEqual(associations[1], ("r2", [(0, 10000), (1, 9999)]))  # minus strand: TSS - 1 - midpoint
        details = great.term_details(self.engine, folder, "GOBiologicalProcess", "T:1")
        self.assertEqual([r["region"] for r in details["byRegion"]], ["r1", "r2"])
        self.assertEqual(details["graphs"]["regionsPerGene"], [1, 1, 0, 0, 0])

    def test_without_curated_domains_and_with_another_rule(self):
        regions = [("chrB", 45000, 45010, "far", None)]
        with_curated = great.analyze(self.engine, self.job(regions))
        self.assertEqual(with_curated["associatedRegions"], 1)
        rows = {r[0]: r for r in great.read_json_gz(Path(self.temporary.name) / "job" / "GOBiologicalProcess.json.gz")}
        self.assertEqual(rows["T:3"][4], 1)
        summary = great.analyze(self.engine, self.job(regions, {"rule": "oneClosest", "oneDistance": "10"}))
        self.assertEqual(summary["associatedRegions"], 1)  # the curated domain still covers chrB
        summary = great.analyze(self.engine, self.job(regions, {"rule": "oneClosest", "oneDistance": "10",
                                                                "includeCuratedRegDoms": "0"}))
        self.assertEqual(summary["associatedRegions"], 0)  # 10 kb around g4's TSS ends at 30 kb

    def test_background_test_never_reports_p_zero_from_more_hits_than_the_background(self):
        params = great.normalized_params({})
        model = self.engine.model("hg38", params)
        ontology = model.assembly.ontology("GOBiologicalProcess")
        inside, outside = model.segment("chrA", 5000), model.segment("chrB", 100)  # T:1's genes; GENE4 (T:3)
        rows = great.enrichment_background(model, ontology, [inside], [inside, outside], set(), set())
        self.assertAlmostEqual({r[0]: r for r in rows}["T:1"][11], 0.5)
        with self.assertRaises(RuntimeError):  # a test region missing from the background: T:1 has k = 1, K = 0
            great.enrichment_background(model, ontology, [inside], [outside], set(), set())
        with self.assertRaises(RuntimeError):  # more test regions than background regions
            great.enrichment_background(model, ontology, [inside, inside], [inside], set(), set())


class VersionTests(unittest.TestCase):
    def test_versions_and_their_data(self):
        self.assertEqual([great.great_version(v) for v in ("", None, "4", "4.0", "v4", "4.0.4", "default")], ["4.0.4"] * 7)
        self.assertEqual([great.great_version(v) for v in ("3", "3.0", "3.0.0", "V3")], ["3.0.0"] * 4)
        with self.assertRaises(great.InputError):
            great.great_version("2.0.2")
        self.assertEqual((great.data_key("4.0.4", "hg38"), great.data_key("3", "hg19")), ("hg38", "v3/hg19"))
        with self.assertRaises(great.InputError):
            great.data_key("3.0.0", "hg38")  # GREAT 3.0.0 has hg19, mm10, mm9
        self.assertEqual(great.job_key({"assembly": "mm10"}), "mm10")  # jobs from before versions: GREAT 4.0.4


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.data = write_versions(root / "data")
        self.service = great_service.GreatService(self.data, root / "state")

    def tearDown(self):
        self.service.pool.stop()
        self.temporary.cleanup()

    def test_submit_export_and_associations(self):
        fg = b"chrA\t5000\t5010\tr1\nchrA\t20000\t20002\tr2\nchrA\t70000\t70001\tr3\nchrB\t100\t200\tr4\n"
        job = self.service.submit("hg38", fg, client="10.0.0.1", name="test regions")
        self.assertEqual(job["status"], "done")
        tsv = great_service.export_tsv(self.service, job).splitlines()
        self.assertTrue(tsv[3].startswith("# Ontology\tID\tDesc\tBinomRank"))  # rGREAT drops 3 lines, then a header
        body = [line.split("\t") for line in tsv[4:] if not line.startswith("#")]
        term_one = next(f for f in body if f[1] == "T:1")
        self.assertEqual(len(term_one), 24)
        self.assertEqual(term_one[22], "r1,r2")
        self.assertEqual(term_one[23], "GENE1,GENE2")
        table = great_service.association_table(self.service, job).splitlines()
        self.assertEqual(table[1:3], ["r1\tGENE1 (-4996)", "r2\tGENE1 (+10000), GENE2 (+9999)"])
        by_gene = great_service.association_table(self.service, job, "gene").splitlines()
        self.assertIn("GENE1\tr1 (-4996), r2 (+10000)", by_gene)

    def test_great_3(self):
        fg = b"chrA\t5000\t5010\tr1\nchrA\t20000\t20002\tr2\n"
        job = self.service.submit("hg19", fg, client="10.0.0.9", version="3")
        self.assertEqual((job["version"], job["assembly"]), ("3.0.0", "hg19"))
        rows = {r[0]: r for r in self.service.rows(job["id"], "GOBiologicalProcess")}
        self.assertEqual(rows["T:1"][1], "v3 term one")  # data/v3/hg19
        self.assertTrue(great_service.export_tsv(self.service, job).startswith("# GREAT version 3.0.0 (Omics Canvas)"))
        self.assertEqual(self.service.term(job["id"], "GOBiologicalProcess", "T:1")["name"], "v3 term one")
        with self.assertRaises(great.InputError):
            self.service.submit("hg38", fg, client="10.0.0.9", version="3.0.0")
        with self.assertRaises(great.InputError):
            self.service.submit("hg19", fg, client="10.0.0.9")  # GREAT 4.0.4's hg19 is not built here
        self.assertEqual([(v["version"], [a["name"] for a in v["assemblies"]]) for v in self.service.versions()],
                         [("4.0.4", ["hg38"]), ("3.0.0", ["hg19"])])

    def test_extra_ontologies_only_when_asked(self):
        fg = b"chrA\t5000\t5010\tr1\n"
        keys = lambda job: [o["key"] for o in job["summary"]["ontologies"]]
        self.assertEqual(keys(self.service.submit("hg38", fg, client="10.0.0.8")), ["GOBiologicalProcess", "EnsemblGenes"])
        job = self.service.submit("hg38", fg, raw_params={"extraOntologies": "1"}, client="10.0.0.8")
        self.assertEqual(keys(job), ["GOBiologicalProcess", "MSigPathway", "EnsemblGenes"])  # before the Genes category
        self.assertEqual(self.service.rows(job["id"], "MSigPathway")[0][:2], ["PATHWAY_A", "pathway a"])

    def test_background_set_must_hold_the_test_set(self):
        job = self.service.submit("hg38", b"chrA\t5000\t5010\n", b"chrA\t70000\t70010\nchrB\t10\t20\n", client="10.0.0.2")
        self.assertEqual(job["background"], "regions")
        self.assertEqual(job["summary"]["backgroundRegions"], 3)
        self.assertIn("added", job["warnings"][0])
        rows = self.service.rows(job["id"], "GOBiologicalProcess")
        self.assertEqual(len(rows[0]), 12)  # rGREAT's foreground/background columns

    def test_background_holds_repeated_test_regions(self):
        # the test set lists one region 3 times, the background once: the background gets the extra copies, so a
        # term never has more test-set hits than background hits (that gave p = 0)
        bg = b"chrA\t5000\t5010\nchrA\t70000\t70010\nchrB\t10\t20\n"
        job = self.service.submit("hg38", b"chrA\t5000\t5010\n" * 3, bg, client="127.0.0.1")
        self.assertEqual(job["summary"]["backgroundRegions"], 5)
        self.assertTrue(any("repeat a region" in w for w in job["warnings"]), job["warnings"])
        rows = {r[0]: r for r in self.service.rows(job["id"], "GOBiologicalProcess")}
        self.assertEqual((rows["T:1"][4], rows["T:1"][2]), (3, 3))  # k, K
        self.assertAlmostEqual(rows["T:1"][11], hypergeometric_exact(5, 3, 3, 3))  # 1 / 10
        self.assertTrue(all(r[4] <= r[2] and r[11] > 0 for r in rows.values()))
        # without repeats nothing changes: the background keeps its size and the test set's p
        job = self.service.submit("hg38", b"chrA\t5000\t5010\n", bg, client="127.0.0.1")
        self.assertEqual((job["summary"]["backgroundRegions"], job["warnings"]), (3, []))
        self.assertAlmostEqual({r[0]: r for r in self.service.rows(job["id"], "GOBiologicalProcess")}["T:1"][11], 1 / 3)

    def test_background_takes_the_test_sets_summit(self):
        # narrowPeak test region: midpoint 34,999 (GENE2's domain only), summit 40,000 (GENE2 and GENE3: T:2); the
        # background lists the same interval as plain BED
        fg = b"chrA\t25000\t45000\tp1\t0\t.\t5\t3\t2\t15000\n"
        bg = b"chrA\t25000\t45000\nchrB\t10\t20\n"
        job = self.service.submit("hg38", fg, bg, {"anchor": "summit"}, client="127.0.0.1")
        self.assertEqual(job["summary"]["backgroundRegions"], 2)
        self.assertTrue(any("summit" in w for w in job["warnings"]), job["warnings"])
        rows = {r[0]: r for r in self.service.rows(job["id"], "GOBiologicalProcess")}
        self.assertEqual((rows["T:2"][4], rows["T:2"][2]), (1, 1))
        self.assertAlmostEqual(rows["T:2"][11], 0.5)
        job = self.service.submit("hg38", fg, bg, client="127.0.0.1")  # midpoints: nothing to align
        self.assertEqual(job["warnings"], [])
        self.assertEqual({r[0]: r for r in self.service.rows(job["id"], "GOBiologicalProcess")}["T:2"][4], 0)

    def test_admission_registers_the_job_in_the_same_step(self):
        self.service.update_settings({"maxConcurrentJobs": 1, "maxWaitSeconds": 0, "minIntervalSeconds": 0})
        job_id = self.service.admit("10.0.0.6", {"client": "10.0.0.6", "assembly": "hg38"})
        self.assertIn(job_id, self.service.running)  # the slot is taken before admit returns
        with self.assertRaises(great_service.LimitError) as raised:
            self.service.admit("10.0.0.7", {"client": "10.0.0.7", "assembly": "hg38"})
        self.assertEqual(raised.exception.status, 429)
        self.service.running.pop(job_id)

    def test_unfinished_jobs_are_not_listed_and_are_marked_interrupted(self):
        done = self.service.submit("hg38", b"chrA\t5000\t5010\n", client="127.0.0.1", owner="w1")
        folder = self.service.jobs_dir / "20260101-000000-abcdef12"  # left "running" by a stopped server
        folder.mkdir()
        (folder / "job.json").write_text(json.dumps({"id": folder.name, "owner": "w1", "status": "running",
                                                     "created": 1, "assembly": "hg38", "params": {}}))
        self.assertEqual([j["id"] for j in self.service.jobs_of("w1")], [done["id"]])
        self.assertEqual(self.service.mark_interrupted(), 1)
        self.assertEqual(json.loads((folder / "job.json").read_text())["status"], "interrupted")
        self.assertEqual(self.service.mark_interrupted(), 0)
        self.assertEqual(json.loads((self.service.jobs_dir / done["id"] / "job.json").read_text())["status"], "done")
        with self.assertRaises(FileNotFoundError):  # no results to export
            great_service.export_tsv(self.service, self.service.job(folder.name))

    def test_limits_change_live(self):
        self.service.update_settings({"minIntervalSeconds": 60, "maxWaitSeconds": 0})
        self.service.submit("hg38", b"chrA\t5000\t5010\n", client="10.0.0.3")
        with self.assertRaises(great_service.LimitError) as raised:
            self.service.submit("hg38", b"chrA\t5000\t5010\n", client="10.0.0.3")
        self.assertEqual(raised.exception.status, 429)
        self.service.submit("hg38", b"chrA\t5000\t5010\n", client="127.0.0.1")  # exempt
        self.service.update_settings({"minIntervalSeconds": 0})
        self.service.submit("hg38", b"chrA\t5000\t5010\n", client="10.0.0.3")
        self.service.update_settings({"blockedClients": "10.0.0.9"})
        with self.assertRaises(great_service.LimitError):
            self.service.submit("hg38", b"chrA\t5000\t5010\n", client="10.0.0.9")
        with self.assertRaises(ValueError):
            self.service.update_settings({"maxConcurrentJobs": 0})
        with self.assertRaises(great.InputError):
            self.service.update_settings({"maxRegions": 2})
            self.service.submit("hg38", b"chrA\t1\t2\nchrA\t3\t4\nchrA\t5\t6\n", client="10.0.0.4")

    def test_cleanup_by_retention_storage_limit_and_admin(self):
        jobs = [self.service.submit("hg38", b"chrA\t5000\t5010\n", client="127.0.0.1", owner="w1" if i else "w2")
                for i in range(4)]
        records = {r["id"]: r for r in self.service.job_records()}
        self.assertEqual(set(records), {j["id"] for j in jobs})
        self.assertTrue(all(r["bytes"] > 0 for r in records.values()))
        old = self.service.jobs_dir / jobs[0]["id"] / "job.json"  # 40 days old
        job = json.loads(old.read_text())
        job["created"] -= 40 * 86400
        old.write_text(json.dumps(job))
        self.assertEqual(self.service.sweep(force=True)["removed"], 1)  # retention 30 days
        size = records[jobs[1]["id"]]["bytes"]
        self.service.update_settings({"maxStorageMB": 2.5 * size / 1048576})
        self.assertEqual(self.service.sweep(force=True)["removed"], 1)  # the oldest above the limit
        self.assertEqual(len(self.service.job_records()), 2)
        result = self.service.cleanup("jobs", job_ids=[jobs[3]["id"], "../etc"])
        self.assertEqual(result["removed"], 1)
        self.assertGreater(result["freedBytes"], 0)
        self.assertEqual(self.service.cleanup("owner", owner="w1")["removed"], 1)
        self.assertEqual(self.service.job_records(), [])
        self.assertEqual(self.service.status()["lastCleanup"]["reason"], "admin: owner")
        with self.assertRaises(ValueError):
            self.service.cleanup("everything")

    def test_session_page_reads_like_rgreat(self):
        job = self.service.submit("hg38", b"chrA\t5000\t5010\n", client="10.0.0.5")
        page = great_service.session_page(job, "http://server/great/#job=" + job["id"])
        self.assertEqual(re.search(r'var _sessionName = "(.*?)";', page).group(1), job["id"])
        categories = [re.sub(r"<.*?>", "", m) for m in re.findall(r'<div class="gc_header gc_column">.*?</div>', page)]
        items = re.findall(r'<div class="gc_info_item gc_column">.*?</div>', page)
        names = [re.sub(r"<.*?>", "", m).strip() for m in items]
        # rGREAT gives the i-th item (1-based) to the category with the same index modulo their number
        assigned = {c: [n for i, n in enumerate(names, 1) if i % len(categories) == j % len(categories) and n]
                    for j, c in enumerate(categories, 1)}
        self.assertEqual(assigned, {"GO": ["GO Biological Process"], "Genes": ["Ensembl Genes"]})
        self.assertIn('value="GOBiologicalProcess"', page)

    def test_multipart_forms_without_the_cgi_module(self):
        body, content_type = multipart({"species": "hg38", "fgFile": ("x.bed.gz", gzip.compress(b"chrA\t1\t2\n"))})
        fields = great_service.parse_form(content_type, body)
        self.assertEqual(fields["species"], "hg38")
        self.assertEqual(gzip.decompress(fields["fgFile"]), b"chrA\t1\t2\n")
        self.assertEqual(fields["fgFile__filename"], "x.bed.gz")
        self.assertEqual(great_service.parse_form("application/x-www-form-urlencoded", b"a=1&b=x%20y"), {"a": "1", "b": "x y"})


def multipart(fields):
    boundary = "----greattest"
    parts = []
    for name, value in fields.items():
        if isinstance(value, tuple):
            parts.append('--{}\r\nContent-Disposition: form-data; name="{}"; filename="{}"\r\nContent-Type: '
                         'application/octet-stream\r\n\r\n'.format(boundary, name, value[0]).encode() + value[1] + b"\r\n")
        else:
            parts.append('--{}\r\nContent-Disposition: form-data; name="{}"\r\n\r\n{}\r\n'.format(boundary, name, value).encode())
    return b"".join(parts) + "--{}--\r\n".format(boundary).encode(), "multipart/form-data; boundary=" + boundary


ALICE = "home-0123456789abcdef01"
BED_OF_ALICE = b"chrA\t20000\t20002\tfromCanvas\n"


class FakeCanvas(http.server.BaseHTTPRequestHandler):
    """Genome Canvas's two APIs GREAT uses: the workspace list and workspace-scoped /data/ files."""

    workspaces = [{"id": ALICE, "name": "alice", "kind": "home"}]
    listed = 0  # requests for the workspace list
    signatures = []  # (path, X-Omics-Internal) of every request

    def log_message(self, *args):
        pass

    def do_GET(self):
        FakeCanvas.signatures.append((self.path, self.headers.get("X-Omics-Internal")))
        if self.path == "/data/moved":
            self.send_response(302)
            self.send_header("Location", "/data/{}/root1/peaks/a.bed".format(ALICE))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/api/workspaces":
            FakeCanvas.listed += 1
            body = json.dumps({"workspaces": FakeCanvas.workspaces}).encode()
        elif self.path == "/data/{}/root1/peaks/a.bed".format(ALICE):
            body = BED_OF_ALICE
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class InterfaceTests(unittest.TestCase):
    """GREAT's server over HTTP: its page and API, and GREAT's .php interfaces as rGREAT and scripts call them."""

    def setUp(self):
        FakeCanvas.workspaces, FakeCanvas.listed = [{"id": ALICE, "name": "alice", "kind": "home"}], 0
        FakeCanvas.signatures = []
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.canvas_httpd =http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCanvas)
        threading.Thread(target=self.canvas_httpd.serve_forever, daemon=True).start()
        self.service = great_service.GreatService(write_versions(root / "data"), root / "state", admins=["alice"])
        canvas = server.Canvas("http://127.0.0.1:{}".format(self.canvas_httpd.server_address[1]), "/genome-canvas/")
        self.httpd = server.GreatServer(("127.0.0.1", 0), self.service, canvas)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.canvas_httpd.shutdown()
        self.canvas_httpd.server_close()
        self.service.pool.stop()
        self.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=60)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, response.getheader("Content-Type", ""), data.decode("utf-8", errors="replace")

    def test_rgreat_calls(self):
        bed = gzip.compress(b"chrA\t5000\t5010\t/chrA:5000-5010\nchrA\t20000\t20002\t/chrA:20000-20002\n")
        body, content_type = multipart({"species": "hg38", "rule": "basalPlusExt", "span": "1000", "upstream": "5",
                                        "downstream": "1", "includeCuratedRegDoms": "1", "fgChoice": "file",
                                        "fgFile": ("file1.gz", bed), "bgChoice": "wholeGenome"})
        status, _, page = self.request("POST", "/great/public/cgi-bin/greatWeb.php", body, {"Content-Type": content_type})
        self.assertEqual(status, 200)
        job = re.search(r'var _sessionName = "(.*?)";', page).group(1)
        status, _, text = self.request("GET", "/great/public-4.0.4/cgi-bin/readJsFromFile.php?path=/scratch/great/tmp/"
                                              "results/{}.d/GOBiologicalProcess.js".format(job))
        rows = json.loads(text)
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(rows[0]), 15)
        form = "outputDir=/scratch/great/tmp/results/{}.d/&ontoName=GOBiologicalProcess&species=hg38&" \
               "ontoList=GOBiologicalProcess@1-Inf&binom=true".format(job)
        status, _, tsv = self.request("POST", "/great/public/cgi-bin/downloadAllTSV.php", form,
                                      {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertTrue(tsv.splitlines()[3].startswith("# Ontology"))
        status, _, table = self.request("GET", "/great/public/cgi-bin/downloadAssociations.php?sessionName={}&species="
                                               "hg38&foreName=file1.gz&backName=&table=region".format(job))
        self.assertIn("/chrA:20000-20002\tGENE1 (+10000), GENE2 (+9999)", table)
        status, _, table = self.request("GET", "/great/public/cgi-bin/downloadAssociations.php?termId=T:2&ontoName="
                                               "GOBiologicalProcess&sessionName={}&table=region".format(job))
        self.assertEqual([line for line in table.splitlines() if not line.startswith("#")], [])
        status, _, text = self.request("GET", "/great/public/cgi-bin/readJsFromFile.php?path=/scratch/great/tmp/"
                                              "results/20200101-000000-aaaaaaaa.d/GOBiologicalProcess.js")
        self.assertEqual((status, text), (200, ""))  # rGREAT: an expired job
        status, _, script = self.request("GET", "/great/rgreat.R")
        self.assertIn('sub("^https?://great\\\\.stanford\\\\.edu", server, urls)', script)

    def test_great_3_through_rgreat_and_the_batch_interface(self):
        bed = gzip.compress(b"chrA\t5000\t5010\t/chrA:5000-5010\n")
        fields = {"species": "hg19", "rule": "basalPlusExt", "includeCuratedRegDoms": "1", "fgChoice": "file",
                  "fgFile": ("file1.gz", bed), "bgChoice": "wholeGenome"}
        body, content_type = multipart(fields)
        status, _, page = self.request("POST", "/great/public-3.0.0/cgi-bin/greatWeb.php", body,
                                       {"Content-Type": content_type})  # rGREAT's version = "3"
        self.assertIn("GREAT 3.0.0 (Omics Canvas)", page)
        job = re.search(r'var _sessionName = "(.*?)";', page).group(1)
        status, _, text = self.request("GET", "/great/public-3.0.0/cgi-bin/readJsFromFile.php?path=/scratch/great/tmp/"
                                              "results/{}.d/GOBiologicalProcess.js".format(job))
        self.assertEqual(json.loads(text)[0][1], "v3 term one")
        status, _, page = self.request("POST", "/great/public-2.0.2/cgi-bin/greatWeb.php", body,
                                       {"Content-Type": content_type})
        self.assertIn("GREAT version 2.0.2 is not available", page)
        body, content_type = multipart({"outputType": "batch", "requestSpecies": "hg19", "version": "3",
                                        "requestFile": ("x.bed", b"chrA\t5000\t5010\n")})
        status, _, tsv = self.request("POST", "/great/public/cgi-bin/greatStart.php", body, {"Content-Type": content_type})
        self.assertTrue(tsv.startswith("# GREAT version 3.0.0"), tsv[:200])
        self.assertIn("v3 term one", tsv)
        body, content_type = multipart({"assembly": "hg19", "version": "3.0.0", "fgText": "chrA:5,001-5,010\n"})
        status, _, text = self.request("POST", "/great/api/jobs", body, {"Content-Type": content_type})
        self.assertEqual(json.loads(text)["job"]["version"], "3.0.0")
        versions = json.loads(self.request("GET", "/great/api/status")[2])["versions"]
        self.assertEqual([v["version"] for v in versions], ["4.0.4", "3.0.0"])
        self.assertEqual([o["key"] for o in versions[0]["assemblies"][0]["extraOntologies"]], ["MSigPathway"])
        body, content_type = multipart(dict(fields, species="hg38"))
        status, _, page = self.request("POST", "/great/public-extra/cgi-bin/greatWeb.php", body,
                                       {"Content-Type": content_type})  # rGREAT's base_url
        self.assertIn('value="MSigPathway"', page)
        self.assertIn("GREAT 4.0.4 (Omics Canvas)", page)

    def test_user_errors_and_the_batch_interface(self):
        body, content_type = multipart({"species": "hg38", "fgFile": ("x.bed", b"chrZ\t1\t5\n")})
        status, _, page = self.request("POST", "/great/public/cgi-bin/greatWeb.php", body, {"Content-Type": content_type})
        self.assertEqual(status, 200)
        self.assertIn("GREAT encountered a user error", page)
        self.assertIn("<blockquote><b>Error details:</b>", page)
        body, content_type = multipart({"outputType": "batch", "requestSpecies": "hg38",
                                        "requestFile": ("x.bed", b"chrA\t5000\t5010\n")})
        status, _, tsv = self.request("POST", "/great/public/cgi-bin/greatStart.php", body, {"Content-Type": content_type})
        self.assertEqual(status, 200)
        self.assertIn("# Ontology\tTerms tested", tsv)
        status, _, _ = self.request("GET", "/great/public/cgi-bin/greatStart.php?outputType=batch&requestSpecies=hg38"
                                           "&requestURL=http%3A%2F%2F127.0.0.1%3A1%2Fx.bed")
        self.assertEqual(status, 400)  # private addresses are never fetched

    def test_page_and_its_address(self):
        status, content_type, page = self.request("GET", "/great/", headers={"Host": "lab:8892"})
        self.assertIn('<meta name="genome-canvas-base" content="/genome-canvas/">', page)
        self.assertIn('href="base.css?v=', page)
        for asset, kind in (("base.css", "text/css"), ("great.mjs", "text/javascript"), ("favicon.svg", "image/svg+xml"),
                            ("fonts/manrope-latin-wght-normal.woff2", "font/woff2")):
            status, content_type, _ = self.request("GET", "/great/" + asset)
            self.assertEqual((status, content_type.split(";")[0]), (200, kind), asset)
        status, _, script = self.request("GET", "/great/rgreat.R", headers={"Host": "lab:8892"})
        self.assertIn('server <- "http://lab:8892/great"', script)
        status, _, text = self.request("GET", "/great/api/status", headers={"Host": "lab:8892"})
        self.assertEqual(json.loads(text)["greatBase"], "http://lab:8892/great")
        self.assertEqual(self.request("GET", "/great/api/health")[0], 200)

    def test_page_api(self):
        status, _, text = self.request("GET", "/great/api/status")
        status_payload = json.loads(text)
        self.assertEqual([a["name"] for a in status_payload["assemblies"]], ["hg38"])
        self.assertFalse(status_payload["admin"])
        body, content_type = multipart({"assembly": "hg38", "fgText": "chrA:5,001-5,010\n", "fgName": "pasted"})
        status, _, text = self.request("POST", "/great/api/jobs", body, {"Content-Type": content_type})
        job = json.loads(text)["job"]
        self.assertEqual((job["name"], job["summary"]["regions"]), ("pasted", 1))
        self.assertNotIn("client", job)
        status, _, text = self.request("GET", "/great/api/jobs/{}/term?ontology=GOBiologicalProcess&term=T:1".format(job["id"]))
        self.assertEqual(json.loads(text)["byGene"][0]["gene"], "GENE1")
        status, _, _ = self.request("GET", "/great/api/settings")
        self.assertEqual(status, 403)
        status, _, _ = self.request("POST", "/great/api/jobs", body, {"Content-Type": content_type, "Origin": "http://evil"})
        self.assertEqual(status, 403)

    def test_workspaces_and_files_come_from_genome_canvas(self):
        alice = {"X-Vizhub-Workspace": ALICE, "Host": "lab:8892"}
        status, _, text = self.request("GET", "/great/api/status", headers=alice)
        payload = json.loads(text)
        self.assertEqual((payload["workspace"]["name"], payload["admin"]), ("alice", True))
        self.assertEqual(self.request("GET", "/great/api/settings", headers=alice)[0], 200)
        self.assertFalse(json.loads(self.request("GET", "/great/api/status", headers={"X-Vizhub-Workspace": "home-ffffffffffffffffff"})[2])["admin"])
        body, content_type = multipart({"assembly": "hg38", "fgTrack": "http://lab:8892/genome-canvas/data/{}/root1/peaks/a.bed".format(ALICE)})
        status, _, text = self.request("POST", "/great/api/jobs", body, dict(alice, **{"Content-Type": content_type}))
        job = json.loads(text)["job"]
        self.assertEqual((job["name"], job["owner"], job["summary"]["regions"]), ("a.bed", ALICE, 1))
        body, content_type = multipart({"assembly": "hg38", "fgRoot": "root1", "fgPath": "peaks/a.bed"})
        status, _, text = self.request("POST", "/great/api/jobs", body, dict(alice, **{"Content-Type": content_type}))
        self.assertEqual(json.loads(text)["job"]["summary"]["regions"], 1)
        status, _, text = self.request("POST", "/great/api/jobs", body, {"Content-Type": content_type})
        self.assertEqual(status, 403)  # server files need a workspace
        listed = json.loads(self.request("GET", "/great/api/jobs", headers=alice)[2])["jobs"]
        self.assertEqual(len(listed), 2)
        status, _, text = self.request("GET", "/great/api/admin/jobs", headers=alice)
        self.assertEqual({r["ownerName"] for r in json.loads(text)["jobs"]}, {"alice"})

    def test_a_new_workspace_is_found_before_the_cache_expires(self):
        self.request("GET", "/great/api/status", headers={"X-Vizhub-Workspace": ALICE})  # the list is read and kept
        bob = "manual-0123456789abcdef02"
        FakeCanvas.workspaces = FakeCanvas.workspaces + [{"id": bob, "name": "bob", "kind": "manual"}]
        payload = json.loads(self.request("GET", "/great/api/status", headers={"X-Vizhub-Workspace": bob})[2])
        self.assertEqual(payload["workspace"]["name"], "bob")
        listed = FakeCanvas.listed
        for _ in range(4):  # an unknown id reads the list again at most every few seconds
            self.request("GET", "/great/api/status", headers={"X-Vizhub-Workspace": "home-ffffffffffffffffff"})
        self.assertLessEqual(FakeCanvas.listed - listed, 1)

    def test_bad_inputs_are_reported_not_dropped(self):
        for name, data in (("noend.csv", b"chrom,start,name\nchrA,100,a\n"),
                           ("x.bed.gz", gzip.compress(b"chrA\t1\t2\n" * 100)[:-12]),
                           ("x.zip", b"PK\x03\x04" + b"garbage" * 10)):
            body, content_type = multipart({"assembly": "hg38", "fgFile": (name, data)})
            status, _, text = self.request("POST", "/great/api/jobs", body, {"Content-Type": content_type})
            self.assertEqual(status, 400, name)
            self.assertTrue(json.loads(text)["error"])
            body, content_type = multipart({"species": "hg38", "fgFile": (name, data)})
            status, _, page = self.request("POST", "/great/public/cgi-bin/greatWeb.php", body, {"Content-Type": content_type})
            self.assertEqual(status, 200, name)
            self.assertIn("<b>Error details:</b>", page)

    def test_unexpected_errors_answer_with_json(self):
        def broken(owner, limit=50):
            raise TypeError("a bug")
        self.service.jobs_of = broken
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            status, content_type, text = self.request("GET", "/great/api/jobs")
        self.assertEqual((status, content_type.split(";")[0]), (500, "application/json"))
        self.assertIn("internal error", json.loads(text)["error"])
        self.assertIn("TypeError: a bug", log.getvalue())

    def test_exports_follow_the_annotation_count_range(self):
        body, content_type = multipart({"assembly": "hg38", "fgText": "chrA\t5000\t5010\nchrA\t70000\t70010\n"})
        job = json.loads(self.request("POST", "/great/api/jobs", body, {"Content-Type": content_type})[2])["job"]
        export = "/great/api/jobs/{}/export.tsv".format(job["id"])
        footer = lambda text: [line for line in text.splitlines() if line.startswith("# GO Biological Process")]
        terms = lambda text: [line.split("\t")[1] for line in text.splitlines() if not line.startswith("#")]
        text = self.request("GET", export)[2]  # every ontology, GREAT's default range
        self.assertEqual((footer(text), terms(text)), (["# GO Biological Process\t3\t1\tInf"], ["T:1", "T:2", "G1", "G3"]))
        text = self.request("GET", export + "?ontology=GOBiologicalProcess&minCount=2")[2]
        self.assertEqual((footer(text), terms(text)), (["# GO Biological Process\t1\t2\tInf"], ["T:1"]))
        text = self.request("GET", export + "?maxCount=1")[2]
        self.assertEqual((footer(text), terms(text)), (["# GO Biological Process\t2\t1\t1"], ["T:2", "G1", "G3"]))
        self.assertIn("# Ensembl Genes\t4\t1\t1", text)
        self.assertEqual(self.request("GET", export + "?maxCount=many")[0], 400)

    def test_unfinished_jobs(self):
        folder = self.service.jobs_dir / "20260101-000000-abcdef12"  # left "running" by a stopped server
        folder.mkdir(parents=True)
        (folder / "job.json").write_text(json.dumps({"id": folder.name, "status": "running", "created": 1,
                                                     "assembly": "hg38", "params": great.normalized_params({})}))
        status, _, text = self.request("GET", "/great/api/jobs/{}/export.tsv".format(folder.name))
        self.assertEqual(status, 404)
        self.assertIn("has not finished", json.loads(text)["error"])
        form = "outputDir=/scratch/great/tmp/results/{}.d/&ontoName=GOBiologicalProcess".format(folder.name)
        status, _, text = self.request("POST", "/great/public/cgi-bin/downloadAllTSV.php", form,
                                       {"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 200)
        self.assertIn("unable to locate a session", text)

    def raw(self, data, timeout=5):
        """(what the server sent on one connection for `data`, whether it closed the connection)."""
        with socket.create_connection(("127.0.0.1", self.httpd.server_address[1]), timeout=timeout) as sock:
            sock.sendall(data)
            received = b""
            while True:
                try:
                    chunk = sock.recv(65536)
                except socket.timeout:
                    return received, False
                if not chunk:
                    return received, True
                received += chunk

    def test_an_unread_body_is_never_taken_for_another_request(self):
        smuggled = b"GET /great/api/health?second HTTP/1.1\r\nHost: x\r\n\r\n"
        for method, path in (("GET", "/great/api/health"), ("HEAD", "/great/api/health"),
                             ("DELETE", "/great/api/health"), ("POST", "/great/api/nothing"), ("OPTIONS", "/great/")):
            head = "{} {} HTTP/1.1\r\nHost: x\r\nContent-Length: {}\r\n\r\n".format(method, path, len(smuggled))
            received, closed = self.raw(head.encode() + smuggled)
            self.assertTrue(closed, method)
            self.assertEqual(received.count(b"HTTP/1.1 "), 1, (method, received))
        chunked = b"GET /great/api/health HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n0\r\n\r\n" + smuggled
        received, closed = self.raw(chunked)
        self.assertTrue(closed)
        self.assertEqual(received.count(b"HTTP/1.1 "), 1)
        # requests without a body, or whose body was read, keep the connection
        received, closed = self.raw(b"GET /great/api/health HTTP/1.1\r\nHost: x\r\n\r\n" * 2, timeout=1)
        self.assertEqual((received.count(b"HTTP/1.1 200"), closed), (2, False))
        form = b"path=/scratch/great/tmp/results/20200101-000000-aaaaaaaa.d/GOBiologicalProcess.js"
        post = "POST /great/public/cgi-bin/readJsFromFile.php HTTP/1.1\r\nHost: x\r\nContent-Type: " \
               "application/x-www-form-urlencoded\r\nContent-Length: {}\r\n\r\n".format(len(form)).encode() + form
        received, closed = self.raw(post + b"GET /great/api/health HTTP/1.1\r\nHost: x\r\n\r\n", timeout=1)
        self.assertEqual((received.count(b"HTTP/1.1 200"), closed), (2, False))

    def test_url_fetches_check_the_connected_address(self):
        target = "127.0.0.1:{}".format(self.canvas_httpd.server_address[1])
        for scheme in ("http", "https"):
            with self.assertRaises(ValueError):
                server.PUBLIC_OPENER.open("{}://{}/api/workspaces".format(scheme, target), timeout=5)
        listed = FakeCanvas.listed
        original = server.validate_public_url
        server.validate_public_url = lambda url: url  # as if the name had resolved to a public address when checked
        try:
            status, _, text = self.request("GET", "/great/public/cgi-bin/greatStart.php?outputType=batch&requestSpecies="
                                                  "hg38&requestURL=" + quote("http://{}/api/workspaces".format(target), safe=""))
        finally:
            server.validate_public_url = original
        self.assertEqual(status, 400)
        self.assertIn("private or local", text)
        self.assertEqual(FakeCanvas.listed, listed)  # nothing was sent there



AUTH = Path(__file__).resolve().parents[2] / "auth" / "sessions.py"
# the texts name this server: not the machine the tests run on
os.environ["VIZHUB_SERVER_LABEL"] = "THOR"
CANVAS = Path(__file__).resolve().parents[2] / "genome-canvas" / "server.py"


@contextlib.contextmanager
def genome_canvas(root):
    """A real Genome Canvas in a process of its own, with the sign-in of <root>/auth-state: its address."""
    ready = Path(root) / "canvas.json"
    (Path(root) / "tracks").mkdir()
    process = subprocess.Popen(
        [sys.executable, "-B", str(CANVAS), "--host", "127.0.0.1", "--port", "0", "--ready-file", str(ready)],
        env=dict(os.environ, OMICS_CANVAS_AUTH=str(Path(root) / "auth-state"), GENOME_CANVAS_LOCAL_MODE="",
                 GENOME_CANVAS_STATE_DIR=str(Path(root) / "canvas-state"), GENOME_DATA_ROOTS=str(Path(root) / "tracks")),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        while not ready.exists():
            if process.poll() is not None or time.time() > deadline:
                raise RuntimeError("Genome Canvas did not start")
            time.sleep(0.05)
        yield "http://127.0.0.1:{}".format(json.loads(ready.read_text())["port"])
    finally:
        process.kill()
        process.wait()


@unittest.skipUnless(AUTH.is_file(), "needs ../auth (the Omics Canvas repository)")
class SignInTests(InterfaceTests):
    """With Omics Canvas sign-in on: the page and its API need a session; GREAT's interfaces stay open, without files."""

    def setUp(self):
        super().setUp()
        import importlib.util
        spec = importlib.util.spec_from_file_location("omics_canvas_sessions", str(AUTH))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        gate = self.module.Gate(Path(self.temporary.name) / "auth", "great")
        gate.store.update_settings({"admins": ["alice"]})
        self.httpd.sign_in = (gate, self.module)
        self.httpd.canvas.gate = gate
        self.alice = {"Cookie": "{}={}".format(self.module.COOKIE, gate.store.create_session("alice", "account", True)),
                      "X-Forwarded-For": "10.0.0.8"}
        password_id = gate.store.add_password("visitor", "a long access password")
        self.guest = {"Cookie": "{}={}".format(self.module.COOKIE, gate.store.create_session(
            "guest: visitor", "password", True, password_id=password_id)), "X-Forwarded-For": "10.0.0.8"}

    def request(self, method, path, body=None, headers=None):
        headers = dict(headers or {})
        headers.setdefault("X-Forwarded-For", "10.0.0.8")  # through the gateway
        if "Cookie" not in headers and not COMPAT_OR_OPEN.search(path):
            headers.update(self.alice)
        return super().request(method, path, body, headers)

    # rGREAT's calls and the batch interface run again here, without a session; the page tests are the ones above
    test_page_api = test_page_and_its_address = test_workspaces_and_files_come_from_genome_canvas = None

    def test_page_and_api_need_a_session(self):
        no_session = {"X-Forwarded-For": "10.0.0.8", "Cookie": "x=1"}
        status, _, _ = super().request("GET", "/great/api/status", headers=no_session)
        self.assertEqual(status, 401)
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=10)
        connection.request("GET", "/great/?genome=hg38", headers=dict(no_session, Accept="text/html"))
        response = connection.getresponse()
        self.assertEqual((response.status, response.getheader("Location")), (302, "/auth/login?next=%2Fgreat%2F%3Fgenome%3Dhg38"))
        connection.close()
        self.assertEqual(super().request("GET", "/great/rgreat.R", headers=no_session)[0], 200)
        self.assertEqual(super().request("GET", "/great/api/health", headers=no_session)[0], 200)
        status, _, text = super().request("GET", "/great/api/status", headers=self.alice)
        self.assertEqual((json.loads(text)["admin"], json.loads(text)["user"]["user"]), (True, "alice"))
        self.assertFalse(json.loads(super().request("GET", "/great/api/status", headers=self.guest)[2])["admin"])
        self.assertEqual(super().request("GET", "/great/api/settings", headers=self.guest)[0], 403)

    def test_calls_from_this_machine_need_a_signature(self):
        ws = {"X-Vizhub-Workspace": ALICE}
        direct = lambda method, path, headers: InterfaceTests.request(self, method, path, headers=dict(ws, **headers))[0]
        body, content_type = multipart({"assembly": "hg38", "fgText": "chrA\t100\t200\n"})
        job = json.loads(self.request("POST", "/great/api/jobs", body, dict(ws, **{"Content-Type": content_type}))[2])["job"]["id"]
        name = self.module.INTERNAL_HEADER
        signed = self.httpd.sign_in[0].internal_headers("great")
        with mock.patch.dict(os.environ, {"OMICS_CANVAS_AUTH": str(Path(self.temporary.name) / "auth")}):
            self.assertEqual(server.load_sign_in()[0].service, "great")  # as server.py names itself
        for headers in ({}, {name: "garbage"}, {name: signed[name][:-1]}, {name: "\xe9" * 75}, {name: "1" * 60000},
                        self.httpd.sign_in[0].internal_headers("genome-canvas"),  # what GREAT sends there
                        dict(signed, **{"X-Forwarded-For": "10.0.0.8"})):
            for method, path in (("GET", "/great/api/status"), ("GET", "/great/api/jobs"), ("POST", "/great/api/jobs"),
                                 ("DELETE", "/great/api/jobs/" + job)):
                with self.subTest(method=method, path=path, headers=str(headers)[:80]):
                    self.assertEqual(direct(method, path, headers), 401)
        self.assertTrue((self.httpd.great.jobs_dir / job).exists())
        self.assertEqual(direct("GET", "/great/api/health", {}), 200)
        self.assertEqual(direct("GET", "/great/api/status", signed), 200)
        self.assertEqual(direct("DELETE", "/great/api/jobs/" + job, signed), 200)

    def test_workspaces_and_files_of_a_genome_canvas_that_asks_for_sign_in(self):
        root = Path(self.temporary.name)
        gate = self.module.Gate(root / "auth-state", "great")
        with genome_canvas(root) as address:
            (root / "tracks" / "a.bed").write_bytes(BED_OF_ALICE)
            cookie = "{}={}".format(self.module.COOKIE, gate.store.create_session("alice", "account", True))
            urllib.request.urlopen(urllib.request.Request(address + "/api/workspaces", data=b'{"name": "Lab"}', headers={
                "Cookie": cookie, "Content-Type": "application/json"}), timeout=10).close()
            unsigned = server.Canvas(address, "/genome-canvas/")
            self.assertEqual(unsigned.workspaces(), [])
            canvas = server.Canvas(address, "/genome-canvas/", gate)
            lab = next(w for w in canvas.workspaces() if w["name"] == "Lab")
            self.assertEqual((lab["kind"], lab["creator"]), ("manual", "alice"))
            data = "/data/{}/{}/a.bed".format(lab["id"], hashlib.sha256(str((root / "tracks").resolve()).encode()).hexdigest()[:12])
            self.assertEqual(canvas.fetch(data, 1000), BED_OF_ALICE)
            with self.assertRaisesRegex(great.InputError, "HTTP 401"):
                unsigned.fetch(data, 1000)

    def test_the_signature_goes_to_genome_canvas_only(self):
        canvas, key = self.httpd.canvas, self.httpd.sign_in[0].key
        canvas.workspaces(max_age=0)
        self.assertEqual(canvas.fetch("/data/moved", 1000), BED_OF_ALICE)
        self.assertEqual([path for path, _ in FakeCanvas.signatures],
                         ["/api/workspaces", "/data/moved", "/data/{}/root1/peaks/a.bed".format(ALICE)])
        self.assertEqual([bool(value) and key.signed(value, "genome-canvas") for _, value in FakeCanvas.signatures], [True, True, False])
        self.assertIsNone(FakeCanvas.signatures[2][1])  # not sent on to where it redirects
        # an address someone gives, even this one: let through here only to see what would be sent
        FakeCanvas.signatures = []
        address = "http://{}:{}/data/{}/root1/peaks/a.bed".format(*self.canvas_httpd.server_address[:2], ALICE)
        with mock.patch.object(server, "validate_public_url", lambda url: url), \
                mock.patch.object(server, "check_public_address", lambda address: None):
            body, content_type = multipart({"assembly": "hg38", "fgURL": address})
            status, _, text = self.request("POST", "/great/api/jobs", body, {"Content-Type": content_type})
        self.assertEqual(status, 200, text)
        self.assertEqual([value for path, value in FakeCanvas.signatures if path.startswith("/data/")], [None])
        canvas.gate = None  # no sign-in: as before
        canvas.workspaces(max_age=0)
        self.assertEqual(FakeCanvas.signatures[-1], ("/api/workspaces", None))

    def test_who_may_delete_an_analysis(self):
        gate = self.httpd.sign_in[0]
        carol = {"Cookie": "{}={}".format(self.module.COOKIE, gate.store.create_session("carol", "account", True))}

        def delete(who, maker=None, workspace=ALICE):
            body, content_type = multipart({"assembly": "hg38", "fgText": "chrA\t100\t200\n", "account": "dave", "owner": "dave"})
            status, _, text = self.request("POST", "/great/api/jobs", body, dict(maker or self.guest, **{
                "Content-Type": content_type, "X-Vizhub-Workspace": workspace}))
            self.assertEqual(status, 200, text)
            job = json.loads(text)["job"]
            self.assertNotIn("account", job)
            job = job["id"]
            headers = dict(who, **{"X-Vizhub-Workspace": workspace})
            listed = json.loads(InterfaceTests.request(self, "GET", "/great/api/jobs", headers=headers)[2])["jobs"]
            listed = next(item for item in listed if item["id"] == job)
            self.assertNotIn("account", listed)
            status, _, text = InterfaceTests.request(self, "DELETE", "/great/api/jobs/" + job, headers=headers)
            self.assertEqual(listed["mayDelete"], status == 200)
            return status, json.loads(text), (self.httpd.great.jobs_dir / job).exists()

        status, answer, kept = delete(self.guest)
        self.assertEqual((status, answer["error"], kept), (403, "Sign in with your THOR account to delete an analysis", True))
        self.httpd.great.update_settings({"minIntervalSeconds": 0, "maxJobsPerHour": 0})
        with mock.patch.dict(os.environ, {"VIZHUB_SERVER_LABEL": "BORDEAUX"}):
            self.assertEqual(delete(self.guest)[1]["error"], "Sign in with your BORDEAUX account to delete an analysis")
        gateway = {"X-Forwarded-For": "10.0.0.8"}
        carol.update(gateway)
        bob = dict(gateway, Cookie="{}={}".format(self.module.COOKIE, gate.store.create_session("bob", "account", True)))
        gate.store.update_settings({"admins": ["root"]})
        gate.cache.clear()
        admin = dict(gateway, Cookie="{}={}".format(self.module.COOKIE, gate.store.create_session("root", "account", True)))
        lab, old = "manual-" + "a" * 18, "manual-" + "b" * 18
        FakeCanvas.workspaces = FakeCanvas.workspaces + [{"id": lab, "name": "Lab", "kind": "manual", "creator": "alice"},
                                                         {"id": old, "name": "Old", "kind": "manual", "creator": None}]
        self.httpd.canvas.cache = (0, [])
        internal = gate.internal_headers("great")  # another backend on this machine, not the gateway
        lab_words = "the creator of workspace Lab or an administrator"
        for maker, workspace, own, words in (  # run by (None: the access password), in, whose it is, who a refusal names
                (bob, ALICE, "alice bob", "bob, alice or an administrator"), (None, ALICE, "alice", "alice or an administrator"),
                (bob, lab, "alice bob", "bob, " + lab_words), (None, lab, "alice", lab_words),
                (bob, old, "bob", "bob or an administrator"), (None, old, "", "an administrator")):
            for name, who in (("guest", self.guest), ("alice", self.alice), ("bob", bob), ("carol", carol), ("admin", admin), ("internal", internal)):
                with self.subTest(workspace=workspace, words=words, who=name):
                    may = name in own.split() + ["admin", "internal"]
                    status, answer, kept = delete(who, maker, workspace)
                    self.assertEqual((status, kept), (200, False) if may else (403, True))
                    if not may and name != "guest":
                        self.assertEqual(answer["error"], "Only {} can delete this analysis".format(words))
        self.httpd.sign_in = (None, None)  # no sign-in configured
        self.assertEqual(delete({"X-Forwarded-For": "10.0.0.8"})[0], 200)

    def test_open_interfaces_never_read_server_files(self):
        no_session = {"X-Forwarded-For": "10.0.0.8"}
        body, content_type = multipart({"outputType": "batch", "requestSpecies": "hg38",
                                        "requestTrack": "http://lab:8892/genome-canvas/data/{}/root1/peaks/a.bed".format(ALICE)})
        status, _, text = super().request("POST", "/great/public/cgi-bin/greatStart.php", body,
                                          dict(no_session, **{"Content-Type": content_type, "X-Vizhub-Workspace": ALICE, "Host": "lab:8892"}))
        self.assertEqual(status, 400)
        self.assertIn("not this server's files", text)
        status, _, text = super().request("GET", "/great/public/cgi-bin/greatStart.php?outputType=batch&requestSpecies=hg38"
                                                 "&requestURL=http%3A%2F%2Flab%3A8892%2Fgenome-canvas%2Fdata%2Fx.bed",
                                          headers=dict(no_session, Host="lab:8892"))
        self.assertEqual(status, 400)
        self.assertIn("not this server's files", text)


COMPAT_OR_OPEN = re.compile(r"^/great/(public[^/]*/cgi-bin/|rgreat\.R|api/health)")


if __name__ == "__main__":
    unittest.main()
