# Sources of nvmpi-close-order.patch

SPDX-License-Identifier: MIT. Author: Nano Reborn contributors.

## Opened over the network

| URL | What was taken from it |
|---|---|
| https://codeload.github.com/gjrtimmer/jetson-nvmpi/tar.gz/82a09457099d96ba0b669dbc5cd3fd73a4680485 | The library source (MIT), a snapshot without history. Its git tree hash was computed from the files and equals the pin in ffmpeg.py (b7a9af33b816ab3db1e2226c6093fcef6ba3180e). |
| https://raw.githubusercontent.com/gjrtimmer/jetson-ffmpeg/c36aadc7d3f2faed8a02eabb3ecb19d3730ea81b/ffmpeg/patches/ffmpeg9.0_nvmpi.patch | How FFmpeg calls nvmpi_decoder_close and loads or unloads libnvmpi (dlopen, dlclose lines only). |
| https://www.kernel.org/doc/html/v6.8/_sources/userspace-api/media/v4l/dev-decoder.rst.txt | Seek (stop OUTPUT with STREAMOFF), Drain (a STREAMOFF on either queue ends it), Dynamic Resolution Change (OUTPUT must stream while it is handled). |
| https://www.kernel.org/doc/html/v6.8/_sources/userspace-api/media/v4l/vidioc-streamon.rst.txt | STREAMOFF aborts or finishes DMA, unlocks user pointers and removes all buffers from both queues; repeating it is harmless. |
| https://www.kernel.org/doc/html/v6.8/_sources/userspace-api/media/v4l/vidioc-reqbufs.rst.txt | Count 0 frees all buffers. |
| https://www.kernel.org/doc/html/v6.8/_sources/userspace-api/media/v4l/vidioc-qbuf.rst.txt | DQBUF blocks unless O_NONBLOCK is given (used in the mock). |
| https://www.kernel.org/doc/html/v6.8/_sources/userspace-api/media/v4l/func-close.rst.txt | close() ends I/O in progress and frees the resources; no time limit is promised. |
| https://www.kernel.org/doc/html/v6.8/_sources/userspace-api/media/v4l/vidioc-dqevent.rst.txt | Downloaded, not read. |
| https://www.kernel.org/doc/html/v6.8/_sources/userspace-api/media/v4l/func-poll.rst.txt | Downloaded, not read. |
| https://repo.download.nvidia.com/jetson/common/dists/r36.4/main/binary-arm64/Packages.gz | File name and sha256 of the next package. |
| https://repo.download.nvidia.com/jetson/common/pool/main/n/nvidia-l4t-jetson-multimedia-api/nvidia-l4t-jetson-multimedia-api_36.4.4-20250616085344_arm64.deb | NVIDIA's published headers and sample sources (sha256 f764f71e45800ce85cdc18bd332d52b5ceec051b1da9a8be5d018c639186fcdf): NvV4l2Element (abort: STREAMOFF on OUTPUT, then CAPTURE; the destructor: both planes released, then v4l2_close), NvV4l2ElementPlane, NvVideoDecoder, NvBuffer, 00_video_decode (join the thread, then delete the decoder). |
| https://man7.org/linux/man-pages/man3/dlopen.3.html | RTLD_NOLOAD and RTLD_NODELETE. |

C++ library behaviour (std::thread, std::condition_variable) was used from
general knowledge; no page was opened for it.

## Read on the build host

- scripts/nano_reborn_sdk/ffmpeg.py and common.py, and parts of mmapi.py,
  sources.py and noblesysroot.py beside them (paths and pins).
- examples/nano_reborn_sdk/src/ffmpeg/: nvmpi-dec-v16-gdr.patch,
  ffmpeg-nvmpi-v15-flush-recreate.patch, nr_nvbufsurf_destroy.cpp, the start of
  jnr_nvmpi_stdout_guard.cpp.
- For the arm64 build only: the tree's cross compiler, an existing sysroot, and
  NVIDIA's libraries as link inputs.
