"""make_images.py WIDE_PNG BMP: a 2048x140 PNG (over the 2000 px model limit) and a small 24-bit BMP, stdlib only."""
import struct
import sys
import zlib


def png(w, h, rgb=b"\xc8\x28\x28"):
    raw = b"".join(b"\0" + rgb * w for _ in range(h))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def bmp(w, h, bgr=b"\xc8\x5a\x00"):
    row = bgr * w + b"\0" * ((4 - (3 * w) % 4) % 4)
    pixels = row * h
    return (b"BM" + struct.pack("<IHHI", 54 + len(pixels), 0, 0, 54)
            + struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(pixels), 2835, 2835, 0, 0) + pixels)


open(sys.argv[1], "wb").write(png(2048, 140))
open(sys.argv[2], "wb").write(bmp(64, 64))
