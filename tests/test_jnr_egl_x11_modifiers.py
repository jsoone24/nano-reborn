"""Checks for the X11 EGL modifier selection.

1. jnr_select_modifiers (examples/multimedia_gaps2/jnr_egl_x11_modifiers.h): LINEAR (external_only on
   T210 R36 EGL), INVALID, NVIDIA compressed layouts and modifiers the X server does not list are never
   offered; an empty intersection leaves the choice to the driver.
2. check_present in examples/multimedia_gaps2/c05_egl_x11.sh: a client log shaped like a jnr_xcb
   log (readback PASS, 120 BadAlloc imports) must FAIL; a log with imports and Present completions passes.
The modifier lists are synthetic, not read from the driver or Xwayland.
"""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples", "multimedia_gaps2")

BL = 0x3000000000FE014  # 16Bx2 block-linear h=4 kind 0xfe (what the R36 driver exported on a Jetson Nano)
BL5 = 0x3000000000FE015
BLC = BL | (1 << 23)  # same layout, compression type 1
HARNESS = r"""
#include <stdio.h>
#include "jnr_egl_x11_modifiers.h"
#define CHECK(c) do { if (!(c)) { printf("FAIL line %%d\n", __LINE__); return 1; } } while (0)
int main(void)
{
    uint64_t egl[] = { 0x0ULL, 0x%xULL, 0x%xULL, 0x%xULL, 0x00ffffffffffffffULL };
    unsigned ext[] = { 1, 0, 0, 0, 0 };
    unsigned noext[] = { 0, 0, 0, 0, 0 };
    uint64_t xall[] = { 0x00ffffffffffffffULL, 0x0ULL, 0x%xULL, 0x%xULL, 0x%xULL };
    uint64_t xlin[] = { 0x0ULL };
    uint64_t out[8];
    int n;
    n = jnr_select_modifiers(egl, ext, 5, xall, 5, NULL, 0, out, 8);
    CHECK(n == 2 && out[0] == 0x%xULL && out[1] == 0x%xULL);
    /* LINEAR is dropped even when EGL would not call it external_only */
    n = jnr_select_modifiers(egl, noext, 5, xall, 5, NULL, 0, out, 8);
    CHECK(n == 2 && out[0] != 0);
    /* screen list counts as well as the window list */
    n = jnr_select_modifiers(egl, ext, 5, NULL, 0, xall, 5, out, 8);
    CHECK(n == 2);
    /* X server lists only LINEAR: nothing in common -> driver choice */
    n = jnr_select_modifiers(egl, ext, 5, xlin, 1, NULL, 0, out, 8);
    CHECK(n == 0);
    /* capacity respected */
    n = jnr_select_modifiers(egl, ext, 5, xall, 5, NULL, 0, out, 1);
    CHECK(n == 1 && out[0] == 0x%xULL);
    CHECK(jnr_mod_nv_compressed(0x%xULL) && !jnr_mod_nv_compressed(0x%xULL) && !jnr_mod_nv_compressed(0));
    printf("OK\n");
    return 0;
}
""" % (BL, BL5, BLC, BL, BL5, BLC, BL, BL5, BL, BLC, BL)

REV3_XCB = """C05 egl_vendor=NVIDIA
jnr-egl-x11: pixmap 0xa00005 320x240 (window 320) fourcc XR24 modifier 0x0 stride 1280 offset 0 depth 24 DRI3 1.2: X error (error 11 major 146 minor 7)
jnr-egl-x11: error 0x300b: DRI3 pixmap import failed
C05 readback_first=0,255,0,255 readback_nonzero_frames=120/120
C05 swaps=120 seconds=0.512 fps=234.5
C05 result=PASS fail_mask=0x0
rc=0
"""
GOOD = """C05 egl_vendor=NVIDIA
jnr-egl-x11: pixmap 0xa00005 320x240 fourcc XR24 modifier 0x3000000000fe014 stride 1280 offset 0 depth 24 DRI3 1.2: ok (error 0 major 0 minor 0)
jnr-egl-x11: first PresentCompleteNotify serial 1 mode 0
C05 swaps=120 seconds=2.001 fps=60.0
jnr-egl-x11: stats destroy window 0xa00002 320x240 modifiers=auto imports_ok=2 imports_failed=0 presented=119 completed=118 idle=117
rc=0
"""
NO_COMPLETE = GOOD.replace("completed=118", "completed=0")
FEW = GOOD.replace("presented=119", "presented=40").replace("completed=118", "completed=40")


def check_present(log, minp):
    with open(os.path.join(EX, "c05_egl_x11.sh")) as fh:
        script = fh.read()
    field = script[script.index("field() {"):].split("\n", 1)[0]
    body = script[script.index("STATS_RE="):script.index("s_builtin_x11() {")]
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "t.client"), "w") as f:
            f.write(log)
        sh = "%s\n%s\nRUN=%s L=t\nif check_present %d; then echo PASS $PRESENT; else echo FAIL $REASON; fi\n" % (
            field, body, d, minp)
        return subprocess.run(["sh", "-c", sh], capture_output=True, text=True).stdout.strip()


class JnrEglX11Rev4Test(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gcc"), "host gcc missing")
    def test_select_modifiers(self):
        with tempfile.TemporaryDirectory() as d:
            src, exe = os.path.join(d, "h.c"), os.path.join(d, "h")
            with open(src, "w") as f:
                f.write(HARNESS)
            subprocess.run(["gcc", "-std=gnu99", "-Wall", "-Wextra", "-Werror", "-I", EX, "-o", exe, src], check=True)
            out = subprocess.run([exe], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(out.stdout.strip(), "OK")

    def test_rev3_readback_pass_is_now_fail(self):
        r = check_present(REV3_XCB, 100)
        self.assertTrue(r.startswith("FAIL dri3_import_failed_x_errors_1_failed_1"), r)

    def test_present_evidence_passes(self):
        r = check_present(GOOD, 100)
        self.assertEqual(r, "PASS presented_119_completed_118_modifier_0x3000000000fe014_auto")

    def test_missing_completions_or_frames_fail(self):
        self.assertTrue(check_present(NO_COMPLETE, 100).startswith("FAIL present_complete_0_of_119"))
        self.assertTrue(check_present(FEW, 100).startswith("FAIL presented_40"))
        self.assertEqual(check_present(GOOD.replace("jnr-egl-x11: stats", "x"), 1), "FAIL no_jnr_present_stats_line")


FAKE_ES2 = r"""
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
int main(void)
{
    printf("300 frames in 5.0 seconds = 60.000 FPS\n"); /* stdio, as eglut does */
    if (getenv("FAKE_EXIT"))
        return atoi(getenv("FAKE_EXIT"));
    for (;;)
        pause();
}
"""


def es2run(env_extra, secs="1"):
    with open(os.path.join(EX, "c05_egl_x11.sh")) as fh:
        script = fh.read()
    a = script.index("ES2RUN='")
    body = script[a + len("ES2RUN='"):script.index("'\n", a)]
    with tempfile.TemporaryDirectory() as d:
        src, exe = os.path.join(d, "f.c"), os.path.join(d, "es2gears_x11")
        with open(src, "w") as f:
            f.write(FAKE_ES2)
        subprocess.run(["gcc", "-o", exe, src], check=True)
        env = dict(os.environ, PATH=d + ":" + os.environ.get("PATH", "/usr/bin:/bin"), **env_extra)
        log = os.path.join(d, "log")
        with open(log, "w") as f:  # a file, not a tty: stdio is fully buffered without stdbuf
            rc = subprocess.run(["sh", "-c", body, secs], stdout=f, stderr=subprocess.STDOUT, env=env).returncode
        return rc, open(log).read()


@unittest.skipUnless(shutil.which("gcc") and shutil.which("stdbuf") and shutil.which("timeout"), "host tools missing")
class Es2gearsBoundedRunTest(unittest.TestCase):
    def test_bound_reached_is_exit0_and_fps_flushed(self):
        rc, out = es2run({})
        self.assertEqual(rc, 0, out)
        self.assertIn("60.000 FPS", out)
        self.assertIn("es2gears_bounded_run rc=124 bound=1s", out)

    def test_early_exit_status_is_kept(self):
        rc, out = es2run({"FAKE_EXIT": "1"})
        self.assertEqual(rc, 1, out)
        self.assertIn("es2gears_bounded_run rc=1 ", out)


if __name__ == "__main__":
    unittest.main()
