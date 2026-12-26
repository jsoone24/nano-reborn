/* SPDX-License-Identifier: MIT
 * jnr-argus-crash: loader --preload library of the R32.7.6 Argus island, for nvargus-daemon only.
 *
 * Why: systemd restarts the unit only when the dead process is gone, and the clients wait until then. A crash of
 * nvargus-daemon on the Nano was logged as "code=dumped" and restarted only after the core dump had been taken. The
 * default action of a fault signal hands the process to the system's core dump handler, and the kernel can wait for that
 * handler before the process is gone (core(5)). This library ends the process at once instead, so systemd can restart
 * the unit.
 *
 * What: the constructor installs one async-signal-safe handler for SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT and
 * SIGTRAP. The handler writes one line to stderr (the unit journal):
 *
 *   JNR_ARGUS_CRASH v=2 sig=SEGV signo=11 code=1 pid=P policy=fast
 *
 * and the same line to JNR_ARGUS_CRASH_DIR (default /var/lib/jnr-argus-watchdog/crash, crash-<epoch>-<pid>.rec, 0600;
 * the constructor keeps the newest 19, so there are at most 20 after a crash). It records no address, register, stack
 * or library. Then, by JNR_ARGUS_CRASH:
 *   fast (default)  non-dumpable, SIGKILL to the own process: no core dump, systemd restarts the unit
 *   core            close all file descriptors from 3 up (the clients get EOF at once), then the default action
 *   off             no handler
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

enum { P_OFF, P_FAST, P_CORE };
static int policy = P_FAST;
static const int sigs[] = { SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT, SIGTRAP };
#define NSIGS ((int)(sizeof sigs / sizeof sigs[0]))
static struct sigaction prev[NSIGS];
static char dir[256] = "/var/lib/jnr-argus-watchdog/crash";
static long test_delay_ms;
static volatile int entered;
static char altstack[65536];

/* ---- async-signal-safe helpers (raw syscalls, static buffers) */
static void s_write(int fd, const char *b, size_t n)
{
    while (n) {
        ssize_t r = write(fd, b, n);
        if (r < 0 && errno == EINTR)
            continue;
        if (r <= 0)
            return;
        b += r;
        n -= (size_t)r;
    }
}

struct buf {
    char *p;
    size_t n, cap;
};

static void b_str(struct buf *b, const char *s)
{
    while (*s && b->n + 1 < b->cap)
        b->p[b->n++] = *s++;
}

static void b_dec(struct buf *b, long v)
{
    char t[24];
    int k = 0;
    unsigned long u = v < 0 ? (unsigned long)-v : (unsigned long)v;
    if (v < 0)
        b_str(b, "-");
    do {
        t[k++] = (char)('0' + u % 10);
        u /= 10;
    } while (u);
    while (k && b->n + 1 < b->cap)
        b->p[b->n++] = t[--k];
}

static void b_dec10(struct buf *b, unsigned long u)
{
    char t[10];
    for (int k = 9; k >= 0; k--) {
        t[k] = (char)('0' + u % 10);
        u /= 10;
    }
    for (int k = 0; k < 10 && b->n + 1 < b->cap; k++)
        b->p[b->n++] = t[k];
}

static const char *signame(int s)
{
    switch (s) {
    case SIGSEGV: return "SEGV";
    case SIGBUS: return "BUS";
    case SIGILL: return "ILL";
    case SIGFPE: return "FPE";
    case SIGABRT: return "ABRT";
    case SIGTRAP: return "TRAP";
    default: return "OTHER";
    }
}

static char line[256], rec[384];

static void handler(int sig, siginfo_t *si, void *uc)
{
    (void)uc;
    int saved = errno;
    pid_t pid = (pid_t)syscall(SYS_getpid), me = (pid_t)syscall(SYS_gettid);
    if (__atomic_exchange_n(&entered, 1, __ATOMIC_SEQ_CST)) {
        /* a second fault while the first one is handled: let the first finish, then the default action */
        struct timespec ts = { 2, 0 };
        while (nanosleep(&ts, &ts) && errno == EINTR)
            ;
        signal(sig, SIG_DFL);
        if (si->si_code <= 0)
            syscall(SYS_tgkill, pid, me, sig);
        errno = saved;
        return;
    }
    struct buf b = { line, 0, sizeof line };
    b_str(&b, "JNR_ARGUS_CRASH v=2 sig=");
    b_str(&b, signame(sig));
    b_str(&b, " signo=");
    b_dec(&b, sig);
    b_str(&b, " code=");
    b_dec(&b, si->si_code);
    b_str(&b, " pid=");
    b_dec(&b, pid);
    b_str(&b, " policy=");
    b_str(&b, policy == P_CORE ? "core" : "fast");
    b_str(&b, "\n");
    s_write(2, line, b.n);

    struct timespec now;
    clock_gettime(CLOCK_REALTIME, &now);
    struct buf p = { rec, 0, sizeof rec };
    b_str(&p, dir);
    b_str(&p, "/crash-");
    b_dec10(&p, (unsigned long)now.tv_sec);
    b_str(&p, "-");
    b_dec(&p, pid);
    b_str(&p, ".rec");
    p.p[p.n] = 0;
    int fd = open(rec, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
    if (fd >= 0) {
        s_write(fd, line, b.n);
        close(fd);
    }

    if (policy == P_FAST) {
        prctl(PR_SET_DUMPABLE, 0, 0, 0, 0);
        syscall(SYS_kill, pid, SIGKILL);
        _exit(128 + sig);
    }
    /* P_CORE: release the clients first, then the core goes through the system's core handler */
#ifdef SYS_close_range
    if (syscall(SYS_close_range, 3U, ~0U, 0U) != 0)
#endif
        for (int f = 3; f < 65536; f++)
            close(f);
    if (test_delay_ms > 0) {
        struct timespec ts = { test_delay_ms / 1000, (test_delay_ms % 1000) * 1000000 };
        while (nanosleep(&ts, &ts) && errno == EINTR)
            ;
    }
    struct sigaction dfl;
    memset(&dfl, 0, sizeof dfl);
    dfl.sa_handler = SIG_DFL;
    sigemptyset(&dfl.sa_mask);
    sigaction(sig, &dfl, NULL);
    if (si->si_code <= 0)                       /* SI_USER / SI_TKILL / SI_QUEUE: returning would not re-fault */
        syscall(SYS_tgkill, pid, me, sig);
    errno = saved;
}

static int cmpstr(const void *a, const void *b)
{
    return strcmp(*(char *const *)a, *(char *const *)b);
}

static void prune(void)
{
    DIR *d = opendir(dir);
    if (!d)
        return;
    static char nm[256][64];
    char *v[256];
    int n = 0;
    struct dirent *e;
    while ((e = readdir(d)) && n < 256) {
        size_t l = strlen(e->d_name);
        if (strncmp(e->d_name, "crash-", 6) == 0 && l > 10 && l < 64 && strcmp(e->d_name + l - 4, ".rec") == 0) {
            memcpy(nm[n], e->d_name, l + 1);
            v[n] = nm[n];
            n++;
        }
    }
    closedir(d);
    qsort(v, (size_t)n, sizeof v[0], cmpstr);
    for (int i = 0; i + 19 < n; i++) {
        char p[384];
        snprintf(p, sizeof p, "%s/%s", dir, v[i]);
        unlink(p);
    }
}

__attribute__((constructor)) static void jnr_crash_init(void)
{
    const char *m = getenv("JNR_ARGUS_CRASH");
    if (!m || !*m || strcmp(m, "fast") == 0)
        policy = P_FAST;
    else if (strcmp(m, "core") == 0)
        policy = P_CORE;
    else if (strcmp(m, "off") == 0 || strcmp(m, "0") == 0)
        policy = P_OFF;
    else
        policy = P_FAST;
    const char *d = getenv("JNR_ARGUS_CRASH_DIR");
    if (d && *d && strlen(d) < sizeof dir - 40)
        snprintf(dir, sizeof dir, "%s", d);
    const char *t = getenv("JNR_ARGUS_CRASH_TEST_DELAY_MS");
    test_delay_ms = t ? strtol(t, NULL, 10) : 0;
    if (test_delay_ms < 0 || test_delay_ms > 60000)
        test_delay_ms = 0;
    char b[400];
    int n;
    if (policy == P_OFF) {
        n = snprintf(b, sizeof b, "jnr-argus-crash: start v=2 policy=off pid=%d\n", (int)getpid());
        s_write(2, b, (size_t)n);
        return;
    }
    mkdir(dir, 0700);
    prune();
    stack_t ss = { .ss_sp = altstack, .ss_size = sizeof altstack, .ss_flags = 0 };
    sigaltstack(&ss, NULL);
    int ok = 0;
    for (int i = 0; i < NSIGS; i++) {
        struct sigaction sa;
        memset(&sa, 0, sizeof sa);
        sa.sa_sigaction = handler;
        sa.sa_flags = SA_SIGINFO | SA_ONSTACK;
        sigemptyset(&sa.sa_mask);
        ok += sigaction(sigs[i], &sa, &prev[i]) == 0;
    }
    n = snprintf(b, sizeof b, "jnr-argus-crash: start v=2 policy=%s dir=%s handlers=%d pid=%d\n",
                 policy == P_CORE ? "core" : "fast", dir, ok, (int)getpid());
    s_write(2, b, (size_t)n);
}
