/* jnr-jpeg: out-of-process hardware JPEG (NVJPG) for the Nano Reborn editions, R32.7.6 generation.
 *
 * Why: the editions' system NVIDIA stack is L4T R36.4.4. R36 NVJPG encode failed in our tests on the Nano
 * (kernel patch 0144 refuses it), while the R32.7.6 libnvjpeg encodes and
 * decodes through the /dev/nvhost-nvjpg shim (kernel patch 0060). R32 and R36 have many library file names in common
 * but belong to different driver generations, so R32 runs here, in its own process, and talks only through stdin/stdout.
 * The GStreamer elements nvjpegenc/nvjpegdec (gstjnrnvjpeg.c) start this program; they contain no NVIDIA code themselves.
 *
 * Isolation:
 *   - DT_RPATH /opt/nvidia-gfx-r32/current/lib (not RUNPATH);
 *   - must run as `/lib/ld-linux-aarch64.so.1 --inhibit-cache --argv0 jnr-jpeg <SELF>` with a clean environment
 *     (JNR_JPEG_LOADER=inhibit-cache, no LD_* variable); otherwise it refuses with exit 66 (it does not re-exec:
 *     its R32 libraries are already loaded at that point, so the caller must start it correctly);
 *   - one-generation maps guard: exit 65 if any R36/edition NVIDIA object, or any NVIDIA-family library outside
 *     /opt/nvidia-gfx-r32, is mapped (checked at start and before every reply);
 *   - fd 1 is pointed at stderr from .preinit_array, before any library constructor runs; replies go to a private
 *     duplicate of the original stdout.
 *
 * Protocol (native little-endian u32 words):
 *   hello (helper -> caller, once):   'JRS1' 0 0 0 0 0
 *   request:  'JRQ1' op w h quality len, then len bytes; op 1 = encode I420 (len = w*h + 2*(w/2*h/2), even w/h),
 *             op 2 = decode JPEG (w/h/quality ignored)
 *   reply:    'JRS1' status w h format len, then len bytes; status 0 ok, else an error code (no payload);
 *             encode: format 0, payload = the JPEG;
 *             decode: format 1 = I420, 2 = Y42B, 3 = Y444, 4 = GRAY8, payload = u32 nplanes, nplanes x (u32 row
 *             bytes, u32 rows), then the planes packed (no stride padding)
 * EOF on stdin ends the program with exit 0. Exit codes: 64 usage, 65 refused (foreign generation), 66 not started
 * through the private loader, 70 I/O error.
 */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <malloc.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <linux/videodev2.h>

#include "NvJpegEncoder.h"

#define R32_PREFIX "/opt/nvidia-gfx-r32"
#define SELF R32_PREFIX "/libexec/jnr-jpeg"
#define LOADER "/lib/ld-linux-aarch64.so.1"
#define MAGIC_RQ 0x3151524au /* "JRQ1" */
#define MAGIC_RS 0x3153524au /* "JRS1" */
#define MAX_DIM 16384
#define MAX_PAYLOAD (64u << 20)

static int g_out = -1;

static void preinit_stdout(int, char **, char **) {
    g_out = fcntl(1, F_DUPFD_CLOEXEC, 3);
    dup2(2, 1);
}
__attribute__((section(".preinit_array"), used)) static void (*const jnr_preinit)(int, char **, char **) = preinit_stdout;

static const char *const R36_ROOTS[] = {
    "/opt/nvidia/", "/opt/nvidia-gfx-r36/", "/opt/nvidia-full", "/opt/nvidia-modern", "/opt/nano-reborn/sdk-kit/r36",
    "/opt/jnr-gnome-nv/", "/usr/local/cuda", "/usr/lib/aarch64-linux-gnu/tegra", "/usr/lib/aarch64-linux-gnu/nvidia/",
    NULL};
static const char *const NV_FAMILY[] = {"libnv", "libcuda", "libcudart", "libcudnn", "libcublas", "libEGL_nvidia",
                                        "libGLX_nvidia", "libGLESv2_nvidia", "libtegra", "libv4l2_nv", "libgstnv", NULL};

static int starts(const char *s, const char *p) { return strncmp(s, p, strlen(p)) == 0; }

/* number of mapped files that are foreign to the R32 generation; -1 if maps cannot be read */
static int foreign_mapped(int verbose) {
    FILE *f = fopen("/proc/self/maps", "re");
    if (!f) return -1;
    char line[PATH_MAX + 256];
    int n = 0;
    while (fgets(line, sizeof line, f)) {
        char *p = strchr(line, '/');
        if (!p) continue;
        p[strcspn(p, "\n")] = 0;
        if (starts(p, R32_PREFIX "/")) continue;
        int bad = 0;
        for (int i = 0; R36_ROOTS[i] && !bad; i++) bad = starts(p, R36_ROOTS[i]);
        const char *b = strrchr(p, '/');
        b = b ? b + 1 : p;
        for (int i = 0; NV_FAMILY[i] && !bad; i++) bad = starts(b, NV_FAMILY[i]);
        if (!bad && strstr(b, "nvidia")) bad = 1;
        if (bad) {
            n++;
            if (verbose) fprintf(stderr, "jnr-jpeg: foreign NVIDIA object mapped: %s\n", p);
        }
    }
    fclose(f);
    return n;
}

static int under_private_loader(void) {
    char exe[PATH_MAX], want[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
    if (n <= 0 || !realpath(LOADER, want)) return 0;
    exe[n] = 0;
    if (strcmp(exe, want)) return 0;
    static char buf[8192];
    int fd = open("/proc/self/cmdline", O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    ssize_t len = read(fd, buf, sizeof buf - 1);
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

extern char **environ;
static int env_clean(void) {
    const char *m = getenv("JNR_JPEG_LOADER");
    if (!m || strcmp(m, "inhibit-cache")) return 0;
    for (char **e = environ; e && *e; e++)
        if (!strncmp(*e, "LD_", 3)) return 0;
    return 1;
}

static int rd(void *p, size_t n) { /* 1 ok, 0 clean EOF at start, -1 error */
    size_t got = 0;
    while (got < n) {
        ssize_t r = read(0, (char *)p + got, n - got);
        if (r == 0) return got ? -1 : 0;
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        got += (size_t)r;
    }
    return 1;
}

static int wr(const void *p, size_t n) {
    size_t put = 0;
    while (put < n) {
        ssize_t r = write(g_out, (const char *)p + put, n - put);
        if (r < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        put += (size_t)r;
    }
    return 0;
}

static int reply(uint32_t status, uint32_t w, uint32_t h, uint32_t fmt, const void *data, uint32_t len) {
    /* one-generation guard before any result leaves the process (libraries dlopen()ed during a job count) */
    if (foreign_mapped(1) != 0) exit(65);
    uint32_t hd[6] = {MAGIC_RS, status, w, h, fmt, data ? len : 0};
    if (wr(hd, sizeof hd)) return -1;
    return data && len ? wr(data, len) : 0;
}

static NvJPEGEncoder *g_enc;

static int do_encode(uint32_t w, uint32_t h, uint32_t q, unsigned char *in, uint32_t len) {
    if (!w || !h || w > MAX_DIM || h > MAX_DIM || (w & 1) || (h & 1) ||
        len != w * h + 2 * ((w / 2) * (h / 2)) || q > 100)
        return reply(EINVAL, w, h, 0, NULL, 0);
    if (!g_enc && !(g_enc = NvJPEGEncoder::createJPEGEncoder("jnr-jpegenc")))
        return reply(ENODEV, w, h, 0, NULL, 0);
    NvBuffer buffer(V4L2_PIX_FMT_YUV420M, w, h, 0);
    if (buffer.allocateMemory()) return reply(ENOMEM, w, h, 0, NULL, 0);
    unsigned char *src = in;
    for (uint32_t i = 0; i < buffer.n_planes; i++) {
        NvBuffer::NvBufferPlane &pl = buffer.planes[i];
        uint32_t row = pl.fmt.bytesperpixel * pl.fmt.width;
        for (uint32_t j = 0; j < pl.fmt.height; j++, src += row)
            memcpy(pl.data + (size_t)j * pl.fmt.stride, src, row);
        pl.bytesused = pl.fmt.stride * pl.fmt.height;
    }
    unsigned long out_size = (unsigned long)len + (1u << 16);
    unsigned char *out = (unsigned char *)malloc(out_size);
    if (!out) return reply(ENOMEM, w, h, 0, NULL, 0);
    int ret = g_enc->encodeFromBuffer(buffer, JCS_YCbCr, &out, out_size, (int)q);
    int r = ret < 0 ? reply(EIO, w, h, 0, NULL, 0) : reply(0, w, h, 0, out, (uint32_t)out_size);
    free(out);
    return r;
}

/* ---- decoder: libjpeg calls of our own instead of the sample class NvJPEGDecoder. With 4:2:2 files that class writes
 * only every second chroma row, and for grey files it gives 4:4:4 with chroma that nobody has written. libjpeg's default error
 * handler ends the process; here a broken file is one error reply. */
struct decode_error {
    struct jpeg_error_mgr mgr;
    jmp_buf env;
};
static struct decode_error g_derr;
static struct jpeg_decompress_struct g_dinfo;
static int g_dready;
static unsigned char *g_frame, *g_spare; /* freed at the next decode when libjpeg gives up in the middle of one */

static void decode_failed(j_common_ptr c) {
    (*c->err->output_message)(c);
    longjmp(g_derr.env, 1);
}

static int do_decode(unsigned char *in, uint32_t len) {
    struct jpeg_decompress_struct *c = &g_dinfo;
    uint32_t fmt, n, bytes[3], rows[3], w, h;
    size_t total, at;
    unsigned char *plane[3];
    if (setjmp(g_derr.env)) {
        if (g_dready) jpeg_destroy_decompress(c);
        g_dready = 0;
        return reply(EIO, 0, 0, 0, NULL, 0);
    }
    free(g_frame);
    free(g_spare);
    g_frame = g_spare = NULL;
    if (!g_dready) {
        memset(c, 0, sizeof *c);
        memset(&g_derr.mgr, 0, sizeof g_derr.mgr);
        c->err = jpeg_std_error(&g_derr.mgr);
        g_derr.mgr.error_exit = decode_failed;
        jpeg_create_decompress(c);
        g_dready = 1;
    }
    jpeg_mem_src(c, in, len);
    if (jpeg_read_header(c, TRUE) != JPEG_HEADER_OK) decode_failed((j_common_ptr)c);
    w = c->image_width;
    h = c->image_height;
    n = (uint32_t)c->num_components;
    const jpeg_component_info *k = c->comp_info;
    fmt = 0;
    if (n == 1) {
        fmt = 4;
    } else if (n == 3 && c->jpeg_color_space == JCS_YCbCr && k[1].h_samp_factor == 1 && k[1].v_samp_factor == 1 &&
               k[2].h_samp_factor == 1 && k[2].v_samp_factor == 1) {
        if (k[0].h_samp_factor == 2 && k[0].v_samp_factor == 2) fmt = 1;
        if (k[0].h_samp_factor == 2 && k[0].v_samp_factor == 1) fmt = 2;
        if (k[0].h_samp_factor == 1 && k[0].v_samp_factor == 1) fmt = 3;
    }
    if (!fmt || w > MAX_DIM || h > MAX_DIM) {
        fprintf(stderr, "jnr-jpeg: JPEG with %u components, first one %dx%d, is not supported\n", n, k[0].h_samp_factor,
                k[0].v_samp_factor);
        jpeg_abort_decompress(c);
        return reply(ENOTSUP, w, h, 0, NULL, 0);
    }
    /* the settings of the sample class */
    c->do_fancy_upsampling = FALSE;
    c->do_block_smoothing = FALSE;
    c->out_color_space = c->jpeg_color_space;
    c->dct_method = JDCT_FASTEST;
    c->bMeasure_ImageProcessTime = FALSE;
    c->raw_data_out = TRUE;
    jpeg_start_decompress(c);

    at = 4 + 8 * (size_t)n;
    total = at;
    for (uint32_t i = 0; i < n; i++) {
        bytes[i] = i && fmt != 3 ? (w + 1) / 2 : w;
        rows[i] = i && fmt == 1 ? (h + 1) / 2 : h;
        total += (size_t)bytes[i] * rows[i];
    }
    if (total > MAX_PAYLOAD) {
        jpeg_abort_decompress(c);
        return reply(EFBIG, w, h, 0, NULL, 0);
    }
    /* libjpeg writes whole blocks: a row of our plane takes them only when its size is a multiple of 32 (the row size that the
     * sample class uses); otherwise, and below the picture, the rows go to spare memory first */
    const uint32_t lines = (uint32_t)c->max_v_samp_factor * DCTSIZE, wide = ((w + 31) & ~31u) + 32;
    unsigned char *row[3][4 * DCTSIZE], **scan[3] = {row[0], row[1], row[2]};
    g_frame = (unsigned char *)malloc(total);
    g_spare = (unsigned char *)malloc((size_t)3 * lines * wide);
    if (!g_frame || !g_spare || lines > 4 * DCTSIZE) {
        jpeg_abort_decompress(c);
        return reply(ENOMEM, w, h, 0, NULL, 0);
    }
    uint32_t *hdr = (uint32_t *)g_frame;
    hdr[0] = n;
    for (uint32_t i = 0; i < n; i++) {
        hdr[1 + 2 * i] = bytes[i];
        hdr[2 + 2 * i] = rows[i];
        plane[i] = g_frame + at;
        at += (size_t)bytes[i] * rows[i];
    }
    uint32_t done[3] = {0, 0, 0};
    /* NVIDIA's libjpeg does not set output_scanline back for the second picture: count the rows here */
    for (uint32_t y = 0; y < h; y += lines) {
        for (uint32_t i = 0; i < 3; i++)
            for (uint32_t j = 0; j < lines; j++) {
                const int direct = i < n && bytes[i] % 32 == 0 && done[i] + j < rows[i] && j < (uint32_t)k[i].v_samp_factor * DCTSIZE;
                row[i][j] = direct ? plane[i] + (size_t)(done[i] + j) * bytes[i] : g_spare + ((size_t)i * lines + j) * wide;
            }
        if (!jpeg_read_raw_data(c, scan, lines)) {
            fprintf(stderr, "jnr-jpeg: libjpeg gave no rows\n");
            jpeg_abort_decompress(c);
            return reply(EIO, 0, 0, 0, NULL, 0);
        }
        for (uint32_t i = 0; i < n; i++) {
            const uint32_t got = (uint32_t)k[i].v_samp_factor * DCTSIZE;
            for (uint32_t j = 0; bytes[i] % 32 && j < got && done[i] + j < rows[i]; j++)
                memcpy(plane[i] + (size_t)(done[i] + j) * bytes[i], row[i][j], bytes[i]);
            done[i] += got;
        }
    }
    jpeg_finish_decompress(c);
    return reply(0, w, h, fmt, g_frame, (uint32_t)total);
}

int main(int argc, char **argv) {
    (void)argv;
    if (argc != 1) {
        fprintf(stderr, "jnr-jpeg: no arguments; started by the nvjpegenc/nvjpegdec GStreamer elements\n");
        return 64;
    }
    if (g_out < 0) return 70;
    if (!under_private_loader() || !env_clean()) {
        fprintf(stderr, "jnr-jpeg: must run as %s --inhibit-cache --argv0 jnr-jpeg %s with JNR_JPEG_LOADER=inhibit-cache "
                        "and no LD_* variable\n", LOADER, SELF);
        return 66;
    }
    if (foreign_mapped(1) != 0) return 65;
    /* keep the memory of a frame for the next one: new pages for its 3 MB (1080p) cost about 3 ms per buffer on the Nano */
    mallopt(M_MMAP_THRESHOLD, 32 << 20);
    mallopt(M_TRIM_THRESHOLD, 128 << 20);
    if (reply(0, 0, 0, 0, NULL, 0)) return 70;
    for (;;) {
        uint32_t hd[6];
        int r = rd(hd, sizeof hd);
        if (r == 0) break;
        if (r < 0 || hd[0] != MAGIC_RQ || hd[5] > MAX_PAYLOAD) return 70;
        unsigned char *in = (unsigned char *)malloc(hd[5] ? hd[5] : 1);
        if (!in || rd(in, hd[5]) != 1) return 70;
        int e = hd[1] == 1 ? do_encode(hd[2], hd[3], hd[4], in, hd[5])
              : hd[1] == 2 ? do_decode(in, hd[5]) : reply(EINVAL, 0, 0, 0, NULL, 0);
        free(in);
        if (e) return 70;
    }
    delete g_enc;
    if (g_dready) jpeg_destroy_decompress(&g_dinfo);
    return 0;
}
