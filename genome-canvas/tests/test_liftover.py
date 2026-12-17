import gzip
import struct
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import liftover


def bigwig_bytes(chromosomes):
    """A bigWig header and chromosome B+ tree (one leaf), nothing else."""
    key_size = max(len(name) for name, _ in chromosomes)
    header = struct.pack("<IHHQ", 0x888FFC26, 4, 0, 64).ljust(64, b"\0")
    tree = struct.pack("<IIIIQQ", 0x78CA8C91, 256, key_size, 8, len(chromosomes), 0)
    leaf = struct.pack("<BBH", 1, 0, len(chromosomes))
    for index, (name, size) in enumerate(chromosomes):
        leaf += name.encode().ljust(key_size, b"\0") + struct.pack("<II", index, size)
    return header + tree + leaf


def bam_bytes(chromosomes):
    text = b"@HD\tVN:1.6\n"
    body = b"BAM\1" + struct.pack("<i", len(text)) + text + struct.pack("<i", len(chromosomes))
    for name, size in chromosomes:
        encoded = name.encode() + b"\0"
        body += struct.pack("<i", len(encoded)) + encoded + struct.pack("<i", size)
    return gzip.compress(body)


class DetectBuildTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_bigwig_chromosome_sizes(self):
        path = self.root / "signal.bw"
        path.write_bytes(bigwig_bytes([("chr1", 249250621), ("chr2", 243199373)]))
        self.assertEqual(liftover.detect_build(path, "bigwig")["build"], "hg19")
        path.write_bytes(bigwig_bytes([("chrX", 169476592)]))
        self.assertEqual(liftover.detect_build(path, "bigwig")["build"], "mm39")

    def test_bam_header_with_prefixed_names(self):
        path = self.root / "reads.bam"
        path.write_bytes(bam_bytes([("GRCh38_chr1", 248956422), ("GRCh38_chr2", 242193529)]))
        found = liftover.detect_build(path, "bam")
        self.assertEqual(found["build"], "hg38")
        self.assertIn("248,956,422", found["evidence"])

    def test_vcf_contigs_then_name(self):
        path = self.root / "calls.vcf.gz"
        path.write_bytes(gzip.compress(b"##fileformat=VCFv4.2\n##contig=<ID=1,length=195471971>\n#CHROM\tPOS\n"))
        self.assertEqual(liftover.detect_build(path, "vcf")["build"], "mm10")
        named = self.root / "GRCh37" / "peaks.bed"
        named.parent.mkdir()
        named.write_text("chr1\t1\t2\n")
        found = liftover.detect_build(named, "bed")
        self.assertEqual((found["build"], found["evidence"]), ("hg19", "“GRCh37” in its folder name"))
        self.assertIsNone(liftover.detect_build(self.root / "missing.bed", "bed"))

    def test_header_wins_over_the_name(self):
        path = self.root / "signal.hg38.bw"
        path.write_bytes(bigwig_bytes([("chr1", 249250621)]))
        self.assertEqual(liftover.detect_build(path, "bigwig")["build"], "hg19")

    def test_detection_is_fast(self):
        path = self.root / "signal.bw"
        path.write_bytes(bigwig_bytes([("chr{}".format(i), 1000 + i) for i in range(1, 23)] + [("chr1x", 5)]))
        started = time.monotonic()
        for _ in range(50):
            liftover.detect_build(path, "bigwig")
        self.assertLess(time.monotonic() - started, 1.0)

    def test_canonical_names(self):
        self.assertEqual([liftover.canonical_build(name) for name in ("GRCh38", "hg19", "GRCm39.p6", "b37", "dm6")],
                         ["hg38", "hg19", "mm39", "hg19", None])


class LiftoverRulesTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.chains = Path(self.temporary.name) / "chains"
        self.chains.mkdir()
        (self.chains / "hg19ToHg38.over.chain.gz").write_bytes(gzip.compress(b""))
        self.tools = liftover.Liftover(self.chains, Path(self.temporary.name) / "out")

    def tearDown(self):
        self.temporary.cleanup()

    def test_pairs_come_from_chain_files(self):
        self.assertEqual(self.tools.pairs(), [["hg19", "hg38"]])

    def test_reasons(self):
        self.assertIn("No chain file", self.tools.why_not("bed", "hg38", "hg19"))
        self.assertIn("binned", self.tools.why_not("hic", "hg19", "hg38"))
        self.assertIn("already", self.tools.why_not("bed", "hg38", "hg38"))
        if liftover.tool("CrossMap"):
            self.assertIsNone(self.tools.why_not("bigwig", "hg19", "hg38"))
            self.assertIn("FASTA", self.tools.why_not("vcf", "hg19", "hg38"))
        # interact files load as bedpe tracks, but their columns 4-6 are not a second anchor
        self.assertIn("BEDPE", self.tools.why_not("interact", "hg19", "hg38"))
        self.assertIn("BEDPE", self.tools.why_not("biginteract", "hg19", "hg38"))


def fake_liftover(calls):
    """subprocess.run standing in for UCSC liftOver (an identity chain): every region maps unchanged."""
    def run(command, **kwargs):
        positional = [Path(str(arg)) for arg in command if not str(arg).startswith("-")]
        given, mapped, unmapped = positional[1], positional[3], positional[4]  # liftOver in chain out unmapped
        text = given.read_text()
        calls.append(text)
        lines = []
        for line in text.splitlines():
            fields = line.split("\t")
            int(fields[1]), int(fields[2])  # liftOver: "Expecting integer field 2"
            lines.append("\t".join(fields) + "\n")
        mapped.write_text("".join(lines))
        unmapped.write_text("")
        return mock.Mock(returncode=0)
    return run


class LiftoverConversionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.chains = self.folder / "chains"
        self.chains.mkdir()
        self.tools = liftover.Liftover(self.chains, self.folder / "out")

    def tearDown(self):
        self.temporary.cleanup()

    def write_chain(self, name, chromosome):
        line = "chain 1000 {0} 1000000 + 0 1000000 {0} 1000000 + 0 1000000 1\n1000000\n\n".format(chromosome)
        (self.chains / name).write_bytes(gzip.compress(line.encode()))

    def test_regions_without_chr_use_the_chain_files_names(self):
        self.write_chain("hg19ToHg38.over.chain.gz", "chr9")
        calls = []
        with mock.patch.object(liftover, "tool", return_value="liftOver"), \
                mock.patch.object(liftover.subprocess, "run", side_effect=fake_liftover(calls)):
            rows = self.tools.regions("9:22125503-22125503\nchr9:22125503-22125503\nMT:10-20\nscaffold_1:5-10", "hg19", "hg38")
        self.assertEqual([line.split("\t")[0] for line in calls[0].splitlines()], ["chr9", "chr9", "chrM", "scaffold_1"])
        self.assertEqual(rows[0]["mapped"], rows[1]["mapped"])
        self.assertEqual(rows[0]["input"], "9:22125503-22125503")
        self.assertEqual(rows[0]["mapped"][0]["locus"], "chr9:22,125,503-22,125,503")
        # a chain file that names chromosomes "9" (Ensembl) gets them as given
        self.write_chain("hg38ToHg19.over.chain.gz", "9")
        calls = []
        with mock.patch.object(liftover, "tool", return_value="liftOver"), \
                mock.patch.object(liftover.subprocess, "run", side_effect=fake_liftover(calls)):
            self.tools.regions("9:100-200", "hg38", "hg19")
        self.assertEqual(calls[0].split("\t")[0], "9")

    def test_bedpe_with_a_column_name_row(self):
        chain = self.folder / "c.chain"
        source = self.folder / "loops.hg19.bedpe"
        source.write_text("chrom1\tstart1\tend1\tchrom2\tstart2\tend2\tname\n"
                          "chr9\t100\t200\tchr9\t900\t1000\tloop1\n")
        target = self.folder / "loops.hg38.bedpe"
        calls = []
        with mock.patch.object(liftover, "tool", return_value="liftOver"), \
                mock.patch.object(liftover.subprocess, "run", side_effect=fake_liftover(calls)):
            liftover.Liftover._bedpe(source, str(chain), target)
        self.assertEqual(target.read_text(), source.read_text())  # identity chain: same pairs, the header kept
        # a file whose first row is data is read as before
        source.write_text("#chrom1\tstart1\tend1\tchrom2\tstart2\tend2\n" "chr9\t100\t200\tchr9\t900\t1000\n")
        with mock.patch.object(liftover, "tool", return_value="liftOver"), \
                mock.patch.object(liftover.subprocess, "run", side_effect=fake_liftover(calls)):
            liftover.Liftover._bedpe(source, str(chain), target)
        self.assertEqual(target.read_text(), source.read_text())

    def test_a_dropped_job_is_not_updated(self):
        self.tools._update("gone", status="done")  # no KeyError
        self.assertIsNone(self.tools.job("gone"))


if __name__ == "__main__":
    unittest.main()
