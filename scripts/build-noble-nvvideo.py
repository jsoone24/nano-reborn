#!/usr/bin/env python3
"""Build NVIDIA's published GStreamer codec plugin (gst-nvvideo4linux2) against pinned Ubuntu 24.04 headers.

RUNTIME_REPORT is the result file of an earlier test of the runtime files on a Jetson Nano, BSP_ROOTFS a folder below
output/rootfs. The result goes into a new folder below artifacts/.
"""
import argparse
import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sys
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from labpaths import ProjectPath as Path
ROOT = Path(ROOT)
from labprocess import run


def sha(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('runtime_report',type=Path)
    parser.add_argument('bsp_rootfs',type=Path)
    parser.add_argument('--patch',type=Path,action='append',default=[])
    args=parser.parse_args()
    out=ROOT/'artifacts'/('noble-nvvideo-build-'+datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')+'-'+uuid.uuid4().hex[:6]);out.mkdir()
    report=dict(status='NOT_RUN',evidence_class='HOST_CROSS_BUILD',nano_execution='NOT_RUN',commands=[],patches=[])
    def record(argv):
        result=run(argv,timeout=120,max_output=4000000);number=len(report['commands'])
        for key in ('stdout','stderr'):(out/f'{number:02d}.{key}.log').write_text(result.pop(key))
        result['log_prefix']=f'{number:02d}';report['commands'].append(result)
        if result['exit_code']:raise RuntimeError('Command failed: log '+result['log_prefix'])
    try:
        evidence=args.runtime_report.resolve(strict=True);bsp=args.bsp_rootfs.resolve(strict=True)
        if not evidence.is_relative_to(ROOT/'artifacts') or bsp.parent!=ROOT/'output/rootfs':raise RuntimeError('RUNTIME_REPORT must be below artifacts and BSP_ROOTFS directly below output/rootfs')
        physical=json.loads(evidence.read_text());build=json.loads((bsp/'build-result.json').read_text())
        if physical['status']!='PASS_REAL_HW' or not physical.get('media_gtk_closure') or physical['log_retrieval_exit']!=0 or build['status']!='PASS_HOST_ONLY':raise RuntimeError('RUNTIME_REPORT or BSP_ROOTFS has no passed result')
        runtime=evidence.parent/'stage/runtime';vendor=bsp/'root/usr/lib/aarch64-linux-gnu/tegra'
        for item in physical['files']:
            if sha(evidence.parent/'stage'/item['path'])!=item['sha256']:raise RuntimeError('Measured runtime content changed')
        source_lock=ROOT/'manifests/nvidia-media-source.lock.json';sources=json.loads(source_lock.read_text())
        source=next(x for x in sources['sources'] if x['member'].endswith('gst-nvvideo4linux2_src.tbz2'))
        original=ROOT/source['destination']
        expected_sources={item['path'] for item in source['files']}
        actual_sources={str(path.relative_to(original)) for path in original.rglob('*') if not path.is_dir()}
        if actual_sources!=expected_sources:raise RuntimeError('Original media source membership changed')
        for item in source['files']:
            path=original/item['path']
            if path.is_symlink() or not path.resolve().is_relative_to(original.resolve()) or sha(path)!=item['sha256']:raise RuntimeError('Original media source changed')
        composition=bsp/'composition.json'
        if sha(composition)!=next(x['sha256'] for x in build['files'] if x['path']=='composition.json'):raise RuntimeError('BSP composition manifest changed')
        vendor_files={x['path']:x for x in json.loads(composition.read_text())['files'] if 'sha256' in x}
        report['vendor_link_inputs']=[]
        for name in ('libnvbuf_utils.so.1.0.0','libnvbufsurface.so.1.0.0'):
            path=vendor/name;expected=vendor_files[str(path.relative_to(bsp/'root'))]
            if path.is_symlink() or sha(path)!=expected['sha256']:raise RuntimeError('Vendor link input changed')
            report['vendor_link_inputs'].append(expected)
        work=out/'source';shutil.copytree(original,work,symlinks=True)
        for patch in args.patch:
            patch=patch.resolve(strict=True)
            if not patch.is_relative_to(ROOT/'bsp/patches'):raise RuntimeError('Expected repository BSP patch')
            report['patches'].append(dict(path=str(patch.relative_to(ROOT)),sha256=sha(patch)))
            record(['patch','--batch','--fuzz=0','-d',str(work),'-p1','-i',str(patch)])
        dev_lock=ROOT/'manifests/runtime-gst-dev.lock.json';dev=json.loads(dev_lock.read_text())
        headers=out/'headers';headers.mkdir()
        for package in dev['packages']:
            archive=ROOT/'cache/runtime-debs'/package['filename']
            if sha(archive)!=package['sha256']:raise RuntimeError('Development archive changed')
            record(['dpkg-deb','-x',str(archive),str(headers)])
        include=[work/'gst-v4l2',work,headers/'usr/include',headers/'usr/include/glib-2.0',headers/'usr/lib/aarch64-linux-gnu/glib-2.0/include',headers/'usr/include/gstreamer-1.0',headers/'usr/include/orc-0.4']
        compiler=[str(ROOT/'tools/with-env'),'aarch64-linux-gnu-gcc','--sysroot='+str(ROOT/'.local/toolchain')]
        flags=['-std=gnu11','-O2','-fPIC','-Wall','-Werror=implicit-function-declaration','-Werror=incompatible-pointer-types','-Werror=int-conversion','-Werror=return-type','-pthread','-DEXPLICITLY_ADDED=1','-DGETTEXT_PACKAGE=1','-DHAVE_LIBV4L2=1','-DUSE_V4L2_TARGET_NV=1']+['-I'+str(x) for x in include]
        record(compiler+['--version'])
        objects=[]
        for path in sorted((work/'gst-v4l2').glob('*.c')):
            obj=out/(path.stem+'.o');record(compiler+flags+['-c',str(path),'-o',str(obj)]);objects.append(obj)
        plugin=out/'libgstnvvideo4linux2.so'
        libraries=['libnvbuf_utils.so.1.0.0','libnvbufsurface.so.1.0.0','libgstvideo-1.0.so.0','libgstallocators-1.0.so.0','libgstbase-1.0.so.0','libgstreamer-1.0.so.0','libgobject-2.0.so.0','libgmodule-2.0.so.0','libglib-2.0.so.0','libv4l2.so.0']
        record(compiler+['-shared','-Wl,--no-undefined','-Wl,-z,relro,-z,now','-o',str(plugin),*map(str,objects),'-L'+str(runtime),'-L'+str(vendor),'-Wl,-rpath-link,'+str(runtime),'-Wl,-rpath-link,'+str(vendor),*['-l:'+name for name in libraries],'-lm','-pthread'])
        record([str(ROOT/'tools/with-env'),'aarch64-linux-gnu-readelf','-h','-d','-V',str(plugin)])
        report.update(status='PASS_HOST_ONLY',plugin=dict(path=str(plugin.relative_to(ROOT)),sha256=sha(plugin)),
                      source_lock_sha256=sha(source_lock),development_lock_sha256=sha(dev_lock),
                      runtime_input=dict(path=str(evidence.relative_to(ROOT)),sha256=sha(evidence)),
                      bsp_input=dict(path=str(bsp.relative_to(ROOT)),sha256=sha(bsp/'build-result.json')),
                      objects=[dict(path=str(x.relative_to(out)),sha256=sha(x)) for x in objects])
    except (OSError,ValueError,KeyError,RuntimeError) as error:report.update(status='BLOCKED',reason=str(error))
    report['script_sha256']=sha(Path(__file__))
    (out/'result.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(dict(status=report['status'],report=str(out/'result.json'),reason=report.get('reason'))))
    return 0 if report['status']=='PASS_HOST_ONLY' else 2


if __name__=='__main__':raise SystemExit(main())
