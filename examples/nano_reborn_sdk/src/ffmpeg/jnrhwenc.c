/* SPDX-License-Identifier: LGPL-2.1-or-later */
/* Copyright (c) 2026 Nano Reborn contributors */
/*
 * h264_jnrhwenc / hevc_jnrhwenc: FFmpeg encoders that hand raw frames to the Nano Reborn out-of-process R32
 * hardware encoder jnr-hwenc and return its elementary stream as packets.
 *
 * Why: on the T210 editions R36 NVENC is not used (it failed in our test on the Nano).  Hardware encode
 * is the R32.7.6 video stack, which may only be loaded in its own process (R32 and R36 share about 100 SONAMEs with
 * different ABIs).  jnr-hwenc is that process.  This encoder starts it with posix_spawn, writes tightly packed
 * I420/NV12 frames to its stdin and parses its H.264/H.265 byte stream (SPS/PPS(/VPS) before every IDR) from its
 * stdout with libavcodec's own parser into one packet per access unit.  No NVIDIA library is loaded into the FFmpeg
 * process by this file.
 *
 *   ffmpeg -i in.mkv -c:v h264_jnrhwenc -b:v 8M out.mp4
 *
 * Options: -b (bit rate, default 4M), -g (IDR interval; default: the encoder's own), the private option jnr_hwenc
 * (the program, default /usr/local/bin/jnr-hwenc).  Input: yuv420p or nv12, even width/height 32..4096.
 *
 * Timestamps: jnr-hwenc emits exactly one access unit per input frame, in input order (no B-frames), so packet
 * pts = dts = the pts of the matching input frame.  More access units than frames is an error.
 * Global header (mp4, mkv, ...): extradata is the parameter-set NAL units of a one-frame probe encode with the same
 * settings, made at init (a second, short jnr-hwenc run).
 * stdin of the child is a socketpair end, so a dead child gives EPIPE (send with MSG_NOSIGNAL), never SIGPIPE.
 *
 * This file is part of the Nano Reborn SDK kit (LGPL-2.1-or-later, as FFmpeg).
 */
#define _GNU_SOURCE     /* pipe2, O_CLOEXEC: FFmpeg compiles with -D_XOPEN_SOURCE=600 */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#include "libavutil/avassert.h"
#include "libavutil/fifo.h"
#include "libavutil/imgutils.h"
#include "libavutil/mem.h"
#include "libavutil/opt.h"
#include "libavutil/time.h"

#include "avcodec.h"
#include "codec_internal.h"
#include "encode.h"

#define JNR_READ_CHUNK (1 << 16)
#define JNR_POLL_MS 1000

typedef struct JnrHwencContext {
    const AVClass *class;
    char *program;
    pid_t pid;
    int wfd;                     /* our end of the child's stdin (socketpair, non-blocking) */
    int rfd;                     /* our end of the child's stdout (pipe, non-blocking) */
    int eof_in, eof_out, status_done;
    int exit_status;
    uint8_t *wbuf;               /* one serialized frame */
    size_t frame_size, wlen, woff;
    AVFrame *frame;
    AVFifo *pts;                 /* int64_t: pts of the frames sent, in order */
    AVFifo *pkts;                /* AVPacket *: parsed access units not yet returned */
    AVCodecParserContext *parser;
    AVCodecContext *pavctx;      /* parser context only */
    int64_t frames_in, aus_out;
    const char *codec_arg, *format_arg;
} JnrHwencContext;

static int set_nonblock(int fd)
{
    int fl = fcntl(fd, F_GETFL);
    return fl < 0 ? -1 : fcntl(fd, F_SETFL, fl | O_NONBLOCK);
}

static int spawn_child(AVCodecContext *avctx, pid_t *pid, int *wfd, int *rfd)
{
    JnrHwencContext *s = avctx->priv_data;
    char w[16], h[16], fps[48], br[24], gop[24];
    char *argv[20];
    int n = 0, sv[2] = { -1, -1 }, po[2] = { -1, -1 }, err;
    posix_spawn_file_actions_t fa;
    AVRational fr = avctx->framerate.num > 0 && avctx->framerate.den > 0 ? avctx->framerate
                                                                           : av_inv_q(avctx->time_base);

    if (fr.num <= 0 || fr.den <= 0) {
        av_log(avctx, AV_LOG_ERROR, "no frame rate (set -r or the time base)\n");
        return AVERROR(EINVAL);
    }
    snprintf(w, sizeof(w), "%d", avctx->width);
    snprintf(h, sizeof(h), "%d", avctx->height);
    snprintf(fps, sizeof(fps), "%d/%d", fr.num, fr.den);
    snprintf(br, sizeof(br), "%"PRId64, avctx->bit_rate > 0 ? avctx->bit_rate : (int64_t)4000000);
    argv[n++] = s->program;
    argv[n++] = (char *)"--codec";  argv[n++] = (char *)s->codec_arg;
    argv[n++] = (char *)"--width";  argv[n++] = w;
    argv[n++] = (char *)"--height"; argv[n++] = h;
    argv[n++] = (char *)"--fps";    argv[n++] = fps;
    argv[n++] = (char *)"--format"; argv[n++] = (char *)s->format_arg;
    argv[n++] = (char *)"--bitrate"; argv[n++] = br;
    if (avctx->gop_size > 0) {
        snprintf(gop, sizeof(gop), "%d", avctx->gop_size);
        argv[n++] = (char *)"--iframeinterval"; argv[n++] = gop;
    }
    argv[n] = NULL;

    if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, sv) < 0 || pipe2(po, O_CLOEXEC) < 0) {
        err = AVERROR(errno);
        goto fail;
    }
    if ((err = posix_spawn_file_actions_init(&fa))) {
        err = AVERROR(err);
        goto fail;
    }
    /* dup2 clears FD_CLOEXEC on 0 and 1; every other descriptor of ours is close-on-exec */
    posix_spawn_file_actions_adddup2(&fa, sv[1], 0);
    posix_spawn_file_actions_adddup2(&fa, po[1], 1);
    err = strchr(s->program, '/') ? posix_spawn(pid, s->program, &fa, NULL, argv, environ)
                                  : posix_spawnp(pid, s->program, &fa, NULL, argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    if (err) {
        av_log(avctx, AV_LOG_ERROR, "cannot start %s: %s\n", s->program, strerror(err));
        err = AVERROR(err);
        goto fail;
    }
    close(sv[1]);
    close(po[1]);
    if (set_nonblock(sv[0]) < 0 || set_nonblock(po[0]) < 0) {
        err = AVERROR(errno);
        close(sv[0]);
        close(po[0]);
        kill(*pid, SIGTERM);
        waitpid(*pid, NULL, 0);
        *pid = 0;
        return err;
    }
    *wfd = sv[0];
    *rfd = po[0];
    av_log(avctx, AV_LOG_VERBOSE, "started %s (pid %d) --codec %s %sx%s fps %s format %s bitrate %s\n",
           s->program, (int)*pid, s->codec_arg, w, h, fps, s->format_arg, br);
    return 0;
fail:
    for (int i = 0; i < 2; i++) {
        if (sv[i] >= 0) close(sv[i]);
        if (po[i] >= 0) close(po[i]);
    }
    *pid = 0;
    return err;
}

static int report_status(AVCodecContext *avctx, int st)
{
    JnrHwencContext *s = avctx->priv_data;
    if (WIFEXITED(st) && WEXITSTATUS(st) == 0)
        return 0;
    if (WIFEXITED(st))
        av_log(avctx, AV_LOG_ERROR, "%s exited with status %d (64 usage, 65 refused, 66 bundle missing, "
               "70 pipeline error)\n", s->program, WEXITSTATUS(st));
    else if (WIFSIGNALED(st))
        av_log(avctx, AV_LOG_ERROR, "%s was killed by signal %d\n", s->program, WTERMSIG(st));
    return AVERROR_EXTERNAL;
}

static int wait_child(AVCodecContext *avctx, pid_t pid, int *status)
{
    pid_t r;
    do
        r = waitpid(pid, status, 0);
    while (r < 0 && errno == EINTR);
    if (r < 0) {
        av_log(avctx, AV_LOG_ERROR, "waitpid: %s\n", strerror(errno));
        return AVERROR(errno);
    }
    return report_status(avctx, *status);
}

static void serialize(JnrHwencContext *s, const AVFrame *f, int w, int h, enum AVPixelFormat fmt)
{
    uint8_t *d = s->wbuf;
    int cw = w / 2, ch = h / 2;
    for (int y = 0; y < h; y++, d += w)
        memcpy(d, f->data[0] + (ptrdiff_t)y * f->linesize[0], w);
    if (fmt == AV_PIX_FMT_NV12) {
        for (int y = 0; y < ch; y++, d += w)
            memcpy(d, f->data[1] + (ptrdiff_t)y * f->linesize[1], w);
    } else {
        for (int p = 1; p <= 2; p++)
            for (int y = 0; y < ch; y++, d += cw)
                memcpy(d, f->data[p] + (ptrdiff_t)y * f->linesize[p], cw);
    }
    s->wlen = s->frame_size;
    s->woff = 0;
}

/* Parameter-set NAL units (H.264 SPS/PPS, HEVC VPS/SPS/PPS) of an Annex-B stream, with 4-byte start codes. */
static int param_sets(enum AVCodecID id, const uint8_t *b, size_t n, uint8_t **out, int *out_size)
{
    size_t i = 0, cap = 0, len = 0;
    uint8_t *o = NULL;
    while (i + 3 <= n) {
        size_t start, end;
        if (!(b[i] == 0 && b[i + 1] == 0 && b[i + 2] == 1)) {
            i++;
            continue;
        }
        start = i + 3;
        end = start;
        while (end + 3 <= n && !(b[end] == 0 && b[end + 1] == 0 && (b[end + 2] == 1 || (b[end + 2] == 0 && end + 3 < n && b[end + 3] == 1))))
            end++;
        if (end + 3 > n)
            end = n;
        if (start < end) {
            int t = id == AV_CODEC_ID_H264 ? (b[start] & 0x1f) : ((b[start] >> 1) & 0x3f);
            int keep = id == AV_CODEC_ID_H264 ? (t == 7 || t == 8) : (t == 32 || t == 33 || t == 34);
            if (keep) {
                size_t need = len + 4 + (end - start) + AV_INPUT_BUFFER_PADDING_SIZE;
                if (need > cap) {
                    uint8_t *q = av_realloc(o, need * 2);
                    if (!q) {
                        av_free(o);
                        return AVERROR(ENOMEM);
                    }
                    o = q;
                    cap = need * 2;
                }
                memcpy(o + len, "\0\0\0\1", 4);
                memcpy(o + len + 4, b + start, end - start);
                len += 4 + (end - start);
            }
        }
        i = end;
    }
    if (!len)
        return AVERROR_INVALIDDATA;
    memset(o + len, 0, AV_INPUT_BUFFER_PADDING_SIZE);
    *out = o;
    *out_size = len;
    return 0;
}

/* Global header: one mid-grey frame through a separate jnr-hwenc run with the same settings. */
static int probe_extradata(AVCodecContext *avctx)
{
    JnrHwencContext *s = avctx->priv_data;
    pid_t pid;
    int wfd, rfd, ret, wst, rc;
    size_t off = 0, n = 0, cap = 0;
    uint8_t *es = NULL;
    uint8_t *frame = av_malloc(s->frame_size);

    if (!frame)
        return AVERROR(ENOMEM);
    memset(frame, 16, (size_t)avctx->width * avctx->height);
    memset(frame + (size_t)avctx->width * avctx->height, 128, s->frame_size - (size_t)avctx->width * avctx->height);
    if ((ret = spawn_child(avctx, &pid, &wfd, &rfd)) < 0) {
        av_free(frame);
        return ret;
    }
    for (;;) {
        struct pollfd p[2] = { { wfd, POLLOUT, 0 }, { rfd, POLLIN, 0 } };
        int np = wfd >= 0 ? 2 : 1;
        struct pollfd *pp = wfd >= 0 ? p : p + 1;
        if (poll(pp, np, JNR_POLL_MS) < 0 && errno != EINTR) {
            ret = AVERROR(errno);
            break;
        }
        if (wfd >= 0 && (p[0].revents & (POLLOUT | POLLERR | POLLHUP))) {
            ssize_t k = send(wfd, frame + off, s->frame_size - off, MSG_NOSIGNAL);
            if (k > 0)
                off += k;
            if ((k < 0 && errno != EAGAIN && errno != EINTR) || off == s->frame_size) {
                close(wfd);
                wfd = -1;
            }
        }
        if (p[1].revents & (POLLIN | POLLERR | POLLHUP)) {
            ssize_t k;
            if (cap - n < JNR_READ_CHUNK) {
                uint8_t *q = av_realloc(es, cap + JNR_READ_CHUNK);
                if (!q) {
                    ret = AVERROR(ENOMEM);
                    break;
                }
                es = q;
                cap += JNR_READ_CHUNK;
            }
            k = read(rfd, es + n, cap - n);
            if (k > 0)
                n += k;
            else if (k == 0 || (errno != EAGAIN && errno != EINTR)) {
                ret = 0;
                break;
            }
        }
    }
    if (wfd >= 0)
        close(wfd);
    close(rfd);
    av_free(frame);
    rc = wait_child(avctx, pid, &wst);
    if (ret == 0 && rc < 0)
        ret = rc;
    if (ret == 0) {
        ret = param_sets(avctx->codec_id, es, n, &avctx->extradata, &avctx->extradata_size);
        if (ret < 0)
            av_log(avctx, AV_LOG_ERROR, "no parameter sets in the probe encode (%zu bytes)\n", n);
        else
            av_log(avctx, AV_LOG_VERBOSE, "extradata: %d bytes of parameter sets from a one-frame probe encode\n",
                   avctx->extradata_size);
    }
    av_free(es);
    return ret;
}

static av_cold int jnr_init(AVCodecContext *avctx)
{
    JnrHwencContext *s = avctx->priv_data;
    int ret;

    s->wfd = s->rfd = -1;
    s->codec_arg = avctx->codec_id == AV_CODEC_ID_H264 ? "h264" : "h265";
    switch (avctx->pix_fmt) {
    case AV_PIX_FMT_YUV420P: s->format_arg = "i420"; break;
    case AV_PIX_FMT_NV12:    s->format_arg = "nv12"; break;
    default:
        return AVERROR(EINVAL);
    }
    if (avctx->width < 32 || avctx->width > 4096 || avctx->height < 32 || avctx->height > 4096 ||
        (avctx->width & 1) || (avctx->height & 1)) {
        av_log(avctx, AV_LOG_ERROR, "jnr-hwenc needs an even width and height in 32..4096 (got %dx%d)\n",
               avctx->width, avctx->height);
        return AVERROR(EINVAL);
    }
    if (avctx->max_b_frames > 0)
        av_log(avctx, AV_LOG_WARNING, "B-frames are not used (jnr-hwenc encodes I/P only)\n");
    s->frame_size = (size_t)avctx->width * avctx->height * 3 / 2;
    if (!(s->wbuf = av_malloc(s->frame_size)) || !(s->frame = av_frame_alloc()) ||
        !(s->pts = av_fifo_alloc2(16, sizeof(int64_t), AV_FIFO_FLAG_AUTO_GROW)) ||
        !(s->pkts = av_fifo_alloc2(16, sizeof(AVPacket *), AV_FIFO_FLAG_AUTO_GROW)) ||
        !(s->pavctx = avcodec_alloc_context3(NULL)))
        return AVERROR(ENOMEM);
    s->pavctx->codec_type = AVMEDIA_TYPE_VIDEO;
    s->pavctx->codec_id = avctx->codec_id;
    if (!(s->parser = av_parser_init(avctx->codec_id)))
        return AVERROR_BUG;
    if (avctx->flags & AV_CODEC_FLAG_GLOBAL_HEADER && (ret = probe_extradata(avctx)) < 0)
        return ret;
    return spawn_child(avctx, &s->pid, &s->wfd, &s->rfd);
}

static int emit(AVCodecContext *avctx, const uint8_t *data, int size)
{
    JnrHwencContext *s = avctx->priv_data;
    AVPacket *pkt;
    int64_t pts;
    int ret;

    if (av_fifo_read(s->pts, &pts, 1) < 0) {
        av_log(avctx, AV_LOG_ERROR, "more access units than input frames (%"PRId64" frames)\n", s->frames_in);
        return AVERROR_EXTERNAL;
    }
    if (!(pkt = av_packet_alloc()))
        return AVERROR(ENOMEM);
    if ((ret = av_new_packet(pkt, size)) < 0) {
        av_packet_free(&pkt);
        return ret;
    }
    memcpy(pkt->data, data, size);
    pkt->pts = pkt->dts = pts;
    if (s->parser->key_frame == 1)
        pkt->flags |= AV_PKT_FLAG_KEY;
    s->aus_out++;
    if ((ret = av_fifo_write(s->pkts, &pkt, 1)) < 0)
        av_packet_free(&pkt);
    return ret;
}

static int parse(AVCodecContext *avctx, const uint8_t *buf, int size)
{
    JnrHwencContext *s = avctx->priv_data;
    do {
        uint8_t *out;
        int out_size, ret;
        int k = av_parser_parse2(s->parser, s->pavctx, &out, &out_size, buf, size, AV_NOPTS_VALUE, AV_NOPTS_VALUE, 0);
        if (k < 0)
            return k;
        buf += k;
        size -= k;
        if (out_size && (ret = emit(avctx, out, out_size)) < 0)
            return ret;
        if (!k && !out_size)
            break;
    } while (size > 0);
    return 0;
}

/* One poll round.  block: wait until something moved (bytes written, bytes read or end of stream). */
static int pump(AVCodecContext *avctx, int block)
{
    JnrHwencContext *s = avctx->priv_data;
    uint8_t buf[JNR_READ_CHUNK];

    for (;;) {
        struct pollfd p[2];
        int np = 0, iw = -1, ir = -1, moved = 0, ret;
        if (s->woff < s->wlen) {
            iw = np;
            p[np++] = (struct pollfd){ s->wfd, POLLOUT, 0 };
        }
        if (!s->eof_out) {
            ir = np;
            p[np++] = (struct pollfd){ s->rfd, POLLIN, 0 };
        }
        if (!np)
            return 0;
        ret = poll(p, np, block ? JNR_POLL_MS : 0);
        if (ret < 0) {
            if (errno == EINTR)
                continue;
            return AVERROR(errno);
        }
        if (iw >= 0 && (p[iw].revents & (POLLOUT | POLLERR | POLLHUP))) {
            ssize_t k = send(s->wfd, s->wbuf + s->woff, s->wlen - s->woff, MSG_NOSIGNAL);
            if (k > 0) {
                s->woff += k;
                moved = 1;
            } else if (k < 0 && errno != EAGAIN && errno != EINTR) {
                av_log(avctx, AV_LOG_ERROR, "write to %s: %s\n", s->program, strerror(errno));
                s->wlen = s->woff = 0;   /* the exit status below says why */
                close(s->wfd);
                s->wfd = -1;
                s->eof_in = 1;
                moved = 1;
            }
        }
        if (ir >= 0 && (p[ir].revents & (POLLIN | POLLERR | POLLHUP))) {
            ssize_t k = read(s->rfd, buf, sizeof(buf));
            if (k > 0) {
                if ((ret = parse(avctx, buf, k)) < 0)
                    return ret;
                moved = 1;
            } else if (k == 0 || (errno != EAGAIN && errno != EINTR)) {
                int st;
                s->eof_out = 1;
                moved = 1;
                if ((ret = parse(avctx, NULL, 0)) < 0)   /* the last access unit */
                    return ret;
                ret = wait_child(avctx, s->pid, &st);
                s->pid = 0;
                s->status_done = 1;
                if (ret < 0)
                    return ret;
                if (av_fifo_can_read(s->pts)) {
                    av_log(avctx, AV_LOG_ERROR, "%s ended after %"PRId64" of %"PRId64" frames\n", s->program,
                           s->aus_out, s->frames_in);
                    return AVERROR_EXTERNAL;
                }
            }
        }
        if (moved || !block)
            return 0;
    }
}

static int jnr_receive_packet(AVCodecContext *avctx, AVPacket *avpkt)
{
    JnrHwencContext *s = avctx->priv_data;
    int ret;

    for (;;) {
        AVPacket *q;
        if (av_fifo_read(s->pkts, &q, 1) >= 0) {
            av_packet_move_ref(avpkt, q);
            av_packet_free(&q);
            return 0;
        }
        if (s->eof_out)
            return AVERROR_EOF;
        if (s->woff >= s->wlen && !s->eof_in) {
            ret = ff_encode_get_frame(avctx, s->frame);
            if (ret == 0) {
                serialize(s, s->frame, avctx->width, avctx->height, avctx->pix_fmt);
                ret = av_fifo_write(s->pts, &s->frame->pts, 1);
                av_frame_unref(s->frame);
                if (ret < 0)
                    return ret;
                s->frames_in++;
            } else if (ret == AVERROR_EOF) {
                close(s->wfd);   /* the child sees end of input, flushes and exits */
                s->wfd = -1;
                s->eof_in = 1;
            } else if (ret == AVERROR(EAGAIN)) {
                if ((ret = pump(avctx, 0)) < 0)
                    return ret;
                if (av_fifo_can_read(s->pkts))
                    continue;
                return AVERROR(EAGAIN);
            } else
                return ret;
        }
        if ((ret = pump(avctx, 1)) < 0)
            return ret;
    }
}

static av_cold int jnr_close(AVCodecContext *avctx)
{
    JnrHwencContext *s = avctx->priv_data;
    AVPacket *q;

    if (s->wfd >= 0)
        close(s->wfd);
    if (s->rfd >= 0)
        close(s->rfd);
    s->wfd = s->rfd = -1;
    if (s->pid > 0) {   /* closed before the end of the stream: stop the child */
        kill(s->pid, SIGTERM);
        while (waitpid(s->pid, NULL, 0) < 0 && errno == EINTR)
            ;
        s->pid = 0;
    }
    while (s->pkts && av_fifo_read(s->pkts, &q, 1) >= 0)
        av_packet_free(&q);
    av_fifo_freep2(&s->pkts);
    av_fifo_freep2(&s->pts);
    av_frame_free(&s->frame);
    av_freep(&s->wbuf);
    if (s->parser)
        av_parser_close(s->parser);
    s->parser = NULL;
    avcodec_free_context(&s->pavctx);
    return 0;
}

#define OFFSET(x) offsetof(JnrHwencContext, x)
#define VE AV_OPT_FLAG_VIDEO_PARAM | AV_OPT_FLAG_ENCODING_PARAM
static const AVOption options[] = {
    { "jnr_hwenc", "path of the jnr-hwenc program", OFFSET(program), AV_OPT_TYPE_STRING,
      { .str = "/usr/local/bin/jnr-hwenc" }, 0, 0, VE },
    { NULL }
};

static const FFCodecDefault defaults[] = {
    { "b", "4000000" },
    { "g", "-1" },
    { "bf", "0" },
    { NULL },
};

#define JNRENC(NAME, LONGNAME, ID)                                                       \
    static const AVClass NAME ## _jnrhwenc_class = {                                     \
        .class_name = #NAME "_jnrhwenc",                                                 \
        .item_name  = av_default_item_name,                                              \
        .option     = options,                                                           \
        .version    = LIBAVUTIL_VERSION_INT,                                             \
    };                                                                                   \
    const FFCodec ff_ ## NAME ## _jnrhwenc_encoder = {                                   \
        .p.name         = #NAME "_jnrhwenc",                                             \
        CODEC_LONG_NAME("Nano Reborn jnr-hwenc (R32 NVENC process) " LONGNAME),  \
        .p.type         = AVMEDIA_TYPE_VIDEO,                                            \
        .p.id           = ID,                                                            \
        .priv_data_size = sizeof(JnrHwencContext),                                       \
        .p.priv_class   = &NAME ## _jnrhwenc_class,                                      \
        .init           = jnr_init,                                                      \
        FF_CODEC_RECEIVE_PACKET_CB(jnr_receive_packet),                                  \
        .close          = jnr_close,                                                     \
        .defaults       = defaults,                                                      \
        CODEC_PIXFMTS(AV_PIX_FMT_YUV420P, AV_PIX_FMT_NV12),                              \
        .color_ranges   = AVCOL_RANGE_MPEG,                                              \
        .p.capabilities = AV_CODEC_CAP_HARDWARE | AV_CODEC_CAP_DELAY,                    \
        .caps_internal  = FF_CODEC_CAP_NOT_INIT_THREADSAFE | FF_CODEC_CAP_INIT_CLEANUP,   \
        .p.wrapper_name = "jnrhwenc",                                                    \
    }

JNRENC(h264, "H.264", AV_CODEC_ID_H264);
JNRENC(hevc, "H.265", AV_CODEC_ID_HEVC);
