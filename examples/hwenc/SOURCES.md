# Sources of the hardware encoder and JPEG elements

Every name, number and behaviour that this code relies on comes from one of these public sources. No NVIDIA binary was
examined for it.

Archives

- [R32] Jetson Linux R32.7.6 public sources, `public_sources.tbz2`
- [R36] Jetson Linux R36.4.4 public sources, `public_sources.tbz2`
- [MMAPI] package `nvidia-l4t-jetson-multimedia-api` R36.4.4: the headers `nvbufsurface.h` and `nvbufsurftransform.h`
  with their comments. They are under NVIDIA's own licence. The build reads them; they are not copied into this
  repository or into the source archive.
- [GST] GStreamer 1.24 headers, source and plugin documentation (LGPL-2.1-or-later)

## jnr-hwenc.c

| What | Source |
|---|---|
| Properties `bitrate`, `iframeinterval`, `idrinterval`, `profile`, `control-rate`, `peak-bitrate`, `preset-level`, `vbv-size`, `EnableTwopassCBR`, `maxperf-enable`, `insert-sps-pps`; signal `force-IDR`; `bitrate` works while encoding | [R32] `gst-nvvideo4linux2_src`: `gst-v4l2/gstv4l2videoenc.c`, `gstv4l2h264enc.c`, `gstv4l2h265enc.c` (LGPL-2.0-or-later) |
| Profile values 0, 2, 4 (H.264) and 0 (H.265) | the same files; `V4L2_MPEG_VIDEO_H264_PROFILE_*` in Linux `v4l2-controls.h`, `V4L2_MPEG_VIDEO_H265_PROFILE_MAIN` in [R32] `v4l2_nv_extensions.h` |
| Rate control values 0 and 1 | `V4L2_MPEG_VIDEO_BITRATE_MODE_*` in Linux `v4l2-controls.h` |
| Preset values 0 to 4 | `V4L2_ENC_HW_PRESET_*` in [R32] `v4l2_nv_extensions.h` |
| `fakesink signal-handoffs`, signal `handoff`, `fdsrc blocksize` | [GST] coreelements documentation |
| `rawvideoparse` rows rounded up to 4 bytes (jnr-hwenc pads them: on the Nano nvvidconv did not follow the `GstVideoMeta` of `plane-strides`) | [GST] rawparse documentation, `gst_video_info_set_format()`; checked on a PC with GStreamer 1.24.2 |
| `GST_BUFFER_FLAG_DELTA_UNIT` = 1 << 13 | [GST] `gstbuffer.h`, `gstminiobject.h` |
| Record format of `--framed`, commands of `--control-fd` | defined by this project |

## gstjnrhwenc.c

| What | Source |
|---|---|
| Element names, property names, types and defaults | [R32] files named above. Difference: `insert-sps-pps` is TRUE by default, because the program always does it |
| Class `GstVideoEncoder`, finishing frames from a second thread | [GST] `gstvideoencoder.h`; the same pattern is in `sys/v4l2/gstv4l2videoenc.c` of gst-plugins-good |
| Sizes 32 to 4096, even | the option limits of `jnr-hwenc.c` |

## jnr_nvmm.h and the NVMM part of gstjnrnvjpeg.c

| What | Source |
|---|---|
| Caps feature `memory:NVMM`; a mapped buffer is a `NvBufSurface`; memory size `sizeof(NvBufSurface)` | [R36] `gst-nvvidconv_src`: `gstnvvconv.c` (BSD-3-Clause) |
| Library names `libnvbufsurface.so.1.0.0`, `libnvbufsurftransform.so.1.0.0` | [R36] makefiles of the plugins; file list of the package `nvidia-l4t-multimedia-utils` |
| Allocation, mapping, cache synchronisation, copy by the hardware; colour formats; `ER` = extended range | [MMAPI] `nvbufsurface.h`, `nvbufsurftransform.h` |
| JPEG values are full-range BT.601 | JFIF 1.02, ITU-T T.871 |

## gstjnrnvjpeg.c, properties

| What | Source |
|---|---|
| `quality`, `smoothing`, `idct-method`, `Enableperf`, `max-errors`, `DeepStream`: names, types, ranges, defaults | [R32] and [R36] `gstjpeg_src`: `gstjpegenc.c`, `gstjpegdec.c` (LGPL-2.0-or-later) |
| `max-errors` is stored and never read in the stock decoder; the stock encoder passes raw YUV (`raw_data_in`) | the same files |
| `smoothing` has no effect on raw input | `libjpeg.txt`, section "Raw (downsampled) image data" |
| `idct-method` values 0, 1, 2 | `J_DCT_METHOD` in `jpeglib.h` |
| Caps lists of the stock elements | the same files |

## nvgstcapture-1.0

`0002-nvgstcapture-record-without-nvvidconv.patch` changes `nvgstcapture.c` of [R32] `nvgstapps_src` (MIT). The file shows
that a CSI pipeline uses `nvv4l2h264enc` without a converter and that the other sources ask for `nvvidconv`.

## Patch of the R36 plugin

`gst-nvvideo4linux2-r36-no-encoders.patch` changes `gst-v4l2/gstv4l2.c` of [R36] `gst-nvvideo4linux2_src` (LGPL-2.0-or-later).

## Test programs

`mock_r32_plugin.c` links libx264 and libx265 (GPL-2.0-or-later) from Ubuntu. It is built only for the PC test and is not
part of an image.
