"""Check of the jnr-egl-x11 native window resolution (examples/multimedia_gaps2/jnr_egl_x11_window.h).

Compiles a native harness with the gcc of the build computer: a by-value XID, a pointer to an Xlib Window, a pointer to an
xcb_window_t, NULL/low values and unknown handles must resolve or be rejected without dereferencing a non-pointer.
The X server validity check is a stub here.
"""
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HDR_DIR = os.path.join(ROOT, "examples", "multimedia_gaps2")

HARNESS = r"""
#include <stdio.h>
#include <stdlib.h>
#include "jnr_egl_x11_window.h"
static int valid(void *ctx, uint32_t xid) { (void)ctx; return xid == 0x2400002u || xid == 0x2600005u; }
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d\n", __LINE__); return 1; } } while (0)
int main(void)
{
    uint32_t w = 0; const char *how = "";
    unsigned long xlib_win = 0x2400002ul;
    uint32_t xcb_win = 0x2600005u;
    unsigned long stale = 0x2400009ul;
    unsigned long *heap = malloc(sizeof(*heap));
    *heap = 0x2400002ul;
    /* legacy by-value XID, on either hook: never dereferenced (0x2400002 is not mapped memory) */
    CHECK(jnr_resolve_window(0x2400002u, 1, valid, NULL, &w, &how) && w == 0x2400002u && how[0] == 'x');
    CHECK(jnr_resolve_window(0x2600005u, 0, valid, NULL, &w, &how) && w == 0x2600005u && how[0] == 'x');
    /* platform pointer encodings */
    CHECK(jnr_resolve_window((uintptr_t)&xlib_win, 1, valid, NULL, &w, &how) && w == 0x2400002u && how[0] == 'p');
    CHECK(jnr_resolve_window((uintptr_t)&xcb_win, 0, valid, NULL, &w, &how) && w == 0x2600005u && how[0] == 'p');
    CHECK(jnr_resolve_window((uintptr_t)heap, 1, valid, NULL, &w, &how) && w == 0x2400002u);
    /* rejected without dereference: zero, below mmap_min_addr, unknown XID below the pointer floor */
    CHECK(!jnr_resolve_window(0, 1, valid, NULL, &w, &how));
    CHECK(!jnr_resolve_window(0x1234u, 1, valid, NULL, &w, &how));
    CHECK(!jnr_resolve_window(0xfffu, 0, valid, NULL, &w, &how));
    /* pointer to a handle that names no window */
    CHECK(!jnr_resolve_window((uintptr_t)&stale, 1, valid, NULL, &w, &how));
    free(heap);
    printf("OK\n");
    return 0;
}
"""


@unittest.skipUnless(shutil.which("gcc"), "host gcc missing")
class JnrEglX11WindowTest(unittest.TestCase):
    def test_resolver(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "h.c")
            exe = os.path.join(d, "h")
            with open(src, "w") as f:
                f.write(HARNESS)
            subprocess.run(["gcc", "-std=gnu99", "-Wall", "-Wextra", "-Werror", "-I", HDR_DIR, "-o", exe, src],
                           check=True)
            out = subprocess.run([exe], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
            self.assertEqual(out.stdout.strip(), "OK")


if __name__ == "__main__":
    unittest.main()
