#!/usr/bin/env python3
"""Download the Ubuntu 24.04 arm64 packages of one layer and unpack them into .local/runtime-layers.

manifests/runtime-LAYER.lock.json names the packages. If it does not exist, it is written from the signed package indexes of
the base root filesystem. Nothing is installed.
"""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
ROOT=Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "scripts"))
import ubuntu_debs
from labpaths import ProjectPath as Path
ROOT = Path(ROOT)
LAYERS={'glvnd':['libglvnd0','libegl1','libgles2'],
        'x11':['libx11-6','libxcb1','libxau6','libxdmcp6','libxext6','libbsd0','libmd0'],
        'drm':['libdrm2'],
        'wayland':['libwayland-client0','libwayland-server0','libffi8'],
        'gst-core':['libgstreamer1.0-0','libdw1t64','libelf1t64','libunwind8','libcap2','liblzma5','libzstd1','zlib1g','libbz2-1.0'],
        'gst-media':['libgstreamer-plugins-base1.0-0','libgstreamer-plugins-bad1.0-0','gstreamer1.0-plugins-base','gstreamer1.0-plugins-bad','liborc-0.4-0t64'],
        'v4l':['libv4l-0t64','libv4lconvert0t64','libjpeg-turbo8'],
        'media-platform':['libmount1','libblkid1','libselinux1','libuuid1'],
        'media-ipc':['libdbus-1-3','libsystemd0','libexpat1','libgcrypt20','libgpg-error0','liblz4-1'],
        'media-window':['libxcomposite1','libxcursor1','libxdamage1','libxfixes3','libxi6','libxinerama1','libxrandr2','libxrender1','libwayland-cursor0','libwayland-egl1','libxcb-render0','libxcb-shm0','libxkbcommon0'],
        'media-font':['libcairo2','libcairo-gobject2','libdatrie1','libepoxy0','libfontconfig1','libfreetype6','libgraphite2-3','libharfbuzz0b','libpango-1.0-0','libpangocairo-1.0-0','libpangoft2-1.0-0','libpixman-1-0','libpng16-16t64','libthai0','libbrotli1','libfribidi0'],
        'media-gtk':['libgtk-3-0t64','libgdk-pixbuf-2.0-0','libatk1.0-0t64','libatk-bridge2.0-0t64','libatspi2.0-0t64'],
        'gst-dev':['libglib2.0-dev','libgstreamer1.0-dev','libgstreamer-plugins-base1.0-dev','libv4l-dev','libegl-dev','libgles-dev','libgl-dev','liborc-0.4-dev']}


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('layer',choices=LAYERS);args=p.parse_args()
    lock=ROOT/('manifests/runtime-'+args.layer+'.lock.json')
    out=ROOT/('artifacts/runtime-'+args.layer+'-fetch');out.mkdir(parents=True,exist_ok=True)
    if lock.exists():manifest=json.loads(lock.read_text())
    else:
        spec=importlib.util.spec_from_file_location('rootfs_tool',ROOT/'scripts/rootfs-tool.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        items=[]
        for package in LAYERS[args.layer]:
            result=module.guest(['apt-cache','policy',package],capture_output=True,text=True,timeout=30)
            (out/(package+'.policy.txt')).write_text(result.stdout)
            candidate=next(line.split(':',1)[1].strip() for line in result.stdout.splitlines() if 'Candidate:' in line)
            if candidate=='(none)':raise RuntimeError('No candidate for '+package)
            result=module.guest(['apt-cache','show',package+'='+candidate],capture_output=True,text=True,timeout=30)
            (out/(package+'.metadata.txt')).write_text(result.stdout)
            fields=dict(line.split(': ',1) for line in result.stdout.split('\n\n')[0].splitlines() if ': ' in line and not line.startswith(' '))
            if fields['Architecture']!='arm64' or fields['Package']!=package or fields['Version']!=candidate:raise RuntimeError('APT identity mismatch')
            items.append(dict(package=package,version=candidate,architecture='arm64',url='https://ports.ubuntu.com/ubuntu-ports/'+fields['Filename'],filename=Path(fields['Filename']).name,bytes=int(fields['Size']),sha256=fields['SHA256']))
        manifest=dict(layer=args.layer,provenance="Versions, sizes and SHA-256 from Ubuntu's signed arm64 package indexes. The packages are unpacked, not installed.",packages=items)
        lock.write_text(json.dumps(manifest,indent=2)+'\n')
    for item in manifest['packages']:
        archive=ROOT/'cache/runtime-debs'/item['filename'];archive.parent.mkdir(parents=True,exist_ok=True)
        if not archive.exists():
            ubuntu_debs.fetch(item['url'],archive,item['sha256'])
        if archive.stat().st_size!=item['bytes'] or hashlib.sha256(archive.read_bytes()).hexdigest()!=item['sha256']:raise RuntimeError('Archive checksum mismatch')
        dest=ROOT/'.local/runtime-layers'/args.layer/item['package']
        if not dest.exists():
            part=dest.with_name(dest.name+'.partial')
            subprocess.run(['rm','-rf',str(part)],check=True);part.mkdir(parents=True)
            subprocess.run(['dpkg-deb','-x',str(archive),str(part)],check=True);part.rename(dest)
    print(json.dumps(dict(status='PASS_HOST_ONLY',manifest=str(lock),packages=[x['package']+'='+x['version'] for x in manifest['packages']])))


if __name__=='__main__':main()
