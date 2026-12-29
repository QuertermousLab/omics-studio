"""server.py in a throwaway tree (its own config.json and state/): unreadable or deleted dataset folders, adding a folder
again, combined datasets whose source was removed, the shared library (kind, reports of copies), conversions stopped by
a signal, the x-module header. Needs FastAPI (the hub's venv); skipped without it. Run: python -m unittest discover hub/tests"""

import asyncio
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

HUB = Path(__file__).resolve().parents[1]
os.environ['VIZHUB_SERVER_LABEL'] = 'THOR'  # the texts name this server: not the machine the tests run on
try:
    import fastapi  # noqa: F401
    HAVE_FASTAPI = True
except ImportError:
    HAVE_FASTAPI = False

A = {'id': 'home-' + 'a' * 18, 'name': 'alice'}
B = {'id': 'home-' + 'b' * 18, 'name': 'bob'}
_loaded = [0]


def request(ws=None, body=None, method='GET'):
    from starlette.requests import Request
    headers = [(b'x-vizhub-workspace', ws['id'].encode())] if ws else []

    async def receive():
        return {'type': 'http.request', 'body': json.dumps(body or {}).encode(), 'more_body': False}
    return Request({'type': 'http', 'method': method, 'path': '/', 'query_string': b'', 'headers': headers}, receive)


def run(coro):
    return asyncio.run(coro)


def slide(folder: Path, title='S', n=10, spatial=True, embeddings=()):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'slide.json').write_text(json.dumps(dict(id=folder.name, title=title, nCells=n, genes=['A', 'B'], spatial=spatial,
                                                       embeddings=list(embeddings))))
    (folder / 'cells.bin').write_bytes(b'\0' * 8)
    (folder / 'expr.idx').write_bytes(b'')


def screen(folder: Path, title='Screen'):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'project.json').write_text(json.dumps(dict(title=title, kind='perturbseq', species='Human')))
    (folder / 'targets.json').write_text(json.dumps(dict(genes=[], targets=[])))


@unittest.skipUnless(HAVE_FASTAPI, 'needs FastAPI (the hub venv)')
class ServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'hub' / 'converters').mkdir(parents=True)
        for f in HUB.glob('*.py'):
            shutil.copy(f, self.root / 'hub' / f.name)
        for f in (HUB / 'converters').iterdir():
            if f.is_file():
                shutil.copy(f, self.root / 'hub' / 'converters' / f.name)
        (self.root / 'auth').mkdir()
        shutil.copy(HUB.parent / 'auth' / 'sessions.py', self.root / 'auth' / 'sessions.py')
        self.data = self.root / 'data'
        self.data.mkdir()
        (self.root / 'hub' / 'config.json').write_text(json.dumps(dict(
            publicUrl='http://x', roots=[dict(label='data', path=str(self.data))], workspaceApi='http://127.0.0.1:9/none', maxJobs=1)))

    def tearDown(self):
        os.system(f'chmod -R u+rwx {self.root}')
        self.tmp.cleanup()

    def load(self):
        """Import server.py of the tree (a restart of the hub: state read again, library seeded)."""
        _loaded[0] += 1
        paths = list(sys.path)
        sys.path.insert(0, str(self.root / 'hub'))  # as when run as a script (expression.py, module_score.py)
        try:
            spec = importlib.util.spec_from_file_location(f'hub_server_test_{_loaded[0]}', self.root / 'hub' / 'server.py')
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        finally:
            sys.path[:] = paths
        self.assertEqual(mod.STATE, self.root / 'state')
        return mod

    # ---- folders that are gone or cannot be read

    def test_unreadable_folder(self):
        if os.geteuid() == 0:
            self.skipTest('root reads every folder')
        s = self.load()
        theirs = self.data / 'theirs'
        slide(theirs / 'slideA', 'A')
        d = s.register_folder(theirs / 'slideA', A)
        os.chmod(theirs, 0)
        try:
            s.library_sync(force=True)  # GET /hub/api/library and /hub/api/summary
            self.assertEqual([e['key'] for e in s.library['entries']], [str(theirs / 'slideA')])  # kept, not dropped
            self.assertEqual(len(s.list_library(request(B))), 1)
            with self.assertRaises(s.HTTPException) as e:
                s.data(d['id'], 'slide.json', request())
            self.assertEqual(e.exception.status_code, 503)
            s2 = self.load()  # a restart does not fail
            self.assertEqual(len(s2.library['entries']), 1)
        finally:
            os.chmod(theirs, 0o755)
        shutil.rmtree(theirs)
        s2.library_sync(force=True)  # really gone: dropped as before
        self.assertEqual(s2.library['entries'], [])

    def test_edited_project_whose_folder_is_gone(self):
        s = self.load()
        proj = self.data / 'proj'
        slide(proj / 's1', 'one')
        slide(proj / 's2', 'two')
        (proj / 'project.json').write_text(json.dumps(dict(title='P', slides=[dict(id='s1', title='one'), dict(id='s2', title='two')])))
        d = s.register_folder(proj, A)
        out = run(s.edit_dataset(d['id'], request(A, {'slides': [{'dataset': d['id'], 'slide': 's1'}]}, 'PATCH')))
        self.assertTrue(out['edited'])
        shutil.rmtree(proj)
        s2 = self.load()  # failed at import before (FileNotFoundError from detect.inspect_folder)
        out = run(s2.edit_dataset(d['id'], request(A, {'title': 'renamed'}, 'PATCH')))
        self.assertEqual(out['title'], 'renamed')
        self.assertNotIn('edited', s2.restore_samples(d['id'], request(A)))

    def test_added_again_refreshes_samples(self):
        s = self.load()
        proj = self.data / 'proj'
        slide(proj / 's1', 'one')
        (proj / 'project.json').write_text(json.dumps(dict(title='P', slides=[dict(id='s1', title='one')])))
        d = s.register_folder(proj, A)
        slide(proj / 's2', 'two')
        (proj / 'project.json').write_text(json.dumps(dict(title='P', slides=[dict(id='s1', title='one'), dict(id='s2', title='two')])))
        d = s.register_folder(proj, A)
        self.assertEqual([x['id'] for x in d['slides']], ['s1', 's2'])
        self.assertEqual([x['id'] for x in s.library['entries'][0]['slides']], ['s1', 's2'])
        # an edited sample list is the workspace's own: kept
        run(s.edit_dataset(d['id'], request(A, {'slides': [{'dataset': d['id'], 'slide': 's2'}]}, 'PATCH')))
        d = s.register_folder(proj, A)
        self.assertEqual([x['title'] for x in d['slides']], ['two'])
        self.assertEqual([x['id'] for x in d['folderSlides']], ['s1', 's2'])

    # ---- combined datasets and the shared library

    def test_combined_saved_after_its_source_was_removed(self):
        s = self.load()
        slide(self.data / 'a.h5ad.vizhub', 'A')
        (self.data / 'a.h5ad.vizhub' / 'vizhub.json').write_text('{"status": "done"}')
        slide(self.data / 'b.h5ad.vizhub', 'B')
        a = s.register_folder(self.data / 'a.h5ad.vizhub', A)
        b = s.register_folder(self.data / 'b.h5ad.vizhub', A)
        c = run(s.add_combined(request(A, {'kind': 'spatial', 'title': 'Both', 'slides': [{'dataset': a['id']}, {'dataset': b['id']}]}, 'POST')))
        s.remove_dataset(a['id'], request(A), files=True)  # its files stay for the combined dataset
        c = s.dataset(c['id'])
        picks = [{'dataset': sl.get('fromDataset') or c['id'], 'slide': sl.get('fromSlide') or sl['id'], 'title': sl['title'], 'id': sl['id']}
                 for sl in c['slides']]  # what manager.ts sends on Save
        out = run(s.edit_dataset(c['id'], request(A, {'title': 'Both (renamed)', 'slides': picks}, 'PATCH')))
        self.assertEqual([(x['id'], x['root']) for x in out['slides']], [(x['id'], x['root']) for x in c['slides']])
        with self.assertRaises(s.HTTPException):  # a new pick of a dataset that is not there is still refused
            run(s.edit_dataset(c['id'], request(A, {'slides': picks + [{'dataset': 'nope', 'slide': 'x'}]}, 'PATCH')))
        with self.assertRaises(s.HTTPException) as e:  # another workspace still cannot change it
            run(s.edit_dataset(c['id'], request(B, {'slides': picks}, 'PATCH')))
        self.assertEqual(e.exception.status_code, 403)

    def test_library_add_in_the_viewer_asked(self):
        s = self.load()
        slide(self.data / 'both.h5ad.vizhub', 'Tissue with UMAP', spatial=True, embeddings=[{'key': 'X_umap'}])
        s.register_folder(self.data / 'both.h5ad.vizhub', A, kind='singlecell')
        key = s.list_library(request(B), kind='singlecell')[0]['key']
        got = run(s.add_from_library(request(B, {'key': key, 'kind': 'singlecell'}, 'POST')))['dataset']
        self.assertEqual(got['kind'], 'singlecell')
        again = run(s.add_from_library(request(B, {'key': key, 'kind': 'singlecell'}, 'POST')))
        self.assertTrue(again.get('existing'))
        C = {'id': 'home-' + 'c' * 18, 'name': 'carol'}
        plain = run(s.add_from_library(request(C, {'key': key}, 'POST')))['dataset']  # without kind: as before
        self.assertEqual(plain['kind'], 'spatial')
        D = {'id': 'home-' + 'd' * 18, 'name': 'dave'}
        for odd in (['singlecell'], {'a': 1}, 3):  # not a string: ignored as if absent (was a TypeError, HTTP 500)
            got = run(s.add_from_library(request(D, {'key': key, 'kind': odd}, 'POST')))['dataset']
            self.assertEqual(got['kind'], 'spatial')

    def test_library_copy_of_combined_screens_finds_reports(self):
        s = self.load()
        run_dir = self.data / 'run'
        report = run_dir / 'perturbnmf' / 'gene_program_explorer' / 'report'
        report.mkdir(parents=True)
        (report / 'explorer.html').write_text('<title>Gene Program Explorer</title>')
        (run_dir / 'results.tsv').write_text('x')
        screen(run_dir / 'results.tsv.vizhub', 'Screen 1')
        screen(self.data / 'other', 'Screen 2')
        d1 = s.register_folder(run_dir / 'results.tsv.vizhub', A, source=str(run_dir / 'results.tsv'))
        d2 = s.register_folder(self.data / 'other', A)
        c = run(s.add_combined(request(A, {'kind': 'crispr', 'title': 'Both', 'slides': [{'dataset': d1['id']}, {'dataset': d2['id']}]}, 'POST')))
        copy = run(s.add_from_library(request(B, {'key': f'combined:{c["id"]}'}, 'POST')))['dataset']
        rows = {p['title']: p for p in s.projects('crispr', request(B)) if p['id'] == copy['id']}
        self.assertEqual(len(rows['Screen 1']['reports']), 1)
        self.assertFalse(rows['Screen 1']['reportsEditable'])
        self.assertEqual(rows['Screen 2']['reports'], [])

    # ---- conversions stopped by a signal

    def job(self, s, cmd):
        import warnings
        warnings.simplefilter('ignore', ResourceWarning)  # run_job leaves the converter's stdout pipe to the collector
        timers = []
        s.threading = types.SimpleNamespace(Timer=lambda *a, **k: types.SimpleNamespace(start=lambda: timers.append(a)),
                                            Thread=__import__('threading').Thread)
        j = dict(id='j1', datasetId='x', owner=A['id'], ownerName='alice', source=str(self.data / 'x.h5ad'),
                 out=str(self.data / 'x.h5ad.vizhub'), type='h5ad', kind='singlecell', title='x', status='queued', progress=0,
                 message='Waiting', created=int(time.time()), cmd=cmd)
        s.jobs['j1'] = j
        return j, timers

    def test_killed_converter_fails_after_retries(self):
        s = self.load()
        j, timers = self.job(s, ['/bin/sh', '-c', 'echo started; kill -KILL $$'])
        for attempt in range(s.CRASH_RETRIES):
            s.run_job('j1')
            self.assertEqual(j['status'], 'queued')
            self.assertIn('SIGKILL', j['message'])
            j['status'] = 'queued'
        s.run_job('j1')
        self.assertEqual(j['status'], 'failed')
        self.assertIn('killed by SIGKILL 3 times', j['message'])
        self.assertEqual(len(timers), s.CRASH_RETRIES)

    def test_stopped_converter_resumes_without_fresh(self):
        s = self.load()
        cmd = ['/bin/sh', '-c', 'echo "@@progress 5 Reading"; kill -TERM $$', 'stub', '--title', '--fresh', '--fragment-workers', '8', '--fresh']
        j, timers = self.job(s, cmd)
        s.run_job('j1')
        self.assertEqual(j['status'], 'queued')  # interrupted: resumes, however often
        self.assertEqual(j['cmd'], cmd[:-1])  # past its first step: resumed from its own checkpoints
        saved = json.loads((s.STATE / 'jobs.json').read_text())['jobs'][0]
        self.assertEqual(saved['cmd'], cmd[:-1])
        for _ in range(4):
            s.run_job('j1')
            self.assertEqual(j['status'], 'queued')

    def test_fresh_kept_until_the_converter_has_started(self):
        s = self.load()
        cmd = ['/bin/sh', '-c', 'kill -TERM $$', 'stub', '--fragment-workers', '8', '--fresh']
        j, _ = self.job(s, cmd)
        s.run_job('j1')
        self.assertEqual(j['cmd'], cmd)

    # ---- responses

    def test_module_header_is_bounded(self):
        s = self.load()
        info = {'given': 2000, 'used': [f'GENE{i:05d}' for i in range(2000)], 'missing': [f'chr1:{i}-{i + 500}' for i in range(2000)],
                'converted': {f'ENSG{i:011d}.4': f'SYMBOL{i}' for i in range(2000)}, 'method': 'auc', 'k': 50}
        head = s.module_header(info)
        self.assertLessEqual(len(head), s.HEADER_BUDGET)
        got = json.loads(head)
        self.assertEqual((got['nUsed'], got['nMissing'], got['nConverted'], got['given']), (2000, 2000, 2000, 2000))
        self.assertTrue(got['used'] and isinstance(got['converted'], dict))


if __name__ == '__main__':
    unittest.main()
