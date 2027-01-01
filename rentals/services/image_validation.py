"""
Validated image upload utility for equipment photographs.

Uses Pillow to inspect actual decoded image content rather than trusting
the uploaded filename extension or browser-provided MIME type.
"""

from __future__ import annotations

import io
import uuid
from typing import Tuple

from django.core.files.base import ContentFile
from PIL import Image, UnidentifiedImageError

MAX_EQUIPMENT_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_IMAGE_PIXELS = 25_000_000  # Defend against decompression bombs
MIN_IMAGE_DIMENSION = 32
MAX_IMAGE_DIMENSION = 8000

ALLOWED_PILLOW_FORMATS = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
}

Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS


def validate_equipment_photo(uploaded_file) -> Tuple[bool, ContentFile | None, str | None]:
    """
    Validate an uploaded equipment image by size, binary signature, and full decode.

    Returns:
        (is_valid, safe_content_file, error_translation_key)
    """
    if uploaded_file is None:
        return True, None, None

    if uploaded_file.size is None or uploaded_file.size == 0:
        return False, None, "equip_err_photo_empty"

    if uploaded_file.size > MAX_EQUIPMENT_IMAGE_BYTES:
        return False, None, "equip_err_photo_size"

    try:
        uploaded_file.seek(0)
        raw_bytes = uploaded_file.read(MAX_EQUIPMENT_IMAGE_BYTES + 1)
    except Exception:
        return False, None, "equip_err_photo_invalid"

    if not raw_bytes or len(raw_bytes) > MAX_EQUIPMENT_IMAGE_BYTES:
        return False, None, "equip_err_photo_size"

    # First pass: verify image integrity and container format
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            detected_format = (img.format or "").upper()
            width, height = img.size
            img.verify()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return False, None, "equip_err_photo_invalid"

    if detected_format not in ALLOWED_PILLOW_FORMATS:
        return False, None, "equip_err_photo_format"

    if (
        width < MIN_IMAGE_DIMENSION
        or height < MIN_IMAGE_DIMENSION
        or width > MAX_IMAGE_DIMENSION
        or height > MAX_IMAGE_DIMENSION
        or (width * height) > MAX_IMAGE_PIXELS
    ):
        return False, None, "equip_err_photo_invalid"

    # Second pass: force full pixel decode to catch truncated/corrupt payloads
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img_check:
            img_check.load()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        return False, None, "equip_err_photo_invalid"

    safe_ext = ALLOWED_PILLOW_FORMATS[detected_format]
    safe_name = f"{uuid.uuid4().hex}{safe_ext}"
    return True, ContentFile(raw_bytes, name=safe_name), None
