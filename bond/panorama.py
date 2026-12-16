"""Fast, reliable 360° cylindrical feathered panorama stitcher for BOND 12x30° photo tours."""
from __future__ import annotations

import math
from pathlib import Path
from typing import Iterable

from PIL import Image


def _estimate_overlap_px(left_img: Image.Image, right_img: Image.Image) -> int:
    """Find best horizontal overlap (in pixels) between adjacent 30° photos using fast downscaled SAD."""
    w = min(left_img.width, right_img.width)
    # Downscale to tiny strips for millisecond-fast correlation
    scale = 8
    sw = max(24, w // scale)
    sh = max(16, left_img.height // scale)
    a = left_img.resize((sw, sh), Image.Resampling.BILINEAR).convert("L")
    b = right_img.resize((sw, sh), Image.Resampling.BILINEAR).convert("L")
    pa = list(a.tobytes())
    pb = list(b.tobytes())

    # Typical phone camera horizontal FOV is ~60-72°; a 30° step yields ~30%-62% overlap
    min_ov = max(4, int(sw * 0.25))
    max_ov = min(sw - 4, int(sw * 0.62))
    best_ov = int(sw * 0.42)
    best_score = float("inf")

    # Compare middle 60% vertically (avoid ceiling/floor distortion)
    y0 = int(sh * 0.20)
    y1 = int(sh * 0.80)

    for ov in range(min_ov, max_ov + 1, 2):
        total = 0
        count = 0
        for y in range(y0, y1, 2):
            row = y * sw
            for x in range(0, ov, 2):
                diff = pa[row + (sw - ov + x)] - pb[row + x]
                total += abs(diff)
                count += 1
        if count > 0:
            score = total / count
            if score < best_score:
                best_score = score
                best_ov = ov

    return max(24, min(w - 32, best_ov * scale))


def _make_feather_mask(width: int, height: int) -> Image.Image:
    """Smooth horizontal cosine alpha ramp (0 -> 255) for invisible panorama seams."""
    row = bytearray(width)
    denom = max(1, width - 1)
    for x in range(width):
        t = x / denom
        # Smooth cosine ease: 0 at left edge, 255 at right edge
        alpha = int(round(255.0 * (0.5 - 0.5 * math.cos(math.pi * t))))
        row[x] = alpha
    strip = Image.frombytes("L", (width, 1), bytes(row))
    return strip.resize((width, height), Image.Resampling.NEAREST)


def stitch_tour_panorama(
    image_paths: Iterable[Path],
    output_path: Path,
    target_height: int = 720,
) -> Path:
    """Stitch ordered tour images into a single smooth 360° panorama JPEG."""
    paths = [p for p in image_paths if p.exists() and p.is_file() and "panorama" not in p.name.lower()]
    if len(paths) < 2:
        raise ValueError("Panorama birleştirmek için en az 2 fotoğraf gerekir.")

    imgs: list[Image.Image] = []
    for p in paths:
        im = Image.open(p).convert("RGB")
        if im.height != target_height:
            ratio = target_height / float(im.height)
            im = im.resize((max(1, int(round(im.width * ratio))), target_height), Image.Resampling.LANCZOS)
        imgs.append(im)

    # Estimate median overlap across adjacent pairs for consistent cylindrical spacing
    overlaps: list[int] = []
    for i in range(len(imgs) - 1):
        overlaps.append(_estimate_overlap_px(imgs[i], imgs[i + 1]))

    # Compute total canvas width
    total_width = imgs[0].width + sum(max(16, imgs[i + 1].width - overlaps[i]) for i in range(len(imgs) - 1))
    canvas = Image.new("RGB", (total_width, target_height))
    canvas.paste(imgs[0], (0, 0))

    cursor_x = imgs[0].width
    for i in range(1, len(imgs)):
        ov = overlaps[i - 1]
        cur = imgs[i]
        paste_x = cursor_x - ov

        # Feather-blend the overlap strip seamlessly
        left_strip = canvas.crop((paste_x, 0, cursor_x, target_height))
        right_strip = cur.crop((0, 0, ov, target_height))
        mask = _make_feather_mask(ov, target_height)
        blended = Image.composite(right_strip, left_strip, mask)
        canvas.paste(blended, (paste_x, 0))

        # Paste non-overlapping remainder of current photo
        if cur.width > ov:
            rest = cur.crop((ov, 0, cur.width, target_height))
            canvas.paste(rest, (cursor_x, 0))
            cursor_x += cur.width - ov

    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="JPEG", quality=88, optimize=True)
    return output_path
