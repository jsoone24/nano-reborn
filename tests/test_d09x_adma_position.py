"""Checks of the ADMA playback position (kernel/patches/bsp-7.2/0155): a model of the lap rule of patch 0155 on the
measured unclocked/clocked timelines, and the patch applies to the unmodified Linux 7.2.8 source.
No Nano is needed."""
import subprocess, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'kernel/patches/bsp-7.2/0155-dmaengine-tegra210-adma-report-cyclic-lap-as-xrun.patch'


def primary():
    if (ROOT / 'third_party/sources').is_dir():
        return ROOT
    r = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', '--git-common-dir'], capture_output=True, text=True)
    return (ROOT / r.stdout.strip()).resolve().parent if r.returncode == 0 else ROOT


LINUX = primary() / 'third_party/sources/upstream/linux-7.2.8'


class PatchTest(unittest.TestCase):
    def test_patch_applies(self):
        if not (LINUX / 'drivers/dma/tegra210-adma.c').is_file():
            self.skipTest('Linux 7.2.8 source not present')
        r = subprocess.run(['patch', '--dry-run', '--batch', '--fuzz=0', '-p1', '-d', str(LINUX), '-i', str(PATCH)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


MASK = 0xffff


class LapModel:
    """Python mirror of 0155 tegra_adma_get_residue()/tx_status() and of the period-granular ALSA hw_ptr."""

    def __init__(self, periods, period_frames):
        self.n, self.pf = periods, period_frames
        self.pos = self.count = 0
        self.lapped = False
        self.alsa_hw = 0  # frames, what snd_pcm_update_hw_ptr0 would hold without 0155 (no heuristic)

    def query(self, hw_count):
        pos = hw_count & MASK
        step = (pos - self.pos) & MASK  # same expression as the patch
        self.count += step
        self.pos = pos
        if step >= self.n:
            self.lapped = True
        ring = self.n * self.pf
        new = (self.count % self.n) * self.pf
        old = self.alsa_hw % ring
        self.alsa_hw += (new - old) % ring
        return 'DMA_ERROR' if self.lapped else 'DMA_IN_PROGRESS'


def timeline(rate_frames_per_ms, period_frames, query_ms):
    return [int(t * rate_frames_per_ms) // period_frames for t in query_ms]


class LapRuleTest(unittest.TestCase):
    def test_unclocked_gap_loses_lap_and_is_reported(self):
        # about 2550 frames/ms, 1024-frame periods, 8192-frame ring; updates every 0.4 ms, one 5.46 ms gap
        q = [0.4 * k for k in range(1, 30)] + [11.6 + 5.46] + [17.06 + 0.4 * k for k in range(1, 30)]
        m = LapModel(8, 1024)
        st = [m.query(c) for c in timeline(2550, 1024, q)]
        true_frames = timeline(2550, 1024, q)[-1] * 1024
        self.assertEqual(true_frames - m.alsa_hw, 8192)  # unpatched ALSA view: exactly one lap short, silently
        self.assertIn('DMA_ERROR', st)
        self.assertEqual(st.index('DMA_ERROR'), 29)  # reported at the query that ends the gap

    def test_clocked_same_gap_no_report(self):
        q = [0.4 * k for k in range(1, 30)] + [11.6 + 5.46] + [17.06 + 21.3 * k for k in range(1, 30)]
        m = LapModel(8, 1024)
        st = [m.query(c) for c in timeline(48, 1024, q)]
        self.assertNotIn('DMA_ERROR', st)
        self.assertEqual(timeline(48, 1024, q)[-1] * 1024, m.alsa_hw)

    def test_asymmetric_capture_start_lap(self):
        # 4096-frame capture ring (4 periods); first query after more than one ring at the unclocked rate
        m = LapModel(4, 1024)
        self.assertEqual(m.query(timeline(2550, 1024, [1.9])[0]), 'DMA_ERROR')

    def test_count_wrap_is_not_a_lap(self):
        m = LapModel(8, 1024)
        m.pos, m.count = 0xfffe, 0xfffe
        self.assertEqual(m.query(0x10003), 'DMA_IN_PROGRESS')
        self.assertEqual(m.count, 0xfffe + 5)

    def test_restart_resets_baseline(self):
        # after a lap the stream restarts: tegra_adma_start() zeroes the state and the hardware count restarts at 0
        m = LapModel(8, 1024)
        self.assertEqual(m.query(9), 'DMA_ERROR')
        m = LapModel(8, 1024)  # new descriptor
        self.assertEqual([m.query(c) for c in (0, 1, 3, 7, 14)], ['DMA_IN_PROGRESS'] * 5)

    def test_patch_shape(self):
        s = PATCH.read_text()
        self.assertIn('+	step = (pos - tdc->tx_buf_pos) & ADMA_CH_XFER_STATUS_COUNT_MASK;', s)
        self.assertIn('+	if (step >= desc->num_periods) {', s)
        self.assertIn('+		if (tdc->tx_lapped)\n+			ret = DMA_ERROR;', s)
        self.assertIn('+	if (status == DMA_ERROR)\n+		return SNDRV_PCM_POS_XRUN;', s)
        self.assertIn('+	tdc->tx_lapped = false;', s)
        for name in ('cyclic_laps', 'cyclic_max_step', 'start_count_nonzero'):
            self.assertIn('+module_param_cb(%s, &tegra_adma_counter_ops,' % name, s)
        self.assertNotIn(', 0644)', s)


if __name__ == '__main__':
    unittest.main()
