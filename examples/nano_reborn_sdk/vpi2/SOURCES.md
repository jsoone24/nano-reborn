# VPI 2.4.8 on Jetson Nano: where every name and value comes from

`libnvpvaintf.so` in this folder is our own library. It takes the place of NVIDIA's user-space driver for the
Programmable Vision Accelerator (PVA), an engine that the Nano does not have. VPI 2.4.8 and cuPVA 2.3 are used as NVIDIA
publishes them; no NVIDIA file is changed.

No NVIDIA library was disassembled, and no symbol, string, relocation or dependency table of one was read. No tracing
or debugging tool and no loader debug switch was used. What follows is public text, or a message that a normal program
printed by itself.

## Library names

| Name | Source |
|---|---|
| `libcupva_host.so.2.3`, `libcupva_host_utils.so.2.3` | file list of NVIDIA's public package `cupva-2.3-l4t` |
| `libnvpvaintf.so` | the ordinary error message of a VPI program when the file is missing: "error while loading shared libraries" |

## Function names

Each `Pva...` name is copied from a line "undefined reference to" or "undefined symbol:" that users posted on NVIDIA's
public forum. The numbers are topic numbers: `https://forums.developer.nvidia.com/t/NUMBER`.

- 265481 and 299897: all names in the source file except those listed below
- 238548: `PvaQueueSubmit`
- 264864, 271279, 294481: `PvaProgramSetDMADescriptorsV2`
- 271279, 294481: `PvaProgramSetPointerValueEx`
- 325372: `PvaGetNumberofPFSDTests`, `PvaIsVMStateOperational`

One post in topic 294481 also holds lines of a `readelf` run that a user pasted. They were not used.

`NvMediaDeviceCreate`, `NvMediaDeviceDestroy`: ordinary loader messages ("undefined symbol") of a VPI program on Jetson
Linux R36.4.4. NVIDIA's public DRIVE OS 5 API reference describes both: Create returns the new device, or NULL if it
fails; Destroy takes the device and returns nothing.

In our runs VPI needed three functions: `PvaGetCharacteristics` and the two NvMedia functions. The others are there so that
a call of one of them gives an error instead of ending the program.

## Not there on purpose

Python opens extension modules with "resolve every function now". In this mode an ordinary loader message first named
`PvaGetNumberofPFSDTests`, which is public (topic 325372) and is now in the library, and then `PvaExecutableCreateforPFSD`.
We have no public source for the second name, so it is not in the library. Repeating that step name by name would list the
function table of a closed library, so we stopped there. `vpi.py` asks for the normal "resolve when called" instead.

A program that opens VPI 2.4.8 with `dlopen(..., RTLD_NOW)` therefore fails with that message. Use `RTLD_LAZY`. The
linker also names this function when it makes a program with VPI 2.4.8 ("undefined reference"). Give it the option
`-Wl,--allow-shlib-undefined`; `jnr-samples` does so. The finished program is not affected.

## Values

| Value | Meaning | Source |
|---|---|---|
| 0 from `PvaGetCharacteristics` | the call worked | the usual C convention; own test with VPI 2.4.8 on Jetson Linux R35.6.5: with any code from 1 to 23 VPI does not start |
| 3 from all other `Pva...` functions | "device unavailable" | own test: our library returned 3, and VPI printed the name `PvaError_DeviceUnavailable` by itself; the same text is in forum topics 252936, 265718, 213555 and 276904 |
| NULL from `NvMediaDeviceCreate` | no device | NVIDIA's DRIVE OS 5 API reference |

`PvaGetCharacteristics` writes nothing into the caller's buffer, because we have no public description of its layout for this
version. A test filled the stack and the heap with 36 patterns before the call; VPI reported "no PVA" every time.

The test for code 3 returned the codes 0 to 23 one after the other and read VPI's own error text. Only 0 and 3 are used.

The library gives no chip number and no engine data. NVIDIA staff describe in topic 213555 that flags 0 lets VPI use the
PVA, and in topics 213555 and 265718 that programs with this error work when they name the backends they use, such as CPU
and CUDA.

## Python modules

`vpi` is NVIDIA's own binding source, package `vpi3-python-src` 3.0.10 (BSD-3-Clause, every file), with
`vpi3-python-src-3.0.10-for-vpi-2.4.8.patch`:

- the DCF tracker types of VPI 3 are left out, because the public headers of VPI 2.4.8 do not have them;
- new: the environment variable `VPI_PYTHON_BACKENDS` (`cpu`, `cuda` or `cpu,cuda`) limits the module to these backends.

`vpi.py` (loader), `vpi2.py` (second name) and `cuda_min.cpp` (seven CUDA run-time functions on the public driver API, so that
the module holds no code of NVIDIA's CUDA run-time library) are ours, MIT. pybind11 2.13.6 is BSD-3-Clause.

| Input | SHA-256 |
|---|---|
| `libnvvpi2_2.4.8_arm64.deb` | `9731fb1aca401455831c6d4703d48c530e6463d3a53e39377f14ee2f75aa3819` |
| `vpi2-dev_2.4.8_arm64.deb` | `d79d44eab50eeee7ab666b63a6d9e85fa5e12ef36e5d50cc0c632d7b2088fc95` |
| `cupva-2.3-l4t_2.3.0_arm64.deb` | `2808c39298a5b208feffdfbb9d69ffe860a6949771f12bb9b5496d0f09a490b1` |
| `vpi3-python-src_3.0.10_arm64.deb` | `d672a4ea82e98116fe6d3251ed7cfecfb54c25e9a95eb7ebfc1464c9963f2991` |
| `cuda-cudart-dev-11-4_11.4.298-1_arm64.deb` (headers) | `fbeb7d4ea372feaeaed88780490981cd239ae3a3fcf63bc83d87a7288902b9ba` |
| `cuda-driver-dev-11-4_11.4.298-1_arm64.deb` (headers) | `8366c37ee1088cc27cb48b572de612bb2f1df5a4598c7b59a6a0aeebc0c8bede` |
| `cuda-nvcc-11-4_11.4.315-1_arm64.deb` (headers) | `17899cc7c04d3766f768c5a41094d09c393043165efe86732ee09ea4f83479cc` |
| pybind11 2.13.6 source | `e08cb87f4773da97fa7b5f035de8763abc656d87d5773e62f6da0587d1f0ec20` |
