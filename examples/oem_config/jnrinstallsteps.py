# SPDX-License-Identifier: GPL-2.0-or-later
#
# Nano Reborn: the text first-boot setup (oem-config 24.04.5, debconf frontend) without ubiquity's
# installer-only post-install steps. Written for Nano Reborn (GPL-2+, as the ubiquity code it adjusts).
#
# Why (seen in a test of the headless text route over ttyGS0):
# after the last page, ubiquity always runs /usr/share/ubiquity/plugininstall.py; in OEM mode its target is the
# running system ("/"), so these Install methods acted on the live card:
#   configure_python   - py_compile of every python3.x-minimal file list (usage errors, nothing to compile here);
#   configure_hardware - hw-detect, register-module.post-base-installer-oem, deleted /etc/papersize and its ucf
#                        registration (ucf --purge) and blanked debconf libpaper/defaultpaper, deleted the snakeoil
#                        cert/key, diverted /usr/sbin/update-initramfs to /bin/true around three dpkg-reconfigure calls
#                        that cannot succeed while oem-config holds the debconf database ("config.dat is locked"), then
#                        ran `update-initramfs -c -k $(uname -r)` (38 s) and created /boot/initrd.img-<release> plus a
#                        /boot/initrd.img link that extlinux never uses (it boots /boot/nano-reborn/initrd-xusb-fw.img);
#   configure_zsys     - zsys-setup finalize ("zfsutils-linux is required").
# No debconf key or oem-config setting skips them (update_initramfs=no only applies to `update-initramfs -u`).
#
# How: ubiquity imports every /usr/lib/ubiquity/plugins/*.py from Install.__init__ (plugin_manager.load_plugins) inside
# the plugininstall.py process, before Install.run(). This module has no NAME, so it is no page and no install plugin;
# on import it replaces exactly those three methods of __main__.Install with logged no-ops, and only when
#   * UBIQUITY_OEM_USER_CONFIG is set (oem-config), and
#   * __main__ is /usr/share/ubiquity/plugininstall.py with the sha256 analysed here (ubiquity 24.04.5), and
#   * the class has all three methods.
# Otherwise, or on any error, nothing is changed and ubiquity runs its own steps unchanged (a failed import is only
# printed by load_plugins). In the frontend process (the same plugin directory is imported there) __main__ is not
# plugininstall.py, so nothing happens. configure_network, configure_locale and the plugins' own install steps
# (usersetup, timezone, console-setup, jnrlicense) still run. No dpkg-owned file and no diversion is involved.
# Each decision is written to syslog and stderr as one JNR_OEM_INSTALL_STEPS line; ubiquity runs plugininstall.py under
# log-output (filteredcommand), so both reach the journal.
import hashlib
import os
import sys

PLUGININSTALL = '/usr/share/ubiquity/plugininstall.py'
PLUGININSTALL_SHA256 = '1375196a6fae97d6bf1092c4e50aa6feeae73de132c26883f106cec186c433c5'   # ubiquity 24.04.5
SKIP = ('configure_python', 'configure_hardware', 'configure_zsys')
MARK = 'JNR_OEM_INSTALL_STEPS'


def _log(msg):
    line = '%s %s' % (MARK, msg)
    try:
        import syslog
        syslog.syslog(line)
    except Exception:
        pass
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass


def _skipped(name):
    def step(self, *args, **kwargs):
        _log('skipped=%s' % name)
    step.__name__ = name
    return step


def apply(main=None, environ=None, path=PLUGININSTALL, want_sha256=PLUGININSTALL_SHA256):
    """Patch main.Install (main defaults to __main__); returns the decision (applied, or why nothing changed)."""
    environ = os.environ if environ is None else environ
    main = sys.modules.get('__main__') if main is None else main
    if 'UBIQUITY_OEM_USER_CONFIG' not in environ:
        return 'not-oem'
    f = getattr(main, '__file__', None)
    if not f or os.path.realpath(f) != os.path.realpath(path):
        return 'not-plugininstall'
    cls = getattr(main, 'Install', None)
    if not isinstance(cls, type) or not all(callable(getattr(cls, n, None)) for n in SKIP):
        _log('unchanged reason=install-methods')
        return 'unchanged:install-methods'
    if getattr(cls, '_jnr_install_steps_skipped', False):
        return 'already'
    with open(path, 'rb') as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    if sha != want_sha256:
        _log('unchanged reason=plugininstall-sha256 sha256=%s' % sha)
        return 'unchanged:plugininstall-sha256'
    for n in SKIP:
        setattr(cls, n, _skipped(n))
    cls._jnr_install_steps_skipped = True
    _log('applied skip=%s' % ','.join(SKIP))
    return 'applied'


try:
    STATE = apply()
except Exception as e:   # never break the setup: ubiquity's own steps then run unchanged
    STATE = 'error:%s' % type(e).__name__
    _log('unchanged reason=%s' % STATE)
