// BCL to FASTQ: an Illumina run folder, its samples and indexes, and Illumina bcl-convert on the chosen server.
// The sheet's rules (index names, i5 orientation, OverrideCycles, collisions) are the server's (workbench/bcl.py): the
// page sends the table as it is edited and shows the answer.

import { $, $$, RunPanel, bindBrowse, esc, fmtBytes, pathField, showScript, store, toast, wb } from './common';
import { bulkLink, fromLink, singleCellLink } from './links';

interface Run {
  path: string; id: string; instrument: string; platform: string; date: string; flowcell: string; lanes: number; structure: string; format: string;
  reads: { cycles: number; index: boolean; rc: boolean | null }[]; complete: boolean; warnings: string[]; bytes: number; sized: boolean;
  i5: { present: boolean; sheet: string; sure: boolean; end_first: boolean; note: string };
}
interface Sheet { path: string; name: string; where: string; text: string; format: string; rows: number }
interface Found {
  folder: string; kind: 'bcl' | 'fastq' | 'choose' | 'none'; message: string; run: Run | null; sheets: Sheet[]; tables: string;
  runs: { path: string; name: string; bcl: boolean }[]; fastq: { count: number }; fastq_folder?: string;
}
interface Row { lanes: string; id: string; i7: string; i5: string; project: string; include?: boolean }
interface Built {
  rows: { indexes: { i7: string; i5: string }[]; note: string; errors: string[]; warnings: string[] }[]; errors: string[]; warnings: string[];
  override_cycles: string; auto_cycles: string; per_row: boolean; samples: number; lanes: number[]; sheet: string | null;
}
interface Parsed { format: string; rows: Row[] | string[][]; settings: Record<string, string | number | boolean>; notes: string[]; preset: string }

const PRESETS: [string, string, string][] = [
  ['standard', 'Standard Illumina', 'Bulk libraries (RNA-seq, ChIP-seq, ATAC-seq…). Adapters are left in the reads unless you give them: the pipelines trim them.'],
  ['10x_gex', "10x Gene Expression / 5' / Flex", 'Dual index (SI-TT, SI-TS, SI-NT, SI-NN…) or the older single index (SI-GA). Nothing is trimmed, as Cell Ranger wants it.'],
  ['10x_atac', '10x ATAC', 'Single index (SI-NA). The second index read is the 16-base cell barcode: it is written to the I2 file, which Cell Ranger ATAC reads.'],
  ['10x_multiome_atac', '10x Multiome ATAC', 'The ATAC library of a multiome (SI-NA), sequenced with 24 i5 cycles: the barcode read goes to the I2 file for Cell Ranger ARC. The GEX library is dual index.'],
  ['custom', 'Custom', 'Everything as you set it below.'],
];
const isAtac = (p: string) => p === '10x_atac' || p === '10x_multiome_atac';
const FIELDS: (keyof Row)[] = ['lanes', 'id', 'i7', 'i5', 'project'];
const FORMAT: Record<string, string> = { v1: 'sheet v1', v2: 'sheet v2', cellranger: 'Cell Ranger CSV', table: 'table' };
const empty = (): Row => ({ lanes: '', id: '', i7: '', i5: '', project: '' });

export function bclPage(root: HTMLElement) {
  let found: Found | null = null, run: Run | null = null, rows: Row[] = [empty()], built: Built | null = null;
  let mode: 'table' | 'sheet' = 'table', preset = 'standard', notes: string[] = [];
  let filledFrom = '';  // the run whose own sheet filled the table: another run starts with an empty one
  let asIs: { name: string; path: string; text: string } | null = null;
  root.innerHTML = `<header class="wb-head"><h1>BCL to FASTQ</h1>
      <p class="muted">An Illumina run folder is split into FASTQ files per sample with Illumina's bcl-convert, on the server you choose, in the background.
        If your delivery has <span class="mono">.fastq.gz</span> files already, you do not need this page.</p></header>
    <section class="card wb-card"><h3>1 · Run folder</h3>
      <div class="wb-row">${pathField('run', 'Run folder (it holds RunInfo.xml and Data/), or the folder above it', store.get('bcl:run'))}<button type="button" class="btn btn--primary" data-read>Read run</button></div>
      <div class="wb-bcl__stack" data-found></div></section>
    <section class="card wb-card"><h3>2 · Samples</h3>
      <div class="wb-seg" data-modes><button type="button" data-mode="table">Sample table</button><button type="button" data-mode="sheet">Use a sheet as it is</button></div>
      <div class="wb-row wb-bcl__load" data-load></div><input type="file" accept=".csv,.tsv,.txt,text/csv,text/plain" data-file hidden />
      <div class="wb-bcl__stack" data-samples></div></section>
    <section class="card wb-card"><h3>3 · Settings</h3>
      <div class="wb-seg" data-table-only data-presets>${PRESETS.map(([id, label]) => `<button type="button" data-preset="${id}">${esc(label)}</button>`).join('')}</div>
      <p class="muted small" data-table-only data-preset-note></p>
      <div class="wb-grid3 wb-bcl__grid">
        <label class="wb-field wb-bcl__wide" data-table-only><span>OverrideCycles</span>
          <input class="input mono" name="override_cycles" spellcheck="false" /><small class="muted" data-cycles-note></small></label>
        <label class="wb-field" data-table-only data-i5><span>i5 orientation</span><select class="input" name="i5"><option value="auto">as given (10x names are turned as needed)</option>
          <option value="typed">reverse-complement the i5 I gave</option><option value="all">reverse-complement every i5, 10x names too</option></select></label>
        <label class="wb-field" data-table-only><span>Mismatches allowed, index 1</span><select class="input" name="mm1"><option>0</option><option selected>1</option><option>2</option></select></label>
        <label class="wb-field" data-table-only data-mm2><span>Mismatches allowed, index 2</span><select class="input" name="mm2"><option>0</option><option selected>1</option><option>2</option></select></label>
        <label class="wb-field"><span>Lanes to convert</span><input class="input" name="lanes" placeholder="all" spellcheck="false" /></label>
        <label class="wb-field"><span>Threads</span><input class="input" name="threads" type="number" min="2" max="256" value="${esc(store.get('bcl:threads', '16'))}" /></label>
        <label class="wb-check" data-table-only><input type="checkbox" name="index_fastq" /> FASTQ files of the index reads (I1, I2)</label>
        <label class="wb-check" data-table-only data-umi><input type="checkbox" name="trim_umi" /> Move UMI bases (U) from the reads to the read names</label>
        <label class="wb-check"><input type="checkbox" name="no_lane_splitting" /> One file per sample, lanes joined</label>
        <label class="wb-check" data-sheet-only><input type="checkbox" name="projects" /> A subfolder per Sample_Project</label>
      </div>
      <p class="muted small" data-table-only data-i5-note hidden></p>
      <details class="wb-adv" data-table-only><summary>Adapter trimming</summary>
        <div class="wb-grid3"><label class="wb-field"><span>Adapter in read 1</span><input class="input mono" name="adapter1" placeholder="none: nothing is trimmed" spellcheck="false" /></label>
          <label class="wb-field"><span>Adapter in read 2</span><input class="input mono" name="adapter2" placeholder="none" spellcheck="false" /></label></div></details></section>
    <section class="card wb-card"><h3>4 · Output</h3>
      <div class="wb-row">${pathField('output', 'Output folder', '', { hint: 'FASTQ files, <span class="mono">Reports/</span> and <span class="mono">Logs/</span> go here. It must not hold an earlier conversion.' })}</div></section>
    <section class="card wb-card" data-run></section>
    <div class="wb-actions"><button type="button" class="btn btn--light" data-check>Check on the server</button>
      <button type="button" class="btn btn--light" data-preview>Show script</button><button type="button" class="btn btn--light" data-test title="Converts one tile in minutes and reports each sample's share: the way to see wrong indexes before the whole run">Test on one tile</button>
      <span class="spacer"></span><button type="button" class="btn btn--primary" data-start>Start</button></div>`;
  const panel = new RunPanel($('[data-run]', root), 'conversion');
  bindBrowse(root, {}, panel);
  const input = (n: string) => $<HTMLInputElement>(`[name="${n}"]`, root);
  const val = (n: string) => input(n).value.trim();

  // ---------------------------------------------------------------- the run

  function renderFound() {
    const box = $('[data-found]', root);
    if (!found) { box.innerHTML = '<p class="muted small">Give the folder and press Read run. It is read in your account on the server chosen below.</p>'; return; }
    if (found.kind === 'choose') {
      box.innerHTML = `<p>${esc(found.message)}:</p><div class="wb-sources">${found.runs.map((r) => `<button type="button" class="wb-source" data-choose-run="${esc(r.path)}">
        <span class="chip ${r.bcl ? 'chip--ok' : ''}">${r.bcl ? 'BCL' : 'no BCL'}</span><b class="mono">${esc(r.name)}</b></button>`).join('')}</div>`;
      return;
    }
    if (found.kind === 'fastq') {
      const folder = found.fastq_folder ?? found.folder;
      box.innerHTML = `<div class="notice"><b>${esc(found.message)}</b><br>Use the files directly:
        <a href="${esc(bulkLink(folder, panel.selected))}">Bulk sequencing</a> · <a href="${esc(singleCellLink(folder, panel.selected))}">Single cell</a></div>`;
      return;
    }
    if (!run) { box.innerHTML = `<div class="notice">${esc(found.message)}</div>`; return; }
    const facts: [string, string][] = [
      ['Run', `<span class="mono">${esc(run.id)}</span>${run.path !== found.folder ? ` <span class="muted small">in ${esc(run.path)}</span>` : ''}`],
      ['Sequencer', `${esc(run.platform || 'unknown platform')} <span class="muted">(${esc(run.instrument)})</span> · flowcell <span class="mono">${esc(run.flowcell)}</span>${run.date ? ` · ${esc(run.date)}` : ''}`],
      ['Reads', `${esc(run.structure)} cycles · ${run.lanes} lane${run.lanes === 1 ? '' : 's'}`],
      ['Data', `${run.bytes ? `${run.sized ? '' : 'more than '}${fmtBytes(run.bytes)} of ` : ''}${esc(run.format || 'BCL')} · ${run.complete ? '<span class="chip chip--ok">complete</span>' : '<span class="chip chip--warn">look at the notes</span>'}`],
    ];
    box.innerHTML = `<dl class="wb-facts">${facts.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>
      ${run.warnings.map((w) => `<p class="notice small">${esc(w)}</p>`).join('')}${found.tables ? `<p class="notice small">${esc(found.tables)}</p>` : ''}`;
  }

  function forget() {
    if (filledFrom) { rows = [empty()]; notes = []; filledFrom = ''; delete input('override_cycles').dataset.custom; input('override_cycles').value = ''; }
    found = null; run = null; built = null; asIs = null;
    input('output').value = '';
    renderFound(); renderLoad(); renderSamples(); renderSettings();
  }

  async function readRun() {
    const folder = val('run');
    if (!folder) { toast('Give the run folder'); return; }
    const b = $<HTMLButtonElement>('[data-read]', root);
    b.disabled = true; b.textContent = 'Reading…';
    forget();
    try {
      found = await wb<Found>('bcl/inspect', { ...(await panel.choice()), folder });
      run = found.run;
      if (run) {
        store.set('bcl:run', folder);
        input('output').value = `${run.path.replace(/\/$/, '')}_fastq`;
        if (rows.every((r) => !r.id && !r.i7) && found.sheets.length === 1) { await loadText(found.sheets[0].text, found.sheets[0].name); filledFrom = run.path; }
      }
    } catch (err) { toast(esc((err as Error).message)); }
    finally { b.disabled = false; b.textContent = 'Read run'; }
    renderFound(); renderLoad(); renderSamples(); renderSettings(); changed();
  }

  // ---------------------------------------------------------------- samples

  function renderLoad() {
    $$('[data-mode]', root).forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
    const sheets = found?.sheets ?? [];
    $('[data-load]', root).innerHTML = `${sheets.map((s, i) => `<button type="button" class="btn btn--light btn--sm" data-sheet="${i}" title="${esc(s.path)}">${mode === 'table' ? 'Fill from' : 'Use'} ${esc(s.name)}
        <small class="muted">${esc(FORMAT[s.format] ?? s.format)}, ${esc(s.where)}</small></button>`).join('')}
      <button type="button" class="btn btn--light btn--sm" data-upload>Upload a sheet…</button>
      ${mode === 'table' ? '<button type="button" class="btn btn--light btn--sm" data-add>Add a row</button><button type="button" class="btn btn--quiet btn--sm" data-clear>Clear</button>' : ''}`;
  }

  function renderSamples() {
    const box = $('[data-samples]', root);
    if (mode === 'sheet') {
      box.innerHTML = asIs ? `<p>bcl-convert gets <b class="mono">${esc(asIs.path || asIs.name)}</b> unchanged; its own settings apply.</p><pre class="wb-log wb-script wb-bcl__sheet">${esc(asIs.text.slice(0, 20000))}</pre>`
        : '<p class="muted small">Choose a sheet found with the run, or upload one. It must be a bcl-convert sheet (v1 or v2) with sequences, not 10x index names.</p>';
      return;
    }
    const project = rows.some((r) => r.project) || root.dataset.projects === '1';
    box.innerHTML = `${notes.map((n) => `<p class="notice small">${esc(n)}</p>`).join('')}
      <div class="table-wrap"><table class="table wb-table wb-bcl__table"><thead><tr><th><input type="checkbox" data-all ${rows.every((r) => r.include !== false) ? 'checked' : ''} title="All" /></th><th>Lanes</th><th>Sample ID</th>
        <th>i7 or 10x index</th><th>i5</th>${project ? '<th>Project</th>' : ''}<th>Indexes in the sheet</th><th></th></tr></thead><tbody>
      ${rows.map((r, i) => `<tr data-i="${i}" class="${r.include === false ? 'off' : ''}"><td><input type="checkbox" data-f="include" ${r.include === false ? '' : 'checked'} title="Convert this sample" /></td>
        <td><input class="input input--sm mono wb-bcl__lanes" data-f="lanes" value="${esc(r.lanes)}" placeholder="all" aria-label="Lanes" /></td>
        <td><input class="input input--sm mono" data-f="id" value="${esc(r.id)}" placeholder="sample_1" aria-label="Sample ID" spellcheck="false" /></td>
        <td><input class="input input--sm mono" data-f="i7" value="${esc(r.i7)}" placeholder="ACGT… or SI-TT-A1" aria-label="i7" spellcheck="false" /></td>
        <td><input class="input input--sm mono" data-f="i5" value="${esc(r.i5)}" aria-label="i5" spellcheck="false" /></td>
        ${project ? `<td><input class="input input--sm mono" data-f="project" value="${esc(r.project)}" aria-label="Project" spellcheck="false" /></td>` : ''}
        <td class="small wb-bcl__state" data-state></td>
        <td><button type="button" class="icon-btn ghost sm" data-drop title="Remove this row" aria-label="Remove this row">✕</button></td></tr>`).join('')}</tbody></table></div>
      <div class="wb-bcl__stack" data-table-notes></div>
      <p class="muted small">Paste a whole sheet or cells copied from Excel into any field. Lanes: <span class="mono">1</span>, <span class="mono">1-4</span>, <span class="mono">1,3</span>, empty for all.
        ${project ? 'FASTQ files of a project go to its subfolder.' : '<button type="button" class="btn btn--quiet btn--xs" data-projects>Add a project column</button> to sort the FASTQ files into subfolders.'}</p>`;
    showBuilt();
  }

  /** The server's answer beside each row and under the table; the inputs are left alone (they may have the focus). */
  function showBuilt() {
    if (mode !== 'table') return;
    $$('tr[data-i]', root).forEach((tr) => {
      const r = built?.rows[+tr.dataset.i!], cell = $('[data-state]', tr), typed = rows[+tr.dataset.i!];
      const blank = !typed || (!typed.id && !typed.i7 && !typed.i5);
      if (!r || blank || typed.include === false) { cell.innerHTML = blank && run && rows.length > 1 ? '<span class="err">empty row</span>' : ''; return; }
      cell.innerHTML = `${r.indexes.filter((x) => x.i7 || x.i5).map((x) => `<span class="mono">${esc(x.i7)}${x.i5 ? `+${esc(x.i5)}` : ''}</span>`).join(' ')}${r.note ? ` <span class="muted">${esc(r.note)}</span>` : ''}
        ${r.errors.map((e) => `<div class="err">${esc(e)}</div>`).join('')}${r.warnings.map((e) => `<div class="wb-bcl__warn">${esc(e)}</div>`).join('')}`;
    });
    const box = root.querySelector<HTMLElement>('[data-table-notes]');
    if (box) box.innerHTML = !run ? '<p class="muted small">Read the run folder first: the indexes are checked against its reads.</p>' : built ? `${built.errors.map((e) => `<p class="err small">${esc(e)}</p>`).join('')}
      ${built.warnings.map((e) => `<p class="notice small">${esc(e)}</p>`).join('')}
      ${built.sheet ? `<p class="small"><span class="chip chip--ok">ready</span> ${built.samples} sample${built.samples === 1 ? '' : 's'} in ${built.lanes.length === run.lanes ? 'every lane' : `lane${built.lanes.length > 1 ? 's' : ''} ${built.lanes.join(', ')}`}
        <button type="button" class="btn btn--quiet btn--xs" data-show-sheet>Show the sample sheet</button></p>` : ''}` : '';
    const cycles = input('override_cycles');
    if (built) {
      if (!cycles.dataset.custom || built.auto_cycles === cycles.value.trim()) { cycles.value = built.auto_cycles; delete cycles.dataset.custom; }
      // for an i5 that bcl-convert turns, a shorter index stands at the end of the text: N2I8
      const reversed = run?.i5.end_first && /;(?:N\d+I|I\d+N)\d+;[^;]*$/.test(cycles.value);
      $('[data-cycles-note]', root).innerHTML = `${built.per_row ? 'Worked out for each sample from its index lengths' : cycles.dataset.custom ? 'Yours <button type="button" class="btn btn--quiet btn--xs" data-cycles-auto>use the automatic value</button>' : 'From the run and the indexes'}:
        Y read, I index, U UMI or barcode, N skipped.${reversed ? ' The i5 part is written from the end of its read.' : ''}`;
    }
  }

  async function loadText(text: string, name: string, at?: { row: number; field: number }) {
    const p = await wb<Parsed>('bcl/sheet', { text });
    if (p.format === 'cells') {
      const start = at ?? { row: rows.length === 1 && !rows[0].id && !rows[0].i7 ? 0 : rows.length, field: 1 };
      (p.rows as string[][]).forEach((line, i) => {
        const r = (rows[start.row + i] ??= empty());
        line.slice(0, FIELDS.length - start.field).forEach((v, k) => { (r as any)[FIELDS[start.field + k]] = v; });
      });
      notes = [];
      return;
    }
    rows = p.rows as Row[];
    notes = p.notes;
    if (p.preset && p.preset !== preset) applyPreset(p.preset);
    const s = p.settings;
    for (const k of ['mm1', 'mm2', 'adapter1', 'adapter2'] as const) if (s[k] !== undefined) input(k).value = String(s[k]);
    for (const k of ['index_fastq', 'trim_umi', 'no_lane_splitting'] as const) if (s[k] !== undefined) input(k).checked = !!s[k];
    const cycles = input('override_cycles');
    delete cycles.dataset.custom;
    if (s.override_cycles) { cycles.value = String(s.override_cycles); cycles.dataset.custom = '1'; }
    toast(`${esc(name)}: ${rows.length} row${rows.length === 1 ? '' : 's'}`);
  }

  // ---------------------------------------------------------------- settings

  function applyPreset(id: string) {
    preset = id;
    if (id === 'custom') return;
    input('index_fastq').checked = isAtac(id);
    input('trim_umi').checked = false;
    if (id !== 'standard') { input('adapter1').value = ''; input('adapter2').value = ''; }
    delete input('override_cycles').dataset.custom;
  }
  function renderSettings() {
    $$('[data-preset]', root).forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.preset === preset)));
    $('[data-preset-note]', root).textContent = PRESETS.find((p) => p[0] === preset)![2];
    $$('[data-table-only]', root).forEach((el) => (el.hidden = mode !== 'table'));
    $$('[data-sheet-only]', root).forEach((el) => (el.hidden = mode !== 'sheet'));
    const i5 = mode === 'table' && !isAtac(preset) && !!run?.i5.present;
    $('[data-i5]', root).hidden = !i5;
    $('[data-mm2]', root).hidden = !i5;
    const note = $('[data-i5-note]', root);
    note.hidden = !i5;
    note.textContent = i5 ? `i5: ${run!.i5.note} Sequences you type or load are written as given; 10x index names are turned for you.` : '';
    $('[data-umi]', root).hidden = mode !== 'table' || isAtac(preset) || !/U\d/i.test(val('override_cycles'));
    input('lanes').placeholder = run ? `all ${run.lanes}` : 'all';
  }

  function params(test = false) {
    const text = (n: string) => val(n), on = (n: string) => input(n).checked;
    return {
      run, output: val('output'), test, mode,
      rows: mode === 'table' ? rows : undefined, sheet_path: mode === 'sheet' ? asIs?.path : undefined, sheet_text: mode === 'sheet' && !asIs?.path ? asIs?.text : undefined,
      sheet_name: mode === 'sheet' ? asIs?.name : undefined,
      settings: { preset, override_cycles: input('override_cycles').dataset.custom ? text('override_cycles') : '', i5: text('i5'), mm1: text('mm1'), mm2: text('mm2'),
        lanes: text('lanes'), threads: +text('threads') || 16, index_fastq: on('index_fastq'), trim_umi: on('trim_umi'), no_lane_splitting: on('no_lane_splitting'),
        projects: on('projects'), adapter1: text('adapter1'), adapter2: text('adapter2') },
    };
  }

  let timer = 0, ticket = 0;
  function changed(wait = 0) { clearTimeout(timer); timer = window.setTimeout(evaluate, wait); }
  async function evaluate() {
    const mine = ++ticket;
    if (!run || mode !== 'table') { built = null; showBuilt(); return; }
    try {
      const r = await wb<Built>('bcl/table', { params: params() });
      if (mine !== ticket) return;
      built = r;
    } catch (err) { if (mine === ticket) { built = null; toast(esc((err as Error).message)); } }
    showBuilt();
    $('[data-umi]', root).hidden = isAtac(preset) || !/U\d/i.test(val('override_cycles'));
  }

  // ---------------------------------------------------------------- events

  root.addEventListener('click', async (ev) => {
    const t = ev.target as HTMLElement;
    const at = (sel: string) => t.closest<HTMLElement>(sel);
    try {
      const pick = at('[data-choose-run]');
      if (pick) { input('run').value = pick.dataset.chooseRun!; await readRun(); }
      const m = at('[data-mode]');
      if (m) { mode = m.dataset.mode as typeof mode; renderLoad(); renderSamples(); renderSettings(); changed(); }
      const p = at('[data-preset]');
      if (p) { applyPreset(p.dataset.preset!); renderSettings(); changed(); }
      const s = at('[data-sheet]');
      if (s) {
        const sheet = found!.sheets[+s.dataset.sheet!];
        if (mode === 'sheet') asIs = { name: sheet.name, path: sheet.path, text: sheet.text };
        else { await loadText(sheet.text, sheet.name); filledFrom = run!.path; renderSettings(); }
        renderSamples(); changed();
      }
      if (at('[data-upload]')) $<HTMLInputElement>('[data-file]', root).click();
      if (at('[data-add]')) { rows.push({ ...empty(), lanes: rows[rows.length - 1]?.lanes ?? '' }); renderSamples(); changed(); }
      if (at('[data-clear]')) { rows = [empty()]; notes = []; delete input('override_cycles').dataset.custom; renderSamples(); changed(); }
      if (at('[data-projects]')) { root.dataset.projects = '1'; renderSamples(); }
      const drop = at('[data-drop]');
      if (drop) { rows.splice(+drop.closest<HTMLElement>('tr')!.dataset.i!, 1); if (!rows.length) rows = [empty()]; renderSamples(); changed(); }
      if (at('[data-show-sheet]') && built?.sheet) showSheet(built.sheet);
      if (at('[data-cycles-auto]')) { ev.preventDefault(); delete input('override_cycles').dataset.custom; changed(); }
    } catch (err) { toast(esc((err as Error).message)); }
  });
  root.addEventListener('input', (ev) => {
    const t = ev.target as HTMLInputElement, tr = t.closest<HTMLElement>('tr[data-i]');
    if (tr && t.dataset.f && t.type !== 'checkbox') { (rows[+tr.dataset.i!] as any)[t.dataset.f] = t.value.trim(); changed(350); }
    if (t.name === 'override_cycles') { t.dataset.custom = '1'; changed(500); }
    if (['adapter1', 'adapter2', 'lanes'].includes(t.name)) changed(350);
  });
  root.addEventListener('change', async (ev) => {
    const t = ev.target as HTMLInputElement, tr = t.closest<HTMLElement>('tr[data-i]');
    if (tr && t.dataset.f === 'include') { rows[+tr.dataset.i!].include = t.checked; tr.classList.toggle('off', !t.checked); changed(); }
    if (t.dataset.all !== undefined) { rows.forEach((r) => (r.include = t.checked)); renderSamples(); changed(); }
    if (['i5', 'mm1', 'mm2', 'index_fastq', 'trim_umi', 'no_lane_splitting'].includes(t.name)) changed();
    if (t.name === 'threads') store.set('bcl:threads', t.value);
    if (t.name === 'run') forget();
    if (t.dataset.file !== undefined && t.files?.[0]) {
      const file = t.files[0];
      t.value = '';
      try {
        if (file.size > 2 ** 20) throw new Error('The sheet is larger than 1 MB');
        const text = await file.text();
        if (mode === 'sheet') asIs = { name: file.name, path: '', text };
        else { await loadText(text, file.name); filledFrom = ''; renderSettings(); }
        renderSamples(); changed();
      } catch (err) { toast(esc((err as Error).message)); }
    }
  });
  root.addEventListener('paste', async (ev) => {
    const t = ev.target as HTMLInputElement, tr = t.closest?.<HTMLElement>('tr[data-i]');
    const text = ev.clipboardData?.getData('text/plain') ?? '';
    if (!tr || !t.dataset.f || !/[\t\n]/.test(text.trim())) return;
    ev.preventDefault();
    try { await loadText(text, 'Pasted', { row: +tr.dataset.i!, field: FIELDS.indexOf(t.dataset.f as keyof Row) }); }
    catch (err) { toast(esc((err as Error).message)); }
    if (rows.some((r) => r.id)) filledFrom = '';
    renderSettings(); renderSamples(); changed();
  });

  function showSheet(text: string) {
    showScript(text, 'Sample sheet');
    const foot = document.querySelector('dialog.wb-dialog:last-of-type footer .muted');
    if (foot) foot.textContent = 'Written to the job folder as SampleSheet.csv.';
  }
  const guard = () => {
    if (!run) throw new Error(found?.message || 'Read the run folder first');
    if (mode === 'sheet' && !asIs) throw new Error('Choose the sample sheet');
    if (mode === 'table' && built && !built.sheet) {
      const i = built.rows.findIndex((r) => r.errors.length);
      throw new Error(built.errors[0] ?? (i >= 0 ? `Row ${i + 1}: ${built.rows[i].errors[0]}` : 'The sample table has errors'));
    }
    if (!val('output').startsWith('/')) throw new Error('Give the output folder');
  };
  $('[data-read]', root).onclick = readRun;
  input('run').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') readRun(); });
  $('[data-check]', root).onclick = async () => {
    try { guard(); panel.showChecks(await wb('check', { ...(await panel.choice()), kind: 'bcl', params: params() })); }
    catch (err) { toast(esc((err as Error).message)); }
  };
  $('[data-preview]', root).onclick = async () => {
    try { guard(); showScript((await wb<{ script: string }>('bcl/preview', { params: params() })).script); }
    catch (err) { toast(esc((err as Error).message)); }
  };
  async function start(test: boolean) {
    const buttons = $$<HTMLButtonElement>('[data-start], [data-test]', root);
    try {
      guard();
      buttons.forEach((b) => (b.disabled = true));
      const choice = await panel.choice();
      const check = await wb<any>('check', { ...choice, kind: 'bcl', params: params(test) });
      panel.showChecks(check);
      if (!check.ok && !confirm('Some checks failed on that server (see the list). Start anyway?')) return;
      if (!test && run!.warnings.length && !confirm(`${run!.warnings.join('\n')}\n\nConvert the whole run anyway?`)) return;
      const job = await wb<{ id: string }>('bcl/run', { ...choice, params: params(test) });
      location.href = `/workbench/jobs/${job.id}/`;
    } catch (err) { toast(esc((err as Error).message)); }
    finally { buttons.forEach((b) => (b.disabled = false)); }
  }
  $('[data-start]', root).onclick = () => start(false);
  $('[data-test]', root).onclick = () => start(true);

  /** The run, table and settings of an earlier job (?job=…): after a test, to change something and convert everything. */
  async function fromJob(id: string) {
    const { job } = await wb<{ job: { server: string; kind: string; params: any } }>(`jobs/${id}`);
    const p = job.params;
    if (job.kind !== 'bcl' || !p?.run) return;
    panel.select(job.server, false);
    run = p.run as Run;
    found = { folder: run.path, kind: 'bcl', message: '', run, sheets: [], tables: '', runs: [], fastq: { count: 0 } };
    input('run').value = run.path;
    input('output').value = p.output;
    mode = p.mode === 'sheet' ? 'sheet' : 'table';
    rows = p.rows?.length ? p.rows : [empty()];
    if (mode === 'sheet') asIs = { name: p.sheet_name ?? '', path: p.sheet_path ?? '', text: p.sheet_text ?? '' };
    const s = p.settings ?? {};
    preset = PRESETS.some((x) => x[0] === s.preset) ? s.preset : 'custom';
    for (const k of ['i5', 'mm1', 'mm2', 'lanes', 'threads', 'adapter1', 'adapter2']) if (s[k] !== undefined) input(k).value = String(s[k]);
    for (const k of ['index_fastq', 'trim_umi', 'no_lane_splitting', 'projects']) input(k).checked = !!s[k];
    if (s.override_cycles) { input('override_cycles').value = s.override_cycles; input('override_cycles').dataset.custom = '1'; }
  }

  fromLink(root, 'run', panel);
  const jobId = new URLSearchParams(location.search).get('job') ?? '';
  const render = () => { renderFound(); renderLoad(); renderSamples(); renderSettings(); changed(); };
  render();
  if (/^[a-z0-9]{12}$/.test(jobId)) fromJob(jobId).then(render).catch((err) => toast(esc((err as Error).message)));
}
