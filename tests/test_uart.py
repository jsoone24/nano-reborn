import hashlib
import json
import os
from pathlib import Path
import pty
import select
import sys
import tempfile
import termios
import threading
import time
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import labuart


class UARTTests(unittest.TestCase):
    def setUp(self):
        self.master, self.slave = pty.openpty()
        self.port = os.ttyname(self.slave)
        self.original = termios.tcgetattr(self.slave)
        self.temp = tempfile.TemporaryDirectory()
        self.out = Path(self.temp.name)

    def tearDown(self):
        os.close(self.slave)
        if self.master is not None:
            os.close(self.master)
        self.temp.cleanup()

    def capture(self, producer, **options):
        ready = threading.Event()
        thread = threading.Thread(target=lambda: (ready.wait(2), producer()))
        thread.start()
        try:
            return labuart.capture(self.port, 115200, .15, self.out, mock=True, ready=ready.set, **options)
        finally:
            thread.join(3)
            self.assertFalse(thread.is_alive())

    def test_raw_bytes_timestamps_restore_no_transmit(self):
        payload = b'boot\r\n\x00\xff\x1b[31mtest\r\n'
        result = self.capture(lambda: os.write(self.master, payload))
        self.assertEqual(result['status'], 'PASS')
        self.assertEqual(result['evidence_class'], 'MOCK')
        self.assertEqual((self.out/'uart.raw').read_bytes(), payload)
        self.assertEqual(result['raw_sha256'], hashlib.sha256(payload).hexdigest())
        chunks = [json.loads(x) for x in (self.out/'uart.chunks.jsonl').read_text().splitlines()]
        self.assertEqual(sum(c['length'] for c in chunks), len(payload))
        self.assertEqual(chunks[0]['offset'], 0)
        self.assertGreaterEqual(chunks[0]['monotonic_seconds'], 0)
        self.assertEqual(termios.tcgetattr(self.slave), self.original)
        self.assertEqual(select.select([self.master], [], [], 0)[0], [])

    def test_silent_is_not_run(self):
        result = self.capture(lambda: None)
        self.assertEqual(result['status'], 'NOT_RUN')
        self.assertEqual(result['bytes'], 0)

    def test_limit_preserves_prefix(self):
        result = self.capture(lambda: os.write(self.master, b'x'*100), max_bytes=16)
        self.assertEqual(result['status'], 'FAIL')
        self.assertEqual(result['stop_reason'], 'BYTE_LIMIT')
        self.assertEqual((self.out/'uart.raw').read_bytes(), b'x'*16)

    def test_disconnect_is_failure(self):
        def disconnect():
            os.write(self.master, b'partial\n')
            time.sleep(.04)
            os.close(self.master)
            self.master = None
        result = self.capture(disconnect)
        self.assertEqual(result['status'], 'FAIL')
        self.assertIn(b'partial', (self.out/'uart.raw').read_bytes())

    def test_exclusive_access(self):
        results = []
        def second():
            other = self.out/'other'; other.mkdir()
            results.append(labuart.capture(self.port, 115200, .01, other, mock=True))
        self.capture(second)
        self.assertEqual(results[0]['status'], 'BLOCKED')

    def test_physical_cli_rejects_pty(self):
        with self.assertRaises(labuart.CaptureBlocked):
            labuart.capture(self.port, 115200, .01, self.out)

    def test_invalid_parameters(self):
        for seconds in (0, -1, float('nan'), float('inf'), 3601):
            with self.assertRaises(labuart.CaptureBlocked):
                labuart.capture(self.port, 115200, seconds, self.out, mock=True)
        with self.assertRaises(labuart.CaptureBlocked):
            labuart.capture(self.port, 12345, .01, self.out, mock=True)

    def test_unconfirmed_settings(self):
        p=self.out/'uart.json'; p.write_text('{}')
        with self.assertRaises(labuart.CaptureBlocked): labuart.load_settings(p)
