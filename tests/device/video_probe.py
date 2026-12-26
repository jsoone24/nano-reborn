"""NVIDIA V4L2 H.264 encode/decode of a generated, hashed I420 fixture."""
import hashlib
import math
from pathlib import Path
import shutil
import subprocess
from common import Blocked, entry


def probe():
    if not shutil.which('gst-launch-1.0') or not shutil.which('gst-inspect-1.0'):
        raise Blocked('GStreamer tools unavailable')
    for plugin in ('rawvideoparse', 'nvvidconv', 'nvv4l2h264enc', 'h264parse', 'nvv4l2decoder'):
        r = subprocess.run(['gst-inspect-1.0', plugin], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5)
        if r.returncode: raise Blocked('Missing GStreamer plugin ' + plugin)
    width, height, frames = 192, 128, 16
    reference = bytearray()
    for frame in range(frames):
        reference.extend(32 + ((x//16 + y//16 + frame) % 12)*16 for y in range(height) for x in range(width))
        reference.extend(bytes([128])*(width*height//2))
    Path('reference.i420').write_bytes(reference)
    encoded, decoded = Path('encoded.h264'), Path('decoded.i420')
    specs = [
        ['filesrc', 'location=reference.i420', '!', 'rawvideoparse', 'format=i420', 'width=192', 'height=128', 'framerate=30/1', '!',
         'nvvidconv', '!', 'video/x-raw(memory:NVMM),format=I420', '!', 'nvv4l2h264enc', 'bitrate=4000000', 'iframeinterval=16', 'insert-sps-pps=true', '!', 'h264parse', '!', 'filesink', 'location=encoded.h264'],
        ['filesrc', 'location=encoded.h264', '!', 'h264parse', '!', 'nvv4l2decoder', '!', 'nvvidconv', '!', 'video/x-raw,format=I420', '!', 'filesink', 'location=decoded.i420']
    ]
    commands = []
    for index, pipeline in enumerate(specs):
        argv = ['gst-launch-1.0', '-e', '-v'] + pipeline
        r = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=22)
        stdout, stderr = r.stdout.decode('utf-8', 'replace'), r.stderr.decode('utf-8', 'replace')
        Path('pipeline-%d.stdout.log' % index).write_text(stdout)
        Path('pipeline-%d.stderr.log' % index).write_text(stderr)
        commands.append(dict(command=argv, exit_code=r.returncode, stdout=stdout, stderr=stderr))
        if r.returncode:
            raise RuntimeError('Hardware pipeline failed: ' + str(r.returncode) + ' ' + stderr[-2000:] + stdout[-2000:])
    actual = decoded.read_bytes()
    if len(actual) != len(reference) or not encoded.stat().st_size:
        raise RuntimeError('Decoded byte/frame count mismatch')
    squared = sum((a-b)**2 for a, b in zip(actual, reference))
    mse = squared/len(reference)
    psnr = 10*math.log10(255*255/mse) if mse else None
    maximum = max(abs(a-b) for a, b in zip(actual, reference))
    if (psnr is not None and psnr < 35) or maximum > 24:
        raise RuntimeError('Decoded fixture quality mismatch: PSNR=%s maximum=%s' % (psnr, maximum))
    return dict(width=width, height=height, frames=frames, decoded_bytes=len(actual), psnr_db=psnr,
                max_absolute_error=maximum, input_sha256=hashlib.sha256(reference).hexdigest(),
                encoded_sha256=hashlib.sha256(encoded.read_bytes()).hexdigest(),
                decoded_sha256=hashlib.sha256(actual).hexdigest(), commands=commands,
                scope='NVIDIA V4L2 H264 192x128 only; other codecs/resolutions NOT_RUN')


if __name__ == '__main__':
    raise SystemExit(entry('video', probe))
