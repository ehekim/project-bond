"""Generate a crisp 256x256 retro-tactical BOND 007 reticle icon (bond/ui/bond.ico) with pure Python."""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def render_bond_png(size: int = 256) -> bytes:
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    rows = bytearray()

    for y in range(size):
        rows.append(0)  # PNG filter type 0
        dy = y - cy
        for x in range(size):
            dx = x - cx
            dist = math.hypot(dx, dy)

            # Rounded dark square base (#070709)
            margin = size * 0.06
            corner_r = size * 0.16
            ix = max(margin + corner_r, min(size - 1 - margin - corner_r, x))
            iy = max(margin + corner_r, min(size - 1 - margin - corner_r, y))
            edge_d = math.hypot(x - ix, y - iy)
            if edge_d > corner_r:
                rows.extend((0, 0, 0, 0))
                continue

            r, g, b, a = 8, 8, 10, 255

            # Subtle metallic border
            if corner_r - 3.5 <= edge_d <= corner_r:
                r, g, b = 175, 182, 190

            # Outer subtle ring (aperture / gunbarrel motif)
            if abs(dist - size * 0.34) < 2.2:
                r, g, b = 225, 230, 236

            # Inner thin ring
            if abs(dist - size * 0.20) < 1.6:
                r, g, b = 120, 128, 136

            # Crosshair lines
            in_cross_h = abs(dy) < 2.2 and (size * 0.12 < abs(dx) < size * 0.40)
            in_cross_v = abs(dx) < 2.2 and (size * 0.12 < abs(dy) < size * 0.40)
            if in_cross_h or in_cross_v:
                r, g, b = 230, 234, 238

            # Glowing Pulsar Red LED center target dot (#E62E2D)
            if dist < size * 0.095:
                r, g, b = 238, 48, 46
            elif dist < size * 0.145:
                t = 1.0 - (dist - size * 0.095) / (size * 0.05)
                r = min(255, int(r + 170 * t * t))
                g = min(255, int(g + 20 * t * t))
                b = min(255, int(b + 20 * t * t))

            rows.extend((r, g, b, a))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def save_ico(path: Path) -> None:
    png = render_bond_png(256)
    # ICO header (6 bytes) + 1 directory entry (16 bytes) + embedded PNG payload
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 6 + 16)
    path.write_bytes(header + entry + png)


if __name__ == "__main__":
    out = Path(__file__).resolve().parent / "bond" / "ui" / "bond.ico"
    save_ico(out)
    print(f"Created {out} ({out.stat().st_size} bytes)")
