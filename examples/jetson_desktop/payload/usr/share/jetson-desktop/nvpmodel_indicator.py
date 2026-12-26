#!/usr/bin/python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
#
# This is an independent program. It is not an NVIDIA product and NVIDIA does
# not endorse or support it.
"""Panel indicator that shows the power mode and lets the user change it.

It asks the nvpmodel command of this project for the modes and the present
mode. To change the mode it starts a helper through pkexec; the polkit policy of
this project allows it without a password for the active local user.
The menu also starts tegrastats. While the kernel slows the board down, or the
board is hot, the icon is red and a notification says why. The Developer Guide
describes these functions of the stock indicator ("nvpmodel GUI" and "Under
Voltage and Over Current Protection", Jetson Nano page).

Interfaces: AyatanaAppIndicator3 0.1, GTK 3 and GIO reference documentation,
pkexec(1) of polkit for the exit codes, the Desktop Notifications
Specification, and these files of the kernel, which every user can read:
  /proc/interrupts                      the row soctherm_edp counts the
                                        over-current and low-voltage alarms
                                        (drivers/thermal/tegra/soctherm.c)
  /sys/class/hwmon/*/curr*_crit_alarm   a limit of the power monitor
                                        (Documentation/hwmon/ina3221.rst)
  /sys/class/thermal/cooling_device*    clock limits that are in use because
                                        of heat, and thermal_zone* for the
                                        temperatures (sysfs-api.rst)
"""

import glob
import os
import re
import subprocess
import sys

LIST_COMMAND = ["/usr/sbin/nvpmodel", "--list"]
# The helper sets the mode as root. It gets one argument, the mode ID.
SET_HELPER = "/usr/libexec/jetson-desktop/nvpmodel-set"
# The directory where nvpmodel saves the mode; a change there updates the menu.
STATE_DIR = "/var/lib/nano-reborn"
# The desktop kit installs this file from examples/public_edition/artwork.
ICON = "/usr/share/jetson-desktop/nano-reborn-indicator.svg"
ALERT_ICON = "/usr/share/jetson-desktop/nano-reborn-indicator-alert.svg"
TEGRASTATS = ["gnome-terminal", "--title=tegrastats", "--",
              "/usr/bin/tegrastats"]

ALARM_INTERRUPT = "soctherm_edp"
CLOCK_LIMITS = ("cpufreq-", "devfreq-")     # types of the cooling devices
CHECK_SECONDS = 3
# An over-current event is over in microseconds; show it for this long.
ALARM_SECONDS = 15
# The same warning comes at most once in this time.
QUIET_SECONDS = 120
# The guide warns at a heat sink temperature of 60 degrees Celsius. The Nano has
# no sensor on the heat sink. The mean of the CPU and the GPU, which the stock
# device tree uses for the fan, is a little above it.
HOT = 60000
NOT_HOT = 55000
WARNINGS = ("power", "heat", "surface")     # the most serious one first

PKEXEC_DISMISSED = 126
PKEXEC_DENIED = 127

TEXTS = {
    "en": {
        "title": "Power mode",
        "unknown": "Power mode unknown",
        "no_modes": "The power modes cannot be read",
        "quit": "Quit",
        "tegrastats": "Run tegrastats",
        "no_tegrastats": "tegrastats could not be started",
        "power": "Throttled: low input voltage or too much current",
        "power_more": "The board runs slower so that it does not shut down. "
                      "Use a power supply that gives 5 V and enough current.",
        "heat": "Throttled: too hot",
        "heat_more": "The board runs slower to cool down. Give it more air or "
                     "a fan.",
        "surface": "Hot surface",
        "surface_more": "The heat sink can be 60 °C or hotter. Do not touch "
                        "it.",
        "failed": "The power mode was not changed",
        "denied": "You are not allowed to change the power mode, or pkexec "
                  "could not start the command.",
    },
    "ko": {
        "title": "전원 모드",
        "unknown": "전원 모드를 알 수 없음",
        "no_modes": "전원 모드 목록을 읽을 수 없습니다",
        "quit": "종료",
        "tegrastats": "tegrastats 실행",
        "no_tegrastats": "tegrastats를 실행하지 못했습니다",
        "power": "속도 제한 중: 입력 전압이 낮거나 전류가 너무 큼",
        "power_more": "보드가 꺼지지 않도록 속도를 낮췄습니다. 5 V를 충분한 "
                      "전류로 공급하는 전원 어댑터를 쓰세요.",
        "heat": "속도 제한 중: 온도가 너무 높음",
        "heat_more": "온도를 낮추려고 속도를 낮췄습니다. 바람이 잘 통하게 "
                     "하거나 팬을 다세요.",
        "surface": "표면이 뜨거움",
        "surface_more": "방열판이 60 °C 이상일 수 있습니다. 만지지 마세요.",
        "failed": "전원 모드를 바꾸지 못했습니다",
        "denied": "전원 모드를 바꿀 권한이 없거나 pkexec가 명령을 실행하지 "
                  "못했습니다.",
    },
}


def pick_texts(environment):
    """Korean when the message language is Korean, else English."""
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        if environment.get(name):
            is_korean = environment[name].split("_")[0].split(".")[0] == "ko"
            return TEXTS["ko" if is_korean else "en"]
    return TEXTS["en"]


def parse_modes(output):
    """Turn 'ID<tab>name<tab>current' lines into [(ID, name, is current)]."""
    modes = []
    for line in output.splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and re.fullmatch("[0-9]{1,9}", fields[0]):
            modes.append((int(fields[0]), fields[1], fields[2] == "current"))
    return modes


def read_modes():
    try:
        result = subprocess.run(LIST_COMMAND, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL,
                                universal_newlines=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_modes(result.stdout) if result.returncode == 0 else []


def set_command(ident):
    return ["pkexec", SET_HELPER, str(ident)]


def failure_text(status, error_output, texts):
    """Return the message for a finished change, or None when none is due."""
    if status in (0, PKEXEC_DISMISSED):
        return None
    if status == PKEXEC_DENIED:
        return texts["denied"]
    return error_output.strip() or texts["failed"]


# --- warnings --------------------------------------------------------------

def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            return stream.read().strip()
    except OSError:
        return ""


def read_number(path):
    text = read_text(path)
    return int(text) if re.fullmatch("-?[0-9]{1,18}", text) else None


def alarm_count(interrupts):
    """The number of alarms since the start, or None without the interrupt."""
    for line in interrupts.splitlines():
        words = line.split()
        if words and words[-1] == ALARM_INTERRUPT:
            count = 0
            for word in words[1:]:
                if not re.fullmatch("[0-9]{1,18}", word):
                    break
                count += int(word)
            return count
    return None


def power_limit_reached(root="/"):
    return any(read_text(os.path.join(os.path.dirname(name), "name"))
               == "ina3221" and read_number(name)
               for name in glob.glob(os.path.join(
                   root, "sys/class/hwmon/hwmon*/curr*_crit_alarm")))


def clocks_limited_by_heat(root="/"):
    return any(read_text(folder + "/type").startswith(CLOCK_LIMITS) and
               read_number(folder + "/cur_state")
               for folder in glob.glob(os.path.join(
                   root, "sys/class/thermal/cooling_device*")))


def board_temperature(root="/"):
    """The mean of the CPU and GPU temperatures, or None."""
    values = [read_number(folder + "/temp") for folder in glob.glob(
        os.path.join(root, "sys/class/thermal/thermal_zone*"))
        if read_text(folder + "/type") in ("cpu-thermal", "gpu-thermal")]
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


class Watch:
    """Looks at the kernel files and says which warnings are due."""

    def __init__(self, root="/"):
        self.root = root
        self.count = self.count_now()
        self.last_alarm = None
        self.hot = False
        self.active = ()
        self.told = {}          # warning -> time of its last notification

    def count_now(self):
        return alarm_count(read_text(os.path.join(self.root,
                                                  "proc/interrupts")))

    def look(self, now):
        """Return (active warnings, warnings that need a notification)."""
        count = self.count_now()
        if (count is not None and self.count is not None and
                count > self.count) or power_limit_reached(self.root):
            self.last_alarm = now
        self.count = count
        temperature = board_temperature(self.root)
        if temperature is not None:
            self.hot = temperature >= (NOT_HOT if self.hot else HOT)
        due = {
            "power": self.last_alarm is not None and
            now - self.last_alarm < ALARM_SECONDS,
            "heat": clocks_limited_by_heat(self.root),
            "surface": self.hot,
        }
        before, self.active = self.active, tuple(w for w in WARNINGS if due[w])
        new = [w for w in self.active if w not in before and
               (w not in self.told or now - self.told[w] >= QUIET_SECONDS)]
        for warning in new:
            self.told[warning] = now
        return self.active, new


# --- desktop ---------------------------------------------------------------

def load_toolkit():
    import gi
    gi.require_version("Gtk", "3.0")
    try:
        gi.require_version("AyatanaAppIndicator3", "0.1")
        from gi.repository import AyatanaAppIndicator3 as indicator_library
    except (ValueError, ImportError):
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3 as indicator_library
    from gi.repository import Gio, GLib, Gtk
    return Gio, Gtk, indicator_library, GLib


class PowerIndicator:
    def __init__(self, toolkit, texts, watch=None):
        self.gio, self.gtk, library, self.glib = toolkit
        self.texts = texts
        self.busy = False
        self.watch = watch or Watch()
        self.warnings = ()
        self.bus = None
        self.shown = {}         # warning -> ID of its notification
        self.indicator = library.Indicator.new(
            "nano-reborn-power-mode", ICON,
            library.IndicatorCategory.HARDWARE)
        self.indicator.set_title(texts["title"])
        self.indicator.set_status(library.IndicatorStatus.ACTIVE)
        self.monitor = self.gio.File.new_for_path(STATE_DIR).monitor_directory(
            self.gio.FileMonitorFlags.WATCH_MOVES, None)
        self.monitor.connect("changed", lambda *_: self.refresh())
        self.refresh()
        self.check()
        self.glib.timeout_add_seconds(CHECK_SECONDS, self.check)

    def check(self):
        """Look for warnings. The timer calls this again while it is True."""
        active, new = self.watch.look(self.glib.get_monotonic_time() / 1e6)
        if active != self.warnings:
            self.warnings = active
            self.indicator.set_icon_full(ALERT_ICON if active else ICON,
                                         self.texts[active[0] if active
                                                    else "title"])
            self.refresh()
        for warning in new:
            self.notify(warning)
        return True

    def notify(self, warning):
        """Notify() of the Desktop Notifications Specification."""
        try:
            if self.bus is None:
                self.bus = self.gio.bus_get_sync(self.gio.BusType.SESSION, None)
            hints = {"urgency": self.glib.Variant("y", 1)}
            reply = self.bus.call_sync(
                "org.freedesktop.Notifications",
                "/org/freedesktop/Notifications",
                "org.freedesktop.Notifications", "Notify",
                self.glib.Variant("(susssasa{sv}i)", (
                    self.texts["title"], self.shown.get(warning, 0),
                    ALERT_ICON, self.texts[warning],
                    self.texts[warning + "_more"], [], hints, -1)),
                None, self.gio.DBusCallFlags.NONE, 2000, None)
            self.shown[warning] = reply.unpack()[0]
        except Exception as error:      # GLib.Error; the red icon is still there
            print("nvpmodel_indicator: no notification: %s" % error,
                  file=sys.stderr)

    def run_tegrastats(self, _item):
        try:
            self.gio.Subprocess.new(TEGRASTATS, self.gio.SubprocessFlags.NONE)
        except Exception as error:      # GLib.Error, no terminal program
            self.show_error(self.texts["no_tegrastats"], str(error))

    def refresh(self):
        modes = read_modes()
        current = [name for _, name, is_current in modes if is_current]
        self.indicator.set_label(current[0] if current else "", "")

        menu = self.gtk.Menu()
        heading = self.gtk.MenuItem(
            label="%s: %s" % (self.texts["title"], current[0]) if current
            else self.texts["unknown"])
        heading.set_sensitive(False)
        menu.append(heading)
        for warning in self.warnings:
            item = self.gtk.MenuItem(label=self.texts[warning])
            item.set_sensitive(False)
            menu.append(item)
        for ident, name, is_current in modes:
            item = self.gtk.CheckMenuItem(label="%d: %s" % (ident, name))
            item.set_draw_as_radio(True)
            item.set_active(is_current)
            item.set_sensitive(not self.busy)
            # Connect last, so that set_active cannot start a mode change.
            item.connect("activate", self.choose, ident, is_current)
            menu.append(item)
        if not modes:
            item = self.gtk.MenuItem(label=self.texts["no_modes"])
            item.set_sensitive(False)
            menu.append(item)
        menu.append(self.gtk.SeparatorMenuItem())
        statistics = self.gtk.MenuItem(label=self.texts["tegrastats"])
        statistics.connect("activate", self.run_tegrastats)
        menu.append(statistics)
        leave = self.gtk.MenuItem(label=self.texts["quit"])
        leave.connect("activate", lambda _: self.gtk.main_quit())
        menu.append(leave)
        menu.show_all()
        self.indicator.set_menu(menu)

    def choose(self, _item, ident, is_current):
        if self.busy or is_current:
            self.refresh()      # put the mark back where it was
            return
        self.busy = True
        try:
            process = self.gio.Subprocess.new(
                set_command(ident), self.gio.SubprocessFlags.STDERR_PIPE)
        except Exception as error:      # GLib.Error, e.g. pkexec is missing
            self.finish(str(error))
            return
        process.communicate_utf8_async(None, None, self.changed)
        self.refresh()

    def changed(self, process, result):
        try:
            _, _, errors = process.communicate_utf8_finish(result)
        except Exception as error:      # GLib.Error
            self.finish(str(error))
            return
        status = process.get_exit_status() if process.get_if_exited() else -1
        self.finish(failure_text(status, errors or "", self.texts))

    def finish(self, message):
        self.busy = False
        self.refresh()
        if message:
            self.show_error(self.texts["failed"], message)

    def show_error(self, title, message):
        dialog = self.gtk.MessageDialog(
            message_type=self.gtk.MessageType.ERROR,
            buttons=self.gtk.ButtonsType.CLOSE, text=title)
        dialog.format_secondary_text(message)
        dialog.connect("response", lambda box, _: box.destroy())
        dialog.show()


def main():
    try:
        toolkit = load_toolkit()
    except (ImportError, ValueError) as error:
        print("nvpmodel_indicator: %s" % error, file=sys.stderr)
        return 1
    indicator = PowerIndicator(toolkit, pick_texts(os.environ))
    toolkit[1].main()
    del indicator
    return 0


if __name__ == "__main__":
    sys.exit(main())
