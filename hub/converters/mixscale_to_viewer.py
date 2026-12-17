#!/usr/bin/env python3
"""Per-target Mixscale results -> a Perturb-seq screen folder of the Perturb viewer (an alternative analysis of a screen).

Input: a folder with one tab-separated file per target, named after the target gene, with the columns
    gene_ID  log2FC  beta_weight  p_weight  DE_method  p.adj
(the 971-gene HCASMC screen: /nfs/baldar/quanyiz/SplitPool/Large/Markers/gene).

The log2FC column of these files is control vs perturbed, the opposite of the usual direction: the target's own gene
comes out positive in almost every file while its Mixscale beta_weight is negative. Use --flip (the default) to negate
it, so that knockdown and down-regulated genes are negative as in the SCEPTRE results; the conversion reports how many
targets end with a negative knockdown so the direction can be checked. Rows whose log2FC is NA are left out.

Target coordinates, guide counts and Ensembl ids come from the reference screen folder (--reference), so both
analyses line up in the viewer. Output: project.json, targets.json, de.bin/.idx, bygene.bin/.idx (the formats of
igvf_to_viewer.py), written to --out (by convention <source>.vizhub next to the source folder).

    hub/venv/bin/python hub/converters/mixscale_to_viewer.py /nfs/.../Markers/gene \\
        --reference /nfs/baldar/quanyiz/app/athena/crispr/data/view/hcasmc-genome-scale-perturbseq
"""
import argparse
import csv
import json
from pathlib import Path

import numpy as np

FDR = 0.1
LOG10_MAX = 300.0
METHOD = 'Mixscale (perturbation-score-weighted differential expression)'


def nlog10(p):
    p = np.asarray(p, dtype=np.float64)
    with np.errstate(divide='ignore'):
        return np.minimum(-np.log10(np.clip(np.nan_to_num(p, nan=1.0), 0, 1)), LOG10_MAX).astype(np.float32)


def num(v):
    return None if v in ('', 'NA', 'NaN', 'nan', None) else float(v)


def convert(src: Path, out: Path, reference: Path | None = None, flip: bool = True, title: str = 'Mixscale'):
    ref = json.loads((reference / 'targets.json').read_text()) if reference else {'genes': [], 'targets': []}
    ref_by_name = {t['name']: t for t in ref['targets']}
    ref_gene_id = dict(zip(ref['genes'], ref.get('geneIds') or []))
    ref_project = json.loads((reference / 'project.json').read_text()) if reference and (reference / 'project.json').is_file() else {}

    files = sorted(p for p in src.iterdir() if p.is_file() and not p.name.startswith('.'))
    names = [p.name for p in files]
    missing = sorted(set(ref_by_name) - set(names))
    if missing:
        print(f'  {len(missing)} reference targets have no Mixscale file: {", ".join(missing[:10])}')

    sign = -1.0 if flip else 1.0
    t_ix, genes_of, lfc, p, q = [], [], [], [], []
    dropped = 0
    for t, path in enumerate(files):
        with path.open() as f:
            for r in csv.DictReader(f, delimiter='\t'):
                v = num(r['log2FC'])
                if v is None:
                    dropped += 1
                    continue
                t_ix.append(t)
                genes_of.append(r['gene_ID'])
                lfc.append(sign * v)
                pv, qv = num(r['p_weight']), num(r['p.adj'])
                p.append(np.nan if pv is None else pv)
                q.append(np.nan if qv is None else qv)
    print(f'  {len(files)} targets, {len(t_ix):,} rows ({dropped} with log2FC NA left out)')

    genes = sorted(set(genes_of))
    gene_ix = {g: i for i, g in enumerate(genes)}
    t_ix = np.asarray(t_ix, np.int64)
    g_ix = np.fromiter((gene_ix[g] for g in genes_of), np.int64, len(genes_of))
    lfc, q = np.asarray(lfc, dtype=np.float64), np.asarray(q)
    inf = np.isinf(lfc)
    if inf.any():  # JSON has no Infinity (the knockdowns in targets.json): the largest finite change, with its sign
        finite = np.abs(lfc[np.isfinite(lfc)])
        cap = float(finite.max()) if finite.size else 10.0
        lfc = np.where(inf, np.sign(lfc) * cap, lfc)
        print(f'  {int(inf.sum()):,} log2FC values are infinite: written as ±{cap:.4g}, the largest finite change')
    lp, lq = nlog10(p), nlog10(q)
    sig = np.nan_to_num(q, nan=1.0) < FDR

    targets = []
    for t, name in enumerate(names):
        sel = t_ix == t
        own = np.flatnonzero(sel & (g_ix == gene_ix.get(name, -1)))
        r = ref_by_name.get(name, {})
        k = own[0] if len(own) else None
        targets.append(dict(
            name=name, geneId=r.get('geneId', ''), chrom=r.get('chrom', ''), start=r.get('start', 0), end=r.get('end', 0),
            guides=r.get('guides', 0),
            knockdown=None if k is None else dict(log2fc=round(float(lfc[k]), 3), nlog10padj=round(float(lq[k]), 1),
                                                  significant=bool(sig[k])),
            tested=int(sel.sum()), up=int((sel & sig & (lfc > 0)).sum()), down=int((sel & sig & (lfc < 0)).sum())))

    out.mkdir(parents=True, exist_ok=True)

    def blocks(order, other, n_groups, name):
        o = np.lexsort((-lp, order))  # grouped, strongest first, as crispr_to_viewer.py writes them
        recs = np.zeros(len(o), dtype=[('i', '<u4'), ('lfc', '<f4'), ('lp', '<f4'), ('lq', '<f4')])
        recs['i'], recs['lfc'], recs['lp'], recs['lq'] = other[o], lfc[o], lp[o], lq[o]
        counts = np.bincount(order, minlength=n_groups)
        offsets = np.concatenate([[0], np.cumsum(counts)[:-1]]) * 16
        recs.tofile(out / f'{name}.bin')
        np.column_stack([offsets, counts]).astype(np.float64).tofile(out / f'{name}.idx')

    blocks(t_ix, g_ix, len(names), 'de')
    blocks(g_ix, t_ix, len(genes), 'bygene')
    gene_ids = [ref_gene_id.get(g, '') for g in genes]
    (out / 'targets.json').write_text(json.dumps(dict(genes=genes, targets=targets, **({'geneIds': gene_ids} if any(gene_ids) else {})),
                                                 separators=(',', ':'), allow_nan=False))
    stats = dict(targets=len(names), genes=len(genes), tested=len(t_ix), significant=int(sig.sum()))
    keep = {k: ref_project[k] for k in ('species', 'assembly', 'cell') if k in ref_project}
    (out / 'project.json').write_text(json.dumps(dict(
        keep, kind='perturbseq', title=title, method=METHOD, fdr=FDR, stats=stats, slides=[],
        description=f'Mixscale re-analysis: {len(names)} targets, {len(genes):,} readout genes; log2FC is perturbed vs '
                    f'non-targeting cells{" (the source files hold control vs perturbed and were negated)" if flip else ""}.',
        sources=[dict(accession=src.name, url=None, path=str(src))]), indent=1))
    kd = [t['knockdown'] for t in targets if t['knockdown']]
    neg = sum(k['log2fc'] < 0 for k in kd)
    print(f'  {stats}; knockdown measured for {len(kd)} targets: {neg} negative, '
          f'{sum(k["significant"] for k in kd)} at FDR < {FDR}')
    if kd and neg < len(kd) / 2:
        print('  WARNING: most knockdowns are positive; check the log2FC direction (--no-flip / --flip)')
    return stats


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('source', type=Path, help='folder of per-target Mixscale tables')
    ap.add_argument('--reference', type=Path, help='screen folder (targets.json) for target coordinates and gene ids')
    ap.add_argument('--out', type=Path, help='output folder (default: <source>.vizhub)')
    ap.add_argument('--flip', action=argparse.BooleanOptionalAction, default=True,
                    help='negate log2FC (the files hold control vs perturbed; default on)')
    ap.add_argument('--title', default='Mixscale')
    a = ap.parse_args()
    convert(a.source, a.out or a.source.with_name(a.source.name + '.vizhub'), a.reference, a.flip, a.title)


if __name__ == '__main__':
    main()
