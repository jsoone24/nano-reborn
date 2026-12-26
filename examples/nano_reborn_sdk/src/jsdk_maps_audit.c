/* Nano Reborn SDK kit: one-generation maps audit linked into the R32 encoder sample.
 *
 * At process exit (atexit handler registered from .preinit_array) it reads /proc/self/maps and prints one line to stderr:
 *   JSDK_MAPS_AUDIT={"r32":[...],"forbidden":[...],"forbidden_count":N}
 * "r32" lists the mapped files under /opt/nvidia-gfx-r32/.  "forbidden" lists every mapped file under an R36 or
 * edition root (/opt/nvidia/, /opt/nvidia-gfx-r36/, /opt/nano-reborn/sdk-kit/r36, /opt/jnr-gnome-nv/, /usr/local/cuda) and
 * every NVIDIA-family library outside /opt/nvidia-gfx-r32/.  R32 and R36 have many library file names in common but belong to different driver generations;
 * a run is good only with forbidden_count == 0 (jnr-hwenc has the same rule).
 * When built with -DJSDK_AUDIT_ISLAND=\"/opt/nano-reborn/sdk-kit/vpi1-r32/\" (the VPI 1.2 R32 island), objects under that
 * root are R32-generation island files: listed under "island", not forbidden.  The R32 MMAPI samples are built
 * without the macro. */
#include <stdio.h>
#include <stdlib.h>
#include <signal.h>
#include <string.h>
#include <unistd.h>

static const char *const forbidden_roots[] = {"/opt/nvidia/", "/opt/nvidia-gfx-r36/", "/opt/nano-reborn/sdk-kit/r36",
                                              "/opt/jnr-gnome-nv/", "/usr/local/cuda", NULL};

static int nvidia_family(const char *path) {
    const char *b = strrchr(path, '/');
    b = b ? b + 1 : path;
    return !strncmp(b, "libnv", 5) || !strncmp(b, "libcuda", 7) || !strncmp(b, "libcudnn", 8) ||
           !strncmp(b, "libcublas", 9) || strstr(b, "_nvidia") != NULL || !strncmp(b, "libtegrav4l2", 12) ||
           !strncmp(b, "libv4l2_nv", 10) || !strncmp(b, "libgstnv", 8);
}

static void emit(FILE *f, const char *p, int *first) {
    fputs(*first ? "\"" : ",\"", f);
    for (; *p; p++) {
        if (*p == '"' || *p == '\\') fputc('\\', f);
        fputc(*p, f);
    }
    fputc('"', f);
    *first = 0;
}

static void jsdk_maps_audit(void) {
    static char seen[256][256];
    int n = 0, forbidden = 0;
    char line[1024];
    FILE *m = fopen("/proc/self/maps", "r");
    if (!m) return;
    while (fgets(line, sizeof line, m) && n < 256) {
        char *p = strchr(line, '/');
        if (!p) continue;
        p[strcspn(p, "\n")] = 0;
        int dup = 0;
        for (int i = 0; i < n && !dup; i++) dup = !strcmp(seen[i], p);
        if (!dup) snprintf(seen[n++], sizeof seen[0], "%s", p);
    }
    fclose(m);
    int first = 1;
    fputs("JSDK_MAPS_AUDIT={\"r32\":[", stderr);
    for (int i = 0; i < n; i++)
        if (!strncmp(seen[i], "/opt/nvidia-gfx-r32/", 20)) emit(stderr, seen[i], &first);
#ifdef JSDK_AUDIT_ISLAND
    fputs("],\"island\":[", stderr);
    first = 1;
    for (int i = 0; i < n; i++)
        if (!strncmp(seen[i], JSDK_AUDIT_ISLAND, strlen(JSDK_AUDIT_ISLAND))) emit(stderr, seen[i], &first);
#endif
    fputs("],\"forbidden\":[", stderr);
    first = 1;
    for (int i = 0; i < n; i++) {
        int bad = 0;
#ifdef JSDK_AUDIT_ISLAND
        if (!strncmp(seen[i], JSDK_AUDIT_ISLAND, strlen(JSDK_AUDIT_ISLAND))) continue;
#endif
        for (int r = 0; forbidden_roots[r]; r++) bad |= !strncmp(seen[i], forbidden_roots[r], strlen(forbidden_roots[r]));
        if (!bad && strncmp(seen[i], "/opt/nvidia-gfx-r32/", 20) && nvidia_family(seen[i])) bad = 1;
        if (bad) {
            emit(stderr, seen[i], &first);
            forbidden++;
        }
    }
    fprintf(stderr, "],\"forbidden_count\":%d,\"objects\":%d}\n", forbidden, n);
}

/* Registered from the executable's .preinit_array, which runs before any shared-library constructor: a
 * library may call exit() while it is being loaded; the audit must still run. */
/* A run killed by timeout(1) (SIGTERM) or ^C never reaches atexit: print the audit from the handler too, then exit
 * with the conventional status. A program that hangs then still gives its audit. */
static void jsdk_maps_audit_signal(int sig) {
    jsdk_maps_audit();
    _exit(128 + sig);
}

static void jsdk_maps_audit_register(int argc, char **argv, char **envp) {
    (void)argc; (void)argv; (void)envp;
    atexit(jsdk_maps_audit);
    signal(SIGTERM, jsdk_maps_audit_signal);
    signal(SIGINT, jsdk_maps_audit_signal);
}
__attribute__((section(".preinit_array"), used)) static void (*const jsdk_preinit)(int, char **, char **) = jsdk_maps_audit_register;
