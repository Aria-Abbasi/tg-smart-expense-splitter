"""Pillow and NumPy receipt image preprocessing."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_PIXELS = 40_000_000


class UnreadableImage(ValueError):
    """Raised when uploaded bytes cannot be decoded as an image."""


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    grayscale: Image.Image
    binary: Image.Image
    width: int
    height: int


def adaptive_threshold(
    grayscale: np.ndarray, *, block_size: int = 31, offset: int = 10
) -> np.ndarray:
    """Binarize a grayscale array with a mean-adaptive integral-image threshold."""

    if grayscale.ndim != 2:
        raise ValueError("Expected a two-dimensional grayscale array")
    if grayscale.size == 0:
        raise ValueError("Image is empty")
    size = max(3, block_size | 1)
    radius = size // 2
    values = grayscale.astype(np.int64)
    padded = np.pad(values, ((radius, radius), (radius, radius)), mode="edge")
    integral = np.zeros((padded.shape[0] + 1, padded.shape[1] + 1), dtype=np.int64)
    integral[1:, 1:] = padded.cumsum(axis=0).cumsum(axis=1)

    height, width = values.shape
    y = np.arange(height)[:, None]
    x = np.arange(width)[None, :]
    window_sum = (
        integral[y + size, x + size]
        - integral[y, x + size]
        - integral[y + size, x]
        + integral[y, x]
    )
    mean = window_sum / (size * size)
    return np.where(values > mean - offset, 255, 0).astype(np.uint8)


def preprocess_receipt_image(data: bytes, max_dimension: int = 1800) -> ProcessedImage:
    """Decode, orient, normalize, downscale, and binarize a receipt image."""

    if not data:
        raise UnreadableImage("Image payload is empty")
    if max_dimension < 64:
        raise ValueError("max_dimension is too small")
    try:
        image = Image.open(BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise UnreadableImage("Unsupported or corrupt image") from exc
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise UnreadableImage("Image dimensions are too large")
    try:
        transposed = ImageOps.exif_transpose(image)
    except OSError as exc:
        raise UnreadableImage("Image orientation data is invalid") from exc
    grayscale = transposed.convert("L")
    if max(grayscale.size) > max_dimension:
        grayscale.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
    grayscale = ImageOps.autocontrast(grayscale, cutoff=1)
    array = np.asarray(grayscale, dtype=np.uint8)
    binary_array = adaptive_threshold(array)
    binary = Image.fromarray(binary_array, mode="L")
    return ProcessedImage(
        grayscale=grayscale,
        binary=binary,
        width=grayscale.width,
        height=grayscale.height,
    )


def save_temp_png(image: Image.Image) -> Path:
    """Write an image to a private temporary PNG and return its path."""

    descriptor, name = tempfile.mkstemp(prefix="receipt-", suffix=".png")
    os.close(descriptor)
    path = Path(name)
    try:
        image.save(path, format="PNG", optimize=True)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
