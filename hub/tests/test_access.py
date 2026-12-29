"""What each kind of sign-in may delete or overwrite (server.py, "what the kind of sign-in may do"), over the whole app
(the sign-in middleware included) with a throwaway tree and sign-in store. Needs FastAPI (the hub's venv)."""

import asyncio
import contextlib
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
import unittest
import urllib.request
import warnings
from pathlib import Path
from unittest import mock

import test_server_fixes as base
from test_server_fixes import A, B, HUB, screen, slide

sys.path.insert(0, str(HUB))
AUTH = HUB.parent / 'auth' / 'sessions.py'
CANVAS = HUB.parent / 'genome-canvas' / 'server.py'
# A is alice's Home and B bob's; LAB is a manual workspace alice created, OPEN one nobody is known to have created
LAB = {'id': 'manual-' + 'c' * 18, 'name': 'Lab'}
OPEN = {'id': 'manual-' + 'd' * 18, 'name': 'Old'}
WORKSPACES = [dict(A, kind='home'), dict(B, kind='home'), dict(LAB, kind='manual', creator='alice'), dict(OPEN, kind='manual', creator=None)]
WHO = ('guest', 'alice', 'bob', 'carol', 'admin', 'internal', 'none')
UNLIMITED = {'admin', 'internal', 'none'}
# who made something (None: before accounts were recorded, or the access password), where: which THOR accounts it is
CONTENT = [('bob', A, {'alice', 'bob'}), (None, A, {'alice'}), ('bob', LAB, {'alice', 'bob'}), (None, LAB, {'alice'}),
           ('bob', OPEN, {'bob'}), (None, OPEN, set())]
TABLE = 'target\tgene\tlog2FC\tp_value\nT1\tG1\t1.0\t0.01\n'


def call(app, method, path, headers, body=None, client='127.0.0.1'):
    """One request to the ASGI app: (status, JSON or bytes)."""
    path, _, query = path.partition('?')
    raw = json.dumps(body).encode() if body is not None else b''
    scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1', 'method': method, 'path': path, 'raw_path': path.encode(),
             'root_path': '', 'scheme': 'http', 'query_string': query.encode(), 'client': (client, 1), 'server': ('x', 80),
             'headers': [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
    sent, asked = [], []

    async def receive():
        if asked:
            await asyncio.sleep(3600)
        asked.append(1)
        return {'type': 'http.request', 'body': raw, 'more_body': False}

    async def send(message):
        sent.append(message)
    asyncio.run(app(scope, receive, send))
    data = b''.join(m.get('body', b'') for m in sent if m['type'] == 'http.response.body')
    try:
        data = json.loads(data)
    except ValueError:
        pass
    return sent[0]['status'], data


@contextlib.contextmanager
def genome_canvas(root):
    """A real Genome Canvas in a process of its own, with the sign-in of <root>/auth-state: its address."""
    ready = Path(root) / 'canvas.json'
    (Path(root) / 'tracks').mkdir()
    process = subprocess.Popen(
        [sys.executable, '-B', str(CANVAS), '--host', '127.0.0.1', '--port', '0', '--ready-file', str(ready)],
        env=dict(os.environ, OMICS_CANVAS_AUTH=str(Path(root) / 'auth-state'), GENOME_CANVAS_LOCAL_MODE='',
                 GENOME_CANVAS_STATE_DIR=str(Path(root) / 'canvas-state'), GENOME_DATA_ROOTS=str(Path(root) / 'tracks')),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.time() + 30
        while not ready.exists():
            if process.poll() is not None or time.time() > deadline:
                raise RuntimeError('Genome Canvas did not start')
            time.sleep(0.05)
        yield 'http://127.0.0.1:{}'.format(json.loads(ready.read_text())['port'])
    finally:
        process.kill()
        process.wait()


@unittest.skipUnless(base.HAVE_FASTAPI and AUTH.is_file(), 'needs FastAPI (the hub venv) and ../auth')
class AccessTest(unittest.TestCase):
    def setUp(self):
        base.ServerTest.setUp(self)
        with mock.patch.dict(os.environ, {'OMICS_CANVAS_AUTH': str(self.root / 'state' / 'auth')}):
            self.s = base.ServerTest.load(self)
        store = self.s.SIGN_IN.store
        store.update_settings({'admins': ['root']})
        label = store.add_password('alice', 'a long access password')
        self.tokens = {'admin': store.create_session('root', 'account', True), 'alice': store.create_session('alice', 'account', True),
                       'bob': store.create_session('bob', 'account', True), 'carol': store.create_session('carol', 'account', True),
                       # the worst case: an access password whose name is an account's
                       'guest': store.create_session('alice', 'password', True, password_id=label)}
        # every file here belongs to who runs the tests: that is bob; alice, root and carol are others
        uids = {'bob': os.getuid(), 'alice': os.getuid() + 1, 'root': os.getuid() + 2, 'carol': os.getuid() + 3}
        self.s._workspaces.update(at=time.time() + 1e6, list=[dict(w) for w in WORKSPACES])  # as Genome Canvas tells the hub
        self.s.pwd = types.SimpleNamespace(getpwnam=lambda name: types.SimpleNamespace(pw_uid=uids[name]))
        self.s.enqueue = lambda jid: None  # conversions are run by the tests

    tearDown = base.ServerTest.tearDown

    def ask(self, who, method, path, body=None, ws=A):
        if who == 'none':  # sign-in not configured
            with mock.patch.object(self.s, 'SIGN_IN', None):
                return call(self.s.app, method, path, {'X-Vizhub-Workspace': ws['id'], 'X-Forwarded-For': '10.0.0.8'}, body)
        headers = {'X-Vizhub-Workspace': ws['id']}
        if who == 'internal':
            headers.update(self.s.SIGN_IN.internal_headers('hub'))
        else:
            headers.update({'X-Forwarded-For': '10.0.0.8', 'Cookie': f'{self.s.SIGN_IN_MODULE.COOKIE}={self.tokens[who]}'})
        return call(self.s.app, method, path, headers, body)

    # ---- the name of this server (auth/sessions.py server_label)

    def test_pages_and_refusals_name_this_server(self):
        (self.root / 'hub' / 'static').mkdir()
        for name in ('hub', 'viewer', 'crispr'):  # the build keeps the placeholder
            shutil.copy(HUB / 'web' / 'pages' / f'{name}.html', self.root / 'hub' / 'static')
        refusal = lambda: self.ask('guest', 'DELETE', f'/hub/api/datasets/{self.converted()[0]["id"]}?files=1')
        for name in ('THOR', 'BORDEAUX'):
            with self.subTest(name=name), mock.patch.dict(os.environ, {'VIZHUB_SERVER_LABEL': name}):
                home = self.ask('guest', 'GET', '/')[1].decode()
                self.assertIn(f"The lab's genomics tools on {name}: <b>", home)
                viewers = [self.ask('guest', 'GET', path)[1].decode() for path in ('/spatial/', '/crispr/')]
                for page in viewers:
                    self.assertIn(f'<html lang="en" data-server="{name}">', page)
                self.refused(refusal(), f'Sign in with your {name} account to delete files')
                for page in (home, *viewers):
                    self.assertNotIn('__SERVER__', page)
                    self.assertEqual('THOR' in page, name == 'THOR')
        with mock.patch.dict(os.environ, {'VIZHUB_SERVER_LABEL': '"><script>x'}):
            for path in ('/', '/spatial/'):
                page = self.ask('guest', 'GET', path)[1].decode()
                self.assertIn('&quot;&gt;&lt;script&gt;x', page)
                self.assertNotIn('"><script>x', page)

    # ---- calls from this machine that did not come through the gateway

    def test_calls_from_this_machine_need_a_signature(self):
        d, out = self.converted()
        name = self.s.SIGN_IN_MODULE.INTERNAL_HEADER
        signed = self.s.SIGN_IN.internal_headers('hub')
        self.assertEqual(self.s.SIGN_IN.service, 'hub')  # as server.py names itself
        gone = f'/hub/api/datasets/{d["id"]}?files=1'
        ws = {'X-Vizhub-Workspace': A['id']}
        for headers, client in (({}, '127.0.0.1'), ({name: 'garbage'}, '127.0.0.1'), ({name: signed[name][:-1]}, '127.0.0.1'),
                                ({name: '\xe9' * 75}, '127.0.0.1'), ({name: '1' * 100000}, '127.0.0.1'),
                                (self.s.SIGN_IN.internal_headers('genome-canvas'), '127.0.0.1'),  # what the hub sends there
                                (dict(signed, **{'X-Forwarded-For': '10.0.0.8'}), '127.0.0.1'), (signed, '10.0.0.8')):
            for method, path in (('GET', '/hub/api/datasets'), ('GET', '/hub/api/jobs'), ('GET', f'/hub/api/data/{d["id"]}/project.json'),
                                 ('POST', '/hub/api/library/hide'), ('DELETE', gone)):
                with self.subTest(method=method, path=path, headers=str(headers)[:80], client=client):
                    self.assertEqual(call(self.s.app, method, path, dict(ws, **headers), client=client)[0], 401)
        self.assertTrue(out.exists())
        self.assertIsNotNone(self.s.registry_get(d['id']))
        self.assertEqual(call(self.s.app, 'GET', '/hub/api/health', {})[0], 200)
        self.assertEqual(call(self.s.app, 'GET', '/hub/api/jobs', dict(ws, **signed)), (200, []))
        self.assertEqual(call(self.s.app, 'DELETE', gone, dict(ws, **signed))[0], 200)
        self.assertFalse(out.exists())

    def test_workspaces_come_from_a_genome_canvas_that_asks_for_sign_in(self):
        gate = self.s.SIGN_IN_MODULE.Gate(self.root / 'auth-state', 'hub')
        with genome_canvas(self.root) as address:
            cookie = f'{self.s.SIGN_IN_MODULE.COOKIE}={gate.store.create_session("alice", "account", True)}'
            urllib.request.urlopen(urllib.request.Request(f'{address}/api/workspaces', data=b'{"name": "Lab"}', headers={
                'Cookie': cookie, 'Content-Type': 'application/json'}), timeout=10).close()
            self.s.WORKSPACE_API = f'{address}/api/workspaces'
            with mock.patch.object(self.s, 'SIGN_IN', None):  # a hub that does not sign its call learns nothing
                self.s._workspaces.update(at=0.0, list=[])
                self.assertEqual(self.s.workspace_list(), [])
            with mock.patch.object(self.s, 'SIGN_IN', gate):
                lab = next(w for w in self.s.workspace_list() if w['name'] == 'Lab')
            self.assertEqual((lab['kind'], lab['creator']), ('manual', 'alice'))

    def test_the_signature_goes_to_genome_canvas_only(self):
        seen = []

        class Canvas(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get('X-Omics-Internal')))
                self.send_response(302 if self.path == '/api/workspaces' else 200)
                self.send_header('Location', '/elsewhere')
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')

            def log_message(self, *args):
                pass

        httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Canvas)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        address = f'http://127.0.0.1:{httpd.server_address[1]}'
        self.s.WORKSPACE_API = f'{address}/api/workspaces'
        self.s._workspaces.update(at=0.0)
        self.s.workspace_list()
        self.assertTrue(self.s._probe(f'{address}/health'))
        self.assertEqual([path for path, _ in seen], ['/api/workspaces', '/elsewhere', '/health'])
        self.assertTrue(self.s.SIGN_IN.key.signed(seen[0][1], 'genome-canvas'))
        self.assertEqual([value for _, value in seen[1:]], [None, None])
        with mock.patch.object(self.s, 'SIGN_IN', None):  # no sign-in: as before
            self.s._workspaces.update(at=0.0)
            self.s.workspace_list()
        self.assertEqual(seen[3], ('/api/workspaces', None))

    def converted(self, name='x.tsv', by=None, source=True):
        """A converted screen of workspace A, as the hub records it; `source` False: its source file is gone."""
        src = self.data / name
        src.write_text(TABLE)
        out = self.data / f'{name}.vizhub'
        screen(out, name)
        (out / 'vizhub.json').write_text(json.dumps(dict(self.s.detect.source_stamp(src), status='done', kind='crispr', version=9)))
        d = self.s.register_folder(out, A, source=str(src))
        if by:
            self.s.record_converter(out, by)
        if not source:
            src.unlink()
        return d, out

    def refused(self, answer, words):
        self.assertEqual(answer[0], 403, answer)
        self.assertIn(words, answer[1]['error'])

    # ---- files

    def flag(self, who, d):
        return next(x for x in self.ask(who, 'GET', '/hub/api/datasets')[1] if x['id'] == d['id'])['canDeleteFiles']

    def test_files_of_a_conversion(self):
        cases = [  # (name, convertedBy, source still there, who may delete the files)
            ('job.tsv', 'alice', False, {'admin', 'alice', 'internal', 'none'}),       # alice's by the job's record
            ('uid.tsv', None, True, {'admin', 'bob', 'internal', 'none'}),             # bob's by the source's owner
            ('both.tsv', 'alice', True, {'admin', 'alice', 'bob', 'internal', 'none'}),
            ('gone.tsv', None, False, {'admin', 'internal', 'none'}),                  # nobody's that can be told
        ]
        for name, by, source, may in cases:
            for who in ('guest', 'alice', 'bob', 'admin', 'internal', 'none'):
                with self.subTest(name=name, who=who):
                    d, out = self.converted(name, by, source)
                    self.assertEqual(self.flag(who, d), who in may)
                    answer = self.ask(who, 'DELETE', f'/hub/api/datasets/{d["id"]}?files=1')
                    if who in may:
                        self.assertEqual((answer[0], answer[1]['deletedFolder']), (200, str(out)))
                    else:
                        self.refused(answer, 'Sign in with your THOR account to delete files' if who == 'guest'
                                     else 'Only alice, who converted it, or an administrator' if by else 'or an administrator can delete')
                        self.assertTrue(out.exists())
                        self.assertEqual(self.ask(who, 'DELETE', f'/hub/api/datasets/{d["id"]}')[0], 200)  # off the list only
                    self.assertEqual(out.exists(), who not in may)
                    self.assertIsNone(self.s.registry_get(d['id']))

    def test_other_guards_stay(self):
        d, out = self.converted(by='alice')
        self.assertEqual(self.ask('alice', 'DELETE', f'/hub/api/datasets/{d["id"]}?files=1', ws=B)[0], 403)  # another workspace's
        self.s.register_folder(out, B)
        self.assertIsNone(self.ask('alice', 'DELETE', f'/hub/api/datasets/{d["id"]}?files=1')[1]['deletedFolder'])  # B shows it
        self.assertTrue(out.exists())
        slide(self.data / 'own', 'source data')
        d = self.s.register_folder(self.data / 'own', A)
        for who, status in (('bob', 403), ('admin', 400)):  # never source data
            self.assertEqual(self.ask(who, 'DELETE', f'/hub/api/datasets/{d["id"]}?files=1')[0], status)
        self.assertFalse(self.flag('admin', d))

    def test_a_folder_added_as_it_is_says_nothing_about_its_source(self):
        _, out = self.converted()
        self.s.registry['datasets'].clear()
        d = self.s.register_folder(out, A)  # source = the folder itself, written by the service account
        self.assertFalse(self.flag('bob', d))
        self.assertEqual(self.ask('bob', 'DELETE', f'/hub/api/datasets/{d["id"]}?files=1')[0], 403)

    def test_the_account_is_recorded_by_the_server(self):
        warnings.simplefilter('ignore', ResourceWarning)  # run_job leaves the converter's stdout pipe to the collector
        forged = {'user': 'alice', 'startedBy': 'alice', 'convertedBy': 'alice', 'account': 'alice'}
        for who, by in (('alice', 'alice'), ('guest', None), ('admin', 'root'), ('internal', None), ('none', None)):
            with self.subTest(who=who):
                src = self.data / f'{who}.tsv'
                src.write_text(TABLE)
                body = dict({'path': str(src), 'kind': 'crispr'}, **({} if who == 'alice' else forged))
                status, answer = self.ask(who, 'POST', '/hub/api/datasets', body)
                self.assertEqual(status, 200, answer)
                j = self.s.jobs[answer['job']['id']]
                self.assertEqual(j['startedBy'], by)
                out = self.data / f'{who}.tsv.vizhub'
                screen(out)
                j['cmd'] = ['/bin/true']
                self.s.run_job(j['id'])
                d = self.s.registry_get(j['datasetId'])
                self.assertEqual((j['status'], d.get('convertedBy')), ('done', by))
                # taken off the list and loaded again: still known
                self.s.remove_dataset(d['id'], base.request(A)) if who == 'none' else self.ask('admin', 'DELETE', f'/hub/api/datasets/{d["id"]}')
                self.assertEqual(self.s.register_folder(out, A).get('convertedBy'), by)
        # nor by naming an account or a source when deleting or editing
        d, out = self.converted(by='root', source=False)
        d['owner'] = B['id']
        mine = self.data / 'mine.tsv'
        mine.write_text(TABLE)
        self.assertEqual(self.ask('bob', 'PATCH', f'/hub/api/datasets/{d["id"]}', {'convertedBy': 'bob', 'source': str(mine)}, B)[0], 200)
        answer = self.ask('bob', 'DELETE', f'/hub/api/datasets/{d["id"]}?files=1&user=root&source={mine}', {'user': 'root', 'source': str(mine)}, B)
        self.assertEqual(answer[0], 403)
        self.assertTrue(out.exists())

    def convert(self, who, name, ws=A, finish=True, **body):
        """`who` converts a source; `finish` False: interrupted, its record cleared. Returns the job (or the refusal)."""
        warnings.simplefilter('ignore', ResourceWarning)
        src, out = self.data / name, self.data / f'{name}.vizhub'
        status, answer = self.ask(who, 'POST', '/hub/api/datasets', dict({'path': str(src), 'kind': 'crispr'}, **body), ws)
        if status != 200:
            return status
        self.assertNotIn('again', answer['job'])
        j = self.s.jobs[answer['job']['id']]
        stamp = self.s.detect.source_stamp(src)
        manifest = json.dumps(dict(stamp, status='done' if finish else 'running', kind='crispr', version=9))
        (out / '.checkpoint').mkdir(parents=True, exist_ok=True)
        (out / 'vizhub.json').write_text(manifest)
        if finish:
            screen(out, name)
            shutil.rmtree(out / '.checkpoint')
            j['cmd'] = ['/bin/true']
            self.s.run_job(j['id'])
            self.assertEqual(j['status'], 'done')
        else:
            (out / '.checkpoint' / 'source.json').write_text(json.dumps(stamp))
            del self.s.jobs[j['id']]
        return j

    def test_converting_again_never_takes_over(self):
        for by in ('alice', None):
            for ws in (A, B):
                for tries in ([True], [False, True], [False, False, True]):  # at once, or after interrupted attempts
                    for who in ('bob', 'alice') if by else ('bob',):  # the source's owner, the converter
                        with self.subTest(by=by, ws=ws['name'], tries=tries, who=who):
                            d, out = self.converted(by=by)
                            for x in ('carol', 'guest') if by else ('carol', 'guest', 'alice'):  # nobody else replaces it
                                self.assertEqual(self.convert(x, 'x.tsv', ws, reconvert=True), 403)
                            for k, finish in enumerate(tries):
                                self.convert(who, 'x.tsv', ws, finish, reconvert=k == 0)
                            for x in [x for x in self.s.registry['datasets'] + self.s.library['entries'] if x['root'] == str(out)]:
                                self.assertEqual(x.get('convertedBy'), by)
                            self.assertEqual(self.flag('carol', d), False)
                            self.assertEqual(self.flag('alice', d), by == 'alice')
                            self.assertEqual(self.ask('carol', 'DELETE', f'/hub/api/datasets/{d["id"]}?files=1')[0], 403)
                            self.s.registry['datasets'].clear()
                            self.s.library['entries'].clear()
                            self.s.library['finished'].clear()
                            shutil.rmtree(out)

    def test_an_unregistered_folder_converted_again(self):
        _, out = self.converted()  # finished, but in no list (e.g. converted by hand)
        self.s.registry['datasets'].clear()
        self.s.library['entries'].clear()
        self.assertEqual(self.convert('alice', 'x.tsv', reconvert=True), 403)
        self.convert('bob', 'x.tsv', finish=False, reconvert=True)
        j = self.convert('bob', 'x.tsv')
        self.assertNotIn('convertedBy', self.s.registry_get(j['datasetId']))
        # the folder deleted since: a new conversion, by who starts it
        self.assertEqual(self.ask('admin', 'DELETE', f'/hub/api/datasets/{j["datasetId"]}?files=1')[1]['deletedFolder'], str(out))
        j = self.convert('alice', 'x.tsv')
        self.assertEqual(self.s.registry_get(j['datasetId'])['convertedBy'], 'alice')
        self.assertEqual(self.s.library['finished'], [])

    def test_the_access_password_erases_no_converter(self):
        d, out = self.converted(by='alice')
        self.assertEqual(self.convert('guest', 'x.tsv', reconvert=True), 403)
        self.convert('alice', 'x.tsv', finish=False, reconvert=True)
        self.convert('guest', 'x.tsv')  # finishes it
        self.assertEqual([x['convertedBy'] for x in (d, *self.s.library['entries'])], ['alice', 'alice'])
        # an interrupted first conversion: whoever finishes it, nobody when that cannot be told
        for who, by in (('guest', None), ('bob', 'bob')):
            (self.data / f'{who}.tsv').write_text(TABLE)
            self.convert('alice', f'{who}.tsv', finish=False)
            j = self.convert(who, f'{who}.tsv')
            self.assertEqual(self.s.registry_get(j['datasetId']).get('convertedBy'), by)

    # ---- overwriting

    def test_convert_again(self):
        self.converted('done.tsv')
        path = str(self.data / 'done.tsv')
        again = {'path': path, 'kind': 'crispr', 'reconvert': True}
        self.refused(self.ask('guest', 'POST', '/hub/api/datasets', again), 'Sign in with your THOR account to convert')
        self.assertEqual(self.s.jobs, {})
        with open(path, 'a') as f:  # the source changed since: converting it replaces the earlier conversion too
            f.write('T2\tG2\t1.0\t0.01\n')
        self.refused(self.ask('guest', 'POST', '/hub/api/datasets', {'path': path, 'kind': 'crispr'}), 'THOR account')
        self.assertIn('THOR account', self.ask('guest', 'GET', f'/hub/api/inspect?path={path}')[1]['output']['locked'])
        self.refused(self.ask('alice', 'POST', '/hub/api/datasets', again), 'Only the owner of the source file or an administrator can convert')
        self.assertIn('Only the owner', self.ask('alice', 'GET', f'/hub/api/inspect?path={path}')[1]['output']['locked'])
        self.assertNotIn('locked', self.ask('bob', 'GET', f'/hub/api/inspect?path={path}')[1]['output'])
        for who in ('bob', 'admin', 'internal', 'none'):
            self.assertIn('job', self.ask(who, 'POST', '/hub/api/datasets', again)[1])
            self.s.jobs.clear()

    def test_an_interrupted_conversion_continues(self):
        src = self.data / 'part.tsv'
        src.write_text(TABLE)
        out = self.data / 'part.tsv.vizhub'
        (out / '.checkpoint').mkdir(parents=True)
        (out / 'vizhub.json').write_text('{"status": "running"}')
        (out / '.checkpoint' / 'source.json').write_text(json.dumps(self.s.detect.source_stamp(src)))
        body = {'path': str(src), 'kind': 'crispr'}
        self.refused(self.ask('guest', 'POST', '/hub/api/datasets', dict(body, reconvert=True)), 'THOR account')  # "Start over"
        self.assertNotIn('locked', self.ask('guest', 'GET', f'/hub/api/inspect?path={src}')[1]['output'])
        status, answer = self.ask('guest', 'POST', '/hub/api/datasets', body)
        self.assertEqual(status, 200)
        self.assertNotIn('--fresh', self.s.jobs[answer['job']['id']]['cmd'])
        self.assertEqual(self.ask('guest', 'POST', f'/hub/api/jobs/{answer["job"]["id"]}/cancel')[1]['status'], 'cancelled')

    def test_adding_again_keeps_the_name(self):
        d, out = self.converted()
        d['title'] = 'Named by alice'
        for path in (out, self.data / 'x.tsv'):
            self.assertEqual(self.ask('guest', 'POST', '/hub/api/datasets', {'path': str(path), 'title': 'Mine', 'kind': 'crispr'})[0], 200)
            self.assertEqual(d['title'], 'Named by alice')
        self.ask('bob', 'POST', '/hub/api/datasets', {'path': str(out), 'title': 'Again'})
        self.assertEqual(d['title'], 'Named by alice')
        self.ask('alice', 'POST', '/hub/api/datasets', {'path': str(out), 'title': 'Again'})
        self.assertEqual(d['title'], 'Again')

    def test_datasets_library_jobs_and_reports(self):
        page = self.data / 'r.html'
        page.write_text('<title>R</title>')
        slide(self.data / 'p' / 's1', 'one')
        (self.data / 'p' / 'project.json').write_text(json.dumps(dict(title='P', slides=[dict(id='s1', title='one')])))
        project = self.s.register_folder(self.data / 'p', A)
        for who in ('guest', 'alice', 'admin', 'internal', 'none'):
            with self.subTest(who=who):
                self.s.reports.clear()
                d, out = self.converted(by='alice')
                key = str(out)
                self.s.jobs['j1'] = dict(id='j1', owner=A['id'], status='failed', created=1, out='', source='')
                picks = [dict(dataset=project['id'], slide='s1', title='one')]
                calls = [('PATCH', f'/hub/api/datasets/{d["id"]}', {'title': 'Renamed'}),
                         ('PATCH', f'/hub/api/datasets/{project["id"]}', {'slides': picks}),
                         ('POST', f'/hub/api/datasets/{project["id"]}/restore', None),
                         ('DELETE', f'/hub/api/datasets/{d["id"]}/reports?path={page}', None),
                         ('POST', '/hub/api/library/hide', {'key': key}), ('DELETE', '/hub/api/jobs/j1', None)]
                link = {'path': str(page), 'title': 'Report'}
                self.assertEqual(self.ask(who, 'POST', f'/hub/api/datasets/{d["id"]}/reports', link)[0], 200)  # adding is open to all
                for method, path, body in calls:
                    answer = self.ask(who, method, path, body)
                    if who == 'guest':
                        self.refused(answer, 'Sign in with your THOR account to ')
                    else:
                        self.assertEqual(answer[0], 200, (path, answer))
                if who == 'guest':
                    self.refused(self.ask(who, 'POST', f'/hub/api/datasets/{d["id"]}/reports', dict(link, title='Other')), 'linked already')
                    self.assertEqual(self.s.reports[str(out)]['add'], [link])
                    self.assertEqual(d['title'], 'x.tsv')
                self.assertEqual('j1' in self.s.jobs, who == 'guest')
                combined = {'kind': 'spatial', 'title': 'Both', 'slides': picks}
                self.assertEqual(self.ask(who, 'POST', '/hub/api/combined', combined)[0], 200)
                self.assertEqual(self.ask(who, 'DELETE', f'/hub/api/datasets/{d["id"]}')[0], 200)

    def test_module_scores(self):
        import numpy as np
        slide(self.data / 's', 'S')
        d = self.s.register_folder(self.data / 's', A)
        at = f'/hub/api/module-scores?base=/hub/api/data/{d["id"]}'
        matrix = types.SimpleNamespace(key='rna')
        info = {'given': 1, 'used': ['A'], 'missing': [], 'converted': {}}
        self.s.module_matrix = lambda folder, assay: matrix
        self.s.module_genes = lambda matrix, body: ([0], info)
        self.s.MODULES.ranks = lambda folder, matrix: matrix
        self.s.module_values = lambda matrix, ranks, idx, method: (np.zeros(3), {'method': 'auc'})
        body = {'base': f'/hub/api/data/{d["id"]}', 'name': 'SMC', 'genes': 'A'}
        saved = self.ask('guest', 'POST', '/hub/api/module-scores', body)[1]
        self.refused(self.ask('guest', 'POST', '/hub/api/module-scores', dict(body, name='smc')), 'THOR account to replace the score')
        self.refused(self.ask('guest', 'DELETE', f'{at}&id={saved["id"]}'), 'THOR account to delete a saved score')
        self.assertEqual([x['id'] for x in self.ask('guest', 'GET', at)[1]], [saved['id']])
        for who in ('alice', 'admin', 'internal', 'none'):
            status, again = self.ask(who, 'POST', '/hub/api/module-scores', body)
            self.assertEqual((status, len(self.ask(who, 'GET', at)[1])), (200, 1))
            self.assertEqual(self.ask(who, 'DELETE', f'{at}&id={again["id"]}')[0], 200)
        forged = dict(body, account='carol', owner='carol')
        for maker, ws, own in CONTENT:
            for who in WHO:
                with self.subTest(maker=maker, ws=ws['name'], who=who):
                    may = who in own | UNLIMITED
                    saved = self.ask(maker or 'guest', 'POST', '/hub/api/module-scores', forged, ws)[1]
                    self.assertNotIn('account', saved)
                    listed = self.ask(who, 'GET', at, ws=ws)[1]
                    self.assertEqual([(x['mayEdit'], 'account' in x) for x in listed], [(may, False)])
                    self.assertFalse(any(x['mayEdit'] for x in self.ask(who, 'GET', at, ws=B)[1]))  # seen from another workspace
                    self.allowed(who, may, self.ask(who, 'POST', '/hub/api/module-scores', dict(body, name='smc'), ws), maker, ws)
                    status, other = self.ask(who, 'POST', '/hub/api/module-scores', dict(body, name='Other'), ws)  # another name
                    self.assertEqual(status, 200)
                    self.assertEqual(self.ask('admin', 'DELETE', f'{at}&id={other["id"]}', ws=ws)[0], 200)
                    x = self.ask(who, 'GET', at, ws=ws)[1][0]
                    self.assertEqual(self.s.MODULES.saved(self.data / 's')[0]['account'], maker)  # replaced: still its maker's
                    self.allowed(who, may, self.ask(who, 'DELETE', f'{at}&id={x["id"]}', ws=ws), maker, ws)
                    self.assertEqual(self.ask('admin', 'GET', at)[1] == [], may)
                    if not may:
                        self.ask('admin', 'DELETE', f'{at}&id={x["id"]}', ws=ws)

    # ---- what a THOR account may change: what it made, or what is in its own workspace

    def allowed(self, who, may, answer, maker, ws):
        if may:
            return self.assertEqual(answer[0], 200, answer)
        if who == 'guest':
            return self.refused(answer, 'Sign in with your THOR account to ')
        names = [*([maker] if maker else []), *{A['id']: ['alice'], LAB['id']: ['the creator of workspace Lab']}.get(ws['id'], [])]
        self.refused(answer, f'Only {", ".join(names) + " or " if names else ""}an administrator can ')

    def project(self, maker, ws):
        """An edited project added to `ws` by `maker` (None: the access password), its dataset and shared entry anew."""
        self.s.registry['datasets'].clear()
        self.s.library['entries'].clear()
        for x in ('s1', 's2'):
            slide(self.data / 'p' / x, x)
        (self.data / 'p' / 'project.json').write_text(json.dumps(dict(title='P', slides=[dict(id=x, title=x) for x in ('s1', 's2')])))
        body = {'path': str(self.data / 'p'), 'title': 'P', 'account': 'carol', 'owner': 'carol'}
        status, answer = self.ask(maker or 'guest', 'POST', '/hub/api/datasets', body, ws)
        self.assertEqual(status, 200, answer)
        self.assertNotIn('account', answer['datasets'][0])
        return self.s.registry_get(answer['datasets'][0]['id'])

    def test_a_dataset_and_its_shared_entry(self):
        for maker, ws, own in CONTENT:
            for who in WHO:
                with self.subTest(maker=maker, ws=ws['name'], who=who):
                    may, d = who in own | UNLIMITED, self.project(maker, ws)
                    self.assertEqual(d.get('account'), maker)
                    at, picks = f'/hub/api/datasets/{d["id"]}', [dict(dataset=d['id'], slide='s2')]
                    listed = self.ask(who, 'GET', '/hub/api/datasets', ws=ws)[1][0]
                    self.assertEqual((listed['mayEdit'], 'account' in listed), (may, False))
                    shared = self.ask(who, 'GET', '/hub/api/library', ws=ws)[1][0]
                    self.assertEqual((shared['mayHide'], 'account' in shared), (may, False))
                    self.allowed(who, may, self.ask(who, 'PATCH', at, {'title': 'Q', 'description': 'q', 'account': who}, ws), maker, ws)
                    self.ask(who, 'POST', '/hub/api/datasets', {'path': str(self.data / 'p'), 'title': 'R'}, ws)  # added again
                    entry = self.s.library['entries'][0]
                    self.assertEqual((d['title'], entry['title']), ('R', 'R') if may else ('P', 'P'))
                    self.allowed(who, may, self.ask(who, 'PATCH', at, {'slides': picks}, ws), maker, ws)
                    if not may:
                        self.assertEqual(self.ask('admin', 'PATCH', at, {'slides': picks}, ws)[0], 200)
                    self.allowed(who, may, self.ask(who, 'POST', at + '/restore', ws=ws), maker, ws)
                    self.allowed(who, may, self.ask(who, 'POST', '/hub/api/library/hide', {'key': entry['key']}, ws), maker, ws)
                    self.assertEqual(bool(entry.get('hidden')), may)
                    self.assertEqual(d.get('account'), maker)
                    self.assertEqual(self.ask(who, 'DELETE', at, ws=ws)[0], 200)  # off the list: everyone, as before
                    # added again by someone it is not: their own record, the shared entry keeps its name
                    self.ask(who, 'POST', '/hub/api/datasets', {'path': str(self.data / 'p'), 'title': 'Mine'}, ws)
                    self.assertEqual(self.s.registry['datasets'][0]['title'], 'Mine')
                    if who in ('carol', 'bob') and not may:
                        self.s.library_sync(force=True)
                        self.assertEqual(entry['title'], 'P')

    def test_a_combined_dataset(self):
        for maker, ws, own in CONTENT:
            for who in WHO:
                with self.subTest(maker=maker, ws=ws['name'], who=who):
                    may, d = who in own | UNLIMITED, self.project(None, ws)
                    picks = [dict(dataset=d['id'], slide=x) for x in ('s1', 's2')]
                    body = {'kind': d['kind'], 'title': 'Both', 'slides': picks, 'account': 'carol'}
                    c = self.ask(maker or 'guest', 'POST', '/hub/api/combined', body, ws)[1]
                    self.assertNotIn('account', c)
                    self.allowed(who, may, self.ask(who, 'PATCH', f'/hub/api/datasets/{c["id"]}', {'title': 'Mine', 'slides': picks[:1]}, ws), maker, ws)
                    entry = next(e for e in self.s.library['entries'] if e.get('combined'))
                    self.assertEqual((entry['title'], len(entry['slides'])), ('Mine', 1) if may else ('Both', 2))
                    # a copy of it in one's own workspace is one's own
                    copy = self.ask('bob', 'POST', '/hub/api/library/add', {'key': entry['key']}, B)[1]['dataset']
                    self.assertEqual(self.ask('bob', 'PATCH', f'/hub/api/datasets/{copy["id"]}', {'title': 'Copy'}, B)[0], 200)

    def test_conversion_records(self):
        for maker, ws, own in CONTENT:
            for who in WHO:
                with self.subTest(maker=maker, ws=ws['name'], who=who):
                    may = who in own | UNLIMITED
                    self.s.jobs['j'] = dict(id='j', owner=ws['id'], status='queued', created=1, out='', source='', kind='crispr', startedBy=maker)
                    listed = self.ask(who, 'GET', '/hub/api/jobs', ws=ws)[1][0]
                    self.assertEqual((listed['mayEdit'], listed['mayStop']), (may, may or who == 'guest'))
                    answer = self.ask(who, 'POST', '/hub/api/jobs/j/cancel', ws=ws)
                    self.allowed(who, may or who == 'guest', answer, maker, ws)  # the access password: as before
                    self.assertEqual(self.s.jobs['j']['status'], 'cancelled' if may or who == 'guest' else 'queued')
                    self.s.jobs['j']['status'] = 'failed'
                    self.allowed(who, may, self.ask(who, 'DELETE', '/hub/api/jobs/j', ws=ws), maker, ws)
                    self.assertEqual('j' in self.s.jobs, not may)

    def test_an_interrupted_conversion_is_continued_by_its_own(self):
        path = str(self.data / 'part.tsv')
        cases = [  # (began by, in, who may continue it, who may start over); bob owns every source here
            ('alice', OPEN, {'alice', 'bob'}, {'alice', 'bob'}), ('alice', B, {'alice', 'bob'}, {'alice', 'bob'}),
            ('carol', LAB, {'alice', 'bob', 'carol'}, {'alice', 'bob', 'carol'}),  # nothing finished there: LAB's creator too
            ('guest', OPEN, {'bob'}, {'bob'})]
        for began, ws, carry_on, start_over in cases:
            for who in WHO:
                with self.subTest(began=began, ws=ws['name'], who=who):
                    shutil.rmtree(path + '.vizhub', ignore_errors=True)
                    Path(path).write_text(TABLE)
                    self.convert(began, 'part.tsv', ws, finish=False)
                    out = self.ask(who, 'GET', f'/hub/api/inspect?path={path}')[1]['output']
                    may = who in carry_on | UNLIMITED | {'guest'}
                    self.assertEqual(('locked' in out, out['mayReplace']), (not may, who in start_over | UNLIMITED))
                    for reconvert, may in ((True, who in start_over | UNLIMITED), (False, may)):
                        answer = self.ask(who, 'POST', '/hub/api/datasets', {'path': path, 'kind': 'crispr', 'reconvert': reconvert, 'account': began})
                        self.assertEqual(answer[0], 200 if may else 403, answer)
                        self.s.jobs.clear()
                        if not may:
                            self.assertIn('THOR account' if who == 'guest' else 'the owner of the source file or an administrator', answer[1]['error'])
                        self.s.library['started'] = {path + '.vizhub': {'account': None if began == 'guest' else began, 'owner': ws['id']}}
        # an attempt to convert a finished one again: continued by whoever has the dataset in their workspace, never started over
        d, out = self.converted(by='carol')
        self.convert('carol', 'x.tsv', OPEN, finish=False, reconvert=True)
        self.assertEqual(self.ask('alice', 'POST', '/hub/api/datasets', {'path': d['source'], 'kind': 'crispr', 'reconvert': True})[0], 403)
        self.convert('alice', 'x.tsv')
        self.assertEqual(d['convertedBy'], 'carol')
        self.assertNotIn(str(out), self.s.library['started'])

    def test_reports(self):
        page, found = self.data / 'r.html', self.data / 'm' / 'report' / 'GeneProgramExplorer.html'
        found.parent.mkdir(parents=True)
        for p in (page, found):
            p.write_text('<title>R</title>')
        # (linked by, converted by, in, who may unlink it, who may hide the found one); bob owns every source here
        cases = [('bob', None, A, {'bob'}, set()), (None, None, A, set(), set()), ('bob', 'alice', A, {'alice', 'bob'}, {'alice'}),
                 (None, 'alice', A, {'alice'}, {'alice'}), (None, 'alice', OPEN, set(), set()), (None, None, B, {'bob'}, {'bob'}),
                 ('carol', None, B, {'bob', 'carol'}, {'bob'})]
        for maker, by, ws, own, hide in cases:
            for who in WHO:
                with self.subTest(maker=maker, by=by, ws=ws['name'], who=who):
                    self.s.registry['datasets'].clear()
                    self.s.library['entries'].clear()
                    self.s.reports.clear()
                    d, _ = self.converted(by=by)
                    d['owner'] = ws['id']
                    at = f'/hub/api/datasets/{d["id"]}/reports'
                    link = {'path': str(page), 'title': 'Report', 'account': 'carol'}
                    self.assertEqual(self.ask(maker or 'guest', 'POST', at, link, ws)[0], 200)
                    may, hides = who in own | UNLIMITED, who in hide | UNLIMITED
                    listed = {x['path']: x for x in self.ask(who, 'GET', at, ws=ws)[1]}
                    self.assertEqual({p: x['mayRemove'] for p, x in listed.items()}, {str(page): may, str(found): hides})
                    self.assertFalse(any('account' in x for x in listed.values()))
                    self.assertEqual(self.ask(who, 'POST', at, dict(link, title='New'), ws)[0], 200 if may else 403)
                    self.assertEqual(self.s.reports[d['root']]['add'][0]['title'], 'New' if may else 'Report')
                    self.assertEqual(self.ask(who, 'DELETE', f'{at}?path={page}', ws=ws)[0], 200 if may else 403)
                    self.assertEqual(self.ask(who, 'DELETE', f'{at}?path={found}', ws=ws)[0], 200 if hides else 403)
                    # linking the found page oneself and unlinking it does not hide it from the others
                    if who != 'guest':
                        self.assertEqual(self.ask(who, 'POST', at, {'path': str(found)}, ws)[0], 200)
                        self.assertEqual(self.ask(who, 'DELETE', f'{at}?path={found}', ws=ws)[0], 200)
                        self.assertEqual(str(found) in [x['path'] for x in self.ask(who, 'GET', at, ws=ws)[1]], not hides)

    def test_genome_canvas_unreachable(self):
        self.s._workspaces.update(at=0, list=[])  # never answered (workspaceApi: nobody listens there)
        d = self.s.register_folder(self.converted()[1], A)
        at = f'/hub/api/datasets/{d["id"]}'
        self.assertEqual(self.ask('alice', 'PATCH', at, {'title': 'Q'})[0], 403)  # whose workspace it is cannot be told
        self.assertEqual(self.ask('alice', 'GET', '/hub/api/datasets')[1][0]['mayEdit'], False)
        self.assertEqual(self.ask('admin', 'PATCH', at, {'title': 'Q'})[0], 200)
        d['account'] = 'alice'
        self.assertEqual(self.ask('alice', 'PATCH', at, {'title': 'R'})[0], 200)  # what she made is still hers
        # it answered before: who a workspace belongs to does not change, the last list is used
        del d['account']
        self.s._workspaces.update(at=0, list=[dict(w) for w in WORKSPACES])
        self.assertEqual(self.ask('alice', 'PATCH', at, {'title': 'S'})[0], 200)
        # a Genome Canvas from before it told who created a workspace
        self.s._workspaces.update(at=time.time() + 1e6, list=[{k: v for k, v in w.items() if k != 'creator'} for w in WORKSPACES])
        d['owner'] = LAB['id']
        self.assertEqual(self.ask('alice', 'PATCH', at, {'title': 'T'}, LAB)[0], 403)

    def test_the_pages_are_not_told_who_created_a_workspace(self):
        self.assertEqual(self.ask('alice', 'GET', '/hub/api/summary', ws=LAB)[1]['workspace'], dict(LAB, kind='manual'))


if __name__ == '__main__':
    unittest.main()
