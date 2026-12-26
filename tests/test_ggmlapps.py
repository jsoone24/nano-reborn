# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""llama.cpp and whisper.cpp: they start without the SDK, and find the CUDA module that the SDK payload brings."""
import copy
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'scripts'), str(ROOT / 'scripts/public_edition')]
import make_sdk_payload as P  # noqa: E402
from image import parts  # noqa: E402

# The module names NVIDIA's graphics bundle when it is imported. These tests do not read it, so a checkout without it will do.
with mock.patch.dict(sys.modules):
    for m in [m for m in sys.modules if m.split('.')[0] == 'nano_reborn_sdk']:
        del sys.modules[m]
    from nano_reborn_sdk import common
    with mock.patch.object(common, 'gfx_bundle', return_value=Path('/nonexistent')):
        from nano_reborn_sdk import ggmlapps as G

PARTS = {p['name']: p for p in json.loads((ROOT / 'manifests/image-parts.json').read_text())['parts']}
NAMES = {'llama': 'llama.cpp', 'whisper': 'whisper.cpp'}


def elf(*needed, cubins=()):
    return {'needed': list(needed), 'rpath': [['RUNPATH', '$ORIGIN/../lib']], 'cubins': list(cubins), 'ptx': []}


def start(sdk, *loaded, code=0):
    return {'args': ['x-cli', '--help'], 'sdk': sdk, 'exit_code': code, 'output': '', 'loaded': list(loaded)}


GOOD = {'app': 'whisper.cpp', 'files': dict.fromkeys(f[1:] for f in PARTS['whisper']['links'].values()),
        'install_rc': 0, 'outside_prefix': [], 'models': [], 'build_path_leaks': [],
        'elf': {'opt/x/bin/x-cli': elf('libggml.so.0', 'libc.so.6'),
                'opt/x/lib/libggml.so.0.1.0': elf('libggml-base.so.0'),
                'opt/x/lib/libggml-cpu.so': elf('libggml-base.so.0'),
                'opt/x/lib/libggml-cuda.so': elf('libggml-base.so.0', 'libcudart.so.12', 'libcuda.so.1', cubins=['sm_53'])},
        'qemu': [start(False, 'CPU'), start(True, 'CUDA', 'CPU')]}


class Backends(unittest.TestCase):
    def test_backends_are_modules_in_the_folder_of_the_payload(self):
        for name, app in NAMES.items():
            o = G.cmake_options(app)
            self.assertEqual(o['GGML_BACKEND_DL'], 'ON')
            self.assertEqual(o['BUILD_SHARED_LIBS'], 'ON')
            pattern = P.INPUTS[name][1].format(ed='modern')
            self.assertTrue(pattern.endswith('/install%s/libggml-cuda.so' % o['GGML_BACKEND_DIR']), pattern)

    def test_no_large_reservation_of_addresses(self):
        for app in NAMES.values():
            self.assertEqual(G.cmake_options(app)['GGML_CUDA_NO_VMM'], 'ON')

    def test_the_payload_puts_the_module_there(self):
        with tempfile.TemporaryDirectory() as td:
            so = Path(td) / 'libggml-cuda.so'
            so.write_bytes(b'module')
            got = dict.fromkeys(list(P.INPUTS) + list(P.PYPI), None)
            got.update(llama=so, whisper=so)
            lock = {'components': [], 'payload_links': {}}
            with mock.patch.object(P, 'inputs', return_value=got), mock.patch.object(P.L, 'make', return_value=lock), \
                    mock.patch.object(P.L, 'load_c1', return_value={'id': 'x'}):
                pay = P.collect('modern', Path(td))[0]
        for app in NAMES.values():
            self.assertIn(G.cmake_options(app)['GGML_BACKEND_DIR'] + '/libggml-cuda.so', pay.files)

    def test_the_image_has_the_cpu_module_only(self):
        for name, app in NAMES.items():
            row, = PARTS[name]['copy']
            self.assertEqual(row['to'], G.APPS[app]['prefix'])
            skip = parts.skipper(row['skip'])
            for f in ('libggml-cuda.so', 'libggml-cuda.so.0', 'libggml-cuda.so.0.29.0'):
                self.assertTrue(skip('lib/' + f), f)
            for f in ('lib/libggml-cpu.so', 'lib/libggml.so.0', 'bin/%s-cli' % name):
                self.assertFalse(skip(f), f)


class Patch(unittest.TestCase):
    FILE = ROOT / 'examples/nano_reborn_sdk/ggml' / G.APPS['llama.cpp']['patch']
    DIRECT = r'(ggml_backend_(cpu|cuda)_|ggml_[gs]et_f32_)\w+ ?\('

    def test_the_two_tools_name_no_backend(self):
        text = self.FILE.read_text()
        self.assertIn('\n-    if (NOT GGML_BACKEND_DL AND GGML_CPU)\n', text)
        added = [line for line in text.splitlines() if line.startswith('+')]
        self.assertFalse([line for line in added if re.search(self.DIRECT, line)])

    def test_it_applies_to_the_pinned_source(self):
        a = G.APPS['llama.cpp']
        arc = G.SRC / 'dl' / a['file']
        if not arc.is_file() or not shutil.which('patch'):
            self.skipTest('no llama.cpp archive')
        self.assertEqual(G.sha(arc), a['sha256'])
        names = [a['dir'] + '/' + n for n in re.findall(r'^--- a/(\S+)', self.FILE.read_text(), re.M)]
        with tempfile.TemporaryDirectory() as td:
            with tarfile.open(arc) as t:
                t.extractall(td, members=[t.getmember(n) for n in names], filter='data')
            subprocess.run(['patch', '-p1', '--batch', '--fuzz=0', '-s', '-i', self.FILE], cwd=Path(td) / a['dir'], check=True)
            for n in names[1:]:
                self.assertNotRegex((Path(td) / n).read_text(), r'\n *[^/\n ][^/\n]*' + self.DIRECT)


class Pass(unittest.TestCase):
    def test_good(self):
        self.assertTrue(G.ok(GOOD))

    def test_a_program_linked_to_the_cuda_backend_fails(self):
        for lib in ('libggml-cuda.so.0', 'libcudart.so.12', 'libcuda.so.1', 'libcublas.so.12'):
            rec = copy.deepcopy(GOOD)
            rec['elf']['opt/x/lib/libggml.so.0.1.0']['needed'].append(lib)
            self.assertFalse(G.ok(rec), lib)

    def test_the_image_links_every_program_and_no_other(self):
        for name, app in NAMES.items():
            self.assertEqual(G.programs(app), sorted(PARTS[name]['links'].values()))
        for name in ('llama-cvector-generator', 'llama-export-lora'):
            self.assertIn('/opt/llama.cpp/bin/' + name, G.programs('llama.cpp'))
        fewer = dict(list(GOOD['files'].items())[1:])
        for files in (fewer, dict(GOOD['files'], **{'opt/whisper.cpp/bin/new-tool': None})):
            self.assertFalse(G.ok(dict(GOOD, files=files)))

    def test_the_image_list_is_no_input_of_the_build_step(self):
        """build-all.py follows the files that a script names. image-parts.json leads to nearly all scripts, so every change
        would build ggml, ONNX Runtime and jetson-inference again."""
        self.assertNotIn('image-parts.json', (ROOT / 'scripts/nano_reborn_sdk/ggmlapps.py').read_text())

    def test_the_start_check_covers_both_states(self):
        for rows in ([start(False, code=127), start(True, 'CUDA', 'CPU')], [start(False), start(True, 'CUDA', 'CPU')],
                     [start(False, 'CPU'), start(True, 'CPU')], [start(False, 'CPU')]):
            self.assertFalse(G.ok(dict(GOOD, qemu=rows)))


if __name__ == '__main__':
    unittest.main()
