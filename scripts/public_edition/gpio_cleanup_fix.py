# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Change to gpio.py of Jetson.GPIO 2.1.13: cleanup() gives output channels back as inputs.

Linux keeps the direction of a released GPIO line, and the Tegra driver keeps the output enable of the pin. Without the
change the next program that takes the line as it is drives the last level again. RPi.GPIO, whose interface Jetson.GPIO
follows, documents cleanup() as returning the used channels to inputs. setup() and channels used as inputs are unchanged.

The input and the result have a fixed SHA-256, and every edit must match exactly once.
"""
import hashlib

GPIO_IN = '3ef857e07989edac5c246be4cc68d926ba954384368aec17a3a04a2c35895140'
GPIO_OUT = 'ae150c68d7c9ba9187a1045365646efde395eb88fb23fdd109123c616414f0b5'

HELPER = '''

# Nano Reborn: cleanup() gives a channel that this process set up as an output back as an
# input before its line is released.  Linux keeps the direction of a released line, and the Tegra GPIO driver keeps the
# pin's output enable, so without this the next as-is user of the line (sysfs export, uapi v2 as-is request) drives the
# last level again.  RPi.GPIO documents cleanup() as returning the used channels to inputs.
_JNR_GPIOHANDLE_SET_CONFIG_IOCTL = 0xC054B40A   # _IOWR(0xB4, 0x0a, struct gpiohandle_config), uapi v1, Linux >= 5.5


def _jnr_line_to_input(ch_info):
    import ctypes
    import fcntl

    class _HandleConfig(ctypes.Structure):
        _fields_ = [('flags', ctypes.c_uint32), ('default_values', ctypes.c_uint8 * 64),
                    ('padding', ctypes.c_uint32 * 4)]

    cfg = _HandleConfig()
    cfg.flags = gpio_cdev.GPIOHANDLE_REQUEST_INPUT
    try:
        fcntl.ioctl(ch_info.line_handle, _JNR_GPIOHANDLE_SET_CONFIG_IOCTL, cfg)
        return
    except OSError:
        pass
    # no SET_CONFIG: release the output, then one input request on a fresh chip fd, released at once
    gpio_cdev.close_line(ch_info.line_handle)
    ch_info.line_handle = None
    try:
        fd = gpio_cdev.chip_open_by_label(ch_info.gpio_chip)
    except Exception as e:  # noqa: BLE001
        warnings.warn("cleanup(): could not reopen %s to set channel %s as input: %s" % (ch_info.gpio_chip, ch_info.channel, e),
                      RuntimeWarning)
        return
    try:
        req = gpio_cdev.request_handle(ch_info.line_offset, gpio_cdev.GPIOHANDLE_REQUEST_INPUT, None, 'Jetson-gpio-cleanup')
        fcntl.ioctl(fd, gpio_cdev.GPIO_GET_LINEHANDLE_IOCTL, req)
        os.close(req.fd)
    except OSError as e:
        warnings.warn("cleanup(): channel %s could not be set as input: %s" % (ch_info.channel, e), RuntimeWarning)
    finally:
        gpio_cdev.close_chip(fd)


# Clean up all resources taken by a channel,
# including pwm, chip and lines
def _cleanup_one(ch_info, restore_input=False):
    #clean up pwm config
    app_cfg = _channel_configuration[ch_info.channel]
    if app_cfg == HARD_PWM:
        _disable_pwm(ch_info)
        _unexport_pwm(ch_info)
    else:
        event.event_cleanup(ch_info.gpio_chip, ch_info.channel)
    del _channel_configuration[ch_info.channel]

    # Nano Reborn: an output goes back to an input on its own handle before the release (cleanup() only)
    if restore_input and app_cfg == OUT and ch_info.line_handle:
        _jnr_line_to_input(ch_info)
'''

# (old text, new text): each old text must occur exactly once in the locked input
EDITS = [
    ('''
# Clean up all resources taken by a channel,
# including pwm, chip and lines
def _cleanup_one(ch_info):
    #clean up pwm config
    app_cfg = _channel_configuration[ch_info.channel]
    if app_cfg == HARD_PWM:
        _disable_pwm(ch_info)
        _unexport_pwm(ch_info)
    else:
        event.event_cleanup(ch_info.gpio_chip, ch_info.channel)
    del _channel_configuration[ch_info.channel]
''', HELPER),
    ('''        ch_info = _channel_to_info(channel)

        _cleanup_one(ch_info)
''', '''        ch_info = _channel_to_info(channel)

        _cleanup_one(ch_info, restore_input=True)
'''),
    ('''    for ch_info in ch_infos:
        if ch_info.channel in _channel_configuration:
            _cleanup_one(ch_info)


''', '''    for ch_info in ch_infos:
        if ch_info.channel in _channel_configuration:
            _cleanup_one(ch_info, restore_input=True)


'''),
]


class FixError(ValueError):
    pass


def patch_gpio(data):
    if hashlib.sha256(data).hexdigest() != GPIO_IN:
        raise FixError('gpio.py is not the file of Jetson.GPIO 2.1.13')
    text = data.decode()
    for n, (old, new) in enumerate(EDITS, 1):
        if text.count(old) != 1:
            raise FixError('edit %d of gpio.py matches %d times' % (n, text.count(old)))
        text = text.replace(old, new)
    out = text.encode()
    if hashlib.sha256(out).hexdigest() != GPIO_OUT:
        raise FixError('the changed gpio.py is not the expected one')
    return out
