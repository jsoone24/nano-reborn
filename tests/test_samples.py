# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The sample programs: jnr-samples and jnr-r32-run of the board, and the sample trees of scripts/nano_reborn_sdk/samples.py.
Nothing here needs NVIDIA files."""
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
EX = ROOT / 'examples/nano_reborn_sdk'
sys.path.insert(0, str(ROOT / 'scripts'))
from nano_reborn_sdk import samples as P  # noqa: E402


def load(path):
    loader = importlib.machinery.SourceFileLoader('jnr_samples', str(path))
    spec = importlib.util.spec_from_loader('jnr_samples', loader)
    mod = importlib.util.module_from_spec(spec)
    old, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old
    return mod


J = load(EX / 'tools/jnr-samples')
ARCHIVES = json.loads(P.ARCHIVES.read_text())['archives']


def row(start):
    return next(a for a in ARCHIVES if a['name'].startswith(start + ' '))


class Folder(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def file(self, rel, text='', mode=0o644):
        p = self.d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        p.chmod(mode)
        return p


class Tool(Folder):
    CUDA = 'usr/local/cuda-11.8/samples/'

    def setUp(self):
        super().setUp()
        self.file('usr/local/cuda-11.8/samples/Common/helper.h')
        # stands in for a sample: its Makefile makes a program
        make = 'all:\n\tprintf "$(SMS)" > sms.txt\n\tcp /bin/true $(notdir $(CURDIR))\n'
        for n in ('0_Introduction/one', '0_Introduction/simpleIPC', '5_Domain_Specific/two'):
            self.file(self.CUDA + 'Samples/%s/Makefile' % n, make)
        self.file(self.CUDA + 'Samples/0_Introduction/bad/Makefile', 'all:\n\t@echo "x.c:1: error: no such thing" >&2; exit 1\n')
        self.file('opt/nvidia/vpi2/samples/one/CMakeLists.txt')
        self.file('opt/nvidia/vpi2/samples/16-py/main.py', 'import sys\nprint("args", sys.argv[1:])\n')
        places = self.file('places.json', json.dumps({'edition': 'full', 'root': str(self.d), 'cuda': str(self.d / 'cuda'), 'gxx': 'g++',
                                                      'path': os.environ['PATH']}))
        self.env = dict(os.environ, JNR_SAMPLES_PLACES=str(places), HOME=str(self.d))

    def tool(self, *a):
        r = subprocess.run([sys.executable, '-I', str(EX / 'tools/jnr-samples'), *a], env=self.env, capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def test_list(self):
        rc, out, _ = self.tool('list')
        self.assertEqual(rc, 0)
        self.assertRegex(out, r'CUDA \(cuda\): 4 samples')
        self.assertRegex(out, r'simpleIPC +NVIDIA does not support this on Jetson')
        self.assertIn('VPI 2.4.8 (vpi2): 2 samples', out)
        self.assertIn('cuDNN: not installed', out)
        self.assertEqual(self.tool('list', 'cars')[0], 2)

    def test_build_and_run(self):
        rc, out, err = self.tool('build', 'cuda/one', 'two', 'simpleIPC', '--dir', str(self.d / 'w'), '--jobs', '1')
        self.assertEqual((rc, err), (0, ''), out)
        self.assertRegex(out, r'not for the Nano +cuda/simpleIPC')
        self.assertIn('2 built', out)
        d = self.d / 'w/cuda/Samples/0_Introduction/one'
        self.assertEqual((d / 'sms.txt').read_text(), '53')
        self.assertFalse((self.d / self.CUDA / 'Samples/0_Introduction/one/one').exists())       # the sources stay as they are
        rc, out, _ = self.tool('run', '--dir', str(self.d / 'w'), 'two')
        self.assertEqual(rc, 0)
        self.assertIn('Samples/5_Domain_Specific/two', out)

    def test_failure(self):
        rc, out, _ = self.tool('build', '--dir', str(self.d / 'w'), 'bad', 'two', '--jobs', '1')
        self.assertEqual(rc, 1)
        self.assertRegex(out, r'failed +cuda/bad +.*error: no such thing')
        self.assertIn('1 built, 1 failed', out)

    def test_python_sample(self):
        rc, out, _ = self.tool('build', 'vpi2/16-py', '--dir', str(self.d / 'w'))
        self.assertEqual(rc, 0, out)
        rc, out, _ = self.tool('run', '--dir', str(self.d / 'w'), '16-py', 'cuda', '--x')
        self.assertIn("args ['cuda', '--x']", out)

    def test_vpi2_linker_option(self):
        """cuPVA names a function that no library of the Nano has; without the option no VPI 2.4.8 program can be linked"""
        self.file('bin/cmake', '#!/bin/sh\necho "$@" > "%s/args"\nprintf "all:\\n\\tcp /bin/true prog\\n" > "$4/Makefile"\n' % self.d, 0o755)
        self.file('places.json', json.dumps(dict(json.loads((self.d / 'places.json').read_text()), path='%s/bin:%s' % (self.d, os.environ['PATH']))))
        self.env['PATH'] = '%s/bin:%s' % (self.d, os.environ['PATH'])
        self.tool('build', 'vpi2/one', '--dir', str(self.d / 'w'))
        self.assertIn('-DCMAKE_EXE_LINKER_FLAGS=-Wl,--allow-shlib-undefined', (self.d / 'args').read_text())

    def test_messages(self):
        self.assertIn('more than one sample has this name: cuda/one, vpi2/one', self.tool('run', 'one')[2])
        self.assertIn('no sample is called three', self.tool('build', 'three')[2])
        self.assertIn('the samples of cuDNN are not installed', self.tool('build', 'cudnn')[2])
        self.assertIn('two is not built yet: jnr-samples build cuda/two', self.tool('run', 'two')[2])
        rc, out, _ = self.tool('run', 'simpleIPC')
        self.assertEqual(rc, 3)
        self.assertIn('simpleIPC does not run on the Nano.', out)

    def test_ready_program(self):
        rel = self.CUDA + 'bin/aarch64/linux/release/'
        self.file(rel + 'two', '#!/bin/sh\npwd; cat k.ptx; echo "$@"\n', 0o755)
        self.file(rel + 'two.files/k.ptx', 'KERNEL\n')
        self.file(rel + 'programs.json', json.dumps({'two': {'program': 'two', 'files': ['two.files/k.ptx']}}))
        self.assertRegex(self.tool('list', 'cuda')[1], r'two +ready to run')
        rc, out, _ = self.tool('run', '--dir', str(self.d / 'w'), 'two', '-a', 'b')
        self.assertEqual(rc, 0)
        self.assertIn('KERNEL\n-a b\n', out)
        self.assertIn(str(self.d / 'w/cuda/Samples/5_Domain_Specific/two') + '\n', out)
        self.assertTrue((self.d / 'w/cuda/Common/helper.h').is_file())

    def test_edition(self):
        for text, want in (('{"edition": "modern"}', 'modern'), ('{"edition": "full", "note": "not modern"}', 'full')):
            with mock.patch.object(Path, 'read_text', lambda p, text=text: text):
                self.assertEqual(J.Board.read_edition(), want)
        with mock.patch.object(Path, 'read_text', lambda p: '{"edition": "other"}'), self.assertRaises(J.Stop):
            J.Board.read_edition()

    def test_nested_kernels_only_on_full(self):
        for v in ('11.8', '12.9'):
            self.file('usr/local/cuda-%s/samples/Samples/3_CUDA_Features/cdpX/Makefile' % v)
        self.assertRegex(self.tool('list', 'cuda')[1], r'cdpX *\n')
        p = json.loads((self.d / 'places.json').read_text())
        self.file('places.json', json.dumps(dict(p, edition='modern')))
        self.assertRegex(self.tool('list', 'cuda')[1], r'cdpX +needs GPU code that starts other GPU code')

    def test_vpi_engines(self):
        self.file('opt/nvidia/vpi2/samples/13-optflow_dense/CMakeLists.txt')
        self.assertRegex(self.tool('list', 'vpi2')[1], r'13-optflow_dense +needs an optical flow engine')
        self.assertEqual(self.tool('run', '13-optflow_dense', 'ofa')[0], 3)
        rc, out, _ = self.tool('run', '16-py', 'pva-nvenc-vic', 'a.png')
        self.assertEqual(rc, 3)
        self.assertIn('needs a vision accelerator (PVA) and the motion search engine', out)
        self.assertIn('is not built yet', self.tool('run', '16-py', 'cuda', 'a.png')[2])

    def test_manual_page_has_every_option_and_set(self):
        page = (ROOT / 'docs/man/man1/jnr-samples.1').read_text().replace('\\-', '-')
        for word in ('--dir', '--jobs', '--clean', '--verbose', 'deps', *J.SETS):
            self.assertIn(word, page)

    def test_every_reason_is_a_sentence(self):
        for n, why in [('cdp', J.NESTED), *J.NOT_HERE.items(), *J.NOT_HERE_R36.items(), *J.NOT_HERE_VPI['vpi1'].items(), *J.NOT_HERE_VPI['vpi2'].items()]:
            self.assertRegex(why, r'^(needs|NVIDIA does not support) ', n)
            self.assertNotIn('%', why, n)


class R32Run(Folder):
    """jnr-r32-run, with other folders and a loader that shows what it gets"""

    def setUp(self):
        super().setUp()
        loader = self.file('ld.so', '#!/bin/sh\necho "LD=$LD_LIBRARY_PATH A=$A SECRET=$SECRET"; for a; do echo "[$a]"; done\n', 0o755)
        text = (EX / 'tools/jnr-r32-run').read_text()
        for a, b in (('/lib/ld-linux-aarch64.so.1', str(loader)), ('/opt/nvidia-gfx-r32/current', str(self.d / 'g3')),
                     ('/opt/nano-reborn/sdk-kit', str(self.d / 'kit'))):
            self.assertIn(a, text)
            text = text.replace(a, b)
        self.tool = self.file('jnr-r32-run', text, 0o755)
        self.prog = self.file('prog', '#!/bin/sh\n', 0o755)
        (self.d / 'g3/lib').mkdir(parents=True)

    def call(self, *a, **env):
        r = subprocess.run([str(self.tool), *a], env=dict({'PATH': os.environ['PATH']}, **env), capture_output=True, text=True)
        return r.returncode, r.stdout, r.stderr

    def test_arguments_and_environment(self):
        rc, out, _ = self.call(str(self.prog), 'a b', '--', '*', A='x y', SECRET='s', LD_LIBRARY_PATH='/r36', JNR_R32_KEEP_ENV='A')
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines()[1:], ['[--inhibit-cache]', '[%s]' % self.prog, '[a b]', '[--]', '[*]'])
        self.assertRegex(out, r'^LD=\S+ A=x y SECRET=\n')
        self.assertNotIn('/r36', out)

    def test_refusals(self):
        self.assertEqual(self.call()[0], 64)
        self.assertEqual(self.call(str(self.prog), LD_PRELOAD='x', JNR_R32_KEEP_ENV='LD_PRELOAD')[0], 65)
        self.assertEqual(self.call(str(self.d / 'none'))[0], 127)
        shutil.rmtree(self.d / 'g3')
        self.assertEqual(self.call(str(self.prog))[0], 69)


@unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
class LowerPtx(Folder):
    CUDA_H = '''#include <stddef.h>
typedef int CUresult; typedef void *CUmodule, *CUlinkState; typedef int CUjit_option;
typedef enum { CU_JIT_INPUT_CUBIN, CU_JIT_INPUT_PTX } CUjitInputType;
'''
    TEST = r'''#include "SOURCE"
#include <assert.h>
static char seen[256]; static size_t size;
CUresult __real_cuModuleLoadDataEx(CUmodule *m, const void *i, unsigned o, CUjit_option *a, void **v)
{ snprintf(seen, sizeof seen, "%s", (const char *)i); return 7; }
CUresult __real_cuLinkAddData_v2(CUlinkState s, CUjitInputType t, void *d, size_t n, const char *c, unsigned o, CUjit_option *a, void **v)
{ memcpy(seen, d, n); size = n; return 9; }
static void load(const char *in, const char *want)
{ assert(__wrap_cuModuleLoadDataEx(0, in, 0, 0, 0) == 7); assert(!strcmp(seen, want)); }
int main(void)
{
    load("//\n// x\n\n.version 8.8\n.target sm_53\n", "//\n// x\n\n.version 8.5\n.target sm_53\n");
    load(".version 9.0\n", ".version 8.5\n");
    load(".version 8.5\n", ".version 8.5\n");
    load(".version 7.8\n.t", ".version 7.8\n.t");
    load("\x7f" "ELF\n.version 8.8", "\x7f" "ELF\n.version 8.8");
    assert(__wrap_cuLinkAddData_v2(0, CU_JIT_INPUT_PTX, ".version 8.10\n.k", 17, "", 0, 0, 0) == 9);
    assert(!strcmp(seen, ".version 8.5\n.k") && size == 16);
    __wrap_cuLinkAddData_v2(0, CU_JIT_INPUT_CUBIN, ".version 8.8", 13, "", 0, 0, 0);
    assert(!strcmp(seen, ".version 8.8"));
    return 0;
}
'''

    def test_version(self):
        self.file('cuda.h', self.CUDA_H)
        self.file('t.c', self.TEST.replace('SOURCE', str(EX / 'src/lower_ptx_version.c')))
        subprocess.run(['cc', '-Wall', '-Werror', '-Wno-unused-parameter', '-I', str(self.d), str(self.d / 't.c'), '-o', str(self.d / 't')], check=True)
        subprocess.run([str(self.d / 't')], check=True)


class Tree(Folder):
    def test_notice(self):
        self.file('a.h', '/* Any use, reproduction, disclosure, or distribution of this software\n * and related documentation outside the '
                         'terms of the EULA\n * is strictly prohibited.\n */')
        self.file('b.h', 'Redistribution and use in source and binary forms')
        self.file('c.cpp', '// distribution outside the terms of the EULA is strictly\n// prohibited.\n')
        self.file('data/warandpeace.txt', 'smoking is strictly prohibited')
        self.assertEqual(P.notices(self.d), ['a.h', 'c.cpp'])

    def test_own_files_have_no_notice(self):
        for p in P.OWN.rglob('*'):
            if p.is_file():
                self.assertIn('SPDX-License-Identifier: MIT', p.read_text(), p)
        self.assertEqual(P.notices(P.OWN), [])

    def test_licences_of_others(self):
        text = P.THIRD_PARTY.read_text()
        for word in ('interval/boost/', 'Boost Software License - Version 1.0', 'must be included in all copies', 'linmath.h', 'Apache-2.0'):
            self.assertIn(word, text)
        rows = {c['name']: c for c in json.loads((ROOT / 'manifests/public-edition/components.json').read_text())['components']}
        for v in ('11.8', '12.9'):          # this project passes the samples on, so their licences go into the image's list
            c = rows['cuda-samples-' + v]
            self.assertEqual(c['status'], 'ship')
            for n in ('LICENSE', 'LICENSE.third-party'):
                self.assertIn('payload:/usr/local/cuda-%s/samples/%s' % (v, n), c['licence_text'])

    def test_test_build_needs_a_folder(self):
        with self.assertRaisesRegex(SystemExit, 'name a folder'), mock.patch.object(P, 'noble', side_effect=AssertionError):
            P.main(['full', '--only', 'cuda/vectorAdd'])

    def test_ptx_dump(self):
        P.ptx_dump(self.d, '.version 6.4\n.target sm_50\n', 64)
        c, h = ((self.d / ('matrixMul_kernel_64_ptxdump.' + x)).read_text() for x in 'ch')
        self.assertEqual(bytes(int(x, 16) for x in re.findall(r'0x(\w\w),', c)), b'.version 6.4\n.target sm_50\n\0')
        self.assertIn('extern unsigned char matrixMul_kernel_64_ptxdump[28];', h)

    def test_build_files(self):
        p = self.file('x/Makefile', 'LIBRARIES += -lcublas_static -lcublasLt_static -lnppif_static -lcudart_static\n')
        P._makefile(p)
        self.assertEqual(p.read_text(), 'LIBRARIES += -lcublas -lcublasLt -lnppif -lcudart\n')
        p = self.file('x/CMakeLists.txt', 'set(CMAKE_CUDA_ARCHITECTURES 50 52 60 61)\nif(X)\n    set(CMAKE_CUDA_ARCHITECTURES 72 87 101)\n')
        P._cmakelists(p)
        self.assertEqual(p.read_text(), 'set(CMAKE_CUDA_ARCHITECTURES 53)\nif(X)\n    set(CMAKE_CUDA_ARCHITECTURES 53)\n')
        p = self.file('ptxjit/CMakeLists.txt', '    COMMAND ${CMAKE_CUDA_COMPILER} -o ${CUDA_PTX_FILE} -ptx ${CUDA_KERNEL_SOURCE}\n')
        P._cmakelists(p)
        self.assertIn('-ptx ${CUDA_KERNEL_SOURCE} -arch=compute_53\n', p.read_text())
        self.assertIn('.version 8.5', p.read_text())
        with self.assertRaises(SystemExit):          # a new version of the samples must not pass unseen
            P._cmakelists(self.file('memMapIPCDrv/CMakeLists.txt', 'nothing\n'))

    def test_driver_ptx_is_one_number(self):
        c = (EX / 'src/lower_ptx_version.c').read_text()
        self.assertEqual('.'.join(re.search(r'DRIVER_PTX_%s (\d+)' % x, c)[1] for x in ('MAJOR', 'MINOR')), P.DRIVER_PTX)

    def test_pack(self):
        tree = self.d / 'tree'
        for n, text in (('good', ''), ('particles', ''), ('cdpX', '-lcudadevrt'), ('rt', '-lcudart_static')):
            self.file('tree/Samples/0/%s/Makefile' % n, text)
            self.file('b/%s/%s' % (n, n), 'program ' + n, 0o755)
        self.file('b/good/good.ptx', 'ptx')
        res = {'cuda/' + n: {'state': 'built', 'programs': [str(self.d / 'b' / n / n)]} for n in ('good', 'particles', 'cdpX', 'rt')}
        res['cudnn/good'] = {'state': 'built', 'programs': []}

        def strip(cmd, **k):
            shutil.copyfile(cmd[-1], cmd[3])
        with mock.patch.object(P, 'run', strip), mock.patch.object(P.B, 'env_for', lambda ed: {}):
            rec, why = P.pack('full', self.d / 'out', tree, res)
        self.assertEqual(rec['good']['files'], ['good.files/good.ptx'])
        self.assertEqual(sorted(why), ['cdpX', 'particles', 'rt'])
        top = tree / 'bin/aarch64/linux/release'
        self.assertEqual(sorted(p.name for p in top.iterdir()), ['good', 'good.files', 'programs.json'])
        self.file('b/good/good', 'built in %s/x' % (self.d / 'out'))
        with mock.patch.object(P, 'run', strip), mock.patch.object(P.B, 'env_for', lambda ed: {}), self.assertRaises(SystemExit):
            P.pack('full', self.d / 'out', tree, res)


class Installer(unittest.TestCase):
    """The installer brings what the image must not have"""

    def test_files_with_a_notice(self):
        r = row('cuda-samples-10-2')
        for ed, v in (('full', '11.8'), ('modern', '12.9')):
            got = sorted(d.split('/')[-2] + '/' + d.split('/')[-1] for _, d in r['place'][ed] if d.startswith('/usr/local/cuda-%s/samples/' % v))
            self.assertEqual(got, sorted(P.NVIDIA_FILES))

    def test_sources_of_all_sets(self):
        for name, dest in (('nvidia-l4t-jetson-multimedia-api 32.7.6-20241104234540', '/usr/src/jetson_multimedia_api_r32'),
                           ('vpi2-samples 2.4.8', '/opt/nvidia/vpi2')):
            r = next(a for a in ARCHIVES if a['name'] == name)
            for ed in ('full', 'modern'):
                self.assertTrue([d for _, d in r['place'][ed] if d.startswith(dest)], (name, ed))

    def test_payload_has_the_tools(self):
        s = (ROOT / 'scripts/public_edition/make_sdk_payload.py').read_text()
        for n in ('jnr-samples', 'jnr-r32-run', 'lower_ptx_version.c'):
            self.assertIn("'%s'" % n, s)


if __name__ == '__main__':
    unittest.main()
