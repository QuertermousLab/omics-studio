// Download: links, provider delivery e-mails, s3:// addresses, GEO / SRA accessions -> a folder on the server.

import { $, RunPanel, bindBrowse, esc, fmtBytes, pathField, showScript, store, toast, wb } from './common';
import { bclLink } from './links';

interface Transport { scheme: string; host?: string; port?: number; path?: string; user?: string; has_password?: boolean }
interface Source { id: string; kind: string; label: string; transports?: Transport[]; bucket?: string; key?: string; profile?: string; region?: string; accession?: string }
/** A folder (with what is below it) or a file of the listing. */
interface Row { name: string; dir: boolean; files: number; bytes: number | null; fastq: number }
interface Folder { path: string; offset: number; total: number; entries: Row[] }
interface Listed { transport_used: string | null; errors: string[]; truncated?: boolean; totals: { files: number; bytes: number; sized: boolean; approx: boolean }; contents?: Contents; folder: Folder }
interface Contents { fastq: number; runs: string[]; truncated: boolean }
interface GeoFile { name: string; url: string; bytes?: number | null }
interface GeoRun { run: string; layout?: string; bytes?: number; reads?: number; fastq?: { url: string; bytes?: number; md5?: string }[] }
interface GeoSample { gsm: string; title: string; runs: GeoRun[]; supplementary: GeoFile[] }
interface Geo { accession: string; title: string; summary?: string; samples: GeoSample[]; series_supplementary: GeoFile[]; warnings?: string[] }

const EXAMPLE = `Paste one or more of:
  ftp://… or https://… (a file or a folder)
  sftp://user@host:port/path
  a whole delivery e-mail (Novogene, MedGenome, …): host, port, account and password are read from it
  s3://bucket/path/to/folder
  a GEO or SRA accession: GSE123456, GSM…, SRP…, PRJNA…, SRR…`;

export function downloadPage(root: HTMLElement) {
  let sources: Source[] = [];
  let current: Source | null = null;
  let listed: Listed | null = null;
  let picked = new Map<string, Row>();  // chosen folders and files of the listing, by path; none: everything
  let selected = new Set<string>();  // GEO / SRA: chosen runs and files
  let geo: Geo | null = null;
  let contents: Contents | undefined;
  root.innerHTML = `<header class="wb-head"><h1>Download data</h1>
      <p class="muted">Sequencing deliveries and public data to a folder on the lab server you choose, downloaded there. SFTP, lftp, scp
      and HTTPS are tried in turn (ports are sometimes blocked); downloads resume after interruptions and MD5 sums are checked when the delivery has them.</p></header>
    <section class="card wb-card"><h3>1 · What to download</h3>
      <textarea class="input mono wb-paste" name="paste" rows="7" spellcheck="false" placeholder="${esc(EXAMPLE)}"></textarea>
      <div class="wb-row"><button type="button" class="btn btn--primary" data-read>Read</button>
        <span class="muted small">Passwords in a pasted e-mail stay on the server (in memory) and are given to the download only.</span></div>
      <div data-warnings></div><div data-sources class="wb-sources"></div></section>
    <section class="card wb-card" data-pick hidden><h3>2 · Choose files</h3><div data-pick-body></div></section>
    <section class="card wb-card" data-run></section>
    <section class="card wb-card" data-dest><h3>4 · Destination<span data-on></span></h3>
      <p class="muted small" data-newfolder hidden>Without an account the files go into a new folder (use Subfolder to name one): existing files are never changed or replaced.</p>
      <div class="wb-grid3">${pathField('dest', 'Destination folder', '', { placeholder: '/…' })}
        <label class="wb-field"><span>Keep the source's folders</span><select class="input" name="keep"><option value="">the delivered folder only (default)</option>
          <option value="2">its last 2 levels</option><option value="3">its last 3 levels</option><option value="all">the whole source path</option>
          <option value="0">none (its contents directly in the destination)</option></select></label>
        <label class="wb-field"><span>Subfolder <small class="muted">(optional)</small></span><input class="input mono" name="subfolder" placeholder="e.g. 2026-11_novogene" /></label>
        <label class="wb-field" data-geo-only hidden><span>GEO FASTQ names</span><select class="input" name="rename"><option value="run">SRR run accessions</option><option value="gsm_title">GSM and sample title</option></select></label>
        <label class="wb-check"><input type="checkbox" name="md5" checked /> Check MD5 sums</label>
        <label class="wb-field"><span>Parallel transfers</span><input class="input" type="number" min="1" max="32" name="parallel" value="4" /></label>
      </div>
      <div class="wb-row"><button type="button" class="btn btn--light" data-plan>Show final paths</button></div>
      <div data-plan-out></div></section>
    <div class="wb-actions"><button type="button" class="btn btn--light" data-check>Check the destination</button><button type="button" class="btn btn--light" data-preview>Show script</button>
      <span class="spacer"></span><button type="button" class="btn btn--primary" data-start>Start download</button></div>`;
  const run = new RunPanel($('[data-run]', root), 'download', { title: '3 · Server', key: 'dl:server', shared: true,
    intro: 'Not every server reaches every storage: choose the one that has the folder the data should go to. The network matters for a download, not the load.' });
  $('[data-dest]', root).append(run.checks);  // next to the folder it checks
  bindBrowse(root, {}, run);
  // each server has its own destination: a folder of one may not exist, or be another one, on the next
  const destKey = () => (run.isDefault ? 'dl:dest' : `dl:dest:${run.selected}`);
  run.onGuest = (guest) => { $('[data-newfolder]', root).hidden = !guest; };
  let first = true;
  run.onServer = (s) => {
    const dest = $<HTMLInputElement>('[name=dest]', root);
    if (!first || !dest.value) dest.value = store.get(destKey());
    first = false;
    $('[data-on]', root).textContent = ` on ${s.name}`;
    $('[data-plan-out]', root).innerHTML = '';
    if (contents) showContents(contents);  // its link names the server
  };
  const val = (n: string) => root.querySelector<HTMLInputElement>(`[name="${n}"]`)?.value.trim() ?? '';

  me();
  async function me() {
    const m = await wb<{ download: boolean }>('me');
    if (!m.download) $('[data-sources]', root).innerHTML = '<p class="err">The download module is not installed on the server yet.</p>';
  }

  function transportText(t: Transport) {
    return `${t.scheme}://${t.user ? `${esc(t.user)}@` : ''}${esc(t.host ?? '')}${t.port ? `:${t.port}` : ''}${esc(t.path ?? '')}${t.has_password ? ' 🔑' : ''}`;
  }
  function renderSources() {
    $('[data-sources]', root).innerHTML = sources.map((s) => `<button type="button" class="wb-source ${current?.id === s.id ? 'sel' : ''}" data-source="${esc(s.id)}">
      <span class="chip">${esc(s.kind)}</span><b>${esc(s.label)}</b>
      <span class="muted small mono">${s.kind === 's3' ? `s3://${esc(s.bucket)}/${esc(s.key)} · profile ${esc(s.profile)} (${esc(s.region)})`
        : s.kind === 'geo' || s.kind === 'sra' ? esc(s.accession) : (s.transports ?? []).map(transportText).join(' · or ')}</span></button>`).join('');
  }

  $('[data-read]', root).onclick = async () => {
    const text = val('paste');
    if (!text) return toast('Paste something first');
    try {
      const r = await wb<{ sources: Source[]; warnings: string[] }>('download/parse', { text });
      sources = r.sources;
      $('[data-warnings]', root).innerHTML = r.warnings.map((w) => `<p class="notice small">${esc(w)}</p>`).join('');
      if (!sources.length) toast('Nothing to download was found in the text');
      current = null;
      renderSources();
      if (sources.length === 1) choose(sources[0].id);
    } catch (err) { toast(esc((err as Error).message)); }
  };
  $('[data-sources]', root).addEventListener('click', (ev) => {
    const b = (ev.target as HTMLElement).closest<HTMLElement>('[data-source]');
    if (b) choose(b.dataset.source!);
  });

  async function choose(id: string) {
    current = sources.find((s) => s.id === id) ?? null;
    listed = null; picked = new Map(); selected = new Set(); geo = null; contents = undefined;
    renderSources();
    const pick = $('[data-pick]', root), body = $('[data-pick-body]', root);
    pick.hidden = !current;
    $('[data-geo-only]', root).hidden = !(current && (current.kind === 'geo' || current.kind === 'sra'));
    if (!current) return;
    if (current.kind === 'geo' || current.kind === 'sra') {
      body.innerHTML = `<p class="muted">Looking up ${esc(current.accession)} at GEO / ENA…</p>`;
      try { geo = await wb<Geo>('download/geo', { accession: current.accession, source: current.id }); renderGeo(); }
      catch (err) { body.innerHTML = `<p class="err">${esc((err as Error).message)}</p>`; }
      return;
    }
    body.innerHTML = `<p class="muted small">Everything is downloaded unless you list the files and choose some.</p>
      <div class="wb-row"><button type="button" class="btn btn--light" data-list>List files</button><span class="muted small" data-list-note></span></div><div data-contents></div><div data-tree></div>`;
  }

  function renderGeo() {
    const body = $('[data-pick-body]', root);
    if (!geo) return;
    const fq = (r: GeoRun) => (r.fastq ?? []).reduce((a, f) => a + (f.bytes ?? 0), 0);
    body.innerHTML = `<h4>${esc(geo.accession)}: ${esc(geo.title)}</h4>${geo.summary ? `<p class="muted small wb-clamp">${esc(geo.summary)}</p>` : ''}
      ${(geo.warnings ?? []).map((w) => `<p class="notice small">${esc(w)}</p>`).join('')}
      <div class="wb-row"><button type="button" class="btn btn--light btn--sm" data-geo-all="fastq">All raw FASTQ</button>
        <button type="button" class="btn btn--light btn--sm" data-geo-all="supp">All processed files</button><button type="button" class="btn btn--quiet btn--sm" data-geo-all="none">None</button>
        <span class="muted small" data-geo-count></span></div>
      ${geo.series_supplementary.length ? `<h4>Series files (processed)</h4><ul class="wb-filelist">${geo.series_supplementary.map((f) => fileItem(`supp:${f.url}`, f.name, f.bytes)).join('')}</ul>` : ''}
      <div class="table-wrap"><table class="table wb-table"><thead><tr><th>Sample</th><th>Raw FASTQ (runs)</th><th>Processed files</th></tr></thead><tbody>
      ${geo.samples.map((s) => `<tr><td><b>${esc(s.gsm)}</b><br><span class="small">${esc(s.title)}</span></td>
        <td>${s.runs.map((r) => fileItem(`fastq:${r.run}`, `${r.run}${r.layout ? ` · ${r.layout.toLowerCase()}` : ''}`, fq(r))).join('') || '<span class="muted small">none</span>'}</td>
        <td>${s.supplementary.map((f) => fileItem(`supp:${f.url}`, f.name, f.bytes)).join('') || '<span class="muted small">none</span>'}</td></tr>`).join('')}
      </tbody></table></div>`;
    countGeo();
  }
  const fileItem = (key: string, name: string, bytes?: number | null) =>
    `<label class="wb-check wb-fileitem"><input type="checkbox" data-sel="${esc(key)}" ${selected.has(key) ? 'checked' : ''} /> <span class="mono small">${esc(name)}</span> <span class="muted small">${bytes ? fmtBytes(bytes) : ''}</span></label>`;
  function countGeo() {
    const n = $('[data-geo-count]', root);
    if (n) n.textContent = `${selected.size} chosen`;
  }

  /** One line: is this delivery FASTQ, or a run folder to convert after the download? */
  async function showContents(c?: Contents) {
    const box = root.querySelector<HTMLElement>('[data-contents]'), source = current;
    if (!box) return;
    if (!c || !listed?.totals.files) { box.innerHTML = ''; return; }
    const n = listed.totals.files.toLocaleString();
    const cut = c.truncated ? `<p class="notice small">Only the first ${n} files were listed; everything is still downloaded unless you choose files.</p>` : '';
    const fastq = c.fastq ? `${c.truncated ? 'at least ' : ''}${c.fastq} FASTQ file${c.fastq === 1 ? '' : 's'}` : '';
    if (!c.runs.length) {
      box.innerHTML = cut + (fastq ? `<p class="small"><span class="chip chip--ok">FASTQ</span> ${fastq}: ready to use after the download, nothing to convert.</p>`
        : c.truncated ? '' : '<p class="small muted">Neither FASTQ files nor an Illumina run folder here.</p>');
      return;
    }
    // where the run will be, when a destination is given already
    let path = '';
    try { path = (await wb<{ bcl_runs?: string[] }>('download/plan', request())).bcl_runs?.[0] ?? ''; } catch { /* no destination yet: a link without the path */ }
    if (current !== source) return;
    box.innerHTML = `${cut}<p class="small"><span class="chip chip--warn">BCL</span> ${c.runs.length === 1 ? 'An Illumina run folder' : `${c.runs.length} Illumina run folders`} (raw BCL files${fastq ? `, and ${fastq}` : ''}):
      convert it after the download in <a href="${esc(path ? bclLink(path, run.selected) : '/workbench/bcl/')}">BCL to FASTQ</a>.</p>`;
  }

  // ---- the listed files: folders are fetched when they are opened, a part at a time

  let rows = new Map<string, Row>();  // what the tree shows, by path
  const join = (folder: string, name: string) => (folder ? `${folder}/${name}` : name);
  const parents = (path: string) => path.split('/').slice(0, -1).map((_, i, all) => all.slice(0, i + 1).join('/'));
  const nFiles = (n: number) => `${n.toLocaleString()} file${n === 1 ? '' : 's'}`;
  const size = (bytes: number | null) => (bytes ? `${listed?.totals.approx ? '~' : ''}${fmtBytes(bytes)}` : '');
  const more = (cut?: boolean) => (cut ? 'at least ' : '');

  function treeRows(f: Folder) {
    const left = f.total - f.offset - f.entries.length;
    return f.entries.map((e) => {
      const path = join(f.path, e.name);
      rows.set(path, e);
      const facts = e.dir ? [`${more(listed?.truncated)}${nFiles(e.files)}`, size(e.bytes)].filter(Boolean).join(', ') : size(e.bytes);
      return `<li data-node="${esc(path)}"><div class="wb-node">
        ${e.dir ? `<button type="button" class="icon-btn ghost sm" data-open aria-expanded="false" aria-label="Open ${esc(e.name)}"><svg class="icon"><use href="#i-chevron-down"/></svg></button>` : '<span class="wb-node__space"></span>'}
        <label><input type="checkbox" data-pick="${esc(path)}" /><svg class="icon"><use href="#i-${e.dir ? 'folder' : 'file'}"/></svg><span class="mono small wb-node__name">${esc(e.name)}</span></label>
        ${e.dir && e.fastq ? `<span class="chip chip--ok">${e.fastq.toLocaleString()} FASTQ</span>` : ''}<span class="muted small wb-node__facts">${facts}</span></div></li>`;
    }).join('') + (left > 0 ? `<li><button type="button" class="btn btn--quiet btn--sm" data-more="${f.offset + f.entries.length}">Show more (${left.toLocaleString()} left)</button></li>` : '');
  }
  function renderTree() {
    const box = $('[data-tree]', root), t = listed!.totals;
    rows = new Map();
    // one file: nothing to choose
    if (!t.files || (t.files === 1 && listed!.folder.entries[0]?.name === '')) { box.innerHTML = t.files ? `<p class="small muted">One file${t.bytes ? `, ${size(t.bytes)}` : ''}.</p>` : ''; return; }
    box.innerHTML = `<div class="wb-row"><label class="wb-check"><input type="checkbox" data-tree-all checked /> Everything (${listed!.truncated ? 'more than ' : ''}${nFiles(t.files)}${t.bytes ? `, ${size(t.bytes)}` : ''})</label>
      <span class="small" data-picked></span></div>
      <ul class="wb-tree" data-folder="">${treeRows(listed!.folder)}</ul>`;
    openFastq(box, listed!.folder);
    markTree();
  }
  /** FASTQ folders are opened at once, unless there are many (one per sample). */
  function openFastq(ul: HTMLElement, f: Folder) {
    const hits = f.entries.filter((e) => e.dir && e.fastq);
    if (f.offset || hits.length > 2) return;
    for (const e of hits) { const li = ul.querySelector<HTMLElement>(`[data-node="${CSS.escape(join(f.path, e.name))}"]`); if (li) openFolder(li); }
  }
  async function openFolder(li: HTMLElement) {
    const b = $<HTMLButtonElement>('[data-open]', li), open = b.getAttribute('aria-expanded') !== 'true';
    b.setAttribute('aria-expanded', String(open));
    let ul = li.querySelector<HTMLElement>(':scope > ul');
    if (ul) { ul.hidden = !open; return; }
    ul = document.createElement('ul');
    ul.dataset.folder = li.dataset.node!;
    li.append(ul);
    await fill(ul, 0);
  }
  async function fill(ul: HTMLElement, offset: number) {
    const of = listed, last = ul.lastElementChild;
    if (offset) last?.remove(); else ul.innerHTML = '<li class="muted small">Loading…</li>';
    try {
      const f = await wb<Folder>('download/folder', { source: current?.id, path: ul.dataset.folder, offset });
      if (listed !== of) return;
      if (!offset) ul.innerHTML = '';
      ul.insertAdjacentHTML('beforeend', treeRows(f));
      openFastq(ul, f);
      markTree();
    } catch (err) {
      if (offset && last) ul.append(last); else ul.innerHTML = `<li class="err small">${esc((err as Error).message)}</li>`;
    }
  }
  /** Tick a folder (what is below it is then part of it) or a file. */
  function pick(path: string, on: boolean) {
    if (on) {
      for (const p of [...picked.keys()]) if (p.startsWith(`${path}/`)) picked.delete(p);
      picked.set(path, rows.get(path)!);
    } else picked.delete(path);
    run.checks.hidden = true;
    $('[data-plan-out]', root).innerHTML = '';
    markTree();
  }
  function markTree() {
    const partly = new Set([...picked.keys()].flatMap(parents));
    root.querySelectorAll<HTMLInputElement>('[data-pick]').forEach((box) => {
      const path = box.dataset.pick!, above = parents(path).some((p) => picked.has(p));
      box.checked = above || picked.has(path);
      box.disabled = above;
      box.indeterminate = !box.checked && partly.has(path);
    });
    const all = root.querySelector<HTMLInputElement>('[data-tree-all]');
    if (!all) return;
    all.checked = !picked.size;
    const chosen = [...picked.values()], bytes = chosen.reduce((a, e) => a + (e.bytes ?? 0), 0);
    $('[data-picked]', root).innerHTML = chosen.length ? `<b>Chosen:</b> ${more(listed?.truncated && chosen.some((e) => e.dir))}${nFiles(chosen.reduce((a, e) => a + e.files, 0))}${bytes ? `, ${size(bytes)}` : ''}`
      : '<span class="muted">Tick folders or files to download only those.</span>';
  }

  root.addEventListener('click', async (ev) => {
    const t = ev.target as HTMLElement;
    const opener = t.closest<HTMLElement>('[data-open]'), further = t.closest<HTMLElement>('[data-more]');
    if (opener) openFolder(opener.closest<HTMLElement>('[data-node]')!);
    if (further) fill(further.closest<HTMLElement>('[data-folder]')!, +further.dataset.more!);
    if (t.closest('[data-list]') && current) {
      const note = $('[data-list-note]', root);
      note.textContent = 'Listing…';
      try {
        const source = current, r = await wb<Listed>('download/list', { source: source.id });
        if (current !== source) return;
        note.textContent = `${r.transport_used ? `Listed via ${r.transport_used}` : 'The files could not be listed'}${r.errors?.length ? ` (${r.errors.join('; ')})` : ''}`;
        listed = r; picked = new Map();
        renderTree();
        contents = r.contents;
        showContents(contents);
      } catch (err) { note.textContent = ''; toast(esc((err as Error).message)); }
    }
    const all = t.closest<HTMLElement>('[data-geo-all]');
    if (all && geo) {
      selected = new Set();
      if (all.dataset.geoAll === 'fastq') geo.samples.forEach((s) => s.runs.forEach((r) => selected.add(`fastq:${r.run}`)));
      if (all.dataset.geoAll === 'supp') { geo.series_supplementary.forEach((f) => selected.add(`supp:${f.url}`)); geo.samples.forEach((s) => s.supplementary.forEach((f) => selected.add(`supp:${f.url}`))); }
      renderGeo();
    }
  });
  root.addEventListener('change', (ev) => {
    const t = ev.target as HTMLInputElement;
    if (t.dataset.sel) { if (t.checked) selected.add(t.dataset.sel); else selected.delete(t.dataset.sel); countGeo(); }
    if (t.dataset.pick) pick(t.dataset.pick, t.checked);
    if (t.dataset.treeAll !== undefined) { picked.clear(); markTree(); }
    if (['dest', 'keep', 'subfolder'].includes(t.name)) showContents(contents);  // the link says where the run will be
    if (t.name === 'dest') { store.set(destKey(), t.value.trim()); run.checks.hidden = true; $('[data-plan-out]', root).innerHTML = ''; }
  });

  function selection() {
    if (!current) return null;
    if (current.kind === 'geo' || current.kind === 'sra') {
      if (!geo) return [];
      const out: unknown[] = [];
      for (const key of selected) {
        const [type, ...rest] = key.split(':');
        const v = rest.join(':');
        if (type === 'fastq') {
          const s = geo.samples.find((x) => x.runs.some((r) => r.run === v));
          out.push({ type: 'fastq', run: v, gsm: s?.gsm, title: s?.title });
        } else out.push({ type: 'supplementary', url: v });
      }
      return out;
    }
    if (!picked.size) return null;
    return [...picked].map(([path, row]) => ({ path, dir: row.dir }));
  }
  function options() {
    const keep = val('keep');
    return { keep_levels: keep === '' || keep === 'all' ? undefined : +keep, strip_levels: keep === 'all' ? 0 : undefined,
      subfolder: val('subfolder') || undefined, rename: val('rename') || 'run',
      verify_md5: !!root.querySelector<HTMLInputElement>('[name=md5]')?.checked, parallel: +val('parallel') || 4 };
  }
  function request() {
    if (!current) throw new Error('Read the source and choose it first');
    const sel = selection();
    if ((current.kind === 'geo' || current.kind === 'sra') && !(sel as unknown[]).length) throw new Error('Choose the files to download');
    if (!val('dest').startsWith('/')) throw new Error(`Give the destination folder on ${run.serverName}`);
    return { source: current.id, selection: sel, dest: val('dest'), options: options() };
  }
  $('[data-plan]', root).onclick = async () => {
    try {
      const p = await wb<{ root: string; files: { src: string; dest: string; bytes?: number }[]; notes: string[]; count: number; bytes: number }>('download/plan', { ...(await run.choice()), ...request() });
      $('[data-plan-out]', root).innerHTML = `<p>Files go to <b class="mono">${esc(p.root)}</b> — ${p.count.toLocaleString()} item${p.count === 1 ? '' : 's'}${p.bytes ? `, ${fmtBytes(p.bytes)}` : ''}:</p>
        <ul class="wb-filelist wb-planlist">${p.files.map((f) => `<li class="mono small"><span class="muted">${esc(f.src)}</span> → ${esc(f.dest)}</li>`).join('')}
        ${p.count > p.files.length ? `<li class="muted small">… and ${(p.count - p.files.length).toLocaleString()} more</li>` : ''}</ul>${(p.notes ?? []).map((n) => `<p class="muted small">${esc(n)}</p>`).join('')}`;
    } catch (err) { toast(esc((err as Error).message)); }
  };
  $('[data-preview]', root).onclick = async () => {
    try { showScript((await wb<{ script: string }>('download/plan', { ...(await run.choice()), ...request() })).script, 'Download script'); }
    catch (err) { toast(esc((err as Error).message)); }
  };
  $('[data-check]', root).onclick = async () => {
    try {
      if (!val('dest').startsWith('/')) throw new Error(`Give the destination folder on ${run.serverName}`);
      const where = await run.choice(), dest = val('dest');
      // what this source needs is checked too (its programs, the bucket's AWS profile) once one has been read
      const r = await wb('check', { ...where, kind: 'download', params: { output: dest, source: current?.id, selection: selection(), options: options() } });
      if (run.selected === where.server && val('dest') === dest) run.showChecks(r);
    } catch (err) { toast(esc((err as Error).message)); }
  };
  $('[data-start]', root).onclick = async () => {
    const b = $<HTMLButtonElement>('[data-start]', root);
    try {
      const req = request();
      b.disabled = true;
      const job = await wb<{ id: string }>('download/run', { ...(await run.choice()), ...req });
      location.href = `/workbench/jobs/${job.id}/`;
    } catch (err) { toast(esc((err as Error).message)); }
    finally { b.disabled = false; }
  };
}
