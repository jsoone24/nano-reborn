# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""tegrastats and clock-rates on a copy of the few /proc and /sys files that they read."""

import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

PAYLOAD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "examples", "jetson_desktop", "payload")
TOOL = os.path.join(PAYLOAD, "usr/bin/tegrastats")
HELPER = os.path.join(PAYLOAD, "usr/libexec/jetson-desktop/clock-rates")
ACTIVITY = "sys/kernel/actmon_avg_activity/mc_all"
EMC = "sys/class/devfreq/6000c800.actmon/cur_freq"


class Board(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.put("proc/meminfo", "MemTotal: 4050000 kB\nMemAvailable: 3824720 kB\nSwapTotal: 2025472 kB\n"
                 "SwapFree: 2025472 kB\nSwapCached: 0 kB")
        self.put("proc/buddyinfo", "Node 0, zone      DMA      1      0      0      0      0      0      0      0      0      0    800\n"
                 "Node 0, zone   Normal      9      8      7      6      5      4      3      2      1      0     47")
        self.put("proc/stat", "cpu 1 1 1 1 1 1 1 1 0 0\n" + "\n".join("cpu%d 10 0 10 70 10 0 0 0 0 0" % n for n in range(3)))
        for core in range(4):
            self.put("sys/devices/system/cpu/cpu%d/online" % core, int(core < 3))
        for core in range(3):
            self.put("sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq" % core, 102000)
        self.put("sys/class/devfreq/57000000.gpu/cur_freq", 76800000)
        self.put("sys/devices/platform/57000000.gpu/load", 0)
        self.put(ACTIVITY, 6650)
        self.put(EMC, 665000000)
        for number, (kind, value) in enumerate((("cpu-thermal", 35000), ("gpu-thermal", 37500), ("mem-thermal", 36250),
                                                ("pllx-thermal", 34000), ("pmic-die", 100000))):
            self.put("sys/class/thermal/thermal_zone%d/type" % number, kind)
            self.put("sys/class/thermal/thermal_zone%d/temp" % number, value)
        self.put("sys/class/hwmon/hwmon3/name", "ina3221")
        for channel, name in enumerate(("POM_5V_IN", "POM_5V_GPU", "POM_5V_CPU"), 1):
            self.put("sys/class/hwmon/hwmon3/in%d_label" % channel, name)
            self.put("sys/class/hwmon/hwmon3/in%d_input" % channel, 5000)
            self.put("sys/class/hwmon/hwmon3/curr%d_input" % channel, 100 * channel)
        for name, rate, users in (("emc", 665000000, 1), ("vic03", 192000000, 0), ("ape", 25500000, 1),
                                  ("nvenc", 408000000, 0), ("nvdec", 408000000, 0)):
            self.clock(name, rate, users)
        self.put("sys/kernel/debug/nvmap/iram/base", "0x0000000040001000")
        self.put("sys/kernel/debug/nvmap/iram/size", "0x000000000003f000")
        self.blocks()

    def put(self, name, value):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as stream:
            stream.write("%s\n" % value)

    def clock(self, name, rate, users):
        self.put("sys/kernel/debug/clk/%s/clk_rate" % name, rate)
        self.put("sys/kernel/debug/clk/%s/clk_enable_count" % name, users)

    def blocks(self, *blocks):
        """The list of nvmap_debug_all_allocations_show()."""
        self.put("sys/kernel/debug/nvmap/iram/all_allocations", "\n".join(
            ["%8s %11s %9s %6s %6s %6s %6s %8s" % ("BASE", "SIZE", "USERFLAGS", "REFS", "KMAPS", "UMAPS", "SHARE", "UID")] +
            ["%8x %10dK %9x %6d %6d %6d %6d %8s" % (base, size, 0, 1, 0, 0, 0, "deadbeef") for base, size in blocks]))

    def serve(self, delay=0):
        """Do what jnr-clock-rates.socket does: one program for each connection."""
        path = os.path.join(self.root, "run/nano-reborn/clock-rates.sock")
        os.makedirs(os.path.dirname(path))
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen()

        def accept():
            try:
                while True:
                    link = server.accept()[0]
                    with link:
                        time.sleep(delay)
                        subprocess.run([sys.executable, "-I", HELPER, os.path.join(self.root, "sys/kernel/debug")],
                                       stdin=link, stdout=link, timeout=30)
            except OSError:
                pass
        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.close)
        self.addCleanup(server.shutdown, socket.SHUT_RDWR)

    def lines(self, *arguments):
        result = subprocess.run([sys.executable, "-I", TOOL, "--sysroot", self.root, "--interval", "10"] + list(arguments),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.errors = result.stderr
        return result.stdout.splitlines()


class TestLine(Board):
    def test_the_line_of_the_guide(self):
        # Fields, order and form of "Example Output for T210 Platforms" in the Developer Guide
        self.serve()
        self.assertEqual(self.lines("--count", "1"), [
            "RAM 220/3955MB (lfb 847x4MB) SWAP 0/1978MB (cached 0MB) IRAM 0/252kB(lfb 252kB) "
            "CPU [0%@102,0%@102,0%@102,off] EMC_FREQ 1%@665 GR3D_FREQ 0%@76 VIC_FREQ 0%@192 APE 25 "
            "CPU@35C GPU@37.5C MEM@36.25C PLL@34C PMIC@100C "
            "POM_5V_IN 500/500 POM_5V_GPU 1000/1000 POM_5V_CPU 1500/1500"])
        self.assertEqual(self.errors, "")

    def test_memory_load_needs_no_service(self):
        line, = self.lines("--count", "1")
        self.assertIn(" EMC_FREQ 1%@665 GR3D_FREQ 0%@76 CPU@35C ", line)
        self.assertNotIn("IRAM", line)
        self.assertEqual(self.errors, "")
        self.lines("--count", "1", "--verbose")
        self.assertIn("clock-rates.sock", self.errors)

    def test_memory_load_is_a_share_of_the_present_rate(self):
        for activity, rate, text in ((102000, 204000000, "50%@204"), (102000, 1600000000, "6%@1600"),
                                     (1600000, 204000000, "100%@204"), (0, 1600000000, "0%@1600")):
            self.put(ACTIVITY, activity)
            self.put(EMC, rate)
            self.assertIn(" EMC_FREQ %s " % text, self.lines("--count", "1")[0])

    def test_kernel_without_the_activity_file(self):
        # there cur_freq is only the last request of the governor, so the rate of the service counts
        os.unlink(os.path.join(self.root, ACTIVITY))
        self.put(EMC, 204000000)
        self.assertNotIn("EMC_FREQ", self.lines("--count", "1")[0])
        self.serve()
        self.assertIn(" EMC_FREQ @665 ", self.lines("--count", "1")[0])

    def test_running_engines(self):
        self.clock("vic03", 627200000, 1)
        self.clock("nvenc", 716800000, 2)
        self.serve()
        line, = self.lines("--count", "1")
        self.assertIn(" VIC_FREQ @627 APE 25 NVENC 716 CPU@", line)
        self.assertNotIn("NVDEC", line)

    def test_load_of_the_vic(self):
        self.clock("vic03", 627200000, 1)
        self.put("sys/bus/platform/devices/54340000.vic/load", 437)
        self.serve()
        self.assertIn(" VIC_FREQ 43%@627 ", self.lines("--count", "1")[0])
        self.clock("vic03", 627200000, 0)
        self.assertIn(" VIC_FREQ 0%@627 ", self.lines("--count", "1")[0])

    def test_service_that_starts_slowly(self):
        # a Nano at its lowest clock rate needs seconds to start the helper
        self.serve(delay=3)
        lines = self.lines("--count", "3")
        self.assertNotIn("VIC_FREQ", lines[0])
        self.assertIn(" VIC_FREQ 0%@192 ", lines[1])
        self.assertIn(" VIC_FREQ 0%@192 ", lines[2])

    def test_service_that_comes_back(self):
        run = subprocess.Popen([sys.executable, "-I", TOOL, "--sysroot", self.root, "--interval", "1000", "--count", "3"],
                               stdout=subprocess.PIPE, text=True)
        first = run.stdout.readline()
        self.serve()
        rest = run.communicate(timeout=30)[0]
        self.assertNotIn("IRAM", first)
        self.assertIn("IRAM", rest.splitlines()[-1])

    def test_iram_blocks(self):
        self.blocks((0x40020000, 64), (0x40001000, 4))
        self.serve()
        # free: 0x40002000-0x40020000 (120 kB) and 0x40030000-0x40040000 (64 kB)
        self.assertIn(" IRAM 68/252kB(lfb 120kB) ", self.lines("--count", "1")[0])

    def test_gpu_load_and_missing_gpu(self):
        self.put("sys/devices/platform/57000000.gpu/load", 995)
        self.assertIn(" GR3D_FREQ 99%@76 ", self.lines("--count", "1")[0])
        os.unlink(os.path.join(self.root, "sys/devices/platform/57000000.gpu/load"))
        self.assertIn(" GR3D_FREQ @76 ", self.lines("--count", "1")[0])
        shutil.rmtree(os.path.join(self.root, "sys/class/devfreq/57000000.gpu"))
        self.assertNotIn("GR3D", self.lines("--count", "1")[0])

    def test_cpu_load(self):
        run = subprocess.Popen([sys.executable, "-I", TOOL, "--sysroot", self.root, "--interval", "1500", "--count", "1"],
                               stdout=subprocess.PIPE, text=True)
        time.sleep(0.7)
        self.put("proc/stat", "cpu0 40 0 10 120 30 0 0 0 0 0\ncpu1 110 0 10 70 10 0 0 0 0 0\ncpu2 10 0 10 170 10 0 0 0 0 0")
        self.assertIn(" CPU [30%@102,100%@102,0%@102,off] ", run.communicate(timeout=30)[0])


class TestOptions(Board):
    def test_logfile(self):
        name = os.path.join(self.root, "log")
        self.assertEqual(self.lines("--count", "2", "--logfile", name), [])
        with open(name) as stream:
            self.assertEqual(len(re.findall("^RAM ", stream.read(), re.M)), 2)
        result = subprocess.run([sys.executable, "-I", TOOL, "--logfile", self.root + "/no/file"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)

    def test_reader_that_goes_away(self):
        run = subprocess.Popen([sys.executable, "-I", TOOL, "--sysroot", self.root, "--interval", "10"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        run.stdout.readline()
        run.stdout.close()
        self.assertEqual((run.wait(10), run.stderr.read()), (0, b""))
        run.stderr.close()

    def test_bad_interval(self):
        for value in "0", "-5", "x":
            result = subprocess.run([sys.executable, "-I", TOOL, "--interval=" + value], capture_output=True)
            self.assertEqual(result.returncode, 2)

    def test_stop_ends_only_tegrastats(self):
        # own copies with another name, so that a tegrastats that the user runs goes on
        name = "ts%d" % os.getpid()
        tool = os.path.join(self.root, name)
        with open(TOOL) as source, open(tool, "w") as copy:
            copy.write(source.read().replace('"tegrastats\\n"', '"%s\\n"' % name))
        os.chmod(tool, 0o755)
        # the process name comes from the script when the kernel starts it
        runs = [subprocess.Popen([tool, "--sysroot", self.root], stdout=subprocess.DEVNULL) for _ in range(2)]
        other = subprocess.Popen(["sleep", "30"])
        try:
            time.sleep(1)
            self.assertEqual(subprocess.run([tool, "--stop"], timeout=30).returncode, 0)
            self.assertEqual([run.wait(5) for run in runs], [-15, -15])
            self.assertIsNone(other.poll())
        finally:
            for run in runs + [other]:
                run.kill()
                run.wait()


if __name__ == "__main__":
    unittest.main()
