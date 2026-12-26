#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Write the power-mode configuration (/etc/nvpmodel/nvpmodel_t210_jetson-nano-jnr.conf) of the desktop kit.

  nvpmodel_conf.py OUT.conf

Where each value comes from:

  GUIDE   NVIDIA Jetson Linux Developer Guide R32.7.6, "Clock Frequency and Power Management" for Jetson Nano:
          the table of the MAXN (10 W) and 5W modes, and the parameter names and units of its custom-mode example
  KERNEL  the Linux sources in third_party/sources (scripts/prepare-sources.py): the CPU and memory rates must be
          in the kernel's operating-point tables
  DTS     the thermal-fan-est node of the Jetson Nano device tree in NVIDIA's public R32.7.6 kernel sources,
          hardware/nvidia/platform/t210/porg/kernel-dts/porg-platforms/tegra210-porg-thermal-fan-est.dtsi
  PROJECT our own choice, named where it is made

NVIDIA's nvpmodel configuration files are not read.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINUX = ROOT / 'third_party/sources/upstream/linux-7.2.8'
GUIDE = ('https://docs.nvidia.com/jetson/archives/l4t-archived/l4t-3276/'
         'Tegra%20Linux%20Driver%20Package%20Development%20Guide/power_management_nano.html')
CORES = 4
MODES = {                 # GUIDE: mode 0 (MAXN) is the default, and nvpmodel takes it when no mode was saved;
                          # online CPUs; maximum CPU, GPU and memory rate in MHz
    0: {'name': 'MAXN', 'cpus': 4, 'cpu': 1479, 'gpu': 921.6, 'emc': 1600},
    1: {'name': '5W', 'cpus': 2, 'cpu': 918, 'gpu': 640, 'emc': 1600},
}
# PROJECT: MAXN sets no cap of its own but takes the highest rate the kernel offers (-1, a rule of this
# project's nvpmodel). The guide's MAXN figures above are the highest rates of L4T's own 4.9 kernel.
HIGHEST = -1
# Temperatures in thousandths of a degree Celsius at which the fan goes to its next speed.
# DTS: quiet is the stock curve of the Nano (active_trip_temps; GUIDE: "Fan ON 51 C").
# PROJECT: the Nano has no documented cool profile. Ours starts each speed 15 degrees earlier. In the guide's tables
# for Jetson Xavier NX the cool profile starts 11 to 15 degrees earlier than quiet.
QUIET = (51000, 61000, 71000, 82000)
FANS = {'quiet': QUIET, 'cool': tuple(t - 15000 for t in QUIET)}


def cpu_rates():
    """CPU rates in kHz of the Tegra210 table in the kernel's DFLL driver."""
    text = (LINUX / 'drivers/clk/tegra/clk-tegra124-dfll-fcpu.c').read_text()
    table = re.search(r'#define TEGRA210_CPU_CVB_TABLE \\\n(.*?)\n\t\}\n', text, re.S).group(1)
    return {int(hz) // 1000 for hz in re.findall(r'\{\s*(\d+)UL,', table) if int(hz)}


def emc_rates():
    """Memory rates in Hz of the kernel's Tegra210 operating points."""
    text = (LINUX / 'arch/arm64/boot/dts/nvidia/tegra210-peripherals-opp.dtsi').read_text()
    return {int(hz) for hz in re.findall(r'opp-hz = /bits/ 64 <(\d+)>', text)}


def mode_lines(mode_id):
    m = MODES[mode_id]
    capped = mode_id != 0
    cpu = m['cpu'] * 1000 if capped else HIGHEST
    gpu = round(m['gpu'] * 1000000) if capped else HIGHEST
    emc = m['emc'] * 1000000 if capped else HIGHEST
    if capped and cpu not in cpu_rates():
        raise SystemExit('%s: the kernel has no CPU rate of %d kHz' % (m['name'], cpu))
    if m['emc'] * 1000000 not in emc_rates():
        raise SystemExit('%s: the kernel has no memory rate of %d MHz' % (m['name'], m['emc']))
    out = ['< POWER_MODEL ID=%d NAME=%s >' % (mode_id, m['name'])]
    out += ['CPU_ONLINE CORE_%d %d' % (n, n < m['cpus']) for n in range(CORES)]
    # GUIDE: the GPU is held on while its limits change, then goes back to automatic power control
    out += ['GPU_POWER_CONTROL_ENABLE GPU_PWR_CNTL_EN on',
            'CPU_A57 MIN_FREQ 0', 'CPU_A57 MAX_FREQ %d' % cpu,
            'GPU MIN_FREQ 0', 'GPU MAX_FREQ %d' % gpu,
            'GPU_POWER_CONTROL_DISABLE GPU_PWR_CNTL_DIS auto',
            'EMC MAX_FREQ %d' % emc]
    return out


def render():
    out = ['# SPDX-License-Identifier: MIT',
           '# Nano Reborn: Jetson Nano power modes for Linux 7.2.8. Written by scripts/nvpmodel_conf.py.',
           '# Mode limits: ' + GUIDE,
           '# CPU rates are in kHz, GPU and memory rates in Hz. MIN_FREQ 0 = no lower limit; MAX_FREQ -1 = the highest rate',
           '# the kernel offers (a rule of this project). nvpmodel lowers a maximum, and raises a minimum, to the next rate',
           '# that the kernel offers. A mode that sets EMC MAX_FREQ also puts the lowest memory rate back to the lowest one.',
           '',
           '# Mode and fan profile until you choose others with nvpmodel -m and nvpmodel -d.',
           '< PM_CONFIG DEFAULT=0 >', '< FAN_CONFIG DEFAULT=quiet >',
           '',
           '# Fan profiles (a rule of this project): the temperature, in 1/1000 degree Celsius, at which each fan speed',
           '# starts. quiet is the curve of the stock Nano device tree; cool starts each speed 15 degrees earlier.']
    for name, levels in FANS.items():
        out += ['< FAN_PROFILE NAME=%s >' % name] + ['FAN_LEVEL %d %d' % row for row in enumerate(levels, 1)]
    for mode_id in MODES:
        out += [''] + mode_lines(mode_id)
    return '\n'.join(out) + '\n'


def main(argv):
    if len(argv) != 1 or argv[0].startswith('-'):
        print(__doc__)
        return 2
    out = Path(argv[0])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render())
    print(out)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
