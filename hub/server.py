#!/usr/bin/env python3
"""Omics Canvas: the landing page at :8892/ (the gateway's root; /hub/ redirects there), the ATHENA-style spatial and single-cell
viewers (/spatial/, /single-cell/) and Perturb viewer (/crispr/), and the API behind them.

Datasets are found on /nfs with the file browser. Files already in the ATHENA viewer format are
registered as they are; anything else (h5ad, rds, 10x h5, loom, Xenium bundles, CRISPR result tables)
is converted by converters/convert.py in a background job (progress shown in the hub) into
<source>.vizhub/ next to the source, then registered. The registry is state/registry.json.

Run: venv/bin/python server.py   (the Apache gateway on :8892 proxies /hub/, /spatial/, /single-cell/, /crispr/ here)
"""
import hashlib
import importlib.util
import json
import os
import posixpath
import pwd
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from collections import deque
from html import escape
from pathlib import Path
from stat import S_ISREG
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.concurrency import run_in_threadpool

HERE = Path(__file__).resolve().parent
VIZHUB = HERE.parent
STATE = VIZHUB / 'state'
STATIC = HERE / 'static'
sys.path.insert(0, str(HERE / 'converters'))
import detect  # noqa: E402
import expression  # noqa: E402
import numpy as np  # noqa: E402
import module_score  # noqa: E402
import program_reports  # noqa: E402

CONFIG = json.loads((HERE / 'config.json').read_text())
ROOTS = [dict(label=r['label'], path=os.path.normpath(r['path'])) for r in CONFIG['roots']]
PYTHON = str(HERE / 'venv' / 'bin' / 'python')
KIND_PATH = {'spatial': 'spatial', 'singlecell': 'single-cell', 'crispr': 'crispr'}
KIND_NAME = {'spatial': 'Spatial viewer', 'singlecell': 'Single-cell viewer', 'crispr': 'Perturb viewer'}


def _sessions():
    """../auth/sessions.py: the sign-in (SIGN_IN, below) and the name of this server (server_label)."""
    spec = importlib.util.spec_from_file_location('omics_canvas_sessions', str(VIZHUB / 'auth' / 'sessions.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SIGN_IN_MODULE = _sessions()
server_label = SIGN_IN_MODULE.server_label

STATE.mkdir(parents=True, exist_ok=True)
(STATE / 'jobs').mkdir(exist_ok=True)
lock = threading.RLock()


# ----------------------------------------------------------------- persistence

def _load(name, default):
    try:
        return json.loads((STATE / name).read_text())
    except Exception:
        return default


def _save(name, obj):
    tmp = STATE / f'.{name}.tmp'
    tmp.write_text(json.dumps(obj, indent=1))
    tmp.replace(STATE / name)


registry = _load('registry.json', {'datasets': []})
jobs = {j['id']: j for j in _load('jobs.json', {'jobs': []})['jobs']}
interrupted = []
for j in sorted(jobs.values(), key=lambda j: j['created']):  # cut off by a restart: resumed below from their checkpoints
    if j['status'] in ('queued', 'running') and j.get('cmd'):
        counted = j['status'] == 'queued' and str(j.get('message', '')).startswith('Interrupted')
        j.update(status='queued', resumes=j.get('resumes', 0) + (0 if counted else 1), message=f'Resuming after a restart of the hub or {server_label()}')
        interrupted.append(j['id'])


def save_registry():
    with lock:
        _save('registry.json', registry)


def save_jobs():
    with lock:
        _save('jobs.json', {'jobs': sorted(jobs.values(), key=lambda j: j['created'])[-200:]})


# ----------------------------------------------------------------- workspaces
# The hub uses Genome Canvas's password-free workspaces (one per /home user, plus named ones) as owners:
# every dataset and conversion belongs to the workspace that added it, and only that workspace lists,
# renames or removes it. The pages send the workspace selected in Genome Canvas as X-Vizhub-Workspace.
# Like Genome Canvas this separates people's lists; it is not access control (links open for everyone).

WORKSPACE_API = CONFIG.get('workspaceApi', 'http://127.0.0.1:8000/api/workspaces')
_workspaces = {'at': 0.0, 'list': []}


def workspace_list():
    if time.time() - _workspaces['at'] > 30:
        try:
            ask = urllib.request.Request(WORKSPACE_API)
            for name, value in (SIGN_IN.internal_headers('genome-canvas') if SIGN_IN else {}).items():
                ask.add_unredirected_header(name, value)  # shows Genome Canvas that the hub is asking
            with urllib.request.urlopen(ask, timeout=3) as r:
                _workspaces.update(at=time.time(), list=json.load(r).get('workspaces') or [])
        except Exception:
            pass  # Genome Canvas down: keep the last list
    return _workspaces['list']


def workspace_of(request: Request, required=True):
    wid = request.headers.get('x-vizhub-workspace', '').strip()
    ws = next((w for w in workspace_list() if w['id'] == wid), None) if wid else None
    if not ws and wid and not workspace_list() and re.fullmatch(r'(home|manual)-[0-9a-f]{18}', wid):
        ws = {'id': wid, 'name': wid}  # Genome Canvas unreachable: trust a well-formed id
    if not ws and required:
        raise HTTPException(409, 'Choose your workspace first (the same one you use in Genome Canvas)')
    return ws


def own(d, ws):
    return bool(ws) and d.get('owner') == ws['id']


def require_owner(d, ws):
    if not own(d, ws):
        raise HTTPException(403, f'“{d["title"]}” belongs to workspace {d.get("ownerName") or "?"}; only that workspace can change it')


# ----------------------------------------------------------------- what the kind of sign-in may do
# Workspaces separate lists, they are not access control: anyone signed in can choose any of them. What is destroyed
# goes by the sign-in (the owner's rule, 2026-12-22): the shared access password deletes and overwrites nothing (it may
# add, and take a dataset off a list); a THOR account only what is its own; administrators everything. Without sign-in
# nothing is limited. Its own: what it made (`account`, recorded here from the sign-in, never from a request; a job's
# `startedBy`), what is in its own workspace (its Home, a manual one it created), and for converted files own_conversion.

def signed_in_as(request: Request):
    """'open' (no sign-in configured), 'internal', 'admin', 'account' (THOR) or 'password' (the shared access password)."""
    if SIGN_IN is None:
        return 'open'
    who = getattr(request.state, 'identity', None) or {}  # set by require_sign_in
    if who.get('admin'):
        return 'admin'
    return who['method'] if who.get('method') in ('account', 'internal') else 'password'


def may_change(request: Request):
    return signed_in_as(request) != 'password'


def account_of(request: Request):
    """The THOR account signed in; None for the access password (whatever its label), internal calls and no sign-in."""
    who = getattr(request.state, 'identity', None) or {}
    return who.get('user') if SIGN_IN is not None and who.get('method') == 'account' else None


def own_workspace(user, ws):
    """Whether workspace `ws` is THOR account `user`'s: its Home, or a manual one it created. Genome Canvas tells the hub
    (only) who created it; a workspace it has not told about is nobody's."""
    return bool(user and ws) and (ws.get('name') if ws.get('kind') == 'home' else ws.get('creator')) == user


def owns(user, x, ws=None):
    """Whether `x` (a dataset, shared entry, score, conversion …) is THOR account `user`'s; `ws`: the workspace it is in."""
    if not user:
        return False
    return user in (x.get('account'), x.get('startedBy')) \
        or own_workspace(user, ws or next((w for w in workspace_list() if w['id'] == x.get('owner')), None))


def unlimited(request: Request):
    return signed_in_as(request) in ('open', 'internal', 'admin')


def may_edit(request: Request, x, ws=None):
    """Whether this person may delete, rename or replace `x`."""
    return unlimited(request) or owns(account_of(request), x, ws)


def require_own(request: Request, x, action, ws=None):
    require_account(request, action)
    if not may_edit(request, x, ws):
        maker, who = x.get('account') or x.get('startedBy'), []
        ws = ws or {}
        if maker:
            who.append(maker)
        if ws.get('kind') == 'home' and ws['name'] != maker:
            who.append(ws['name'])
        elif ws.get('creator') and ws['creator'] != maker:
            who.append(f'the creator of workspace {ws["name"]}')
        raise HTTPException(403, only(who, action))


def only(who, action):
    return f'Only {", ".join(who) + " or " if who else ""}an administrator can {action}'


def generated(d):
    """Whether the dataset's folder is one the hub writes (never source data)."""
    root = Path(d['root'])
    return not d.get('combined') and (root.name.endswith(detect.OUTPUT_SUFFIX) or STATE in root.parents)


def own_conversion(d, user):
    """Whether THOR account `user` started the conversion (`convertedBy`, recorded by the hub) or owns the source file
    the folder was made from. The folder's own uid says nothing (the hub writes them all); no when it cannot be told."""
    if not user:
        return False
    if d.get('convertedBy') == user:
        return True
    try:
        source, root = os.path.realpath(d['source'], strict=True), os.path.realpath(d['root'])
        if not d['source'].startswith('/') or source == root or source.startswith(root + '/'):
            return False  # the folder was added as it is: its source is not recorded
        return os.stat(source).st_uid == pwd.getpwnam(user).pw_uid
    except (OSError, KeyError, ValueError):
        return False


def may_delete_files(request: Request, d):
    return unlimited(request) or own_conversion(d, account_of(request))


def require_account(request: Request, action):
    if not may_change(request):
        raise HTTPException(403, f'Sign in with your {server_label()} account to {action}')


# ----------------------------------------------------------------- helpers

def under_root(path: str):
    p = os.path.normpath(path)
    return any(p == r['path'] or p.startswith(r['path'].rstrip('/') + '/') for r in ROOTS)


def checked_path(path: str):
    if not path or not path.startswith('/'):
        raise HTTPException(400, 'Give an absolute path, e.g. /nfs/baldar/...')
    p = os.path.normpath(path)
    if not under_root(p):
        raise HTTPException(403, f'Only paths under {", ".join(r["path"] for r in ROOTS)} can be used')
    if not os.path.exists(p):
        raise HTTPException(404, f'{p} does not exist')
    return Path(p)


def file_state(p):
    """'file', 'missing' (no such file, or not a regular file) or 'unknown' (it cannot be told now). On Python 3.12
    Path.is_file() raises instead of answering when a folder cannot be read (EACCES after a chmod, ESTALE or EIO on
    NFS): such a folder is "not available right now", never "gone"."""
    try:
        st = os.stat(p)
    except (FileNotFoundError, NotADirectoryError):
        return 'missing'
    except OSError:
        return 'unknown'
    return 'file' if S_ISREG(st.st_mode) else 'missing'


def slugify(text):
    s = re.sub(r'[^a-z0-9]+', '-', str(text).lower().replace('µ', 'u')).strip('-')[:60]
    return s or 'dataset'


def unique_id(*bases):
    """The first of the candidate names (slugified) not in use, else the first one numbered."""
    taken = {d['id'] for d in registry['datasets']} | {j.get('datasetId') for j in jobs.values() if j['status'] in ('queued', 'running')}
    cands = [slugify(b) for b in bases if b]
    for c in cands:
        if c not in taken:
            return c
    s, k = cands[0], 2
    while f'{s}-{k}' in taken:
        k += 1
    return f'{s}-{k}'


def dataset(id_):
    d = next((d for d in registry['datasets'] if d['id'] == id_), None)
    if not d:
        raise HTTPException(404, f'No dataset {id_}')
    return d


def view_url(d):
    return f'/{KIND_PATH[d["kind"]]}/{d["id"]}/'


def public(d):
    return {**{k: v for k, v in d.items() if k != 'account'}, 'url': view_url(d), 'publicUrl': CONFIG['publicUrl'].rstrip('/') + view_url(d)}


def folder_facts(root: Path, info):
    """Summary numbers for the hub cards."""
    facts = {}
    try:
        if info['type'] == 'viewer-slide':
            m = json.loads((root / 'slide.json').read_text())
            # more than 60,000 features (e.g. peaks): the names are in features.json and slide.json's list is empty
            n_genes = len(m.get('genes') or []) or ((m.get('assays') or [{}])[0].get('nFeatures') or 0)
            facts = dict(nCells=m.get('nCells'), nGenes=n_genes, technology=m.get('technology'), species=m.get('species'))
        elif info['type'] == 'viewer-project':
            pj = json.loads((root / 'project.json').read_text()) if (root / 'project.json').exists() else {}
            facts = dict(nCells=sum(s.get('nCells') or 0 for s in info['details']['slides']), technology=pj.get('technology'),
                         species=pj.get('species'), description=pj.get('description'))
        elif info['type'] == 'crispr-screen':
            pj = json.loads((root / 'project.json').read_text())
            facts = dict(screenKind=pj.get('kind'), species=pj.get('species'), stats=pj.get('stats'), description=pj.get('description'))
    except Exception:
        pass
    try:
        facts['bytes'] = sum(f.stat().st_size for f in root.iterdir() if f.is_file())
    except Exception:
        pass
    return {k: v for k, v in facts.items() if v is not None}


def viewer_kind(info, wanted):
    """The viewer a ready folder is listed in: `wanted` (the page it was added from) when the data suits it — a slide
    with tissue coordinates and an embedding opens in either viewer — else what the folder is."""
    if wanted in ('spatial', 'singlecell') and info['type'] == 'viewer-slide' and info['kind'] in ('spatial', 'singlecell'):
        meta = info.get('details') or {}
        if wanted == 'spatial' and meta.get('spatial', True) is not False:
            return 'spatial'
        if wanted == 'singlecell' and meta.get('embeddings'):
            return 'singlecell'
    return info['kind']


def register_folder(root: Path, owner, *, title=None, source=None, job=None, id_=None, kind=None, account=None, rename=lambda d: True):
    """Register one ready viewer folder (slide, project or CRISPR screen) for a workspace, in the viewer `kind` asks
    for when the data suits it (viewer_kind). `account`: the THOR account that adds it. A dataset already there is
    renamed to `title` only when `rename(dataset)`. Returns the dataset."""
    info = detect.inspect_folder(root)
    if info['type'] == 'viewer-collection' or not info.get('ready'):
        raise HTTPException(400, f'{root} is not a viewer dataset ({info["type"]})')
    info['kind'] = viewer_kind(info, kind)
    if info['type'] == 'viewer-slide':
        layout, slides = 'slide', [dict(id=info['details'].get('id') or 'main', title=info['title'], dir='')]
    elif info['type'] == 'viewer-project':
        layout, slides = 'project', [dict(id=s['id'], title=s['title'], dir=s['id']) for s in info['details']['slides']]
    else:
        layout, slides = 'screen', []
    with lock:
        existing = next((d for d in registry['datasets'] if d['root'] == str(root) and d.get('owner') == owner['id']
                         and d['kind'] == info['kind']), None)
        if existing:
            facts = folder_facts(root, info)
            if existing.get('descriptionEdited'):
                facts.pop('description', None)
            if existing.get('edited'):  # its samples were edited here: keep their totals
                facts.pop('nCells', None)
            else:  # the folder's samples as they are now (e.g. a sample added to the project); edited ones are kept
                existing.update(layout=layout, slides=slides)
            existing.update(facts, updated=int(time.time()))
            if title and rename(existing):
                existing['title'] = title
            if job:
                existing['job'] = job
            save_registry()
            record_library(existing)
            return existing
        name = title or info.get('title') or root.name
        generated = root.name.endswith(detect.OUTPUT_SUFFIX) or STATE in root.parents
        # who converted this folder (kept in its library entry while no dataset shows it)
        by = next((x['convertedBy'] for x in registry['datasets'] + library['entries'] if x['root'] == str(root) and x.get('convertedBy')), None)
        d = dict(id=id_ or (unique_id(name, f'{name}-{KIND_PATH[info["kind"]]}') if generated else unique_id(root.name, name, f'{root.name}-{KIND_PATH[info["kind"]]}')), kind=info['kind'], title=name, root=str(root), layout=layout, slides=slides,
                 source=source or str(root), added=int(time.time()), job=job, owner=owner['id'], ownerName=owner['name'],
                 **({'account': account} if account else {}), **({'convertedBy': by} if by else {}), **folder_facts(root, info))
        registry['datasets'].append(d)
        save_registry()
        record_library(d)
        return d


def record_converter(root, user):
    """The THOR account whose conversion made `root`, on every record of it."""
    with lock:
        for x in registry['datasets'] + library['entries']:
            if x['root'] == str(root):
                x['convertedBy'] = user
        save_registry()
        save_library()


def record_attempt(out: Path, j):
    """Remember who starts converting into `out`, and in which workspace, until it finishes (`j` None): they may continue
    or start over what was interrupted. Kept in library.json, as the job can be cleared."""
    with lock:
        library.setdefault('started', {}).pop(str(out), None)
        if j:
            library['started'][str(out)] = {'account': j.get('startedBy'), 'owner': j.get('owner')}
        save_library()


def converted_before(out: Path):
    """Whether `out` holds (or held, before an attempt to convert it again that did not finish) a finished conversion:
    converting it again never makes someone its converter, who may delete its files. Remembered in library.json, as
    the attempt overwrites the manifest and its job can be cleared."""
    with lock:
        known = library.setdefault('finished', [])
        before = out.exists() and (str(out) in known or (detect.read_manifest(out) or {}).get('status') == 'done'
                                   or any(x['root'] == str(out) for x in registry['datasets'] + library['entries']))
        if before != (str(out) in known):
            known.append(str(out)) if before else known.remove(str(out))
            save_library()
        return before


# ----------------------------------------------------------------- shared library
# Every dataset any workspace has loaded, converted or combined, listed for everyone (state/library.json) so that
# others add it to their own list in one click instead of looking for the files. An entry outlives the datasets
# made from it and follows its files: it is dropped when its folder is gone (deleted, or a combined dataset's samples
# all gone) and updated when the files were written again (converted again) or its author renamed or edited it.
# Checked whenever the library is read (at most every LIBRARY_TTL seconds) and hourly.

library = _load('library.json', {'entries': []})
LIBRARY_TTL = 30
_library_checked = {'at': 0.0}
SNAPSHOT_KEYS = ('kind', 'title', 'root', 'source', 'layout', 'combined', 'description', 'nCells', 'nGenes', 'technology', 'species',
                 'screenKind', 'stats', 'bytes')
SLIDE_KEYS = ('id', 'title', 'dir', 'root', 'fromTitle', 'nCells', 'technology', 'species', 'screenKind')


def save_library():
    with lock:
        _save('library.json', library)


def library_key(d):
    return f'combined:{d["id"]}' if d.get('combined') else d['root']


def library_snapshot(d):
    """What the library keeps of a dataset: its folder's samples (a project's edits are its workspace's own view)."""
    snap = {k: d[k] for k in SNAPSHOT_KEYS if d.get(k) not in (None, '')}
    slides = d['slides'] if d.get('combined') else d.get('folderSlides') or d['slides']
    snap['slides'] = [{k: s[k] for k in SLIDE_KEYS if s.get(k) is not None} for s in slides]
    if d.get('edited') and not d.get('combined'):
        snap.update(folder_facts(Path(d['root']), detect.inspect_folder(Path(d['root']))))
    return snap


def folder_stamp(root: Path, layout):
    """Changes when a folder's viewer files are written again: newest mtime of its manifest and metadata files."""
    names = ['vizhub.json', 'slide.json', 'project.json']
    if layout == 'project':
        try:
            names += [f'{c.name}/slide.json' for c in os.scandir(root) if c.is_dir() and not c.name.startswith('.')][:200]
        except OSError:
            pass
    stamp = 0
    for n in names:
        try:
            stamp = max(stamp, int((root / n).stat().st_mtime))
        except OSError:
            pass
    return stamp


def sample_marker(kind):
    return 'project.json' if kind == 'crispr' else 'slide.json'


def speaks_for(d, e):
    """Whether dataset `d` names and describes shared entry `e`: the workspace that added it, by the account that did (or
    whose workspace it is). Someone else adding the folder there again does not rename what everyone sees."""
    return d.get('owner') == e.get('owner') and (d.get('account') == e.get('account') or owns(d.get('account'), e))


def record_library(d, now=None):
    """Remember a dataset in the shared library, or update its entry (its author's name and samples win)."""
    if d.get('fromLibrary'):  # a copy of a shared combined dataset: one more user of the original
        with lock:
            e = next((x for x in library['entries'] if x['key'] == d['fromLibrary']), None)
            if e and d.get('ownerName') and d['ownerName'] not in e.setdefault('users', []):
                e['users'].append(d['ownerName'])
                save_library()
        return
    key, now = library_key(d), now or int(time.time())
    with lock:
        e = next((x for x in library['entries'] if x['key'] == key), None)
        snap = library_snapshot(d)
        if e is None:
            e = dict(key=key, datasetId=d['id'], owner=d.get('owner'), ownerName=d.get('ownerName'), added=d.get('added') or now, users=[],
                     **({'account': d['account']} if d.get('account') else {}))
            library['entries'].append(e)
            e.update(snap)
        elif speaks_for(d, e):
            e.update(snap, datasetId=d['id'])
            if d.get('added', 0) >= now - 5:
                e.pop('hidden', None)  # its author added it again
        else:  # someone else's dataset of the same folder: only the files' facts
            e.update({k: v for k, v in snap.items() if k not in ('title', 'description')})
        if d.get('ownerName') and d['ownerName'] not in e.setdefault('users', []):
            e['users'].append(d['ownerName'])
        if not d.get('combined'):
            stamp = folder_stamp(Path(d['root']), d['layout'])
            if stamp != e.get('stamp'):
                e.update(stamp=stamp, updated=now)
        if speaks_for(d, e):
            e['updated'] = now
        save_library()


def _sync_entry(e, reg, busy, now):
    """Bring one entry up to date with its files and its author's dataset; False when it should be dropped."""
    if e.get('combined'):
        author = next((d for d in reg if d['id'] == e.get('datasetId') and d.get('owner') == e.get('owner')), None)
        snap = library_snapshot(author) if author else {'slides': e['slides']}
        marker = sample_marker(e['kind'])
        # a sample whose folder cannot be read right now is kept; only one whose files are gone is left out
        slides = [s for s in snap['slides'] if s.get('root') and file_state(Path(s['root']) / marker) != 'missing']
        if not slides:
            return False
        if len(slides) != len(snap['slides']):  # samples whose files are gone
            snap.update(slides=slides, **{k: v for k, v in combined_facts(slides).items() if k != 'source'})
        if any(e.get(k) != v for k, v in snap.items()):
            e.update(snap, updated=now)
        return True
    root = Path(e['root'])
    if e['root'] in busy:  # being converted again right now
        e['updating'] = True
        return True
    e.pop('updating', None)
    state = file_state(root / ('slide.json' if e['layout'] == 'slide' else 'project.json'))
    if state == 'missing':
        return False
    if state == 'unknown':  # cannot be read right now (permissions, NFS): kept as it is until it can
        return True
    stamp = folder_stamp(root, e['layout'])
    if stamp != e.get('stamp'):
        info = detect.inspect_folder(root)
        if not info.get('ready') or info['type'] == 'viewer-collection':
            return False
        if info['type'] == 'viewer-slide':
            slides = [dict(id=info['details'].get('id') or 'main', title=info['title'], dir='')]
        elif info['type'] == 'viewer-project':
            slides = [dict(id=s['id'], title=s['title'], dir=s['id'], **({'nCells': s['nCells']} if s.get('nCells') else {})) for s in info['details']['slides']]
        else:
            slides = []
        first = e.get('stamp', -1) == -1  # recorded without reading the folder: not an update
        e.update(folder_facts(root, info), slides=slides, kind=info['kind'], stamp=stamp, updated=e.get('updated', now) if first else now)
    author = next((d for d in reg if d['root'] == e['root'] and speaks_for(d, e)), None)
    if author:
        for k in ('title', 'description'):
            if author.get(k) and author[k] != e.get(k):
                e[k] = author[k]
                e['updated'] = now
        e['datasetId'] = author['id']
    # a converted folder whose source file changed or went away since: still viewable, flagged
    m = detect.read_manifest(root)
    e.pop('sourceChanged', None)
    e.pop('sourceMissing', None)
    if m and m.get('sourceSize') is not None and e.get('source'):
        try:
            st = os.stat(e['source'])
            if st.st_size != m.get('sourceSize') or int(st.st_mtime) != m.get('sourceMtime'):
                e['sourceChanged'] = True
        except OSError:
            e['sourceMissing'] = True
    return True


def _sync_or_keep(e, reg, busy, now):
    """_sync_entry, keeping the entry as it is when checking it fails (one entry never breaks the library)."""
    try:
        return _sync_entry(e, reg, busy, now)
    except Exception as exc:
        print(f'library sync: {e.get("key")}: {type(exc).__name__}: {exc}', file=sys.stderr)
        return True


def library_sync(force=False):
    if not force and time.time() - _library_checked['at'] < LIBRARY_TTL:
        return
    with lock:
        _library_checked['at'] = time.time()
        now = int(time.time())
        busy = {j['out'] for j in jobs.values() if j['status'] in ('queued', 'running')}
        before = json.dumps(library, sort_keys=True)
        kept = [e for e in library['entries'] if _sync_or_keep(e, registry['datasets'], busy, now)]
        # a source converted again into another folder (state/converted/ when its folder is read-only): the newest
        newest = {}
        for e in kept:
            if not e.get('combined') and e.get('source') and e['source'] != e['root']:
                k = (e['kind'], e['source'])
                if k not in newest or e.get('stamp', 0) > newest[k].get('stamp', 0):
                    newest[k] = e
        library['entries'] = [e for e in kept if e.get('combined') or not e.get('source') or e['source'] == e['root']
                              or newest.get((e['kind'], e['source'])) is e]
        if json.dumps(library, sort_keys=True) != before:
            save_library()


def library_seed():
    """Datasets and finished conversions from before the library existed (or missed): add them."""
    keys = {e['key'] for e in library['entries']}
    for d in sorted(registry['datasets'], key=lambda d: d.get('added', 0)):
        try:  # one dataset (a folder gone or unreadable) never stops the hub from starting
            if d.get('fromLibrary') or library_key(d) not in keys:
                record_library(d, now=d.get('added'))
                keys.add(library_key(d))
            else:  # its entry exists: only make sure this workspace is among its users
                e = next(x for x in library['entries'] if x['key'] == library_key(d))
                if d.get('ownerName') and d['ownerName'] not in e.setdefault('users', []):
                    e['users'].append(d['ownerName'])
                    save_library()
        except Exception as exc:
            print(f'library seed: {d.get("id")}: {type(exc).__name__}: {exc}', file=sys.stderr)
    for j in sorted(jobs.values(), key=lambda j: j['created']):
        out = Path(j.get('out') or '')
        if j['status'] != 'done' or str(out) in keys or file_state(out / 'vizhub.json') != 'file':
            continue
        info = detect.inspect_folder(out)
        if not info.get('ready') or info['type'] == 'viewer-collection':
            continue
        layout = {'viewer-slide': 'slide', 'viewer-project': 'project'}.get(info['type'], 'screen')
        with lock:
            library['entries'].append(dict(key=str(out), datasetId=j.get('datasetId'), owner=j.get('owner'), ownerName=j.get('ownerName'),
                                           added=j.get('finished') or j['created'], updated=j.get('finished') or j['created'],
                                           users=[j['ownerName']] if j.get('ownerName') else [], kind=info['kind'], title=j.get('title') or info['title'],
                                           root=str(out), source=j['source'], layout=layout, slides=[],
                                           **({'account': j['startedBy']} if j.get('startedBy') else {})))
        keys.add(str(out))
    with lock:
        for e in library['entries']:
            e.setdefault('stamp', -1)  # read from the folder on the first sync
    library_sync(force=True)


def _library_hourly(check=True):
    if check:
        try:
            library_sync(force=True)
        except Exception as exc:
            print(f'library sync: {exc}', file=sys.stderr)
    t = threading.Timer(3600, _library_hourly)
    t.daemon = True
    t.start()


# ----------------------------------------------------------------- conversion jobs

# At most MAX_JOBS conversions run at once (server load); the others wait in a first-in, first-out queue.
MAX_JOBS = int(CONFIG.get('maxJobs', 8))
waiting = deque()
running = set()
procs = {}


def pump():
    """Start queued conversions while fewer than MAX_JOBS run; tell the waiting ones their place in line."""
    with lock:
        while waiting and len(running) < MAX_JOBS:
            jid = waiting.popleft()
            if jobs.get(jid, {}).get('status') != 'queued':
                continue
            running.add(jid)
            threading.Thread(target=run_job, args=(jid,), daemon=True).start()
        for k, jid in enumerate(waiting):
            jobs[jid]['message'] = (f'Waiting: {k} conversion{"s" if k != 1 else ""} ahead in the queue · ' if k else 'Next in the queue · ') + \
                f'{len(running)} running, at most {MAX_JOBS} at once'
        save_jobs()


def enqueue(jid):
    with lock:
        waiting.append(jid)
    pump()


def job_public(j, log_lines=0):
    out = {k: v for k, v in j.items() if k not in ('cmd', 'again')}
    if log_lines:
        try:
            with open(STATE / 'jobs' / f'{j["id"]}.log', 'rb') as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - 64_000))
                text = f.read().decode('utf-8', 'replace')
            out['log'] = [l for l in text.splitlines() if not l.startswith('@@progress ')][-log_lines:]
        except Exception:
            out['log'] = []
    return out


# A converter stopped by one of these was stopped from outside (systemd, a reboot, an administrator) and resumes; any
# other signal (SIGKILL from the out-of-memory killer, SIGSEGV …) is the converter dying: CRASH_RETRIES more tries.
STOP_SIGNALS = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT}
CRASH_RETRIES = 2


def signal_name(num):
    try:
        return signal.Signals(num).name
    except ValueError:
        return f'signal {num}'


def drop_fresh(j):
    """Take "Convert again" / "Start over" (--fresh, which start_job puts right after --fragment-workers N) out of a
    started job's command: once it has cleared the earlier attempt's checkpoints, a resumed job continues from its own.
    True when the command changed."""
    cmd = j.get('cmd') or []
    if '--fragment-workers' not in cmd:
        return False
    i = len(cmd) - cmd[::-1].index('--fragment-workers') + 1  # two after its last occurrence (a title could be the same)
    if i < len(cmd) and cmd[i] == '--fresh':
        j['cmd'] = cmd[:i] + cmd[i + 1:]
        return True
    return False


def run_job(jid):
    j = jobs[jid]
    try:
        if j['status'] == 'cancelled':
            return
        j.update(status='running', started=j.get('started') if j.get('resumes') else int(time.time()), message='Starting')
        j['started'] = j['started'] or int(time.time())
        save_jobs()
        logf = open(STATE / 'jobs' / f'{jid}.log', 'a', buffering=1)  # appended: a resumed job keeps its earlier log
        if j.get('resumes'):
            logf.write(f'\n===== resumed after a restart ({time.strftime("%Y-%m-%d %H:%M")}) =====\n')
        env = {**os.environ, 'PYTHONUNBUFFERED': '1', 'OMP_NUM_THREADS': '8', 'NUMBA_NUM_THREADS': '8',
               'VIZHUB_SERVER_LABEL': server_label()}
        try:
            proc = subprocess.Popen(j['cmd'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                    cwd=str(HERE / 'converters'), env=env, start_new_session=True)
        except Exception as e:
            j.update(status='failed', message=str(e), finished=int(time.time()))
            save_jobs()
            return
        procs[jid] = proc
        last_save, last_line = 0.0, ''
        for line in proc.stdout:
            logf.write(line)
            line = line.rstrip('\n')
            if line.startswith('@@progress ') and drop_fresh(j):  # past its start: --fresh has cleared the old checkpoints
                save_jobs()
            if line.startswith('@@notice '):
                note = line[len('@@notice '):].strip()
                j['notices'] = [x for x in j.get('notices', []) if x != note][-2:] + [note]
                save_jobs()
                continue
            if line.startswith('@@progress '):
                parts = line.split(' ', 2)
                try:
                    j['progress'] = max(j.get('progress', 0), min(100, int(parts[1])))
                except ValueError:
                    pass
                j['message'] = parts[2] if len(parts) > 2 else ''
            elif line.strip():
                last_line = line.strip()
            if time.time() - last_save > 2:
                save_jobs()
                last_save = time.time()
        code = proc.wait()
        procs.pop(jid, None)
        logf.close()
        if j['status'] == 'cancelled':
            save_jobs()
            return
        if code < 0 and -code in STOP_SIGNALS:
            # stopped from outside (systemd stopping or restarting the hub, a reboot): not a failure. The job waits
            # in the queue and continues from its checkpoints when the hub starts again (or in a minute if the
            # hub keeps running, e.g. the converter alone was stopped).
            j.update(status='queued', resumes=j.get('resumes', 0) + 1,
                     message='Interrupted: continues from its last finished step when the hub runs again')
            save_jobs()
            threading.Timer(60, lambda: enqueue(jid) if jobs.get(jid, {}).get('status') == 'queued' else None).start()
            return
        if code < 0:
            # the converter died on its own: killed by the kernel's out-of-memory killer (SIGKILL) or crashed
            # (SIGSEGV, SIGBUS, SIGABRT …). Tried again from its checkpoints a few times, then failed (no endless loop).
            name = signal_name(-code)
            j['crashes'] = j.get('crashes', 0) + 1
            why = 'often: out of memory' if -code == signal.SIGKILL else 'the converter crashed'
            if j['crashes'] <= CRASH_RETRIES:
                j.update(status='queued', resumes=j.get('resumes', 0) + 1,
                         message=f'Interrupted: the converter was killed by {name} ({why}); trying again from its last '
                                 f'finished step in a minute (attempt {j["crashes"] + 1} of {CRASH_RETRIES + 1})')
                save_jobs()
                threading.Timer(60, lambda: enqueue(jid) if jobs.get(jid, {}).get('status') == 'queued' else None).start()
                return
            j.update(status='failed', finished=int(time.time()),
                     message=f'The converter was killed by {name} {j["crashes"]} times ({why}); last output: {last_line[:300] or "none"}')
            save_jobs()
            return
        if code != 0:
            m = detect.read_manifest(Path(j['out'])) or {}
            j.update(status='failed', finished=int(time.time()),
                     message=(m.get('error') or last_line or f'converter exited with code {code}').strip().splitlines()[-1][:500])
            save_jobs()
            return
        try:
            d = register_folder(Path(j['out']), {'id': j.get('owner'), 'name': j.get('ownerName')}, title=j.get('title'),
                                source=j['source'], job=jid, id_=j['datasetId'], kind=j.get('kind'), account=j.get('startedBy'))
            record_attempt(j['out'], None)
            if j.get('startedBy') and not j.get('again'):
                record_converter(j['out'], j['startedBy'])
            j.update(status='done', progress=100, finished=int(time.time()), message='Converted and loaded', datasetId=d['id'],
                     url=view_url(d))
        except Exception as e:
            j.update(status='failed', finished=int(time.time()), message=f'converted, but could not load: {getattr(e, "detail", e)}')
        save_jobs()
    finally:
        with lock:
            running.discard(jid)
        pump()


def replaces_output(src: Path, out, reconvert):
    """Whether converting `src` replaces what is in its output folder (`out`: detect.inspect's): anything there, unless
    it is an interrupted conversion of this very file, which continues from its checkpoints."""
    folder = Path(out.get('path') or '')
    if not out.get('writable') or not folder.exists():  # a folder of its own (state/converted/), or a new one
        return False
    try:
        attempt, stamp = json.loads((folder / '.checkpoint' / 'source.json').read_text()), detect.source_stamp(src)
        same = all(attempt.get(k) == stamp[k] for k in ('sourceSize', 'sourceMtime'))
    except (OSError, ValueError, AttributeError):
        same = False
    return bool(reconvert) or not same or (detect.read_manifest(folder) or {}).get('status') == 'done'


def may_convert(request: Request, src: Path, out, reconvert):
    """Whether this person may convert `src` when its output folder (`out`: detect.inspect's) exists: (allowed, who may
    otherwise). What is there is replaced by whoever may delete it, and by whoever began the conversion that was
    interrupted; the one interrupted is also continued by whoever's workspace it began in, or has its dataset."""
    folder, replaces = Path(out.get('path') or ''), replaces_output(src, out, reconvert)
    if unlimited(request) or not out.get('writable') or not folder.exists():
        return True, []
    if not may_change(request):  # the shared access password continues, but replaces nothing
        return not replaces, []
    with lock:
        user, begun = account_of(request), library.get('started', {}).get(str(folder)) or {}
        records = [x for x in registry['datasets'] + library['entries'] if x['root'] == str(folder)]
        by = next((x['convertedBy'] for x in records if x.get('convertedBy')), None)
        allowed = begun.get('account') == user or own_conversion(dict(root=str(folder), source=str(src), convertedBy=by), user)
        if not allowed and (not replaces or not converted_before(folder)):  # nothing finished is lost
            allowed = owns(user, begun) or any(owns(user, {'owner': d.get('owner')}) for d in registry['datasets'] if d['root'] == str(folder))
    return allowed, list(dict.fromkeys(x for x in (by, begun.get('account'), 'the owner of the source file') if x))


def start_job(src: Path, info, body, owner, rename=lambda d: True, account=None):
    out = detect.output_dir(src)
    continues = out.exists() and not replaces_output(src, info.get('output') or {}, body.get('reconvert'))
    if not detect.writable(src.parent):
        out = STATE / 'converted' / f'{slugify(src.name)}-{uuid.uuid4().hex[:6]}'
    title = (body.get('title') or '').strip() or info.get('title') or src.name
    o = body.get('options') or {}
    kind = body.get('kind') or 'auto'
    # converting again keeps the workspace's dataset (its link) for this output folder
    prev = next((d for d in registry['datasets'] if d.get('owner') == owner['id'] and d['root'] == str(out)
                 and (kind == 'auto' or d['kind'] == kind)), None)
    if prev and not rename(prev):
        title = prev['title']
    did = prev['id'] if prev else unique_id(title, f'{title}-{KIND_PATH.get(body.get("kind") or info.get("kind") or "", "data")}')
    cmd = [PYTHON, '-u', str(HERE / 'converters' / 'convert.py'), str(src), str(out), '--id', did, '--title', title,
           '--kind', kind, '--rscript', ','.join(CONFIG.get('rscript') or ['Rscript'])]
    flag = {'default': '--default', 'pixelSize': '--pixel-size', 'spotDiameter': '--spot-diameter', 'assay': '--assay',
            'matrix': '--matrix', 'screenKind': '--screen-kind', 'species': '--species', 'technology': '--technology',
            'fdr': '--fdr', 'feature': '--feature', 'geneActivity': '--gene-activity'}
    for k, f in flag.items():
        v = o.get(k)
        if v not in (None, '', 'auto'):
            cmd += [f, str(v)]
    if o.get('computeUmap'):
        cmd.append('--compute-umap')
    if o.get('noUmap'):
        cmd.append('--no-umap')
    if o.get('noFragments'):
        cmd.append('--no-fragments')
    cmd += ['--fragment-workers', str(int(CONFIG.get('fragmentWorkers', 8)))]
    if body.get('reconvert'):
        cmd.append('--fresh')  # "Convert again": ignore checkpoints of an earlier attempt
    if o.get('gtf'):
        cmd += ['--gtf', str(o['gtf'])]
    for spec in o.get('embedding') or []:
        cmd += ['--embedding', spec]
    jid = uuid.uuid4().hex[:10]
    j = dict(id=jid, datasetId=did, owner=owner['id'], ownerName=owner['name'], startedBy=account, again=converted_before(out), source=str(src), out=str(out), type=info['type'], kind=kind if kind != 'auto' else info.get('kind'),
             title=title, status='queued', progress=0, message='Waiting for a free conversion slot', created=int(time.time()), cmd=cmd)
    if not continues:
        record_attempt(out, j)
    with lock:
        jobs[jid] = j
        save_jobs()
    enqueue(jid)
    return j


# ----------------------------------------------------------------- app

app = FastAPI(title='Omics Canvas', docs_url='/hub/api/docs', openapi_url='/hub/api/openapi.json')


def _sign_in():
    """Omics Canvas sign-in (../auth/sessions.py) when OMICS_CANVAS_AUTH names its state folder (the lab server's unit)."""
    folder = os.environ.get('OMICS_CANVAS_AUTH', '').strip()
    return SIGN_IN_MODULE.Gate(folder, 'hub') if folder else None


SIGN_IN = _sign_in()
OPEN_PATHS = ('/hub/api/health',)


@app.middleware('http')
async def require_sign_in(request: Request, call_next):
    """Pages send people to the sign-in page, the API answers 401, until they are signed in."""
    if SIGN_IN is None or request.url.path in OPEN_PATHS:
        return await call_next(request)
    from starlette.concurrency import run_in_threadpool
    client = request.client.host if request.client else ''
    request.state.identity = await run_in_threadpool(SIGN_IN.identity, request.headers, client)  # signed_in_as
    if request.state.identity:
        return await call_next(request)
    if SIGN_IN_MODULE.wants_html(request.method, request.headers):
        target = request.url.path + (f'?{request.url.query}' if request.url.query else '')
        return RedirectResponse(SIGN_IN_MODULE.login_location(target), status_code=302)
    return JSONResponse({'error': 'Sign in to Omics Canvas first', 'signIn': '/auth/login'}, status_code=401)


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    return JSONResponse({'error': exc.detail}, status_code=exc.status_code)


@app.exception_handler(Exception)
async def any_error(request: Request, exc: Exception):
    return JSONResponse({'error': f'{type(exc).__name__}: {exc}'}, status_code=500)


def page(name, **subst):
    html = (STATIC / name).read_text()
    for k, v in dict(subst, SERVER=escape(server_label())).items():
        html = html.replace(f'__{k}__', v)
    return HTMLResponse(html, headers={'cache-control': 'no-cache'})


@app.get('/')
def hub_page():
    return page('hub.html')


# the home page used to be /hub/: old links and bookmarks land on / (the API and assets stay under /hub/)
@app.get('/hub')
@app.get('/hub/')
def old_hub_page():
    return RedirectResponse('/')


def viewer_routes(kind, path):
    html = 'crispr.html' if kind == 'crispr' else 'viewer.html'

    def view():
        return page(html, KIND=kind)

    def view_dataset(id_: str):
        return page(html, KIND=kind)

    def slashless():
        return RedirectResponse(f'/{path}/')

    def slashless_dataset(id_: str):
        return RedirectResponse(f'/{path}/{id_}/')

    app.add_api_route(f'/{path}', slashless, methods=['GET'])
    app.add_api_route(f'/{path}/', view, methods=['GET'])
    app.add_api_route(f'/{path}/{{id_}}', slashless_dataset, methods=['GET'])
    app.add_api_route(f'/{path}/{{id_}}/', view_dataset, methods=['GET'])


for _kind, _path in KIND_PATH.items():
    viewer_routes(_kind, _path)


@app.get('/hub/static/{name:path}')
def static(name: str):
    p = (STATIC / posixpath.normpath(name)).resolve()
    if STATIC not in p.parents or not p.is_file():
        raise HTTPException(404, 'not found')
    return FileResponse(p, headers={'cache-control': 'public, max-age=86400' if '.v' in name or 'chunk' in name else 'no-cache'})


@app.get('/hub/api/health')
def health():
    return {'ok': True, 'datasets': len(registry['datasets'])}


def _probe(url):
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500
    except Exception:
        return False


@app.get('/hub/api/services')
def services():
    return [dict(id=s['id'], name=s['name'], url=s['url'], ok=_probe(s['health'])) for s in CONFIG.get('services', [])]


@app.get('/hub/api/config')
def config():
    return dict(roots=ROOTS, publicUrl=CONFIG['publicUrl'], kinds=KIND_PATH)


# ---------- file browser

@app.get('/hub/api/browse')
def browse(path: str = '', hidden: bool = False):
    if not path:
        return dict(path='', parent=None, roots=ROOTS, entries=[dict(name=r['label'], path=r['path'], dir=True, hint=None) for r in ROOTS])
    p = checked_path(path)
    if not p.is_dir():
        p = p.parent
    entries = []
    try:
        it = list(os.scandir(p))
    except PermissionError:
        raise HTTPException(403, f'No permission to read {p}')
    names = {e.name for e in it}
    dirs_checked = 0
    for e in sorted(it, key=lambda e: (not e.is_dir(follow_symlinks=True), e.name.lower())):
        if not hidden and e.name.startswith('.'):
            continue
        try:
            is_dir = e.is_dir(follow_symlinks=True)
            st = e.stat(follow_symlinks=True)
        except OSError:
            continue
        name_l = e.name.lower()
        hint = None
        if is_dir:
            if e.name.endswith(detect.OUTPUT_SUFFIX):
                hint = 'output'
            elif dirs_checked < 400:
                dirs_checked += 1
                # os.path.exists is False (not an error) for folders we may not read
                if os.path.exists(os.path.join(e.path, 'slide.json')):
                    hint = 'viewer'
                elif os.path.exists(os.path.join(e.path, 'experiment.xenium')):
                    hint = 'xenium'
                elif os.path.exists(os.path.join(e.path, 'project.json')):
                    hint = 'project'
                elif any(os.path.exists(os.path.join(e.path, 'spatial', n)) for n in detect.SPACERANGER_POSITIONS):
                    hint = 'visium'
        elif name_l.endswith('.h5ad'):
            hint = 'h5ad'
        elif name_l.endswith('.rds'):
            hint = 'rds'
        elif name_l.endswith('.h5mu'):
            hint = 'h5mu'
        elif name_l.endswith(('.h5', '.loom')):
            hint = name_l.rsplit('.', 1)[1]
        elif name_l.endswith(detect.TABLE_EXT):
            hint = 'table'
        entries.append(dict(name=e.name, path=e.path, dir=is_dir, size=None if is_dir else st.st_size, mtime=int(st.st_mtime),
                            hint=hint, converted=(e.name + detect.OUTPUT_SUFFIX) in names))
    parent = str(p.parent) if under_root(str(p.parent)) and str(p) not in [r['path'] for r in ROOTS] else ''
    return dict(path=str(p), parent=parent, entries=entries, writable=detect.writable(p))


def convert_refused(request, who):
    """Why this person cannot convert a file whose output folder exists."""
    return f'Sign in with your {server_label()} account to convert this file again: it would replace its earlier conversion' if not may_change(request) \
        else only(who, 'convert this file again')


@app.get('/hub/api/inspect')
def inspect(path: str, request: Request):
    ws = workspace_of(request, required=False)
    p = checked_path(path)
    info = detect.inspect(p)
    root = str(p) if info.get('ready') else (info.get('output') or {}).get('path')
    mine = [d for d in registry['datasets'] if own(d, ws)]
    info['registered'] = [{**public(d), 'mayEdit': may_edit(request, d, ws)} for d in mine if d['root'] == root or d.get('source') == str(p)]
    if info['type'] == 'viewer-collection':
        roots = {d['root']: d for d in mine}
        for it in info['details']['items']:
            it['registered'] = it['path'] in roots
    out = info.get('output')
    if out:
        out['mayReplace'] = may_convert(request, p, out, True)[0]  # "Convert again" / "Start over"
        allowed, who = may_convert(request, p, out, False)
        if not out['converted'] and not allowed:
            out['locked'] = convert_refused(request, who)
    return info


# ---------- datasets

def combined_into():
    """dataset id -> [combined dataset ids] for datasets all of whose samples are in a combined dataset of the same
    workspace. Those are shown inside it, not on their own (their links still open)."""
    used = {}
    for c in registry['datasets']:
        if c.get('combined') or c.get('edited'):
            for sl in c['slides']:
                if sl.get('fromDataset') == c['id']:
                    continue  # an edited project's own sample
                used.setdefault((c.get('owner'), sl.get('fromDataset')), {}).setdefault(sl.get('fromSlide'), set()).add(c['id'])
    out = {}
    for d in registry['datasets']:
        got = used.get((d.get('owner'), d['id']))
        if not d.get('combined') and got and all(s['id'] in got for s in samples_of(d)):
            out[d['id']] = sorted(set().union(*got.values()))
    return out


@app.get('/hub/api/datasets')
def list_datasets(request: Request, kind: str = ''):
    """The datasets of the caller's workspace (all viewers, or one); `inCombined` marks those shown inside a
    combined dataset."""
    ws = workspace_of(request)
    inside = combined_into()
    return [{**public(d), **({'inCombined': inside[d['id']]} if d['id'] in inside else {}),
             'mayEdit': may_edit(request, d, ws), 'canDeleteFiles': generated(d) and may_delete_files(request, d)}
            for d in sorted(registry['datasets'], key=lambda d: -d.get('added', 0))
            if own(d, ws) and (not kind or d['kind'] == kind)]


@app.get('/hub/api/summary')
def summary(request: Request):
    """Dataset counts per viewer: the caller's, everyone's and the shared library's (hub cards)."""
    ws = workspace_of(request, required=False)
    out = {k: {'mine': 0, 'all': 0} for k in KIND_PATH}
    inside = combined_into()
    for d in registry['datasets']:
        if d['id'] in inside:
            continue
        out[d['kind']]['all'] += 1
        out[d['kind']]['mine'] += own(d, ws)
    library_sync()
    shown = [e for e in library['entries'] if not e.get('hidden')]
    members = library_members(shown)
    for e in shown:
        if e['kind'] in out and e['key'] not in members:
            out[e['kind']]['shared'] = out[e['kind']].get('shared', 0) + 1
    running = sum(1 for j in jobs.values() if j['status'] in ('queued', 'running') and ws and j.get('owner') == ws['id'])
    return {'kinds': out, 'running': running, 'workspace': ws and {k: ws.get(k) for k in ('id', 'name', 'kind')}}


@app.post('/hub/api/datasets')
async def add_dataset(request: Request):
    ws = workspace_of(request)
    body = await request.json()
    # inspecting a file (an h5ad's annotations, an rds) can take seconds on NFS: off the event loop
    return await run_in_threadpool(_add_dataset, request, ws, body)


def _add_dataset(request, ws, body):
    """Datasets and converted folders already there that are not this person's stay as they are."""
    account, rename = account_of(request), lambda d: may_edit(request, d, ws)
    src = checked_path(body.get('path', ''))
    info = detect.inspect(src)
    title = (body.get('title') or '').strip() or None
    if info['type'] == 'unsupported':
        raise HTTPException(400, info['details'].get('reason') or 'Unsupported file')
    if info['type'] == 'viewer-collection':
        picked = set(body.get('items') or [it['path'] for it in info['details']['items']])
        added = [public(register_folder(Path(it['path']), ws, account=account)) for it in info['details']['items'] if it['path'] in picked]
        return {'datasets': added}
    if info.get('ready'):
        return {'datasets': [public(register_folder(src, ws, title=title, kind=body.get('kind'), account=account, rename=rename))]}
    out = info.get('output') or {}
    if out.get('converted') and not body.get('reconvert'):
        m = out.get('manifest') or {}
        d = register_folder(Path(out['path']), ws, title=title or m.get('title'), source=str(src), id_=None, kind=body.get('kind'),
                            account=account, rename=rename)
        return {'datasets': [public(d)], 'reused': True}
    with lock:  # the check and the new job at once: two requests (now in threads) never start two conversions of a file
        running = next((j for j in jobs.values() if j['source'] == str(src) and j['status'] in ('queued', 'running')), None)
        if running:
            if running.get('owner') == ws['id']:
                return {'job': job_public(running)}
            raise HTTPException(409, f'{running.get("ownerName")} is converting this file right now; add it again when that finishes')
        allowed, who = may_convert(request, src, out, body.get('reconvert'))
        if not allowed:
            raise HTTPException(403, convert_refused(request, who))
        return {'job': job_public(start_job(src, info, body, ws, rename=rename, account=account))}


# ---------- combined datasets: several samples (slides of the workspace's datasets) shown as one project

def samples_of(d):
    """A dataset's samples: its slides, or the screen itself for a CRISPR screen (id "screen")."""
    return d['slides'] or ([dict(id='screen', title=d['title'], dir='')] if d['layout'] == 'screen' else [])


def slide_dir(d, s):
    """The folder of one slide: its own root in a combined dataset, else under the dataset's root."""
    return Path(s['root']) if s.get('root') else Path(d['root']) / s['dir']


def combined_slides(items, ws, kind, current=None):
    """[{dataset, slide, title, id?}] (the caller's datasets of this viewer) -> slides of a combined dataset, or the
    edited samples of a project (its own samples are {dataset: itself, slide}; `folderSlides` keeps the folder's).
    `id` keeps an existing sample's id (its ?s= link) through renames. `current` is the dataset being edited: a sample
    it already has (with its own folder) is kept from its own record when the dataset it came from can no longer give
    it (removed from the workspace: its files stay for this dataset)."""
    if not isinstance(items, list) or len(items) < 1:
        raise HTTPException(400, 'Pick at least one sample')
    out, taken = [], set()
    for it in items[:200]:
        did = str(it.get('dataset', ''))
        kept = next((x for x in (current or {}).get('slides') or [] if x.get('root') and x.get('fromDataset') == did
                     and (x.get('fromSlide') or x['id']) == it.get('slide')), None)
        try:
            src = dataset(did)
            require_owner(src, ws)
            if src['kind'] != kind:
                raise HTTPException(400, f'“{src["title"]}” is not a {KIND_PATH[kind]} dataset')
            pool = samples_of(src) + [x for x in src.get('folderSlides') or [] if x['id'] not in {y['id'] for y in src['slides']}]
            s = next((x for x in pool if x['id'] == it.get('slide')), None) or (pool[0] if len(pool) == 1 and not it.get('slide') else None)
            if not s:
                raise HTTPException(400, f'“{src["title"]}” has no sample {it.get("slide")!r}')
        except HTTPException:
            if not kept:
                raise
            s = kept
            src = {'id': did, 'title': kept.get('fromTitle') or kept['title'], 'slides': []}
        else:
            if s.get('fromDataset') and s.get('fromDataset') != src['id']:  # a sample of a combined / edited dataset: its origin
                src = registry_get(s['fromDataset']) or src
        folder = slide_dir(src, s) if not s.get('root') else Path(s['root'])
        marker = 'project.json' if kind == 'crispr' else 'slide.json'
        if file_state(folder / marker) != 'file':
            raise HTTPException(400, f'{folder} has no {marker} (or it cannot be read now)')
        title = (str(it.get('title') or '').strip() or (s['title'] if s is kept or len(samples_of(src)) > 1 else src['title']))[:120]
        want = slugify(it.get('id') or title)
        sid, k = want, 2
        while sid in taken:
            sid, k = f'{want}-{k}', k + 1
        taken.add(sid)
        try:
            m = json.loads((folder / marker).read_text())
        except Exception:
            m = {}
        extra = dict(screenKind=m.get('kind'), species=m.get('species')) if kind == 'crispr' else \
            dict(nCells=m.get('nCells'), technology=m.get('technology'), species=m.get('species'))
        out.append(dict(id=sid, title=title, dir=sid, root=str(folder), fromDataset=src['id'], fromTitle=src['title'], fromSlide=s.get('fromSlide') or s['id'],
                        **extra))
    return out


def registry_get(id_):
    return next((d for d in registry['datasets'] if d['id'] == id_), None)


def sample_source(sl):
    """The source file of a CRISPR screen that is a sample of a combined dataset (its PerturbNMF reports are found next to
    it): its dataset's (`fromDataset`), else, when that dataset was removed or the combined dataset is a copy from the
    shared library (which keeps no fromDataset), that of a dataset or shared entry of the same screen folder."""
    src = registry_get(sl.get('fromDataset'))
    if src:
        return src.get('source')
    root = os.path.normpath(sl.get('root') or '/')  # registered roots may end with a slash, a sample's never does
    d = next((x for x in registry['datasets'] if not x.get('combined') and os.path.normpath(x['root']) == root), None)
    if d:
        return d.get('source')
    e = next((x for x in library['entries'] if not x.get('combined') and os.path.normpath(x.get('root') or '/') == root), None)
    return (e or {}).get('source')


def combined_facts(slides):
    uniq = lambda k: ', '.join(dict.fromkeys(str(s[k]) for s in slides if s.get(k)))
    facts = dict(nCells=sum(s.get('nCells') or 0 for s in slides) or None, technology=uniq('technology') or None, species=uniq('species') or None,
                 source='Combined: ' + ', '.join(dict.fromkeys(s['fromTitle'] for s in slides)))
    return facts


@app.post('/hub/api/combined')
async def add_combined(request: Request):
    """A new dataset made of samples of the caller's datasets (e.g. time points, sections); nothing is copied."""
    ws = workspace_of(request)
    body = await request.json()
    kind = body.get('kind')
    if kind not in KIND_PATH:
        raise HTTPException(400, 'kind: spatial, singlecell or crispr')
    title = str(body.get('title') or '').strip()[:300]
    if not title:
        raise HTTPException(400, 'Give the combined dataset a name')
    slides = combined_slides(body.get('slides'), ws, kind)
    with lock:
        did = unique_id(title, f'{title}-{KIND_PATH[kind]}')
        d = dict(id=did, kind=kind, title=title, description=str(body.get('description') or '')[:2000], root=f'combined:{did}',
                 layout='project', combined=True, slides=slides, added=int(time.time()), job=None,
                 owner=ws['id'], ownerName=ws['name'], account=account_of(request), **combined_facts(slides))
        registry['datasets'].append(d)
        save_registry()
        record_library(d)
    return public(d)


@app.patch('/hub/api/datasets/{id_}')
async def edit_dataset(id_: str, request: Request):
    require_account(request, 'rename or edit a dataset')
    body = await request.json()
    d = dataset(id_)
    ws = workspace_of(request)
    require_owner(d, ws)
    require_own(request, d, 'rename or edit this dataset', ws)
    editable = d.get('combined') or d['layout'] == 'project'
    if 'slides' in body and not editable:
        raise HTTPException(400, 'Only datasets with several samples can be edited this way; use Combine datasets')
    slides = combined_slides(body['slides'], ws, d['kind'], current=d) if 'slides' in body else None
    old_title = d['title']
    with lock:
        for k, n in (('title', 300), ('description', 2000)):
            if k in body:
                if k == 'description' and d['layout'] == 'project' and not d.get('combined'):
                    try:  # edited unless it is project.json's own text
                        folder = json.loads((Path(d['root']) / 'project.json').read_text()).get('description') or ''
                    except Exception:
                        folder = ''
                    d['descriptionEdited'] = str(body[k])[:n] != folder
                    if not d['descriptionEdited']:
                        d.pop('descriptionEdited')
                d[k] = str(body[k])[:n]
        if slides is not None:
            if not d.get('combined'):
                # a project folder: its project.json is not changed; the folder's own samples stay restorable
                d.setdefault('folderSlides', [dict(x) for x in d['slides']])
                d['edited'] = True
            d['slides'] = slides
            facts = combined_facts(slides)
            if not d.get('combined'):
                facts.pop('source')
            d.update(facts)
        if d['title'] != old_title:
            rename_in_combined(d, old_title)
        save_registry()
        record_library(d)
    return public(d)


def rename_in_combined(d, old_title):
    """A renamed dataset is renamed where it is a sample: combined (and edited) datasets of its workspace show it by
    its name. A sample still called by the old name takes the new one; one renamed inside the combined dataset keeps
    its own name. Call with the lock held."""
    single = len(samples_of(d)) <= 1
    for c in registry['datasets']:
        if c is d or c.get('owner') != d.get('owner') or not (c.get('combined') or c.get('edited')):
            continue
        changed = False
        for sl in c['slides']:
            if sl.get('fromDataset') != d['id']:
                continue
            if single and sl.get('title') == (sl.get('fromTitle') or old_title) == old_title:
                sl['title'] = d['title']
            sl['fromTitle'] = d['title']
            changed = True
        if changed:
            if c.get('combined'):
                c['source'] = combined_facts(c['slides'])['source']
            record_library(c)


def sync_sample_names():
    """At start: samples still named after a dataset renamed before renames reached combined datasets (2026-10-16)."""
    by = {d['id']: d for d in registry['datasets']}
    with lock:
        any_change = False
        for c in registry['datasets']:
            if not (c.get('combined') or c.get('edited')):
                continue
            changed = False
            for sl in c['slides']:
                m = by.get(sl.get('fromDataset'))
                if not m or m is c or sl.get('fromTitle') in (None, m['title']):
                    continue
                if len(samples_of(m)) <= 1 and sl.get('title') == sl.get('fromTitle'):
                    sl['title'] = m['title']
                sl['fromTitle'] = m['title']
                changed = True
            if changed:
                any_change = True
                if c.get('combined'):
                    c['source'] = combined_facts(c['slides'])['source']
                record_library(c)
        if any_change:
            save_registry()


@app.post('/hub/api/datasets/{id_}/restore')
def restore_samples(id_: str, request: Request):
    """An edited project dataset: back to the samples of its folder's project.json."""
    require_account(request, 'rename or edit a dataset')
    d = dataset(id_)
    ws = workspace_of(request)
    require_owner(d, ws)
    require_own(request, d, 'rename or edit this dataset', ws)
    if not d.get('folderSlides'):
        raise HTTPException(400, 'This dataset has its folder\'s samples')
    with lock:
        d['slides'] = d.pop('folderSlides')
        d.pop('edited', None)
        d.update(folder_facts(Path(d['root']), detect.inspect_folder(Path(d['root']))))
        save_registry()
        record_library(d)
    return public(d)


@app.delete('/hub/api/datasets/{id_}')
def remove_dataset(id_: str, request: Request, files: bool = False):
    d = dataset(id_)
    require_owner(d, workspace_of(request))
    if files and not d.get('combined') and not may_delete_files(request, d):
        require_account(request, 'delete files')
        raise HTTPException(403, f'Only {d["convertedBy"] + "," if d.get("convertedBy") else "the person"} who converted it{"," if d.get("convertedBy") else ""} '
                                 'or an administrator can delete these files')
    removed = None
    if d.get('combined'):
        files = False  # it only points at other datasets' files
    root = Path(d['root'])
    # other datasets showing these files: the same folder in another workspace, or a combined dataset's sample
    others = [x for x in registry['datasets'] if x['id'] != id_ and (x['root'] == d['root'] or any(
        sl.get('root') and (Path(sl['root']) == root or root in Path(sl['root']).parents) for sl in x['slides']))]
    if files and others:
        files = False  # another workspace still shows these files: only unregister
    if files:
        # only folders this hub generated (with a vizhub.json manifest), never source data
        if detect.read_manifest(root) and generated(d):
            shutil.rmtree(root)
            removed = str(root)
        else:
            raise HTTPException(400, 'Only folders generated by the hub can be deleted; this one is source data')
    with lock:
        registry['datasets'] = [x for x in registry['datasets'] if x['id'] != id_]
        save_registry()
    if removed:
        library_sync(force=True)  # its shared entry goes with the files
    return {'removed': id_, 'deletedFolder': removed, 'keptFor': sorted({x.get('ownerName') or '?' for x in others})}


# ---------- shared library: every workspace's datasets, for everyone

def library_public(e, ws, reg, may_hide=True):
    """An entry as the pages show it: whether the caller has it (and may take it off the list), and a link that opens
    it now (any workspace's)."""
    if e.get('combined'):
        cands = [d for d in reg if d.get('fromLibrary') == e['key'] or d['id'] == e.get('datasetId')]
    else:
        cands = [d for d in reg if d['root'] == e['root'] and not d.get('combined')]
    mine = next((d for d in cands if own(d, ws)), None)
    live = mine or next((d for d in cands if d.get('owner') == e.get('owner')), None) or (cands[0] if cands else None)
    out = {k: v for k, v in e.items() if k not in ('stamp', 'owner', 'hidden', 'convertedBy', 'account')}
    out.update(nSamples=len(e.get('slides') or []), mine=bool(mine), myUrl=view_url(mine) if mine else None,
               openUrl=view_url(live) if live else None, author=bool(ws) and e.get('owner') == ws['id'])
    out['mayHide'] = out['author'] and may_hide
    return out


def library_members(entries):
    """Keys of the entries a combined entry is made of (listed inside it, as in shared.ts): a sample's folder is, or is
    inside, their folder."""
    folders = {e['root'].rstrip('/'): e['key'] for e in entries if not e.get('combined')}
    out = set()
    for c in entries:
        for s in (c.get('slides') or []) if c.get('combined') else []:
            r = str(s.get('root') or '')
            out.update(k for f, k in folders.items() if r == f or r.startswith(f + '/'))
    return out


def library_entry(key):
    e = next((x for x in library['entries'] if x['key'] == key and not x.get('hidden')), None)
    if not e:
        raise HTTPException(404, 'No longer in the shared library: its files were removed')
    return e


@app.get('/hub/api/library')
def list_library(request: Request, kind: str = ''):
    """Everything any workspace has loaded, converted or combined (newest first), checked against the files."""
    ws = workspace_of(request, required=False)
    library_sync()
    with lock:
        reg = list(registry['datasets'])
        entries = [e for e in library['entries'] if not e.get('hidden') and (not kind or e['kind'] == kind)]
        return [library_public(e, ws, reg, may_edit(request, e, ws)) for e in sorted(entries, key=lambda e: -max(e.get('updated', 0), e.get('added', 0)))]


@app.post('/hub/api/library/add')
async def add_from_library(request: Request):
    """Add a shared dataset to the caller's workspace (nothing is copied or converted)."""
    ws = workspace_of(request)
    body = await request.json()
    library_sync()
    e = library_entry(str(body.get('key', '')))
    title = str(body.get('title') or '').strip()[:300] or e['title']
    reg = list(registry['datasets'])
    if e.get('combined'):
        mine = next((d for d in reg if own(d, ws) and (d.get('fromLibrary') == e['key'] or d['id'] == e.get('datasetId'))), None)
        if mine:
            return {'dataset': public(mine), 'existing': True}
        marker = sample_marker(e['kind'])
        slides = [{**s, 'fromTitle': s.get('fromTitle') or s['title']} for s in e['slides']
                  if file_state(Path(s['root']) / marker) != 'missing']
        if not slides:
            raise HTTPException(404, 'The samples of this combined dataset were removed')
        with lock:
            did = unique_id(title, f'{title}-{KIND_PATH[e["kind"]]}')
            d = dict(id=did, kind=e['kind'], title=title, description=e.get('description') or '', root=f'combined:{did}', layout='project',
                     combined=True, slides=slides, added=int(time.time()), job=None, owner=ws['id'], ownerName=ws['name'],
                     fromLibrary=e['key'], account=account_of(request), **combined_facts(slides))
            registry['datasets'].append(d)
            save_registry()
            record_library(d)
        return {'dataset': public(d)}
    # the viewer page it is added from (spatial, singlecell, crispr): a slide with tissue coordinates and an embedding
    # opens in either viewer (register_folder: viewer_kind); without it, in the one the folder suggests
    kind = body.get('kind') if isinstance(body.get('kind'), str) and body.get('kind') in KIND_PATH else None
    mine = next((d for d in reg if own(d, ws) and d['root'] == e['root'] and not d.get('combined') and (not kind or d['kind'] == kind)), None)
    if mine:
        return {'dataset': public(mine), 'existing': True}
    return {'dataset': public(register_folder(Path(e['root']), ws, title=title, source=e.get('source'), kind=kind,
                                               account=account_of(request)))}


@app.post('/hub/api/library/hide')
async def hide_from_library(request: Request):
    """Its author takes an entry off the shared list (it comes back if they add the dataset again)."""
    require_account(request, 'take a dataset off the shared list')
    ws = workspace_of(request)
    body = await request.json()
    e = library_entry(str(body.get('key', '')))
    if e.get('owner') != ws['id']:
        raise HTTPException(403, f'Only {e.get("ownerName") or "the workspace that added it"} can take it off the shared list')
    require_own(request, e, 'take it off the shared list', ws)
    with lock:
        e['hidden'] = True
        save_library()
    return {'hidden': e['key']}


# ---------- jobs

@app.get('/hub/api/jobs')
def list_jobs(request: Request, kind: str = ''):
    ws = workspace_of(request)
    mine = [j for j in jobs.values() if j.get('owner') == ws['id'] and (not kind or j.get('kind') == kind)]
    return [{**job_public(j), 'mayEdit': may_edit(request, j, ws), 'mayStop': may_stop(request, j, ws)} for j in sorted(mine, key=lambda j: -j['created'])[:50]]


@app.get('/hub/api/jobs/{jid}')
def get_job(jid: str, log: int = 40):
    j = jobs.get(jid)
    if not j:
        raise HTTPException(404, 'No such job')
    return job_public(j, log_lines=log)


def may_stop(request: Request, j, ws):
    # the shared access password stops any conversion of the workspace it chose: it can be continued
    return not may_change(request) or may_edit(request, j, ws)


@app.post('/hub/api/jobs/{jid}/cancel')
def cancel_job(jid: str, request: Request):
    j = jobs.get(jid)
    if not j:
        raise HTTPException(404, 'No such job')
    ws = workspace_of(request)
    if j.get('owner') != ws['id']:
        raise HTTPException(403, 'Only the workspace that started this conversion can stop it')
    if not may_stop(request, j, ws):
        require_own(request, j, 'stop this conversion', ws)
    if j['status'] in ('queued', 'running'):
        j.update(status='cancelled', message='Cancelled · converting the same file again continues from its checkpoints', finished=int(time.time()))
        with lock:
            if jid in waiting:
                waiting.remove(jid)
        proc = procs.get(jid)
        if proc:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except Exception:
                proc.terminate()
        save_jobs()
    return job_public(j)


@app.delete('/hub/api/jobs/{jid}')
def forget_job(jid: str, request: Request):
    require_account(request, 'delete conversion records')
    j, ws = jobs.get(jid), workspace_of(request)
    if j and j.get('owner') == ws['id'] and j['status'] not in ('queued', 'running'):
        require_own(request, j, 'delete this conversion record', ws)
        with lock:
            jobs.pop(jid, None)
            save_jobs()
        try:  # its log goes with it
            (STATE / 'jobs' / f'{jid}.log').unlink()
        except OSError:
            pass
    return {'ok': True}


# ---------- viewer API (the ATHENA viewers' /api/<kind>/projects and /api/data)

@app.get('/hub/api/projects')
def projects(kind: str, request: Request, include: str = ''):
    """Viewer picker: the caller's datasets of this viewer, plus `include` (a dataset opened by its link)."""
    ws = workspace_of(request, required=False)
    out = []
    inside = combined_into()
    for d in sorted(registry['datasets'], key=lambda d: d['title'].lower()):
        if d['kind'] != kind or not (own(d, ws) or d['id'] == include):
            continue
        if d['id'] in inside and d['id'] != include:  # picked from its combined dataset instead
            continue
        base = f'/hub/api/data/{d["id"]}'
        extra = {}
        if d['kind'] == 'crispr' and d.get('combined'):
            for sl in d['slides']:
                try:
                    pj = json.loads((Path(sl['root']) / 'project.json').read_text())
                except Exception:
                    continue
                src = registry_get(sl.get('fromDataset')) or {}
                source = sample_source(sl)
                out.append({**pj, 'id': d['id'], 'sample': sl['id'], 'group': d['title'], 'groupDescription': d.get('description') or '',
                            'title': sl['title'], 'url': f'{view_url(d)}?s={sl["id"]}', 'base': f'{base}/{sl["id"]}',
                            'arcs': f'/hub/api/arcs/{d["id"]}/{sl["id"]}', 'mine': own(d, ws), 'ownerName': d.get('ownerName'),
                            'reports': report_links(sl['root'], source),
                            # reports belong to the screen the sample comes from; its owner manages them
                            'reportsOf': src.get('id') if src.get('layout') == 'screen' else None,
                            'reportsEditable': bool(src) and own(src, ws) and src.get('layout') == 'screen',
                            **screen_extras(d['id'], sl['id'], sl['root'], source),
                            'slides': [], 'downloads': []})
            continue
        if d['layout'] == 'screen':
            try:
                extra = json.loads((Path(d['root']) / 'project.json').read_text())
            except Exception:
                extra = {}
        elif d.get('combined'):
            extra = {'description': d['description']} if d.get('description') else {}
        elif d['layout'] == 'project':
            try:
                pj = json.loads((Path(d['root']) / 'project.json').read_text())
                extra = {k: pj[k] for k in ('description', 'citation', 'sourceUrl', 'technology', 'species', 'tissue', 'panel', 'doi') if k in pj}
            except Exception:
                extra = {}
            if d.get('description'):  # edited in the hub (starts as project.json's)
                extra['description'] = d['description']
        if d['layout'] == 'screen':
            extra.update(reports=report_links(d['root'], d.get('source')), reportsOf=d['id'], reportsEditable=own(d, ws),
                         **screen_extras(d['id'], None, d['root'], d.get('source')))
        out.append({**extra, 'id': d['id'], 'title': d['title'], 'url': view_url(d), 'base': base, 'arcs': f'/hub/api/arcs/{d["id"]}', 'mine': own(d, ws),
                    'ownerName': d.get('ownerName'),
                    'technology': extra.get('technology') or d.get('technology'), 'species': extra.get('species') or d.get('species'),
                    'slides': [dict(id=s['id'], title=s['title'], base=f'{base}/{s["dir"]}'.rstrip('/'),
                                    **({'description': f'from {s["fromTitle"]}'} if s.get('fromTitle') else {})) for s in d['slides']],
                    'downloads': []})
    return out


RANGE = re.compile(r'bytes=(\d*)-(\d*)')


# --------------------------------------------------------------- reports (e.g. PerturbNMF gene program explorer)
# Interactive HTML pages that belong to a CRISPR screen, opened from the explorer. Kept per data folder in
# state/reports.json ({root: {"add": [{path, title}], "hide": [path]}}), so every workspace with the screen (and every
# combined dataset holding it) sees them; PerturbNMF reports next to the SCEPTRE results are found on their own.

reports = _load('reports.json', {})
_report_cache = {}  # source -> (time, [paths]) for found reports
_report_paths = {}  # report id -> path (filled when reports are listed)
REPORT_GLOBS = ['perturbnmf/gene_program_explorer/report/*.html', 'perturbnmf/**/report/*.html', '*/report/*GeneProgramExplorer*.html']


def found_reports(source):
    """PerturbNMF report pages near a screen's source file: in the folders up to three levels above it."""
    if not source or not source.startswith('/'):
        return []
    hit = _report_cache.get(source)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    paths = []
    folder = Path(source).parent
    for _ in range(4):
        for pattern in REPORT_GLOBS:  # the most specific first; the recursive one only when it finds nothing
            try:
                paths = [str(p) for p in sorted(folder.glob(pattern)) if p.is_file()]
            except OSError:
                paths = []
            if paths:
                break
        if paths or folder.parent == folder:
            break
        folder = folder.parent
    paths = list(dict.fromkeys(paths))[:20]
    _report_cache[source] = (time.time(), paths)
    return paths


def report_title(path):
    """The page's own <title> (a PerturbNMF report: "Gene Program Explorer"), else its file name."""
    try:
        with open(path, 'rb') as f:
            m = re.search(rb'<title[^>]*>(.*?)</title>', f.read(65536), re.I | re.S)
    except OSError:
        m = None
    title = re.sub(r'\s+', ' ', m.group(1).decode('utf-8', 'replace')).strip() if m else ''
    return (title or Path(path).stem.replace('_', ' '))[:120]


def report_list(root, source):
    """[{path, title, found}] for a screen folder: those added in the hub, then those found, minus hidden ones."""
    entry = reports.get(str(root)) or {}
    hidden = set(entry.get('hide') or [])
    out = [dict(path=r['path'], title=r.get('title') or report_title(r['path']), found=False) for r in entry.get('add') or []
           if os.path.isfile(r['path'])]
    seen = {r['path'] for r in out}
    out += [dict(path=p, title=report_title(p), found=True) for p in found_reports(source) if p not in seen and p not in hidden]
    return out


def report_id(path):
    rid = hashlib.sha1(path.encode()).hexdigest()[:12]
    _report_paths[rid] = path
    return rid


def report_links(root, source):
    return [dict(title=r['title'], url=f'/hub/api/reports/{report_id(r["path"])}/{quote(Path(r["path"]).name)}', found=r['found'])
            for r in report_list(root, source)]


@app.get('/hub/api/reports/{rid}/{rest:path}')
def report_file(rid: str, rest: str, request: Request):
    """A report page and the files next to it (its folder only)."""
    path = _report_paths.get(rid)
    if not path:  # not listed since the hub started: look through the screens
        for d in registry['datasets']:
            if d['kind'] == 'crispr':
                for sl in (d['slides'] or [dict(root=d['root'])]):
                    report_links(sl.get('root') or d['root'], sample_source(sl) if sl.get('root') else d.get('source'))
        path = _report_paths.get(rid)
    if not path:
        raise HTTPException(404, 'no such report')
    folder = Path(path).parent
    rel = posixpath.normpath(rest or Path(path).name)
    if rel.startswith(('..', '/')):
        raise HTTPException(400, 'bad path')
    target = folder / rel
    if file_state(target) != 'file':
        raise HTTPException(404, f'{rel} not found')
    return FileResponse(target, headers={'cache-control': 'private, max-age=300'})


def may_edit_report(request: Request, d, ws, link=None):
    """Unlink or rename a linked report (`link`: its record), or hide a found one. Everyone with the screen sees them, so
    having the screen in one's workspace is not enough: the account that linked it, or whose workspace has the screen and
    who converted it (or owns its source)."""
    user = account_of(request)
    return unlimited(request) or (bool(user) and (link or {}).get('account') == user) or (own_workspace(user, ws) and own_conversion(d, user))


def report_refused(link, action):
    return only([*([link['account']] if (link or {}).get('account') else []), 'the person who converted the screen (in their own workspace)'], action)


@app.get('/hub/api/datasets/{id_}/reports')
def dataset_reports(id_: str, request: Request):
    d = dataset(id_)
    ws = workspace_of(request)
    require_owner(d, ws)
    links = {r['path']: r for r in (reports.get(d['root']) or {}).get('add') or []}
    return [dict(r, url=f'/hub/api/reports/{report_id(r["path"])}/{quote(Path(r["path"]).name)}',
                 mayRemove=may_edit_report(request, d, ws, links.get(r['path']))) for r in report_list(d['root'], d.get('source'))]


@app.post('/hub/api/datasets/{id_}/reports')
async def add_report(id_: str, request: Request):
    """Link an HTML report to a screen (for everyone who has the screen)."""
    d = dataset(id_)
    ws = workspace_of(request)
    require_owner(d, ws)
    if d['kind'] != 'crispr' or d.get('combined'):
        raise HTTPException(400, 'Reports belong to a CRISPR screen (add them to the screens a combined dataset holds)')
    body = await request.json()
    p = checked_path(str(body.get('path') or '').strip())
    if not p.is_file() or p.suffix.lower() not in ('.html', '.htm'):
        raise HTTPException(400, 'Give an HTML file (.html)')
    title = str(body.get('title') or '').strip()[:120]
    with lock:
        entry = reports.setdefault(d['root'], {})
        link = next((r for r in entry.get('add') or [] if r['path'] == str(p)), None)
        if link and not may_edit_report(request, d, ws, link):
            raise HTTPException(403, 'This report is linked already; ' + (f'sign in with your {server_label()} account to rename it' if not may_change(request)
                                                                         else report_refused(link, 'rename it')))
        account = link.get('account') if link else account_of(request)
        entry['add'] = [r for r in entry.get('add') or [] if r['path'] != str(p)] + [
            dict(path=str(p), **({'title': title} if title else {}), **({'account': account} if account else {}))]
        entry['hide'] = [h for h in entry.get('hide') or [] if h != str(p)]
        _save('reports.json', reports)
    return dataset_reports(id_, request)


@app.delete('/hub/api/datasets/{id_}/reports')
def remove_report(id_: str, path: str, request: Request):
    """Unlink a report (a found one is hidden). The HTML file is never deleted."""
    require_account(request, 'unlink a report')
    d = dataset(id_)
    ws = workspace_of(request)
    require_owner(d, ws)
    with lock:
        entry = reports.get(d['root']) or {}
        link = next((r for r in entry.get('add') or [] if r['path'] == path), None)
        if not may_edit_report(request, d, ws, link):
            raise HTTPException(403, report_refused(link, 'remove this report'))
        reports[d['root']] = entry
        entry['add'] = [r for r in entry.get('add') or [] if r['path'] != path]
        # linking a report that is also found gives no right to hide it: it is then listed as found again
        if path in found_reports(d.get('source')) and may_edit_report(request, d, ws):
            entry['hide'] = list(dict.fromkeys((entry.get('hide') or []) + [path]))
        if not entry['add'] and not entry.get('hide'):
            reports.pop(d['root'], None)
        _save('reports.json', reports)
    return dataset_reports(id_, request)


# --------------------------------------------------------------- enhancer arcs for Genome Canvas

_TSS = {}


def tss_table(genome: str):
    """gene symbol -> (chrom, 0-based TSS) from resources/genes.<genome>.json.gz ({symbol: [chr, start, end, strand]})."""
    if genome not in _TSS:
        f = HERE / 'resources' / f'genes.{genome}.json.gz'
        if not f.is_file():
            return None
        import gzip
        genes = json.loads(gzip.decompress(f.read_bytes()))
        _TSS[genome] = {g: (c, int(s) - 1 if strand == '+' else int(e) - 1) for g, (c, s, e, strand) in genes.items()}
    return _TSS[genome]


@app.get('/hub/api/arcs/{id_}/{sample}/{which}.bedpe')
def enhancer_arcs_sample(id_: str, sample: str, which: str, genome: str = 'hg38'):
    """The same for one screen of a combined CRISPR dataset."""
    return enhancer_arcs(id_, which, genome, sample)


@app.get('/hub/api/arcs/{id_}/{which}.bedpe')
def enhancer_arcs(id_: str, which: str, genome: str = 'hg38', sample: str = ''):
    """Enhancer -> target-gene TSS links of an enhancer screen as BEDPE, for a Genome Canvas loop track
    (as the ATHENA locus view): `significant` or `all` tested pairs; score = |log2FC| (arc height)."""
    if which not in ('significant', 'all'):
        raise HTTPException(404, 'significant or all')
    d = dataset(id_)
    tss = tss_table(genome)
    if d['kind'] != 'crispr' or tss is None:
        raise HTTPException(404, f'no enhancer links for {genome}')
    folder = Path(d['root'])
    if sample or d.get('combined'):
        sl = next((x for x in d['slides'] if x['id'] == sample), None)
        if not sl or not sl.get('root'):
            raise HTTPException(404, f'no screen {sample}')
        folder = Path(sl['root'])
    p = folder / 'tests.json'
    if not p.is_file():
        raise HTTPException(404, 'not an enhancer screen')
    t = json.loads(p.read_text())
    col = {c: i for i, c in enumerate(t['columns'])}
    arcs = []
    for r in t['rows']:
        chrom, start, end, gene = r[col['chrom']], r[col['start']], r[col['end']], r[col['gene']]
        sig = bool(r[col['significant']])
        if not chrom or (which == 'significant' and not sig):
            continue
        chrom = chrom if str(chrom).startswith('chr') else f'chr{chrom}'
        hit = tss.get(gene)
        if not hit or hit[0] != chrom:
            continue
        lfc = float(r[col['log2fc']])
        name = f'{gene} log2FC {lfc:+.2f} · FDR {10 ** -float(r[col["nlog10padj"]]):.1e}' if sig else f'{gene} log2FC {lfc:+.2f} (n.s.)'
        arcs.append((chrom, int(start), int(end), chrom, hit[1], hit[1] + 1, name, f'{abs(lfc):.4f}', '.', '.'))
    arcs.sort(key=lambda a: (a[0], a[1], a[4]))
    body = ''.join('\t'.join(map(str, a)) + '\n' for a in arcs)
    # readable from Genome Canvas on another origin (e.g. the Mac app's local backend)
    return Response(body, media_type='text/plain', headers={'cache-control': 'private, max-age=300', 'access-control-allow-origin': '*'})


# ---------- module scores (module_score.py): AUCell AUC or Seurat AddModuleScore of a gene list, saved by label

MODULES = module_score.ModuleScores(STATE)


def slide_folder(base: str):
    """The folder of a slide from the viewer's data URL (/hub/api/data/<dataset>[/<sample>]), as data() serves it."""
    m = re.fullmatch(r'/hub/api/data/([^/]+)(?:/(.+?))?/?', str(base or ''))
    if not m:
        raise HTTPException(400, 'Not a dataset link')
    d = dataset(m.group(1))
    rel = posixpath.normpath(m.group(2) or '.')
    if rel.startswith(('..', '/')):
        raise HTTPException(400, 'bad path')
    sid, _, rest = rel.partition('/')
    sl = next((x for x in d['slides'] if x.get('root') and x['id'] == sid), None)
    folder = Path(sl['root']) / rest if sl else Path(d['root']) / ('' if rel == '.' else rel)
    if d.get('combined') and not sl:
        raise HTTPException(404, f'no sample {sid}')
    if file_state(folder / 'slide.json') != 'file':
        raise HTTPException(404, 'No slide there')
    return d, folder


def module_matrix(folder, assay):
    try:
        return module_score.Matrix(folder, assay or '')
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except (OSError, KeyError) as exc:
        raise HTTPException(400, f'This slide has no expression matrix ({exc})')


def module_genes(matrix, body):
    wanted = body.get('genes')
    wanted = module_score.parse_genes('\n'.join(map(str, wanted)) if isinstance(wanted, list) else wanted, matrix.names)
    if not wanted:
        raise HTTPException(400, 'Give some genes: separated by spaces, commas or new lines')
    idx, used, converted, missing = module_score.resolve(matrix.names, wanted[:2000])
    if not idx:
        raise HTTPException(400, f'None of the {len(wanted)} genes is in this dataset ({", ".join(wanted[:8])}…)')
    return idx, {'given': len(wanted), 'used': used, 'converted': converted, 'missing': missing}


def module_values(matrix, ranks, idx, method):
    if method == 'seurat':
        values, controls = module_score.seurat_score(matrix, ranks, idx)
        return values, {'method': 'seurat', 'controls': controls}
    return module_score.score(matrix, ranks, idx), {'method': 'auc', 'k': ranks.k}


@app.post('/hub/api/module-score')
async def compute_module_score(request: Request):
    """A gene list's score in every cell (float32, application/octet-stream; what was used in x-module). 202 with the
    progress while the slide's rank cache is built (once per slide and assay)."""
    body = await request.json()
    # reading the matrix and scoring take seconds on large datasets: off the event loop, so other requests go on
    return await run_in_threadpool(_compute_module_score, body)


def rank_cache_failed(folder, matrix):
    """A failed rank cache build: its error once (a 500 the page shows), so that the next request builds it again."""
    error = MODULES.take_error(folder, matrix)
    if error:
        raise HTTPException(500, f'Could not rank the genes: {error}')


HEADER_BUDGET = 16_000  # bytes of the x-module header (the gateway refuses header lines over 64 KiB)


def module_header(info):
    """x-module: what was used, with the lists cut to a bounded sample (their full lengths in nUsed, nMissing,
    nConverted)."""
    head = {**info, 'nUsed': len(info['used']), 'nMissing': len(info['missing']), 'nConverted': len(info['converted'])}
    n_used, n_missing, n_converted = 500, 200, 200
    while True:
        out = json.dumps({**head, 'used': info['used'][:n_used], 'missing': info['missing'][:n_missing],
                          'converted': dict(list(info['converted'].items())[:n_converted])})
        if len(out) <= HEADER_BUDGET or not (n_used or n_missing or n_converted):
            return out
        n_used, n_missing, n_converted = n_used // 2, n_missing // 2, n_converted // 2


def _compute_module_score(body):
    _, folder = slide_folder(body.get('base'))
    matrix = module_matrix(folder, body.get('assay'))
    idx, info = module_genes(matrix, body)
    ranks = MODULES.ranks(folder, matrix)
    if ranks is None:
        rank_cache_failed(folder, matrix)
        st = MODULES.status(folder, matrix)
        return JSONResponse({'building': True, 'progress': st.get('progress', 0), **info}, status_code=202)
    values, how = module_values(matrix, ranks, idx, str(body.get('method') or 'auc'))
    info.update(how)
    return Response(values.tobytes(), media_type='application/octet-stream', headers={'x-module': module_header(info)})


@app.get('/hub/api/module-scores')
def list_module_scores(base: str, request: Request):
    _, folder = slide_folder(base)
    ws = workspace_of(request, required=False)
    return [{**{k: v for k, v in x.items() if k != 'account'}, 'mayEdit': own(x, ws) and may_edit(request, x, ws)} for x in MODULES.saved(folder)]


@app.post('/hub/api/module-scores')
async def save_module_score(request: Request):
    """Save a score under a label: computed again here, kept as a float32 file beside the others of the slide."""
    ws = workspace_of(request)
    body = await request.json()
    return await run_in_threadpool(_save_module_score, request, ws, body)


def _save_module_score(request, ws, body):
    _, folder = slide_folder(body.get('base'))
    name = ' '.join(str(body.get('name') or '').split())[:80]
    if not name:
        raise HTTPException(400, 'Give the score a name')
    matrix = module_matrix(folder, body.get('assay'))
    idx, info = module_genes(matrix, body)
    ranks = MODULES.ranks(folder, matrix)
    if ranks is None:
        rank_cache_failed(folder, matrix)
        raise HTTPException(409, 'The genes are still being ranked: try again in a moment')
    values, how = module_values(matrix, ranks, idx, str(body.get('method') or 'auc'))
    entry = {'name': name, 'assay': matrix.key, **how, 'genes': info['used'], 'missing': info['missing'],
             'converted': info['converted'], 'owner': ws['id'], 'ownerName': ws['name'], 'account': account_of(request), 'created': int(time.time()),
             'min': float(values.min()), 'max': float(values.max())}
    saved = MODULES.save(folder, entry, values,
                         replace=lambda x: require_own(request, x, f'replace the score “{x["name"]}”; save it under another name', ws))
    return {k: v for k, v in saved.items() if k != 'account'}


@app.get('/hub/api/module-scores/values')
def module_score_values(base: str, id: str):
    _, folder = slide_folder(base)
    try:
        f = MODULES.values_file(folder, id)
    except KeyError:
        raise HTTPException(404, 'No such score')
    if not f.is_file():
        raise HTTPException(404, 'No such score')
    return FileResponse(f, media_type='application/octet-stream', headers={'cache-control': 'private, max-age=3600'})


@app.delete('/hub/api/module-scores')
def delete_module_score(base: str, id: str, request: Request):
    require_account(request, 'delete a saved score')
    ws = workspace_of(request)
    _, folder = slide_folder(base)
    x = next((x for x in MODULES.saved(folder) if x['id'] == id), None)
    if x and own(x, ws):
        require_own(request, x, 'delete this score', ws)
    try:
        MODULES.delete(folder, id, ws['id'])
    except KeyError:
        raise HTTPException(404, 'No such score')
    except PermissionError as exc:
        raise HTTPException(403, str(exc))
    return {'deleted': id}


# ---------- expression of chosen cells (expression.py): cells x genes matrices and grouped distributions (violins)

async def expression_params(request: Request):
    """Query parameters (a repeated one becomes a list), with a POST's JSON body on top."""
    p = {}
    for k in request.query_params.keys():
        vals = request.query_params.getlist(k)
        p[k] = vals if len(vals) > 1 else vals[0]
    if request.method == 'POST':
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, 'The body is not JSON')
        if not isinstance(body, dict):
            raise HTTPException(400, 'The body is a JSON object')
        p.update(body)
    return p


def expression_sample(id_, sample):
    """(dataset, sample, folder) of a spatial or single-cell dataset; `sample` may be left out when it has one."""
    d = dataset(id_)
    if d['kind'] not in ('spatial', 'singlecell'):
        raise HTTPException(400, f'“{d["title"]}” is not a spatial or single-cell dataset')
    slides = d['slides']
    s = next((x for x in slides if x['id'] == sample), None) if sample else (slides[0] if len(slides) == 1 else None)
    if not s:
        raise HTTPException(400, f'Pick a sample (sample=…): {", ".join(x["id"] for x in slides)}' if not sample
                            else f'No sample {sample!r}; there are: {", ".join(x["id"] for x in slides)}')
    folder = slide_dir(d, s)
    if file_state(folder / 'slide.json') != 'file':
        raise HTTPException(404, f'Sample {s["id"]} has no viewer data')
    return d, s, folder


def expression_matrix_of(folder, assay):
    try:
        return module_score.Matrix(folder, assay or '', genes_only=False)
    except (OSError, KeyError, ValueError) as exc:
        raise HTTPException(400, f'This sample has no expression matrix ({exc})')


def expression_cells(cells, p):
    """Cell numbers picked by the parameters: indices, cells (ids), mask, where / obs + values."""
    where = p.get('where') or {}
    if isinstance(where, str):
        try:
            where = json.loads(where)
        except ValueError:
            raise HTTPException(400, 'where is a JSON object: {"annotation": ["value", …]}')
    if not isinstance(where, dict):
        raise HTTPException(400, 'where is a JSON object: {"annotation": ["value", …]}')
    where = dict(where)
    if p.get('obs') and expression.as_list(p.get('values')):
        where[str(p['obs'])] = p['values']
    return expression.select(cells, p.get('indices'), p.get('cells'), p.get('mask'), where)


def expression_safe(name):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(name)).strip('_') or 'data'


@app.get('/hub/api/datasets/{id_}/expression')
def expression_info(id_: str):
    """What can be asked of a dataset's expression: samples, assays (with or without counts) and annotations."""
    d = dataset(id_)
    if d['kind'] not in ('spatial', 'singlecell'):
        raise HTTPException(400, f'“{d["title"]}” is not a spatial or single-cell dataset')
    out = []
    for s in d['slides']:
        try:
            _, _, folder = expression_sample(id_, s['id'])
            cells = expression.Cells(folder)
        except (HTTPException, OSError, ValueError):
            continue
        assays = [{'key': a.get('key') or 'main', 'label': a.get('label'), 'type': a.get('type'), 'nFeatures': a.get('nFeatures'),
                   'counts': (a.get('exprDtype') or cells.meta.get('exprDtype')) != 'float32', 'normalization': a.get('normalization')}
                  for a in cells.meta.get('assays') or [{'key': 'main', 'label': cells.meta.get('feature') or 'Gene expression', 'type': 'rna',
                                                         'nFeatures': len(cells.meta.get('genes') or []), 'normalization': cells.meta.get('normalization')}]]
        out.append({'id': s['id'], 'title': s.get('title'), 'nCells': cells.n, 'assays': assays, 'obs': cells.public()})
    return {'id': d['id'], 'title': d['title'], 'kind': d['kind'], 'samples': out}


@app.api_route('/hub/api/datasets/{id_}/matrix', methods=['GET', 'POST'])
async def expression_matrix(id_: str, request: Request):
    """Chosen cells x genes as a file: format csv / tsv / csv.gz / tsv.gz (cells as rows, or orient=genes) or mtx (a zip
    of a 10x-style Matrix Market folder); value counts or normalized (log1p(counts / total * 10,000))."""
    p = await expression_params(request)
    d, s, folder = expression_sample(id_, p.get('sample'))
    matrix = expression_matrix_of(folder, p.get('assay'))
    fmt = str(p.get('format') or 'csv').lower()
    value = str(p.get('value') or 'normalized').lower()
    orient = str(p.get('orient') or 'cells').lower()
    if fmt not in ('csv', 'tsv', 'csv.gz', 'tsv.gz', 'mtx'):
        raise HTTPException(400, 'format is csv, tsv, csv.gz, tsv.gz or mtx')
    if orient not in ('cells', 'genes'):
        raise HTTPException(400, 'orient is cells (a row per cell) or genes')
    try:
        expression.check_value(matrix, value)
        cells = expression.Cells(folder)
        genes, ginfo = expression.genes_of(matrix, p.get('genes'), limit=None if fmt == 'mtx' else 20000)
        rows, cinfo = expression_cells(cells, p)
        meta = [m for m in expression.as_list(p.get('meta')) if m]
        if len(meta) == 1 and ',' in str(meta[0]):
            meta = [m.strip() for m in str(meta[0]).split(',') if m.strip()]
        if p.get('obs') and p['obs'] not in meta:
            meta.append(p['obs'])
        meta = [cells.spec(m)['key'] for m in meta]
        stem = f'{expression_safe(d["id"])}_{expression_safe(s["id"])}_{value}'
        if fmt == 'mtx':
            body = expression.market_zip(matrix, cells, genes, rows, value, meta, folder=stem)
            name, media = f'{stem}.zip', 'application/zip'
        else:
            sep = ',' if fmt.startswith('csv') else '\t'
            lines = expression.dense_text(matrix, cells, genes, rows, value, sep, orient, meta)
            body = expression.gzipped(lines) if fmt.endswith('.gz') else (x.encode() for x in lines)
            name = f'{stem}.{fmt}'
            media = 'application/gzip' if fmt.endswith('.gz') else ('text/csv' if sep == ',' else 'text/tab-separated-values')
    except expression.Problem as exc:
        raise HTTPException(400, str(exc))
    info = {'sample': s['id'], 'assay': matrix.key, 'value': value, 'cells': int(len(rows)), 'genes': len(genes),
            'given': ginfo['given'], 'missing': ginfo['missing'][:50], 'converted': dict(list(ginfo['converted'].items())[:50]),
            'meta': meta, **cinfo}
    return StreamingResponse(body, media_type=media, headers={
        'content-disposition': f'attachment; filename="{name}"', 'x-matrix': json.dumps(info),
        'access-control-expose-headers': 'x-matrix', 'cache-control': 'no-store'})


@app.api_route('/hub/api/datasets/{id_}/distribution', methods=['GET', 'POST'])
async def expression_distribution(id_: str, request: Request):
    """One gene's (or a module score's, or a numeric annotation's) values in the chosen cells per group of `group` (a
    category annotation): densities, quartiles and sampled points for violin and ridge plots. 202 while a module
    score's rank cache is built."""
    p = await expression_params(request)
    # reading the matrix (and a module score's ranks) takes seconds on large datasets: off the event loop
    return await run_in_threadpool(_expression_distribution, id_, p)


def _expression_distribution(id_, p):
    d, s, folder = expression_sample(id_, p.get('sample'))
    cells = expression.Cells(folder)
    value = str(p.get('value') or 'normalized').lower()
    info = {}
    try:
        if p.get('gene'):
            matrix = expression_matrix_of(folder, p.get('assay'))
            expression.check_value(matrix, value)
            idx, ginfo = expression.genes_of(matrix, [str(p['gene'])])
            g = idx[0]
            vals = np.zeros(matrix.n, np.float64)
            c, v = expression.gene_values(matrix, g, value)
            vals[c] = v
            label = matrix.names[g]
            info.update(kind='gene', gene=label, assay=matrix.key, value=value, converted=ginfo['converted'])
        elif p.get('module'):
            m = next((x for x in MODULES.saved(folder) if x['id'] == p['module']), None)
            if not m:
                raise HTTPException(404, 'No such saved score')
            vals = np.fromfile(MODULES.values_file(folder, m['id']), dtype='<f4').astype(np.float64)
            label = m['name']
            info.update(kind='module', method=m.get('method'), genes=len(m.get('genes') or []))
        elif p.get('moduleGenes'):
            matrix = module_matrix(folder, p.get('assay'))
            idx, ginfo = module_genes(matrix, {'genes': p['moduleGenes']})
            ranks = MODULES.ranks(folder, matrix)
            if ranks is None:
                rank_cache_failed(folder, matrix)
                st = MODULES.status(folder, matrix)
                return JSONResponse({'building': True, 'progress': st.get('progress', 0)}, status_code=202)
            values, how = module_values(matrix, ranks, idx, str(p.get('method') or 'auc'))
            vals = values.astype(np.float64)
            label = str(p.get('label') or f'{"Seurat" if how["method"] == "seurat" else "AUC"} score')
            info.update(kind='module', method=how['method'], genes=len(ginfo['used']))
        elif p.get('metric'):
            o = cells.spec(p['metric'])
            if o['type'] != 'number':
                raise expression.Problem(f'{o["key"]} is not a number')
            vals = cells.column(o).astype(np.float64)
            label = o.get('label') or o['key']
            info.update(kind='metric', key=o['key'])
        else:
            raise HTTPException(400, 'Give a gene, a module (saved score id), moduleGenes or a metric')
        if len(vals) != cells.n:
            raise expression.Problem('These values do not match the cells of this sample')
        rows, cinfo = expression_cells(cells, p)
        group = str(p.get('group') or '')
        if group:
            o = cells.spec(group)
            if o['type'] != 'category':
                raise expression.Problem(f'Group by a category annotation; {o["key"]} is a number')
            codes, labels = cells.column(o), o['categories']
            info['group'] = {'key': o['key'], 'label': o.get('label') or o['key']}
        else:
            codes, labels = None, ['All cells']
            info['group'] = None
        try:
            points = max(0, min(2000, int(p['points']) if p.get('points') not in (None, '') else 300))
        except (TypeError, ValueError):
            raise expression.Problem('points is a number of cells (0 to 2000)')
        nonzero = str(p.get('nonzero') or '').lower() in ('1', 'true', 'yes')
        out = expression.distribution(vals, rows, codes, labels, nonzero=nonzero, points=points)
    except expression.Problem as exc:
        raise HTTPException(400, str(exc))
    return {'label': label, 'sample': s['id'], 'cells': int(len(rows)), **info, **cinfo, **out}


# --------------------------------------------------------------- screen links (other analyses, gene programs)
# Gene programs: a screen whose reports (added or found, see above) include a PerturbNMF program viewer
# (program_viewer.html, with `const PROGRAMS` / `const META` in the page) shows under each target the programs it
# changes, read from the report itself (each program's regulator volcano: META.regulator_names, log2FC x 100,
# -log10 adjusted p x 100 and the report's own significance flag), each linked to the program's page (#program-N).
#
# state/screen-links.json, keyed by a screen's data folder like reports.json (so every workspace and combined dataset
# with the screen sees it; edited by hand, read again when it changes), adds other analyses of the same targets and
# short program names:
#   {"<screen folder>": {"label": "SCEPTRE · IGVF", "note": "…",          the screen's own analysis
#                        "analyses": [{"id": "mixscale", "label": "Mixscale", "root": "<screen folder>", "note": "…"}],
#                        "programs": {"names": "<program-names.json>"}}}
# Analyses are screen folders (hub/converters/mixscale_to_viewer.py), switched in the viewer's header. A names file
# is {"programs": [{"id", "name", "category", "annotations": {…}}]}; without one the report's own labels are used.

_links = {'mtime': None, 'data': {}}
_program_cache = {}  # report path -> (mtime, parsed programs or None)


def screen_links():
    path = STATE / 'screen-links.json'
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    if mtime != _links['mtime']:
        _links.update(mtime=mtime, data=_load('screen-links.json', {}))
    return _links['data']


def report_programs(path):
    """program_reports.parse(path), cached until the file changes (None for a page that is not a program viewer)."""
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return None
    hit = _program_cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    try:
        out = program_reports.parse(path)
    except Exception as e:  # a page that only looks like one
        print(f'program viewer {path}: {e}', flush=True)
        out = None
    _program_cache[path] = (mtime, out)
    return out


def screen_program_report(root, source):
    """The first of a screen's reports that is a PerturbNMF program viewer: (path, url) or None."""
    for r in report_list(root, source):
        if report_programs(r['path']):
            return r['path'], f'/hub/api/reports/{report_id(r["path"])}/{quote(Path(r["path"]).name)}'
    return None


def screen_extras(id_, sample, root, source):
    """The analyses and gene programs of a screen folder, as the viewer reads them (empty when none)."""
    e = screen_links().get(str(root))
    e = e if isinstance(e, dict) else {}
    base = f'/hub/api/screen-links/{id_}/{sample or "_"}'
    out = {}
    others = []
    for a in e.get('analyses') or []:
        try:
            pj = json.loads((Path(a['root']) / 'project.json').read_text())
        except Exception:
            continue
        others.append(dict(id=a['id'], label=a.get('label') or a['id'], note=a.get('note') or '', method=pj.get('method') or '',
                           fdr=pj.get('fdr'), stats=pj.get('stats'), base=f'{base}/{quote(a["id"])}'))
    if others:
        out['analyses'] = [dict(id='', label=e.get('label') or 'Default', note=e.get('note') or ''), *others]
    found = screen_program_report(root, source)
    if found:
        out['programs'] = dict(url=f'{base}/programs.json', viewer=found[1])
    return out


def screen_programs(root, source):
    """programs.json of a screen: its program viewer's programs and regulators, with the names file's short names."""
    found = screen_program_report(root, source)
    if not found:
        return None
    data = dict(report_programs(found[0]))
    names_file = ((screen_links().get(str(root)) or {}).get('programs') or {}).get('names')
    if names_file:
        try:
            named = {int(p['id']): p for p in json.loads(Path(names_file).read_text())['programs']}
        except Exception:
            named = {}
        data['programs'] = [dict(p, **{k: named[p['id']][k] for k in ('name', 'category', 'annotations') if named.get(p['id'], {}).get(k)})
                            for p in data['programs']]
    return data


@app.get('/hub/api/screen-links/{id_}/{sample}/{rest:path}')
def screen_link_file(id_: str, sample: str, rest: str, request: Request):
    """programs.json, or a file of another analysis's folder (/<analysis id>/<file>), of a screen; open like /hub/api/data/."""
    d = dataset(id_)
    if sample == '_':
        root, source = d['root'], d.get('source')
    else:
        sl = next((x for x in d['slides'] if x.get('root') and x['id'] == sample), None)
        if not sl:
            raise HTTPException(404, f'no sample {sample}')
        root, source = sl['root'], sample_source(sl)
    if rest == 'programs.json':
        data = screen_programs(root, source)
        if not data:
            raise HTTPException(404, 'no program viewer among the screen\'s reports')
        return JSONResponse(data, headers={'cache-control': 'private, max-age=60'})
    e = screen_links().get(str(root)) or {}
    aid, _, rel = rest.partition('/')
    a = next((x for x in e.get('analyses') or [] if x.get('id') == aid), None)
    rel = posixpath.normpath(rel or '.')
    if not a or rel.startswith(('..', '/')) or '/' in rel:
        raise HTTPException(404, 'no such file')
    p = Path(a['root']) / rel
    if file_state(p) != 'file':
        raise HTTPException(404, f'{rel} not found')
    return serve_range(p, request)


@app.get('/hub/api/data/{id_}/{rest:path}')
def data(id_: str, rest: str, request: Request):
    d = dataset(id_)
    rel = posixpath.normpath(rest)
    if rel.startswith(('..', '/')) or '/../' in rel:
        raise HTTPException(400, 'bad path')
    # /<sample id>/<file> of a sample with its own folder (combined or edited datasets) -> that folder
    sid, _, rest_ = rel.partition('/')
    sl = next((x for x in d['slides'] if x.get('root') and x['id'] == sid), None)
    if sl:
        p = Path(sl['root']) / rest_
    elif d.get('combined'):
        raise HTTPException(404, f'no sample {sid}')
    else:
        p = Path(d['root']) / rel
    state = file_state(p)
    if state == 'unknown':
        raise HTTPException(503, f'{rel} cannot be read right now (no permission, or its volume is not available)')
    if state != 'file':
        raise HTTPException(404, f'{rel} not found')
    return serve_range(p, request)


def serve_range(p: Path, request: Request):
    """A data file, whole or the byte range asked for (the viewers read Perturb-seq blocks by range)."""
    size = p.stat().st_size
    headers = {'accept-ranges': 'bytes', 'cache-control': 'private, max-age=300'}
    m = RANGE.fullmatch(request.headers.get('range', '').strip())
    if not m:
        return FileResponse(p, headers=headers)
    a, b = m.groups()
    if a == '':
        start, end = max(0, size - int(b)), size - 1
    else:
        start, end = int(a), min(size - 1, int(b) if b else size - 1)
    if start > end or start >= size:
        return Response(status_code=416, headers={'content-range': f'bytes */{size}'})
    length = end - start + 1
    if length <= 32 << 20:
        with open(p, 'rb') as f:
            f.seek(start)
            body = f.read(length)
        return Response(body, status_code=206, media_type='application/octet-stream',
                        headers={**headers, 'content-range': f'bytes {start}-{end}/{size}'})

    def chunks():
        with open(p, 'rb') as f:
            f.seek(start)
            left = length
            while left:
                buf = f.read(min(left, 1 << 20))
                if not buf:
                    break
                left -= len(buf)
                yield buf
    return StreamingResponse(chunks(), status_code=206, media_type='application/octet-stream',
                             headers={**headers, 'content-range': f'bytes {start}-{end}/{size}', 'content-length': str(length)})


for _jid in interrupted:  # conversions cut off by a restart continue from their checkpoints
    enqueue(_jid)

library_seed()
_library_hourly(check=False)


sync_sample_names()


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(app, host=CONFIG.get('host', '127.0.0.1'), port=int(CONFIG.get('port', 8893)), proxy_headers=True,
                forwarded_allow_ips='127.0.0.1', log_level='info', access_log=False)
