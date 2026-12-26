# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors

import json
import os
import sys
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from power_tools_fakesys import (  # noqa: E402
    CPU0, EMC_CAP, FakeBoard, GPU, GPU_POWER, TOOLS, ZONE)

CONFIG = """\
# test configuration
< POWER_MODEL ID=0 NAME=MAXN >
CPU_ONLINE CORE_0 1
CPU_ONLINE CORE_1 1
CPU_ONLINE CORE_2 1
CPU_ONLINE CORE_3 1
CPU_A57 MIN_FREQ 0
CPU_A57 MAX_FREQ 1479000
GPU_POWER_CONTROL_ENABLE GPU_PWR_CNTL_EN on
GPU MIN_FREQ 0
GPU MAX_FREQ 921600000
GPU_POWER_CONTROL_DISABLE GPU_PWR_CNTL_DIS auto
EMC MAX_FREQ 1600000000

< POWER_MODEL ID=1 NAME=5W >
CPU_ONLINE CORE_0 1
CPU_ONLINE CORE_1 1
CPU_ONLINE CORE_2 0
CPU_ONLINE CORE_3 0
CPU_A57 MIN_FREQ 0
CPU_A57 MAX_FREQ 918000
GPU_POWER_CONTROL_ENABLE GPU_PWR_CNTL_EN on
GPU MIN_FREQ 0
GPU MAX_FREQ 640000000
GPU_POWER_CONTROL_DISABLE GPU_PWR_CNTL_DIS auto
EMC MAX_FREQ 1600000000
"""
CORE = "devices/system/cpu/cpu%d/online"


def load_module():
    path = TOOLS["nvpmodel"]
    loader = SourceFileLoader("nvpmodel_tool", path)
    module = module_from_spec(spec_from_loader("nvpmodel_tool", loader))
    loader.exec_module(module)
    return module


class ConfiguredBoard(FakeBoard):
    def setUp(self):
        super().setUp()
        self.config = os.path.join(self.base, "nvpmodel.conf")
        self.configure(CONFIG)

    def configure(self, text):
        with open(self.config, "w") as stream:
            stream.write(text)

    def custom(self, *lines):
        self.configure("< POWER_MODEL ID=0 NAME=X >\n%s\n" % "\n".join(lines))


class NvpmodelTest(ConfiguredBoard):
    def tool(self, *arguments):
        return self.run_tool("nvpmodel", "--config", self.config, *arguments)

    def assert_refused(self, *words, arguments=("-m", "0")):
        """The command fails, names the problem and changes nothing."""
        before = {path: text for path, (text, _) in self.tree().items()}
        code, output, errors = self.tool(*arguments)
        self.assertEqual(code, 1, errors)
        self.assertEqual(output, "")
        for word in words:
            self.assertIn(word, errors)
        after = {path: text for path, (text, _) in self.tree().items()}
        self.assertEqual(before, after)
        self.assertFalse(os.path.exists(self.state))

    # query

    def test_query_before_any_mode_was_saved(self):
        code, output, _ = self.tool("-q")
        self.assertEqual(code, 0)
        self.assertEqual(output, "NV Power Mode: MAXN\n0\n")

    def test_query_after_set(self):
        self.tool("-m", "1")
        # Scripts take the name from the first line and the ID from the last.
        for arguments in (("-q",), ("--query",), ()):
            self.assertEqual(self.tool(*arguments)[1], "NV Power Mode: 5W\n1\n")

    def test_verbose_query_shows_configured_and_present_values(self):
        self.tool("-m", "1")
        output = self.tool("-q", "--verbose")[1]
        self.assertIn("CPU_A57 MAX_FREQ: 918000 -> 918000", output)
        self.assertIn("CPU_ONLINE CORE_3: 0 -> 0", output)

    def test_list(self):
        self.tool("-m", "1")
        self.assertEqual(self.tool("--list")[1],
                         "0\tMAXN\t\n1\t5W\tcurrent\n")

    # set

    def test_set(self):
        code, output, errors = self.tool("-m", "1")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("1 (5W)", output)
        self.assertEqual([self.get(CORE % n) for n in range(4)],
                         ["1", "1", "0", "0"])
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "102000")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")
        self.assertEqual(self.get(GPU + "min_freq"), "76800000")
        self.assertEqual(self.get(GPU + "max_freq"), "640000000")
        self.assertEqual(self.get(GPU_POWER), "auto")
        self.assertEqual(self.get(EMC_CAP), "1600000000")

    def test_set_and_go_back(self):
        self.tool("-m", "1")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(CORE % 3), "1")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "1479000")
        self.assertEqual(self.get(GPU + "max_freq"), "921600000")

    def test_second_set_writes_nothing(self):
        self.tool("-m", "1")
        before = self.tree()
        self.assertEqual(self.tool("-m", "1")[0], 0)
        self.assertEqual(before, self.tree())

    def test_file_paths_as_setting_names(self):
        self.custom("/sys/devices/system/cpu/cpu3/online 0",
                    "/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq "
                    "1036800",
                    "/sys/" + EMC_CAP + " 800000000")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(CORE % 3), "0")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "1036800")
        self.assertEqual(self.get(EMC_CAP), "800000000")

    def test_no_such_mode(self):
        self.assert_refused("no mode 7", "1 (5W)", arguments=("-m", "7"))

    def test_mode_that_is_not_a_number(self):
        self.assertEqual(self.tool("-m", "fast")[0], 2)

    # rounding and range

    def test_maximum_rounds_down_and_minimum_rounds_up(self):
        self.custom("CPU_A57 MIN_FREQ 300000", "CPU_A57 MAX_FREQ 1000000")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "710400")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")

    def test_equal_limits_between_two_steps(self):
        self.custom("CPU_A57 MIN_FREQ 1000000", "CPU_A57 MAX_FREQ 1000000")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "918000")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")

    def test_maximum_above_the_hardware(self):
        self.custom("GPU MAX_FREQ 2000000000")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(GPU + "max_freq"), "921600000")

    def test_maximum_below_the_hardware(self):
        self.custom("GPU MAX_FREQ 1000")
        self.assert_refused("below the lowest frequency 76800000")

    def test_minimum_above_the_hardware(self):
        self.custom("CPU_A57 MIN_FREQ 9000000")
        self.assert_refused("above the highest frequency 1479000")

    def test_minimum_above_maximum(self):
        self.custom("CPU_A57 MIN_FREQ 1036800", "CPU_A57 MAX_FREQ 204000")
        self.assert_refused("minimum 1036800 is above maximum 204000")

    def test_new_maximum_below_present_minimum(self):
        self.put(CPU0 + "scaling_min_freq", 1479000)
        self.custom("CPU_A57 MAX_FREQ 918000")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "918000")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")

    def test_no_frequency_table_for_the_cpu(self):
        self.remove("devices/system/cpu/cpufreq/policy0/"
                    "scaling_available_frequencies")
        self.custom("CPU_A57 MIN_FREQ 0", "CPU_A57 MAX_FREQ 1000000")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_min_freq"), "102000")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "1000000")

    def test_two_settings_for_one_file(self):
        self.custom("CPU_A57 MAX_FREQ 918000",
                    "/sys/devices/system/cpu/cpu2/cpufreq/scaling_max_freq "
                    "1479000")
        self.assert_refused("line 3", "is already set in line 2")

    def test_highest_with_the_l4t_file(self):
        self.custom("EMC MAX_FREQ -1")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(EMC_CAP), "1600000000")

    def test_numbers_out_of_range(self):
        long = "9" * 5000
        for line in ("GPU MAX_FREQ " + long, "GPU MAX_FREQ \u0661\u0662",
                     "GPU MIN_FREQ -1", "EMC MAX_FREQ -2",
                     "EMC MAX_FREQ " + long):
            with self.subTest(line[:20]):
                self.custom(line)
                self.assert_refused("not a frequency", "line 2")
        for ident in (long, "\u0661", "1_0", "-1", ""):
            self.assertEqual(self.tool("-m", ident)[0], 2)
            self.configure("< POWER_MODEL ID=%s NAME=X >\n" % ident)
            self.assert_refused("ID=<number>")
            self.configure(CONFIG)
        self.put(GPU + "max_freq", long)
        self.assert_refused("does not hold a number")

    def test_names_that_cannot_be_shown(self):
        for name in ("a\x1b[31mb", "a\u202eb", "a\x07", "a\x85b", "a\x9b1m"):
            self.configure("< POWER_MODEL ID=0 NAME=%s >\n" % name)
            self.assert_refused("cannot be shown", "line 1")
        self.configure("< POWER_MODEL ID=0 NAME=%s >\n" % ("a" * 65))
        self.assert_refused("longer than 64")

    def test_values_that_are_not_valid(self):
        for line, word in (("CPU_A57 MAX_FREQ -5", "not a frequency"),
                           ("GPU MAX_FREQ fast", "not a frequency"),
                           ("CPU_ONLINE CORE_1 2", "0 (off) or 1 (on)"),
                           ("GPU_POWER_CONTROL_ENABLE X maybe", "'on' or")):
            with self.subTest(line):
                self.custom(line)
                self.assert_refused(word, "line 2")

    # cores

    def test_mode_without_any_core(self):
        self.custom(*["CPU_ONLINE CORE_%d 0" % n for n in range(4)])
        self.assert_refused("every core off")

    def test_core_without_switch(self):
        self.remove(CORE % 0)
        self.assertEqual(self.tool("-m", "1")[0], 0)
        self.custom("CPU_ONLINE CORE_0 0")
        code, _, errors = self.tool("-m", "0")
        self.assertEqual(code, 1)
        self.assertIn("core 0 cannot be turned off", errors)

    def test_core_that_does_not_exist(self):
        self.custom("CPU_ONLINE CORE_9 1")
        self.assert_refused("no core 9")

    # missing files

    def test_missing_file(self):
        self.custom("/sys/kernel/not_there 1")
        self.assert_refused("/sys/kernel/not_there does not exist", "line 2")

    def test_missing_memory_control_is_only_a_warning(self):
        self.remove(EMC_CAP)
        code, output, errors = self.tool("-m", "1")
        self.assertEqual(code, 0)
        self.assertIn("line 26: the memory clock cannot be set", errors)
        self.assertIn("memory clock limit was not set", output)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")

    def test_skip_missing_file(self):
        os.unlink(os.path.join(self.sys, "class/devfreq/57000000.gpu"))
        code, _, errors = self.tool("-m", "1", "--skip-missing")
        self.assertEqual(code, 0)
        self.assertIn("setting skipped", errors)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")

    def test_no_gpu(self):
        os.unlink(os.path.join(self.sys, "class/devfreq/57000000.gpu"))
        self.assert_refused("no GPU found")

    def test_core_that_came_up_goes_down_again_after_an_error(self):
        self.put(CORE % 3, 0)
        self.custom("CPU_ONLINE CORE_3 1", "GPU MAX_FREQ 1")
        self.assert_refused("below the lowest")
        self.assertEqual(self.get(CORE % 3), "0")

    # configuration file

    def test_missing_configuration(self):
        os.unlink(self.config)
        self.assert_refused("cannot read", "nvpmodel.conf")

    def test_bad_configuration(self):
        header = "< POWER_MODEL ID=0 NAME=X >\n"
        for text, word in (
                ("", "defines no POWER_MODEL"),
                ("CPU_ONLINE CORE_0 1\n", "outside a section"),
                ("< POWER_MODEL ID=0 NAME=X\n", "not complete"),
                ("< POWER_MODEL NAME=X >\n", "ID=<number>"),
                ("< POWER_MODEL ID=-1 NAME=X >\n", "ID=<number>"),
                ("< POWER_MODEL ID=0 >\n", "NAME=<name>"),
                (header + header, "used twice"),
                (header + "CPU_ONLINE 1\n", "expected"),
                (header + "/sys/a b 1\n", "expected"),
                (header + "/etc/passwd 1\n", "not below /sys"),
                (header + "/sys/../etc/passwd 1\n", "not below /sys"),
                (header + "WARP MAX_FREQ 1\n", "unknown setting")):
            with self.subTest(text):
                self.configure(text)
                self.assert_refused(word)

    def test_other_sections_are_named_and_not_used(self):
        self.configure("<FAN_CONFIG DEFAULT=quiet>\n" + CONFIG +
                       "< SOMETHING ELSE=1 >\nanything at all here 1 2 3\n")
        code, _, errors = self.tool("-m", "1")
        self.assertEqual(code, 0)
        self.assertIn("not used: SOMETHING, FAN_CONFIG", errors)
        self.assertEqual(self.tool("-q")[2], "")

    # saved mode

    def test_restore_after_a_restart(self):
        self.tool("-m", "1")
        self.put(CORE % 2, 1)
        self.put(CPU0 + "scaling_max_freq", 1479000)
        code, output, _ = self.tool("--restore")
        self.assertEqual(code, 0)
        self.assertIn("1 (5W)", output)
        self.assertEqual(self.get(CORE % 2), "0")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")

    def test_restore_without_saved_mode_uses_the_default(self):
        code, output, _ = self.tool("--restore")
        self.assertEqual(code, 0)
        self.assertIn("0 (MAXN), the default", output)
        self.assertFalse(os.path.exists(self.state))

    def test_saved_mode_that_left_the_configuration(self):
        self.tool("-m", "1")
        self.custom("CPU_ONLINE CORE_1 1")
        for arguments in (("-q",), ("--restore",)):
            code, _, errors = self.tool(*arguments)
            self.assertEqual(code, 1)
            self.assertIn("saved mode 1", errors)
        self.assertEqual(self.tool("--list")[1], "0\tX\t\n")

    def test_damaged_state_file(self):
        os.mkdir(self.state)
        for text in ("", "[]", "{}", "[" * 9000, '{"mode": %s}' % ("9" * 5000), '{"mode": "1"}', '{"mode": true}'):
            with self.subTest(text):
                with open(self.state + "/nvpmodel.json", "w") as stream:
                    stream.write(text)
                code, _, errors = self.tool("--restore")
                self.assertEqual(code, 1)
                self.assertIn("damaged", errors)
        self.assertEqual(self.tool("-m", "1")[0], 0)
        with open(self.state + "/nvpmodel.json") as stream:
            self.assertEqual(json.load(stream)["mode"], 1)


# The CPU zone of Linux 7.2.8 on the Nano: the fan and the clock limits.
UPSTREAM_TRIPS = [("critical", 102500, False), ("hot", 98500, False),
                  ("active", 96500, True), ("hot", 70000, True),
                  ("active", 50000, True), ("passive", 30000, True),
                  ("passive", 97000, False)]
FANS = """\
< FAN_CONFIG DEFAULT=quiet >
< FAN_PROFILE NAME=quiet >
FAN_LEVEL 1 51000
FAN_LEVEL 2 61000
FAN_LEVEL 3 71000
FAN_LEVEL 4 82000
< FAN_PROFILE NAME=cool >
FAN_LEVEL 1 36000
FAN_LEVEL 2 46000
FAN_LEVEL 3 56000
FAN_LEVEL 4 67000
"""


class FanTest(ConfiguredBoard):
    def setUp(self):
        super().setUp()
        self.configure(FANS + CONFIG)

    def tool(self, *arguments):
        return self.run_tool("nvpmodel", "--config", self.config, *arguments)

    def test_three_speeds(self):
        self.add_fan(UPSTREAM_TRIPS)
        code, output, errors = self.tool("-d", "cool")
        self.assertEqual((code, output), (0, "Fan profile set: cool\n"))
        self.assertRegex(errors, "does not use .*trip_point_3_temp for the fan")
        # Only the trip points of the fan change, and not the one for "off".
        # A write to a hot one would not end in the soctherm driver.
        self.assertEqual(self.trips(), [102500, 98500, 67000, 70000, 36000,
                                        30000, 97000])
        self.assertEqual(self.tool("-q")[1],
                         "NV Fan Mode:cool\nNV Power Mode: MAXN\n0\n")
        self.assertEqual(self.tool("--fmode", "quiet")[0], 0)
        self.assertEqual(self.trips(), [102500, 98500, 82000, 70000, 51000,
                                        30000, 97000])

    def test_four_speeds(self):
        self.add_fan([("critical", 102500, False), ("active", 51000, True),
                      ("active", 61000, True), ("active", 71000, True),
                      ("active", 82000, True), ("passive", 97000, False)], 4)
        self.assertEqual(self.tool("-d", "cool"),
                         (0, "Fan profile set: cool\n", ""))
        self.assertEqual(self.trips(), [102500, 36000, 46000, 56000, 67000, 97000])

    def test_import_with_the_fan_mode(self):
        self.add_fan([("critical", 102500, False), ("active", 51000, True),
                      ("active", 61000, True), ("active", 71000, True),
                      ("active", 82000, True), ("passive", 97000, False)], 4)
        path = os.path.join(self.base, "old")
        with open(path, "w") as stream:
            stream.write("pmode:0001 fmode:cool\n")
        self.assertEqual(self.tool("--import", path), (
            0, "Power mode imported: 1 (5W)\nFan profile imported: cool\n", ""))
        self.assertEqual(self.trips(), [102500, 36000, 46000, 56000, 67000, 97000])

    def test_restore(self):
        self.add_fan(UPSTREAM_TRIPS)
        # The default profile is set at boot without a line in the output,
        # and -q stays as on a stock Nano until a profile is chosen.
        self.assertEqual(self.tool("--restore"),
                         (0, "Power mode restored: 0 (MAXN), the default\n", ""))
        self.assertEqual(self.trips()[2:6], [82000, 70000, 51000, 30000])
        self.assertEqual(self.tool("-q")[1], "NV Power Mode: MAXN\n0\n")
        self.tool("-d", "cool")
        for number, (_, value, _) in enumerate(UPSTREAM_TRIPS):
            self.put(ZONE + "trip_point_%d_temp" % number, value)
        code, output, _ = self.tool("--restore")
        self.assertEqual(code, 0)
        self.assertIn("Fan profile restored: cool\n", output)
        self.assertEqual(self.trips()[2:6], [67000, 70000, 36000, 30000])
        self.assertEqual(self.tool("-m", "1")[0], 0)
        self.assertEqual(self.trips()[2:6], [67000, 70000, 36000, 30000])

    def test_board_without_a_fan(self):
        code, output, errors = self.tool("-d", "cool")
        self.assertEqual((code, output), (1, ""))
        self.assertIn("no trip point for a fan", errors)
        restored = "Power mode restored: 0 (MAXN), the default\n"
        self.assertEqual(self.tool("--restore"), (0, restored, ""))
        self.assertIn("fan profile was not set",
                      self.tool("--restore", "--verbose")[2])
        os.makedirs(self.state, exist_ok=True)
        with open(self.state + "/nvpmodel-fan.json", "w") as stream:
            stream.write('{"fan": "cool"}')
        code, output, errors = self.tool("--restore")
        self.assertEqual((code, output), (0, restored))
        self.assertIn("fan profile was not set", errors)

    def test_unknown_or_damaged_profile(self):
        self.add_fan(UPSTREAM_TRIPS)
        before = self.trips()
        code, _, errors = self.tool("-d", "loud")
        self.assertEqual(code, 1)
        self.assertIn("choose one of: quiet, cool", errors)
        os.mkdir(self.state)
        for text in ('{"fan": "loud"}', '{"fan": 1}', ""):
            with open(self.state + "/nvpmodel-fan.json", "w") as stream:
                stream.write(text)
            code, _, errors = self.tool("--restore")
            self.assertEqual(code, 0)
            self.assertIn("fan profile was not set", errors)
        self.assertEqual(self.trips(), before)

    def test_more_speeds_than_levels(self):
        self.add_fan([("active", 40000 + 5000 * n, True) for n in range(6)], 6)
        before = self.trips()
        code, _, errors = self.tool("-d", "cool")
        self.assertEqual(code, 1)
        self.assertIn("has 4 levels, but the fan has 6 speeds", errors)
        self.assertEqual(self.trips(), before)

    def test_speeds_and_trip_points_do_not_match(self):
        self.add_fan(UPSTREAM_TRIPS, 6)
        self.assertIn("6 speeds but 4 trip points", self.tool("-d", "cool")[2])

    def test_bad_profiles(self):
        for text, word in (
                ("< FAN_CONFIG >", "DEFAULT=<name>"),
                ("< FAN_CONFIG DEFAULT=x >\n< FAN_PROFILE NAME=y >\n"
                 "FAN_LEVEL 1 50000", "no fan profile x"),
                ("< FAN_PROFILE >", "NAME=<name>"),
                ("< FAN_PROFILE NAME=y >", "no FAN_LEVEL"),
                ("< FAN_PROFILE NAME=y >\nFAN_LEVEL 2 50000", "FAN_LEVEL 1"),
                ("< FAN_PROFILE NAME=y >\nFAN_LEVEL 1 96000", "to 95000"),
                ("< FAN_PROFILE NAME=y >\nFAN_LEVEL 1 50", "from 20000"),
                ("< FAN_PROFILE NAME=y >\nFAN_LEVEL 1 50000\n"
                 "FAN_LEVEL 2 50000", "higher temperature")):
            with self.subTest(text):
                self.configure(text + "\n" + CONFIG)
                code, _, errors = self.tool("-q")
                self.assertEqual(code, 1)
                self.assertIn(word, errors)


class StockCompatibilityTest(ConfiguredBoard):
    """Options and texts that scripts for the stock tool use."""

    def tool(self, *arguments):
        return self.run_tool("nvpmodel", "--config", self.config, *arguments)

    def status(self, text, name="status"):
        path = os.path.join(self.base, name)
        with open(path, "w") as stream:
            stream.write(text)
        return path

    def test_default_mode_of_the_file(self):
        self.configure("< PM_CONFIG DEFAULT=1 >\n" + CONFIG)
        self.assertEqual(self.tool("-q")[1], "NV Power Mode: 5W\n1\n")
        self.assertIn("1 (5W), the default", self.tool("--restore")[1])
        for text, word in (("DEFAULT=7", "no mode 7"), ("", "DEFAULT=<number>")):
            self.configure("< PM_CONFIG %s >\n%s" % (text, CONFIG))
            self.assertIn(word, self.tool("-q")[2])

    def test_conf_alone_sets_the_saved_or_the_default_mode(self):
        def conf(*arguments):
            return self.run_tool("nvpmodel", "-f", self.config, *arguments)
        self.assertIn("0 (MAXN), the default", conf()[1])
        self.assertEqual(conf("-m", "1")[0], 0)
        self.put(CPU0 + "scaling_max_freq", 1479000)
        self.assertEqual(conf()[1], "Power mode restored: 1 (5W)\n")
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")
        self.assertEqual(conf("-q")[1], "NV Power Mode: 5W\n1\n")
        self.custom("CPU_A57 MAX_FREQ 1036800")
        code, output, errors = conf()
        self.assertEqual((code, output),
                         (0, "Power mode restored: 0 (X), the default\n"))
        self.assertIn("saved mode 1", errors)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "1036800")

    def test_parse(self):
        self.configure("< PM_CONFIG DEFAULT=1 >\n" + CONFIG)
        before = self.tree()
        self.assertEqual(self.tool("-p"), (
            0, "succeed to parse file %s.\n" % self.config, ""))
        output = self.tool("-p", "--verbose")[1]
        for line in ("PM_CONFIG: DEFAULT=5W(1)", "POWER_MODEL: ID=0 NAME=MAXN",
                     "POWER_MODEL: ID=1 NAME=5W", "CPU_A57 MAX_FREQ 918000"):
            self.assertIn("NVPM VERB: %s\n" % line, output)
        self.assertEqual(before, self.tree())
        self.configure("nonsense\n")
        self.assertEqual(self.tool("--parse")[0], 1)

    def test_verbose_query(self):
        output = self.tool("-q", "--verbose")[1]
        self.assertIn("NVPM VERB: Current mode: NV Power Mode: MAXN\n0\n", output)

    def test_no_limit_as_a_large_number(self):
        self.custom("CPU_A57 MAX_FREQ 2147483647", "GPU MAX_FREQ 2147483647")
        self.assertEqual(self.tool("-m", "0")[0], 0)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "1479000")
        self.assertEqual(self.get(GPU + "max_freq"), "921600000")

    def test_mode_saved_by_a_stock_installation(self):
        self.status("pmode:0001\n")
        self.assertEqual(self.tool("-q")[1], "NV Power Mode: 5W\n1\n")
        self.assertEqual(self.tool("--restore")[1],
                         "Power mode restored: 1 (5W)\n")
        self.tool("-m", "0")            # our own saved mode comes first
        self.assertEqual(self.tool("-q")[1], "NV Power Mode: MAXN\n0\n")

    def test_unusable_stock_file_gives_the_default(self):
        for text in ("pmode:0009\n", "pmode:\n", "", "x" * 9000):
            self.status(text)
            self.assertEqual(self.tool("-q"), (0, "NV Power Mode: MAXN\n0\n", ""))

    def test_import(self):
        path = self.status("pmode:0001\nother:text\n", "old")
        code, output, errors = self.tool("--import", path)
        self.assertEqual((code, output), (0, "Power mode imported: 1 (5W)\n"))
        self.assertIn("not used: 'other:text'", errors)
        self.assertEqual(self.get(CPU0 + "scaling_max_freq"), "918000")
        os.unlink(path)
        self.assertEqual(self.tool("-q")[1], "NV Power Mode: 5W\n1\n")
        for text, word in (("pmode:0009", "mode 9 is not"), ("", "no 'pmode")):
            code, _, errors = self.tool("--import", self.status(text, "old"))
            self.assertEqual(code, 1)
            self.assertIn(word, errors)
        self.assertIn("no 'pmode", self.tool("--import")[2])
        self.assertEqual(self.tool("--import", "relative")[0], 2)

    def test_stock_file_of_a_jetson_nano(self):
        self.status("pmode:0001 fmode:fanNull\n")
        self.assertEqual(self.tool("-q"), (0, "NV Power Mode: 5W\n1\n", ""))
        self.assertEqual(self.tool("--import"),
                         (0, "Power mode imported: 1 (5W)\n", ""))

    def test_import_with_an_unknown_fan_mode(self):
        path = self.status("pmode:0001 fmode:wind\n", "old")
        code, output, errors = self.tool("--import", path)
        self.assertEqual((code, output), (0, "Power mode imported: 1 (5W)\n"))
        self.assertIn("there is no fan profile 'wind'", errors)

    def test_options_of_the_stock_tool_without_effect(self):
        for options in (("--boot",), ("-o", "l4t"), ("--os", "L4T", "--boot")):
            self.assertEqual(self.tool("-m", "1", *options)[0], 0)
            self.assertEqual(self.tool("-q", *options),
                             (0, "NV Power Mode: 5W\n1\n", ""))
        self.assertEqual(self.tool("-o", "android")[0], 2)

    def test_user_data_file(self):
        path = os.path.join(self.base, "data", "status")
        self.assertEqual(self.tool("-m", "1", "-u", path)[0], 0)
        with open(path) as stream:
            self.assertEqual(stream.read(), "pmode:0001\n")
        self.assertFalse(os.path.exists(self.state))
        self.assertEqual(self.tool("-q", "-u", path)[1], "NV Power Mode: 5W\n1\n")
        self.assertEqual(self.tool("-q")[1], "NV Power Mode: MAXN\n0\n")

    def test_wait(self):
        self.assertEqual(self.tool("-w", "0", "-q")[0], 0)
        self.assertEqual(self.tool("-w", "soon")[0], 2)

    def test_verify(self):
        self.tool("-m", "1")
        before = self.tree()
        self.assertEqual(self.tool("--verify"),
                         (0, "Power mode 1 (5W): in effect\n", ""))
        self.assertEqual(before, self.tree())
        self.put(CPU0 + "scaling_max_freq", 1479000)
        self.put(CORE % 3, 1)
        before = self.tree()
        code, output, _ = self.tool("--verify")
        self.assertEqual(code, 1)
        self.assertIn("/scaling_max_freq: 1479000, the mode says 918000\n", output)
        self.assertIn("/cpu3/online: 1, the mode says 0\n", output)
        self.assertIn("Power mode 1 (5W): 2 settings differ\n", output)
        self.assertEqual(before, self.tree())

    def test_verify_the_fan(self):
        self.configure(FANS + CONFIG)
        self.add_fan(UPSTREAM_TRIPS)
        self.tool("--restore")
        self.assertEqual(self.tool("--verify")[0], 0)
        self.put(ZONE + "trip_point_4_temp", 50000)
        code, output, _ = self.tool("--verify")
        self.assertEqual(code, 1)
        self.assertIn("trip_point_4_temp: 50000, the mode says 51000", output)

    def test_verify_without_a_file(self):
        os.unlink(os.path.join(self.sys, "class/devfreq/57000000.gpu"))
        code, output, errors = self.tool("--verify")
        self.assertEqual((code, output), (1, ""))
        self.assertIn("cannot be checked", errors)

    def test_one_action_at_a_time(self):
        self.assertEqual(self.tool("-q", "-m", "1")[0], 2)
        self.assertEqual(self.tool("--verify", "-p")[0], 2)


class WriteOrderTest(ConfiguredBoard):
    """Runs inside this process, to see and to refuse single writes."""

    def setUp(self):
        super().setUp()
        with mock.patch.dict(os.environ, self.environment()):
            self.module = load_module()
        self.writes = []
        self.refuse = None
        real_write = self.module.raw_write

        def write(path, value):
            if self.refuse and path.endswith(self.refuse):
                raise PermissionError(1, "Operation not permitted")
            self.writes.append((path[len(self.sys) + 1:], str(value)))
            real_write(path, value)
            self.check_limits()
        self.module.raw_write = write

    def check_limits(self):
        for prefix in (CPU0 + "scaling_", GPU):
            self.assertLessEqual(int(self.get(prefix + "min_freq")),
                                 int(self.get(prefix + "max_freq")))

    def set_mode(self, ident):
        modes, _ = self.module.parse_config(self.config)
        self.module.apply_mode(modes[ident], self.config, False, self.fail)

    def test_limits_never_cross(self):
        self.put(CPU0 + "scaling_min_freq", 1479000)
        self.put(GPU + "min_freq", 921600000)
        self.set_mode(1)
        self.custom("CPU_A57 MIN_FREQ 1479000", "CPU_A57 MAX_FREQ 1479000",
                    "GPU MIN_FREQ 921600000", "GPU MAX_FREQ 921600000")
        self.set_mode(0)
        self.assertEqual(self.get(GPU + "min_freq"), "921600000")

    def test_gpu_is_awake_while_its_clock_changes(self):
        self.set_mode(1)
        names = [name for name, _ in self.writes]
        gpu_write = names.index("class/devfreq/57000000.gpu/max_freq")
        power = [i for i, name in enumerate(names) if name == GPU_POWER]
        self.assertEqual([self.writes[i][1] for i in power], ["on", "auto"])
        self.assertTrue(power[0] < gpu_write < power[1])

    def test_refused_write_puts_everything_back(self):
        before = {path: text for path, (text, _) in self.tree().items()}
        self.refuse = "cpu2/online"
        with self.assertRaisesRegex(self.module.PowerError, "as root"):
            self.set_mode(1)
        after = {path: text for path, (text, _) in self.tree().items()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
