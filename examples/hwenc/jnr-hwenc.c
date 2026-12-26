/* jnr-hwenc: hardware H.264/H.265 encode on a Nano Reborn edition image, out of process.
 *
 *   jnr-hwenc --codec h264|h265 --width W --height H --fps N[/D] [--format i420|nv12] [--bitrate BPS]
 *             [--iframeinterval N] [encoder settings] < raw frames > elementary stream
 *
 * With --framed the output is one record per access unit instead of a plain stream: four native-endian u32 words
 * (0x3145484a "JHE1", payload bytes, flags: bit 0 = key frame, sequence number), then the payload. The GStreamer
 * elements of gstjnrhwenc.c read this form. --control-fd N reads text commands from the inherited descriptor N
 * while the encoder runs: "bitrate BPS" and "idr", one per line.
 *
 * Why a separate process: the editions' system NVIDIA stack is L4T R36.4.4 (CUDA, cuDNN, TensorRT, torch, EGL,
 * VIC, NVDEC). R36 NVENC is not validated on T210 (it failed in our test on the Nano), so encode uses the R32.7.6
 * video stack of the R32 graphics bundle, which encodes bit-exactly against stock on the Nano.
 * R32 and R36 have many library file names in common (package file lists) but are different driver generations, so
 * they must never be in one process. This program is
 * that one process: it is started by the caller (a shell pipeline, a Python subprocess, a service), loads only
 * R32 NVIDIA libraries and talks to the caller only through stdin/stdout. It is a video tool, not a profile
 * switch: nothing else on the system changes.
 *
 * Isolation (all inside this process; nothing is registered system-wide):
 *   - library resolution: this executable carries DT_RPATH (not DT_RUNPATH) /opt/nvidia-gfx-r32/current/lib, which
 *     glibc applies to every object of the process that has no DT_RUNPATH of its own (ld.so(8)),
 *     including dlopen()ed plugins; the R32 libraries are never in /etc/ld.so.conf(.d) or ld.so.cache;
 *   - no ld.so.cache: the program always runs as `ld-linux-aarch64.so.1 --inhibit-cache --argv0 jnr-hwenc <self>`, so
 *     a library name that the R32 bundle does not ship can only come from the default system directories (no NVIDIA library
 *     there), never from the edition's /etc/ld.so.conf.d entries. Observed on the Nano with the Modern edition:
 *     with ld.so.cache in use, /proc/self/maps of this process listed the edition's R36 libnvtegrahv.so, a name the
 *     R32.7.6 bundle does not have, and the guard refused at READY;
 *   - environment: if the environment is not exactly the clean one below, the program re-executes itself with it
 *     (no LD_*, PYTHON*, caller GStreamer/EGL variables; R32 GStreamer plugin dir, private registry, in-process
 *     registry scan so no gst-plugin-scanner child resolves R32 plugins through ld.so.cache; R32 glvnd vendor file);
 *   - for the GNOME desktop variant: (a) NVIDIA's EGL finds external platforms through JSON files in
 *     /usr/share/egl/egl_external_platform.d (README of github.com/NVIDIA/egl-wayland), where the desktop variant
 *     registers the R36 libnvidia-egl-gbm/-wayland; the clean environment points
 *     __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS (default) and/or __EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES
 *     (--egl-isolation; both names appear in flatpak's common/flatpak-run.c) at an empty private directory; the maps
 *     audit shows whether a foreign platform was loaded (the encoder uses the default display only); (b) the in-process registry scan
 *     dlopen()s every plugin of the system plugin directory (Noble's libgstnvcodec.so on the desktop), so the system
 *     plugin path is a private allow-list directory holding only the system plugins the pipeline uses;
 *   - one-generation guard: it refuses (exit 65) to start if any R36/edition NVIDIA library, or any NVIDIA-family
 *     library outside /opt/nvidia-gfx-r32, is mapped in its own process (checked before and after the re-exec and
 *     again after the pipeline has loaded its plugins);
 *   - stdout: the elementary stream goes to a private duplicate of the original stdout; fd 1 is pointed at stderr
 *     before any NVIDIA library loads, so vendor printf() output cannot corrupt the stream.
 *
 * Diagnostics: --dry-run builds the pipeline up to READY (opens the encoder) and prints the /proc/self/maps audit
 * (JNR_HWENC_AUDIT=<json> on stderr); --audit prints it after an encode as well; --hold S keeps the process alive
 * S seconds after the audit so /proc/<pid>/maps can be read from outside. If a library exits the process while it
 * loads (observed under QEMU, where no NVIDIA device node exists), the
 * audit is printed from an atexit handler at that boundary.
 *
 * Exit codes: 0 ok, 64 usage, 65 refused (foreign NVIDIA generation mapped), 66 bundle not installed/current,
 * 70 pipeline or runtime error; any other status comes from a library that exited the process.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <link.h>
#include <pthread.h>
#include <sys/wait.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#ifndef JNR_G3_ID
#error "build with -DJNR_G3_ID=\"gfx-r32-<12 hex>\""
#endif
#ifndef R32_PREFIX /* another value only in the PC test (host_test.sh) */
#define R32_PREFIX "/opt/nvidia-gfx-r32"
#endif
#define R32_CURRENT R32_PREFIX "/current"
#define R32_GST R32_CURRENT "/gst"
#define R32_EGL_VENDOR R32_CURRENT "/share/glvnd/egl_vendor.d/10_nvidia.json"
#define SYS_GST_ALLOW R32_PREFIX "/libexec/gst-system" /* symlinks to the allowed system plugins */
#define EGL_PLATFORMS R32_PREFIX "/libexec/egl-external-platform.d" /* empty: no EGL external platform */
#define EGL_NO_PLATFORM_FILE EGL_PLATFORMS "/none.json" /* never exists */
#define VERSION "4"
#ifndef LOADER /* another value only in the PC test (host_test.sh) */
#define LOADER "/lib/ld-linux-aarch64.so.1" /* this program's PT_INTERP */
#endif
#define SELF R32_PREFIX "/libexec/jnr-hwenc"

extern char **environ;

/* Roots of the edition's own (R36) NVIDIA/compute stack: anything mapped from here is foreign to this process. */
static const char *const R36_ROOTS[] = {
    "/opt/nvidia/", "/opt/nvidia-gfx-r36/", "/opt/nvidia-full", "/opt/nvidia-modern", "/usr/local/cuda",
    "/usr/lib/aarch64-linux-gnu/tegra", "/usr/lib/aarch64-linux-gnu/nvidia/", "/usr/src/tensorrt/",
    "/usr/local/lib/python3.12/dist-packages/torch/", "/usr/local/lib/python3.12/dist-packages/tensorrt",
    "/usr/local/lib/python3.12/dist-packages/nvidia/", NULL};
/* NVIDIA library families by basename: allowed only under R32_PREFIX. */
static const char *const NV_FAMILY[] = {
    "libnv", "libcuda", "libcudart", "libcudnn", "libcublas", "libcufft", "libcurand", "libcusparse", "libcusolver",
    "libcupti", "libcudla", "libEGL_nvidia", "libGLX_nvidia", "libGLESv2_nvidia", "libtegra", "libv4l2_nv", "libgstnv",
    NULL};

static const char *g_stage = "start";
static int g_finished = 0;
static int g_hold = 0;
static const char *g_egl_mode = "dirs"; /* --egl-isolation dirs|filenames|both */

/* ------------------------------------------------------------------ maps audit */
enum { C_R32, C_R36, C_NVOTHER, C_SYSTEM, C_N };
static const char *const CLASS_NAME[C_N] = {"r32", "r36", "nvidia_other", "system"};

static int starts(const char *s, const char *p) { return strncmp(s, p, strlen(p)) == 0; }

static int classify(const char *path) {
    if (starts(path, R32_PREFIX "/")) return C_R32;
    for (int i = 0; R36_ROOTS[i]; i++)
        if (starts(path, R36_ROOTS[i])) return C_R36;
    const char *b = strrchr(path, '/');
    b = b ? b + 1 : path;
    for (int i = 0; NV_FAMILY[i]; i++)
        if (starts(b, NV_FAMILY[i])) return C_NVOTHER;
    if (strstr(b, "nvidia")) return C_NVOTHER;
    return C_SYSTEM;
}

typedef struct { char **path; int n, cap; int count[C_N]; } maps_t;

static void maps_free(maps_t *m) {
    for (int i = 0; i < m->n; i++) free(m->path[i]);
    free(m->path);
    memset(m, 0, sizeof(*m));
}

/* unique file paths of /proc/self/maps; returns -1 if the file cannot be read (treated as a refusal) */
static int maps_read(maps_t *m) {
    memset(m, 0, sizeof(*m));
    FILE *f = fopen("/proc/self/maps", "re");
    if (!f) return -1;
    char line[PATH_MAX + 256];
    while (fgets(line, sizeof(line), f)) {
        char *p = strchr(line, '/');
        if (!p) continue;
        char *e = p + strlen(p);
        while (e > p && (e[-1] == '\n' || e[-1] == ' ')) *--e = 0;
        if (e - p > 10 && strcmp(e - 10, " (deleted)") == 0) e[-10] = 0;
        int dup = 0;
        for (int i = 0; i < m->n && !dup; i++) dup = strcmp(m->path[i], p) == 0;
        if (dup) continue;
        if (m->n == m->cap) {
            int cap = m->cap ? m->cap * 2 : 128;
            char **np = realloc(m->path, (size_t)cap * sizeof(*np));
            if (!np) { fclose(f); return -1; }
            m->path = np; m->cap = cap;
        }
        if (!(m->path[m->n] = strdup(p))) { fclose(f); return -1; }
        m->count[classify(p)]++;
        m->n++;
    }
    fclose(f);
    return 0;
}

static void json_str(FILE *o, const char *s) {
    fputc('"', o);
    for (; *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (c == '"' || c == '\\') fprintf(o, "\\%c", c);
        else if (c < 0x20) fprintf(o, "\\u%04x", c);
        else fputc(c, o);
    }
    fputc('"', o);
}

/* returns the number of forbidden mappings (R36 roots + NVIDIA family outside R32_PREFIX), or -1 on read error */
static int audit(int print) {
    maps_t m;
    if (maps_read(&m) < 0) {
        if (print) fprintf(stderr, "JNR_HWENC_AUDIT={\"error\":\"cannot read /proc/self/maps\"}\n");
        return -1;
    }
    int bad = m.count[C_R36] + m.count[C_NVOTHER];
    if (print) {
        FILE *o = stderr;
        fprintf(o, "JNR_HWENC_AUDIT={\"pid\":%ld,\"stage\":", (long)getpid());
        json_str(o, g_stage);
        fprintf(o, ",\"bundle\":\"%s\",\"generation\":\"r32.7.6\",\"version\":\"%s\",\"egl_isolation\":\"%s\",\"forbidden\":%d,\"counts\":{",
                JNR_G3_ID, VERSION, g_egl_mode, bad);
        for (int c = 0; c < C_N; c++) fprintf(o, "%s\"%s\":%d", c ? "," : "", CLASS_NAME[c], m.count[c]);
        fprintf(o, "}");
        for (int c = 0; c < C_SYSTEM; c++) {
            fprintf(o, ",\"%s\":[", CLASS_NAME[c]);
            int first = 1;
            for (int i = 0; i < m.n; i++) {
                if (classify(m.path[i]) != c) continue;
                if (!first) fputc(',', o);
                json_str(o, m.path[i]);
                first = 0;
            }
            fputc(']', o);
        }
        fprintf(o, "}\n");
        fflush(o);
    }
    maps_free(&m);
    return bad;
}

static void refuse_if_foreign(const char *when) {
    int bad = audit(0);
    if (bad == 0) return;
    fprintf(stderr, "jnr-hwenc: refusing (%s): %s mapped in this process; R32 and R36 NVIDIA libraries must "
                    "never share a process (one driver generation per process)\n", when,
            bad < 0 ? "cannot verify what is" : "a foreign NVIDIA library is");
    audit(1);
    g_finished = 1;
    exit(65);
}

static void do_hold(void) {
    if (g_hold <= 0) return;
    fprintf(stderr, "JNR_HWENC_HOLD pid=%ld seconds=%d stage=%s\n", (long)getpid(), g_hold, g_stage);
    fflush(stderr);
    struct timespec t = {g_hold, 0};
    while (nanosleep(&t, &t) < 0 && errno == EINTR) {}
}

/* an explicit end after the GStreamer stack is loaded: failures and --dry-run/--audit print the maps audit */
static int finish(int rc, int show) {
    g_finished = 1;
    if (show || rc) {
        audit(1);
        do_hold();
    }
    return rc;
}

static void at_exit_audit(void) {
    if (g_finished) return;
    g_finished = 1;
    fprintf(stderr, "jnr-hwenc: the process is exiting during stage %s (exit called by a loaded library)\n", g_stage);
    audit(1);
    do_hold();
}

/* ------------------------------------------------------------------ clean environment */
#define ENV_MAX 24
static char *g_env[ENV_MAX + 1];
static int g_envn = 0;

static void env_add(const char *k, const char *v) {
    if (!v || g_envn >= ENV_MAX) return;
    size_t n = strlen(k) + strlen(v) + 2;
    char *s = malloc(n);
    if (!s) { perror("jnr-hwenc"); exit(70); }
    snprintf(s, n, "%s=%s", k, v);
    g_env[g_envn++] = s;
    g_env[g_envn] = NULL;
}

static void build_clean_env(void) {
    static char reg[PATH_MAX];
    const char *home = getenv("HOME"), *xc = getenv("XDG_CACHE_HOME");
    if (xc && xc[0] == '/') snprintf(reg, sizeof(reg), "%s/jnr-hwenc/registry-%s-v%s.bin", xc, JNR_G3_ID, VERSION);
    else if (home && home[0] == '/') snprintf(reg, sizeof(reg), "%s/.cache/jnr-hwenc/registry-%s-v%s.bin", home, JNR_G3_ID, VERSION);
    else snprintf(reg, sizeof(reg), "/dev/null/registry-%s-v%s.bin", JNR_G3_ID, VERSION); /* no file: another user could make one in /tmp first */
    env_add("PATH", "/usr/bin:/bin");
    env_add("LANG", "C.UTF-8");
    const char *keep[] = {"HOME", "USER", "LOGNAME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR", "GST_DEBUG", "GST_DEBUG_NO_COLOR", NULL};
    for (int i = 0; keep[i]; i++) env_add(keep[i], getenv(keep[i]));
    env_add("GST_PLUGIN_PATH_1_0", R32_GST);
    env_add("GST_PLUGIN_SYSTEM_PATH_1_0", SYS_GST_ALLOW);
    env_add("GST_REGISTRY_1_0", reg);
    env_add("GST_REGISTRY_FORK", "no");
    env_add("__EGL_VENDOR_LIBRARY_FILENAMES", R32_EGL_VENDOR);
    if (strcmp(g_egl_mode, "filenames")) env_add("__EGL_EXTERNAL_PLATFORM_CONFIG_DIRS", EGL_PLATFORMS);
    if (strcmp(g_egl_mode, "dirs")) env_add("__EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES", EGL_NO_PLATFORM_FILE);
    env_add("JNR_HWENC_EGL_ISOLATION", g_egl_mode);
    env_add("JNR_GFX_GENERATION", "r32.7.6");
    env_add("JNR_GFX_BUNDLE", JNR_G3_ID);
    env_add("JNR_HWENC_LOADER", "inhibit-cache");
}

/* 1 if this process is `LOADER --inhibit-cache --argv0 X SELF ...` (the kernel's argument strings are unchanged
 * by ld.so, so /proc/self/cmdline shows how the loader was started) */
static int under_private_loader(void) {
    char exe[PATH_MAX], want[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof(exe) - 1);
    if (n <= 0 || !realpath(LOADER, want)) return 0;
    exe[n] = 0;
    if (strcmp(exe, want)) return 0;
    static char buf[8192];
    int fd = open("/proc/self/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t len = read(fd, buf, sizeof(buf) - 1);
    close(fd);
    if (len <= 0) return 0;
    buf[len] = 0;
    const char *a[5];
    char *p = buf;
    for (int i = 0; i < 5; i++) {
        if (p >= buf + len) return 0;
        a[i] = p;
        p += strlen(p) + 1;
    }
    return !strcmp(a[1], "--inhibit-cache") && !strcmp(a[2], "--argv0") && !strcmp(a[4], SELF);
}

static void exec_private_loader(int argc, char **argv) {
    char **nv = calloc((size_t)argc + 6, sizeof(*nv));
    if (!nv) { perror("jnr-hwenc"); exit(70); }
    int k = 0;
    nv[k++] = (char *)LOADER;
    nv[k++] = (char *)"--inhibit-cache";
    nv[k++] = (char *)"--argv0";
    nv[k++] = (char *)"jnr-hwenc";
    nv[k++] = (char *)SELF;
    for (int i = 1; i < argc; i++) nv[k++] = argv[i];
    nv[k] = NULL;
    execve(LOADER, nv, g_env);
    fprintf(stderr, "jnr-hwenc: re-exec through %s failed: %s\n", LOADER, strerror(errno));
    exit(70);
}

static int env_is_clean(void) {
    int n = 0;
    for (char **e = environ; e && *e; e++) {
        int found = 0;
        for (int i = 0; i < g_envn && !found; i++) found = strcmp(*e, g_env[i]) == 0;
        if (!found) return 0;
        n++;
    }
    return n == g_envn;
}

/* ------------------------------------------------------------------ arguments */
static void usage(FILE *o) {
    fprintf(o,
            "usage: jnr-hwenc --codec h264|h265 --width W --height H --fps N[/D] [--format i420|nv12]\n"
            "                 [--bitrate BPS] [--iframeinterval N] < raw frames > elementary stream\n"
            "       jnr-hwenc --dry-run --codec ... [--hold SECONDS]   (build the pipeline to READY, print the maps audit)\n"
            "       jnr-hwenc --help | --version\n"
            "\n"
            "Hardware video encode with the NVIDIA L4T R32.7.6 video engines (NVENC through nvvidconv/VIC), run in\n"
            "this separate process. Reads raw frames (I420 or NV12, W x H, tightly packed) from stdin and writes an\n"
            "H.264/H.265 byte-stream elementary stream (SPS/PPS before every IDR) to stdout.\n"
            "\n"
            "  --codec h264|h265      encoder (nvv4l2h264enc / nvv4l2h265enc), then h264parse / h265parse\n"
            "  --width/--height       frame size in pixels (even, 32..4096)\n"
            "  --fps N[/D]            frame rate of the input (timestamps and rate control)\n"
            "  --format i420|nv12     input layout (default i420)\n"
            "  --bitrate BPS          target bit rate (default 4000000)\n"
            "  --iframeinterval N     I frame interval in frames (default: encoder default)\n"
            "  --idrinterval N        IDR frame interval in frames (default: encoder default)\n"
            "  --profile NAME         h264: baseline, main or high; h265: main (default: encoder default)\n"
            "  --control-rate MODE    vbr or cbr (default: encoder default)\n"
            "  --peak-bitrate BPS     peak bit rate for --control-rate vbr (default: encoder default)\n"
            "  --preset NAME          disable, ultrafast, fast, medium or slow (default: encoder default)\n"
            "  --vbv-size N           virtual buffer size (default: encoder default)\n"
            "  --twopass-cbr          two-pass constant bit rate\n"
            "  --maxperf              maximum performance mode of the encoder\n"
            "  --framed               write one record per access unit (see the head of jnr-hwenc.c)\n"
            "  --control-fd N         read the commands \"bitrate BPS\" and \"idr\" from the inherited descriptor N\n"
            "  --audit                print the /proc/self/maps audit (JNR_HWENC_AUDIT=<json>) on stderr at the end\n"
            "  --egl-isolation MODE   dirs (default): __EGL_EXTERNAL_PLATFORM_CONFIG_DIRS = an empty private directory;\n"
            "                         filenames: __EGL_EXTERNAL_PLATFORM_CONFIG_FILENAMES = a file that does not exist;\n"
            "                         both: the two together (no EGL external platform is loaded in any mode)\n"
            "\n"
            "Isolation: only the private R32 bundle %s under %s is loaded (DT_RPATH of this\n"
            "program, which runs under the loader with --inhibit-cache: never ld.so.conf or ld.so.cache). The edition's\n"
            "CUDA/cuDNN/TensorRT/torch and R36 graphics libraries are never loaded here, and the program refuses to run\n"
            "(exit 65) if any of them is mapped in its process. Call it from\n"
            "any program (shell pipe, subprocess) instead of loading R32 libraries in-process. No profile switch.\n"
            "Exit: 0 ok, 64 usage, 65 refused, 66 bundle or isolation directories missing, 70 pipeline error.\n",
            JNR_G3_ID, R32_PREFIX);
}

static int parse_uint(const char *s, long lo, long hi, long *out) {
    char *e;
    errno = 0;
    long v = strtol(s, &e, 10);
    if (errno || e == s || *e || v < lo || v > hi) return -1;
    *out = v;
    return 0;
}

typedef struct {
    const char *codec, *format;
    long width, height, fps_n, fps_d, bitrate, iframe, idr, peak, vbv, control_fd;
    int profile, rate, preset; /* property values of the encoder element; -1 = not set */
    const char *profile_name;
    int twopass, maxperf, framed;
    int dry, help, version, audit_end;
} opts_t;

typedef struct { const char *name; int value; } choice_t;
/* Values of the element properties, from the published gst-nvvideo4linux2 source of R32.7.6: "profile" of
 * nvv4l2h264enc (V4L2_MPEG_VIDEO_H264_PROFILE_*), "control-rate" (V4L2_MPEG_VIDEO_BITRATE_MODE_*) and "preset-level"
 * (V4L2_ENC_HW_PRESET_*). nvv4l2h265enc: only Main, because the input is 8 bits. */
static const choice_t PROFILES[] = {{"baseline", 0}, {"main", 2}, {"high", 4}, {NULL, 0}};
static const choice_t RATES[] = {{"vbr", 0}, {"cbr", 1}, {NULL, 0}};
static const choice_t PRESETS[] = {{"disable", 0}, {"ultrafast", 1}, {"fast", 2}, {"medium", 3}, {"slow", 4}, {NULL, 0}};

static int choose(const choice_t *c, const char *option, const char *v, int *out) {
    for (int i = 0; c[i].name; i++)
        if (!strcmp(c[i].name, v)) { *out = c[i].value; return 0; }
    fprintf(stderr, "jnr-hwenc: %s:", option);
    for (int i = 0; c[i].name; i++) fprintf(stderr, " %s", c[i].name);
    fprintf(stderr, "\n");
    return -1;
}

static int parse_args(int argc, char **argv, opts_t *o) {
    memset(o, 0, sizeof(*o));
    o->format = "i420";
    o->bitrate = 4000000;
    o->fps_d = 1;
    o->iframe = o->idr = o->peak = o->vbv = o->control_fd = -1;
    o->profile = o->rate = o->preset = -1;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        const char *v = i + 1 < argc ? argv[i + 1] : NULL;
        long hold;
        if (!strcmp(a, "--help") || !strcmp(a, "-h")) o->help = 1;
        else if (!strcmp(a, "--version")) o->version = 1;
        else if (!strcmp(a, "--dry-run")) o->dry = 1;
        else if (!strcmp(a, "--audit")) o->audit_end = 1;
        else if (!strcmp(a, "--framed")) o->framed = 1;
        else if (!strcmp(a, "--twopass-cbr")) o->twopass = 1;
        else if (!strcmp(a, "--maxperf")) o->maxperf = 1;
        else if (!v) { fprintf(stderr, "jnr-hwenc: %s: missing value or unknown option\n", a); return -1; }
        else {
            i++;
            if (!strcmp(a, "--codec")) {
                if (strcmp(v, "h264") && strcmp(v, "h265")) { fprintf(stderr, "jnr-hwenc: --codec h264|h265\n"); return -1; }
                o->codec = v;
            } else if (!strcmp(a, "--format")) {
                if (strcmp(v, "i420") && strcmp(v, "nv12")) { fprintf(stderr, "jnr-hwenc: --format i420|nv12\n"); return -1; }
                o->format = v;
            } else if (!strcmp(a, "--width") || !strcmp(a, "--height")) {
                long x;
                if (parse_uint(v, 32, 4096, &x) || (x & 1)) { fprintf(stderr, "jnr-hwenc: %s: even number 32..4096\n", a); return -1; }
                if (a[2] == 'w') o->width = x; else o->height = x;
            } else if (!strcmp(a, "--fps")) {
                char buf[64];
                snprintf(buf, sizeof(buf), "%s", v);
                char *slash = strchr(buf, '/');
                if (slash) *slash = 0;
                if (parse_uint(buf, 1, 240000, &o->fps_n) || (slash && parse_uint(slash + 1, 1, 1001000, &o->fps_d))) {
                    fprintf(stderr, "jnr-hwenc: --fps N or N/D\n"); return -1;
                }
            } else if (!strcmp(a, "--bitrate")) {
                if (parse_uint(v, 10000, 200000000, &o->bitrate)) { fprintf(stderr, "jnr-hwenc: --bitrate 10000..200000000\n"); return -1; }
            } else if (!strcmp(a, "--iframeinterval")) {
                if (parse_uint(v, 1, 100000, &o->iframe)) { fprintf(stderr, "jnr-hwenc: --iframeinterval 1..100000\n"); return -1; }
            } else if (!strcmp(a, "--idrinterval")) {
                if (parse_uint(v, 1, 100000, &o->idr)) { fprintf(stderr, "jnr-hwenc: --idrinterval 1..100000\n"); return -1; }
            } else if (!strcmp(a, "--peak-bitrate")) {
                if (parse_uint(v, 10000, 200000000, &o->peak)) { fprintf(stderr, "jnr-hwenc: --peak-bitrate 10000..200000000\n"); return -1; }
            } else if (!strcmp(a, "--vbv-size")) {
                if (parse_uint(v, 1, 1000000000, &o->vbv)) { fprintf(stderr, "jnr-hwenc: --vbv-size 1..1000000000\n"); return -1; }
            } else if (!strcmp(a, "--control-fd")) {
                if (parse_uint(v, 3, 1023, &o->control_fd)) { fprintf(stderr, "jnr-hwenc: --control-fd 3..1023\n"); return -1; }
            } else if (!strcmp(a, "--profile")) {
                if (choose(PROFILES, a, v, &o->profile)) return -1;
                o->profile_name = v;
            } else if (!strcmp(a, "--control-rate")) {
                if (choose(RATES, a, v, &o->rate)) return -1;
            } else if (!strcmp(a, "--preset")) {
                if (choose(PRESETS, a, v, &o->preset)) return -1;
            } else if (!strcmp(a, "--egl-isolation")) {
                if (strcmp(v, "dirs") && strcmp(v, "filenames") && strcmp(v, "both")) {
                    fprintf(stderr, "jnr-hwenc: --egl-isolation dirs|filenames|both\n"); return -1;
                }
                g_egl_mode = v;
            } else if (!strcmp(a, "--hold")) {
                if (parse_uint(v, 0, 600, &hold)) { fprintf(stderr, "jnr-hwenc: --hold 0..600\n"); return -1; }
                g_hold = (int)hold;
            } else { fprintf(stderr, "jnr-hwenc: unknown option %s\n", a); return -1; }
        }
    }
    if (o->help || o->version) return 0;
    if (!o->codec || !o->width || !o->height || !o->fps_n) {
        fprintf(stderr, "jnr-hwenc: --codec, --width, --height and --fps are required (see --help)\n");
        return -1;
    }
    if (!strcmp(o->codec, "h265") && o->profile >= 0) {
        if (strcmp(o->profile_name, "main")) { fprintf(stderr, "jnr-hwenc: --codec h265 has only --profile main\n"); return -1; }
        o->profile = 0; /* V4L2_MPEG_VIDEO_H265_PROFILE_MAIN */
    }
    return 0;
}

/* ------------------------------------------------------------------ GStreamer (dlopen; no build-time dependency) */
typedef struct { uint32_t domain; int code; char *message; } gerror_t; /* GError public layout */
static int (*p_gst_init_check)(int *, char ***, gerror_t **);
static void *(*p_gst_parse_launch)(const char *, gerror_t **);
static int (*p_gst_element_set_state)(void *, int);
static void *(*p_gst_element_get_bus)(void *);
static void *(*p_gst_bus_timed_pop_filtered)(void *, uint64_t, unsigned int);
static const void *(*p_gst_message_get_structure)(void *);
static void (*p_gst_message_parse_error)(void *, gerror_t **, char **);
static void (*p_gst_object_unref)(void *), (*p_gst_mini_object_unref)(void *);
static void (*p_g_error_free)(gerror_t *), (*p_g_free)(void *);
/* for --framed and --control-fd */
static void *(*p_gst_bin_get_by_name)(void *, const char *);
static unsigned long (*p_g_signal_connect_data)(void *, const char *, void (*)(void), void *, void *, int);
static void (*p_g_signal_emit_by_name)(void *, const char *, ...);
static void (*p_g_object_set)(void *, const char *, ...);
static size_t (*p_gst_buffer_get_size)(void *);
static size_t (*p_gst_buffer_extract)(void *, size_t, void *, size_t);
static unsigned int (*p_gst_buffer_get_flags)(void *);
#define BUFFER_DELTA_UNIT (1u << 13) /* GST_BUFFER_FLAG_DELTA_UNIT: GST_MINI_OBJECT_FLAG_LAST << 9 */

enum { ST_NULL = 1, ST_READY = 2, ST_PLAYING = 4, SC_FAILURE = 0, MSG_EOS = 1, MSG_ERROR = 2 };

static int load_gst(void) {
    void *h = dlopen("libgstreamer-1.0.so.0", RTLD_NOW | RTLD_GLOBAL);
    if (!h) { fprintf(stderr, "jnr-hwenc: %s\n", dlerror()); return -1; }
#define L(sym) do { *(void **)(&p_##sym) = dlsym(h, #sym); if (!p_##sym) { fprintf(stderr, "jnr-hwenc: missing %s\n", #sym); return -1; } } while (0)
    L(gst_init_check); L(gst_parse_launch); L(gst_element_set_state); L(gst_element_get_bus);
    L(gst_bus_timed_pop_filtered); L(gst_message_get_structure); L(gst_message_parse_error);
    L(gst_object_unref); L(gst_mini_object_unref); L(g_error_free); L(g_free);
    L(gst_bin_get_by_name); L(g_signal_connect_data); L(g_signal_emit_by_name); L(g_object_set);
    L(gst_buffer_get_size); L(gst_buffer_extract); L(gst_buffer_get_flags);
#undef L
    return 0;
}

static void report_error(void *msg) {
    gerror_t *err = NULL;
    char *dbg = NULL;
    p_gst_message_parse_error(msg, &err, &dbg);
    fprintf(stderr, "jnr-hwenc: pipeline error: %s\n%s%s", err && err->message ? err->message : "(unknown)",
            dbg ? dbg : "", dbg ? "\n" : "");
    if (err) p_g_error_free(err);
    if (dbg) p_g_free(dbg);
}

/* ------------------------------------------------------------------ --framed and --control-fd */
#define RECORD_MAGIC 0x3145484au /* "JHE1" */

typedef struct { int fd, failed; uint32_t seq; unsigned char *data; size_t cap; } framed_t;

static int write_all(int fd, const void *p, size_t n) {
    size_t put = 0;
    while (put < n) {
        ssize_t r = write(fd, (const char *)p + put, n - put);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) return -1;
        put += (size_t)r;
    }
    return 0;
}

/* The rows of the input have no padding, but nvvidconv takes rows rounded up to 4 bytes and does not follow a GstVideoMeta
 * that says otherwise (seen on the Nano: a sheared picture). For the widths where the two differ, this thread pads the rows
 * on their way from stdin to the pipeline. */
typedef struct { int in, out, planes; size_t row[3], rows[3]; } pad_t;

static size_t read_full(int fd, unsigned char *p, size_t n) { /* fewer than n bytes: end of the input */
    size_t got = 0;
    while (got < n) {
        ssize_t r = read(fd, p + got, n - got);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) break;
        got += (size_t)r;
    }
    return got;
}

static void *pad_rows(void *arg) {
    const pad_t *p = arg;
    size_t tight = 0, padded = 0;
    for (int i = 0; i < p->planes; i++) { tight += p->row[i] * p->rows[i]; padded += ((p->row[i] + 3) & ~(size_t)3) * p->rows[i]; }
    unsigned char *a = malloc(tight), *b = calloc(1, padded);
    while (a && b && read_full(p->in, a, tight) == tight) {
        const unsigned char *s = a;
        unsigned char *d = b;
        for (int i = 0; i < p->planes; i++)
            for (size_t y = 0; y < p->rows[i]; y++, s += p->row[i], d += (p->row[i] + 3) & ~(size_t)3) memcpy(d, s, p->row[i]);
        if (write_all(p->out, b, padded)) break;
    }
    if (!a || !b) fprintf(stderr, "jnr-hwenc: no memory for a frame\n");
    free(a);
    free(b);
    close(p->out); /* the end of the stream for the pipeline */
    return NULL;
}

/* "handoff" of the sink: one buffer is one access unit (the parser's output has alignment=au) */
static void on_access_unit(void *sink, void *buffer, void *pad, void *user) {
    (void)sink; (void)pad;
    framed_t *f = user;
    size_t n = p_gst_buffer_get_size(buffer);
    if (f->failed || !n) return;
    if (n > f->cap) {
        unsigned char *d = realloc(f->data, n);
        if (!d) { f->failed = 1; return; }
        f->data = d;
        f->cap = n;
    }
    uint32_t h[4] = {RECORD_MAGIC, (uint32_t)n, p_gst_buffer_get_flags(buffer) & BUFFER_DELTA_UNIT ? 0u : 1u, f->seq++};
    if (p_gst_buffer_extract(buffer, 0, f->data, n) != n || write_all(f->fd, h, sizeof h) || write_all(f->fd, f->data, n)) {
        f->failed = 1;
        shutdown(0, SHUT_RD); /* the reader is gone: end the input when it is a socket; a pipe ends with its writer */
    }
}

/* reads what is there; an end of file or an error closes the channel, the encode goes on */
static void read_control(long *fd, void *enc) {
    static char line[128];
    static size_t used;
    if (*fd < 0) return;
    for (;;) {
        ssize_t r = read((int)*fd, line + used, sizeof(line) - 1 - used);
        if (r < 0 && errno == EINTR) continue;
        if (r < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return;
        if (r <= 0) { close((int)*fd); *fd = -1; return; }
        used += (size_t)r;
        line[used] = 0;
        char *s = line, *e;
        while ((e = strchr(s, '\n'))) {
            long v;
            *e = 0;
            if (!strcmp(s, "idr")) p_g_signal_emit_by_name(enc, "force-IDR");
            else if (!strncmp(s, "bitrate ", 8) && !parse_uint(s + 8, 10000, 200000000, &v))
                p_g_object_set(enc, "bitrate", (unsigned int)v, NULL);
            else fprintf(stderr, "jnr-hwenc: unknown control command: %s\n", s);
            s = e + 1;
        }
        used = strlen(s);
        memmove(line, s, used + 1);
        if (used == sizeof(line) - 1) used = 0; /* no command is this long */
    }
}

/* ------------------------------------------------------------------ main */
int main(int argc, char **argv) {
    opts_t o;
    if (parse_args(argc, argv, &o) < 0) { fprintf(stderr, "jnr-hwenc: see jnr-hwenc --help\n"); return 64; }
    g_stage = "startup";
    refuse_if_foreign("at start");
    if (o.help) { usage(stdout); return 0; }
    if (o.version) { printf("jnr-hwenc %s (bundle %s, L4T R32.7.6 video, prefix %s)\n", VERSION, JNR_G3_ID, R32_PREFIX); return 0; }

    char cur[PATH_MAX];
    ssize_t n = readlink(R32_CURRENT, cur, sizeof(cur) - 1);
    if (n <= 0 || (cur[n] = 0, strcmp(cur, JNR_G3_ID) != 0)) {
        fprintf(stderr, "jnr-hwenc: %s is not %s (bundle not installed or not current)\n", R32_CURRENT, JNR_G3_ID);
        return 66;
    }
    /* the private isolation directories: the EGL one must exist and be empty, the GStreamer allow-list must exist */
    struct stat sb;
    int nent = -1;
    if (stat(EGL_PLATFORMS, &sb) == 0 && S_ISDIR(sb.st_mode)) {
        DIR *d = opendir(EGL_PLATFORMS);
        if (d) {
            struct dirent *e;
            nent = 0;
            while ((e = readdir(d))) if (strcmp(e->d_name, ".") && strcmp(e->d_name, "..")) nent++;
            closedir(d);
        }
    }
    if (nent != 0 || stat(SYS_GST_ALLOW, &sb) != 0 || !S_ISDIR(sb.st_mode) || lstat(EGL_NO_PLATFORM_FILE, &sb) == 0) {
        fprintf(stderr, "jnr-hwenc: isolation directories missing or not as installed (%s must be an empty directory, %s a "
                        "directory)\n", EGL_PLATFORMS, SYS_GST_ALLOW);
        return 66;
    }
    build_clean_env();
    if (!env_is_clean()) exec_private_loader(argc, argv);
    if (!under_private_loader()) {
        /* the clean environment (with its JNR_HWENC_LOADER marker) exists only after the re-exec: never loop */
        fprintf(stderr, "jnr-hwenc: cannot establish the private loader context (%s --inhibit-cache %s)\n", LOADER, SELF);
        return 70;
    }
    refuse_if_foreign("after re-exec");
    if (o.control_fd >= 0) {
        int fl = fcntl((int)o.control_fd, F_GETFL);
        if (fl < 0 || fcntl((int)o.control_fd, F_SETFL, fl | O_NONBLOCK) < 0 || fcntl((int)o.control_fd, F_SETFD, FD_CLOEXEC) < 0) {
            perror("jnr-hwenc: --control-fd");
            return 64;
        }
    }
    if (!o.dry && isatty(0)) { fprintf(stderr, "jnr-hwenc: stdin is a terminal; pipe raw frames into it\n"); return 64; }
    int out = fcntl(1, F_DUPFD_CLOEXEC, 3);
    if (out < 0 || dup2(2, 1) < 0) { perror("jnr-hwenc: stdout"); return 70; }
    if (!o.dry && isatty(out)) { fprintf(stderr, "jnr-hwenc: stdout is a terminal; redirect the stream\n"); return 64; }
    atexit(at_exit_audit);

    g_stage = "gst_load";
    if (load_gst() < 0) return finish(70, 1);
    g_stage = "gst_init";
    gerror_t *err = NULL;
    if (!p_gst_init_check(NULL, NULL, &err)) {
        fprintf(stderr, "jnr-hwenc: gst_init failed: %s\n", err && err->message ? err->message : "?");
        return finish(70, 1);
    }
    const int h265 = !strcmp(o.codec, "h265");
    char iframe[400] = "", sink[80];
    size_t k = 0;
#define ADD(...) (k += (size_t)snprintf(iframe + k, sizeof(iframe) - k, __VA_ARGS__)) /* at most nine short items */
    if (o.iframe > 0) ADD(" iframeinterval=%ld", o.iframe);
    if (o.idr > 0) ADD(" idrinterval=%ld", o.idr);
    if (o.profile >= 0) ADD(" profile=%d", o.profile);
    if (o.rate >= 0) ADD(" control-rate=%d", o.rate);
    if (o.peak > 0) ADD(" peak-bitrate=%ld", o.peak);
    if (o.preset >= 0) ADD(" preset-level=%d", o.preset);
    if (o.vbv > 0) ADD(" vbv-size=%ld", o.vbv);
    if (o.twopass) ADD(" EnableTwopassCBR=true");
    if (o.maxperf) ADD(" maxperf-enable=true");
    if (o.framed || o.control_fd >= 0) ADD(" name=enc");
#undef ADD
    if (o.framed) snprintf(sink, sizeof(sink), "fakesink name=out signal-handoffs=true sync=false async=false");
    else snprintf(sink, sizeof(sink), "fdsink fd=%d sync=false", out);
    static pad_t pad;
    int in = 0;
    if (o.width % 8) { /* else the rows of all planes are multiples of 4 bytes */
        const size_t w = (size_t)o.width, h = (size_t)o.height;
        int fds[2];
        pthread_t t;
        pad = !strcmp(o.format, "nv12") ? (pad_t){0, 0, 2, {w, w, 0}, {h, h / 2, 0}}
                                        : (pad_t){0, 0, 3, {w, w / 2, w / 2}, {h, h / 2, h / 2}};
        if (pipe2(fds, O_CLOEXEC)) { perror("jnr-hwenc: pipe"); return finish(70, 1); }
        (void)fcntl(fds[1], F_SETPIPE_SZ, 1 << 20);
        pad.out = fds[1];
        in = fds[0];
        if (!o.dry && (errno = pthread_create(&t, NULL, pad_rows, &pad))) { perror("jnr-hwenc: thread"); return finish(70, 1); }
    }
    char desc[1600];
    snprintf(desc, sizeof(desc),
             "fdsrc fd=%d%s ! rawvideoparse format=%s width=%ld height=%ld framerate=%ld/%ld ! nvvidconv ! "
             "video/x-raw(memory:NVMM),format=%s ! %s bitrate=%ld%s insert-sps-pps=true ! %s ! %s%s",
             in, o.framed ? " blocksize=65536" : "", o.format, o.width, o.height, o.fps_n, o.fps_d, strcmp(o.format, "nv12") ? "I420" : "NV12",
             h265 ? "nvv4l2h265enc" : "nvv4l2h264enc", o.bitrate, iframe, h265 ? "h265parse" : "h264parse",
             !o.framed ? "" : h265 ? "video/x-h265,stream-format=byte-stream,alignment=au ! "
                                   : "video/x-h264,stream-format=byte-stream,alignment=au ! ", sink);
    if (!o.framed || o.audit_end) fprintf(stderr, "JNR_HWENC_PIPELINE=%s\n", desc);
    g_stage = "parse";
    err = NULL;
    void *pipe = p_gst_parse_launch(desc, &err);
    if (!pipe || err) {
        fprintf(stderr, "jnr-hwenc: cannot build the pipeline: %s\n", err && err->message ? err->message : "?");
        return finish(70, 1);
    }
    framed_t framed = {out, 0, 0, NULL, 0};
    void *enc = o.framed || o.control_fd >= 0 ? p_gst_bin_get_by_name(pipe, "enc") : NULL;
    if (o.framed) {
        void *s = p_gst_bin_get_by_name(pipe, "out");
        signal(SIGPIPE, SIG_IGN); /* a reader that has gone is a write error here */
        p_g_signal_connect_data(s, "handoff", (void (*)(void))on_access_unit, &framed, NULL, 0);
        p_gst_object_unref(s);
    }
    void *bus = p_gst_element_get_bus(pipe);
    g_stage = "ready";
    if (p_gst_element_set_state(pipe, ST_READY) == SC_FAILURE) {
        void *m = p_gst_bus_timed_pop_filtered(bus, 0, MSG_ERROR);
        if (m) { report_error(m); p_gst_mini_object_unref(m); }
        fprintf(stderr, "jnr-hwenc: the pipeline cannot reach READY\n");
        return finish(70, 1);
    }
    refuse_if_foreign("after loading the pipeline");
    int rc = 0;
    if (o.dry) {
        g_stage = "dry_run_ready";
        finish(0, 1);
    } else {
        g_stage = "playing";
        if (p_gst_element_set_state(pipe, ST_PLAYING) == SC_FAILURE) rc = 70;
        while (!rc) {
            void *m = p_gst_bus_timed_pop_filtered(bus, o.framed || o.control_fd >= 0 ? 20000000u /* 20 ms */ : UINT64_MAX,
                                                   MSG_EOS | MSG_ERROR);
            if (framed.failed && !m) rc = 70;
            if (!m) { read_control(&o.control_fd, enc); continue; }
            if (p_gst_message_get_structure(m)) { report_error(m); rc = 70; }
            p_gst_mini_object_unref(m);
            break;
        }
        if (rc) {
            void *m = p_gst_bus_timed_pop_filtered(bus, 0, MSG_ERROR);
            if (m) { report_error(m); p_gst_mini_object_unref(m); }
        }
        if (framed.failed && !rc) rc = 70;
        g_stage = rc ? "error" : "eos";
        int late = audit(0);
        finish(rc, o.audit_end || late != 0);
        if (late != 0 && !rc) rc = 65;
    }
    p_gst_element_set_state(pipe, ST_NULL);
    if (enc) p_gst_object_unref(enc);
    p_gst_object_unref(bus);
    p_gst_object_unref(pipe);
    close(out);
    return rc;
}
