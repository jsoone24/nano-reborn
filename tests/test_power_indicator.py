# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from power_tools_fakesys import PAYLOAD, TOOLS, FakeBoard      # noqa: E402

sys.path.insert(0, os.path.dirname(TOOLS["nvpmodel_indicator.py"]))
import nvpmodel_indicator as tool      # noqa: E402


class TextTest(unittest.TestCase):
    def test_language(self):
        for environment, language in (
                ({}, "en"), ({"LANG": "ko_KR.UTF-8"}, "ko"),
                ({"LANG": "ko"}, "ko"), ({"LANG": "kok_IN"}, "en"),
                ({"LANG": "ko_KR.UTF-8", "LC_ALL": "C"}, "en"),
                ({"LANG": "C", "LC_MESSAGES": "ko_KR.UTF-8"}, "ko")):
            with self.subTest(environment):
                self.assertIs(tool.pick_texts(environment),
                              tool.TEXTS[language])

    def test_both_languages_have_every_text(self):
        self.assertEqual(set(tool.TEXTS["en"]), set(tool.TEXTS["ko"]))

    def test_messages_after_a_change(self):
        texts = tool.TEXTS["en"]
        self.assertIsNone(tool.failure_text(0, "", texts))
        self.assertIsNone(tool.failure_text(126, "dismissed", texts))
        self.assertEqual(tool.failure_text(127, "x", texts), texts["denied"])
        self.assertEqual(tool.failure_text(1, "why\n", texts), "why")
        self.assertEqual(tool.failure_text(1, "", texts), texts["failed"])

    def test_lines_that_are_not_modes(self):
        for line in ("\u0661\tX\t", "\u00b2\tX\t", "1\tX", "9" * 5000 + "\tX\t"):
            self.assertEqual(tool.parse_modes(line), [])

    def test_icon(self):
        self.assertEqual(
            tool.ICON, "/usr/share/jetson-desktop/nano-reborn-indicator.svg")
        self.assertTrue(os.access(
            PAYLOAD + tool.SET_HELPER, os.X_OK))
        artwork = os.path.join(PAYLOAD, "../../public_edition/artwork")
        for icon in (tool.ICON, tool.ALERT_ICON):
            self.assertTrue(os.path.exists(
                os.path.join(artwork, os.path.basename(icon))), icon)

    def test_command_needs_no_shell(self):
        self.assertEqual(tool.set_command(1),
                         ["pkexec", "/usr/libexec/jetson-desktop/nvpmodel-set", "1"])


class ModeListTest(FakeBoard):
    def test_reads_the_output_of_the_command(self):
        config = os.path.join(self.base, "conf")
        with open(config, "w") as stream:
            stream.write("< POWER_MODEL ID=0 NAME=MAXN >\n"
                         "< POWER_MODEL ID=1 NAME=5W >\n")
        command = [sys.executable, TOOLS["nvpmodel"],
                   "--config", config, "--list"]
        with mock.patch.object(tool, "LIST_COMMAND", command), \
                mock.patch.dict(os.environ, self.environment()):
            self.assertEqual(tool.read_modes(),
                             [(0, "MAXN", True), (1, "5W", False)])
            os.unlink(config)
            self.assertEqual(tool.read_modes(), [])

    def test_command_is_missing(self):
        with mock.patch.object(tool, "LIST_COMMAND", ["/nonexistent/tool"]):
            self.assertEqual(tool.read_modes(), [])

    def test_unexpected_output(self):
        self.assertEqual(tool.parse_modes("hello\n1\tA\n\nx\tB\t\n"), [])


INTERRUPTS = """\
           CPU0       CPU1       CPU2       CPU3
 11:      %d          %d          0          0  GICv2  83 Level     soctherm_edp
 12:        900          0          0          0  GICv2  80 Level     soctherm_thermal
IPI0:       100        100        100        100  Rescheduling interrupts
"""


class WatchTest(FakeBoard):
    def setUp(self):
        super().setUp()
        self.interrupts(3, 4)
        self.zone(0, "cpu-thermal", 40000)
        self.zone(1, "gpu-thermal", 38000)
        self.zone(2, "PMIC-Die", 100000)
        self.cooler(0, "pwm-fan", 2)
        self.cooler(1, "cpufreq-cpu0", 0)
        self.cooler(2, "emc", 1)
        self.cooler(3, "devfreq-57000000.gpu", 0)
        self.watch = tool.Watch(self.base)

    def interrupts(self, *counts):
        os.makedirs(os.path.join(self.base, "proc"), exist_ok=True)
        with open(os.path.join(self.base, "proc/interrupts"), "w") as stream:
            stream.write(INTERRUPTS % counts)

    def zone(self, number, kind, temperature):
        folder = "class/thermal/thermal_zone%d/" % number
        self.put(folder + "type", kind)
        self.put(folder + "temp", temperature)

    def cooler(self, number, kind, state):
        folder = "class/thermal/cooling_device%d/" % number
        self.put(folder + "type", kind)
        self.put(folder + "cur_state", state)

    def test_nothing_to_warn_about(self):
        # Alarms before the start of the program, the fan and the memory
        # refresh rate are no reason for a warning.
        for now in range(0, 60, 3):
            self.assertEqual(self.watch.look(now), ((), []))

    def test_alarm_interrupt(self):
        self.interrupts(3, 5)
        self.assertEqual(self.watch.look(3), (("power",), ["power"]))
        self.assertEqual(self.watch.look(6), (("power",), []))
        self.assertEqual(self.watch.look(17.9), (("power",), []))
        self.assertEqual(self.watch.look(18), ((), []))
        # Again soon after: the icon, but no second notification.
        self.interrupts(4, 5)
        self.assertEqual(self.watch.look(21), (("power",), []))
        self.assertEqual(self.watch.look(100), ((), []))
        self.interrupts(4, 9)
        self.assertEqual(self.watch.look(123), (("power",), ["power"]))

    def test_no_interrupt_row(self):
        os.unlink(os.path.join(self.base, "proc/interrupts"))
        self.assertEqual(self.watch.look(3), ((), []))
        self.interrupts(9, 9)
        self.assertEqual(self.watch.look(6), ((), []))
        self.assertIsNone(tool.alarm_count("garbage\n\n"))

    def test_power_monitor(self):
        self.put("class/hwmon/hwmon1/name", "ina3221")
        self.put("class/hwmon/hwmon1/curr2_crit_alarm", 0)
        self.put("class/hwmon/hwmon2/name", "other")
        self.put("class/hwmon/hwmon2/curr1_crit_alarm", 1)
        self.assertEqual(self.watch.look(3), ((), []))
        self.put("class/hwmon/hwmon1/curr2_crit_alarm", 1)
        self.assertEqual(self.watch.look(6), (("power",), ["power"]))

    def test_clock_limits(self):
        for number, kind in ((1, "cpufreq-cpu0"), (3, "devfreq-57000000.gpu")):
            watch = tool.Watch(self.base)
            self.cooler(number, kind, 2)
            self.assertEqual(watch.look(3), (("heat",), ["heat"]))
            self.cooler(number, kind, 0)
            self.assertEqual(watch.look(6), ((), []))

    def test_hot_surface(self):
        self.zone(0, "cpu-thermal", 61000)
        self.zone(1, "gpu-thermal", 58900)
        self.assertEqual(self.watch.look(3), ((), []))
        self.zone(1, "gpu-thermal", 59000)
        self.assertEqual(self.watch.look(6), (("surface",), ["surface"]))
        self.zone(0, "cpu-thermal", 52000)
        self.assertEqual(self.watch.look(9), (("surface",), []))
        self.zone(1, "gpu-thermal", 57000)
        self.assertEqual(self.watch.look(12), ((), []))

    def test_temperature_cannot_be_read(self):
        for number in range(3):
            os.unlink(os.path.join(
                self.sys, "class/thermal/thermal_zone%d/temp" % number))
        self.assertEqual(self.watch.look(3), ((), []))

    def test_order(self):
        self.interrupts(9, 9)
        self.cooler(1, "cpufreq-cpu0", 1)
        self.zone(0, "cpu-thermal", 97000)
        self.zone(1, "gpu-thermal", 90000)
        self.assertEqual(self.watch.look(3)[0], ("power", "heat", "surface"))


class MenuTest(unittest.TestCase):
    """Drives the menu code with stand-ins for the desktop libraries."""

    def setUp(self):
        self.gio, self.gtk, self.library, self.glib = (
            mock.MagicMock() for _ in "1234")
        self.glib.get_monotonic_time.return_value = 5000000
        self.watch = mock.Mock()
        self.watch.look.return_value = ((), [])
        modes = [(0, "MAXN", True), (1, "5W", False)]
        patcher = mock.patch.object(tool, "read_modes", return_value=modes)
        self.read_modes = patcher.start()
        self.addCleanup(patcher.stop)
        self.indicator = tool.PowerIndicator(
            (self.gio, self.gtk, self.library, self.glib), tool.TEXTS["en"],
            self.watch)
        self.shown = self.library.Indicator.new.return_value

    def test_label_and_items(self):
        self.shown.set_label.assert_called_with("MAXN", "")
        labels = [call[1]["label"]
                  for call in self.gtk.CheckMenuItem.call_args_list]
        self.assertEqual(labels, ["0: MAXN", "1: 5W"])

    def test_choosing_a_mode_starts_the_command_once(self):
        self.indicator.choose(None, 1, False)
        self.indicator.choose(None, 1, False)
        self.gio.Subprocess.new.assert_called_once_with(
            ["pkexec", "/usr/libexec/jetson-desktop/nvpmodel-set", "1"],
            self.gio.SubprocessFlags.STDERR_PIPE)

    def test_choosing_the_present_mode_does_nothing(self):
        self.indicator.choose(None, 0, True)
        self.gio.Subprocess.new.assert_not_called()

    def finish_with(self, status, errors):
        self.indicator.choose(None, 1, False)
        process = mock.MagicMock()
        process.communicate_utf8_finish.return_value = (True, None, errors)
        process.get_exit_status.return_value = status
        self.indicator.changed(process, None)
        self.assertFalse(self.indicator.busy)

    def test_failure_is_shown(self):
        self.finish_with(1, "no such file")
        self.gtk.MessageDialog.return_value.format_secondary_text \
            .assert_called_once_with("no such file")

    def test_dismissed_password_window_is_not_an_error(self):
        self.finish_with(126, "")
        self.gtk.MessageDialog.assert_not_called()

    def test_command_cannot_start(self):
        self.gio.Subprocess.new.side_effect = OSError("pkexec not found")
        self.indicator.choose(None, 1, False)
        self.assertFalse(self.indicator.busy)
        self.gtk.MessageDialog.assert_called_once()

    def labels(self):
        return [call[1]["label"] for call in self.gtk.MenuItem.call_args_list]

    def test_tegrastats(self):
        self.assertIn("Run tegrastats", self.labels())
        self.indicator.run_tegrastats(None)
        self.gio.Subprocess.new.assert_called_once_with(
            ["gnome-terminal", "--title=tegrastats", "--",
             "/usr/bin/tegrastats"], self.gio.SubprocessFlags.NONE)
        self.gtk.MessageDialog.assert_not_called()
        self.gio.Subprocess.new.side_effect = OSError("no terminal")
        self.indicator.run_tegrastats(None)
        self.gtk.MessageDialog.assert_called_once()

    def test_the_timer_goes_on(self):
        self.glib.timeout_add_seconds.assert_called_once_with(
            tool.CHECK_SECONDS, self.indicator.check)
        self.assertIs(self.indicator.check(), True)
        self.watch.look.assert_called_with(5.0)
        self.shown.set_icon_full.assert_not_called()

    def test_warning(self):
        self.watch.look.return_value = (("power", "surface"), ["power"])
        self.gtk.MenuItem.reset_mock()
        self.indicator.check()
        self.shown.set_icon_full.assert_called_once_with(
            tool.ALERT_ICON, tool.TEXTS["en"]["power"])
        self.assertIn(tool.TEXTS["en"]["power"], self.labels())
        self.assertIn(tool.TEXTS["en"]["surface"], self.labels())
        bus = self.gio.bus_get_sync.return_value
        bus.call_sync.assert_called_once()
        self.assertEqual(bus.call_sync.call_args[0][3], "Notify")
        signature, values = self.glib.Variant.call_args[0]
        self.assertEqual(signature, "(susssasa{sv}i)")
        self.assertEqual(values[3:5], (tool.TEXTS["en"]["power"],
                                       tool.TEXTS["en"]["power_more"]))
        # Nothing changes: the open menu is left alone.
        self.gtk.Menu.reset_mock()
        self.watch.look.return_value = (("power", "surface"), [])
        self.indicator.check()
        self.gtk.Menu.assert_not_called()
        self.watch.look.return_value = ((), [])
        self.indicator.check()
        self.shown.set_icon_full.assert_called_with(tool.ICON, "Power mode")
        bus.call_sync.assert_called_once()

    def test_no_notification_service(self):
        self.gio.bus_get_sync.side_effect = OSError("no bus")
        self.watch.look.return_value = (("heat",), ["heat"])
        with mock.patch("sys.stderr"):
            self.assertIs(self.indicator.check(), True)
        self.shown.set_icon_full.assert_called_once()

    def test_no_modes(self):
        self.read_modes.return_value = []
        self.indicator.refresh()
        self.shown.set_label.assert_called_with("", "")


if __name__ == "__main__":
    unittest.main()
