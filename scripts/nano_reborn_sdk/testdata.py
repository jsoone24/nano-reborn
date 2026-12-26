"""Video and JPEG test files and their software-decoded references, made on the build host.

The host runs Ubuntu 24.04's own ffmpeg 7:6.1.1-3ubuntu5 (the same upstream version as the Noble arm64 libav on the
editions), from the signed Noble amd64 debs pinned below, extracted privately (nothing installed).  Clips are made from
ffmpeg's deterministic testsrc2 pattern, single-threaded encoders; references are ffmpeg's software decode to I420
(per-frame MD5, framemd5 layout = Y, U, V planes without padding).  MPEG-2 and MPEG-4 Part 2 do not mandate a bit-exact
IDCT, so their references also keep the decoded I420 frames for a PSNR check; H.264, H.265, VP8 and VP9 decoding is
bit-exact by specification and must match frame by frame.
"""
import hashlib
import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ubuntu_debs

from .common import ART, ROOT, SRC, deb_extract, load_json, run, sha, utc, write_json

HOST_LOCK = ROOT / 'manifests/host-ffmpeg.lock.json'   # Noble amd64: ffmpeg and the libraries it needs
W, H, FRAMES, RATE = 352, 288, 30, 30
SRC_FILTER = f'testsrc2=size={W}x{H}:rate={RATE}:duration={FRAMES / RATE}'
# codec -> (file, ffmpeg encoder args, gst parser chain used on the Nano, bit_exact)
CLIPS = {
    'h264': ('clip-h264.h264', ['-c:v', 'libx264', '-preset', 'medium', '-profile:v', 'high', '-bf', '2', '-g', '15',
                                '-crf', '22', '-x264-params', 'threads=1:lookahead-threads=1:sliced-threads=0', '-f', 'h264'],
             'h264parse', True),
    'h265': ('clip-h265.h265', ['-c:v', 'libx265', '-preset', 'medium', '-crf', '24',
                                '-x265-params', 'pools=none:frame-threads=1:bframes=2:keyint=15:log-level=error', '-f', 'hevc'],
             'h265parse', True),
    # WebM, which matroskademux (gst-plugins-good) reads
    'vp8': ('clip-vp8.webm', ['-c:v', 'libvpx', '-b:v', '600k', '-threads', '1', '-g', '15', '-f', 'webm'], 'matroskademux', True),
    'vp9': ('clip-vp9.webm', ['-c:v', 'libvpx-vp9', '-b:v', '600k', '-threads', '1', '-row-mt', '0', '-g', '15',
                              '-profile:v', '0', '-f', 'webm'], 'matroskademux', True),
    'mpeg2': ('clip-mpeg2.m2v', ['-c:v', 'mpeg2video', '-b:v', '2M', '-bf', '2', '-g', '15', '-threads', '1',
                                 '-f', 'mpeg2video'], 'mpegvideoparse', False),
    'mpeg4': ('clip-mpeg4.m4v', ['-c:v', 'mpeg4', '-b:v', '1M', '-bf', '0', '-g', '15', '-threads', '1', '-f', 'm4v'],
              'mpeg4videoparse', False),
}
JPEG = ('frame-352x288.jpg', ['-frames:v', '1', '-c:v', 'mjpeg', '-q:v', '3', '-pix_fmt', 'yuvj420p', '-f', 'mjpeg'])


def ffmpeg():
    x = SRC / 'host-ffmpeg'
    root = x / 'root'
    if not (x / 'complete').exists():
        lock = load_json(HOST_LOCK)
        debs = [(x / p['filename'].rsplit('/', 1)[1], p) for p in lock['packages']]
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda d: d[0].exists() and sha(d[0]) == d[1]['sha256']
                          or ubuntu_debs.fetch(lock['archive'] + d[1]['filename'], d[0], d[1]['sha256']), debs))
        for deb, _ in debs:
            deb_extract(deb, root)
        (x / 'complete').touch()
    lib = root / 'usr/lib/x86_64-linux-gnu'
    env = {'LD_LIBRARY_PATH': ':'.join(str(d) for d in (lib, lib / 'pulseaudio', lib / 'blas', lib / 'lapack')),
           'PATH': '/usr/bin:/bin', 'LANG': 'C'}
    v = run([root / 'usr/bin/ffmpeg', '-hide_banner', '-version'], env=env)
    if v['exit_code']:
        raise SystemExit(f"host ffmpeg does not run: {v['stderr'][-400:]}")
    return root / 'usr/bin/ffmpeg', env, v['stdout'].splitlines()[0]


def i420_frames(raw):
    fs = W * H * 3 // 2
    if len(raw) % fs:
        raise SystemExit('raw size not a multiple of the frame size')
    return [raw[i:i + fs] for i in range(0, len(raw), fs)]


def main(argv):
    out = Path(argv[0]).resolve() if argv else ART / f'testdata-{utc()}'
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    ff, env, ver = ffmpeg()
    base = [ff, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y', '-fflags', '+bitexact']
    rec = {'class': 'build host (host ffmpeg)', 'ffmpeg': ver, 'host_debs': {p['filename'].rsplit('/', 1)[1]: p['sha256'] for p in load_json(HOST_LOCK)['packages']}, 'width': W, 'height': H,
           'frames': FRAMES, 'source': SRC_FILTER, 'clips': {}}
    # the encoder input (raw I420) is a test file too (jnr-hwenc / MMAPI encode / JPEG encode tests)
    r = run(base + ['-f', 'lavfi', '-i', SRC_FILTER, '-pix_fmt', 'yuv420p', '-f', 'rawvideo', out / 'source-352x288.i420'], env=env)
    if r['exit_code']:
        raise SystemExit(r['stderr'])
    src_frames = i420_frames((out / 'source-352x288.i420').read_bytes())
    rec['source_i420'] = {'file': 'source-352x288.i420', 'sha256': sha(out / 'source-352x288.i420'), 'frames': len(src_frames)}
    for codec, (fn, args, parser, exact) in CLIPS.items():
        # output-side +bitexact as well (the one in `base` precedes -i and applies to the input): the WebM muxer
        # otherwise writes a random TrackUID
        r = run(base + ['-f', 'lavfi', '-i', SRC_FILTER, '-pix_fmt', 'yuv420p', '-flags:v', '+bitexact', *args,
                        '-fflags', '+bitexact', out / fn], env=env)
        if r['exit_code']:
            raise SystemExit(f'{codec}: {r["stderr"]}')
        dec = out / f'ref-{codec}.i420'
        r = run(base + ['-threads', '1', '-i', out / fn, '-f', 'rawvideo', '-pix_fmt', 'yuv420p', dec], env=env)
        if r['exit_code']:
            raise SystemExit(f'{codec} decode: {r["stderr"]}')
        frames = i420_frames(dec.read_bytes())
        e = {'file': fn, 'sha256': sha(out / fn), 'bytes': (out / fn).stat().st_size, 'parser': parser,
             'bit_exact_required': exact, 'frames': len(frames),
             'frame_md5': [hashlib.md5(f).hexdigest() for f in frames], 'decoded_sha256': sha(dec)}
        probe = run(base[:1] + ['-hide_banner', '-i', out / fn], env=env)['stderr']
        m = re.search(r'Video: (.*)', probe)
        e['stream'] = m.group(1).strip() if m else None
        if exact:
            dec.unlink()      # md5 per frame is the whole reference
        else:
            e['reference_file'] = dec.name
        rec['clips'][codec] = e
    # JPEG: one 4:2:0 baseline frame and its software decode
    fn, args = JPEG
    r = run(base + ['-f', 'lavfi', '-i', SRC_FILTER, *args, out / fn], env=env)
    if r['exit_code']:
        raise SystemExit(r['stderr'])
    dec = out / 'ref-jpeg.i420'
    run(base + ['-i', out / fn, '-f', 'rawvideo', '-pix_fmt', 'yuv420p', dec], env=env, check=True)
    # the decoder's own output range: a JPEG (JFIF) decode is full-range YCbCr; yuv420p above is ffmpeg's
    # conversion to limited range, against which a correct hardware decode scored only about 28.6 dB on the Nano.
    # yuvj420p is the mjpeg decoder's native format, written without any swscale conversion.
    decf = out / 'ref-jpeg-full.i420'
    run(base + ['-i', out / fn, '-f', 'rawvideo', '-pix_fmt', 'yuvj420p', decf], env=env, check=True)
    rec['jpeg'] = {'file': fn, 'sha256': sha(out / fn), 'bytes': (out / fn).stat().st_size,
                   'decoded_sha256': sha(dec), 'reference_file': dec.name,
                   'reference_full_file': decf.name, 'decoded_full_sha256': sha(decf),
                   'reference_ranges': {dec.name: 'limited (yuv420p, swscale-converted)',
                                        decf.name: 'full (yuvj420p, JFIF, decoder native)'}}
    write_json(out / 'TESTDATA.json', rec)
    total = sum(p.stat().st_size for p in out.iterdir())
    print(out / 'TESTDATA.json', len(rec['clips']), 'clips', total, 'bytes')
    return 0
