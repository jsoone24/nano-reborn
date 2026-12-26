/* SPDX-License-Identifier: MIT
 * prgname_probe (a check on the build PC, not installed): GLib's program name as gtk_init(NULL, NULL) gets it
 * (g_option_context_parse without argv reads /proc/self/cmdline), and the libc invocation name.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <glib.h>
#include <stdio.h>

int main(void)
{
    GOptionContext *c = g_option_context_new(NULL);
    g_option_context_parse(c, NULL, NULL, NULL);
    printf("PRGNAME prgname=%s invocation=%s application=%s\n", g_get_prgname() ? g_get_prgname() : "(null)",
           program_invocation_short_name, g_get_application_name() ? g_get_application_name() : "(null)");
    g_option_context_free(c);
    return 0;
}
