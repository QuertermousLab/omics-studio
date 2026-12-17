
  // Perturb viewer page: the <script> of QuertermousLab/athena src/components/CrisprExplorer.astro,
  // adapted to the hub (screen in the URL path /crispr/<screen>/, /hub/api/projects, no sign-in).
  import { css, esc, initChrome, loadWorkspace } from './common';
  import { mountManager } from './manager';
  import { bindShared, sharedButton } from './shared';
  import { openReportsDialog } from './reports-dialog';
  import { canvasGenome, canvasURL, enhancerArcTracks, geneLinks, region, listScreens, loadTests, PerturbSeq, screenFdr, significantAt, type ProgramEffects, type Screen, type Test } from './crispr/data';
  import { Scatter } from './crispr/plots';
  import { listProjects, type Project } from './spatial/data';

  const $ = <T extends HTMLElement = HTMLElement>(s: string) => document.querySelector<T>(`[data-${s}]`)!;
  const params = new URLSearchParams(location.search);
  // data colors from the theme (--down/--up/--ns), read at draw time so plots follow light/dark
  const C = { get down() { return css('--down'); }, get up() { return css('--up'); }, get ns() { return css('--ns'); } };
  const plotA = new Scatter($<HTMLCanvasElement>('plot-a'), $('tip-a'));
  const plotB = new Scatter($<HTMLCanvasElement>('plot-b'), $('tip-b'));
  let screen: Screen;
  /** the analysis shown, when the screen has several (?a=<id>; '' = the screen's own) */
  let analysis: NonNullable<Screen['analyses']>[number] | undefined;
  let singleCell: Project[] = [];
  const screenId = decodeURIComponent(location.pathname.split('/')[2] ?? '') || (params.get('s') ?? '');
  initChrome('crispr');
  window.addEventListener('vizhub:theme', () => { plotA.draw(); plotB.draw(); });

  /** a P value stored as -log10 P */
  const p10 = (nlog: number) => { const p = 10 ** -nlog; return nlog >= 300 ? '< 1e-300' : p >= 0.001 ? p.toPrecision(2) : p.toExponential(1); };
  const lfc = (v: number) => `${v > 0 ? '+' : ''}${v.toFixed(2)}`;
  const setUrl = (k: string, v: string | null) => {
    v ? params.set(k, v) : params.delete(k);
    history.replaceState(null, '', `?${params}`);
  };
  const fail = (html: string) => { $('msg').innerHTML = html; $('msg').hidden = false; };
  /** CSV text with quoting (Excel / R / pandas read it as is); numbers with 7 significant digits (values are stored as
   *  32-bit floats, more digits would only be noise) */
  const csv = (header: string[], rows: (string | number | boolean | null | undefined)[][]) =>
    [header, ...rows].map((r) => r.map((v) => {
      const t = v == null ? '' : typeof v === 'number' && !Number.isInteger(v) ? String(+v.toPrecision(7)) : String(v);
      return /[",\n\r]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
    }).join(',')).join('\n') + '\n';
  const pOf = (nlog: number) => 10 ** -nlog;

  /** A table's sort: the column key and its direction ('' = the table's own order). */
  type Sort = { key: string; desc: boolean };
  /** A header cell that sorts its table when clicked (the table's click handler calls `resort`). */
  const th = (label: string, key: string, s: Sort, title: string) =>
    `<th class="cx-sort" data-sort="${key}" aria-sort="${s.key === key ? (s.desc ? 'descending' : 'ascending') : 'none'}" title="${esc(title)}">${label}`
    + `<span class="cx-arrow">${s.key === key ? (s.desc ? '▼' : '▲') : ''}</span></th>`;
  /** A click on a sortable header: the sorted column flips, another one starts in its own first direction. */
  const resort = (e: Event, s: Sort, firstDesc: Record<string, boolean>) => {
    const key = (e.target as HTMLElement).closest<HTMLElement>('th[data-sort]')?.dataset.sort;
    if (!key) return false;
    s.desc = s.key === key ? !s.desc : firstDesc[key] ?? false;
    s.key = key;
    return true;
  };
  /** `items` sorted by `value` (stable; missing values last in both directions; names compared naturally). */
  function sortBy<T>(items: T[], value: (x: T) => number | string | null | undefined, desc: boolean): T[] {
    const missing = (v: unknown) => v == null || (typeof v === 'number' && Number.isNaN(v));
    return items.map((x, i) => ({ x, i, v: value(x) })).sort((a, b) => {
      if (missing(a.v) || missing(b.v)) return missing(a.v) === missing(b.v) ? a.i - b.i : missing(a.v) ? 1 : -1;
      const c = typeof a.v === 'string' ? a.v.localeCompare(String(b.v), undefined, { numeric: true, sensitivity: 'base' }) : (a.v as number) - (b.v as number);
      return (desc ? -c : c) || a.i - b.i;
    }).map((o) => o.x);
  }
  /** file name base: the screen (and, in a combined dataset, the screen inside it) */
  const fileBase = () => [screen.id, screen.sample, analysis?.id].filter(Boolean).join('_');
  const save = (text: string, name: string) => {
    const a = Object.assign(document.createElement('a'), { href: URL.createObjectURL(new Blob([text], { type: 'text/csv' })), download: name });
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  const linkButtons = (gene: string) => {
    // enhancer screens bring their enhancer-gene loops along
    const tracks = screen.kind === 'enhancer' ? enhancerArcTracks(screen, canvasGenome(screen.species, screen.assembly)) : [];
    const l = geneLinks(gene, screen.species, screen.assembly, singleCell, tracks);
    return `<a class="btn btn--light btn--sm" href="${esc(l.locus)}" target="_blank" rel="noopener">${esc(gene)} in Genome Canvas</a>
      ${l.singleCell ? `<a class="btn btn--light btn--sm" href="${esc(l.singleCell)}">${esc(gene)} in single-cell viewer</a>` : ''}`;
  };

  // ============================================================= enhancer screens

  async function enhancer() {
    const tests = await loadTests(screen.base);
    // elements without coordinates (e.g. SCEPTRE grna_target names) are keyed by their name
    const key = (t: Test) => (t.chrom ? `${t.chrom}:${t.start + 1}-${t.end}` : t.element ?? t.set);
    let shown: Test[] = [], selected: string | null = params.get('t');
    const sort: Sort = { key: '', desc: false };  // '' = strongest first (P value)
    const sortValue: Record<string, (t: Test) => number | string> = {
      element: key, gene: (t) => t.gene, lfc: (t) => t.log2fc, fdr: (t) => -t.nlog10padj,
    };
    $<HTMLInputElement>('q').placeholder = 'Gene, enhancer or chr:start-end';
    $('title-a').textContent = 'All enhancer–gene tests';
    $('hint-a').textContent = 'log2 fold change of the gene after CRISPRi of the enhancer · click a point';

    const matches = (t: Test, q: string) => {
      if (!q) return true;
      const m = q.replace(/,/g, '').match(/^(chr\w+):(\d+)-(\d+)$/i);
      if (m) return t.chrom?.toLowerCase() === m[1].toLowerCase() && t.end > +m[2] && t.start < +m[3];
      const s = q.toLowerCase();
      return t.gene.toLowerCase() === s || t.gene.toLowerCase().startsWith(s) || key(t).toLowerCase().includes(s) || t.set.toLowerCase().includes(s);
    };

    function render() {
      const q = $<HTMLInputElement>('q').value.trim(), sig = $<HTMLInputElement>('sig').checked;
      shown = tests.filter((t) => (!sig || t.significant) && matches(t, q)).sort((a, b) => b.nlog10p - a.nlog10p);
      if (sort.key) shown = sortBy(shown, sortValue[sort.key], sort.desc);
      $('count').textContent = `${shown.length.toLocaleString()} of ${tests.length.toLocaleString()} tests · ${shown.filter((t) => t.significant).length} significant (FDR < ${screenFdr(screen)})`;
      $('table').innerHTML = `<thead><tr>${th('Enhancer', 'element', sort, 'Sort by enhancer')}${th('Gene', 'gene', sort, 'Sort by gene')}${
        th('log2FC', 'lfc', sort, 'Sort by log2 fold change')}${th('FDR', 'fdr', sort, 'Sort by FDR')}</tr></thead><tbody>${shown.slice(0, 400).map((t, i) =>
        `<tr data-i="${i}" class="${key(t) === selected ? 'on' : ''}${t.significant ? ' sig' : ''}"><td><span class="mono">${esc(key(t))}</span><br><span class="muted">${esc(t.set)}</span></td>
          <td><b>${esc(t.gene)}</b></td><td>${lfc(t.log2fc)}</td><td>${p10(t.nlog10padj)}</td></tr>`).join('')}</tbody>`;
      const sel = new Set(shown.map((t, i) => (key(t) === selected ? i : -1)).filter((i) => i >= 0));
      const top = new Set(shown.map((t, i) => [t, i] as const).filter(([t]) => t.significant).slice(0, 10).map(([, i]) => i));
      plotA.set({
        x: shown.map((t) => t.log2fc), y: shown.map((t) => t.nlog10p),
        color: (i) => (shown[i].significant ? (shown[i].log2fc < 0 ? C.down : C.up) : C.ns),
        label: (i) => `${shown[i].gene} ← ${key(shown[i])} · log2FC ${lfc(shown[i].log2fc)} · FDR ${p10(shown[i].nlog10padj)}`,
        highlight: sel, named: top, name: (i) => shown[i].gene,
        xLabel: 'log2 fold change', yLabel: '−log10 P', xLines: [0],
      });
      detail();
    }

    function detail() {
      const rows = tests.filter((t) => key(t) === selected);
      if (!rows.length) { $('detail').innerHTML = '<p class="muted">Select an enhancer–gene test in the table or the plot.</p>'; return; }
      const t = rows[0], pad = 150_000;
      // ±150 kb around the element, with the element highlighted
      const genome = canvasGenome(screen.species, screen.assembly);
      const view = t.chrom ? canvasURL({ locus: region(t.chrom, Math.max(0, t.start - pad), t.end + pad), genome,
        highlight: [region(t.chrom, t.start, t.end)], tracks: enhancerArcTracks(screen, genome) }) : '';
      $('detail').innerHTML = `<h3>Enhancer <span class="mono">${esc(key(t))}</span></h3>
        <p class="muted">${[t.set, `${t.guides} guides`, t.chrom ? `${(t.end - t.start).toLocaleString()} bp` : '', screen.cell ?? ''].filter(Boolean).map(esc).join(' · ')}</p>
        <table class="table"><thead><tr><th>Gene tested</th><th>log2FC</th><th>P</th><th>FDR</th><th></th></tr></thead><tbody>
        ${rows.sort((a, b) => b.nlog10p - a.nlog10p).map((r) => `<tr class="${r.significant ? 'sig' : ''}"><td><b>${esc(r.gene)}</b></td><td>${lfc(r.log2fc)}</td>
          <td>${p10(r.nlog10p)}</td><td>${p10(r.nlog10padj)}</td><td>${r.significant ? '<span class="pill--ok">significant</span>' : ''}</td></tr>`).join('')}
        </tbody></table>
        <div class="btns">${view ? `<a class="btn btn--primary btn--sm" href="${esc(view)}" target="_blank" rel="noopener" title="${esc(region(t.chrom, t.start, t.end))} highlighted, with this screen's enhancer–gene links">Open ±150 kb in Genome Canvas</a>` : ''}
          ${linkButtons(rows.find((r) => r.significant)?.gene ?? t.gene)}
          <button type="button" class="btn btn--light btn--sm" data-csv-element>Download (CSV)</button></div>`;
    }

    const testRow = (t: Test) => [key(t), t.chrom || '', t.chrom ? t.start + 1 : '', t.chrom ? t.end : '', t.set, t.gene, t.geneId, t.log2fc,
      pOf(t.nlog10p), pOf(t.nlog10padj), t.significant, t.guides];
    const testHeader = ['element', 'chrom', 'start', 'end', 'set', 'gene', 'gene_id', 'log2fc', 'p_value', 'adj_p_value', 'significant', 'guides'];
    $('export').onclick = () => {
      const q = $<HTMLInputElement>('q').value.trim(), filtered = q || $<HTMLInputElement>('sig').checked;
      save(csv(testHeader, shown.map(testRow)), `${fileBase()}_tests${filtered ? '_filtered' : ''}.csv`);
    };
    $('detail').addEventListener('click', (e) => {
      if (!(e.target as HTMLElement).closest('[data-csv-element]') || !selected) return;
      save(csv(testHeader, tests.filter((t) => key(t) === selected).map(testRow)), `${fileBase()}_${selected.replace(/[^\w.-]+/g, '_')}.csv`);
    });
    const select = (t: Test | undefined) => { selected = t ? key(t) : null; setUrl('t', selected); render(); };
    $('table').onclick = (e) => {
      if (resort(e, sort, {})) return render();
      const tr = (e.target as HTMLElement).closest<HTMLElement>('tr[data-i]');
      if (tr) select(shown[+tr.dataset.i!]);
    };
    plotA.onClick = (i) => i != null && select(shown[i]);
    $<HTMLInputElement>('q').oninput = render;
    $<HTMLInputElement>('sig').onchange = render;
    if (params.get('g')) $<HTMLInputElement>('q').value = params.get('g')!;
    render();
  }

  // ============================================================= Perturb-seq screens

  async function perturbseq() {
    const ps = await new PerturbSeq(screen.base).load();
    // significance as the screen was converted (its up / down counts and knockdown flags use the same FDR)
    const fdr = screenFdr(screen), SIGNIFICANT = significantAt(fdr);
    const progData: Promise<ProgramEffects | null> = screen.programs
      ? fetch(screen.programs.url).then((r) => (r.ok ? r.json() : null)).catch(() => null) : Promise.resolve(null);
    const progSort: Sort = { key: 'fdr', desc: false };
    const T = ps.targets, deg = (i: number) => T[i].up + T[i].down;
    let order: number[] = [], current = Math.max(0, T.findIndex((t) => t.name === params.get('t')));
    // the target list starts with the targets that change the most genes; the affected-gene table with the lowest FDR
    const listSort: Sort = { key: 'deg', desc: true }, degSort: Sort = { key: 'fdr', desc: false };
    const listValue: Record<string, (i: number) => number | string | undefined> = {
      name: (i) => T[i].name, kd: (i) => T[i].knockdown?.log2fc, deg,
    };
    if (!params.get('t')) current = T.map((_, i) => i).sort((a, b) => deg(b) - deg(a))[0];
    $<HTMLInputElement>('q').placeholder = 'Target gene';
    $('sig-label').textContent = 'Knockdown confirmed only';
    $('panel-b').hidden = false;
    $('title-a').textContent = 'Targets ranked by number of affected genes';
    $('hint-a').textContent = `genes with FDR < ${fdr} · colored = target knockdown confirmed · click a point`;

    function renderList() {
      const q = $<HTMLInputElement>('q').value.trim().toLowerCase(), sig = $<HTMLInputElement>('sig').checked;
      order = sortBy(T.map((_, i) => i).filter((i) => (!q || T[i].name.toLowerCase().startsWith(q)) && (!sig || T[i].knockdown?.significant)),
        listValue[listSort.key], listSort.desc);
      $('count').textContent = `${order.length} of ${T.length} targets · ${ps.genes.length.toLocaleString()} readout genes`;
      $('table').innerHTML = `<thead><tr>${th('Target', 'name', listSort, 'Sort by target gene')}${
        th('Knockdown', 'kd', listSort, 'Sort by knockdown log2 fold change (targets not tested last)')}${
        th('↓ / ↑ genes', 'deg', listSort, 'Sort by the number of affected genes (down + up)')}</tr></thead><tbody>${order.map((i) => {
        const t = T[i], k = t.knockdown;
        return `<tr data-i="${i}" class="${i === current ? 'on' : ''}"><td><b>${esc(t.name)}</b></td>
          <td>${k ? `${lfc(k.log2fc)} ${k.significant ? '✓' : '<span class="muted">n.s.</span>'}` : '—'}</td>
          <td>${t.down} / ${t.up}</td></tr>`;
      }).join('')}</tbody>`;
      const rank = [...order].sort((a, b) => deg(b) - deg(a));
      const pos = new Map(rank.map((ti, r) => [ti, r]));
      plotA.set({
        x: rank.map((_, r) => r + 1), y: rank.map((ti) => deg(ti)), yLog: true,
        color: (r) => (T[rank[r]].knockdown?.significant ? C.down : C.ns),
        label: (r) => { const t = T[rank[r]]; return `${t.name} · ${t.down} down, ${t.up} up · knockdown ${t.knockdown ? lfc(t.knockdown.log2fc) : '—'}`; },
        highlight: new Set(pos.has(current) ? [pos.get(current)!] : []),
        named: new Set(rank.slice(0, 8).map((_, r) => r)), name: (r) => T[rank[r]].name,
        xLabel: 'Target rank', yLabel: `Affected genes (FDR < ${fdr})`,
      });
      plotA.onClick = (r) => r != null && selectTarget(rank[r]);
    }

    async function renderTarget() {
      const t = T[current];
      $('title-b').textContent = `${t.name} knockdown: effect on every readout gene`;
      const e = await ps.effectsOfTarget(current);
      if (T[current] !== t) return;
      const find = $<HTMLInputElement>('find').value.trim().toLowerCase();
      const self = ps.geneIndex(t.name);
      const hl = new Set<number>();
      for (let k = 0; k < e.index.length; k++) {
        const g = ps.genes[e.index[k]].toLowerCase();
        if (e.index[k] === self || (find && g === find)) hl.add(k);
      }
      const named = new Set<number>();
      for (let k = 0; k < e.index.length && named.size < 12; k++) if (e.nlog10padj[k] >= SIGNIFICANT) named.add(k);
      plotB.set({
        x: e.log2fc, y: e.nlog10p,
        color: (k) => (e.nlog10padj[k] >= SIGNIFICANT ? (e.log2fc[k] < 0 ? C.down : C.up) : C.ns),
        label: (k) => `${ps.genes[e.index[k]]} · log2FC ${lfc(e.log2fc[k])} · FDR ${p10(e.nlog10padj[k])}`,
        highlight: hl, named, name: (k) => ps.genes[e.index[k]],
        xLabel: 'log2 fold change', yLabel: '−log10 P', xLines: [0],
      });
      plotB.onClick = (k) => k != null && lookupGene(ps.genes[e.index[k]]);

      let sig: number[] = [];
      for (let k = 0; k < e.index.length; k++) if (e.nlog10padj[k] >= SIGNIFICANT) sig.push(k);
      const degValue: Record<string, (k: number) => number | string> = {
        gene: (k) => ps.genes[e.index[k]], lfc: (k) => e.log2fc[k], fdr: (k) => -e.nlog10padj[k],
      };
      sig = sortBy(sig, degValue[degSort.key], degSort.desc);
      const programs = screen.programs ? programsOf(t.name, await progData) : '';
      if (T[current] !== t) return;
      const kd = t.knockdown;
      $('detail').innerHTML = `<h3>${esc(t.name)}</h3>
        <p class="muted">guides at <span class="mono">${esc(t.chrom)}:${(t.start + 1).toLocaleString()}-${t.end.toLocaleString()}</span> · ${t.guides} guides ·
          knockdown ${kd ? `log2FC ${lfc(kd.log2fc)}, FDR ${p10(kd.nlog10padj)} ${kd.significant ? '(confirmed)' : '(not significant)'}` : 'not tested'} ·
          ${t.tested.toLocaleString()} readout genes tested</p>
        <div class="btns">${linkButtons(t.name)}<button type="button" class="btn btn--light btn--sm" data-csv>Download all ${t.tested.toLocaleString()} results (CSV)</button></div>
        <h4>${sig.length} affected genes (FDR < ${fdr})</h4>
        ${sig.length ? `<div class="cx-table cx-table--short"><table class="table" data-deg><thead><tr>${th('Gene', 'gene', degSort, 'Sort by gene')}${
          th('log2FC', 'lfc', degSort, 'Sort by log2 fold change')}${th('FDR', 'fdr', degSort, 'Sort by FDR')}</tr></thead><tbody>
          ${sig.slice(0, 200).map((k) => `<tr data-g="${esc(ps.genes[e.index[k]])}"><td><b>${esc(ps.genes[e.index[k]])}</b></td><td>${lfc(e.log2fc[k])}</td><td>${p10(e.nlog10padj[k])}</td></tr>`).join('')}
          </tbody></table></div>` : `<p class="muted">None at FDR < ${fdr}.</p>`}${programs}`;
      $('detail').querySelector('[data-programs]')?.addEventListener('click', (ev) => {
        if (resort(ev, progSort, { lfc: false })) renderTarget();
      });
      $('detail').querySelector<HTMLElement>('[data-csv]')!.onclick = () => {
        const ids = ps.geneIds.length > 0;
        save(csv(['gene', ...(ids ? ['gene_id'] : []), 'log2fc', 'p_value', 'adj_p_value', 'significant'], Array.from({ length: e.index.length }, (_, k) =>
          [ps.genes[e.index[k]], ...(ids ? [ps.geneIds[e.index[k]]] : []), e.log2fc[k], pOf(e.nlog10p[k]), pOf(e.nlog10padj[k]), e.nlog10padj[k] >= SIGNIFICANT])),
          `${fileBase()}_${t.name}.csv`);
      };
      $('detail').querySelector('[data-deg]')?.addEventListener('click', (ev) => {
        if (resort(ev, degSort, { lfc: false })) { renderTarget(); return; }
        const g = (ev.target as HTMLElement).closest<HTMLElement>('tr[data-g]')?.dataset.g;
        if (g) lookupGene(g);
      });
    }

    /** The PerturbNMF gene programs a target changes, each linked to its page in the program explorer. */
    function programsOf(target: string, data: ProgramEffects | null) {
      if (!data) return '<h4>Gene programs changed</h4><p class="muted">Program results could not be loaded.</p>';
      const K = data.programs.length, byId = new Map(data.programs.map((p) => [p.id, p]));
      const multi = data.conditions.length > 1, fdr = data.fdr ?? 0.05;
      const head = `<h4>Gene programs changed <span class="muted">· PerturbNMF (K = ${K})${data.title ? `, ${esc(data.title)}` : ''} · significant in the program explorer (FDR < ${fdr})</span></h4>`;
      let rows = data.targets[target] ?? [];
      if (!rows.length) return `${head}<p class="muted">No program changes at FDR < ${fdr}.</p>`;
      const value: Record<string, (r: [number, number, number, number]) => number | string> = {
        name: (r) => byId.get(r[0])?.name ?? '', lfc: (r) => r[1], fdr: (r) => -r[2],
      };
      rows = sortBy(rows, value[progSort.key], progSort.desc);
      const max = Math.max(...rows.map((r) => Math.abs(r[1])), 0.01);
      const viewer = screen.programs?.viewer;
      return `${head}<p class="muted">${new Set(rows.map((r) => r[0])).size} of ${K} programs${viewer ? ' · click a program to open it in the program explorer' : ''}</p>
        <div class="cx-table cx-table--short"><table class="table cx-bars cx-programs" data-programs><thead><tr>${th('Program', 'name', progSort, 'Sort by program name')}
          <th></th>${th('log2FC', 'lfc', progSort, 'Sort by the effect on program usage (log2 fold change)')}${th('FDR', 'fdr', progSort, 'Sort by FDR')}</tr></thead><tbody>${rows.map(([id, v, nlog, c]) => {
          const p = byId.get(id), w = (Math.abs(v) / max) * 50;
          const tip = [`Program ${id}`, p?.category, ...Object.entries(p?.annotations ?? {}).map(([k, a]) => `${k}: ${a}`),
            p?.annotations ? '' : p?.sentence].filter(Boolean).join('\n');
          const name = `<span class="pid">P${id}</span>${esc(p?.name ?? `Program ${id}`)}`;
          return `<tr><td class="pname" title="${esc(tip)}">${viewer ? `<a href="${esc(`${viewer}#program-${id}`)}" target="_blank" rel="noopener">${name} ↗</a>` : name}
              ${p?.category || multi ? `<small>${[multi ? data.conditions[c] : '', p?.category].filter(Boolean).map(esc).join(' · ')}</small>` : ''}</td>
            <td class="cx-bar"><span style="${v < 0 ? `right:50%;width:${w}%` : `left:50%;width:${w}%`};background:${v < 0 ? C.down : C.up}"></span></td>
            <td>${lfc(v)}</td><td>${p10(nlog)}</td></tr>`;
        }).join('')}</tbody></table></div>`;
    }

    async function lookupGene(gene: string) {
      const gi = ps.geneIndex(gene);
      const box = $('lookup');
      box.hidden = false;
      if (gi < 0) { box.innerHTML = `<h3>${esc(gene)}</h3><p class="muted">Not a readout gene in this screen.</p>`; return; }
      setUrl('g', ps.genes[gi]);
      $<HTMLInputElement>('find').value = ps.genes[gi];
      renderTarget();
      const e = await ps.effectsOnGene(gi);
      const n = e.index.length, top = Math.min(n, 30);
      const max = Math.max(...Array.from(e.log2fc.slice(0, top), Math.abs), 0.01);
      const nsig = Array.from(e.nlog10padj).filter((v) => v >= SIGNIFICANT).length;
      box.innerHTML = `<h3>Which perturbations change ${esc(ps.genes[gi])}?</h3>
        <p class="muted">${nsig} of ${n.toLocaleString()} targets change it at FDR < ${fdr} · strongest ${top} shown · click a target</p>
        <div class="btns">${linkButtons(ps.genes[gi])}<button type="button" class="btn btn--light btn--sm" data-csv-gene>Download all ${n.toLocaleString()} results (CSV)</button></div>
        <table class="table cx-bars"><tbody>${Array.from({ length: top }, (_, k) => {
          const t = T[e.index[k]], v = e.log2fc[k], sigk = e.nlog10padj[k] >= SIGNIFICANT, w = (Math.abs(v) / max) * 50;
          return `<tr data-t="${e.index[k]}"><td><b>${esc(t.name)}</b></td>
            <td class="cx-bar"><span style="${v < 0 ? `right:50%;width:${w}%` : `left:50%;width:${w}%`};background:${sigk ? (v < 0 ? C.down : C.up) : C.ns}"></span></td>
            <td>${lfc(v)}</td><td>${p10(e.nlog10padj[k])}</td></tr>`;
        }).join('')}</tbody></table>`;
      box.querySelector<HTMLElement>('[data-csv-gene]')!.onclick = () => save(csv(['target', 'log2fc', 'p_value', 'adj_p_value', 'significant'],
        Array.from({ length: n }, (_, k) => [T[e.index[k]].name, e.log2fc[k], pOf(e.nlog10p[k]), pOf(e.nlog10padj[k]), e.nlog10padj[k] >= SIGNIFICANT])),
        `${fileBase()}_perturbations_changing_${ps.genes[gi]}.csv`);
      box.querySelector('tbody')!.addEventListener('click', (ev) => {
        const ti = (ev.target as HTMLElement).closest<HTMLElement>('tr[data-t]')?.dataset.t;
        if (ti) selectTarget(+ti);
      });
    }

    $('export').onclick = () => {
      const q = $<HTMLInputElement>('q').value.trim(), filtered = q || $<HTMLInputElement>('sig').checked;
      save(csv(['target', 'gene_id', 'chrom', 'start', 'end', 'guides', 'knockdown_log2fc', 'knockdown_adj_p_value', 'knockdown_confirmed',
        'readout_genes_tested', 'genes_down', 'genes_up'], order.map((i) => {
        const t = T[i], k = t.knockdown;
        return [t.name, t.geneId, t.chrom, t.chrom ? t.start + 1 : '', t.chrom ? t.end : '', t.guides,
          k ? k.log2fc : '', k ? pOf(k.nlog10padj) : '', k ? k.significant : '', t.tested, t.down, t.up];
      })), `${fileBase()}_targets${filtered ? '_filtered' : ''}.csv`);
    };

    function selectTarget(i: number) {
      current = i;
      setUrl('t', T[i].name);
      renderList();
      renderTarget();
    }

    $('table').onclick = (e) => {
      if (resort(e, listSort, { deg: true })) return renderList();
      const tr = (e.target as HTMLElement).closest<HTMLElement>('tr[data-i]');
      if (tr) selectTarget(+tr.dataset.i!);
    };
    $<HTMLInputElement>('q').oninput = renderList;
    $<HTMLInputElement>('sig').onchange = renderList;
    $<HTMLInputElement>('find').addEventListener('keydown', (e) => { if (e.key === 'Enter') lookupGene((e.target as HTMLInputElement).value); });
    renderList();
    await renderTarget();
    if (params.get('g')) lookupGene(params.get('g')!);
  }

  // ============================================================= start

  async function start() {
    const back = document.querySelector<HTMLAnchorElement>('.cx-head .back')!;
    back.href = '/crispr/';
    back.textContent = '← Your CRISPR screens';
    if (!screenId) {  // /crispr/: the data management page
      $('cx').hidden = true;
      const m = document.querySelector<HTMLElement>('[data-manager]')!;
      m.hidden = false;
      mountManager(m, 'crispr');
      return;
    }
    await loadWorkspace();
    // other workspaces' screens: add one and open it here (shared.ts)
    $('screen').insertAdjacentHTML('afterend', sharedButton('crispr'));
    bindShared(document.querySelector('.cx-head')!, 'crispr', { addLabel: 'Add & open', onAdded: (added) => { location.href = added[0].url; } });
    listProjects('singlecell').then((p) => (singleCell = p)).catch(() => {});
    let screens: Screen[];
    try { screens = await listScreens(screenId); } catch (e) { fail(esc((e as Error).message)); return; }
    if (!screens.some((s) => s.id === screenId)) { fail(`There is no CRISPR screen “${esc(screenId)}”.<br><a class="btn btn--primary btn--sm" href="/crispr/">Your CRISPR screens</a>`); return; }
    const order = ['enhancer', 'perturbseq'];
    screens.sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind) || a.title.localeCompare(b.title));
    // a combined dataset holds several screens: ?s= picks one (the first by default)
    const here = screens.filter((s) => s.id === screenId);
    screen = here.find((s) => s.sample && s.sample === params.get('s')) ?? here[0];
    const option = (s: Screen) => `<option value="${esc(s.url ?? `/crispr/${s.id}/`)}" ${s === screen ? 'selected' : ''}>${esc(s.title)}${s.mine === false && s.ownerName ? ` · shared by ${esc(s.ownerName)}` : ''}</option>`;
    const groups = [...new Set(screens.filter((s) => s.group).map((s) => s.id))];
    $('screen').innerHTML = [
      ...groups.map((g) => { const g0 = screens.find((s) => s.id === g)!; return `<optgroup label="${esc(g0.group!)}">${screens.filter((s) => s.id === g).map(option).join('')}</optgroup>`; }),
      ...[['enhancer', 'Enhancer screens'], ['perturbseq', 'Perturb-seq (TSS CRISPRi)']].map(([k, label]) => {
        const list = screens.filter((s) => !s.group && s.kind === k);
        return list.length ? `<optgroup label="${label}">${list.map(option).join('')}</optgroup>` : '';
      }),
    ].join('');
    $<HTMLSelectElement>('screen').onchange = (e) => { location.href = (e.target as HTMLSelectElement).value; };
    // other analyses of the same screen (SCEPTRE / Mixscale …): a switch in the header; the page reloads with ?a=
    const analyses = screen.analyses ?? [];
    if (analyses.length > 1) {
      analysis = analyses.find((a) => a.id === (params.get('a') ?? '')) ?? analyses[0];
      if (analysis.base) screen.base = analysis.base;
      if (analysis.method) screen.method = analysis.method;
      if (analysis.fdr != null) screen.fdr = analysis.fdr;  // converted with its own threshold
      $('analyses').hidden = false;
      $('analyses').innerHTML = `<span class="muted">Analysis</span>${analyses.map((a) =>
        `<button type="button" class="cx-seg${a === analysis ? ' on' : ''}" data-a="${esc(a.id)}" aria-pressed="${a === analysis}" title="${esc(a.note)}">${esc(a.label)}</button>`).join('')}`;
      $('analyses').onclick = (e) => {
        const b = (e.target as HTMLElement).closest<HTMLElement>('[data-a]');
        if (!b || b.dataset.a === analysis!.id) return;
        b.dataset.a ? params.set('a', b.dataset.a) : params.delete('a');
        location.search = params.toString();
      };
    }
    $('facts').textContent = [screen.species, screen.cell, screen.assembly, screen.method].filter(Boolean).join(' · ');
    // the screen's interactive reports (PerturbNMF gene program explorer …), each opened as its own page; the
    // screen's owner locates and manages them (reports-dialog.ts)
    const showReports = (sc: Screen) => {
      const reports = sc.reports ?? [];
      const manage = sc.reportsEditable && sc.reportsOf;
      $('reports').hidden = !reports.length && !manage;
      $('reports').innerHTML = reports.map((r) => `<a class="btn btn--light btn--sm" href="${esc(r.url)}" target="_blank" rel="noopener" title="${esc(r.title)} — opens the report">
        <svg class="icon"><use href="#i-file"/></svg><span>${esc(r.title)}</span> ↗</a>`).join('')
        + (manage ? (reports.length
          ? '<button type="button" class="icon-btn sm" data-manage title="Locate and manage the Gene Program Explorer HTML" aria-label="Manage reports"><svg class="icon"><use href="#i-folder"/></svg></button>'
          : '<button type="button" class="btn btn--quiet btn--sm" data-manage title="Locate the PerturbNMF Gene Program Explorer HTML of this screen"><svg class="icon"><use href="#i-folder"/></svg><span>Link Gene Program Explorer…</span></button>') : '');
      const b = document.querySelector<HTMLElement>('[data-reports] [data-manage]');
      if (b) b.onclick = () => openReportsDialog(sc.reportsOf!, sc.title, async () => {
        const fresh = (await listScreens(screenId).catch(() => [] as Screen[])).find((x) => x.id === sc.id && (x.sample ?? '') === (sc.sample ?? ''));
        if (fresh) { sc.reports = fresh.reports; showReports(sc); }
      }, sc.sources?.find((x) => x.path)?.path);
    };
    showReports(screen);
    $('source').innerHTML = `${screen.group ? `<b>${esc(screen.group)}</b>${screen.groupDescription ? ` — ${esc(screen.groupDescription)}` : ''}<br>` : ''}${esc(screen.description ?? '')}${screen.citation ? ` <em>${esc(screen.citation)}</em>.` : ''}
      Data: ${(screen.sources ?? []).map((s) => s.url ? `<a href="${esc(s.url)}" target="_blank" rel="noopener">IGVF ${esc(s.accession)}</a>` : `<span class="mono">${esc(s.path ?? s.accession)}</span>`).join(', ')}
      ${analysis?.note ? `<br><b>${esc(analysis.label)}:</b> ${esc(analysis.note)}` : ''}`;
    document.title = `${screen.title} · Perturb viewer · Omics Canvas`;
    $('msg').hidden = true;
    try { await (screen.kind === 'enhancer' ? enhancer() : perturbseq()); } catch (e) { fail(esc((e as Error).message)); }
  }
  start();
