#!/usr/bin/env python3
"""300x300 WebDAV icon, same self-contained PNG writer as the other plugins."""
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
    color = tuple(round(a * (1 - t) + b * t) for a, b in zip((52, 150, 214), (27, 74, 145)))
    # Up/down transfer arrows over a folder bar: a share/transfer glyph.
    if 96 <= x <= 112 and 104 <= y <= 196:
        return (255, 255, 255, 255)
    if 188 <= x <= 204 and 104 <= y <= 196:
        return (255, 255, 255, 255)
    if 96 <= x <= 204 and 104 <= y <= 120:
        return (255, 255, 255, 255)
    if 96 <= x <= 204 and 180 <= y <= 196:
        return (255, 255, 255, 255)
    # arrow head on the left column pointing up
    if 118 <= y <= 150 and abs(x - 104) <= (150 - y) / 2:
        return (255, 255, 255, 255)
    # arrow head on the right column pointing down
    if 150 <= y <= 182 and abs(x - 196) <= (y - 150) / 2:
        return (255, 255, 255, 255)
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
