#!/usr/bin/env python3
"""300x300 iSCSI icon, same self-contained PNG writer as the other plugins."""
import binascii
import struct
import sys
import zlib

size = 300


def pixel(x, y):
    cx, cy = min(max(x, 58), size - 58), min(max(y, 58), size - 58)
    if (x - cx) ** 2 + (y - cy) ** 2 > 58 ** 2:
        return (0, 0, 0, 0)
    t = (x + y) / (size * 2)
    color = tuple(round(a * (1 - t) + b * t) for a, b in zip((40, 110, 190), (22, 52, 110)))
    # Three stacked disk platters (SAN/storage glyph) with a center spindle.
    for top in (96, 132, 168):
        if 92 <= x <= 208 and top <= y <= top + 22:
            # oval-ish platter: rounded ends
            dx = min(x - 92, 208 - x)
            if dx <= 11 or True:
                return (255, 255, 255, 255)
    # carve gap lines so platters read as separate disks
    if 92 <= x <= 208 and (118 <= y <= 124 or 154 <= y <= 160):
        return (*color, 255)
    # spindle hole
    if (x - 150) ** 2 + (y - 145) ** 2 <= 7 ** 2:
        return (*color, 255)
    return (*color, 255)


def chunk(kind, data):
    return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', binascii.crc32(kind + data) & 0xffffffff)


raw = bytearray()
for y in range(size):
    raw.append(0)
    for x in range(size):
        raw.extend(pixel(x + .5, y + .5))
with open(sys.argv[1], 'wb') as output:
    output.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)) +
                 chunk(b'IDAT', zlib.compress(bytes(raw), 9)) + chunk(b'IEND', b''))
