#!/usr/bin/env python3
"""Build an unprivileged, unflashed noble ARM64 rootfs using verified Ubuntu Base.
PRoot is a convenience for packaging, not a security boundary or hardware emulator.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import datetime
import shutil
import urllib.request
import fcntl
import tarfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
import ubuntu_debs
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from labpaths import ProjectPath as Path
ROOT = Path(ROOT)
OUT=ROOT/'output/rootfs/noble-arm64'
FS=OUT/'root'
RECIPE=ROOT/'rootfs/recipe.json'
METADATA_MODE=False
COMMAND_LOG=None

def run(cmd, **kw):
    safe=['<fakeroot-ipc-key>' if str(x).startswith('FAKEROOTKEY=') else str(x) for x in cmd]
    print('+', ' '.join(safe),flush=True)
    code=None
    try:
        result=subprocess.run(cmd,check=True,**kw);code=result.returncode;return result
    except subprocess.CalledProcessError as exc:
        code=exc.returncode;exc.cmd=safe;raise
    except subprocess.TimeoutExpired as exc:
        code=124;exc.cmd=safe;raise
    finally:
        if COMMAND_LOG:
            with COMMAND_LOG.open('a') as log:log.write(json.dumps(dict(command=safe,exit_code=code))+'\n')

def guest(args, *, force_metadata_preload=True, **kw):
    tool=ROOT/'.local/toolchain/usr/bin'
    env=dict(os.environ, PROOT_NO_SECCOMP='1', LANG='C', LC_ALL='C')
    qemu=str(tool/'qemu-aarch64-static');identity=['-0'];bindings=[];guest_extra=[]
    if METADATA_MODE:
        if not os.environ.get('FAKEROOTKEY'):raise RuntimeError('Metadata build requires one persistent fakeroot session')
        # PRoot's -0 suppresses chown instead of recording it. Let the ARM64
        # fakeroot client share the native daemon, while PRoot only translates paths.
        identity=[]
        env.pop('LD_PRELOAD',None)
        # Dependency scanners deliberately clear LD_PRELOAD. Optional normal
        # inheritance keeps fakeroot active for their parent without forcing
        # the build client back into the scanner's target library closure.
        if force_metadata_preload:
            qemu+=' -E LD_PRELOAD=/lab-fakeroot/libfakeroot-sysv.so'
        qemu+=' -E LD_LIBRARY_PATH=/usr/lib/aarch64-linux-gnu'
        bindings=['-b',str(ROOT/'.local/fakeroot-arm64/usr/lib/aarch64-linux-gnu/libfakeroot')+':/lab-fakeroot']
        guest_extra=['LD_PRELOAD=/lab-fakeroot/libfakeroot-sysv.so','FAKEROOTKEY='+os.environ['FAKEROOTKEY']]
    cmd=[str(ROOT/'tools/with-env'),str(ROOT/'.local/bin/proot-5.4.1'),'--kill-on-exit',*identity,'-r',str(FS),'-q',qemu,*bindings,'-b','/dev','-b','/proc','-w','/','/usr/bin/env','-i','PATH=/usr/sbin:/usr/bin:/sbin:/bin','HOME=/root','LANG=C','LC_ALL=C','DEBIAN_FRONTEND=noninteractive',*guest_extra]+args
    return run(cmd,env=env,**kw)

def put(relative, text, mode=0o644):
    path=FS/relative
    path.parent.mkdir(parents=True,exist_ok=True)
    # Replace symlinks inside this newly-created rootfs; never follow one into host.
    if path.is_symlink(): path.unlink()
    path.write_text(text);path.chmod(mode)

def prepare(recipe):
    if FS.exists():
        raise RuntimeError('Rootfs exists; use packages or test to resume, never overwrite')
    entry=next(i for i in json.loads((ROOT/'manifests/sources.lock.json').read_text()) if i['filename']==recipe['base_archive'])
    archive=ROOT/'downloads'/entry['filename']
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=entry['sha256']:
        raise RuntimeError('Base archive hash mismatch')
    FS.mkdir(parents=True)
    if METADATA_MODE:
        with tarfile.open(archive) as tar:
            if any('acl' in key.lower() for member in tar for key in member.pax_headers):
                raise RuntimeError('Base archive contains ACLs; current fakeroot ACL preservation is not qualified')
    metadata=['--same-owner','--same-permissions','--xattrs','--xattrs-include=*'] if METADATA_MODE else ['--no-same-owner','--no-same-permissions']
    run(['tar','--extract','--gzip','--file',str(archive),'--directory',str(FS),*metadata])
    put('usr/sbin/policy-rc.d','#!/bin/sh\nexit 101\n',0o755)
    put('etc/resolv.conf',Path('/etc/resolv.conf').read_text())
    put('etc/apt/sources.list','deb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] http://ports.ubuntu.com/ubuntu-ports noble main universe restricted multiverse\ndeb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] http://ports.ubuntu.com/ubuntu-ports noble-updates main universe restricted multiverse\ndeb [signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] http://ports.ubuntu.com/ubuntu-ports noble-security main universe restricted multiverse\n')
    # Ubuntu Base may ship a deb822 source. Disable only the source in our new rootfs.
    for path in (FS/'etc/apt/sources.list.d').glob('*.sources'):
        path.rename(path.with_suffix('.sources.disabled'))
    put('etc/apt/apt.conf.d/99lab-rootfs','APT::Sandbox::User "root";\nAcquire::Retries "2";\n')
    (OUT/'recipe.sha256').write_text(hashlib.sha256(RECIPE.read_bytes()).hexdigest()+'\n')
    guest(['/bin/sh','-c','uname -m; dpkg --print-architecture; cat /etc/os-release'])

def packages(recipe):
    expected=hashlib.sha256(RECIPE.read_bytes()).hexdigest()
    if (OUT/'recipe.sha256').read_text().strip()!=expected:
        raise RuntimeError('Recipe changed; preserve this tree and create a new build before continuing')
    (OUT/'packages-complete').unlink(missing_ok=True)
    lock=ROOT/'manifests/rootfs-packages.lock.json'
    if lock.exists():
        locked=json.loads(lock.read_text())
        if locked['recipe_sha256']!=expected:raise RuntimeError('Locked recipe mismatch')
        archives=[]
        for item in locked['debs']:
            source=ROOT/'cache/rootfs-debs'/item['filename']
            source.parent.mkdir(parents=True,exist_ok=True)
            if not source.exists():
                ubuntu_debs.fetch(item['url'],source,item['sha256'])
            if sha(source)!=item['sha256']:raise RuntimeError('Locked rootfs deb checksum mismatch')
            dest=FS/'var/cache/apt/archives'/source.name
            if source.resolve()!=dest.resolve():shutil.copy2(source,dest)
            archives.append('/var/cache/apt/archives/'+source.name)
        guest(['apt-get','install','-y','--no-download','--no-remove','--no-install-recommends']+archives)
    else:
        guest(['apt-get','update'])
        guest(['apt-get','install','-y','--no-install-recommends']+recipe['packages'])
    put('etc/hostname','jetpack-lab\n')
    put('etc/hosts','127.0.0.1 localhost\n127.0.1.1 jetpack-lab\n::1 localhost ip6-localhost ip6-loopback\n')
    put('etc/netplan/10-lab-ethernet.yaml','network:\n  version: 2\n  renderer: networkd\n  ethernets:\n    wired:\n      match:\n        name: "en*"\n      dhcp4: true\n      optional: true\n    legacy:\n      match:\n        name: "eth*"\n      dhcp4: true\n      optional: true\n',0o600)
    put('etc/ssh/sshd_config.d/10-lab.conf','PermitRootLogin no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\nPubkeyAuthentication yes\n')
    put('etc/systemd/system/jetpack-ssh-host-keys.service','[Unit]\nDescription=Generate unique SSH host keys on first boot\nBefore=ssh.service\n[Service]\nType=oneshot\nExecStart=/usr/bin/ssh-keygen -A\n[Install]\nWantedBy=multi-user.target\n')
    wants=FS/'etc/systemd/system/multi-user.target.wants';wants.mkdir(parents=True,exist_ok=True)
    link=wants/'jetpack-ssh-host-keys.service'
    if not link.exists(): link.symlink_to('../jetpack-ssh-host-keys.service')
    # Remove only keys generated inside this packaging rootfs. Never bake shared identities.
    for key in (FS/'etc/ssh').glob('ssh_host_*'): key.unlink()
    put('etc/systemd/system/ssh.service.d/10-lab-host-keys.conf','[Unit]\nRequires=jetpack-ssh-host-keys.service\nAfter=jetpack-ssh-host-keys.service\n')
    put('etc/machine-id','')
    if (FS/'var/lib/dbus/machine-id').exists(): (FS/'var/lib/dbus/machine-id').unlink()
    manifest=guest(['dpkg-query','-W','-f=${Package}\t${Version}\t${Architecture}\n'],capture_output=True,text=True).stdout
    (OUT/'packages.tsv').write_text(manifest)
    (OUT/'packages-complete').write_text(datetime.datetime.now(datetime.timezone.utc).isoformat()+'\n')
    print('Rootfs configured; no login account/key provisioned; no bootloader/kernel included.')

def sha(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()

def freeze():
    if not (OUT/'packages-complete').is_file():raise RuntimeError('Finish package configuration first')
    lock=ROOT/'manifests/rootfs-packages.lock.json'
    if lock.exists():raise RuntimeError('Lock exists; preserve it instead of silently re-resolving')
    cached=sorted((FS/'var/cache/apt/archives').glob('*.deb'))
    selectors=[];identities={}
    for deb in cached:
        values=run(['dpkg-deb','-f',str(deb),'Package','Version','Architecture'],capture_output=True,text=True).stdout
        fields=dict(line.split(': ',1) for line in values.splitlines())
        identities[deb.name]=fields;selectors.append(fields['Package']+'='+fields['Version'])
    meta=guest(['apt-cache','show']+selectors,capture_output=True,text=True).stdout
    entries={}
    for para in meta.split('\n\n'):
        fields=dict(line.split(': ',1) for line in para.splitlines() if ': ' in line and not line.startswith(' '))
        if 'SHA256' in fields:entries[fields['SHA256']]=fields
    items=[];cache=ROOT/'cache/rootfs-debs';cache.mkdir(parents=True,exist_ok=True)
    for deb in cached:
        digest=sha(deb);fields=entries.get(digest)
        if not fields or 'Filename' not in fields:raise RuntimeError('No signed APT index checksum for '+deb.name)
        dst=cache/deb.name
        if not dst.exists():shutil.copy2(deb,dst)
        items.append(dict(filename=deb.name,sha256=digest,size=deb.stat().st_size,url='https://ports.ubuntu.com/ubuntu-ports/'+fields['Filename'],package=identities[deb.name]['Package'],version=identities[deb.name]['Version']))
    installed=(OUT/'packages.tsv').read_text()
    report=dict(base_archive=json.loads(RECIPE.read_text())['base_archive'],recipe_sha256=sha(RECIPE),installed_packages=installed.splitlines(),debs=items,scope='Base archive plus exact cached package files; rootless filesystem ownership is not deployment-qualified')
    lock.write_text(json.dumps(report,indent=2)+'\n')
    print('LOCKED',len(items),'debs;',len(installed.splitlines()),'installed packages')

def test(report_dir=None):
    checks=[
      ['dpkg','--audit'],
      ['/bin/sh','-ec','test "$(dpkg --print-architecture)" = arm64; . /etc/os-release; test "$VERSION_ID" = 24.04'],
      ['python3','-c','assert sum(range(101)) == 5050; print("PYTHON_QEMU_PASS")'],
      ['/bin/sh','-ec','d=$(mktemp -d /tmp/jetpack-rootfs-test.XXXXXXXXXX); trap \'rm -rf "$d"\' EXIT; printf \'#include <stdio.h>\\nint main(void){puts("ARM64_GCC_PASS");return 0;}\\n\' > "$d/test.c"; cc -Wall -Wextra -Werror "$d/test.c" -o "$d/test"; "$d/test"'],
      ['netplan','generate'],
      ['/bin/sh','-ec','d=$(mktemp -d /tmp/jetpack-sshd-test.XXXXXXXXXX); trap \'rm -rf "$d"\' EXIT; mkdir -p /run/sshd; ssh-keygen -q -t ed25519 -N "" -f "$d/key"; /usr/sbin/sshd -t -h "$d/key"; /usr/sbin/sshd -T -h "$d/key" | sed -n \'/permitrootlogin/p;/passwordauthentication/p;/pubkeyauthentication/p\'']]
    report=dict(evidence_class='QEMU_USERSPACE',commands=[],status='PASS',nano_boot='NOT_RUN')
    out=report_dir or ROOT/('artifacts/rootfs-validation'+('-replay' if OUT.name.endswith('-replay') else ''));out.mkdir(parents=True,exist_ok=True)
    for index,cmd in enumerate(checks):
        try:
            r=guest(cmd,capture_output=True,text=True,timeout=180);code=r.returncode;stdout=r.stdout;stderr=r.stderr
        except subprocess.CalledProcessError as e:code=e.returncode;stdout=e.stdout or '';stderr=e.stderr or ''
        (out/('%02d.stdout.log'%index)).write_text(stdout);(out/('%02d.stderr.log'%index)).write_text(stderr)
        okay=code==0 and (index!=0 or not stdout.strip())
        report['commands'].append(dict(command=cmd,exit_code=code,status='PASS' if okay else 'FAIL'))
        if not okay:report['status']='FAIL'
    report['no_shared_host_keys']=not list((FS/'etc/ssh').glob('ssh_host_*'))
    report['empty_machine_id']=(FS/'etc/machine-id').read_text()==''
    if not report['no_shared_host_keys'] or not report['empty_machine_id']:report['status']='FAIL'
    (out/'result.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
    if report['status']!='PASS':raise RuntimeError('Rootfs tests failed; see artifacts/rootfs-validation')

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['prepare','packages','freeze','test']);p.add_argument('--variant',choices=['main','replay'],default='main');a=p.parse_args()
    if a.variant=='replay':
        OUT=ROOT/'output/rootfs/noble-arm64-replay';FS=OUT/'root'
    OUT.mkdir(parents=True,exist_ok=True)
    with (OUT/'.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        recipe=json.loads(RECIPE.read_text())
        if a.action=='prepare':prepare(recipe)
        elif a.action=='packages':packages(recipe)
        elif a.action=='freeze':freeze()
        else:test()
