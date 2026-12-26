# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from power_tools_fakesys import (  # noqa: E402
    CPU0, EMC_CAP, EMC_RATE, EMC_STATE, FAN, FakeBoard, GPU, GPU_POWER)


class JetsonClocksTest(FakeBoard):
    def tool(self, *arguments):
        return self.run_tool("jetson_clocks", *arguments)

    def contents(self):
        return {path: text for path, (text, _) in self.tree().items()}

    def stored(self):
        return os.path.join(self.state, "l4t_dfs.conf")

    def test_show_changes_nothing(self):
        before = self.tree()
        code, output, _ = self.tool("--show")
        self.assertEqual(code, 0)
        self.assertIn("CPU 0,1,2,3: min 102000, max 1479000, now 710400 kHz",
                      output)
        self.assertIn("GPU: min 76800000, max 921600000", output)
        self.assertIn("EMC: max 1600000000", output)
        self.assertIn("Fan: 0 of 255", output)
        self.assertEqual(before, self.tree())

    def test_store_reaches_the_disk_before_the_rename(self):
        from importlib.machinery import SourceFileLoader
        from importlib.util import module_from_spec, spec_from_loader
        from unittest import mock
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        loader = SourceFileLoader("jetson_clocks_store", os.path.join(
            root, "examples/jetson_desktop/payload/usr/bin/jetson_clocks"))
        clocks = module_from_spec(spec_from_loader(loader.name, loader))
        loader.exec_module(clocks)
        calls = []
        os.makedirs(self.state, exist_ok=True)
        replace, target = os.replace, os.path.join(self.state, "saved.conf")
        with mock.patch.object(clocks, "snapshot", return_value=[("/sys/a", "1")]), \
                mock.patch.object(clocks, "power_mode", return_value="0"), \
                mock.patch.object(os, "fsync", lambda fd: calls.append(("fsync", os.fstat(fd).st_size > 0))), \
                mock.patch.object(os, "replace", lambda a, b: (calls.append("replace"), replace(a, b))):
            clocks.store(target)
        self.assertEqual(calls, [("fsync", True), "replace"])

    def test_maximum(self):
        code, _, errors = self.tool()
        self.assertEqual(code, 0)
        self.assertIn("use --store first", errors)
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "1479000")
        self.assertEqual(self.get(GPU + "min_freq"), "921600000")
        self.assertEqual(self.get(EMC_RATE), "1600000000")
        self.assertEqual(self.get(EMC_STATE), "1")
        self.assertEqual(self.get(FAN), "0")

    def test_maximum_stays_inside_the_power_mode(self):
        self.put(CPU0 + "scaling_max_freq", 918000)
        self.put(GPU + "max_freq", 640000000)
        self.put(EMC_CAP, 800000000)
        self.assertEqual(self.tool()[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "918000")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")
        self.assertEqual(self.get(GPU + "min_freq"), "640000000")
        self.assertEqual(self.get(EMC_RATE), "800000000")

    def test_gpu_without_upper_limit(self):
        self.put(GPU + "max_freq", 0)
        self.assertEqual(self.tool()[0], 0)
        self.assertEqual(self.get(GPU + "min_freq"), "921600000")

    def test_fan(self):
        self.assertEqual(self.tool("--fan")[0], 0)
        self.assertEqual(self.get(FAN), "255")

    def test_fan_in_hwmon(self):
        self.remove(FAN)
        self.put("class/hwmon/hwmon2/pwm1", 40)
        self.put("class/hwmon/hwmon2/pwm1_enable", 1)
        self.assertEqual(self.tool("--fan")[0], 0)
        self.assertEqual(self.get("class/hwmon/hwmon2/pwm1"), "255")
        self.assertEqual(self.get("class/hwmon/hwmon2/pwm1_enable"), "1")

    def test_no_fan(self):
        self.remove(FAN)
        code, output, errors = self.tool("--fan")
        self.assertEqual(code, 1)
        self.assertIn("no fan control", errors)
        self.assertRegex(output, "Not held: .*, fan\n")
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "1479000")
        self.assertEqual(self.get(GPU + "min_freq"), "921600000")

    def test_show_memory_clock_without_debugfs(self):
        self.remove(EMC_STATE)
        actmon = "class/devfreq/6000c800.actmon/cur_freq"
        self.put(actmon, 204000000)
        # Without the activity file the kernel reports the last request only.
        self.assertIn("EMC: not available", self.tool("--show")[1])
        self.put("kernel/actmon_avg_activity/mc_all", 1000)
        self.assertIn("EMC: now 204000000 Hz (the limits need root)",
                      self.tool("--show")[1])

    def test_no_memory_clock_control(self):
        self.remove(EMC_STATE)
        code, output, _ = self.tool()
        self.assertEqual(code, 0)
        self.assertIn("Not held: EMC", output)
        self.assertNotIn("EMC", output.split("Not held")[0])
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "1479000")

    def test_store_and_restore(self):
        self.put(FAN, 80)
        before = self.contents()
        self.assertEqual(self.tool("--store")[0], 0)
        self.assertTrue(os.path.exists(self.stored()))
        code, _, errors = self.tool("--fan")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(self.tool("--restore")[0], 0)
        after = self.contents()
        rate = os.path.join(self.sys, EMC_RATE)
        del before[rate], after[rate]       # not used while the state is 0
        self.assertEqual(before, after)

    def test_store_and_restore_with_a_named_file(self):
        name = os.path.join(self.base, "mine.conf")
        self.assertEqual(self.tool("--store", name)[0], 0)
        self.tool()
        self.assertEqual(self.tool("--restore", name)[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "102000")
        self.assertFalse(os.path.exists(self.stored()))

    def test_restore_to_lower_limits(self):
        self.put(CPU0 + "scaling_max_freq", 204000)
        self.tool("--store")
        self.put(CPU0 + "scaling_max_freq", 1479000)
        self.put(CPU0 + "scaling_min_freq", 1479000)
        self.assertEqual(self.tool("--restore")[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "204000")

    def save_mode(self, ident):
        os.makedirs(self.state, exist_ok=True)
        with open(os.path.join(self.state, "nvpmodel.json"), "w") as stream:
            stream.write('{"mode": %s, "name": "X"}\n' % ident)

    def test_restore_in_another_power_mode(self):
        self.save_mode(0)
        self.assertEqual(self.tool("--store")[0], 0)
        with open(self.stored()) as stream:
            self.assertIn("\npower-mode 0\n", stream.read())
        self.tool()
        self.save_mode(1)
        self.put(CPU0 + "scaling_min_freq", 102000)
        self.put(CPU0 + "scaling_max_freq", 918000)
        self.put(GPU + "min_freq", 640000000)
        self.put(GPU + "max_freq", 640000000)
        code, _, errors = self.tool("--restore")
        self.assertEqual(code, 0)
        self.assertIn("stored: 0, now: 1", errors)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")
        self.assertEqual(self.get(GPU + "max_freq"), "640000000")
        self.assertEqual(self.get(GPU + "min_freq"), "76800000")
        self.assertEqual(self.get(EMC_STATE), "0")

    def test_restore_of_a_file_without_a_power_mode(self):
        name = os.path.join(self.base, "old.conf")
        with open(name, "w") as stream:
            stream.write("/sys/%sscaling_min_freq 102000\n"
                         "/sys/%sscaling_max_freq 1479000\n" % (CPU0, CPU0))
        self.put(CPU0 + "scaling_max_freq", 918000)
        code, _, errors = self.tool("--restore", name)
        self.assertEqual(code, 0)
        self.assertIn("stored: not recorded", errors)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")

    def test_restore_without_stored_file(self):
        code, _, errors = self.tool("--restore")
        self.assertEqual(code, 1)
        self.assertIn("does not exist", errors)

    def test_store_to_a_folder_that_does_not_exist(self):
        code, _, errors = self.tool("--store", self.base + "/no/file")
        self.assertEqual(code, 1)
        self.assertIn("cannot write", errors)

    def test_bad_stored_files(self):
        low = "/sys/" + CPU0 + "scaling_min_freq "
        high = "/sys/" + CPU0 + "scaling_max_freq "
        name = os.path.join(self.base, "bad.conf")
        for text, word in (
                ("", "no settings"),
                ("hello\n", "line 1"),
                (low + "fast\n", "line 1"),
                ("/etc/passwd 1\n", "line 1"),
                ("/sys/power/state 1\n", "not a clock setting"),
                (low + "102000\n", "one of the two limits"),
                (low + "9" * 5000 + "\n", "line 1"),
                (low + "\u0661\n", "line 1"),
                (low + "on\n", "line 1"),
                ("/sys/" + GPU_POWER + " 1\n", "line 1"),
                (low + "1\n" + low + "1\n", "listed twice"),
                (low + "300\n" + high + "200\n", "above maximum"),
                ("/sys/" + FAN + " 256\n", "0 to 255")):
            with self.subTest(text):
                with open(name, "w") as stream:
                    stream.write(text)
                before = self.contents()
                code, _, errors = self.tool("--restore", name)
                self.assertEqual(code, 1)
                self.assertIn(word, errors)
                self.assertEqual(before, self.contents())

    def test_empty_sys(self):
        self.sys = os.path.join(self.base, "empty")
        os.mkdir(self.sys)
        for arguments in ((), ("--store",)):
            code, _, errors = self.tool(*arguments)
            self.assertEqual(code, 1)
            self.assertIn("no clock found", errors)
        code, output, _ = self.tool("--show")
        self.assertEqual(code, 0)
        self.assertIn("GPU: not found", output)


if __name__ == "__main__":
    unittest.main()
