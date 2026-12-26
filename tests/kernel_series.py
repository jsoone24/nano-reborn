"""Rebuild source files that the kernel patch series creates, from the patches in this tree alone.

A file that starts as "--- /dev/null" in one patch and is changed by later patches of the same series can be replayed without
the kernel source. The hunks must fit exactly (as patch --fuzz=0)."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHAIN = json.loads((ROOT / 'manifests/kernel-jnr116-build-chain.json').read_text())
HUNK = re.compile(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')


def patches(what, kernel='v116.9'):
    """Paths of the 'linux', 'nvgpu' or 'nvmap' patches of a kernel, in order."""
    if what == 'nvmap':
        rows = CHAIN['nvmap_patches']
    elif what == 'nvgpu':
        rows = CHAIN['kernels'][kernel]['nvgpu_patches']
    else:
        k = CHAIN['kernels'][kernel]
        rows = [p for s in CHAIN['steps'][:k['steps']] + k.get('own_steps', []) for p in s['patches']]
    return [ROOT / r['path'] for r in rows]


def sections(text):
    """[(old name, new name, [(old start, [lines])])] of a unified diff."""
    out, lines, i = [], text.split('\n'), 0
    while i < len(lines):
        if lines[i].startswith('--- ') and i + 1 < len(lines) and lines[i + 1].startswith('+++ '):
            name = [re.sub(r'^[ab]/', '', l[4:].split('\t')[0].strip()) for l in lines[i:i + 2]]
            hunks = []
            i += 2
            while i < len(lines) and (m := HUNK.match(lines[i])):
                old, new, body = int(m[2] or 1), int(m[4] or 1), []
                i += 1
                while old > 0 or new > 0:
                    l = lines[i] or ' '
                    old -= l[0] in ' -'
                    new -= l[0] in ' +'
                    body.append(l)
                    i += 1
                hunks.append((int(m[1]), body))
            out.append((name[0], name[1], hunks))
        else:
            i += 1
    return out


def created(name, what='linux', kernel='v116.9', until=None):
    """Text of a file that the series creates, after the last patch (or after the first patch whose name has `until`)."""
    text = None
    for p in patches(what, kernel):
        for old, new, hunks in sections(p.read_text()):
            if new != name and old != name:
                continue
            if old == '/dev/null':
                text = []
            if text is None:
                raise ValueError('%s is not created by the series' % name)
            out, pos = [], 0
            for start, body in hunks:
                start = max(start - 1, 0)
                out += text[pos:start]
                pos = start
                for l in body:
                    if l[0] in ' -':
                        if text[pos] != l[1:]:
                            raise ValueError('%s: hunk at line %d of %s does not fit' % (p.name, pos + 1, name))
                        pos += 1
                    if l[0] in ' +':
                        out.append(l[1:])
            text = out + text[pos:]
        if until and until in p.name:
            break
    if text is None:
        raise ValueError('no patch creates %s' % name)
    return '\n'.join(text) + '\n'
