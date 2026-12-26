import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import labremote
from labprocess import run


class RemoteScriptTests(unittest.TestCase):
    def setUp(self):
        self.payload = 'printf "CPU_SMOKE_PASS sum=5050\\n"\nprintf "example stderr\\n" >&2\n'
        self.digest = hashlib.sha256(self.payload.encode()).hexdigest()
        self.directory = None
        self.serial = 'test-' + uuid.uuid4().hex
        self.lockdir = Path('/tmp/nano-reborn-lab-lock-' + hashlib.sha256(self.serial.encode()).hexdigest())

    def tearDown(self):
        if self.directory:
            shutil.rmtree(self.directory)
        if self.lockdir.is_dir() and not self.lockdir.is_symlink():
            shutil.rmtree(self.lockdir)
        elif self.lockdir.is_symlink():
            self.lockdir.unlink()

    def deploy(self):
        r = run(['sh', '-s'], data=labremote.deploy_body(self.payload))
        self.directory = labremote.directory_from_output(r['stdout'])
        self.assertEqual(r['exit_code'], 0)
        return r

    def test_end_to_end_deploy_execute_retrieve(self):
        self.deploy()
        r = run(['sh', '-s'], data=labremote.retrieve_body(self.directory, self.digest))
        self.assertEqual(r['exit_code'], 0, r)
        files = labremote.decode_logs(r['stdout'], self.digest)
        self.assertEqual(files['stdout.log'], b'CPU_SMOKE_PASS sum=5050\n')
        self.assertEqual(files['stderr.log'], b'example stderr\n')
        self.assertEqual(files['exit.code'], b'0\n')

    def test_nonzero_retains_logs(self):
        self.payload += 'exit 7\n'
        r = run(['sh', '-s'], data=labremote.deploy_body(self.payload))
        self.directory = labremote.directory_from_output(r['stdout'])
        self.assertEqual(r['exit_code'], 7)
        self.assertEqual((Path(self.directory)/'exit.code').read_text(), '7\n')
        self.assertTrue((Path(self.directory)/'stdout.log').is_file())

    def test_observation_protocol_roundtrip_and_missing_file_rejection(self):
        # Checks the protocol on this computer only, not tegrastats itself.
        r = run(['sh', '-s'], data=labremote.deploy_body(self.payload, observe=True))
        self.directory = labremote.directory_from_output(r['stdout'])
        self.assertEqual(r['exit_code'], 0, r)
        r = run(['sh', '-s'], data=labremote.retrieve_body(self.directory, self.digest, observe=True))
        self.assertEqual(r['exit_code'], 0, r)
        files = labremote.decode_logs(r['stdout'], self.digest, observe=True)
        self.assertEqual(files['exit.code'], b'0\n')
        self.assertEqual(set(files), set(labremote.FILES + labremote.OBSERVATION_FILES))
        with self.assertRaises(ValueError):
            labremote.decode_logs(r['stdout'], self.digest)
        (Path(self.directory)/'telemetry.log').unlink()
        r = run(['sh', '-s'], data=labremote.retrieve_body(self.directory, self.digest, observe=True))
        self.assertNotEqual(r['exit_code'], 0)
        self.assertNotIn('LABFILE:', r['stdout'])

    def test_tampered_artifact_rejected_on_retrieval(self):
        self.deploy()
        (Path(self.directory)/'smoke.sh').write_text('exit 0\n')
        r = run(['sh', '-s'], data=labremote.retrieve_body(self.directory, self.digest))
        self.assertNotEqual(r['exit_code'], 0)
        self.assertNotIn('LABFILE:', r['stdout'])

    def test_symlink_log_rejected(self):
        self.deploy()
        log = Path(self.directory)/'stdout.log'; log.unlink(); log.symlink_to('/etc/os-release')
        r=run(['sh','-s'],data=labremote.retrieve_body(self.directory,self.digest))
        self.assertNotEqual(r['exit_code'],0)
        self.assertNotIn('LABFILE:',r['stdout'])

    def test_incomplete_logs_rejected(self):
        self.deploy(); (Path(self.directory)/'exit.code').unlink()
        r=run(['sh','-s'],data=labremote.retrieve_body(self.directory,self.digest))
        self.assertNotEqual(r['exit_code'],0)

    def test_remote_lock_collision_and_release(self):
        script = labremote.remote_lock(self.serial) + 'echo READY\nread waiting\n'
        with subprocess.Popen(['sh','-c',script],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) as p:
            self.assertEqual(p.stdout.readline().strip(),'READY')
            r=run(['sh','-c', 'set -e\n'+labremote.remote_lock(self.serial)])
            self.assertEqual(r['exit_code'],73)
            p.communicate('\n',timeout=2)
        self.assertEqual(run(['sh','-c','set -e\n'+labremote.remote_lock(self.serial)])['exit_code'],0)

    def test_remote_lock_symlink_refused(self):
        with tempfile.TemporaryDirectory() as d:
            self.lockdir.symlink_to(d)
            r=run(['sh','-c','set -e\n'+labremote.remote_lock(self.serial)])
            self.assertNotEqual(r['exit_code'],0)
            self.assertFalse((Path(d)/'lock').exists())

    def test_protocol_rejects_injection_duplicates_missing(self):
        for directory in ('/tmp/x', '/tmp/nano-reborn-lab.abcdefghij;id', '/tmp/nano-reborn-lab.../../etc'):
            with self.assertRaises(ValueError): labremote.retrieve_body(directory,self.digest)
        data='LABFILE:stdout.log:'+base64.b64encode(b'abc').decode()+'\n'
        for output in (data,data+data,'LABFILE:../../etc/passwd:YWJj\n','garbage'):
            with self.assertRaises(ValueError): labremote.decode_logs(output,self.digest)

    def test_guard_rejects_this_x86_host_before_write(self):
        r=run(['sh','-s'],data=labremote.deploy(self.serial,self.payload))
        self.assertNotEqual(r['exit_code'],0)
        self.assertNotIn('REMOTE_DIR=',r['stdout'])
        self.assertFalse(self.lockdir.exists())
