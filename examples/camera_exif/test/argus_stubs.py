#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""argus_stubs.py ARGUS_INCLUDE_DIR > argus_stubs.h

Reads the public Argus headers and writes, for each interface that nvarguscamerasrc uses, a struct Stub_<interface> whose
functions do nothing and return an empty value. argus_mock.cpp fills in the ones that matter for the test."""
import re
import sys
from pathlib import Path

WANT = {'Argus': 'ICameraProvider ICaptureSession IEventProvider IEventQueue IEvent IEGLOutputStreamSettings IEGLOutputStream '
                 'ICaptureMetadata IRequest IAutoControlSettings ISourceSettings ISensorMode ICameraProperties IDenoiseSettings '
                 'IEdgeEnhanceSettings'.split(),
        'EGLStream': 'IFrameConsumer IFrame IArgusCaptureMetadata'.split()}

text = ''
for p in sorted(Path(sys.argv[1]).rglob('*.h')):
    text += re.sub(r'//[^\n]*', '', re.sub(r'/\*.*?\*/', '', p.read_text(), flags=re.S)) + '\n'
print('#pragma once\n#include <Argus/Argus.h>\n#include <EGLStream/EGLStream.h>\n#include <EGLStream/ArgusCaptureMetadata.h>\n'
      '#include <EGLStream/NV/ImageNativeBuffer.h>\n#include <cstdlib>\n#include <type_traits>\nusing namespace Argus;\nusing namespace EGLStream;\n'
      'template <typename T> T nothing() {\n  if constexpr (std::is_void_v<T>) return;\n'
      '  else if constexpr (std::is_default_constructible_v<std::decay_t<T>>) { static std::decay_t<T> v{}; return static_cast<T>(v); }\n'
      '  else abort(); // a named type without an empty value: the element does not ask for it\n}')
for space, names in WANT.items():
    for name in names:
        m = re.search(r'\bclass %s\s*:\s*public\s+(?:Argus::)?Interface\s*\{(.*?)\n\};' % name, text, re.S)
        if not m:
            sys.exit('no class ' + name)
        print('struct Stub_%s : public %s::%s {' % (name, space, name))
        for f in re.finditer(r'virtual\s+([^;{}]*?)\s*([A-Za-z_]\w*)\s*\(([^;{}]*)\)\s*(const)?\s*=\s*0\s*;', m.group(1), re.S):
            ret, fn, args, const = f.groups()
            print('  %s %s(%s) %s override { return nothing<%s>(); }' % (ret, fn, ' '.join(args.split()), const or '', ret))
        print('};')
