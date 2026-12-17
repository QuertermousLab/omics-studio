"""Converters: annotations of an R object export kept as written (convert.read_rds_meta), per-cell totals always a number
column (xenium_to_viewer.Columns), no Infinity in a CRISPR screen's JSON (crispr_to_viewer, mixscale_to_viewer), a
folder that is gone or unreadable (detect.inspect_folder). Run: python -m unittest discover hub/tests"""

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'converters'))
import convert  # noqa: E402
import crispr_to_viewer  # noqa: E402
import detect  # noqa: E402
import mixscale_to_viewer  # noqa: E402
from xenium_to_viewer import Columns  # noqa: E402


def strict_json(path):
    """json.loads as a browser parses: NaN / Infinity are errors."""
    def refuse(name):
        raise ValueError(f'{name} is not JSON')
    return json.loads(Path(path).read_text(), parse_constant=refuse)


# meta.csv as rds_export.R writes it: write.csv(quote = TRUE, na = ""), so an NA is an empty unquoted field
META = '''"cell","clusters_all","clusters_some","batch","treatment","passed","flag","code","score","n"
"c0","0","0","01","None","TRUE",TRUE,"001",0.5,1
"c1","1","1","01","None","FALSE",FALSE,"002",NaN,2
"c2","2","","02","drug","TRUE",,"",1.5,
"c3","0","","02","drug","TRUE",TRUE,,Inf,4
"c4","1","2","10","NA","FALSE",FALSE,"NA",,5
"c5","2","2","10","drug","TRUE",TRUE,"010",-2,6
'''
TYPES = {'clusters_all': {'type': 'factor', 'levels': ['0', '1', '2']}, 'clusters_some': {'type': 'factor', 'levels': ['0', '1', '2']},
         'batch': {'type': 'factor', 'levels': ['01', '02', '10']}, 'treatment': {'type': 'factor', 'levels': ['None', 'drug', 'NA']},
         'passed': {'type': 'factor', 'levels': ['FALSE', 'TRUE']}, 'flag': {'type': 'logical'}, 'code': {'type': 'character'},
         'score': {'type': 'numeric'}, 'n': {'type': 'numeric'}}


class RdsMetaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / 'meta.csv'
        path.write_text(META)
        self.meta = convert.read_rds_meta(path, TYPES)

    def tearDown(self):
        self.tmp.cleanup()

    def values(self, col):
        return [None if v is None or v != v else v for v in self.meta[col].astype(object).tolist()]

    def test_factors_as_written(self):
        self.assertEqual(self.values('clusters_all'), ['0', '1', '2', '0', '1', '2'])
        self.assertEqual(self.values('clusters_some'), ['0', '1', None, None, '2', '2'])
        self.assertEqual(self.values('batch'), ['01', '01', '02', '02', '10', '10'])
        self.assertEqual(self.values('treatment'), ['None', 'None', 'drug', 'drug', 'NA', 'drug'])
        self.assertEqual(self.values('passed'), ['TRUE', 'FALSE', 'TRUE', 'TRUE', 'FALSE', 'TRUE'])
        self.assertEqual(list(self.meta['batch'].cat.categories), ['01', '02', '10'])

    def test_character_and_logical(self):
        self.assertEqual(self.values('code'), ['001', '002', None, None, 'NA', '010'])
        self.assertEqual(self.values('flag'), [True, False, None, True, False, True])

    def test_numbers_as_before(self):
        score = self.meta['score'].to_numpy(dtype=float)
        self.assertEqual(score[0], 0.5)
        self.assertTrue(np.isnan(score[1]) and np.isnan(score[4]) and np.isinf(score[3]))
        self.assertEqual(self.meta['n'].tolist()[:2], [1.0, 2.0])

    def test_annotations_reach_the_viewer(self):
        cols = Columns(6)
        for col in ('clusters_all', 'clusters_some', 'batch', 'treatment', 'passed'):
            cols.add(col, self.meta[col])
        got = {s['key']: s['categories'] for s in cols.specs}
        self.assertEqual(got['clusters_all'], ['0', '1', '2'])
        self.assertEqual(got['clusters_some'], ['0', '1', '2', 'NA'])
        self.assertEqual(got['batch'], ['01', '02', '10'])
        self.assertEqual(got['passed'], ['FALSE', 'TRUE'])


class TotalsColumnTest(unittest.TestCase):
    def test_totals_always_numbers(self):
        cols = Columns(5)
        cols.add('total_counts', np.array([3, 3, 3, 3, 3], np.float32), 'Total counts', hidden=True, number=True)
        cols.add('total_counts__niche', np.array([1, 2, 1, 2, 4], np.float32), 'Total counts (niche)', hidden=True, number=True)
        cols.add('n_genes', np.array([1, 2, 1, 2, 4]))  # an annotation: as before, few whole values are categories
        a, b, c = cols.specs
        for s in (a, b):
            self.assertEqual((s['type'], s['dtype'], s.get('hidden')), ('number', 'float32', True))
        self.assertEqual((a['min'], a['max']), (3.0, 3.0))
        self.assertEqual(c['type'], 'category')
        raw = cols.bytes()
        np.testing.assert_array_equal(np.frombuffer(raw, '<f4', 5, b['offset']), [1, 2, 1, 2, 4])


class CrisprInfinityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.args = types.SimpleNamespace(screen_kind='auto', fdr=0.1, species=None, title='t')

    def tearDown(self):
        self.tmp.cleanup()

    def test_perturbseq_knockdown_minus_inf(self):
        rows = ['grna_target\tresponse_id\tlog_2_fold_change\tp_value']
        for t in ('GATA6', 'SRF'):
            for g, lfc, p in (('GATA6', '-Inf' if t == 'GATA6' else '0.1', '1e-9'), ('SRF', '-2.5', '1e-4'), ('MYOCD', 'inf', '0.01')):
                rows.append(f'{t}\t{g}\t{lfc}\t{p}')
        (self.root / 'p.tsv').write_text('\n'.join(rows) + '\n')
        crispr_to_viewer.convert_file(self.root / 'p.tsv', self.root / 'p', self.args, lambda *x: None)
        targets = strict_json(self.root / 'p' / 'targets.json')
        kd = next(t for t in targets['targets'] if t['name'] == 'GATA6')['knockdown']
        self.assertEqual(kd['log2fc'], -2.5)  # the strongest finite change, with its sign
        recs = np.fromfile(self.root / 'p' / 'de.bin', dtype=[('i', '<u4'), ('lfc', '<f4'), ('lp', '<f4'), ('lq', '<f4')])
        self.assertTrue(np.isfinite(recs['lfc']).all())
        self.assertEqual(sorted(set(np.round(recs['lfc'].astype(float), 3).tolist())), [-2.5, 0.1, 2.5])
        strict_json(self.root / 'p' / 'project.json')

    def test_enhancer_rows(self):
        rows = ['element\tgene\tlog2fc\tp_value\tpadj', 'chr1:100-200\tGENE1\t-inf\t1e-5\t1e-3', 'chr1:300-400\tGENE2\t0.5\t0.2\t0.5',
                'chr1:500-600\tGENE3\t-3\t1e-4\t1e-2']
        (self.root / 'e.tsv').write_text('\n'.join(rows) + '\n')
        crispr_to_viewer.convert_file(self.root / 'e.tsv', self.root / 'e', self.args, lambda *x: None)
        t = strict_json(self.root / 'e' / 'tests.json')
        lfc = {r[3]: r[5] for r in t['rows']}
        self.assertEqual(lfc, {'GENE1': -3.0, 'GENE2': 0.5, 'GENE3': -3.0})

    def test_mixscale(self):
        src, out = self.root / 'gene', self.root / 'gene.vizhub'
        src.mkdir()
        head = 'gene_ID\tlog2FC\tbeta_weight\tp_weight\tDE_method\tp.adj\n'
        (src / 'GATA6').write_text(head + 'GATA6\tInf\t-1\t1e-20\tstandard\t1e-17\nMYH11\t-0.5\t0.3\t1e-5\tstandard\t0.01\n')
        mixscale_to_viewer.convert(src, out)
        kd = strict_json(out / 'targets.json')['targets'][0]['knockdown']
        self.assertEqual(kd['log2fc'], -0.5)  # flipped: -Inf, written as the strongest finite change


class InspectFolderTest(unittest.TestCase):
    def test_gone_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            info = detect.inspect_folder(Path(tmp) / 'gone')
        self.assertEqual((info['type'], info['ready']), ('unsupported', False))


if __name__ == '__main__':
    unittest.main()
