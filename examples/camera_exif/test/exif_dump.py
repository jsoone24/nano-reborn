#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Read the EXIF block of JPEG files, without other packages, and print the tags as JSON. exif_dump.py FILE ...

It is written apart from jnr_exif.h, and it is strict: a wrong offset, count, order or type stops it. The tests use it, and
it works on the board too."""
import json
import struct
import sys

NAMES = {0x0110: 'Model', 0x0112: 'Orientation', 0x011a: 'XResolution', 0x011b: 'YResolution', 0x0128: 'ResolutionUnit',
         0x0131: 'Software', 0x0132: 'DateTime', 0x013c: 'HostComputer', 0x0213: 'YCbCrPositioning', 0x8769: 'ExifIFD',
         0x829a: 'ExposureTime', 0x8827: 'PhotographicSensitivity', 0x9000: 'ExifVersion', 0x9003: 'DateTimeOriginal',
         0x9004: 'DateTimeDigitized', 0x9010: 'OffsetTime', 0x9011: 'OffsetTimeOriginal', 0x9012: 'OffsetTimeDigitized',
         0x9101: 'ComponentsConfiguration', 0x9286: 'UserComment', 0x9290: 'SubSecTime', 0x9291: 'SubSecTimeOriginal',
         0x9292: 'SubSecTimeDigitized', 0xa000: 'FlashpixVersion', 0xa001: 'ColorSpace', 0xa002: 'PixelXDimension',
         0xa003: 'PixelYDimension'}
SIZE = {2: 1, 3: 2, 4: 4, 5: 8, 7: 1}


def directory(t, at):
    n, = struct.unpack_from('<H', t, at)
    out, last = {}, -1
    for i in range(n):
        tag, kind, count = struct.unpack_from('<HHI', t, at + 2 + 12 * i)
        if tag <= last:
            raise ValueError('tags are not in rising order at %#x' % tag)
        last = tag
        size = SIZE[kind] * count
        where = at + 10 + 12 * i
        if size > 4:
            where, = struct.unpack_from('<I', t, where)
            if where % 2 or where < 8:
                raise ValueError('bad offset of tag %#x' % tag)
        raw = t[where:where + size]
        if len(raw) != size:
            raise ValueError('tag %#x is cut off' % tag)
        if kind == 2:
            if raw[-1] or 0 in raw[:-1]:
                raise ValueError('text of tag %#x does not end with one NUL' % tag)
            v = raw[:-1].decode('ascii')
        elif kind == 3:
            v = list(struct.unpack('<%dH' % count, raw))
        elif kind == 4:
            v = list(struct.unpack('<%dI' % count, raw))
        elif kind == 5:
            v = '%d/%d' % struct.unpack('<II', raw)
        else:
            v = raw.decode('latin-1')
        out[NAMES.get(tag, hex(tag))] = v[0] if isinstance(v, list) and len(v) == 1 else v
    if struct.unpack_from('<I', t, at + 2 + 12 * n)[0]:
        raise ValueError('a next directory is not expected')
    return out


def read(data):
    """{tag name: value}, or None when the file has no EXIF block."""
    if data[:2] != b'\xff\xd8':
        raise ValueError('not a JPEG file')
    i, found, first = 2, None, True
    while True:
        if data[i] != 0xff:
            raise ValueError('no marker at %d' % i)
        m, size = data[i + 1], struct.unpack_from('>H', data, i + 2)[0]
        if m == 0xe1 and data[i + 4:i + 10] == b'Exif\0\0':
            if found is not None or not first:
                raise ValueError('EXIF must be there once, directly after SOI')
            t = data[i + 10:i + 2 + size]
            if t[:4] != b'II*\0':
                raise ValueError('bad TIFF header')
            found = directory(t, struct.unpack_from('<I', t, 4)[0])
            found.update(directory(t, found.pop('ExifIFD')))
        if m == 0xda:
            return found
        i, first = i + 2 + size, False


if __name__ == '__main__':
    for name in sys.argv[1:]:
        with open(name, 'rb') as f:
            print(json.dumps({'file': name, 'exif': read(f.read())}, indent=1))
