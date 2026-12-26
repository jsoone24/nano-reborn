"""Tests for the display underflow fix. They run on the build computer.

The module source is taken from the kernel patch that adds it (bsp-7.2/0199).

1. The PTSA arithmetic in jnr_t210_ptsa_calc.h, compiled for the
   host, equals an independent Python transcription of R32.7.6 tegra21x_la.c / la_priv.h (with the
   R32 32-bit products) over the whole range of real head bandwidths.
2. Every MC register offset the module uses equals the R32.7.6 mc-regs-t21x.h definition.
3. Worked values for 1080p60, 1080p120 and 4K60 hold.
4. The module writes only PTSA registers of DIS/DISB/VE/RING1, plus (with stock_init) the R32
   t21x_init_ptsa()/program_ptsa() values of the other clients; never the MPCORER/FTOP rates, the
   grant decrement, TIMING_CONTROL or any latency allowance.
5. Numbers of a model of the hold time between EMC rate switches.
"""
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tests'))
import kernel_series  # noqa: E402

TMP = tempfile.TemporaryDirectory()
MOD = Path(TMP.name)
for name in ('jnr_t210_disp_ptsa.c', 'jnr_t210_ptsa_calc.h'):
    (MOD / name).write_text(kernel_series.created('drivers/memory/tegra/' + name))
R32 = ROOT / 'third_party/sources/nvidia-kernel-r32.7.6/kernel/nvidia'
REGS_H = R32 / 'include/linux/platform/tegra/mc-regs-t21x.h'

M32 = 0xffffffff


def r32_fraction2dda(fraction_fpa, div, mask=0xfff):
    """la_priv.h __fraction2dda_fp (unsigned int)."""
    dda = 0
    fraction_fpa = (fraction_fpa // div) & M32
    for _ in range(12):
        fraction_fpa = (fraction_fpa * 2) & M32
        r = fraction_fpa // 10000
        dda = ((dda << 1) | r) & M32
        fraction_fpa = (fraction_fpa - r * 10000) & M32
    if fraction_fpa > 0 and dda != mask:
        dda += 1
    return min(dda, 0xfff)


def r32_iso_rate(bw_mbps):
    """t21x_calc_disp_and_camera_ptsa: dis_ptsa_rate for total_dcN_bw = bw_mbps (LPDDR4)."""
    total_fp = (bw_mbps * 1100) & M32                  # * DDA_BW_MARGIN_FP
    low_freq_bw_fp = 400 * 1000                         # la_real_to_fp(low_freq_bw)
    frac_fp = ((176 * total_fp) & M32) // low_freq_bw_fp // 10   # LA_FPA_TO_FP(lo_gd_fpa * .. / ..)
    return r32_fraction2dda((frac_fp * 10) & M32, 4) & 0xfff


def r32_ptsa(dc0, dc1, vi, mpcorer, ftop):
    dis, disb = r32_iso_rate(dc0), r32_iso_rate(dc1)
    if vi:
        ve, vemin, vemax = r32_iso_rate(vi), 0x3b, 31
    else:
        ve, vemin, vemax = r32_fraction2dda(10 * 10, 4) & 0xfff, 0x3e, 0
    ring1 = ((dis + disb + ve) // 2 + mpcorer + ftop) & M32   # R32 adds the raw register words
    ring1 = ring1 or 1
    return [0x3b, 31, dis, 0x3b, 31, disb, vemin, vemax, ve, 0x3b, 31, ring1 & 0xfff]  # 12-bit field


HARNESS = r'''
#include <stdio.h>
#include <stdlib.h>
#include "jnr_t210_ptsa_calc.h"
int main(int argc, char **argv)
{
	struct jnr_ptsa_regs p;
	unsigned a, b, v, m, f;
	while (scanf("%u %u %u %u %u", &a, &b, &v, &m, &f) == 5) {
		jnr_t21x_calc_ptsa(&p, a, b, v, 1100, m, f);
		printf("%u %u %u %u %u %u %u %u %u %u %u %u\n", p.dis_min, p.dis_max, p.dis_rate,
		       p.disb_min, p.disb_max, p.disb_rate, p.ve_min, p.ve_max, p.ve_rate,
		       p.ring1_min, p.ring1_max, p.ring1_rate);
	}
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'no host C compiler')
class CalcMatchesR32(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        src = os.path.join(cls.tmp, 't.c')
        Path(src).write_text(HARNESS)
        cls.exe = os.path.join(cls.tmp, 't')
        subprocess.run(['cc', '-O1', '-Wall', '-Werror', '-I', str(MOD), src, '-o', cls.exe], check=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def run_c(self, rows):
        inp = ''.join('%d %d %d %d %d\n' % r for r in rows)
        out = subprocess.run([self.exe], input=inp, capture_output=True, text=True, check=True).stdout
        return [list(map(int, l.split())) for l in out.splitlines()]

    def test_sweep(self):
        rows = []
        for bw in list(range(0, 3000)) + list(range(3000, 12000, 7)):
            rows.append((bw, (bw * 7) % 2400, (bw * 3) % 900, 0x11 + bw % 200, bw % 5))
        # the Nano 204 / 1600 MHz table la_scale words (porg p3448 emc-a00): MPCORER, FTOP
        rows += [(bw, 0, 0, m, 0x0080001a) for bw in (0, 595, 1189, 2377) for m in (0x1b, 0xd0)]
        got = self.run_c(rows)
        self.assertEqual(len(got), len(rows))
        for r, g in zip(rows, got):
            self.assertEqual(g, r32_ptsa(*r), r)

    def test_worked_values(self):
        # 1080p60 (594 MB/s peak), 1080p120 (1188), 4K60 (2376): +1 MB/s rounding as R32
        got = self.run_c([(595, 0, 0, 0, 0), (1189, 0, 0, 0, 0), (2377, 0, 0, 0, 0), (0, 0, 0, 0, 0)])
        self.assertEqual([g[2] for g in got], [29, 59, 118, 0])
        self.assertEqual(got[3][11], 5)      # display off: RING1 = VE non-ISO rate 11 / 2
        self.assertEqual(got[1][11], (59 + 0 + 11) // 2)
        # 1080p120 at the 204 MHz table (MPCORER 0x1b, FTOP 0x0080001a): RING1 35 + 27 + 26
        self.assertEqual(self.run_c([(1189, 0, 0, 0x1b, 0x0080001a)])[0][11], 35 + 0x1b + 0x1a)


class RegisterOffsets(unittest.TestCase):
    @unittest.skipUnless(REGS_H.exists(), 'R32.7.6 sources not present')
    def test_offsets_match_r32(self):
        r32 = dict(re.findall(r'#define\s+(MC_\w+)\s+(0x[0-9a-fA-F]+)', REGS_H.read_text()))
        src = (MOD / 'jnr_t210_disp_ptsa.c').read_text()
        ours = dict(re.findall(r'#define\s+(MC_\w+)\s+(0x[0-9a-fA-F]+)', src))
        self.assertGreaterEqual(len(ours), 30)
        for name, off in ours.items():
            r32name = name.replace('MC_SCALED_LA_', 'MC_SCALED_LATENCY_ALLOWANCE_')
            self.assertIn(r32name, r32, name)
            self.assertEqual(int(off, 16), int(r32[r32name], 16), name)

    def test_writes_only_ptsa(self):
        src = (MOD / 'jnr_t210_disp_ptsa.c').read_text()
        block = re.search(r'static const u32 ptsa_offs\[\] = \{(.*?)\};', src, re.S).group(1)
        names = re.findall(r'MC_\w+', block)
        self.assertEqual(len(names), 12)
        for n in names:
            self.assertRegex(n, r'^MC_(DIS|DISB|VE|RING1)_PTSA_(MIN|MAX|RATE)$')
        # wr() is only called on ptsa_offs / stock_regs entries (or their saved copies)
        calls = re.findall(r'\bwr\(([^;]*)\);', src)
        self.assertEqual(len(calls), 5)          # wr() itself + 4 call sites
        for call in calls:
            if 'val' in call:
                continue
            self.assertRegex(call, r'(ptsa_offs|stock_regs)\[i\]')
        self.assertNotRegex(src, r'\bwritel(_relaxed)?\((?!val, st\.mc->regs \+ off)')


def parse_stock_regs(src):
    """Expand the stock_regs[] MM()/RT() table of the module into {offset: value}."""
    defs = {k: int(v, 16) for k, v in re.findall(r'#define\s+(MC_\w+)\s+(0x[0-9a-fA-F]+)', src)}
    block = re.search(r'\} stock_regs\[\] = \{(.*?)\n\};', src, re.S).group(1)
    block = re.sub(r'#define.*?(?<!\\)\n', '', re.sub(r'\\\n', ' ', block))
    out = {}
    for c, mn, mx in re.findall(r'MM\((\w+),\s*(-?\d+),\s*(-?\d+)\)', block):
        out[defs['MC_%s_PTSA_MIN' % c]] = int(mn) & 0x3f
        out[defs['MC_%s_PTSA_MAX' % c]] = int(mx) & 0x3f
    for c, r in re.findall(r'RT\((\w+),\s*(\d+)\)', block):
        out[defs['MC_%s_PTSA_RATE' % c]] = int(r)
    for name, val in re.findall(r'\{ (MC_\w+), (\d+), 0xffffffff \}', block):
        out[defs[name]] = int(val)
    return out


class StockInit(unittest.TestCase):
    LA = R32 / 'drivers/platform/tegra/mc/tegra21x_la.c'

    @unittest.skipUnless(REGS_H.exists(), 'R32.7.6 sources not present')
    def test_values_equal_r32_init(self):
        la = self.LA.read_text()
        regs = dict(re.findall(r'#define\s+(MC_\w+)\s+(0x[0-9a-fA-F]+)', REGS_H.read_text()))
        init = re.search(r'static void t21x_init_ptsa\(void\)(.*?)\n}', la, re.S).group(1)
        init = re.sub(r'if \(is_t210b01_soc\(\)\)\s*MC_SET_INIT_PTSA\(p, ve2,[^;]*;\s*else', '', init)
        minmax = {c: (int(a) & 0x3f, int(b) & 0x3f)
                  for c, a, b in re.findall(r'MC_SET_INIT_PTSA\(p, (\w+),\s*(-?\d+), (-?\d+)\)', init)}
        self.assertEqual(minmax['ve2'], (0x3b, 31))     # T210 (Nano), not T210B01
        prog = re.search(r'static void program_ptsa\(void\)(.*?)\n}', la, re.S).group(1)
        written = re.findall(r'WRITE_PTSA_MIN_MAX(_RATE)?\(p, (\w+), (\w+)\)', prog)
        ours = set(('dis', 'disb', 've', 'ring1'))       # computed by jnr_t21x_calc_ptsa()
        want = {int(regs['MC_DIS_EXTRA_SNAP_LEVELS'], 16): 0}
        rates = {'ve2': 0, 'ring2': 12, 'smmu': 0, 'isp': 0}
        for has_rate, c, reg in written:
            if c in ours:
                continue
            want[int(regs['MC_%s_PTSA_MIN' % reg], 16)] = minmax[c][0]
            want[int(regs['MC_%s_PTSA_MAX' % reg], 16)] = minmax[c][1]
            if has_rate and c != 'mpcorer':              # MPCORER rate stays with the EMC table
                want[int(regs['MC_%s_PTSA_RATE' % reg], 16)] = rates[c]
        self.assertIn('p->ring2_ptsa_rate = (unsigned int)(12)', la)
        src = (MOD / 'jnr_t210_disp_ptsa.c').read_text()
        self.assertEqual(parse_stock_regs(src), want)

    def test_never_owned_by_emc_or_la(self):
        src = (MOD / 'jnr_t210_disp_ptsa.c').read_text()
        written = set(parse_stock_regs(src))
        block = re.search(r'static const u32 ptsa_offs\[\] = \{(.*?)\};', src, re.S).group(1)
        defs = {k: int(v, 16) for k, v in re.findall(r'#define\s+(MC_\w+)\s+(0x[0-9a-fA-F]+)', src)}
        written |= {defs[n] for n in re.findall(r'MC_\w+', block)}
        forbidden = {0x44c, 0x50c, 0x960, 0xfc, 0x90, 0xd8, 0xe0}  # MPCORER/FTOP rate, GRANT_DEC, ...
        forbidden |= {v for k, v in defs.items() if 'LATENCY_ALLOWANCE' in k or 'SCALED_LA' in k}
        self.assertFalse(written & forbidden)
        self.assertEqual(len(written), 12 + 45)

    def test_defaults_match_v1(self):
        src = (MOD / 'jnr_t210_disp_ptsa.c').read_text()
        for decl in ('static bool enable = true;', 'static unsigned int poll_ms = 100;',
                     'static unsigned int ring1_mode;', 'static bool stock_init;',
                     'static unsigned int hold_iso_mbps;', 'static unsigned int margin_fp = 1100;'):
            self.assertIn(decl, src)
        # the QoS request is released on unload and only ever sits on the ACTMON device
        self.assertIn('dev_pm_qos_remove_request(&st.qos);', src)
        self.assertIn('"nvidia,tegra210-actmon"', src)


def hold_model(lam, hold_s):
    """Raise requests as a Poisson process (rate lam/s); after each one EMC stays high for hold_s.
    Returns (fraction of time high, switches per second). A model, not a measurement."""
    high = (math.exp(lam * hold_s) - 1) / lam
    low = 1 / lam
    return high / (high + low), 2 / (high + low)


# Measured on a Nano at 1080p120 without other load: devfreq trans_stat, after minus before: transitions from 204 MHz
# to 800 / 1600 MHz and the time (ms) at 204 / 800 / 1600 MHz.
D3_UP_FROM_204 = (645 - 519) + (11755 - 8627)
D3_TIME_MS = (2280284 - 1690604, 75784 - 67024, 374420 - 311856)


def hold_model(lam, hold_s):
    """Raise requests as a Poisson process (rate lam/s); after each one EMC stays above 204 MHz for
    hold_s (emc_down_hold_ms). Returns (fraction of time above 204, switches per second).
    A model, not a measurement: it ignores the unheld dwell ACTMON adds by itself."""
    high = (math.exp(lam * hold_s) - 1) / lam
    low = 1 / lam
    return high / (high + low), 2 / (high + low)


class HoldModel(unittest.TestCase):
    def test_measured_d3(self):
        t204, t800, t1600 = D3_TIME_MS
        self.assertEqual(D3_UP_FROM_204, 3254)
        self.assertAlmostEqual(t204 / D3_UP_FROM_204, 181.2, places=1)            # mean dwell at 204, ms
        self.assertAlmostEqual((t800 + t1600) / D3_UP_FROM_204, 21.9, places=1)   # mean dwell above
        self.assertAlmostEqual(1000 / (t204 / D3_UP_FROM_204), 5.52, places=2)    # raise hazard at 204

    def test_quoted_numbers(self):
        for lam, h, frac, sw in ((5.52, 0.10, 0.42, 6.36), (5.52, 0.25, 0.75, 2.78),
                                 (5.52, 0.50, 0.94, 0.70), (0.84, 0.10, 0.08, 1.55),
                                 (0.84, 0.25, 0.19, 1.36), (0.84, 0.50, 0.34, 1.10)):
            f, s = hold_model(lam, h)
            self.assertAlmostEqual(f, frac, delta=0.006, msg=(lam, h))
            self.assertAlmostEqual(s, sw, delta=0.006, msg=(lam, h))


if __name__ == '__main__':
    unittest.main()
