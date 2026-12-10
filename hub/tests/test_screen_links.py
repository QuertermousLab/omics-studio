"""A screen's linked data: Mixscale results as another analysis (converters/mixscale_to_viewer.py) and the gene programs
of a PerturbNMF program viewer page (program_reports.py). Run: python -m unittest discover hub/tests"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'converters'))
import mixscale_to_viewer  # noqa: E402
import program_reports  # noqa: E402

HEADER = 'gene_ID\tlog2FC\tbeta_weight\tp_weight\tDE_method\tp.adj\n'


class MixscaleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.src, self.ref, self.out = root / 'gene', root / 'ref', root / 'gene.vizhub'
        self.src.mkdir()
        self.ref.mkdir()
        # control vs perturbed, as the lab's Mixscale tables are: the target's own gene is positive
        (self.src / 'GATA6').write_text(HEADER + 'GATA6\t2.0\t-1.5\t1e-20\tstandard\t1e-17\n'
                                        'MYH11\t-0.5\t0.3\t1e-5\tstandard\t0.01\nACTA2\t0.1\t0\t0.5\tstandard\t0.9\n'
                                        'CNN1\tNA\t0\t1\tstandard\t1\n')
        (self.src / 'SRF').write_text(HEADER + 'MYH11\t1.0\t-0.6\t1e-8\tstandard\t1e-6\n')
        (self.ref / 'targets.json').write_text(json.dumps(dict(genes=['GATA6', 'MYH11'], geneIds=['ENSG1', 'ENSG2'], targets=[
            dict(name='GATA6', geneId='ENSG1', chrom='chr18', start=100, end=200, guides=4)])))
        (self.ref / 'project.json').write_text(json.dumps(dict(species='Human', assembly='GRCh38', cell='HCASMC')))

    def tearDown(self):
        self.tmp.cleanup()

    def test_flipped_and_grouped(self):
        stats = mixscale_to_viewer.convert(self.src, self.out, self.ref)
        self.assertEqual(stats, dict(targets=2, genes=3, tested=4, significant=3))  # the NA row is left out
        t = json.loads((self.out / 'targets.json').read_text())
        self.assertEqual(t['genes'], ['ACTA2', 'GATA6', 'MYH11'])
        self.assertEqual(t['geneIds'], ['', 'ENSG1', 'ENSG2'])
        gata6, srf = t['targets']
        self.assertEqual(gata6['knockdown']['log2fc'], -2.0)  # negated: knockdown is negative
        self.assertTrue(gata6['knockdown']['significant'])
        self.assertEqual((gata6['chrom'], gata6['guides'], gata6['up'], gata6['down'], gata6['tested']), ('chr18', 4, 1, 1, 3))
        self.assertIsNone(srf['knockdown'])
        self.assertEqual((srf['down'], srf['up']), (1, 0))
        pj = json.loads((self.out / 'project.json').read_text())
        self.assertEqual((pj['kind'], pj['species'], pj['fdr']), ('perturbseq', 'Human', 0.1))
        # de.bin: GATA6's block first, strongest first (GATA6, MYH11, ACTA2), 16-byte records as PerturbSeq reads them
        idx = np.fromfile(self.out / 'de.idx', '<f8').reshape(-1, 2)
        self.assertEqual(idx.tolist(), [[0, 3], [48, 1]])
        recs = np.fromfile(self.out / 'de.bin', dtype=[('i', '<u4'), ('lfc', '<f4'), ('lp', '<f4'), ('lq', '<f4')])
        self.assertEqual(recs['i'].tolist(), [1, 2, 0, 2])
        np.testing.assert_allclose(recs['lfc'], [-2.0, 0.5, -0.1, -1.0], rtol=1e-6)
        np.testing.assert_allclose(recs['lq'][0], 17, rtol=1e-6)
        by = np.fromfile(self.out / 'bygene.idx', '<f8').reshape(-1, 2)
        self.assertEqual(by[:, 1].tolist(), [1, 1, 2])  # ACTA2, GATA6, MYH11 (tested in both targets)

    def test_no_flip(self):
        mixscale_to_viewer.convert(self.src, self.out, self.ref, flip=False)
        t = json.loads((self.out / 'targets.json').read_text())
        self.assertEqual(t['targets'][0]['knockdown']['log2fc'], 2.0)


class ProgramReportTest(unittest.TestCase):
    def test_program_viewer_page(self):
        programs = {
            '1': dict(id=1, label='Program 1', group='Not screened', sentence='No annotation.',
                      volcano=[dict(condition='B2', g=[0, 1, 2], x=[-30, 50, 90], y=[200, 400, 50], s=[1, 1, 0])]),
            '2': dict(id=2, label='Cytoskeleton', group='', volcano=[dict(condition='B2', g=[0, 1], x=[10, 12], y=[30000, 10], s=[1, 0])]),
        }
        meta = dict(title='Serum-fed HCASM B2 | cNMF K50', conditions=['B2'], regulator_names=['GATA6', 'SRF', 'TCF21'], p_value=0.05)
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / 'program_viewer.html'
            page.write_text(f'<html><script>\nconst PROGRAMS = {json.dumps(programs)};\nconst META = {json.dumps(meta)};\n'
                            'const DAYS = META.conditions;\n</script></html>')
            d = program_reports.parse(page)
            other = Path(tmp) / 'other.html'
            other.write_text('<html><title>Report</title></html>')
            self.assertIsNone(program_reports.parse(other))
        self.assertEqual((d['fdr'], d['conditions'], d['title']), (0.05, ['B2'], 'Serum-fed HCASM B2 | cNMF K50'))
        self.assertEqual([(p['id'], p['name'], p['category']) for p in d['programs']], [(1, 'Program 1', 'Not screened'), (2, 'Cytoskeleton', '')])
        self.assertEqual(d['targets']['GATA6'], [[2, 0.1, 300.0, 0], [1, -0.3, 2.0, 0]])  # strongest first
        self.assertEqual(d['targets']['SRF'], [[1, 0.5, 4.0, 0]])
        self.assertNotIn('TCF21', d['targets'])  # not significant in the report


if __name__ == '__main__':
    unittest.main()
