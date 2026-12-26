"""List the tools of the build host. Required and optional checks are kept separate."""
import os
from pathlib import Path
import platform
import shutil
import sys


def doctor(root, record):
    required=[['uname','-a'],['cat','/etc/os-release'],['id','-un'],['free','-h'],['df','-h',str(root)],['git','--version'],['ssh','-V'],['cc','--version']]
    optional=[['lscpu'],['cmake','--version'],['ninja','--version'],['ip','-brief','address'],['lsusb'],['docker','--version'],['qemu-aarch64-static','--version'],['qemu-system-aarch64','--version'],['aarch64-linux-gnu-gcc','--version'],['dtc','--version'],['bison','--version'],['flex','--version'],['cpio','--version'],['/usr/lib/wsl/lib/nvidia-smi','--query-gpu=name,driver_version,memory.total','--format=csv,noheader']]
    checks=[]
    for importance,cmds in [('required',required),('optional',optional)]:
        for cmd in cmds:
            r=record(cmd)
            checks.append(dict(tool=cmd[0],importance=importance,exit_code=r['exit_code'],status='PASS' if r['exit_code']==0 else ('BLOCKED' if r['exit_code']==127 else 'FAIL')))
    result=dict(checks=checks,environment=dict(WSL_DISTRO_NAME=os.getenv('WSL_DISTRO_NAME'),python=sys.version,cwd=os.getcwd(),project_root=str(root),machine=platform.machine()),uart_candidates=[str(x) for pattern in ('ttyUSB*','ttyACM*','serial/by-id/*') for x in Path('/dev').glob(pattern)])
    result['binfmt_entries']=[p.name for p in Path('/proc/sys/fs/binfmt_misc').glob('*') if p.name not in ('register','status')]
    result['status']='PASS' if all(c['status']=='PASS' for c in checks if c['importance']=='required') else 'FAIL'
    result['notes']='PASS means that the required host tools are there. Failed optional checks are listed too. Nothing runs on a GPU or on a Nano.'
    return result
