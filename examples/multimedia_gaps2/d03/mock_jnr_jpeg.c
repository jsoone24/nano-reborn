/* Protocol test on a PC only: a software (libjpeg) stand-in for jnr-jpeg that speaks the same protocol and applies the
 * same start-up checks (private loader command line, JNR_JPEG_LOADER, no LD_*), so the GStreamer plugin's helper
 * start, framing, stride handling and caps negotiation can be tested without NVJPG. Not shipped. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <jpeglib.h>

#ifndef SELF
#error "-DSELF=\"/abs/path/mock\""
#endif
#ifndef LOADER
#define LOADER "/lib64/ld-linux-x86-64.so.2"
#endif
#define MAGIC_RQ 0x3151524au
#define MAGIC_RS 0x3153524au
static int g_out = 1;
extern char **environ;

static int rd(void *p, size_t n) {
    size_t g = 0;
    while (g < n) {
        ssize_t r = read(0, (char *)p + g, n - g);
        if (r == 0) return g ? -1 : 0;
        if (r < 0) { if (errno == EINTR) continue; return -1; }
        g += (size_t)r;
    }
    return 1;
}
static int wr(const void *p, size_t n) {
    size_t g = 0;
    while (g < n) {
        ssize_t r = write(g_out, (const char *)p + g, n - g);
        if (r < 0) { if (errno == EINTR) continue; return -1; }
        g += (size_t)r;
    }
    return 0;
}
static int reply(uint32_t st, uint32_t w, uint32_t h, uint32_t f, const void *d, uint32_t len) {
    uint32_t hd[6] = {MAGIC_RS, st, w, h, f, d ? len : 0};
    return wr(hd, sizeof hd) || (d && len && wr(d, len));
}
static int ok_start(int argc, char **argv) {
    char exe[PATH_MAX], want[PATH_MAX];
    ssize_t n = readlink("/proc/self/exe", exe, sizeof exe - 1);
    if (n <= 0 || !realpath(LOADER, want)) return 0;
    exe[n] = 0;
    char cmd[8192];
    int fd = open("/proc/self/cmdline", O_RDONLY);
    ssize_t len = fd >= 0 ? read(fd, cmd, sizeof cmd - 1) : -1;
    if (fd >= 0) close(fd);
    if (len <= 0) return 0;
    cmd[len] = 0;
    const char *a[5]; char *p = cmd;
    for (int i = 0; i < 5; i++) { if (p >= cmd + len) return 0; a[i] = p; p += strlen(p) + 1; }
    const char *m = getenv("JNR_JPEG_LOADER");
    for (char **e = environ; e && *e; e++) if (!strncmp(*e, "LD_", 3)) return 0;
    (void)argc; (void)argv;
    return !strcmp(exe, want) && !strcmp(a[1], "--inhibit-cache") && !strcmp(a[2], "--argv0") && !strcmp(a[4], SELF) &&
           m && !strcmp(m, "inhibit-cache");
}

static int encode(uint32_t w, uint32_t h, uint32_t q, unsigned char *in, uint32_t len) {
    if (!w || !h || (w & 1) || (h & 1) || len != w * h + 2 * ((w / 2) * (h / 2))) return reply(EINVAL, w, h, 0, NULL, 0);
    struct jpeg_compress_struct c; struct jpeg_error_mgr e;
    unsigned char *out = NULL; unsigned long outlen = 0;
    c.err = jpeg_std_error(&e);
    jpeg_create_compress(&c);
    jpeg_mem_dest(&c, &out, &outlen);
    c.image_width = w; c.image_height = h; c.input_components = 3; c.in_color_space = JCS_YCbCr;
    jpeg_set_defaults(&c);
    jpeg_set_quality(&c, (int)q, TRUE);
    jpeg_start_compress(&c, TRUE);
    unsigned char *row = malloc(3 * (size_t)w), *Y = in, *U = in + w * h, *V = U + (w / 2) * (h / 2);
    while (c.next_scanline < h) {
        uint32_t y = c.next_scanline;
        for (uint32_t x = 0; x < w; x++) {
            row[3 * x] = Y[y * w + x];
            row[3 * x + 1] = U[(y / 2) * (w / 2) + x / 2];
            row[3 * x + 2] = V[(y / 2) * (w / 2) + x / 2];
        }
        JSAMPROW r = row;
        jpeg_write_scanlines(&c, &r, 1);
    }
    jpeg_finish_compress(&c);
    jpeg_destroy_compress(&c);
    free(row);
    int rr = reply(0, w, h, 0, out, (uint32_t)outlen);
    free(out);
    return rr;
}

static jmp_buf g_bad;
static void bad_jpeg(j_common_ptr c) { (void)c; longjmp(g_bad, 1); }
static void no_message(j_common_ptr c) { (void)c; }

/* the planes of the JPEG as they are stored: 4:2:0, 4:2:2, 4:4:4 or grey; EIO for a broken file, as jnr-jpeg answers */
static int decode(unsigned char *in, uint32_t len) {
    struct jpeg_decompress_struct d; struct jpeg_error_mgr e;
    unsigned char *volatile out = NULL;
    d.err = jpeg_std_error(&e);
    e.error_exit = bad_jpeg;
    e.output_message = no_message;
    jpeg_create_decompress(&d);
    if (setjmp(g_bad)) {
        jpeg_destroy_decompress(&d);
        free(out);
        return reply(EIO, 0, 0, 0, NULL, 0);
    }
    jpeg_mem_src(&d, in, len);
    jpeg_read_header(&d, TRUE);
    d.raw_data_out = TRUE;
    jpeg_start_decompress(&d);
    uint32_t w = d.output_width, h = d.output_height, n = (uint32_t)d.num_components, hs = (uint32_t)d.max_h_samp_factor,
             vs = (uint32_t)d.max_v_samp_factor, fmt = n == 1 ? 4 : hs == 1 ? 3 : vs == 1 ? 2 : 1;
    uint32_t pw[3], ph[3];
    size_t total = 4 + 8 * (size_t)n;
    for (uint32_t i = 0; i < n; i++) {
        pw[i] = i ? (w + hs - 1) / hs : w;
        ph[i] = i ? (h + vs - 1) / vs : h;
        total += (size_t)pw[i] * ph[i];
    }
    out = calloc(1, total);
    uint32_t *hd = (uint32_t *)out;
    hd[0] = n;
    unsigned char *pl[3], *p = out + 4 + 8 * n;
    static unsigned char line[3][32][8192];
    JSAMPROW rows[3][32];
    JSAMPARRAY arr[3];
    for (uint32_t i = 0; i < n; i++) {
        hd[1 + 2 * i] = pw[i];
        hd[2 + 2 * i] = ph[i];
        pl[i] = p;
        p += (size_t)pw[i] * ph[i];
        arr[i] = rows[i];
        for (int k = 0; k < 32; k++) rows[i][k] = line[i][k];
    }
    while (d.output_scanline < h) {
        uint32_t y0 = d.output_scanline;
        jpeg_read_raw_data(&d, arr, vs * 8);
        for (uint32_t i = 0; i < n; i++) {
            uint32_t base = i ? y0 / vs : y0, cnt = i ? 8 : vs * 8;
            for (uint32_t k = 0; k < cnt && base + k < ph[i]; k++) memcpy(pl[i] + (size_t)(base + k) * pw[i], line[i][k], pw[i]);
        }
    }
    jpeg_finish_decompress(&d);
    jpeg_destroy_decompress(&d);
    int rr = reply(0, w, h, fmt, out, (uint32_t)total);
    free(out);
    return rr;
}

/* test of the plugin's time limit: the plugin passes HOME on, and a file there makes the mock hang */
static void hang_if(const char *name) {
    char p[PATH_MAX];
    snprintf(p, sizeof p, "%s/%s", getenv("HOME") ? getenv("HOME") : "", name);
    while (!access(p, F_OK)) sleep(1);
}

int main(int argc, char **argv) {
    g_out = dup(1);
    dup2(2, 1);
    if (!ok_start(argc, argv)) { fprintf(stderr, "mock-jnr-jpeg: not started through the private loader\n"); return 66; }
    hang_if("hang-start");
    if (reply(0, 0, 0, 0, NULL, 0)) return 70;
    for (;;) {
        uint32_t hd[6];
        int r = rd(hd, sizeof hd);
        if (!r) return 0;
        if (r < 0 || hd[0] != MAGIC_RQ) return 70;
        hang_if("hang-frame");
        unsigned char *in = malloc(hd[5] ? hd[5] : 1);
        if (rd(in, hd[5]) != 1 && hd[5]) return 70;
        int e = hd[1] == 1 ? encode(hd[2], hd[3], hd[4], in, hd[5]) : hd[1] == 2 ? decode(in, hd[5]) : reply(EINVAL, 0, 0, 0, NULL, 0);
        free(in);
        if (e) return 70;
    }
}
