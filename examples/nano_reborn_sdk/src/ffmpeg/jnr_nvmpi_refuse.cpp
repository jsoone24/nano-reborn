/* Nano Reborn SDK kit: libnvmpi encoder and JPEG entry points, refused.
 *
 * The kit builds libnvmpi (jetson-nvmpi) for the decoders only.  On the T210 editions:
 *   - R36 NVENC is not used: it failed in our test on the Nano.  Hardware encode is the separate R32 process
 *     jnr-hwenc; FFmpeg reaches it through the kit's h264_jnrhwenc / hevc_jnrhwenc encoders, never through libnvmpi.
 *   - R36 NVJPG is not used: in our test on the Nano the encoder failed and the decoder's output was wrong.
 * The encoder and JPEG sources and NVIDIA's NvVideoEncoder / NvJPEGEncoder / NvJPEGDecoder classes are therefore not
 * compiled at all.  FFmpeg's dynlink loader still resolves every one of these names (NVMPI_LOAD_SYM is mandatory for
 * them), so this file defines them: each create returns NULL without touching a device, every other call fails with
 * NVMPI_ERR_INVAL.  The prototypes come from nvmpi.h, so a signature change upstream is a compile error here. */
#include "nvmpi.h"

#include <stdio.h>

static void refuse(const char *what)
{
	fprintf(stderr, "libnvmpi (Nano Reborn): %s is disabled on T210; use the h264_jnrhwenc / hevc_jnrhwenc "
	                "encoders (R32 jnr-hwenc process) for hardware encode\n", what);
}

extern "C" {

nvmpictx *nvmpi_create_encoder(nvEncParam *param) { (void)param; refuse("R36 NVENC encode"); return NULL; }
int nvmpi_encoder_put_frame(nvmpictx *ctx, nvFrame *frame) { (void)ctx; (void)frame; return NVMPI_ERR_INVAL; }
int nvmpi_encoder_get_packet(nvmpictx *ctx, nvPacket **packet, bool wait)
{
	(void)ctx; (void)wait;
	if (packet)
		*packet = NULL;
	return NVMPI_ERR_INVAL;
}
int nvmpi_encoder_dqEmptyPacket(nvmpictx *ctx, nvPacket **packet)
{
	(void)ctx;
	if (packet)
		*packet = NULL;
	return NVMPI_ERR_INVAL;
}
void nvmpi_encoder_qEmptyPacket(nvmpictx *ctx, nvPacket *packet) { (void)ctx; (void)packet; }
int nvmpi_encoder_force_idr(nvmpictx *ctx) { (void)ctx; return NVMPI_ERR_INVAL; }
int nvmpi_encoder_set_bitrate(nvmpictx *ctx, unsigned int bitrate) { (void)ctx; (void)bitrate; return NVMPI_ERR_INVAL; }
int nvmpi_encoder_flush(nvmpictx *ctx) { (void)ctx; return NVMPI_ERR_INVAL; }
int nvmpi_encoder_close(nvmpictx *ctx) { (void)ctx; return NVMPI_ERR_INVAL; }
int nvmpi_encoder_put_frame_fd(nvmpictx *ctx, int dmabuf_fd, int width, int height, int pitch, int64_t timestamp)
{
	(void)ctx; (void)dmabuf_fd; (void)width; (void)height; (void)pitch; (void)timestamp;
	return NVMPI_ERR_INVAL;
}

nvmpictx *nvmpi_create_jpeg_decoder(void) { refuse("R36 NVJPG decode"); return NULL; }
nvmpictx *nvmpi_create_jpeg_decoder_fmt(nvPixFormat out, int pool_size)
{
	(void)out; (void)pool_size;
	refuse("R36 NVJPG decode");
	return NULL;
}
int nvmpi_jpeg_decoder_put_packet(nvmpictx *ctx, nvPacket *packet) { (void)ctx; (void)packet; return NVMPI_ERR_INVAL; }
int nvmpi_jpeg_decoder_get_frame(nvmpictx *ctx, nvFrame *frame, bool wait)
{
	(void)ctx; (void)frame; (void)wait;
	return NVMPI_ERR_INVAL;
}
int nvmpi_jpeg_decoder_get_frame_fd(nvmpictx *ctx, nvmpi_fd_frame *frame, nvmpi_frame_release_cb *release,
                                    void **opaque, bool wait)
{
	(void)ctx; (void)frame; (void)wait;
	if (release)
		*release = NULL;
	if (opaque)
		*opaque = NULL;
	return NVMPI_ERR_INVAL;
}
int nvmpi_jpeg_decoder_close(nvmpictx *ctx) { (void)ctx; return NVMPI_ERR_INVAL; }

nvmpictx *nvmpi_create_jpeg_encoder(int quality) { (void)quality; refuse("R36 NVJPG encode"); return NULL; }
int nvmpi_jpeg_encoder_put_frame(nvmpictx *ctx, nvFrame *frame) { (void)ctx; (void)frame; return NVMPI_ERR_INVAL; }
int nvmpi_jpeg_encoder_put_frame_fd(nvmpictx *ctx, const nvmpi_fd_frame *frame) { (void)ctx; (void)frame; return NVMPI_ERR_INVAL; }
int nvmpi_jpeg_encoder_get_packet(nvmpictx *ctx, nvPacket *packet) { (void)ctx; (void)packet; return NVMPI_ERR_INVAL; }
int nvmpi_jpeg_encoder_close(nvmpictx *ctx) { (void)ctx; return NVMPI_ERR_INVAL; }

}
