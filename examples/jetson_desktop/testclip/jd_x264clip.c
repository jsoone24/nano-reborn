/* SPDX-License-Identifier: MIT
 * Nano Reborn: deterministic H.264 test clip for the desktop kit (host build step, run under qemu-aarch64).
 * Encodes a moving test pattern with libx264 (Noble libx264-164), one thread, no B-frames, and writes one record
 * per encoded frame to stdout: u32 big-endian size, u8 keyframe flag, then the Annex-B NAL units of that frame.
 * The builder muxes the records into an MP4 with explicit timestamps (scripts/jetson-desktop-kit.py mp4_mux). */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <x264.h>

static int put(const uint8_t *p, int n, int key)
{
	uint8_t h[5] = {(uint8_t)(n >> 24), (uint8_t)(n >> 16), (uint8_t)(n >> 8), (uint8_t)n, (uint8_t)(key != 0)};
	return fwrite(h, 1, 5, stdout) == 5 && fwrite(p, 1, (size_t)n, stdout) == (size_t)n ? 0 : -1;
}

int main(int argc, char **argv)
{
	int w = 320, h = 240, fps = 30, frames = argc > 1 ? atoi(argv[1]) : 240;
	x264_param_t p;
	x264_picture_t in, out;
	x264_nal_t *nal;
	int nn, i, x, y, sz;

	if (x264_param_default_preset(&p, "veryfast", NULL) < 0)
		return 2;
	p.i_threads = 1;
	p.i_lookahead_threads = 1;
	p.b_deterministic = 1;
	p.i_width = w;
	p.i_height = h;
	p.i_csp = X264_CSP_I420;
	p.i_fps_num = (uint32_t)fps;
	p.i_fps_den = 1;
	p.i_timebase_num = 1;
	p.i_timebase_den = (uint32_t)fps;
	p.b_vfr_input = 0;
	p.i_keyint_max = fps;
	p.i_keyint_min = fps;
	p.i_scenecut_threshold = 0;
	p.i_bframe = 0;
	p.b_repeat_headers = 1;
	p.b_annexb = 1;
	p.rc.i_rc_method = X264_RC_CRF;
	p.rc.f_rf_constant = 23;
	p.i_log_level = X264_LOG_ERROR;
	if (x264_param_apply_profile(&p, "main") < 0)
		return 3;
	x264_t *e = x264_encoder_open(&p);
	if (!e || x264_picture_alloc(&in, X264_CSP_I420, w, h) < 0)
		return 4;
	for (i = 0; i < frames; i++) {
		for (y = 0; y < h; y++)
			for (x = 0; x < w; x++) {
				int box = abs(x - (i * 4) % w) < 32 && abs(y - h / 2) < 32;
				in.img.plane[0][y * in.img.i_stride[0] + x] = (uint8_t)(box ? 235 : 16 + ((x / 40) * 27 + i) % 200);
			}
		for (y = 0; y < h / 2; y++)
			for (x = 0; x < w / 2; x++) {
				in.img.plane[1][y * in.img.i_stride[1] + x] = (uint8_t)(16 + ((x / 20) * 31) % 224);
				in.img.plane[2][y * in.img.i_stride[2] + x] = (uint8_t)(16 + ((y / 15) * 29 + 2 * i) % 224);
			}
		in.i_pts = i;
		sz = x264_encoder_encode(e, &nal, &nn, &in, &out);
		if (sz < 0 || (sz > 0 && put(nal[0].p_payload, sz, out.b_keyframe)))
			return 5;
	}
	while (x264_encoder_delayed_frames(e)) {
		sz = x264_encoder_encode(e, &nal, &nn, NULL, &out);
		if (sz < 0 || (sz > 0 && put(nal[0].p_payload, sz, out.b_keyframe)))
			return 6;
	}
	x264_picture_clean(&in);
	x264_encoder_close(e);
	return fflush(stdout) ? 7 : 0;
}
