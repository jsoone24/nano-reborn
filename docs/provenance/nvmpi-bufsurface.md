# Provenance: nr_nvbufsurf_destroy.cpp

File: `examples/nano_reborn_sdk/src/ffmpeg/nr_nvbufsurf_destroy.cpp` (MIT).

## What it replaces and why

libnvmpi (MIT) uses NVIDIA's helper source `NvBufSurface.cpp` from the Jetson
Multimedia API. That file is marked `LicenseRef-NvidiaProprietary`, so this
project does not ship a build of it. Without the file, the linker reports
exactly one undefined symbol: `NvBufSurf::NvDestroy(int)`.
`scripts/public_edition/nvmpi_interface.py` makes that list. The new file
defines only that one function.

The function looks up the `NvBufSurface` for a dmabuf fd with
`NvBufSurfaceFromFd` and frees it with `NvBufSurfaceDestroy`. Both are
functions of NVIDIA's `libnvbufsurface` driver library, which the images ship
unmodified. It returns 0 on success and -1 if the fd is negative, the lookup
fails, or the destroy call fails.

## What was read

- `include/NvBufSurface.h` from the MMAPI r36 tree: only the `NvBufSurf`
  class declaration line, the declaration of `NvDestroy`, and the one-line
  comment above it.
- `include/nvbufsurface.h` from the same tree: only the declarations and doc
  comments of `NvBufSurfaceFromFd` and `NvBufSurfaceDestroy`.

## What was not read

- `NvBufSurface.cpp` was not opened, read, or searched.
- Nothing under the Jetson Multimedia API `samples/` directory was read.
- No web or disk search was made for NVIDIA's implementation.

## Build-time use of NVIDIA headers

The two headers are on the include path at build time only. They are not
copied into the source file and are not in this repository or the images. No
text from them is reproduced here or in the source, apart from the function
signature and the names of the C functions and types called.

## Checksum

sha256 of `nr_nvbufsurf_destroy.cpp`:
`ab7c568fc88829bb5dede60c610c46ee1fa024efa7257c197c54193856deb3e1`
