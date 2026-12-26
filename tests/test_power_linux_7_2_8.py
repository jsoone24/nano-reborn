# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The tools on a copy of the /sys files of upstream Linux 7.2.8.

The configuration comes from scripts/nvpmodel_conf.py of this project, which
reads the kernel sources; the tests that need it are skipped without them.
"""

import errno
import os
import shutil
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(1, os.path.join(sys.path[0], "..", "scripts"))
import nvpmodel_conf  # noqa: E402
from power_tools_fakesys import CPU0, EMC_CAP, FAN, FakeBoard  # noqa: E402
from test_power_nvpmodel import CORE, load_module  # noqa: E402

GPU_DEVICE = "devices/platform/57000000.gpu/"
GPU = GPU_DEVICE + "devfreq/57000000.gpu/"
GPU_POWER = GPU_DEVICE + "power/control"
EMC = "kernel/debug/emc/"
# drivers/gpu/drm/nouveau/nvkm/subdev/clk/gm20b.c: 13 steps of 76.8 MHz
GPU_RATES = [76800000 * n for n in range(1, 14)]
EMC_RATES = [204000000, 800000000, 1600000000]
IDLE = "devices/system/cpu/cpu%d/cpuidle/state%d/disable"
HAVE_KERNEL = nvpmodel_conf.LINUX.is_dir()


class UpstreamBoard(FakeBoard):
    def setUp(self):
        super().setUp()
        # None of these exists upstream.
        for name in ("kernel", "devices/57000000.gpu", "devices/pwm-fan",
                     "class/devfreq"):
            shutil.rmtree(os.path.join(self.sys, name))
        self.put(GPU + "min_freq", GPU_RATES[0])
        self.put(GPU + "max_freq", GPU_RATES[-1])
        self.put(GPU + "cur_freq", GPU_RATES[0])
        self.put(GPU + "available_frequencies", " ".join(map(str, GPU_RATES)))
        self.put(GPU_POWER, "auto")
        os.makedirs(os.path.join(self.sys, "class/devfreq"))
        os.symlink("../../" + GPU.rstrip("/"),
                   os.path.join(self.sys, "class/devfreq/57000000.gpu"))
        self.put(EMC + "available_rates", " ".join(map(str, EMC_RATES)))
        self.put(EMC + "min_rate", EMC_RATES[0])
        self.put(EMC + "max_rate", EMC_RATES[-1])
        self.put("kernel/debug/clk/emc/clk_rate", EMC_RATES[0])
        self.put("class/hwmon/hwmon1/pwm1", 0)
        for core in range(4):
            for state in range(2):
                self.put(IDLE % (core, state), 0)
        self.config = os.path.join(self.base, "nvpmodel.conf")

    def configure(self, *lines):
        with open(self.config, "w") as stream:
            stream.write("< POWER_MODEL ID=0 NAME=X >\n%s\n" % "\n".join(lines))

    def mode(self, *arguments):
        return self.run_tool("nvpmodel", "--config", self.config, *arguments)

    def clocks(self, *arguments):
        return self.run_tool("jetson_clocks", *arguments)

    def contents(self):
        return {path: text for path, (text, _) in self.tree().items()}


@unittest.skipUnless(HAVE_KERNEL, "no kernel sources in third_party")
class GeneratedConfigurationTest(UpstreamBoard):
    def setUp(self):
        super().setUp()
        with open(self.config, "w") as stream:
            stream.write(nvpmodel_conf.render())

    def check(self, cores, cpu, gpu, emc):
        self.assertEqual([self.get(CORE % n) for n in range(4)], cores)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), str(cpu))
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "102000")
        self.assertEqual(self.get(GPU + "max_freq"), str(gpu))
        self.assertEqual(self.get(GPU + "min_freq"), str(GPU_RATES[0]))
        self.assertEqual(self.get(GPU_POWER), "auto")
        self.assertEqual(self.get(EMC + "max_rate"), str(emc))

    def check_5w(self):
        # 640 MHz is not a step of the upstream driver: the next lower one.
        self.check(["1", "1", "0", "0"], 918000, 614400000, 1600000000)

    def check_maxn(self):
        self.check(["1"] * 4, 1479000, GPU_RATES[-1], 1600000000)

    def test_both_modes(self):
        code, output, errors = self.mode("-m", "1")
        self.assertEqual((code, output), (0, "Power mode set: 1 (5W)\n"))
        self.assertNotIn("memory", errors)
        self.check_5w()
        self.assertEqual(self.mode("-m", "0")[0], 0)
        self.check_maxn()
        self.assertEqual(self.mode("--list")[1],
                         "0\tMAXN\tcurrent\n1\t5W\t\n")

    def test_restore_at_boot(self):
        code, output, _ = self.mode("--restore")
        self.assertEqual((code, output), (
            0, "Power mode restored: 0 (MAXN), the default\n"))
        self.check_maxn()
        fresh = self.sys + ".fresh"
        shutil.copytree(self.sys, fresh, symlinks=True)
        self.mode("-m", "1")
        shutil.rmtree(self.sys)
        os.rename(fresh, self.sys)
        self.check_maxn()
        code, output, _ = self.mode("--restore")
        self.assertEqual((code, output), (0, "Power mode restored: 1 (5W)\n"))
        self.check_5w()

    def test_without_the_memory_interface(self):
        shutil.rmtree(os.path.join(self.sys, "kernel"))
        for ident, limit in (("1", "918000"), ("0", "1479000")):
            code, output, errors = self.mode("-m", ident)
            self.assertEqual(code, 0)
            self.assertIn("; the memory clock limit was not set", output)
            self.assertIn("warning", errors)
            self.assertEqual(self.get(CPU0 + "scaling_max_freq"), limit)
        self.assertEqual(self.mode("--restore")[0], 0)

    def test_without_memory_rates(self):
        self.put(EMC + "available_rates", "")
        code, output, _ = self.mode("-m", "1")
        self.assertEqual(code, 0)
        self.assertIn("memory clock limit was not set", output)

    def test_mode_change_after_jetson_clocks(self):
        self.clocks()
        self.assertEqual(self.get(EMC + "min_rate"), "1600000000")
        self.assertEqual(self.mode("-m", "1")[0], 0)
        self.check_5w()
        self.assertEqual(self.get(EMC + "min_rate"), "204000000")
        self.clocks()
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "918000")
        self.assertEqual(self.get(GPU + "min_freq"), "614400000")

    def test_restore_after_a_mode_change_keeps_the_limits(self):
        self.assertEqual(self.mode("-m", "0")[0], 0)
        self.assertEqual(self.clocks("--store")[0], 0)
        self.clocks()
        self.assertEqual(self.mode("-m", "1")[0], 0)
        code, _, errors = self.clocks("--restore")
        self.assertEqual(code, 0)
        self.assertIn("stored: 0, now: 1", errors)
        self.check_5w()
        self.assertEqual(self.get(EMC + "min_rate"), "204000000")
        self.assertEqual(self.get(IDLE % (0, 1)), "0")

    def test_restore_in_the_same_mode_is_complete(self):
        self.assertEqual(self.mode("-m", "1")[0], 0)
        before = self.contents()
        self.assertEqual(self.clocks("--store")[0], 0)
        self.clocks()
        self.assertEqual(self.clocks("--restore")[2], "")
        self.assertEqual(before, self.contents())


class MemoryLimitTest(UpstreamBoard):
    def test_maximum_resets_the_minimum(self):
        self.configure("EMC MAX_FREQ -1")
        self.put(EMC + "min_rate", 1600000000)
        self.assertEqual(self.mode("-m", "0")[0], 0)
        self.assertEqual(self.get(EMC + "min_rate"), "204000000")

    def test_a_minimum_in_the_mode_stays(self):
        name = "/sys/" + EMC + "min_rate 800000000"
        for lines in (("EMC MAX_FREQ -1", name), (name, "EMC MAX_FREQ -1")):
            self.configure(*lines)
            self.assertEqual(self.mode("-m", "0")[0], 0)
            self.assertEqual(self.get(EMC + "min_rate"), "800000000")

    def test_rounds_down_to_a_listed_rate(self):
        self.configure("EMC MAX_FREQ 1000000000")
        self.assertEqual(self.mode("-m", "0")[0], 0)
        self.assertEqual(self.get(EMC + "max_rate"), "800000000")

    def test_file_paths(self):
        self.configure("/sys/kernel/debug/emc/min_rate 0",
                       "/sys/kernel/debug/emc/max_rate -1")
        self.put(EMC + "max_rate", EMC_RATES[1])
        self.assertEqual(self.mode("-m", "0")[0], 0)
        self.assertEqual(self.get(EMC + "min_rate"), "204000000")
        self.assertEqual(self.get(EMC + "max_rate"), "1600000000")

    def test_below_the_lowest_rate(self):
        self.configure("EMC MAX_FREQ 5")
        code, _, errors = self.mode("-m", "0")
        self.assertEqual(code, 1)
        self.assertIn("below the lowest", errors)

    def test_driver_rules(self):
        """The driver takes only listed rates, and never min above max."""
        with mock.patch.dict(os.environ, self.environment()):
            module = load_module()
        real_write = module.raw_write

        def write(path, value):
            if EMC in path:
                limits = {n: int(self.get(EMC + n))
                          for n in ("min_rate", "max_rate")}
                limits[os.path.basename(path)] = int(value)
                if int(value) not in EMC_RATES or \
                        limits["min_rate"] > limits["max_rate"]:
                    raise OSError(errno.EINVAL, "Invalid argument")
            real_write(path, value)
        module.raw_write = write
        self.put(EMC + "min_rate", EMC_RATES[-1])
        for wanted, minimum, maximum in (
                (900000000, 204000000, 800000000),
                (-1, 204000000, 1600000000)):
            self.configure("EMC MAX_FREQ %d" % wanted)
            modes, _ = module.parse_config(self.config)
            self.assertTrue(
                module.apply_mode(modes[0], self.config, False, self.fail))
            self.assertEqual(self.get(EMC + "min_rate"), str(minimum))
            self.assertEqual(self.get(EMC + "max_rate"), str(maximum))


class ClocksTest(UpstreamBoard):
    def test_hold_and_restore(self):
        before = self.contents()
        self.assertEqual(self.clocks("--store")[0], 0)
        code, output, errors = self.clocks("--fan")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(output, "Held at the maximum of the present power "
                         "mode: GPU power, CPU 0,1,2,3, GPU, EMC, CPU idle "
                         "states off, fan\n")
        self.assertEqual(self.get(EMC + "min_rate"), "1600000000")
        self.assertEqual(self.get(GPU + "min_freq"), str(GPU_RATES[-1]))
        self.assertEqual(self.get(GPU_POWER), "on")
        self.assertEqual(self.get(IDLE % (3, 0)), "0")
        self.assertEqual(self.get(IDLE % (3, 1)), "1")
        self.assertEqual(self.get("class/hwmon/hwmon1/pwm1"), "255")
        output = self.clocks("--show")[1]
        self.assertIn("EMC: min 1600000000, max 1600000000, now 204000000 Hz",
                      output)
        self.assertIn("4 of 4 turned off", output)
        self.assertIn("GPU power control: on", output)
        self.assertEqual(self.clocks("--restore")[0], 0)
        self.assertEqual(before, self.contents())

    def test_stays_inside_the_memory_limit(self):
        self.put(EMC + "max_rate", 800000000)
        self.assertEqual(self.clocks()[0], 0)
        self.assertEqual(self.get(EMC + "min_rate"), "800000000")

    def test_names_what_is_not_held(self):
        shutil.rmtree(os.path.join(self.sys, "kernel"))
        for core in range(4):
            shutil.rmtree(os.path.join(
                self.sys, "devices/system/cpu/cpu%d/cpuidle" % core))
        code, output, _ = self.clocks()
        self.assertEqual(code, 0)
        self.assertIn("mode: GPU power, CPU 0,1,2,3, GPU\n", output)
        self.assertIn("Not held: EMC", output)
        self.assertIn("CPU idle states", output)

    def test_failed_write_is_not_called_held(self):
        self.put(EMC + "min_rate", "?")
        os.unlink(os.path.join(self.sys, EMC, "min_rate"))
        code, output, errors = self.clocks()
        self.assertEqual(code, 1)
        self.assertNotIn("EMC", output)
        self.assertIn("min_rate", errors)

    def test_l4t_files_are_absent(self):
        for name in (EMC_CAP, FAN):
            self.assertFalse(os.path.exists(os.path.join(self.sys, name)))


if __name__ == "__main__":
    unittest.main()
