#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Nano Reborn contributors
"""Read and rewrite the README drive image of USB device mode (a small FAT16 volume with one file in the root
directory) without mtools: the volume label in the boot sector and the root directory, and the bytes of one 8.3 file.
Clusters are taken from the free list in FAT order and freed ones returned, so the result depends only on the input.

    fat16_readme.py cat IMG NAME.EXT
"""
import struct
import sys


class Fat16:
    def __init__(self, data):
        self.d = bytearray(data)
        (self.bps, self.spc, self.rsv, self.nfats, self.nroot, _tot16, _media, self.spf) = struct.unpack_from(
            '<HBHBHHBH', self.d, 11)
        if self.d[54:62] != b'FAT16   ':
            raise ValueError('not FAT16')
        self.fat0 = self.rsv * self.bps
        self.root = self.fat0 + self.nfats * self.spf * self.bps
        self.data0 = self.root + self.nroot * 32
        self.csize = self.spc * self.bps
        self.nclusters = (len(self.d) - self.data0) // self.csize + 2

    def fat(self, c):
        return struct.unpack_from('<H', self.d, self.fat0 + 2 * c)[0]

    def set_fat(self, c, v):
        for i in range(self.nfats):
            struct.pack_into('<H', self.d, self.fat0 + i * self.spf * self.bps + 2 * c, v)

    def entries(self):
        for i in range(self.nroot):
            off = self.root + 32 * i
            if self.d[off] == 0:
                return
            yield off

    def find(self, name83):
        for off in self.entries():
            if bytes(self.d[off:off + 11]) == name83 and not self.d[off + 11] & 0x18:
                return off
        raise KeyError(name83)

    def chain(self, c):
        out = []
        while 2 <= c < 0xFFF8:
            out.append(c)
            c = self.fat(c)
        return out

    def read(self, name83):
        off = self.find(name83)
        size = struct.unpack_from('<I', self.d, off + 28)[0]
        first = struct.unpack_from('<H', self.d, off + 26)[0]
        buf = b''.join(bytes(self.d[self.data0 + (c - 2) * self.csize:self.data0 + (c - 1) * self.csize]) for c in self.chain(first))
        return buf[:size]

    def write(self, name83, data):
        off = self.find(name83)
        first = struct.unpack_from('<H', self.d, off + 26)[0]
        old = self.chain(first)
        need = max(1, -(-len(data) // self.csize))
        for c in old:
            self.set_fat(c, 0)
        free = [c for c in range(2, self.nclusters) if self.fat(c) == 0]
        new = free[:need]
        if len(new) < need:
            raise ValueError('volume full')
        for a, b in zip(new, new[1:] + [0xFFFF]):
            self.set_fat(a, b)
        for c in old:
            self.d[self.data0 + (c - 2) * self.csize:self.data0 + (c - 1) * self.csize] = bytes(self.csize)
        for i, c in enumerate(new):
            part = data[i * self.csize:(i + 1) * self.csize]
            self.d[self.data0 + (c - 2) * self.csize:self.data0 + (c - 2) * self.csize + len(part)] = part
        struct.pack_into('<H', self.d, off + 26, new[0])
        struct.pack_into('<I', self.d, off + 28, len(data))

    def label(self, new):
        lab = new.encode('ascii').upper().ljust(11)[:11]
        self.d[43:54] = lab
        for off in self.entries():
            if self.d[off + 11] & 0x08 and self.d[off] != 0xE5:
                self.d[off:off + 11] = lab
                return
        raise KeyError('no volume label entry')


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == 'cat':
        sys.stdout.write(Fat16(open(sys.argv[2], 'rb').read()).read(sys.argv[3].encode().ljust(11)).decode('latin-1'))
    else:
        raise SystemExit(__doc__)
