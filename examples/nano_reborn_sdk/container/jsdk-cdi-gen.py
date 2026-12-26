#!/usr/bin/env python3
"""Nano Reborn SDK kit: CDI spec for the edition's GPU stack (the l4t CSV mode, as a CDI spec).

  jsdk-cdi-gen.py [--root /] [--out /etc/cdi/nano-reborn.json] [--check]

Reads /etc/nano-reborn/edition.json, /etc/ld.so.conf.d and the live /dev, and writes one CDI spec, kind
nvidia.com/gpu, device "all":
- device nodes: /dev/nvmap, /dev/nvhost-* (ctrl, ctrl-gpu, gpu, as, dbg/prof are left out), /dev/nvgpu/igpu0/*,
  /dev/host1x-fence, /dev/dri/card* and renderD*;
- read-only bind mounts at the same paths: the compute bundle of the edition (CUDA/cuDNN/TensorRT/driver), the R36
  graphics bundle (EGL/GLES/multimedia, /opt/nvidia-gfx-r36), the CUDA toolkit, the system Python site of the edition
  (torch), /opt/nano-reborn/sdk-kit (samples);
- the library directories come from the host's /etc/ld.so.conf.d (the directory of the compute bundle, e.g.
  /opt/nano-reborn/sdk/full/lib, and /opt/nvidia-gfx-r36/current/lib, symlinks resolved), and the
  container finds them through its own ld.so cache: a createContainer hook `nvidia-cdi-hook update-ldcache --folder
  <dir>...` (the toolkit's own hook, as NVIDIA's generated Jetson specs use it).  The spec sets no LD_LIBRARY_PATH, so
  a user's `docker run -e LD_LIBRARY_PATH=...` is kept unchanged (a CDI env entry replaces the variable; CDI has no
  merge), and the edition libraries still resolve.
- Every library directory must exist and hold its key library (compute bundle: libcuda.so.1 and libcudart.so.*,
  graphics bundle: libEGL_nvidia.so.0), inside an exported mount; otherwise the generator writes nothing and exits 2.
The R32 graphics bundle is not exported (jnr-hwenc stays a host tool).  JSON is valid CDI (YAML superset).
--check verifies an existing spec against the same rules (directories, key libraries, hook binary) and exits 0/2.
"""
import glob
import json
import os
import stat
import sys

DEV_GLOBS = ['/dev/nvmap', '/dev/nvhost-ctrl', '/dev/nvhost-ctrl-gpu', '/dev/nvhost-gpu', '/dev/nvhost-as-gpu',
             '/dev/nvhost-vic', '/dev/nvhost-nvdec', '/dev/nvhost-msenc', '/dev/nvhost-nvjpg', '/dev/nvhost-tsg-gpu',
             '/dev/nvhost-sched-gpu', '/dev/nvgpu/igpu0/*', '/dev/host1x-fence', '/dev/dri/card*', '/dev/dri/renderD*']
HOOK = '/usr/bin/nvidia-cdi-hook'
SDK_PREFIX = '/opt/nano-reborn/sdk'
GFX_PREFIX = '/opt/nvidia-gfx-r36'
LDCONFIG = ('/sbin/ldconfig.real', '/sbin/ldconfig')     # Ubuntu: /sbin/ldconfig is a shell wrapper of ldconfig.real


class GenError(Exception):
    pass


def host(root, p):
    """A host path (absolute, as on the Nano) -> the path under root."""
    return os.path.join(root, p.lstrip('/'))


def realpath_in(root, p):
    """Resolve p's symlinks inside root (absolute links are re-rooted); returns the path as on the Nano."""
    if root in ('/', ''):
        return os.path.realpath(p)
    rr = os.path.realpath(root)
    cur = '/'
    parts = [x for x in p.split('/') if x]
    hops = 0
    while parts:
        x = parts.pop(0)
        if x == '..':
            cur = os.path.dirname(cur.rstrip('/')) or '/'
            continue
        nxt = os.path.join(cur, x)
        hp = os.path.join(rr, nxt.lstrip('/'))
        if os.path.islink(hp):
            hops += 1
            if hops > 40:
                raise GenError(f'{p}: too many symlinks')
            t = os.readlink(hp)
            parts = [y for y in t.split('/') if y] + parts
            cur = '/' if t.startswith('/') else cur
            continue
        cur = nxt
    return cur


def ld_conf_dirs(root):
    """The directories of /etc/ld.so.conf.d/*.conf in ld.so.conf's include order (sorted file names), in file order,
    comments and blank lines dropped."""
    out = []
    for f in sorted(glob.glob(host(root, '/etc/ld.so.conf.d/*.conf'))):
        for line in open(f, errors='replace'):
            line = line.split('#', 1)[0].strip()
            if line and line.startswith('/'):
                out.append((os.path.basename(f), line))
    return out


def under(p, roots):
    return any(p == r or p.startswith(r.rstrip('/') + '/') for r in roots)


def lib_dirs(root, c1, h5, mounts):
    """-> (dirs in order, record).  Every conf directory inside an exported mount, resolved; those of the compute bundle
    (c1) and of the graphics bundle (h5) are required and must hold their key libraries."""
    mroots = [realpath_in(root, m) for m in mounts] + list(mounts)
    dirs, rec, seen = [], [], set()
    for conf, d in ld_conf_dirs(root):
        rd = realpath_in(root, d)
        e = {'conf': conf, 'dir': d, 'resolved': rd, 'exists': os.path.isdir(host(root, rd))}
        if not under(rd, mroots) and not under(d, mounts):
            e['used'] = False
            e['why'] = 'not inside an exported mount'
        elif not e['exists']:
            e['used'] = False
            e['why'] = 'directory does not exist'
        elif rd in seen:
            e['used'] = False
            e['why'] = 'duplicate'
        else:
            e['used'] = True
            dirs.append(rd)
            seen.add(rd)
        rec.append(e)
    c1r, h5r = realpath_in(root, c1), realpath_in(root, h5)
    c1d = [d for d in dirs if under(d, [c1r, c1])]
    h5d = [d for d in dirs if under(d, [h5r, h5])]
    errs = []
    if not c1d:
        errs.append(f'no /etc/ld.so.conf.d directory under the edition compute bundle {c1}')
    elif not any(os.path.exists(host(root, os.path.join(d, 'libcuda.so.1'))) for d in c1d):
        errs.append(f'no libcuda.so.1 in the compute bundle directories {c1d}')
    elif not any(glob.glob(host(root, os.path.join(d, 'libcudart.so.*'))) for d in c1d):
        errs.append(f'no libcudart.so.* in the compute bundle directories {c1d}')
    if not h5d:
        errs.append(f'no /etc/ld.so.conf.d directory under the graphics bundle {h5}')
    elif not any(os.path.exists(host(root, os.path.join(d, 'libEGL_nvidia.so.0'))) for d in h5d):
        errs.append(f'no libEGL_nvidia.so.0 in the graphics bundle directories {h5d}')
    bad = [e for e in rec if under(e['resolved'], [c1r, h5r]) and not e['exists']]
    for e in bad:
        errs.append(f'{e["conf"]}: {e["dir"]} -> {e["resolved"]} does not exist')
    if errs:
        raise GenError('; '.join(errs))
    return dirs, rec


def ldconfig_path(root):
    for p in LDCONFIG:
        if os.path.exists(host(root, p)):
            return p
    raise GenError('no host ldconfig (/sbin/ldconfig.real or /sbin/ldconfig)')


def build_spec(root):
    ej = json.load(open(host(root, '/etc/nano-reborn/edition.json')))
    c1 = SDK_PREFIX + '/' + ej['edition']         # made by "nano-reborn-sdk install"
    h5 = GFX_PREFIX
    cuda = realpath_in(root, '/usr/local/cuda')
    # CDI lstat()s every hostPath and refuses anything that is not itself a device node ("failed to stat CDI
    # host device /dev/nvgpu/igpu0/ctrl: not a device node" on the Nano, where those are symlinks). A symlinked node
    # is exported at its link path with hostPath = the real node; anything that is not a device is left out.
    nodes, skipped = [], []
    for g in DEV_GLOBS:
        for p in sorted(glob.glob(host(root, g))):
            real = os.path.realpath(p)
            rel = (lambda x: '/' + os.path.relpath(x, root) if root not in ('/', '') and x.startswith(os.path.realpath(root) + os.sep) else x)
            try:
                st = os.stat(real)
            except OSError:
                skipped.append(rel(p))
                continue
            if not (stat.S_ISCHR(st.st_mode) or stat.S_ISBLK(st.st_mode)):
                skipped.append(rel(p))
                continue
            e = {'path': rel(p)}
            if os.path.islink(p):
                e['hostPath'] = rel(real)
            if e['path'] not in [n['path'] for n in nodes]:
                nodes.append(e)
    mpaths = [p for p in (c1, h5, cuda, '/usr/local/cuda', '/usr/local/lib/python3.12/dist-packages',
                          '/opt/nano-reborn/sdk-kit',
                          '/opt/nvidia/' + ej['edition']) if os.path.lexists(host(root, p))]
    # on Full /usr/local/cuda is a folder of links into /usr/local/cuda-11.8, where the toolkit is
    toolkits = {'/'.join(t.split('/')[:4]) for d in (cuda, cuda + '/bin') for p in glob.glob(host(root, d) + '/*') if os.path.islink(p)
                for t in [os.readlink(p)] if t.startswith('/usr/local/cuda-')}
    all_mounts = mpaths + sorted(t for t in toolkits - set(mpaths) if os.path.isdir(host(root, t)))
    mounts = [{'hostPath': p, 'containerPath': p, 'options': ['ro', 'nosuid', 'nodev', 'rbind']} for p in all_mounts]
    dirs, rec = lib_dirs(root, c1, h5, mpaths)
    if not os.path.exists(host(root, HOOK)):
        raise GenError(f'{HOOK} missing (nvidia-container-toolkit-base)')
    ldc = ldconfig_path(root)
    args = ['nvidia-cdi-hook', 'update-ldcache', '--ldconfig-path', ldc]
    for d in dirs:
        args += ['--folder', d]
    spec = {'cdiVersion': '0.6.0', 'kind': 'nvidia.com/gpu',
            'devices': [{'name': 'all', 'containerEdits': {'deviceNodes': nodes}}],
            'containerEdits': {'env': ['NANO_REBORN_EDITION=' + ej['edition'],
                                       'NANO_REBORN_LIBRARY_DIRS=' + ':'.join(dirs)],
                               'hooks': [{'hookName': 'createContainer', 'path': HOOK, 'args': args}],
                               'mounts': mounts}}
    return spec, {'nodes': len(nodes), 'skipped': skipped, 'mounts': all_mounts, 'library_dirs': dirs, 'ld_conf': rec,
                  'edition': ej['edition'], 'ldconfig': ldc}


def check_spec(root, path):
    """Re-verify an installed spec: the hook folders exist and hold the key libraries; no LD_LIBRARY_PATH entry."""
    spec = json.load(open(host(root, path)))
    ce = spec.get('containerEdits', {})
    errs = []
    if any(e.split('=', 1)[0] == 'LD_LIBRARY_PATH' for e in ce.get('env', [])):
        errs.append('spec sets LD_LIBRARY_PATH (would replace a user -e LD_LIBRARY_PATH)')
    hooks = [h for h in ce.get('hooks', []) if 'update-ldcache' in h.get('args', [])]
    if not hooks:
        errs.append('no update-ldcache hook')
    folders = []
    for h in hooks:
        if not os.path.exists(host(root, h['path'])):
            errs.append(f'hook binary {h["path"]} missing')
        a = h['args']
        folders += [a[i + 1] for i, x in enumerate(a) if x == '--folder']
    for d in folders:
        if not os.path.isdir(host(root, d)):
            errs.append(f'library dir {d} does not exist')
    if not any(os.path.exists(host(root, os.path.join(d, 'libcuda.so.1'))) for d in folders):
        errs.append('no hook folder holds libcuda.so.1')
    return {'folders': folders, 'errors': errs}


def main(argv):
    root, out, check = '/', '/etc/cdi/nano-reborn.json', False
    i = 1
    while i < len(argv):
        if argv[i] == '--root':
            root = argv[i + 1]; i += 2
        elif argv[i] == '--out':
            out = argv[i + 1]; i += 2
        elif argv[i] == '--check':
            check = True; i += 1
        else:
            print(__doc__)
            return 64
    if check:
        try:
            r = check_spec(root, out)
        except (OSError, ValueError) as e:
            print(f'{out}: cannot check: {e}', file=sys.stderr)
            return 2
        print('JSDK_CDI_CHECK=' + json.dumps(r, sort_keys=True))
        return 2 if r['errors'] else 0
    try:
        spec, info = build_spec(root)
    except (GenError, OSError, KeyError, ValueError) as e:
        print(f'jsdk-cdi-gen: ERROR: {e}; no spec written', file=sys.stderr)
        return 2
    dst = host(root, out)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst + '.tmp', 'w') as f:
        json.dump(spec, f, indent=1, sort_keys=True)
        f.write('\n')
    os.replace(dst + '.tmp', dst)
    print(f'{out}: {info["nodes"]} device nodes, {len(info["mounts"])} mounts, edition {info["edition"]}, library dirs '
          f'{":".join(info["library_dirs"])} (ld cache hook, ldconfig {info["ldconfig"]})'
          + (f'; not device nodes, left out: {" ".join(info["skipped"])}' if info['skipped'] else ''))
    for e in info['ld_conf']:
        if not e['used']:
            print(f'  ld.so.conf.d {e["conf"]}: {e["dir"]} not used ({e["why"]})')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
