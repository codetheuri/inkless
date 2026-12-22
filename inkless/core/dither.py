"""Turning grayscale images into black and white dots.

Thermal paper has no gray: each dot is burned black or left white. Dithering
fakes gray with patterns of dots. Each mode suits a different kind of image.
"""

from __future__ import annotations

from PIL import Image, ImageChops

MODES: dict[str, tuple[str, str]] = {
    "atkinson": ("Atkinson", "Crisp and punchy. Best for photos."),
    "floyd": ("Floyd–Steinberg", "Smooth gradients, finer grain."),
    "ordered": ("Ordered", "Retro cross-hatch pattern."),
    "threshold": ("Threshold", "Pure black and white. Best for logos."),
}
DEFAULT_MODE = "atkinson"

_BAYER_8 = (
    (0, 32, 8, 40, 2, 34, 10, 42),
    (48, 16, 56, 24, 50, 18, 58, 26),
    (12, 44, 4, 36, 14, 46, 6, 38),
    (60, 28, 52, 20, 62, 30, 54, 22),
    (3, 35, 11, 43, 1, 33, 9, 41),
    (51, 19, 59, 27, 49, 17, 57, 25),
    (15, 47, 7, 39, 13, 45, 5, 37),
    (63, 31, 55, 23, 61, 29, 53, 21),
)


def dither(image: Image.Image, mode: str = DEFAULT_MODE, threshold: int = 128) -> Image.Image:
    """Return a grayscale ("L") image that contains only 0 and 255."""
    gray = image.convert("L")
    if mode == "floyd":
        return gray.convert("1", dither=Image.Dither.FLOYDSTEINBERG).convert("L")
    if mode == "ordered":
        return _ordered(gray)
    if mode == "atkinson":
        return _atkinson(gray, threshold)
    return binarize(gray, threshold)


def binarize(image: Image.Image, threshold: int = 128) -> Image.Image:
    """Pixels darker than ``threshold`` become black, the rest white."""
    threshold = min(max(int(threshold), 1), 255)
    return image.convert("L").point([0] * threshold + [255] * (256 - threshold))


def _ordered(gray: Image.Image) -> Image.Image:
    width, height = gray.size
    rows = []
    for pattern in _BAYER_8:
        cells = bytes(round((v + 0.5) * 4) for v in pattern)
        rows.append((cells * (width // 8 + 1))[:width])
    thresholds = Image.frombytes(
        "L", (width, height), b"".join(rows[y % 8] for y in range(height))
    )
    # White where the pixel is brighter than its threshold.
    above = ImageChops.subtract(gray, thresholds)
    return above.point([0] + [255] * 255)


def _atkinson(gray: Image.Image, threshold: int) -> Image.Image:
    """Atkinson error diffusion: spreads 6/8 of the error, which keeps
    highlights clean and contrast high, a good match for thermal paper."""
    width, height = gray.size
    stride = width + 3  # one pad column on the left, two on the right
    buf = [0] * (stride * (height + 2))
    src = gray.tobytes()
    for y in range(height):
        start = y * stride + 1
        buf[start : start + width] = src[y * width : (y + 1) * width]
    out = bytearray(width * height)
    o = 0
    for y in range(height):
        i = y * stride + 1
        for _ in range(width):
            old = buf[i]
            if old >= threshold:
                out[o] = 255
                err = (old - 255) >> 3
            else:
                err = old >> 3
            if err:
                buf[i + 1] += err
                buf[i + 2] += err
                j = i + stride
                buf[j - 1] += err
                buf[j] += err
                buf[j + 1] += err
                buf[j + stride] += err
            i += 1
            o += 1
    return Image.frombytes("L", (width, height), bytes(out))
