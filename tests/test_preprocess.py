"""Receipt image preprocessing tests."""

from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image, ImageDraw

from ocr.preprocess import (
    UnreadableImage,
    adaptive_threshold,
    preprocess_receipt_image,
    save_temp_png,
)


def _receipt_like_image(width: int = 600, height: int = 900) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    for index in range(8):
        y = 80 + index * 70
        draw.rectangle((60, y, width - 60, y + 18), fill=(30, 30, 30))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def test_preprocess_binarizes_and_resizes() -> None:
    processed = preprocess_receipt_image(_receipt_like_image(), max_dimension=400)
    assert processed.grayscale.mode == "L"
    assert processed.binary.mode == "L"
    assert max(processed.width, processed.height) <= 400
    values = set(np.asarray(processed.binary).ravel().tolist())
    assert values <= {0, 255}
    assert 0 in values and 255 in values


def test_adaptive_threshold_is_two_dimensional_only() -> None:
    with pytest.raises(ValueError):
        adaptive_threshold(np.zeros((3, 3, 3), dtype=np.uint8))
    values = adaptive_threshold(np.full((10, 10), 128, dtype=np.uint8))
    assert set(values.ravel().tolist()) <= {0, 255}


def test_exif_orientation_is_applied() -> None:
    image = Image.new("RGB", (200, 100), "white")
    exif = Image.Exif()
    exif[274] = 6
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    processed = preprocess_receipt_image(buffer.getvalue(), max_dimension=500)
    assert processed.width < processed.height


def test_invalid_image_raises() -> None:
    with pytest.raises(UnreadableImage):
        preprocess_receipt_image(b"not an image")
    with pytest.raises(UnreadableImage):
        preprocess_receipt_image(b"")


def test_save_temp_png(tmp_path) -> None:
    image = Image.new("L", (20, 10), 0)
    path = save_temp_png(image)
    try:
        assert path.exists()
        assert path.suffix == ".png"
        with Image.open(path) as loaded:
            assert loaded.size == (20, 10)
    finally:
        path.unlink(missing_ok=True)
