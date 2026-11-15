"""Inspect package images and normalize coordinates with Pillow."""

import warnings
from io import BytesIO

from PIL import Image


_PNG_END = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def get_image_size(image_bytes: bytes) -> tuple[int, int] | None:
    """Return the dimensions of a PNG or JPEG that fully decodes."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(image_bytes), formats=("PNG", "JPEG")) as image:
                # Pillow's PNG verification stops before the IEND checksum.
                if image.format == "PNG" and not image_bytes.endswith(_PNG_END):
                    return None
                image.verify()
            # verify() checks the container. Pixel decoding also catches truncated JPEGs.
            with Image.open(BytesIO(image_bytes), formats=("PNG", "JPEG")) as image:
                image.load()
                return image.size
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return None


def pixel_bbox_to_normalized(
    pixel_bbox: list[int | float],
    img_width: int,
    img_height: int,
) -> list[float]:
    """Convert pixel coordinates to normalized coordinates."""
    x1, y1, x2, y2 = pixel_bbox
    return [
        round(x1 / img_width, 4),
        round(y1 / img_height, 4),
        round(x2 / img_width, 4),
        round(y2 / img_height, 4),
    ]


def is_valid_image(image_bytes: bytes) -> bool:
    return get_image_size(image_bytes) is not None
