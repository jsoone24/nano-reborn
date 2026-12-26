# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Rules of the SDK payload that make_sdk_payload.py applies: which files it leaves out or replaces by links, and the
project's own CUDA 11.8 folder. This module needs only the Python standard library."""
import base64
import hashlib
import re

# Files with an NVIDIA proprietary notice. CUDA Toolkit headers that wheels bring along become links to the same header
# of the installed CUDA (link_cuda12). Headers that nothing includes are left out (drop). The TensorRT Python bindings get their own licence, Apache-2.0 (apache).
DP = '/usr/local/lib/python3.12/dist-packages/'
PAYLOAD_FIX = [
    (r'cupy/_core/include/cupy/_cuda/cuda-12/(cuda_fp16\.h(?:pp)?)$', 'link_cuda12'),
    (r'numba/cuda/(cuda_fp16\.h(?:pp)?)$', 'link_cuda12'),
    (r'numba_cuda/numba/cuda/include/12/(cuda_(?:fp16|bf16|fp8)\.h(?:pp)?)$', 'link_cuda12'),
    (r'numba_cuda/numba/cuda/include/13/', 'drop'),
    (r'cupy/_core/include/cupy/_cccl/libcudacxx/cuda/(?:annotated_ptr|pipeline|std/detail/__access_property|'
     r'std/detail/__annotated_ptr)$', 'drop'),
    (r'tensorrt-8\.5\.2\.2\.dist-info/LICENSE\.txt$', 'apache'),
]
PAYLOAD_FIX_ABS = [(r'/usr/local/include/jetson-utils/nvbuf_utils\.h$', 'drop'),
                   (r'/usr/local/include/jetson-utils/cudaMath\.h$', 'helper_math')]


# cudaMath.h of jetson-utils is helper_math.h of an old CUDA toolkit with functions added, and still has the notice of that
# toolkit. NVIDIA publishes helper_math.h under BSD-3-Clause in cuda-samples v11.8, so the header gets that notice.
OLD_NOTICE = re.compile(rb'/\*\*?\n \* Copyright 1993-20\d\d NVIDIA Corporation\.  All rights reserved\.\n \*\n'
                        rb' \* Please refer to the NVIDIA end user license agreement \(EULA\)(?:(?!\*/).)*?\*/\n', re.S)


def helper_math_notice(data, notice):
    """cudaMath.h with NOTICE, the text of examples/nano_reborn_sdk/LICENSE.cuda-helper-math, instead of the old notice."""
    if not data.startswith(b'/*') or len(OLD_NOTICE.findall(data)) != 1:
        raise SystemExit('payload fix: cudaMath.h does not have the known notice once')
    lines = [(' * ' + x).rstrip() for x in notice.splitlines() if not x.startswith('-----')]
    return OLD_NOTICE.sub(lambda _: ('/*\n' + '\n'.join(lines) + '\n */\n').encode(), data)


def record_line_fix(record, member, data):
    """RECORD of a dist-info with `member`'s hash and size set for `data`."""
    h = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
    out, n = [], 0
    for line in record.splitlines():
        if line.split(',')[0] == member:
            line, n = '%s,sha256=%s,%d' % (member, h, len(data)), n + 1
        out.append(line)
    if n != 1:
        raise SystemExit('payload fix: %s not once in RECORD' % member)
    return '\n'.join(out) + '\n'


# /usr/local/cuda of the Full edition is a folder of the project. Its bin/ links every CUDA tool and has the project's own
# nvcc.profile, because nvcc reads the nvcc.profile beside the path it was started from. NVIDIA's nvcc.profile stays as it is.
FRONT = '/usr/lib/nano-reborn/cuda-%s'
FRONT_PROFILE = '''TOP              = $(_HERE_)/..

NVVMIR_LIBRARY_DIR = $(TOP)/$(_NVVM_BRANCH_)/libdevice

LD_LIBRARY_PATH += $(TOP)/lib:
PATH            += $(TOP)/$(_NVVM_BRANCH_)/bin:$(_HERE_):$(TOP)/hostcc:

INCLUDES        +=  "-I$(TOP)/glibc-shim" $(_SPACE_)
INCLUDES        +=  "-I$(TOP)/$(_TARGET_DIR_)/include" $(_SPACE_)

LIBRARIES        =+ $(_SPACE_) "-L$(TOP)/$(_TARGET_DIR_)/lib$(_TARGET_SIZE_)/stubs" "-L$(TOP)/$(_TARGET_DIR_)/lib$(_TARGET_SIZE_)"

CUDAFE_FLAGS    +=
PTXAS_FLAGS     +=
'''
FRONT_README = '''Nano Reborn: CUDA %(ver)s front directory (MIT, Nano Reborn contributors)

/usr/local/cuda points here. bin/ links every tool in %(real)s/bin and carries this project's own
nvcc.profile, which nvcc reads because it sits beside the nvcc it was started as. The profile adds:
  hostcc/      gcc and g++ links to GCC 11, the newest host compiler CUDA %(ver)s accepts
  glibc-shim/  a header that keeps glibc 2.39's SVE math declarations away from nvcc's front end
Every other entry links to NVIDIA's unmodified files in %(real)s, which "nano-reborn-sdk install" places.
'''
