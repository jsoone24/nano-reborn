#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Compare the ioctls of the published L4T R32 and R36 driver headers.

usage: r36_uapi_compare.py R32_KERNEL R36_SOURCES [--json]
  R32_KERNEL   the unpacked R32.7.6 kernel source (the folder with nvgpu/ and nvidia/)
  R36_SOURCES  public_sources.tbz2 of R36.4.4, or kernel_oot_modules_src.tbz2, or the folder unpacked from it

The host compiler gives the request numbers and the structure layouts, so nothing is typed in by hand.  Every request
is one of
  same      number, size and layout agree
  moved     same request number, but the argument layout differs
  changed   same type and command number, but the argument size (and so the request number) differs
  r36-only  no R32 request has this type and command number
  r32-only  no R36 request has it
"""
import io
import json
import pathlib
import re
import subprocess
import sys
import tarfile
import tempfile

R32 = ["nvgpu/include/uapi/linux/nvgpu.h", "nvidia/include/uapi/linux/nvhost_ioctl.h",
       "nvidia/include/uapi/linux/nvmap.h"]
R36 = ["nvgpu/include/uapi/linux/" + n for n in (
           "nvgpu-uapi-common.h", "nvgpu-ctrl.h", "nvgpu-event.h", "nvgpu-as.h", "nvgpu-nvs.h", "nvgpu.h")] + [
       "nvidia-oot/include/uapi/linux/nvhost_ioctl.h", "nvidia-oot/include/uapi/linux/nvmap.h"]
CC = ["cc", "-std=gnu11", "-w", "-D__user=", "-D__packed=__attribute__((packed))"]


def unpack_r36(src, into):
    """Return a folder with the R36 headers."""
    src = pathlib.Path(src)
    if src.is_dir():
        return src
    with tarfile.open(src) as tar:
        for m in tar:
            if m.name.endswith("kernel_oot_modules_src.tbz2"):
                inner = tarfile.open(fileobj=io.BytesIO(tar.extractfile(m).read()))
                break
            if m.name in R36:
                (into / m.name).parent.mkdir(parents=True, exist_ok=True)
                (into / m.name).write_bytes(tar.extractfile(m).read())
        else:
            return into
    for m in inner:
        if m.name in R36:
            (into / m.name).parent.mkdir(parents=True, exist_ok=True)
            (into / m.name).write_bytes(inner.extractfile(m).read())
    return into


def cc(args, text):
    r = subprocess.run(CC + args + ["-x", "c", "-"], input=text, text=True, capture_output=True)
    if r.returncode:
        sys.exit(r.stderr)
    return r.stdout


def structs(text):
    """{name: body} of every top-level struct definition in preprocessed text."""
    out = {}
    for m in re.finditer(r"\bstruct\s+(?:__attribute__\s*\(\(.*?\)\)\s*)?(\w+)\s*\{", text):
        depth, i = 1, m.end()
        while depth:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        out[m.group(1)] = " ".join(text[m.end():i - 1].split())
    return out


def fields(body, defs):
    """The member list of a structure; embedded structures are written out."""
    out = []
    for f in re.split(r";\s*(?![^{]*\})", body):
        f = " ".join(f.split())
        if not f:
            continue
        m = re.match(r"struct (\w+) (\w+.*)", f)
        if m and m.group(1) in defs:
            f = "{%s} %s" % ("; ".join(fields(defs[m.group(1)], defs)), m.group(2))
        out.append(f)
    return out


def types_only(members):
    """The same list without member names and without signedness, for the layout comparison."""
    members = [re.sub(r"\b__s(8|16|32|64)\b", r"__u\1", re.sub(r"\bunsigned long\b", "__u64", re.sub(r"\bint\b", "__u32", m))) for m in members]
    return [re.sub(r"\b(?!__|struct|union|unsigned|signed|int|long|char|short)\w+(?=\s*(\[[^]]*\]\s*)*([;}]|$))", "", m)
            for m in members]


def ioctls(root, names):
    """{request name: [number, structure, members]} for the headers of one release."""
    found = {}
    for group in (("nvgpu",), ("nvhost_ioctl",), ("nvmap",)):
        hs = [n for n in names if pathlib.Path(n).name.startswith(group)]
        dirs = sorted({str(pathlib.Path(root, n).parent.parent) for n in hs})
        inc = "".join('#include "%s"\n' % pathlib.Path(root, n).resolve() for n in hs)
        inc = "#include <linux/types.h>\n#include <linux/ioctl.h>\n" + inc
        flags = [x for d in dirs for x in ("-idirafter", d)]
        macros = dict(re.findall(r"^#define (\w+) (.*)$", cc(["-E", "-dM"] + flags, inc), re.M))
        req = {k: v for k, v in macros.items()
               if re.match(r"_IO[RW]*\s*\(", v) and re.match(r"(NVGPU|NVHOST|NVMAP)", k)}
        prog = inc + "#include <stdio.h>\nint main(void){\n" + "".join(
            'printf("%s %%#lx\\n",(unsigned long)%s);\n' % (k, k) for k in sorted(req)) + "}\n"
        with tempfile.TemporaryDirectory() as d:
            cc(flags + ["-o", d + "/p"], prog)
            nums = dict(l.split() for l in subprocess.run([d + "/p"], capture_output=True, text=True,
                                                          check=True).stdout.splitlines())
        defs = structs(re.sub(r"^#.*$", "", cc(["-E"] + flags, inc), flags=re.M))
        for k, v in req.items():
            s = re.search(r"struct (\w+)", v)
            arg = s.group(1) if s else (v.split(",")[-1].strip(" )") if v.count(",") > 1 else "")
            found[k] = [nums[k], arg, fields(defs[arg], defs) if s else [], group[0].split('_')[0]]
    return found


def constants(root, names):
    """{name: value} of the integer constants (macros and enumerators) of the nvgpu headers."""
    hs = [n for n in names if pathlib.Path(n).name.startswith("nvgpu")]
    flags = ["-idirafter", str(pathlib.Path(root, hs[0]).parent.parent)]
    inc = "#include <linux/types.h>\n#include <linux/ioctl.h>\n" + "".join(
        '#include "%s"\n' % pathlib.Path(root, n).resolve() for n in hs)
    macros = dict(re.findall(r"^#define (NVGPU\w+) (.+)$", cc(["-E", "-dM"] + flags, inc), re.M))
    known = [k for k, v in macros.items() if not re.match(r"_IO[RW]*\s*\(|struct|\"", v) and "_IOC" not in v]
    prog = inc + "#include <stdio.h>\nint main(void){\n" + "".join(
        'printf("%s %%lld\\n",(long long)(%s));\n' % (k, k) for k in sorted(known)) + "}\n"
    with tempfile.TemporaryDirectory() as d:
        cc(flags + ["-o", d + "/p"], prog)
        return dict(l.split() for l in subprocess.run([d + "/p"], capture_output=True, text=True, check=True)
                    .stdout.splitlines())


def key(num):
    """Type letter and command number of a request."""
    n = int(num, 16)
    return chr((n >> 8) & 0xff), n & 0xff


def compare(r32, r36):
    old, new = {}, {}
    for k, v in r32.items():
        old.setdefault((v[3],) + key(v[0]), []).append((k, v))
    for k, v in r36.items():
        new.setdefault((v[3],) + key(v[0]), []).append((k, v))
    rows = []
    for t in sorted(set(old) | set(new)):
        for name, v in sorted(new.get(t, [])):
            olds = old.get(t, [])
            # a command number can be used by several requests (nvmap 32 and 64 bit): prefer the same request
            hit = next((o for o in olds if o[1][0] == v[0]), None) or next((o for o in olds if o[0] == name), None) \
                or (olds[0] if olds else None)
            if not hit:
                state = "r36-only"
            elif hit[1][0] != v[0]:
                state = "changed"
            else:
                state = "same" if types_only(hit[1][2]) == types_only(v[2]) else "moved"
            rows.append({"driver": t[0], "type": t[1], "nr": t[2], "name": name, "state": state, "r32": hit[1][0] if hit else None,
                         "r36": v[0], "r32_name": hit[0] if hit else None,
                         "renamed_members": bool(hit) and state == "same" and hit[1][2] != v[2]})
        if t not in new:
            for name, v in sorted(old[t]):
                rows.append({"driver": t[0], "type": t[1], "nr": t[2], "name": name, "state": "r32-only", "r32": v[0], "r36": None,
                             "r32_name": name, "renamed_members": False})
    return rows


def derive(r32_root, r36_src):
    with tempfile.TemporaryDirectory() as d:
        a = ioctls(pathlib.Path(r32_root), R32)
        b = ioctls(unpack_r36(r36_src, pathlib.Path(d)), R36)
    return compare(a, b), a, b


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    table, a, b = derive(sys.argv[1], sys.argv[2])
    if "--json" in sys.argv:
        print(json.dumps(table, indent=1))
    else:
        for r in table:
            print("%-9s %-6s %s %3d %-10s %-10s %s%s" % (r["state"], r["driver"], r["type"], r["nr"], r["r32"] or "-", r["r36"] or "-",
                  r["name"], " (members renamed)" if r["renamed_members"] else ""))
