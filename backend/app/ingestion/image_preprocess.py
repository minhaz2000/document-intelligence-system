"""Image clean-up before OCR, using only Pillow and numpy.

Pipeline: grayscale → orientation fix (Tesseract OSD, when available) → upscale small images →
autocontrast → median denoise → Otsu binarisation → small-angle deskew (projection profile).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageFilter, ImageOps

MIN_TEXT_WIDTH = 1600  # pixels; narrower images are upscaled so glyphs reach a size Tesseract likes
MAX_UPSCALE = 3.0
DESKEW_MAX_ANGLE = 6.0
DESKEW_STEP = 0.5
DESKEW_ANALYSIS_WIDTH = 800

OrientationDetector = Callable[[Image.Image], int | None]


@dataclass
class PreprocessResult:
    """The cleaned image and a record of what was applied."""

    image: Image.Image
    steps: list[str] = field(default_factory=list)
    rotation: int = 0  # clockwise degrees applied for orientation (0/90/180/270)
    skew_angle: float = 0.0  # degrees of small-angle deskew applied


def to_grayscale(image: Image.Image) -> Image.Image:
    """Convert any mode (RGBA, P, CMYK, I;16, 1, ...) to 8-bit grayscale, flattening alpha on white."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(background, rgba)
    if image.mode in ("I;16", "I;16B", "I;16L", "I"):
        array = np.asarray(image, dtype=np.float64)
        span = max(float(array.max() - array.min()), 1.0)
        return Image.fromarray(((array - array.min()) * 255.0 / span).astype(np.uint8), "L")
    return image.convert("L")


def upscale_if_small(image: Image.Image, min_width: int = MIN_TEXT_WIDTH) -> Image.Image:
    """Upscale (LANCZOS, at most ``MAX_UPSCALE``x) images narrower than ``min_width``."""
    if image.width >= min_width:
        return image
    factor = min(MAX_UPSCALE, min_width / max(image.width, 1))
    return image.resize((round(image.width * factor), round(image.height * factor)), Image.Resampling.LANCZOS)


def autocontrast(image: Image.Image) -> Image.Image:
    """Stretch the histogram, ignoring the 1% extremes (rescues low-contrast scans)."""
    return ImageOps.autocontrast(image, cutoff=1)


def denoise(image: Image.Image, size: int = 3) -> Image.Image:
    """Median filter: removes salt-and-pepper noise while keeping edges."""
    return image.filter(ImageFilter.MedianFilter(size))


def otsu_threshold(gray: np.ndarray) -> int:
    """Otsu's threshold for a uint8 array: maximises between-class variance."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    total = hist.sum()
    if total == 0:
        return 127
    levels = np.arange(256, dtype=np.float64)
    weight_bg = np.cumsum(hist)
    weight_fg = total - weight_bg
    cum_mean = np.cumsum(hist * levels)
    mean_bg = np.divide(cum_mean, weight_bg, out=np.zeros(256), where=weight_bg > 0)
    mean_fg = np.divide(cum_mean[-1] - cum_mean, weight_fg, out=np.zeros(256), where=weight_fg > 0)
    between = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
    return int(np.argmax(between))


def binarize(image: Image.Image) -> Image.Image:
    """Otsu binarisation of a grayscale image; output stays mode ``L`` (0/255)."""
    array = np.asarray(image, dtype=np.uint8)
    threshold = otsu_threshold(array)
    return Image.fromarray(np.where(array > threshold, 255, 0).astype(np.uint8), "L")


def _profile_score(ink: np.ndarray) -> float:
    """Sharpness of the horizontal projection profile: high when text lines are level."""
    rows = ink.sum(axis=1, dtype=np.float64)
    return float(np.sum(np.diff(rows) ** 2))


def estimate_skew(image: Image.Image, max_angle: float = DESKEW_MAX_ANGLE, step: float = DESKEW_STEP) -> float:
    """Estimate the small rotation (degrees, counter-clockwise positive) that levels the text lines."""
    small = image
    if image.width > DESKEW_ANALYSIS_WIDTH:
        ratio = DESKEW_ANALYSIS_WIDTH / image.width
        small = image.resize((DESKEW_ANALYSIS_WIDTH, max(1, round(image.height * ratio))), Image.Resampling.BILINEAR)
    array = np.asarray(small, dtype=np.uint8)
    inverted = Image.fromarray((array < otsu_threshold(array)).astype(np.uint8) * 255, "L")
    if not np.asarray(inverted).any():
        return 0.0
    best_angle, best_score = 0.0, -1.0
    for angle in np.arange(-max_angle, max_angle + step / 2, step):
        rotated = inverted.rotate(float(angle), resample=Image.Resampling.NEAREST, expand=False, fillcolor=0)
        score = _profile_score(np.asarray(rotated) > 0)
        if score > best_score:
            best_angle, best_score = float(angle), score
    return round(best_angle, 2)


def deskew(image: Image.Image) -> tuple[Image.Image, float]:
    """Rotate by the estimated skew angle (white fill). Returns the image and the angle applied."""
    angle = estimate_skew(image)
    if abs(angle) < DESKEW_STEP / 2:
        return image, 0.0
    return image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255), angle


def preprocess(image: Image.Image, detect_orientation: OrientationDetector | None = None) -> PreprocessResult:
    """Run the full clean-up pipeline. ``detect_orientation`` returns clockwise degrees to rotate
    (typically from Tesseract OSD) or None when unknown."""
    gray = to_grayscale(image)
    result = PreprocessResult(image=gray, steps=["grayscale"])

    if detect_orientation is not None:
        rotation = detect_orientation(gray) or 0
        if rotation % 360:
            # PIL rotates counter-clockwise, OSD reports the clockwise correction.
            result.image = result.image.rotate(-rotation, expand=True, fillcolor=255)
            result.rotation = rotation % 360
            result.steps.append(f"rotate_{result.rotation}")

    upscaled = upscale_if_small(result.image)
    if upscaled is not result.image:
        result.steps.append("upscale")
    result.image = autocontrast(upscaled)
    result.steps.append("autocontrast")
    result.image = denoise(result.image)
    result.steps.append("denoise")
    # Binarise before deskewing: the white fill added by rotation would otherwise skew Otsu's histogram.
    result.image = binarize(result.image)
    result.steps.append("binarize")
    result.image, result.skew_angle = deskew(result.image)
    if result.skew_angle:
        result.image = result.image.point(lambda v: 255 if v >= 128 else 0)  # drop interpolation greys
        result.steps.append(f"deskew_{result.skew_angle:+.1f}")
    return result
