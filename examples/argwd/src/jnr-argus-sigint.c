/* SPDX-License-Identifier: MIT
 * jnr-argus-sigint: loader --preload library of the R32.7.6 Argus island, for nvgstcapture-1.0 only.
 *
 * nvgstcapture-1.0 handles only SIGINT ("User Interrupted.. Terminating the camera pipeline", GST_ARGUS cleanup,
 * "Capture completed"). SIGHUP (terminal window closed, pty hangup) and SIGTERM (session stop, kill) keep the default
 * action, so the process ends without destroying its libargus objects. Seen on the Nano: nvargus-daemon then logs
 * "CameraProvider was not destroyed before client connection terminated". nvgstcapture-1.0 is built from its published
 * source.
 *
 * Before main() this installs one handler for SIGHUP and SIGTERM (unless the inherited disposition is SIG_IGN, which
 * is kept): the first such signal is turned into kill(getpid(), SIGINT), i.e. the application's own SIGINT quit; a
 * second SIGHUP/SIGTERM restores the default disposition and re-raises it (an immediate termination, as without this
 * library). The application can still install its own handlers; nvgstcapture-1.0 does not for these two signals.
 * No NVIDIA object, no other effect. JNR_ARGUS_SIGINT_DEBUG=1 prints one line per converted signal to stderr.
 */
#define _GNU_SOURCE
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static volatile sig_atomic_t jnr_hits;
static volatile sig_atomic_t jnr_debug;

static void jnr_say(const char *s)
{
    size_t n = strlen(s);
    ssize_t r = write(2, s, n);
    (void)r;
}

static void jnr_handler(int sig)
{
    if (jnr_hits++ == 0) {
        if (jnr_debug)
            jnr_say(sig == SIGHUP ? "jnr-argus-sigint: SIGHUP -> SIGINT\n" : "jnr-argus-sigint: SIGTERM -> SIGINT\n");
        kill(getpid(), SIGINT);
        return;
    }
    signal(sig, SIG_DFL);
    raise(sig);
}

__attribute__((constructor)) static void jnr_argus_sigint(void)
{
    static const int sigs[] = { SIGHUP, SIGTERM };
    struct sigaction sa, old;
    unsigned i;

    jnr_debug = getenv("JNR_ARGUS_SIGINT_DEBUG") != NULL;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = jnr_handler;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = SA_RESTART;
    for (i = 0; i < sizeof sigs / sizeof sigs[0]; i++) {
        if (sigaction(sigs[i], NULL, &old) == 0 && old.sa_handler == SIG_IGN)
            continue;
        sigaction(sigs[i], &sa, NULL);
    }
}
