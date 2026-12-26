# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""The ext4 file system and the GPT disk image, the same bytes for the same root."""
import os
import subprocess

from .common import BuildError
from .guest import build_shim

BLOCK = 4096
FIRST_SECTOR = 2048
LABEL = 'JNR-ROOT'
# what the boot loader of the board can read: no 64bit, no metadata checksums, no orphan file
FEATURES = ('none,has_journal,ext_attr,resize_inode,dir_index,filetype,extent,flex_bg,sparse_super,large_file,huge_file,'
            'uninit_bg,dir_nlink,extra_isize')

# instead of /etc/mke2fs.conf of the build machine
CONFIG = '[defaults]\n\tblocksize = 4096\n\tinode_size = 256\n\tinode_ratio = 16384\n[fs_types]\n\text4 = {\n\t\tinode_size = 256\n\t}\n'


def mke2fs_command(image, root, settings):
    return ['mke2fs', '-q', '-t', 'ext4', '-O', FEATURES, '-b', str(BLOCK), '-I', '256', '-L', LABEL, '-U', settings['fs_uuid'],
            '-E', 'hash_seed=%s,lazy_itable_init=0,lazy_journal_init=0,root_owner=0:0' % settings['fs_uuid'],
            '-d', str(root), str(image), str(settings['fs_blocks'])]


def make_ext4(image, root, settings, epoch, work):
    shim = build_shim(work / 'owner-host.so', for_mke2fs=True)
    image.unlink(missing_ok=True)
    (work / 'mke2fs.conf').write_text(CONFIG)
    env = dict(os.environ, E2FSPROGS_FAKE_TIME=str(epoch), LD_PRELOAD=str(shim), MKE2FS_CONFIG=str(work / 'mke2fs.conf'), TZ='UTC')
    # in a user namespace: files that only root may read can be read there
    r = subprocess.run(['unshare', '--user', '--map-root-user'] + mke2fs_command(image, root, settings), env=env,
                       capture_output=True, text=True)
    if r.returncode or 'warning' in r.stderr.lower():
        raise BuildError('mke2fs: %s' % (r.stdout + r.stderr)[-2000:])
    env = dict(os.environ, E2FSPROGS_FAKE_TIME=str(epoch))
    r = subprocess.run(['e2fsck', '-fn', str(image)], env=env, capture_output=True, text=True)
    if r.returncode:
        raise BuildError('e2fsck: %s' % (r.stdout + r.stderr)[-2000:])
    return r.stdout.strip().splitlines()[-1]


def disk_sectors(fs_blocks):
    """Sectors of the disk: 1 MiB before the partition, room for the second GPT, a whole number of MiB."""
    end = FIRST_SECTOR + fs_blocks * (BLOCK // 512) + 34
    return (end + 2047) // 2048 * 2048


def make_disk(disk, image, settings):
    sectors = settings['fs_blocks'] * (BLOCK // 512)
    disk.unlink(missing_ok=True)
    with open(disk, 'wb') as f:
        f.truncate(disk_sectors(settings['fs_blocks']) * 512)
    subprocess.run(['sgdisk', '-o', '-U', settings['disk_guid'], '-n', '1:%d:+%d' % (FIRST_SECTOR, sectors), '-t', '1:8300',
                    '-c', '1:' + LABEL, '-u', '1:' + settings['partuuid'], str(disk)], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(['dd', 'if=%s' % image, 'of=%s' % disk, 'bs=4M', 'oflag=seek_bytes', 'seek=%d' % (FIRST_SECTOR * 512),
                    'conv=notrunc,sparse', 'status=none'], check=True)
    r = subprocess.run(['sgdisk', '-v', str(disk)], capture_output=True, text=True)          # it ends with 0 also for a bad table
    if r.returncode or 'No problems found' not in r.stdout or 'Warning' in r.stdout + r.stderr:
        raise BuildError('sgdisk -v: %s' % (r.stdout + r.stderr)[-2000:])
