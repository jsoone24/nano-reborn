# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""A copy of the few /sys files that the power tools use, in a folder."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True      # no __pycache__ beside the tools
PAYLOAD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                       "examples", "jetson_desktop", "payload")
TOOLS = {name: os.path.join(PAYLOAD, folder, name) for name, folder in (
    ("nvpmodel", "usr/sbin"), ("jetson_clocks", "usr/bin"),
    ("nvpmodel_indicator.py", "usr/share/jetson-desktop"))}
CPU_STEPS = [102000, 204000, 710400, 825600, 918000, 1036800, 1479000]
GPU_STEPS = [76800000, 153600000, 307200000, 537600000, 640000000, 921600000]
GPU = "devices/57000000.gpu/devfreq/57000000.gpu/"
GPU_POWER = "devices/57000000.gpu/power/control"
CPU0 = "devices/system/cpu/cpu0/cpufreq/"
EMC_CAP = "kernel/nvpmodel_emc_cap/emc_iso_cap"
EMC_STATE = "kernel/debug/clk/override.emc/clk_state"
EMC_RATE = "kernel/debug/clk/override.emc/clk_update_rate"
FAN = "devices/pwm-fan/target_pwm"
ZONE = "class/thermal/thermal_zone0/"


class FakeBoard(unittest.TestCase):
    """A board with four cores that share one clock."""

    def setUp(self):
        self.base = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.base)
        self.sys = os.path.join(self.base, "sys")
        self.state = os.path.join(self.base, "state")
        policy = "devices/system/cpu/cpufreq/policy0/"
        self.put(policy + "scaling_min_freq", 102000)
        self.put(policy + "scaling_max_freq", 1479000)
        self.put(policy + "scaling_cur_freq", 710400)
        self.put(policy + "cpuinfo_min_freq", 102000)
        self.put(policy + "cpuinfo_max_freq", 1479000)
        self.put(policy + "scaling_available_frequencies",
                 " ".join(map(str, CPU_STEPS)))
        for core in range(4):
            folder = "devices/system/cpu/cpu%d" % core
            self.put(folder + "/online", 1)
            os.symlink("../cpufreq/policy0",
                       os.path.join(self.sys, folder, "cpufreq"))
        self.put(GPU + "min_freq", 76800000)
        self.put(GPU + "max_freq", 921600000)
        self.put(GPU + "cur_freq", 76800000)
        self.put(GPU + "available_frequencies", " ".join(map(str, GPU_STEPS)))
        self.put(GPU_POWER, "auto")
        os.makedirs(os.path.join(self.sys, "class/devfreq"))
        os.symlink("../../" + GPU.rstrip("/"),
                   os.path.join(self.sys, "class/devfreq/57000000.gpu"))
        self.put(EMC_CAP, 0)
        self.put("kernel/debug/tegra_bwmgr/emc_max_rate", 1600000000)
        self.put("kernel/debug/tegra_bwmgr/emc_rate", 204000000)
        self.put(EMC_RATE, 0)
        self.put(EMC_STATE, 0)
        self.put(FAN, 0)

    def put(self, name, value):
        path = os.path.join(self.sys, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as stream:
            stream.write("%s\n" % value)

    def get(self, name):
        with open(os.path.join(self.sys, name)) as stream:
            return stream.read().strip()

    def remove(self, name):
        os.unlink(os.path.join(self.sys, name))

    def tree(self):
        """Every file with its content and time of change."""
        result = {}
        for folder, _, files in os.walk(self.sys):
            for name in files:
                path = os.path.join(folder, name)
                with open(path) as stream:
                    result[path] = (stream.read(), os.stat(path).st_mtime_ns)
        return result

    def add_fan(self, trips, speeds=3):
        """A thermal zone with [(type, temperature, is it for the fan)]."""
        self.put("class/thermal/cooling_device0/type", "pwm-fan")
        self.put("class/thermal/cooling_device0/max_state", speeds)
        self.put("class/thermal/cooling_device0/cur_state", 0)
        self.put("class/thermal/cooling_device1/type", "cpufreq-cpu0")
        self.put("class/thermal/cooling_device1/max_state", 15)
        self.put("class/thermal/cooling_device1/cur_state", 0)
        self.put(ZONE + "type", "cpu-thermal")
        self.put(ZONE + "temp", 40000)
        for number, (kind, temperature, fan) in enumerate(trips):
            self.put(ZONE + "trip_point_%d_type" % number, kind)
            self.put(ZONE + "trip_point_%d_temp" % number, temperature)
            self.put(ZONE + "cdev%d_trip_point" % number, number)
            self.put(ZONE + "cdev%d_weight" % number, 0)
            os.symlink("../cooling_device%d" % (0 if fan else 1),
                       os.path.join(self.sys, ZONE, "cdev%d" % number))

    def trips(self):
        names = sorted(name for name in os.listdir(os.path.join(self.sys, ZONE))
                       if name.endswith("_temp"))
        return [int(self.get(ZONE + name)) for name in names]

    def environment(self):
        return dict(os.environ, SYSFS_PATH=self.sys,
                    NANO_REBORN_STATE_DIR=self.state,
                    NANO_REBORN_STOCK_STATUS=os.path.join(self.base, "status"))

    def run_tool(self, tool, *arguments):
        """Return (exit code, standard output, error output)."""
        result = subprocess.run(
            [sys.executable, TOOLS[tool]] + list(arguments),
            env=self.environment(), stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, universal_newlines=True, timeout=30)
        self.assertNotIn("Traceback", result.stderr)
        return result.returncode, result.stdout, result.stderr
