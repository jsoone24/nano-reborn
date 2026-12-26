import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from labprocess import run


class ProcessTests(unittest.TestCase):
    def test_output_flood(self):
        r = run([sys.executable, '-c', 'import os;\nwhile True: os.write(1,b"x"*4096)'], max_output=8192)
        self.assertEqual(r['exit_code'], 125)
        self.assertEqual(len(r['stdout']), 8192)

    def test_timeout_kills_grandchild(self):
        with tempfile.TemporaryDirectory() as d:
            marker = str(Path(d)/'late-write')
            child = 'import time,pathlib;time.sleep(.6);pathlib.Path(' + repr(marker) + ').touch()'
            parent = 'import subprocess,sys,time;subprocess.Popen([sys.executable,"-c",' + repr(child) + ']);time.sleep(20)'
            r = run([sys.executable, '-c', parent], timeout=.15)
            self.assertEqual(r['exit_code'], 124)
            time.sleep(.65)
            self.assertFalse(Path(marker).exists())

    def test_dead_parent_inherited_pipe(self):
        r = run([sys.executable, '-c', 'import subprocess,sys;subprocess.Popen([sys.executable,"-c","import time; time.sleep(10)"])'], timeout=.1)
        self.assertEqual(r['exit_code'], 124)

    def test_input_and_invalid_utf8(self):
        r = run([sys.executable, '-c', 'import sys;sys.stdout.buffer.write(sys.stdin.buffer.read()+b"\\xff")'], data='abc')
        self.assertEqual(r['exit_code'], 0)
        self.assertEqual(r['stdout'], 'abc\ufffd')

    def test_partial_timeout_output(self):
        r=run([sys.executable,'-c','import time;print("before",flush=True);time.sleep(20)'],timeout=3)
        self.assertEqual(r['exit_code'],124)
        self.assertEqual(r['stdout'],'before\n')
