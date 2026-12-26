#!/usr/bin/env python3
"""Convert L4T R32 Tegra210 EMC DT tables into the upstream 7.2.8 binary layout.

The kernel patch kernel/patches/bsp-7.2/0009-tegra210-emc-l4t-dt-tables.patch
does the same conversion in the driver; tests/test_tegra210_emc_l4t.py compares
the field lists of both. This program runs on any computer and only reads files.

Input (one of):
  --dts FILE      decompiled DTS (dtc -I dtb -O dts) containing
                  /external-memory-controller@7001b000 in L4T format
  --procfs DIR    a copy of /proc/device-tree/external-memory-controller@7001b000
                  (one file per property, big-endian cells, NUL strings)
Options:
  --ram-code N    select the emc-table@* child whose nvidia,ram-code == N (default 0)
  --out PREFIX    write PREFIX.nominal.bin and PREFIX.derated.bin
Prints a JSON report: per table rate/revision/trained flags and sha256 of each
packed struct tegra210_emc_timing (upstream drivers/memory/tegra/tegra210-emc.h).

Every struct member must come from exactly one DT property with exactly the
expected element count; anything else is an error (no defaults, no padding).
"""
import argparse
import hashlib
import json
import os
import re
import struct
import sys

CLKTREE = ['c0d0u0', 'c0d0u1', 'c0d1u0', 'c0d1u1', 'c1d0u0', 'c1d0u1', 'c1d1u0', 'c1d1u1']
# (member, DT property, kind) in upstream struct order; kind = int count or 'strN'
LAYOUT = [
    ('revision', 'nvidia,revision', 1), ('dvfs_ver', 'nvidia,dvfs-version', 'str60'),
    ('rate', 'clock-frequency', 1), ('min_volt', 'nvidia,emc-min-mv', 1),
    ('gpu_min_volt', 'nvidia,gk20a-min-mv', 1), ('clock_src', 'nvidia,source', 'str32'),
    ('clk_src_emc', 'nvidia,src-sel-reg', 1), ('needs_training', 'nvidia,needs-training', 1),
    ('training_pattern', 'nvidia,training_pattern', 1), ('trained', 'nvidia,trained', 1),
    ('periodic_training', 'nvidia,periodic_training', 1),
] + [(f'trained_dram_clktree[{i}]', f'nvidia,trained_dram_clktree_{t}', 1) for i, t in enumerate(CLKTREE)] \
  + [(f'current_dram_clktree[{i}]', f'nvidia,current_dram_clktree_{t}', 1) for i, t in enumerate(CLKTREE)] + [
    ('run_clocks', 'nvidia,run_clocks', 1), ('tree_margin', 'nvidia,tree_margin', 1),
    ('num_burst', 'nvidia,burst-regs-num', 1), ('num_burst_per_ch', 'nvidia,burst-regs-per-ch-num', 1),
    ('num_trim', 'nvidia,trim-regs-num', 1), ('num_trim_per_ch', 'nvidia,trim-regs-per-ch-num', 1),
    ('num_mc_regs', 'nvidia,burst-mc-regs-num', 1), ('num_up_down', 'nvidia,la-scale-regs-num', 1),
    ('vref_num', 'nvidia,vref-regs-num', 1), ('training_mod_num', 'nvidia,training-mod-regs-num', 1),
    ('dram_timing_num', 'nvidia,dram-timing-regs-num', 1),
    ('ptfv_list', 'nvidia,ptfv', 12), ('burst_regs', 'nvidia,emc-registers', 221),
    ('burst_reg_per_ch', 'nvidia,emc-burst-regs-per-ch', 8),
    ('shadow_regs_ca_train', 'nvidia,emc-shadow-regs-ca-train', 221),
    ('shadow_regs_quse_train', 'nvidia,emc-shadow-regs-quse-train', 221),
    ('shadow_regs_rdwr_train', 'nvidia,emc-shadow-regs-rdwr-train', 221),
    ('trim_regs', 'nvidia,emc-trim-regs', 138), ('trim_perch_regs', 'nvidia,emc-trim-regs-per-ch', 10),
    ('vref_perch_regs', 'nvidia,emc-vref-regs', 4), ('dram_timings', 'nvidia,emc-dram-timing-regs', 5),
    ('training_mod_regs', 'nvidia,emc-training-mod-regs', 20),
    ('save_restore_mod_regs', 'nvidia,emc-save-restore-mod-regs', 12),
    ('burst_mc_regs', 'nvidia,emc-burst-mc-regs', 33), ('la_scale_regs', 'nvidia,emc-la-scale-regs', 24),
    ('min_mrs_wait', 'nvidia,min-mrs-wait', 1), ('emc_mrw', 'nvidia,emc-mrw', 1),
    ('emc_mrw2', 'nvidia,emc-mrw2', 1), ('emc_mrw3', 'nvidia,emc-mrw3', 1),
    ('emc_mrw4', 'nvidia,emc-mrw4', 1), ('emc_mrw9', 'nvidia,emc-mrw9', 1),
    ('emc_mrs', 'nvidia,emc-mrs', 1), ('emc_emrs', 'nvidia,emc-emrs', 1), ('emc_emrs2', 'nvidia,emc-emrs2', 1),
] + [(f'emc_auto_cal_config{s}', f'nvidia,emc-auto-cal-config{s}', 1) for s in ['', '2', '3', '4', '5', '6', '7', '8']] + [
    ('emc_cfg_2', 'nvidia,emc-cfg-2', 1), ('emc_sel_dpd_ctrl', 'nvidia,emc-sel-dpd-ctrl', 1),
    ('emc_fdpd_ctrl_cmd_no_ramp', 'nvidia,emc-fdpd-ctrl-cmd-no-ramp', 1), ('dll_clk_src', 'nvidia,dll-clk-src', 1),
    ('clk_out_enb_x_0_clk_enb_emc_dll', 'nvidia,clk-out-enb-x-0-clk-enb-emc-dll', 1),
    ('latency', 'nvidia,emc-clock-latency-change', 1),
]
# declared counts that must equal the fixed upstream array sizes
COUNTS = {'num_burst': 221, 'num_burst_per_ch': 8, 'num_trim': 138, 'num_trim_per_ch': 10, 'num_mc_regs': 33,
          'num_up_down': 24, 'vref_num': 4, 'training_mod_num': 20, 'dram_timing_num': 5}
STRUCT_SIZE = sum(int(k[3:]) if isinstance(k, str) else 4 * k for _, _, k in LAYOUT)
NOMINAL, DERATED = 'nvidia,tegra21-emc-table', 'nvidia,tegra21-emc-table-derated'


class TableError(ValueError):
    pass


def parse_dts(text):
    """Return the EMC node as nested dicts {'props': {...}, 'children': {name: node}}."""
    start = re.search(r'^\t[\w:]*\s*external-memory-controller@7001b000 \{$', text, re.M)
    if not start:
        raise TableError('no external-memory-controller@7001b000 in DTS')
    stack, root, pos = [], None, start.start()
    for line in text[pos:].split('\n'):
        s = line.strip()
        m = re.match(r'^(?:[\w-]+:\s*)?([\w,@.-]+) \{$', s)
        if m:
            node = {'name': m.group(1), 'props': {}, 'children': {}}
            if stack:
                stack[-1]['children'][node['name']] = node
            else:
                root = node
            stack.append(node)
            continue
        if s == '};':
            stack.pop()
            if not stack:
                return root
            continue
        m = re.match(r'^([\w,#.-]+)(?: = (.*))?;$', s)
        if m and stack:
            val = m.group(2)
            if val is None:
                stack[-1]['props'][m.group(1)] = b''
            elif val.startswith('"'):
                strings = re.findall(r'"((?:[^"\\]|\\.)*)"', val)
                stack[-1]['props'][m.group(1)] = b''.join(x.encode() + b'\0' for x in strings)
            elif val.startswith('<'):
                cells = re.findall(r'0x[0-9a-f]+|\d+', val.strip('<>'))
                stack[-1]['props'][m.group(1)] = b''.join(struct.pack('>I', int(c, 0)) for c in cells)
            else:
                raise TableError(f'unsupported value for {m.group(1)}')
    raise TableError('unterminated EMC node')


def parse_procfs(path):
    node = {'name': os.path.basename(path), 'props': {}, 'children': {}}
    for entry in sorted(os.listdir(path)):
        full = os.path.join(path, entry)
        if os.path.isdir(full):
            node['children'][entry] = parse_procfs(full)
        else:
            with open(full, 'rb') as fh:
                node['props'][entry] = fh.read()
    return node


def cells(raw, prop, count):
    if len(raw) != 4 * count:
        raise TableError(f'{prop}: {len(raw)} bytes, expected {4 * count}')
    return list(struct.unpack(f'>{count}I', raw))


def pack_table(node):
    props, out, values = node['props'], b'', {}
    for member, prop, kind in LAYOUT:
        if prop not in props:
            raise TableError(f"{node['name']}: missing {prop}")
        raw = props[prop]
        if isinstance(kind, str):
            size = int(kind[3:])
            if not raw.endswith(b'\0') or b'\0' in raw[:-1] or len(raw) > size:
                raise TableError(f"{node['name']}: {prop} is not one string of <= {size - 1} chars")
            out += raw.ljust(size, b'\0')
            values[member] = raw[:-1].decode()
        else:
            vals = cells(raw, prop, kind)
            out += struct.pack(f'<{kind}I', *vals)
            values[member] = vals[0] if kind == 1 else vals
    for member, want in COUNTS.items():
        if values[member] != want:
            raise TableError(f"{node['name']}: {member}={values[member]}, expected {want}")
    if values['revision'] != 7:
        raise TableError(f"{node['name']}: revision {values['revision']} (upstream supports 0x7 only)")
    assert len(out) == STRUCT_SIZE
    return out, values


def convert(emc, ram_code):
    if 'nvidia,use-ram-code' not in emc['props']:
        raise TableError('EMC node lacks nvidia,use-ram-code')
    groups = [c for c in emc['children'].values()
              if 'nvidia,ram-code' in c['props'] and cells(c['props']['nvidia,ram-code'], 'nvidia,ram-code', 1)[0] == ram_code]
    if len(groups) != 1:
        raise TableError(f'{len(groups)} emc-table groups for ram-code {ram_code}')
    result = {}
    for kind, compat in (('nominal', NOMINAL), ('derated', DERATED)):
        tables = [c for c in groups[0]['children'].values() if c['props'].get('compatible') == compat.encode() + b'\0']
        packed = [pack_table(t) for t in tables]
        packed.sort(key=lambda p: p[1]['rate'])
        rates = [p[1]['rate'] for p in packed]
        volts = [p[1]['min_volt'] for p in packed]
        if not packed or len(set(rates)) != len(rates) or volts != sorted(volts):
            raise TableError(f'{kind}: rates {rates} / min volts {volts} not strictly usable')
        result[kind] = packed
    if [p[1]['rate'] for p in result['nominal']] != [p[1]['rate'] for p in result['derated']]:
        raise TableError('nominal and derated rate lists differ')
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument('--dts')
    src.add_argument('--procfs')
    ap.add_argument('--ram-code', type=int, default=0)
    ap.add_argument('--out')
    a = ap.parse_args()
    emc = parse_dts(open(a.dts).read()) if a.dts else parse_procfs(a.procfs)
    result = convert(emc, a.ram_code)
    report = {'struct_size': STRUCT_SIZE, 'ram_code': a.ram_code}
    for kind, packed in result.items():
        blob = b''.join(p[0] for p in packed)
        report[kind] = {'sha256': hashlib.sha256(blob).hexdigest(), 'bytes': len(blob), 'tables': [
            {'rate_khz': v['rate'], 'revision': v['revision'], 'trained': v['trained'],
             'needs_training': v['needs_training'], 'periodic_training': v['periodic_training'],
             'clk_src_emc': hex(v['clk_src_emc']), 'min_volt_mv': v['min_volt'], 'dvfs_ver': v['dvfs_ver'],
             'sha256': hashlib.sha256(b).hexdigest()} for b, v in packed]}
        if a.out:
            with open(f'{a.out}.{kind}.bin', 'wb') as fh:
                fh.write(blob)
    print(json.dumps(report, indent=1))


if __name__ == '__main__':
    try:
        main()
    except TableError as e:
        print(f'error: {e}', file=sys.stderr)
        sys.exit(1)
