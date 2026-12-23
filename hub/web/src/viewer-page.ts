
  // Spatial / single-cell viewer page: the <script> of QuertermousLab/athena src/components/SpatialViewer.astro,
  // adapted to the hub (dataset in the URL path, /hub/api/projects, no Cloudflare Access sign-in).
  import { css, esc, figureBlob, initChrome, loadWorkspace, toast, workspace } from './common';
  import { mountManager } from './manager';
  import { bindShared, sharedCard } from './shared';
  import { mountExpression } from './expression-panel';
  import { colormapGradient } from './spatial/colors';
  import { listProjects, Slide, type Kind, type Project } from './spatial/data';
  import { preferredEmbedding, Viewer, type Region, type Tool } from './spatial/viewer';
  import type { AtacPanel } from './spatial/atacPanel';

  const $ = <T extends HTMLElement = HTMLElement>(s: string) => document.querySelector<T>(`[data-${s}]`)!;
  const params = new URLSearchParams(location.search);
  const kind = ($('sv').dataset.kind ?? 'spatial') as Kind;
  const kindPath = kind === 'spatial' ? 'spatial' : 'single-cell';
  // hub permalinks: /spatial/<dataset>/?s=<slide>&gene=<gene>
  const projectId = decodeURIComponent(location.pathname.split('/')[2] ?? '') || (params.get('p') ?? '');
  let slideId = params.get('s') ?? '';
  let assayKey = params.get('assay') ?? '';
  // the address's other parameters (?f= filters, saveFilters) stay as they are
  const query = (gene?: string) => {
    const q = new URLSearchParams(location.search);
    q.set('s', slideId);
    if (assayKey && v?.slide.assays.length > 1) q.set('assay', assayKey); else q.delete('assay');
    if (gene) q.set('gene', gene); else q.delete('gene');
    return `?${q}`;
  };
  initChrome(kindPath);
  const viewerName = kind === 'spatial' ? 'Spatial viewer' : 'Single-cell viewer';
  const canvas = $('canvas'), msg = $('msg');
  let v: Viewer;
  let panel: AtacPanel | null = null; // chromatin accessibility, for scATAC datasets with fragments
  let expr: { refresh(): void } | null = null; // Export & plots (expression-panel.ts)

  const fail = (html: string) => { msg.innerHTML = html; msg.hidden = false; };
  const debounce = <A extends unknown[]>(fn: (...a: A) => void, ms = 60) => {
    let t = 0;
    return (...a: A) => { clearTimeout(t); t = window.setTimeout(() => fn(...a), ms); };
  };
  const save = (blob: Blob, name: string) => {
    const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(blob), download: name });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  const fmt = (x: number) => (Math.abs(x) >= 100 ? x.toFixed(0) : Math.abs(x) >= 1 ? x.toFixed(2) : x.toPrecision(2));
  const storeKey = (what: string) => `vizhub-${kind}:${projectId}/${slideId}:${what}`;

  // ------------------------------------------------------------- legend

  function renderLegend() {
    const spec = v.slide.spec(v.groupBy);
    const legend = $('legend');
    if (!spec) { legend.innerHTML = ''; return; }
    const colors = v.catColors.get(spec.key)!, vis = v.catVisible.get(spec.key)!;
    const counts = v.categoryCounts(spec.key);
    const order = spec.categories!.map((_, i) => i).sort((a, b) => counts[b] - counts[a]);
    const kept = v.filters.get(spec.key);  // categories this annotation's own filter removed
    legend.innerHTML = order.map((i) => {
      const out = kept && !kept[i];
      return `<li class="${out ? 'filtered' : vis[i] ? '' : 'off'}" data-i="${i}">
        <label class="swatch" style="--c:${esc(colors[i])}" title="Change color"><input type="color" value="${esc(colors[i])}" data-c="${i}"></label>
        <button type="button" class="name" data-t="${i}" ${out ? 'disabled title="Removed by the filter on this annotation"' : 'title="Click to show/hide · Alt-click to show only this"'}>${esc(spec.categories![i])}</button>
        <span class="n">${counts[i].toLocaleString()}</span>
      </li>`;
    }).join('');
    $('color-group').hidden = v.colorBy.kind === 'group';
    // some categories hidden: they can become a filter that stays when another annotation is chosen
    $('keep').hidden = !vis.some((x, i) => !x && !(kept && !kept[i])) || vis.every((x) => !x);
    renderFilters();
  }

  // ------------------------------------------------------------- filters (kept across annotations)

  function renderFilters() {
    const box = $('filters');
    box.hidden = !v.filters.size;
    box.innerHTML = v.filters.size ? `<span class="lbl">Only</span>${[...v.filters].map(([key, keep]) => {
      const spec = v.slide.spec(key)!, names = spec.categories!.filter((_, i) => keep[i]);
      const text = `${spec.label}: ${names.length <= 3 ? names.join(', ') : `${names.slice(0, 2).join(', ')} +${names.length - 2}`}`;
      return `<span class="chip chip--accent" title="${esc(`${spec.label}: ${names.join(', ')}`)}"><span>${esc(text)}</span>
        <button type="button" data-unfilter="${esc(key)}" aria-label="Remove this filter" title="Remove this filter">×</button></span>`;
    }).join('')}${v.filters.size > 1 ? '<button type="button" class="x" data-unfilter="">Clear</button>' : ''}` : '';
  }

  /** filters in the address (?f=), by category name, so a filtered view can be shared */
  function saveFilters() {
    const url = new URL(location.href);
    if (v.filters.size) {
      url.searchParams.set('f', JSON.stringify(Object.fromEntries([...v.filters].map(([key, keep]) =>
        [key, v.slide.spec(key)!.categories!.filter((_, i) => keep[i])]))));
    } else url.searchParams.delete('f');
    history.replaceState(null, '', url);
  }
  function loadFilters() {
    try {
      const f = JSON.parse(new URLSearchParams(location.search).get('f') || '{}') as Record<string, string[]>;
      for (const [key, names] of Object.entries(f)) {
        const spec = v.slide.spec(key);
        if (spec?.type !== 'category' || !Array.isArray(names)) continue;
        const set = new Set(names.map(String));
        v.filters.set(key, spec.categories!.map((c) => set.has(String(c))));
      }
      if (v.filters.size) v.setFilter([...v.filters.keys()][0], v.filters.get([...v.filters.keys()][0])!);
    } catch { /* a malformed ?f= is ignored */ }
  }

  $('keep').onclick = () => {
    const key = v.groupBy, vis = v.catVisible.get(key)!, prev = v.filters.get(key);
    const keep = vis.map((x, i) => x && (!prev || prev[i]));
    vis.fill(true);  // the filter now does the hiding
    v.setFilter(key, keep);
    saveFilters();
  };
  $('filters').addEventListener('click', (e) => {
    const b = (e.target as HTMLElement).closest<HTMLElement>('[data-unfilter]');
    if (!b) return;
    if (b.dataset.unfilter) v.setFilter(b.dataset.unfilter, null);
    else { v.filters.clear(); v.setFilter('', null); }
    saveFilters();
  });

  function saveColors() {
    const spec = v.slide.spec(v.groupBy);
    if (spec) localStorage.setItem(storeKey(`colors:${spec.key}`), JSON.stringify(v.catColors.get(spec.key)));
  }

  $('legend').addEventListener('input', (e) => {
    const el = e.target as HTMLInputElement;
    if (el.dataset.c == null) return;
    v.catColors.get(v.groupBy)![+el.dataset.c] = el.value;
    (el.parentElement as HTMLElement).style.setProperty('--c', el.value);
    debouncedUpdate();
    saveColors();
  });
  const debouncedUpdate = debounce(() => v.update(), 40);
  $('legend').addEventListener('click', (e) => {
    const el = (e.target as HTMLElement).closest<HTMLElement>('[data-t]');
    if (!el) return;
    const i = +el.dataset.t!, vis = v.catVisible.get(v.groupBy)!;
    if (e.altKey) vis.fill(false), (vis[i] = true);
    else vis[i] = !vis[i];
    v.update();
  });
  $('all').onclick = () => { v.catVisible.get(v.groupBy)?.fill(true); v.update(); };
  $('none').onclick = () => { v.catVisible.get(v.groupBy)?.fill(false); v.update(); };
  $('color-group').onclick = () => clearValue();
  $<HTMLSelectElement>('group').onchange = (e) => { v.groupBy = (e.target as HTMLSelectElement).value; v.update(); };

  // ------------------------------------------------------------- gene / numeric coloring

  const lo = $<HTMLInputElement>('lo'), hi = $<HTMLInputElement>('hi');
  const loS = $<HTMLInputElement>('lo-slider'), hiS = $<HTMLInputElement>('hi-slider');
  const toSlider = (x: number) => { const [a, b] = v.valueExtent; return String(Math.round(((x - a) / (b - a || 1)) * 1000)); };
  const fromSlider = (s: string) => { const [a, b] = v.valueExtent; return a + (+s / 1000) * (b - a); };

  function renderScale() {
    const on = v.colorBy.kind !== 'group';
    $('scale').hidden = !on;
    if (!on) return;
    // counts without a per-cell total column (an older conversion) cannot be log-normalized: shown as they are
    const noTotals = !v.slide.floatValues && !v.slide.hasTotals;
    $('scale-name').textContent = v.colorBy.kind === 'gene' ? `${v.slide.label(v.colorBy.gene)}${noTotals ? ' · raw counts (no per-cell totals)' : ''}` : v.valueLabel();
    $<HTMLSelectElement>('norm').parentElement!.hidden = v.colorBy.kind !== 'gene' || v.slide.floatValues || noTotals;
    lo.value = fmt(v.range[0]); hi.value = fmt(v.range[1]);
    loS.value = toSlider(v.range[0]); hiS.value = toSlider(v.range[1]);
    $('gradient').style.background = colormapGradient(v.colormap);
    $<HTMLSelectElement>('below').value = v.belowMin;
    drawHistogram();
  }

  function drawHistogram() {
    const c = $<HTMLCanvasElement>('hist'), ctx = c.getContext('2d')!;
    ctx.clearRect(0, 0, c.width, c.height);
    if (!v.values) return;
    const sparse = v.colorBy.kind === 'gene' || v.colorBy.kind === 'values';
    const [a, b] = v.valueExtent, bins = new Array(80).fill(0);
    let zeros = 0;
    for (const x of v.values) {
      if (!Number.isFinite(x)) continue;
      if (sparse && x === 0) { zeros++; continue; }
      bins[Math.min(79, Math.floor(((x - a) / (b - a || 1)) * 80))]++;
    }
    const max = Math.max(...bins, 1), w = c.width / 80;
    const [r0, r1] = v.range.map((x) => ((x - a) / (b - a || 1)) * c.width);
    ctx.fillStyle = css('--accent-soft');
    ctx.fillRect(r0, 0, r1 - r0, c.height);
    bins.forEach((n, i) => {
      const x = i * w, inRange = x + w / 2 >= r0 && x + w / 2 <= r1;
      ctx.fillStyle = inRange ? css('--accent') : css('--border-strong');
      const h = (Math.sqrt(n / max)) * (c.height - 16);
      ctx.fillRect(x + 1, c.height - h, w - 2, h);
    });
    ctx.fillStyle = css('--text-3');
    ctx.font = '20px sans-serif';
    ctx.fillText(`${fmt(a)} – ${fmt(b)}${sparse ? ` · ${(zeros / v.values.length * 100).toFixed(0)}% of cells are 0` : ''}`, 4, 18);
  }

  // ------------------------------------------------------------- assays (multiome: RNA, peaks, gene activity, chromVAR)

  const ASSAY_TITLE: Record<string, string> = { rna: 'Gene expression', peaks: 'Peak accessibility', activity: 'Gene activity',
    chromvar: 'chromVAR motif deviations', protein: 'Protein' };
  const PEAK_NAME = /^(chr[\w.]+|[0-9XYM]+)[-:_](\d+)[-_](\d+)$/;
  const peakLocus = (name: string) => { const m = name.match(PEAK_NAME); return m ? { chrom: m[1], start: +m[2], end: +m[3] } : null; };
  const DATALIST_MAX = 20000;

  /** Find a feature of the current assay by name, display label (motif name) or, for peaks, chr:start-end. */
  function findFeature(text: string) {
    const s = v.slide, q = text.trim(), ql = q.toLowerCase();
    if (!q) return null;
    const byName = s.features.find((f) => f.toLowerCase() === ql);
    if (byName) return byName;
    if (s.labels) {
      const i = s.labels.findIndex((l) => l.toLowerCase() === ql || l.toLowerCase().startsWith(`${ql} (`));
      if (i >= 0) return s.features[i];
    }
    if (s.assay.type === 'peaks') {
      const want = peakLocus(q.replace(/,/g, ''));
      if (want) return s.features.find((f) => { const p = peakLocus(f); return p && p.chrom === want.chrom && p.start === want.start && p.end === want.end; }) ?? null;
    }
    return null;
  }

  function fillDatalist(filter = '') {
    const s = v.slide, names = s.labels ?? s.features, f = filter.trim().toLowerCase();
    const list = names.length <= DATALIST_MAX ? names : f.length < 2 ? [] : names.filter((n) => n.toLowerCase().includes(f)).slice(0, 100);
    document.getElementById('sv-genes')!.innerHTML = list.map((g) => `<option value="${esc(g)}">`).join('');
  }

  /** Title, placeholder and feature list for the current assay. */
  function renderAssay() {
    const s = v.slide, a = s.assay, n = s.features.length.toLocaleString(), multi = s.assays.length > 1;
    $('feature-title').textContent = multi ? ASSAY_TITLE[a.type] ?? a.label : s.meta.feature ?? 'Gene expression';
    $<HTMLInputElement>('gene').placeholder = a.type === 'peaks' ? `Peak chr-start-end, or a gene for its region (${n} peaks)`
      : a.type === 'chromvar' ? `Motif name or ID (${n} motifs)` : `Gene symbol (${n} ${s.meta.panel ? 'on this panel' : 'in this dataset'})`;
    fillDatalist();
    $('assay-row').hidden = !multi;
    $<HTMLSelectElement>('assay').value = a.key;
  }

  async function switchAssay(key: string) {
    $('status').textContent = 'Loading assay…';
    try {
      await v.slide.setAssay(key);
    } catch (e) {
      // the slide keeps the assay it had: the menu shows that one again
      $<HTMLSelectElement>('assay').value = v.slide.assay.key;
      $('status').textContent = `Could not load the assay: ${(e as Error).message}`;
      return;
    }
    assayKey = key;
    renderAssay();
    clearValue();
    loadModules();
    updatePanel();
    renderStatus();
  }

  // the accessibility tracks follow every assay with a genomic position: genes (RNA, SCT, gene activity) open
  // their region, peaks are marked; chromVAR motifs have no single locus, so the tracks hide for them
  const panelWanted = () => !!v.slide.meta.atac && v.slide.assay.type !== 'chromvar';
  let panelLoading: Promise<void> | null = null;
  function updatePanel() {
    const want = panelWanted();
    if (want && !panelLoading) panelLoading = setupAtac().catch((e) => { $('atac-info').textContent = (e as Error).message; });
    $('atac').hidden = !want;
  }

  // ------------------------------------------------------------- chromVAR motifs

  const LOGO_COLORS = ['#3c9a5f', '#3b6ea8', '#e0a526', '#cc4b3c']; // A C G T
  /** the colormap chosen before a chromVAR motif switched to the diverging one (null: nothing to restore) */
  let cmapBeforeChromvar: string | null = null;
  let motifShown: [number, number, number, number][] | null = null;

  function drawLogo() {
    const c = $<HTMLCanvasElement>('motif-logo'), pwm = motifShown;
    if (!pwm) return;
    const dpr = window.devicePixelRatio || 1, W = c.clientWidth || 280, H = c.clientHeight || 86;
    c.width = W * dpr; c.height = H * dpr;
    const ctx = c.getContext('2d')!;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    const L = 22, B = 14, plotH = H - B - 4, colW = (W - L) / pwm.length;
    ctx.fillStyle = css('--text-3'); ctx.strokeStyle = css('--border-strong');
    ctx.font = '10px system-ui, sans-serif';
    ctx.textAlign = 'right';
    for (const bits of [0, 1, 2]) {
      const y = 4 + plotH - (bits / 2) * plotH;
      ctx.fillText(String(bits), L - 6, y + 3);
      ctx.beginPath(); ctx.moveTo(L - 3, y); ctx.lineTo(L, y); ctx.stroke();
    }
    ctx.save(); ctx.translate(8, 4 + plotH / 2); ctx.rotate(-Math.PI / 2); ctx.textAlign = 'center'; ctx.fillText('bits', 0, 0); ctx.restore();
    ctx.textAlign = 'center';
    ctx.font = 'bold 100px "JetBrains Mono Variable", monospace';
    pwm.forEach((col, x) => {
      if (pwm.length <= 30 || x % 5 === 0) { ctx.save(); ctx.font = '9px system-ui, sans-serif'; ctx.fillStyle = css('--text-3'); ctx.fillText(String(x + 1), L + (x + 0.5) * colW, H - 2); ctx.restore(); }
      const ic = 2 + col.reduce((t, p) => t + (p > 0 ? p * Math.log2(p) : 0), 0);
      let y = 4 + plotH;
      [0, 1, 2, 3].sort((a, b) => col[a] - col[b]).forEach((k) => {
        const h = (col[k] * ic / 2) * plotH;
        if (h < 0.5) return;
        const letter = 'ACGT'[k], mtr = ctx.measureText(letter);
        const gh = mtr.actualBoundingBoxAscent + mtr.actualBoundingBoxDescent || 72;
        ctx.save();
        ctx.translate(L + (x + 0.5) * colW, y);
        ctx.scale((colW * 0.94) / mtr.width, h / gh);
        ctx.fillStyle = LOGO_COLORS[k];
        ctx.fillText(letter, 0, -mtr.actualBoundingBoxDescent);
        ctx.restore();
        y -= h;
      });
    });
  }

  async function showMotif(id: string | null) {
    const motifs = id ? await v.slide.motifs() : {};
    const mo = id ? motifs[id] : undefined;
    $('motif').hidden = !mo;
    motifShown = mo?.pwm ?? null;
    if (!mo) return;
    $('motif-name').textContent = mo.name;
    $('motif-id').textContent = `${id} · ${mo.pwm.length} bp`;
    drawLogo();
  }

  async function colorByGene(gene: string) {
    const s = v.slide, match = findFeature(gene);
    if (!match) {
      const q = gene.trim();
      if (q && panel && panelWanted() && s.assay.type === 'peaks') {
        // a gene name in the peaks assay: open its region in the tracks; click a peak there to color the cells
        const g = await panel.goToGene(q);
        if (g) { $<HTMLInputElement>('atac-locus').value = g.name; $('status').textContent = `${g.name}: click a peak in the tracks below, then “Color cells by this region”`; return; }
      }
      if (q) $('status').textContent = `${q} is not in this assay`;
      return;
    }
    $<HTMLInputElement>('gene').value = s.label(match);
    $<HTMLSelectElement>('metric').value = '';
    $('status').textContent = `Loading ${s.label(match)}…`;
    try {
      await v.setColorBy({ kind: 'gene', gene: match });
      if (s.assay.type === 'chromvar') {
        // deviation z-scores: symmetric range on a diverging scale, every cell colored
        const abs = Array.from(v.values!, Math.abs).filter(Number.isFinite).sort((a, b) => a - b);
        const q = abs[Math.floor(abs.length * 0.99)] || 1;
        v.range = [-q, q];
        v.belowMin = 'color';
        cmapBeforeChromvar ??= v.colormap;  // restored when the cells are colored by something else (v.onChange)
        v.colormap = 'rdbu';
        $<HTMLSelectElement>('cmap').value = 'rdbu';
        v.update();
        showMotif(match);
      } else {
        showMotif(null);
      }
      if (panel && panelWanted()) {
        const pk = s.assay.type === 'peaks' ? peakLocus(match) : null;
        if (pk) {
          const pad = Math.max(20_000, (pk.end - pk.start) * 10);
          await panel.goTo({ chrom: pk.chrom, start: Math.max(0, pk.start - pad), end: pk.end + pad });
          panel.mark = [pk.start, pk.end];
          $('atac-color').hidden = false;
          panel.draw();
          $<HTMLInputElement>('atac-locus').value = `${pk.chrom}:${pk.start + 1}-${pk.end}`;
        } else if (s.assay.type !== 'chromvar') {
          $<HTMLInputElement>('atac-locus').value = match;
          panel.goToGene(match);
        }
      }
      history.replaceState(null, '', query(match));
    } catch (e) {
      $('status').textContent = (e as Error).message;
    }
  }

  function clearValue() {
    showMotif(null);
    document.querySelectorAll('[data-module].on').forEach((li) => li.classList.remove('on'));
    $<HTMLInputElement>('gene').value = '';
    $<HTMLSelectElement>('metric').value = '';
    v.setColorBy({ kind: 'group' });
    history.replaceState(null, '', query());
  }

  // Enter colors at once and the browser then fires change for the same text: color once
  let enteredGene: string | null = null;
  $<HTMLInputElement>('gene').addEventListener('change', (e) => {
    const text = (e.target as HTMLInputElement).value, entered = enteredGene;
    enteredGene = null;
    if (text !== entered) colorByGene(text);
  });
  $<HTMLInputElement>('gene').addEventListener('input', () => { enteredGene = null; });
  $<HTMLInputElement>('gene').addEventListener('input', debounce((e: Event) => { if (v.slide.features.length > DATALIST_MAX) fillDatalist((e.target as HTMLInputElement).value); }, 150));
  $<HTMLSelectElement>('assay').onchange = (e) => switchAssay((e.target as HTMLSelectElement).value);
  $<HTMLInputElement>('gene').addEventListener('keydown', (e) => {
    if (e.key !== 'Enter') return;
    const input = e.target as HTMLInputElement;
    colorByGene(input.value);
    enteredGene = input.value;  // as colorByGene left it (the feature's own spelling)
  });
  $<HTMLSelectElement>('metric').onchange = (e) => {
    const key = (e.target as HTMLSelectElement).value;
    $<HTMLInputElement>('gene').value = '';
    if (key.startsWith('module:')) openSavedModule(key.slice(7));
    else if (key) v.setColorBy({ kind: 'obs', key }); else clearValue();
  };

  // ------------------------------------------------------------- module scores (hub: module_score.py)
  // A pasted gene list scored in every cell on the server (AUCell AUC, or Seurat AddModuleScore); the server cleans
  // and matches the names (case, quotes, separators). A score can be saved under a label: kept as a small file with
  // the dataset and opened again without computing.
  interface SavedModule { id: string; name: string; method: string; assay: string; genes: string[]; missing: string[]; owner: string; ownerName?: string; created: number; mayEdit?: boolean }
  // used / missing / converted are a bounded sample; nUsed / nMissing / nConverted are the full counts (absent from older servers)
  interface ModuleInfo { given: number; used: string[]; converted: Record<string, string>; missing: string[]; method: string; k?: number; controls?: number;
    nUsed?: number; nMissing?: number; nConverted?: number }
  const MODULE_KEY = 'vizhub-module-genes';
  let savedModules: SavedModule[] = [];
  let lastModule: { genes: string; method: string } | null = null;
  const METHOD_LABEL: Record<string, string> = { auc: 'AUC', seurat: 'Seurat' };
  const headers = (json = false) => ({ ...(json ? { 'content-type': 'application/json' } : {}), ...(workspace() ? { 'x-vizhub-workspace': workspace()!.id } : {}) });

  const nUsed = (info: ModuleInfo) => info.nUsed ?? info.used.length;

  function moduleNote(info: ModuleInfo) {
    const conv = Object.entries(info.converted);
    const nConv = info.nConverted ?? conv.length, nMissing = info.nMissing ?? info.missing.length;
    const shown = (list: string[], n: number) => esc(list.slice(0, 12).join(', ')) + (n > Math.min(12, list.length) ? ` +${n - Math.min(12, list.length)}` : '');
    return [`<b>${nUsed(info)} of ${info.given}</b> genes scored${info.method === 'auc' ? ` · AUC over each cell's top ${info.k} genes` : ` · ${info.controls} control genes`}`,
      nConv ? `<span class="warn">Matched by another spelling: ${esc(conv.slice(0, 10).map(([a, b]) => `${a} → ${b}`).join(', '))}${nConv > Math.min(10, conv.length) ? ` +${nConv - Math.min(10, conv.length)}` : ''}</span>` : '',
      nMissing ? `<span class="warn">Not in this dataset: ${shown(info.missing, nMissing)}</span>` : ''].filter(Boolean).join('<br>');
  }

  async function scoreModule() {
    const text = $<HTMLTextAreaElement>('module-genes').value, method = $<HTMLSelectElement>('module-method').value;
    const note = $('module-note'), go = $<HTMLButtonElement>('module-go');
    try { localStorage.setItem(MODULE_KEY, text); } catch { /* private window */ }
    go.disabled = true;
    note.hidden = false;
    try {
      for (;;) {
        const res = await fetch('/hub/api/module-score', { method: 'POST', headers: headers(true),
          body: JSON.stringify({ base: v.slide.base, assay: v.slide.assay.key, genes: text, method }) });
        if (res.status === 202) {
          const p = await res.json();
          note.innerHTML = `Ranking the genes of every cell — once for this dataset, then scores take a second: ${Math.round((p.progress || 0) * 100)}%`;
          await new Promise((r) => setTimeout(r, 2000));
          continue;
        }
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error ?? `Scoring failed (${res.status})`);
        const info = JSON.parse(res.headers.get('x-module') || '{}') as ModuleInfo;
        const values = new Float32Array(await res.arrayBuffer());
        note.innerHTML = moduleNote(info);
        lastModule = { genes: text, method };
        $('module-save').hidden = false;
        const name = $<HTMLInputElement>('module-name');
        if (!name.value) name.value = info.used.slice(0, 3).join(' ') + (nUsed(info) > 3 ? ' …' : '');
        // a new, unsaved score: no saved one is selected
        $<HTMLSelectElement>('metric').value = '';
        document.querySelectorAll('[data-module].on').forEach((li) => li.classList.remove('on'));
        await showModule(`${METHOD_LABEL[info.method] ?? info.method} score · ${info.used.slice(0, 4).join(', ')}${nUsed(info) > Math.min(4, info.used.length) ? ` +${nUsed(info) - Math.min(4, info.used.length)}` : ''}`, values, info.method);
        break;
      }
    } catch (e) {
      note.innerHTML = `<span class="warn">${esc((e as Error).message)}</span>`;
    } finally {
      go.disabled = false;
    }
  }

  async function showModule(label: string, values: Float32Array, method: string) {
    $<HTMLInputElement>('gene').value = '';
    await v.setColorBy({ kind: 'values', label, values });
    if (method === 'seurat') {  // centered on 0: the 1st–99th percentile, every cell colored
      const sorted = Float32Array.from(values).sort();
      v.range = [sorted[Math.floor(sorted.length * 0.01)], sorted[Math.floor(sorted.length * 0.99)]];
      v.belowMin = 'color';
      v.update();
    }
  }

  async function saveModule() {
    if (!lastModule) return;
    const name = $<HTMLInputElement>('module-name').value.trim();
    if (!name) { $<HTMLInputElement>('module-name').focus(); return; }
    try {
      const res = await fetch('/hub/api/module-scores', { method: 'POST', headers: headers(true),
        body: JSON.stringify({ base: v.slide.base, assay: v.slide.assay.key, genes: lastModule.genes, method: lastModule.method, name }) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error ?? 'Could not save');
      await loadModules(data.id);
      $('status').textContent = `Saved “${name}”: it opens again without computing`;
    } catch (e) {
      $('module-note').innerHTML += `<br><span class="warn">${esc((e as Error).message)}</span>`;
    }
  }

  async function loadModules(selected = '') {
    try {
      const res = await fetch(`/hub/api/module-scores?base=${encodeURIComponent(v.slide.base)}`, { headers: headers() });
      savedModules = res.ok ? await res.json() : [];
    } catch { savedModules = []; }
    const here = savedModules.filter((m) => m.assay === v.slide.assay.key || (v.slide.assays.length === 1));
    $('module-list').innerHTML = here.map((m) => `<li data-module="${esc(m.id)}"${m.id === selected ? ' class="on"' : ''}>
        <button type="button" class="pick" title="${esc(`${m.genes.length} genes: ${m.genes.join(', ')}${m.ownerName ? ` · saved by ${m.ownerName}` : ''}`)}">${esc(m.name)}<small>${esc(METHOD_LABEL[m.method] ?? m.method)} · ${m.genes.length} genes</small></button>
        ${m.mayEdit ? `<button type="button" class="x" data-module-delete="${esc(m.id)}" title="Delete this saved score" aria-label="Delete">×</button>` : '<span></span>'}</li>`).join('');
    // also offered with the numeric annotations
    const metric = $<HTMLSelectElement>('metric');
    metric.querySelector('optgroup[data-modules]')?.remove();
    if (here.length) metric.insertAdjacentHTML('beforeend', `<optgroup label="Module scores" data-modules>${here.map((m) => `<option value="module:${esc(m.id)}">${esc(m.name)} (${esc(METHOD_LABEL[m.method] ?? m.method)})</option>`).join('')}</optgroup>`);
    if (selected) { metric.value = `module:${selected}`; openSavedModule(selected); }
    expr?.refresh();
  }

  async function openSavedModule(id: string) {
    const m = savedModules.find((x) => x.id === id);
    if (!m) return;
    $('status').textContent = `Loading ${m.name}…`;
    const res = await fetch(`/hub/api/module-scores/values?base=${encodeURIComponent(v.slide.base)}&id=${encodeURIComponent(id)}`, { headers: headers() });
    if (!res.ok) { $('status').textContent = `Could not open ${m.name}`; return; }
    $<HTMLSelectElement>('metric').value = `module:${id}`;
    document.querySelectorAll('[data-module]').forEach((li) => li.classList.toggle('on', (li as HTMLElement).dataset.module === id));
    await showModule(`${m.name} (${METHOD_LABEL[m.method] ?? m.method})`, new Float32Array(await res.arrayBuffer()), m.method);
  }

  $('module-go').onclick = scoreModule;
  $('module-keep').onclick = saveModule;
  $<HTMLInputElement>('module-name').addEventListener('keydown', (e) => { if (e.key === 'Enter') saveModule(); });
  $<HTMLTextAreaElement>('module-genes').addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) scoreModule(); });
  try { $<HTMLTextAreaElement>('module-genes').value = localStorage.getItem(MODULE_KEY) ?? ''; } catch { /* private window */ }
  $('module-list').addEventListener('click', async (e) => {
    const t = e.target as HTMLElement;
    const del = t.closest<HTMLElement>('[data-module-delete]');
    if (del) {
      const m = savedModules.find((x) => x.id === del.dataset.moduleDelete);
      if (!m || !confirm(`Delete the saved score “${m.name}”?`)) return;
      const res = await fetch(`/hub/api/module-scores?base=${encodeURIComponent(v.slide.base)}&id=${encodeURIComponent(m.id)}`, { method: 'DELETE', headers: headers() });
      if (!res.ok) { $('status').textContent = (await res.json().catch(() => ({}))).error ?? `Could not delete ${m.name}`; return; }
      if ($<HTMLSelectElement>('metric').value === `module:${m.id}`) clearValue();
      loadModules();
      return;
    }
    const li = t.closest<HTMLElement>('[data-module]');
    if (li) openSavedModule(li.dataset.module!);
  });
  $('clear-value').onclick = clearValue;
  $<HTMLSelectElement>('norm').onchange = (e) => {
    v.norm = (e.target as HTMLSelectElement).value as 'log' | 'raw';
    if (v.colorBy.kind === 'gene') v.setColorBy({ ...v.colorBy });
  };
  // a colormap picked by hand is kept, also when leaving the chromVAR view
  $<HTMLSelectElement>('cmap').onchange = (e) => { v.colormap = (e.target as HTMLSelectElement).value; cmapBeforeChromvar = null; v.update(); };
  $<HTMLSelectElement>('below').onchange = (e) => { v.belowMin = (e.target as HTMLSelectElement).value as typeof v.belowMin; v.update(); };
  const setRange = (a: number, b: number) => { v.range = [Math.min(a, b), Math.max(a, b)]; debouncedUpdate(); };
  lo.onchange = () => setRange(+lo.value, v.range[1]);
  hi.onchange = () => setRange(v.range[0], +hi.value);
  loS.oninput = () => setRange(fromSlider(loS.value), v.range[1]);
  hiS.oninput = () => setRange(v.range[0], fromSlider(hiS.value));

  // ------------------------------------------------------------- regions

  const userRegions = (): Region[] => JSON.parse(localStorage.getItem(storeKey('regions')) ?? '[]');
  const allRegions = () => [...v.slide.meta.regions.map((r) => ({ ...r, preset: true })), ...userRegions()];

  function renderRegions() {
    const sel = v.selection;
    $('selection').hidden = !sel;
    if (sel) {
      const n = v.selectedIndices().length;
      $('sel-count').textContent = `${n.toLocaleString()} cells selected${v.cropped ? ' · cropped' : ''}`;
      $('crop').textContent = v.cropped ? 'Show all cells' : 'Crop to selection';
      const spec = v.slide.spec(v.groupBy);
      if (spec) {
        const counts = v.categoryCounts(spec.key, true), colors = v.catColors.get(spec.key)!;
        const top = counts.map((c, i) => [c, i]).filter(([c]) => c).sort((a, b) => b[0] - a[0]).slice(0, 8);
        $('composition').innerHTML = top.map(([c, i]) => `<li><span style="background:${esc(colors[i])};width:${(c / n) * 100}%"></span>
          <em>${esc(spec.categories![i])}</em><b>${((c / n) * 100).toFixed(1)}%</b></li>`).join('');
      }
    }
    $('regions').innerHTML = allRegions().map((r, k) => `<li>
        <button type="button" class="name" data-r="${k}">${esc(r.name)}</button>
        <span class="n">${r.cells.length.toLocaleString()}${r.preset ? ' · preset' : ''}</span>
        ${r.preset ? '' : `<button type="button" class="x" data-del="${k}" title="Delete">×</button>`}
      </li>`).join('');
  }

  $('regions').addEventListener('click', (e) => {
    const t = e.target as HTMLElement, regions = allRegions();
    if (t.dataset.r) { v.selectRegion(regions[+t.dataset.r]); v.fitSelection(); }
    if (t.dataset.del) {
      const r = regions[+t.dataset.del];
      localStorage.setItem(storeKey('regions'), JSON.stringify(userRegions().filter((u) => u.name !== r.name)));
      renderRegions();
    }
  });
  $('crop').onclick = () => v.setCrop(!v.cropped);
  $('invert').onclick = () => v.invertSelection();
  $('clear').onclick = () => v.setSelection(null);
  $('save').onclick = () => {
    const name = prompt('Name this region', `Region ${userRegions().length + 1}`)?.trim();
    if (!name) return;
    const rest = userRegions().filter((r) => r.name !== name);
    localStorage.setItem(storeKey('regions'), JSON.stringify([...rest, { name, cells: v.selectedIndices() }]));
    renderRegions();
  };
  $('export').onclick = async () => {
    try { save(await v.exportCsv(), `${projectId}_${slideId}${v.selection ? '_selection' : ''}.csv`); }
    catch (e) { toast(`Could not export the cells: ${esc((e as Error).message)}`); }
  };

  // ------------------------------------------------------------- image channels

  function renderChannels() {
    const img = v.slide.meta.image;
    $('image-section').hidden = !img;
    if (!img) return;
    $('channels').innerHTML = img.channels.map((c, i) => {
      const s = v.channels[i];
      // a brightfield image (H&E, IHC) is drawn in its own colors: no tint, but an opacity to see the spots over it
      return `<div class="channel" data-ch="${i}">
        <label class="check"><input type="checkbox" data-k="visible" ${s.visible ? 'checked' : ''}>
          ${s.rgb ? '' : `<input type="color" value="${esc(s.color)}" data-k="color">`} ${esc(c.name)}</label>
        <div class="ch-sliders">
          <label>Black <input type="range" min="0" max="254" value="${s.lo}" data-k="lo"></label>
          <label>White <input type="range" min="1" max="255" value="${s.hi}" data-k="hi"></label>
          <label>Gamma <input type="range" min="0.3" max="2.5" step="0.05" value="${s.gamma}" data-k="gamma"></label>
          ${s.rgb ? `<label>Opacity <input type="range" min="0.05" max="1" step="0.05" value="${s.opacity}" data-k="opacity"></label>` : ''}
        </div>
      </div>`;
    }).join('');
  }
  $('channels').addEventListener('input', (e) => {
    const el = e.target as HTMLInputElement, i = +el.closest<HTMLElement>('[data-ch]')!.dataset.ch!, ch = v.channels[i];
    const k = el.dataset.k!;
    if (k === 'visible') { ch.visible = el.checked; v.updateImage(true); return; }
    if (k === 'color') ch.color = el.value;
    else (ch as unknown as Record<string, number>)[k] = +el.value;
    if (ch.hi <= ch.lo) ch.hi = ch.lo + 1;
    imageUpdate();
  });
  const imageUpdate = debounce(() => v.updateImage(), 30);
  $<HTMLInputElement>('show-image').onchange = (e) => { v.showImage = (e.target as HTMLInputElement).checked; v.render(); };

  // ------------------------------------------------------------- display + toolbar

  $<HTMLSelectElement>('layout').onchange = (e) => { v.setLayout((e.target as HTMLSelectElement).value); v.update(); renderLabelsRow(); };
  // the annotation's category names on an embedding (remembered in this browser, like the background)
  const LABEL_KEY = 'vizhub-plot-labels';
  const savedLabels = () => { try { return localStorage.getItem(LABEL_KEY); } catch { return null; } };
  function renderLabelsRow() {
    if (!v) return;
    const on = v.labelSize > 0;
    $('labels-row').hidden = !v.labelsPossible();
    $<HTMLInputElement>('labels').checked = on;
    $('label-size').hidden = !on;
  }
  function setLabels(size: number) {
    v.labelSize = size;
    try { localStorage.setItem(LABEL_KEY, String(size || -(+$<HTMLInputElement>('label-size').value))); } catch { /* private window */ }
    renderLabelsRow();
    v.render();
  }
  $<HTMLInputElement>('labels').onchange = (e) => setLabels((e.target as HTMLInputElement).checked ? +$<HTMLInputElement>('label-size').value : 0);
  $<HTMLInputElement>('label-size').oninput = (e) => setLabels(+(e.target as HTMLInputElement).value);
  $<HTMLSelectElement>('shape').onchange = (e) => { v.shape = (e.target as HTMLSelectElement).value as typeof v.shape; v.render(); };
  $<HTMLInputElement>('size').oninput = (e) => { v.pointScale = +(e.target as HTMLInputElement).value; v.render(); };
  $<HTMLInputElement>('opacity').oninput = (e) => { v.opacity = +(e.target as HTMLInputElement).value; v.render(); };
  // Plot background: Genome Canvas's canvas color for the theme (--canvas), or a color of the viewer's own
  // (remembered in this browser). Scale bar, outlines and "below min" cells pick a contrasting ink.
  const BG_KEY = 'vizhub-canvas-bg';
  const customBg = () => { try { return localStorage.getItem(BG_KEY); } catch { return null; } };
  const toHex = (c: string) => {
    const x = document.createElement('canvas').getContext('2d')!;
    x.fillStyle = c;
    return x.fillStyle.startsWith('#') ? x.fillStyle : '#000000';
  };
  let ink = '#eceff4';
  function applyBackground() {
    const color = toHex(customBg() || css('--canvas') || '#ffffff');
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16) / 255);
    const dark = 0.2126 * r + 0.7152 * g + 0.0722 * b < 0.5;
    ink = dark ? '#eceff4' : '#2e3440';
    canvas.style.background = color;
    canvas.style.setProperty('--sv-ink', ink);
    canvas.style.setProperty('--sv-halo', dark ? 'rgba(0, 0, 0, .7)' : 'rgba(255, 255, 255, .85)');
    $<HTMLInputElement>('bg').value = color;
    $<HTMLInputElement>('bg-theme').checked = !customBg();
    if (v) {
      v.belowGray = dark ? [96, 103, 115] : [200, 205, 213];
      v.labelInk = dark ? [236, 239, 244] : [46, 52, 64];
      v.labelHalo = dark ? [20, 24, 31, 220] : [255, 255, 255, 220];
      v.update();
    }
  }
  $<HTMLInputElement>('bg').oninput = (e) => {
    try { localStorage.setItem(BG_KEY, (e.target as HTMLInputElement).value); } catch { /* private window */ }
    applyBackground();
  };
  $<HTMLInputElement>('bg-theme').onchange = (e) => {
    if ((e.target as HTMLInputElement).checked) { try { localStorage.removeItem(BG_KEY); } catch { /* private window */ } }
    else { try { localStorage.setItem(BG_KEY, $<HTMLInputElement>('bg').value); } catch { /* private window */ } }
    applyBackground();
  };
  window.addEventListener('vizhub:theme', () => applyBackground());
  window.addEventListener('storage', (e) => { if (e.key === BG_KEY) applyBackground(); });
  applyBackground();
  document.querySelectorAll<HTMLButtonElement>('[data-tool]').forEach((b) => (b.onclick = () => {
    document.querySelectorAll('[data-tool]').forEach((x) => x.classList.toggle('on', x === b));
    v.setTool(b.dataset.tool as Tool);
  }));
  $('fit').onclick = () => v.fit();
  document.querySelectorAll<HTMLButtonElement>('[data-shot]').forEach((b) => (b.onclick = async () => {
    const format = (b.dataset.shot || 'png') as 'png' | 'svg' | 'pdf';
    try {
      const blob = format === 'png' ? await v.screenshot(ink) : await figureBlob(await v.figureSvg(ink), format, { title: `${projectId} ${slideId}` });
      save(blob, `${projectId}_${slideId}.${format}`);
    } catch (e) {
      toast(`Could not save the ${format.toUpperCase()}: ${esc((e as Error).message)}`);
    }
  }));
  const slideHref = (p: string, s: string) => `/${kindPath}/${encodeURIComponent(p)}/?s=${encodeURIComponent(s)}`;
  $<HTMLSelectElement>('slide').onchange = (e) => {
    const [p, s] = (e.target as HTMLSelectElement).value.split('\n');
    location.href = slideHref(p, s);
  };

  function fillSlides(projects: Project[]) {
    $('slide').innerHTML = (projectId ? '' : '<option value="" selected disabled>Choose a dataset…</option>') +
      projects.map((p) => `<optgroup label="${esc(p.title)}${p.mine === false && p.ownerName ? ` · shared by ${esc(p.ownerName)}` : ''}">${p.slides.map((s) =>
        `<option value="${esc(`${p.id}\n${s.id}`)}" ${p.id === projectId && s.id === slideId ? 'selected' : ''}>${esc(s.title ?? s.id)}</option>`).join('')}</optgroup>`).join('');
  }

  /** No slide chosen yet (the Visualize entry): list the datasets to load. */
  function showPicker(projects: Project[]) {
    $('sv').classList.add('sv--empty');
    msg.hidden = false;
    msg.innerHTML = projects.length ? `<div class="picker">
        <h2>Choose a dataset</h2>
        ${projects.map((p) => `<section>
          <h3>${esc(p.title)}</h3>
          <p>${esc([p.technology, p.species, p.panel].filter(Boolean).join(' · '))}</p>
          ${p.citation ? `<p class="cite">${esc(p.citation)}${p.sourceUrl ? ` · <a href="${esc(p.sourceUrl)}" target="_blank" rel="noopener">source data</a>` : ''}</p>` : ''}
          <div>${p.slides.map((s) => `<a href="${slideHref(p.id, s.id)}"><strong>${esc(s.title ?? s.id)}</strong>${s.description ? `<span>${esc(s.description)}</span>` : ''}</a>`).join('')}</div>
        </section>`).join('')}
      </div>` : `<p>No ${kind === 'spatial' ? 'spatial' : 'single-cell'} datasets in the hub yet.<br><a class="btn btn--primary btn--sm" href="/#add">Add data in the hub</a></p>`;
  }

  function renderStatus() {
    const shown = v.visibleCount();
    $('status').textContent = `${shown.toLocaleString()} of ${v.slide.n.toLocaleString()} cells shown${v.filters.size ? ` · filtered by ${[...v.filters.keys()].map((k) => v.slide.spec(k)?.label ?? k).join(', ')}` : ''}`;
  }

  // ------------------------------------------------------------- start

  async function start() {
    const back = document.querySelector<HTMLAnchorElement>('.sv-head .back')!;
    back.href = `/${kindPath}/`;
    back.textContent = `← Your ${kind === 'spatial' ? 'spatial' : 'single-cell'} datasets`;
    if (!projectId) {  // /spatial/ or /single-cell/: the data management page
      $('sv').hidden = true;
      const m = document.querySelector<HTMLElement>('[data-manager]')!;
      m.hidden = false;
      mountManager(m, kind);
      return;
    }
    await loadWorkspace();
    // other workspaces' datasets: add one and open it here (shared.ts)
    const head = document.querySelector<HTMLElement>('.sv-head')!;
    head.insertAdjacentHTML('beforeend', sharedCard(kind));
    bindShared(head, kind, { addLabel: 'Add & open', onAdded: (added) => { location.href = added[0].url; } });
    let projects: Project[];
    try {
      projects = await listProjects(kind, projectId);
    } catch (e) {
      fail(esc((e as Error).message));
      return;
    }
    const project = projects.find((p) => p.id === projectId);
    if (projectId && !project) {
      fail(`There is no ${kind === 'spatial' ? 'spatial' : 'single-cell'} dataset “${esc(projectId)}”.<br><a class="btn btn--primary btn--sm" href="/${kindPath}/">Your datasets</a>`);
      return;
    }
    const slideMeta = project ? project.slides.find((s) => s.id === slideId) ?? project.slides[0] : undefined;
    slideId = slideMeta?.id ?? '';
    fillSlides(projects);
    if (!project || !slideMeta) { showPicker(projects); return; }
    try {
      const slide = await new Slide(slideMeta.base!).load(assayKey);
      document.title = `${slide.meta.title} · ${viewerName} · Omics Canvas`;
      msg.hidden = true;
      v = new Viewer(canvas, slide);
      // tissue data opened in the single-cell viewer starts on its embedding (Display → Layout has Spatial too)
      if (kind !== 'spatial' && slide.meta.spatial !== false && slide.meta.embeddings.length) v.setLayout(preferredEmbedding(slide.meta.embeddings).key);
      applyBackground();
    } catch (e) {
      fail(esc((e as Error).message));
      return;
    }
    const m = v.slide.meta;
    const tissue = m.spatial !== false;
    $('facts').textContent = [m.technology, m.species, m.panel, m.preservation?.replace(/_/g, ' '), `${m.nCells.toLocaleString()} ${m.technology?.startsWith('Slide-seq') ? 'beads' : 'cells'}`, v.slide.assays.length > 1 ? v.slide.assays.map((a) => `${a.label} ${(a.nFeatures ?? 0).toLocaleString()}`).join(' / ') : `${v.slide.features.length.toLocaleString()} genes`]
      .filter(Boolean).join(' · ');
    if (m.source?.url) {
      $('source').innerHTML = `Published data · <a href="${esc(m.source.url)}" target="_blank" rel="noopener">${esc(m.source.name)}</a>`;
      $('source').hidden = false;
    }
    $('assay').innerHTML = v.slide.assays.map((a) => `<option value="${esc(a.key)}">${esc(a.label)} · ${(a.nFeatures ?? 0).toLocaleString()}</option>`).join('');
    assayKey = v.slide.assay.key;
    renderAssay();
    $('surface').textContent = m.image ? 'image' : 'plot';

    const groups = [...new Set(m.obs.filter((o) => !o.hidden).map((o) => o.group ?? ''))];
    const optgroups = (type: string) => groups.map((g) => {
      const opts = m.obs.filter((o) => o.type === type && !o.hidden && (o.group ?? '') === g);
      return opts.length ? `<optgroup label="${esc(g || 'Other')}">${opts.map((o) => `<option value="${esc(o.key)}">${esc(o.label)}</option>`).join('')}</optgroup>` : '';
    }).join('');
    $('group').innerHTML = optgroups('category');
    $<HTMLSelectElement>('group').value = v.groupBy;
    $('metric').innerHTML = '<option value="">—</option>' + optgroups('number');
    $('layout').innerHTML = (tissue ? '<option value="spatial">Spatial</option>' : '') + m.embeddings.map((e) => `<option value="${esc(e.key)}">${esc(e.label)}</option>`).join('');
    $<HTMLSelectElement>('layout').value = v.layout;
    if (!m.boundaries) $('shape-row').hidden = true;

    // custom colors chosen earlier on this slide
    for (const o of m.obs) if (o.type === 'category') {
      const saved = localStorage.getItem(storeKey(`colors:${o.key}`));
      if (saved) try { const c = JSON.parse(saved); if (c.length === o.categories!.length) v.catColors.set(o.key, c); } catch { /* ignore */ }
    }

    const panelRefresh = debounce(() => panel?.refresh(), 80);
    expr = mountExpression({ viewer: () => v, dataset: projectId, sample: () => slideId, headers, ink: () => ink, save,
      savedModules: () => savedModules.filter((m) => m.assay === v.slide.assay.key || v.slide.assays.length === 1), lastModule: () => lastModule });
    const exprRefresh = debounce(() => expr?.refresh(), 150);
    v.onChange = () => {
      // colored by something else than a chromVAR motif now: back to the colormap from before the motif
      if (cmapBeforeChromvar !== null && !(v.colorBy.kind === 'gene' && v.slide.assay.type === 'chromvar')) {
        v.colormap = cmapBeforeChromvar;
        $<HTMLSelectElement>('cmap').value = cmapBeforeChromvar;
        cmapBeforeChromvar = null;
        v.update();  // calls this again
        return;
      }
      renderLegend(); renderScale(); renderRegions(); renderStatus(); panelRefresh(); exprRefresh();
    };
    // labels: a size (on), or minus the size last used (off)
    const lab = +(savedLabels() ?? -16);
    if (lab) $<HTMLInputElement>('label-size').value = String(Math.abs(lab));
    v.labelSize = lab > 0 ? lab : 0;
    renderLabelsRow();
    loadFilters();
    loadModules();
    updatePanel();
    renderChannels();
    v.update();
    const gene = params.get('gene');
    if (gene) colorByGene(gene);
    new ResizeObserver(() => v.render()).observe(canvas);
    window.addEventListener('vizhub:theme', () => { renderScale(); panel?.draw(); drawLogo(); });
    new ResizeObserver(() => drawLogo()).observe($('motif'));
  }
  /** The coverage panel under the plot; it follows the side panel through v.onChange. */
  // first of these found in the dataset's gene annotation (looked up case-insensitively)
  const DEFAULT_ATAC_GENES = ['Myh11', 'Acta2', 'Gapdh', 'Actb'];

  async function setupAtac() {
    const [{ Atac }, { AtacPanel, parseLocus, fmtLocus }] = await Promise.all([import('./spatial/atac'), import('./spatial/atacPanel')]);
    $('atac').hidden = !panelWanted();  // the assay may have changed while the modules loaded
    const hint = $('atac-info').textContent!;
    $('atac-info').textContent = 'Loading chromatin accessibility…';
    const atac = await new Atac(v.slide, v.slide.meta.atac!.file).load();
    $('atac-info').textContent = hint;
    const p = new AtacPanel($<HTMLCanvasElement>('atac-canvas'), $('atac-tip'), v, atac);
    p.onInfo = (t) => { $('atac-info').textContent = t; };
    p.onMark = (mark) => { $('atac-color').hidden = !mark; };
    panel = p;
    const input = $<HTMLInputElement>('atac-locus');
    const go = async (text: string) => {
      const locus = parseLocus(text);
      if (locus) return p.goTo(locus);
      const g = text.trim() && await p.goToGene(text.trim());
      if (g) input.value = g.name;
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(input.value); });
    document.querySelectorAll<HTMLButtonElement>('[data-atac-move]').forEach((b) => (b.onclick = () => p.move(+b.dataset.atacMove!)));
    document.querySelectorAll<HTMLButtonElement>('[data-atac-zoom]').forEach((b) => (b.onclick = () => p.zoom(+b.dataset.atacZoom!)));
    $<HTMLInputElement>('atac-shared').onchange = (e) => { p.shared = (e.target as HTMLInputElement).checked; p.draw(); };
    if (atac.meta.peaks && atac.meta.peaks.minNlog10q !== 0) {  // MACS3 peaks have q values; an object's peak set does not
      $('atac-peaks-row').hidden = false;
      $<HTMLSelectElement>('atac-peakq').onchange = (e) => { p.peakMinQ = +(e.target as HTMLSelectElement).value; p.draw(); };
    }
    $('atac-color').onclick = async () => {
      if (!p.mark || !p.locus) return;
      const locus = { chrom: p.locus.chrom, start: p.mark[0], end: p.mark[1] }, label = `Accessibility ${fmtLocus(locus)}`;
      $('status').textContent = `Loading ${label}…`;
      try {
        const values = await atac.regionValues(locus);
        $<HTMLInputElement>('gene').value = '';
        $<HTMLSelectElement>('metric').value = '';
        await v.setColorBy({ kind: 'values', label, values });
      } catch (e) {
        $('status').textContent = `Could not read ${label}: ${(e as Error).message}`;
      }
    };
    $('atac-fold').onclick = () => {
      const folded = $('atac').classList.toggle('folded');
      $('atac-fold').textContent = folded ? '▸' : '▾';
    };
    if (v.colorBy.kind === 'gene' || params.get('gene')) {
      const g = v.colorBy.kind === 'gene' ? v.colorBy.gene : params.get('gene')!;
      const pk = peakLocus(g);
      if (pk) { await p.goTo({ chrom: pk.chrom, start: Math.max(0, pk.start - 20_000), end: pk.end + 20_000 }); p.mark = [pk.start, pk.end]; $('atac-color').hidden = false; p.draw(); return; }
      input.value = g; await go(g); return;
    }
    // nothing chosen yet: open at a smooth muscle marker so the tracks show right away
    for (const marker of DEFAULT_ATAC_GENES) {
      const g = await p.atac.locate(marker);
      if (g) { input.value = g.name; await go(g.name); return; }
    }
  }

  start();
