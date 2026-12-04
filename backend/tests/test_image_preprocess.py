"""Image preprocessing (pure Pillow/numpy; no Tesseract needed)."""

from __future__ import annotations

import numpy as np
import pytest
from PIL import Image

from app.ingestion.image_preprocess import (
    MIN_TEXT_WIDTH,
    autocontrast,
    binarize,
    denoise,
    estimate_skew,
    otsu_threshold,
    preprocess,
    to_grayscale,
    upscale_if_small,
)
from tests.factories import degrade, render_text_image


def test_grayscale_handles_rgba_and_16bit() -> None:
    rgba = Image.new("RGBA", (10, 10), (255, 0, 0, 0))  # fully transparent -> flattened on white
    assert to_grayscale(rgba).mode == "L"
    assert np.asarray(to_grayscale(rgba)).min() == 255
    sixteen = Image.fromarray(np.array([[0, 65535]], dtype=np.uint16))
    gray = np.asarray(to_grayscale(sixteen))
    assert gray.dtype == np.uint8 and gray.min() == 0 and gray.max() == 255


def test_upscale_only_small_images() -> None:
    small = Image.new("L", (400, 300), 255)
    big = Image.new("L", (MIN_TEXT_WIDTH + 10, 300), 255)
    assert upscale_if_small(small).width == 1200  # capped at 3x
    assert upscale_if_small(big) is big


def test_otsu_splits_bimodal_histogram() -> None:
    array = np.concatenate([np.full(500, 40), np.full(500, 200)]).astype(np.uint8)
    assert 40 <= otsu_threshold(array) < 200


def test_binarize_outputs_two_levels() -> None:
    out = np.asarray(binarize(degrade(render_text_image(["Total 247.50"], width=600))))
    assert set(np.unique(out)) <= {0, 255}


def test_autocontrast_stretches_low_contrast() -> None:
    flat = Image.fromarray(np.tile(np.array([100, 150], dtype=np.uint8), (20, 20)))
    stretched = np.asarray(autocontrast(flat))
    assert stretched.min() < 50 and stretched.max() > 200


def test_denoise_removes_salt_and_pepper() -> None:
    array = np.full((50, 50), 255, dtype=np.uint8)
    array[10, 10] = array[30, 40] = 0
    assert np.asarray(denoise(Image.fromarray(array))).min() == 255


@pytest.mark.parametrize("angle", [3.0, -2.0])
def test_estimate_skew_recovers_rotation(angle: float) -> None:
    skewed = render_text_image().rotate(angle, expand=True, fillcolor=255)
    assert estimate_skew(skewed) == pytest.approx(-angle, abs=0.5)


def test_pipeline_records_steps_and_applies_orientation() -> None:
    upright = render_text_image(width=800)
    assert upright.height > upright.width
    result = preprocess(upright.rotate(90, expand=True, fillcolor=255), detect_orientation=lambda _: 90)
    assert result.rotation == 90
    assert result.image.height > result.image.width  # portrait again
    assert result.steps[0] == "grayscale"
    assert {"rotate_90", "upscale", "autocontrast", "denoise", "binarize"} <= set(result.steps)


def test_deskew_fill_does_not_break_binarization() -> None:
    # Regression: white rotation fill used to dominate Otsu and turn half of a noisy page black.
    noisy = degrade(render_text_image().rotate(2, expand=True, fillcolor=255), noise=30, contrast=0.35)
    result = preprocess(noisy)
    assert any(step.startswith("deskew") for step in result.steps)
    ink = (np.asarray(result.image) == 0).mean()
    assert 0.005 < ink < 0.15
    assert set(np.unique(np.asarray(result.image))) <= {0, 255}


def test_pipeline_without_orientation_detector() -> None:
    result = preprocess(render_text_image(width=1800))
    assert result.rotation == 0 and "upscale" not in result.steps
