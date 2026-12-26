# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""VPI 2.4.8 under the name vpi2: `import vpi2` is the same module as `import vpi` when that one is VPI 2."""
import sys

import vpi

if not vpi.__version__.startswith('2.'):
    raise ImportError('vpi2 needs the VPI 2 module, but "vpi" is version ' + vpi.__version__)
sys.modules[__name__] = vpi
