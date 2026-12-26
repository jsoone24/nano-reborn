/* SPDX-License-Identifier: MIT
 * jnr-argus-prgname: loader --preload library of the R32.7.6 Argus island, for argus_camera only.
 *
 * jnr-argus-run starts island programs through the private loader (ld-linux-aarch64.so.1 --inhibit-cache --argv0 NAME
 * PROGRAM). --argv0 sets the program's argv[0] and program_invocation_name, but the kernel's /proc/self/cmdline still
 * starts with the loader path. argus_camera calls gtk_init(NULL, NULL); GLib then takes the program name from
 * /proc/self/cmdline, so GTK named the window and its WM_CLASS "ld-linux-aarch64.so.1".
 *
 * Before main() this sets the GLib program name to program_invocation_short_name (the --argv0 name), unless a program
 * name is already set. It links GLib itself, so the loader runs it after GLib's own initialisation. No NVIDIA object,
 * no other effect; JNR_ARGUS_PRGNAME_DEBUG=1 prints the name it set.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <glib.h>
#include <stdio.h>
#include <stdlib.h>

__attribute__((constructor)) static void jnr_argus_prgname(void)
{
    const char *n = program_invocation_short_name;
    if (g_get_prgname() != NULL || n == NULL || n[0] == '\0')
        return;
    g_set_prgname(n);
    if (getenv("JNR_ARGUS_PRGNAME_DEBUG"))
        fprintf(stderr, "jnr-argus-prgname: %s\n", n);
}
