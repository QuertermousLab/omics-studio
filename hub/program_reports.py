"""PerturbNMF program viewer pages (program_viewer.html) read as data for the Perturb viewer.

The page embeds its data as two script lines, `const PROGRAMS = {…};` and `const META = {…};`. Each program has a
regulator volcano per condition: `g` (index into META.regulator_names, the perturbed genes), `x` (log2FC x 100), `y`
(-log10 adjusted p x 100) and `s` (1 when the report counts the regulator as significant: adjusted p < META.p_value and
|log2FC| beyond META.up / META.down). parse() turns that into what the Perturb viewer shows under a target.
"""
import json
import re
from collections import defaultdict

LINE = re.compile(r'^const (PROGRAMS|META) = (.*);$', re.M)
MAX_BYTES = 64 << 20


def parse(path):
    """{fdr, conditions, title, programs: [{id, name, category, sentence}], targets: {target: [[program, log2FC,
    -log10 FDR, condition index], …]}} (each target's rows strongest first), or None for any other page."""
    with open(path, encoding='utf-8', errors='replace') as f:
        text = f.read(MAX_BYTES)
    found = {m.group(1): m.group(2) for m in LINE.finditer(text)}
    if 'PROGRAMS' not in found or 'META' not in found:
        return None
    programs, meta = json.loads(found['PROGRAMS']), json.loads(found['META'])
    names = meta.get('regulator_names') or []
    targets = defaultdict(list)
    listed = []
    for key, prog in programs.items():
        pid = int(key)
        listed.append(dict(id=pid, name=str(prog.get('label') or f'Program {pid}'), category=str(prog.get('group') or ''),
                           sentence=str(prog.get('sentence') or '')[:600]))
        for c, v in enumerate(prog.get('volcano') or []):
            for g, x, y, sig in zip(v.get('g') or [], v.get('x') or [], v.get('y') or [], v.get('s') or []):
                if sig and 0 <= g < len(names):
                    targets[names[g]].append([pid, round(x / 100, 2), round(y / 100, 2), c])
    for rows in targets.values():
        rows.sort(key=lambda r: (-r[2], -abs(r[1])))
    return dict(fdr=meta.get('p_value'), conditions=[str(c) for c in meta.get('conditions') or []],
                title=str(meta.get('title') or ''), programs=sorted(listed, key=lambda p: p['id']), targets=dict(targets))
