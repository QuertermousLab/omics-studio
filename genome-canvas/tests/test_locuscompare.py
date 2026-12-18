"""LocusCompare (locuscompare.py) on small tabix files written here: matching, the lead SNP, genes, study LD."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import locuscompare  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import fetch_gtex_eqtl  # noqa: E402

try:
    import pyarrow as pa
    import pyarrow.parquet as pq
except ImportError:
    pa = None

HAVE_TABIX = bool(shutil.which("tabix") and shutil.which("bgzip"))


def write_tabix(path, header, rows, seq, pos):
    rows = sorted(rows, key=lambda r: r[pos - 1])  # tabix needs position order
    text = "\t".join(header) + "\n" + "".join("\t".join(map(str, r)) + "\n" for r in rows)
    plain = path.with_suffix("")
    plain.write_text(text)
    subprocess.run(["bgzip", "-f", str(plain)], check=True)
    subprocess.run(["tabix", "-f", "-S", "1", "-s", str(seq), "-b", str(pos), "-e", str(pos), str(path)], check=True)


@unittest.skipUnless(HAVE_TABIX, "needs tabix and bgzip")
class LocusCompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        # GWAS: no rsid for one variant, its own LD to a signal, two ancestry groups
        self.gwas = root / "study.hg38.gwas.gz"
        header = ["chromosome", "position", "rsid", "pvalue", "ref", "alt", "beta", "GROUP", "SIGNAL", "R2"]
        rows = [
            ("chr6", 1000, "rs1", 1e-10, "A", "G", 0.1, "EUR", "6:1000:A:G", 1),
            ("chr6", 2000, ".", 1e-6, "C", "T", 0.05, "EUR", "6:1000:A:G", 0.7),
            ("chr6", 3000, "rs3", 0.2, "G", "A", -0.01, "EUR", "6:1000:A:G", 0.1),
            ("chr6", 4000, "rs4", 1e-3, "T", "C", 0.02, "EUR", "6:1000:A:G", 0.3),
            ("chr6", 1000, "rs1", 1e-4, "A", "G", 0.1, "EAS", "6:1000:A:G", 1),
        ]
        write_tabix(self.gwas, header, rows, 1, 2)
        # eQTL: catalogue columns; GENE1 colocalizes, GENE2 does not; variant 2000 on the other strand
        eqtl_dir = root / "eqtl"
        eqtl_dir.mkdir()
        cols = ["gene_id", "chromosome", "position", "ref", "alt", "pvalue", "beta", "se", "rsid"]
        erows = [
            ("ENSG1", 6, 1000, "A", "G", 1e-8, 0.5, 0.1, "rs1"),
            ("ENSG2", 6, 1000, "A", "G", 0.5, 0.0, 0.1, "rs1"),
            ("ENSG1", 6, 2000, "G", "A", 1e-5, 0.3, 0.1, "rs2"),
            ("ENSG2", 6, 2000, "G", "A", 0.6, 0.0, 0.1, "rs2"),
            ("ENSG1", 6, 3000, "G", "A", 0.3, 0.1, 0.1, "rs3"),
            ("ENSG2", 6, 3000, "G", "A", 1e-9, 0.9, 0.1, "rs3"),
            ("ENSG1", 6, 5000, "A", "C", 0.01, 0.1, 0.1, "rs5"),
        ]
        write_tabix(eqtl_dir / "Artery_Coronary.tsv.gz", cols, erows, 2, 3)
        (eqtl_dir / "manifest.json").write_text(json.dumps({"tissues": [{"key": "Artery_Coronary", "label": "Artery - Coronary",
                                                                       "file": "Artery_Coronary.tsv.gz"}]}))
        genes = root / "genes.tsv"
        genes.write_text("gene_id\tsymbol\tchrom\tstart\tend\tstrand\ttype\nENSG1\tGENE1\tchr6\t500\t2500\t+\tprotein_coding\n"
                         "ENSG2\tGENE2\tchr6\t2600\t4500\t-\tprotein_coding\n")
        settings = {"locusCompare": {"genes": str(genes), "eqtl": [{"id": "test", "label": "Test eQTL", "dir": str(eqtl_dir)}]}}
        self.lc = locuscompare.LocusCompare(settings, root, root / "state")

    def tearDown(self):
        self.tmp.cleanup()

    def test_catalog_lists_the_tissue_and_no_ld_panel(self):
        catalog = self.lc.catalog()
        self.assertTrue(catalog["available"])
        self.assertEqual(catalog["sources"][0]["tissues"][0]["key"], "Artery_Coronary")
        self.assertFalse(catalog["ld"]["available"])

    def test_matches_alleles_on_either_strand_and_picks_the_colocalizing_gene(self):
        result = self.lc.compare(self.gwas, "Study", "chr6", 1, 10000, population="study")
        self.assertEqual(result["eqtl"]["symbol"], "GENE1")  # the shared signal, not GENE2's stronger lone eQTL
        self.assertEqual(result["gwas"]["subset"], "EUR")    # EUR rows by default, EAS left out
        self.assertEqual(result["gwas"]["subsets"], ["EUR", "EAS"])
        by_pos = {s["pos"]: s for s in result["snps"]}
        self.assertEqual(sorted(by_pos), [1000, 2000, 3000])  # 4000 has no eQTL, 5000 no GWAS
        self.assertEqual(by_pos[2000]["rsid"], "rs2")  # C/T in the GWAS = G/A in GTEx; rsid from the eQTL side
        self.assertEqual(result["lead"], "rs1")  # smallest p1 + p2
        self.assertEqual([g["symbol"] for g in result["egenes"]], ["GENE2", "GENE1"])  # by best eQTL p
        self.assertEqual({g["symbol"] for g in result["genes"]}, {"GENE1", "GENE2"})

    def test_study_ld_and_a_chosen_lead(self):
        result = self.lc.compare(self.gwas, "Study", "chr6", 1, 10000, population="study", gene="GENE1")
        self.assertTrue(result["ld"]["available"])
        self.assertEqual({s["pos"]: s["r2"] for s in result["snps"]}, {1000: 1.0, 2000: 0.7, 3000: 0.1})
        chosen = self.lc.compare(self.gwas, "Study", "chr6", 1, 10000, population="EUR", gene="GENE1", lead="rs3")
        self.assertEqual(chosen["lead"], "rs3")
        self.assertFalse(chosen["ld"]["available"])  # no 1000 Genomes panel configured here
        other = self.lc.compare(self.gwas, "Study", "chr6", 1, 10000, population="study", subset="EAS", gene="GENE1")
        self.assertEqual(len(other["snps"]), 1)

    def test_problems_are_reported(self):
        with self.assertRaises(locuscompare.Problem):
            self.lc.compare(self.gwas, "Study", "chr6", 1, 5_000_000)
        with self.assertRaises(locuscompare.Problem):
            self.lc.compare(self.gwas, "Study", "chr6", 1, 10000, gene="NOPE")
        with self.assertRaises(locuscompare.Problem):
            self.lc.compare(self.gwas, "Study", "chr6", 1, 10000, lead="rs999")
        with self.assertRaises(locuscompare.Problem):
            self.lc.compare(self.gwas, "Study", "chr7", 1, 10000)

    def test_allele_keys(self):
        self.assertEqual(locuscompare.allele_keys("A", "G"), locuscompare.allele_keys("G", "A"))
        self.assertIn(locuscompare.allele_keys("C", "T")[0], locuscompare.allele_keys("G", "A"))
        self.assertEqual(locuscompare.allele_keys("", "A"), ())

    def test_gtex_tissues_offered(self):
        root = Path(self.tmp.name) / "gtex"
        root.mkdir()
        for qtd in ("QTD000136", "QTD000266"):  # artery_coronary, liver
            (root / "{}.all.tsv.gz".format(qtd)).write_bytes(b"")
            (root / "{}.all.tsv.gz.tbi".format(qtd)).write_bytes(b"")
        source = {"id": "v8", "dir": root, "catalogue": "gtex_v8", "tissues": ["artery_coronary", "artery_aorta"]}
        self.assertEqual([t["key"] for t in self.lc.tissues(source)], ["artery_coronary"])  # aorta: neither local nor remote
        source["remote"] = True
        self.assertEqual([(t["key"], t["local"]) for t in self.lc.tissues(source)],
                         [("artery_aorta", False), ("artery_coronary", True)])
        source["offerDownloaded"] = True  # liver is downloaded: offered too, never remote tissues outside the list
        self.assertEqual([t["key"] for t in self.lc.tissues(source)], ["artery_aorta", "artery_coronary", "liver"])

    def test_underflowed_p_values_use_the_files_own_log_p(self):
        # p-values below a double's range read as 0: the -log10 p column when the file has one, else the p text
        gwas = Path(self.tmp.name) / "tiny.hg38.gwas.gz"
        header = ["chromosome", "position", "rsid", "pvalue", "neg_log_pvalue", "ref", "alt"]
        write_tabix(gwas, header, [("chr6", 1000, "rs1", "1.89e-569", "568.72", "A", "G"),
                                   ("chr6", 2000, "rs2", "1e-6", "6", "C", "T"),
                                   ("chr6", 3000, "rs3", "0", "341.5", "G", "A")], 1, 2)
        rows, _ = self.lc.gwas_rows(gwas, "chr6", 1, 10000)
        self.assertEqual([round(r["logp"], 2) for r in rows], [568.72, 6.0, 341.5])
        self.assertEqual(rows[0]["p"], 0.0)  # p1 stays what the file's p reads as
        result = self.lc.compare(gwas, "Tiny", "chr6", 1, 10000, population="study", gene="GENE1")
        self.assertEqual({s["pos"]: s["logp1"] for s in result["snps"]}, {1000: 568.72, 2000: 6.0, 3000: 341.5})
        self.assertEqual(result["lead"], "rs1")  # the largest -log10 p sum
        self.assertAlmostEqual(locuscompare.neg_log10(0.0, None, "1.89e-569"), 568.7235, places=3)
        self.assertEqual(locuscompare.neg_log10(0.0, None, "0"), 320.0)  # nothing better known
        self.assertEqual(locuscompare.neg_log10(0.0, None, "NA"), 320.0)

    def test_chromosome_lists_follow_the_file(self):
        tabix = locuscompare.Tabix()
        target = Path(self.tmp.name) / "later.tsv.gz"
        self.assertEqual(tabix.query(target, "6", 1, 5000), [])  # not there yet: not remembered
        header = ["gene_id", "chromosome", "position", "ref", "alt", "pvalue"]
        write_tabix(target, header, [("ENSG1", 6, 1000, "A", "G", 1e-8)], 2, 3)
        self.assertEqual(len(tabix.query(target, "6", 1, 5000)), 1)
        # exported again with another chromosome
        write_tabix(target, header, [("ENSG1", 7, 1000, "A", "G", 1e-8)], 2, 3)
        stamp = target.stat().st_mtime + 5
        os.utime(str(target), (stamp, stamp))
        self.assertEqual(len(tabix.query(target, "7", 1, 5000)), 1)
        self.assertEqual(tabix.query(target, "6", 1, 5000), [])

    def test_gtex_tissue_table(self):
        keys = [t[1] for t in locuscompare.GTEX_V8]
        self.assertEqual(len(keys), 49)
        self.assertIn("artery_coronary", keys)

    def test_gwas_beta_follows_the_eqtl_alt_allele_in_compare(self):
        # the setUp study: 1000 A/G = eQTL A/G (same), 2000 C/T = eQTL G/A on the other strand (complement, same)
        result = self.lc.compare(self.gwas, "Study", "chr6", 1, 10000, population="study", gene="GENE1")
        by_pos = {s["pos"]: s for s in result["snps"]}
        self.assertEqual((by_pos[1000]["beta1"], by_pos[1000]["beta1Raw"], by_pos[1000]["beta1Align"]), (0.1, 0.1, "same"))
        self.assertEqual((by_pos[2000]["beta1"], by_pos[2000]["beta1Align"]), (0.05, "same"))
        self.assertEqual((by_pos[3000]["beta1"], by_pos[3000]["beta1Align"]), (-0.01, "same"))
        self.assertEqual({s["pos"]: s["beta2"] for s in result["snps"]}, {1000: 0.5, 2000: 0.3, 3000: 0.1})  # unchanged

    def test_alleles_from_a_variant_id_orient_the_beta(self):
        # no allele columns: chr:pos:ref:alt ids give them; a file with neither leaves the beta unaligned
        gwas = Path(self.tmp.name) / "ids.hg38.gwas.gz"
        write_tabix(gwas, ["chromosome", "position", "variant_id", "pvalue", "beta"],
                    [("chr6", 1000, "6:1000:G:A", 1e-10, 0.2),       # eQTL A/G: swapped
                     ("chr6", 2000, "chr6_2000_G_A", 1e-6, 0.4),     # eQTL G/A: same
                     ("chr6", 3000, "rs3", 1e-3, 0.3)], 1, 2)        # an rsid: no alleles
        result = self.lc.compare(gwas, "Ids", "chr6", 1, 10000, population="study", gene="GENE1")
        by_pos = {s["pos"]: s for s in result["snps"]}
        self.assertEqual((by_pos[1000]["beta1"], by_pos[1000]["beta1Raw"], by_pos[1000]["beta1Align"]), (-0.2, 0.2, "flipped"))
        self.assertEqual((by_pos[2000]["beta1"], by_pos[2000]["beta1Align"]), (0.4, "same"))
        self.assertEqual((by_pos[3000]["beta1"], by_pos[3000]["beta1Raw"], by_pos[3000]["beta1Align"]), (None, 0.3, "unknown"))
        self.assertEqual(by_pos[3000]["logp1"], 3.0)  # matched by rsid as before


class OrientBetaTest(unittest.TestCase):
    """The GWAS beta as the effect of the eQTL's alt allele (no files needed)."""

    def orient(self, gwas_ref, gwas_alt, eqtl_ref, eqtl_alt, beta=0.25):
        return locuscompare.orient_beta(beta, gwas_ref, gwas_alt, eqtl_ref, eqtl_alt)

    def test_same_and_swapped_alleles(self):
        self.assertEqual(self.orient("A", "G", "A", "G"), (0.25, "same"))
        self.assertEqual(self.orient("G", "A", "A", "G"), (-0.25, "flipped"))
        self.assertEqual(self.orient("g", "a", "A", "G"), (-0.25, "flipped"))  # case does not matter

    def test_the_other_strand(self):
        self.assertEqual(self.orient("T", "C", "A", "G"), (0.25, "same"))     # complement
        self.assertEqual(self.orient("C", "T", "A", "G"), (-0.25, "flipped"))  # complement, swapped

    def test_palindromic_snps_are_read_as_forward_strand(self):
        self.assertEqual(self.orient("A", "T", "A", "T"), (0.25, "ambiguous-strand"))
        self.assertEqual(self.orient("T", "A", "A", "T"), (-0.25, "ambiguous-strand"))
        self.assertEqual(self.orient("C", "G", "C", "G"), (0.25, "ambiguous-strand"))
        self.assertEqual(self.orient("G", "C", "C", "G"), (-0.25, "ambiguous-strand"))

    def test_indels_match_as_written(self):
        self.assertEqual(self.orient("A", "AT", "A", "AT"), (0.25, "same"))
        self.assertEqual(self.orient("AT", "A", "A", "AT"), (-0.25, "flipped"))
        self.assertEqual(self.orient("T", "TA", "A", "AT"), (None, "unknown"))  # no strand guessing for indels

    def test_unknown_orientation(self):
        self.assertEqual(self.orient("A", "C", "A", "G"), (None, "unknown"))  # another allele (an rsid-only match)
        self.assertEqual(self.orient("", "", "A", "G"), (None, "unknown"))    # no GWAS alleles
        self.assertEqual(self.orient(".", "G", "A", "G"), (None, "unknown"))
        self.assertEqual(self.orient("A", "G", "A", "G", beta=None), (None, "unknown"))  # no beta
        flipped_zero = self.orient("G", "A", "A", "G", beta=0.0)
        self.assertEqual(flipped_zero, (0.0, "flipped"))
        self.assertEqual(str(flipped_zero[0]), "0.0")  # not -0.0

    def test_merge_fields(self):
        lc = locuscompare.LocusCompare({"locusCompare": {"eqtl": []}}, "/nonexistent", "/nonexistent/state")
        row = lambda pos, ref, alt, rsid="", beta=0.25: {"pos": pos, "ref": ref, "alt": alt, "rsid": rsid, "p": 1e-5,
                                                         "logp": 5.0, "beta": beta}
        gwas = [row(100, "A", "G"), row(200, "G", "A"), row(300, "T", "C"), row(400, "C", "T"), row(500, "A", "T"),
                row(600, "G", "C"), row(700, "A", "AT"), row(800, "AT", "A"), row(900, "A", "C", "rs9"),
                row(1000, "", "", "rs10"), row(1100, "A", "G", beta=None), row(1200, "C", "G", "rs12")]
        eqtl = [(100, "A", "G", 1e-3, 0.5, ""), (200, "A", "G", 1e-3, 0.5, ""), (300, "A", "G", 1e-3, 0.5, ""),
                (400, "A", "G", 1e-3, 0.5, ""), (500, "A", "T", 1e-3, 0.5, ""), (600, "C", "G", 1e-3, 0.5, ""),
                (700, "A", "AT", 1e-3, 0.5, ""), (800, "A", "AT", 1e-3, 0.5, ""),
                (950, "A", "G", 1e-3, 0.5, "rs9"),     # the GWAS has rs9 elsewhere with other alleles
                (1050, "C", "T", 1e-3, 0.5, "rs10"),
                (1100, "A", "G", 1e-3, 0.5, ""),
                (1250, "G", "C", 1e-3, 0.5, "rs12")]   # rsid match, palindromic, swapped
        merged = {m["pos"]: m for m in lc.merge(gwas, eqtl, "6")}
        got = {pos: (m["beta1"], m["beta1Raw"], m["beta1Align"]) for pos, m in merged.items()}
        self.assertEqual(got, {
            100: (0.25, 0.25, "same"), 200: (-0.25, 0.25, "flipped"), 300: (0.25, 0.25, "same"),
            400: (-0.25, 0.25, "flipped"), 500: (0.25, 0.25, "ambiguous-strand"), 600: (-0.25, 0.25, "ambiguous-strand"),
            700: (0.25, 0.25, "same"), 800: (-0.25, 0.25, "flipped"), 950: (None, 0.25, "unknown"),
            1050: (None, 0.25, "unknown"), 1100: (None, None, "unknown"), 1250: (-0.25, 0.25, "ambiguous-strand")})
        self.assertTrue(all(m["beta2"] == 0.5 and m["p1"] == 1e-5 for m in merged.values()))


@unittest.skipUnless(HAVE_TABIX and pa is not None, "needs tabix, bgzip and pyarrow")
class GtexV10ParquetTest(unittest.TestCase):
    def test_converts_a_release_8_parquet_to_a_source_locuscompare_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # as release 8 writes them: chromosomes in blocks (10 before 6), gene by gene inside each
            rows = [("ENSG2", "10", 500), ("ENSG2", "10", 900), ("ENSG1", "10", 100), ("ENSG1", "10", 700),
                    ("ENSG3", "6", 3000), ("ENSG3", "6", 1000)]
            cols = {c: [] for c in fetch_gtex_eqtl.COLUMNS}
            for gene, chrom, pos in rows:
                values = dict(molecular_trait_id=gene, chromosome=chrom, position=pos, ref="A", alt="G",
                              variant=f"chr{chrom}_{pos}_A_G", ma_samples=5, maf=0.1, pvalue=1e-3, beta=0.2, se=0.05,
                              type="SNP", ac=10, an=500, r2=None, molecular_trait_object_id=gene, gene_id=gene,
                              median_tpm=3.5, rsid=f"rs{pos}")
                for c in cols:
                    cols[c].append(values[c])
            table = pa.table(cols).cast(pa.schema([(c, pa.int32() if c in ("position", "ma_samples", "ac", "an")
                                                    else pa.float64() if c in ("maf", "pvalue", "beta", "se", "median_tpm")
                                                    else pa.string()) for c in cols]))
            pq.write_table(table, root / "QTD000136.all.parquet", row_group_size=3)  # the second group holds the end of 10 and all of 6
            out = root / "QTD000136.all.tsv.gz"
            self.assertEqual(fetch_gtex_eqtl.parquet_to_tabix(root / "QTD000136.all.parquet", out), 6)
            fetch_gtex_eqtl.write_manifest(root, "v10")
            lines = subprocess.run(["zcat", str(out)], capture_output=True, text=True).stdout.splitlines()
            self.assertEqual(lines[0].split("\t"), fetch_gtex_eqtl.COLUMNS)
            self.assertEqual([tuple(l.split("\t")[1:3]) for l in lines[1:]],
                             [("10", "100"), ("10", "500"), ("10", "700"), ("10", "900"), ("6", "1000"), ("6", "3000")])
            self.assertEqual(lines[1].split("\t")[14], "NA")
            lc = locuscompare.LocusCompare({"locusCompare": {"eqtl": [{"id": "gtex_v10", "dir": str(root)}]}},
                                           root, root / "state")
            tissue = lc.tissues(lc.sources[0])
            self.assertEqual([(t["key"], t["samples"], t["local"]) for t in tissue], [("artery_coronary", 268, True)])
            found = lc.eqtl_rows(lc.sources[0], tissue[0], "chr6", 1, 5000)
            self.assertEqual([r[0] for r in found["ENSG3"]], [1000, 3000])


if __name__ == "__main__":
    unittest.main()
