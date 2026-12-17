"""module_score.py and expression.py on small slide folders written here: gene names with spaces or brackets, per-cell
totals of older conversions (a category column, or none), a failed rank cache build, cell numbers and Matrix Market
entries. Run: python -m unittest discover hub/tests"""

import io
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import expression as E  # noqa: E402
import module_score  # noqa: E402

NAMES = ['PDE8B', 'PDE8B (ENSG00000113231)', 'Mast cell', 'T-cell (CD4)', 'MYH11', 'ACTA2', 'CNN1', 'TAGLN']


def write_slide(folder: Path, dense: np.ndarray, names, total=None, stored_zero=None):
    """A slide folder as the converters write it. total: None (no column), ('number', values) or ('category', names,
    codes). stored_zero: (cell, gene) kept in expr.bin with the value 0."""
    n, g = dense.shape
    index, blob = [], bytearray()
    for j in range(g):
        keep = dense[:, j] != 0
        if stored_zero and stored_zero[1] == j:
            keep[stored_zero[0]] = True
        cells = np.flatnonzero(keep).astype('<u4')
        index.append((len(blob), len(cells)))
        blob += cells.tobytes() + dense[cells, j].astype('<u2').tobytes()
        blob += b'\0' * ((-len(blob)) % 4)
    (folder / 'expr.bin').write_bytes(bytes(blob))
    np.asarray(index, '<f8').tofile(folder / 'expr.idx')
    obs, cells_bin = [], b''
    if total and total[0] == 'number':
        cells_bin = np.asarray(total[1], '<f4').tobytes()
        obs.append(dict(key='total_counts', type='number', dtype='float32', offset=0, hidden=True))
    elif total and total[0] == 'category':
        cells_bin = np.asarray(total[2], '<u1').tobytes() + b'\0' * ((-n) % 4)
        obs.append(dict(key='total_counts', type='category', dtype='uint8', offset=0, categories=total[1]))
    (folder / 'cells.bin').write_bytes(cells_bin + b'\0' * 8)
    (folder / 'cell_ids.txt').write_text('\n'.join(f'c{i}' for i in range(n)) + '\n')
    (folder / 'slide.json').write_text(json.dumps(dict(nCells=n, genes=list(names), obs=obs, exprDtype='uint16')))


class GeneNamesTest(unittest.TestCase):
    def test_pasted_lists_as_before(self):
        for text in ('MYH11 ACTA2', 'MYH11, ACTA2\nCNN1\tTAGLN', '"MYH11"; (ACTA2) | cnn1 myh11', 'MYH11.\nACTA2:', ''):
            self.assertEqual(module_score.parse_genes(text, NAMES), module_score.parse_genes(text), text)

    def test_names_with_spaces_and_brackets(self):
        p = lambda t: module_score.parse_genes(t, NAMES)
        self.assertEqual(p('PDE8B (ENSG00000113231)'), ['PDE8B (ENSG00000113231)'])
        self.assertEqual(p('  Mast cell \n'), ['Mast cell'])
        self.assertEqual(p('T-cell (CD4), MYH11 ACTA2\nMast cell'), ['T-cell (CD4)', 'MYH11', 'ACTA2', 'Mast cell'])
        self.assertEqual(module_score.parse_genes('PDE8B (ENSG00000113231)'), ['PDE8B', 'ENSG00000113231'])  # without names

    def test_distribution_gene_picks_that_feature(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            dense = np.arange(len(NAMES) * 6).reshape(6, len(NAMES)) % 5
            write_slide(folder, dense, NAMES, total=('number', dense.sum(axis=1)))
            m = module_score.Matrix(folder, '', genes_only=False)
            for name in ('PDE8B (ENSG00000113231)', 'Mast cell', 'T-cell (CD4)', 'PDE8B'):
                idx, _ = E.genes_of(m, [name])  # as /distribution asks
                self.assertEqual([m.names[i] for i in idx], [name])
            idx, _ = E.genes_of(m, ['Mast cell', 'MYH11'])  # repeated genes= of /matrix
            self.assertEqual([m.names[i] for i in idx], ['Mast cell', 'MYH11'])


class TotalsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        rng = np.random.default_rng(5)
        self.dense = rng.integers(0, 4, (40, 5))
        self.dense[:, 0] += 1
        self.true = self.dense.sum(axis=1).astype(np.float64)

    def tearDown(self):
        self.tmp.cleanup()

    def test_number_column(self):
        write_slide(self.folder, self.dense, NAMES[:5], total=('number', self.true))
        np.testing.assert_array_equal(module_score.Matrix(self.folder).totals, self.true)

    def test_category_column_of_an_older_conversion(self):
        names = sorted({int(t) for t in self.true})
        codes = [names.index(int(t)) for t in self.true]
        write_slide(self.folder, self.dense, NAMES[:5], total=('category', [str(x) for x in names], codes))
        np.testing.assert_array_equal(module_score.Matrix(self.folder).totals, self.true)  # not the category codes

    def test_missing_column_summed_from_the_matrix(self):
        write_slide(self.folder, self.dense, NAMES[:5])
        m = module_score.Matrix(self.folder)
        np.testing.assert_array_equal(m.totals, self.true)
        c, v = m.gene(1)
        np.testing.assert_allclose(m.lognorm(c, v), np.log1p(v / self.true[c] * 1e4))


class RankBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.folder = root / 'slide'
        self.folder.mkdir()
        rng = np.random.default_rng(1)
        dense = rng.integers(0, 5, (60, 8)) * (rng.random((60, 8)) < 0.7)
        write_slide(self.folder, dense, NAMES, total=('number', dense.sum(axis=1)))
        self.ms = module_score.ModuleScores(root / 'state')
        self.m = module_score.Matrix(self.folder)
        self.real = module_score.build

    def tearDown(self):
        module_score.build = self.real
        self.tmp.cleanup()

    def wait(self, test):
        for _ in range(100):
            if test():
                return
            time.sleep(0.05)
        self.fail('timed out')

    def test_failed_build_shown_once_then_built_again(self):
        calls = []

        def failing(matrix, out, progress=lambda f: None):
            calls.append(1)
            raise MemoryError('Unable to allocate 61.2 GiB')
        module_score.build = failing
        self.assertIsNone(self.ms.ranks(self.folder, self.m))
        self.wait(lambda: self.ms.status(self.folder, self.m).get('error'))
        for _ in range(3):  # the page's polls: no new build, the error stays until it is taken
            self.assertIsNone(self.ms.ranks(self.folder, self.m))
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.ms.take_error(self.folder, self.m), 'Unable to allocate 61.2 GiB')
        self.assertIsNone(self.ms.take_error(self.folder, self.m))
        module_score.build = self.real  # a later request builds it again
        self.assertIsNone(self.ms.ranks(self.folder, self.m))
        self.wait(lambda: self.ms.ranks(self.folder, self.m) is not None)
        self.assertEqual(len(calls), 1)

    def test_rebuilt_while_the_old_cache_is_held(self):
        self.ms.ranks(self.folder, self.m)
        self.wait(lambda: self.ms.ranks(self.folder, self.m) is not None)
        held = self.ms.ranks(self.folder, self.m)
        before = np.asarray(held.keys).copy()
        later = time.time() + 100
        os.utime(self.folder / 'expr.bin', (later, later))  # converted again
        m2 = module_score.Matrix(self.folder)
        self.assertIsNone(self.ms.ranks(self.folder, m2))  # out of date: built again
        self.assertNotIn(self.ms.cache_key(self.folder, m2), self.ms.loaded)  # its memory maps let go
        self.wait(lambda: self.ms.ranks(self.folder, m2) is not None)
        np.testing.assert_array_equal(np.asarray(held.keys), before)  # a reader of the old cache is not disturbed
        self.assertEqual([p.name for p in (self.ms.cache_dir).iterdir() if '.old-' in p.name or '.part-' in p.name], [])
        self.assertEqual(self.ms.ranks(self.folder, m2).stamp, m2.stamp)


class CellsAndEntriesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.dense = np.array([[1, 0, 2], [0, 3, 0], [4, 0, 0], [0, 0, 5]])
        write_slide(self.folder, self.dense, ['A', 'B', 'C'], total=('number', self.dense.sum(axis=1)), stored_zero=(1, 0))
        self.cells = E.Cells(self.folder)
        self.m = module_score.Matrix(self.folder, '', genes_only=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_indices_with_commas(self):
        self.assertEqual(E.select(self.cells, indices='0,2')[0].tolist(), [0, 2])
        self.assertEqual(E.select(self.cells, indices=['1', '3'])[0].tolist(), [1, 3])
        self.assertEqual(E.select(self.cells, indices=[0, 3])[0].tolist(), [0, 3])
        self.assertEqual(E.select(self.cells, indices='1, 2 3')[0].tolist(), [1, 2, 3])
        for bad in ('0,x', ['1.5'], '9'):
            with self.assertRaises(E.Problem):
                E.select(self.cells, indices=bad)

    def test_matrix_market_header_counts_the_entries_written(self):
        for rows in (np.arange(4), np.array([0, 1, 3])):
            for value in ('counts', 'normalized'):
                z = zipfile.ZipFile(io.BytesIO(b''.join(E.market_zip(self.m, self.cells, [0, 1, 2], rows, value))))
                lines = z.read('matrix/matrix.mtx').decode().strip().split('\n')
                body = [ln for ln in lines if not ln.startswith('%')]
                self.assertEqual(int(body[0].split()[2]), len(body) - 1, (rows.tolist(), value))
                total = sum(float(ln.split()[2]) for ln in body[1:])
                if value == 'counts':
                    self.assertEqual(total, self.dense[rows].sum())


if __name__ == '__main__':
    unittest.main()
