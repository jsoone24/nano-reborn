# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Loader of the Python module vpi (VPI 2.4.8).

Python opens extension modules with "resolve every function now". The libraries below VPI name functions of NVIDIA's
PVA driver that this board does not have and that are never called here, so that would stop the import. This file asks
for the C default instead, "resolve a function when it is called", for this one module only.
"""
import importlib.util
import os
import sys


def _load():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_vpi2', 'vpi.cpython-312-aarch64-linux-gnu.so')
    spec = importlib.util.spec_from_file_location('vpi', path)
    before = sys.getdlopenflags()
    sys.setdlopenflags(os.RTLD_LAZY | os.RTLD_LOCAL)
    try:
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.setdlopenflags(before)
    return module


sys.modules['vpi'] = _load()
