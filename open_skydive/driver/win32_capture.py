"""Active-window screenshot capture, Set-of-Marks rendering, and perceptual hashing."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw

from open_skydive.models import Rect, UIElement


def compute_image_hash(img: Image.Image) -> str:
    """Compute a fast 8x8 grayscale average hash as a 16-char hex string."""
    small = img.convert("L").resize((8, 8), Image.Resampling.BILINEAR)
    pixels = list(small.getdata())
    avg = sum(pixels) / len(pixels)
    bits = 0
    for px in pixels:
        bits = (bits << 1) | (1 if px >= avg else 0)
    return f"{bits:016x}"


def _draw_grid(draw: ImageDraw.ImageDraw, width: int, height: int) -> None:
    cols = 4
    rows = 4
    line_color = (120, 210, 255)
    text_color = (255, 255, 255)
    bg_color = (20, 30, 48)
    for c in range(1, cols):
        x = round(width * c / cols)
        draw.line([(x, 0), (x, height)], fill=line_color, width=1)
    for r in range(1, rows):
        y = round(height * r / rows)
        draw.line([(0, y), (width, y)], fill=line_color, width=1)
    idx = 1
    for r in range(rows):
        for c in range(cols):
            lx = round(width * c / cols) + 4
            ly = round(height * r / rows) + 4
            label = str(idx)
            draw.rectangle([lx - 2, ly - 1, lx + len(label) * 7 + 2, ly + 12], fill=bg_color)
            draw.text((lx, ly), label, fill=text_color)
            idx += 1


def _draw_som_boxes(
    draw: ImageDraw.ImageDraw,
    elements: list[UIElement],
    window_rect: Rect,
    sx: float,
    sy: float,
    width: int,
    height: int,
) -> int:
    drawn = 0
    box_color = (255, 92, 138)
    badge_bg = (255, 64, 118)
    text_color = (255, 255, 255)

    for el in elements:
        left = round((el.rect.left - window_rect.left) * sx)
        top = round((el.rect.top - window_rect.top) * sy)
        right = round((el.rect.right - window_rect.left) * sx)
        bottom = round((el.rect.bottom - window_rect.top) * sy)
        left = max(0, min(width - 1, left))
        top = max(0, min(height - 1, top))
        right = max(0, min(width - 1, right))
        bottom = max(0, min(height - 1, bottom))
        if right <= left or bottom <= top:
            continue

        draw.rectangle([left, top, right, bottom], outline=box_color, width=2)
        label = str(el.id)
        badge_w = len(label) * 7 + 6
        badge_h = 14
        bx = left
        by = max(0, top - badge_h)
        draw.rectangle([bx, by, min(width - 1, bx + badge_w), min(height - 1, by + badge_h)], fill=badge_bg)
        draw.text((bx + 3, by + 1), label, fill=text_color)
        drawn += 1

    return drawn


def mask_password_regions(
    img: Image.Image,
    elements: list[UIElement],
    window_rect: Rect,
) -> Image.Image:
    """Paint solid dark masks over password-field bounding boxes before vision encoding."""
    pw_els = [el for el in elements if el.is_password]
    if not pw_els:
        return img
    working = img.copy()
    draw = ImageDraw.Draw(working)
    width, height = working.size
    win_w = max(1, window_rect.right - window_rect.left)
    win_h = max(1, window_rect.bottom - window_rect.top)
    sx = width / win_w
    sy = height / win_h
    for el in pw_els:
        left = max(0, min(width - 1, round((el.rect.left - window_rect.left) * sx)))
        top = max(0, min(height - 1, round((el.rect.top - window_rect.top) * sy)))
        right = max(0, min(width - 1, round((el.rect.right - window_rect.left) * sx)))
        bottom = max(0, min(height - 1, round((el.rect.bottom - window_rect.top) * sy)))
        if right <= left or bottom <= top:
            continue
        draw.rectangle([left, top, right, bottom], fill=(20, 24, 32))
        if (right - left) >= 28 and (bottom - top) >= 12:
            draw.text((left + 4, top + max(0, (bottom - top - 10) // 2)), "••••", fill=(160, 172, 190))
    return working


def downscale_and_encode_som(
    img: Image.Image,
    elements: list[UIElement],
    window_rect: Rect,
    max_width: int = 1280,
    quality: int = 70,
) -> tuple[bytes, tuple[int, int]]:
    """Downscale image to max_width, mask password fields, overlay Set-of-Marks boxes, encode JPEG."""
    working = img.convert("RGB")
    orig_w, orig_h = working.size
    if orig_w > max_width and orig_w > 0:
        scale = max_width / orig_w
        new_w = max_width
        new_h = max(1, round(orig_h * scale))
        working = working.resize((new_w, new_h), Image.Resampling.LANCZOS)
    else:
        working = working.copy()

    working = mask_password_regions(working, elements, window_rect)
    new_w, new_h = working.size
    win_w = max(1, window_rect.right - window_rect.left)
    win_h = max(1, window_rect.bottom - window_rect.top)
    sx = new_w / win_w
    sy = new_h / win_h

    draw = ImageDraw.Draw(working)
    drawn = _draw_som_boxes(draw, elements, window_rect, sx, sy, new_w, new_h)
    if drawn < 4:
        _draw_grid(draw, new_w, new_h)

    buf = io.BytesIO()
    working.save(buf, format="JPEG", quality=quality)
    return buf.getvalue(), (new_w, new_h)


def capture_region_image(rect: Rect) -> Image.Image:
    """Capture the given physical-pixel screen rectangle using mss."""
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return Image.new("RGB", (1, 1), (0, 0, 0))

    import mss

    monitor = {"left": rect.left, "top": rect.top, "width": width, "height": height}
    with mss.mss() as sct:
        raw = sct.grab(monitor)
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
