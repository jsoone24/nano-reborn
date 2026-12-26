/* SPDX-License-Identifier: MIT
 * jnr-argus-linebuf: loader --preload library of the R32.7.6 Argus island, for nvargus-daemon only.
 *
 * nvargus-daemon's stdout/stderr are the journal stream socket, not a terminal, so stdio block-buffers its output
 * (setvbuf(3)) and a line reaches the journal only when the buffer is full or the process exits. Running the
 * daemon on a pty would also avoid this, but it keeps a second process in the unit, and a wedged daemon is then harder to
 * stop. This constructor makes stdout line-buffered and stderr unbuffered before main() (libstdc++
 * iostreams are synced with stdio by default, so their output follows the same buffering). No other effect, no NVIDIA
 * object.
 */
#include <stdio.h>

__attribute__((constructor)) static void jnr_linebuf(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stderr, NULL, _IONBF, 0);
}
