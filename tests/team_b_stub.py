"""Test double for B's extractor: a deterministic OCR that reads a PNG text chunk.

The real extractor already loops over every ``package_photos`` material and emits
one ``batch_number`` fact per photo, so the only thing a test needs to control is
what each image says. Storing the value in a PNG ``tEXt`` chunk keeps the image a
valid PNG (``get_image_size`` requires the file to end with IEND) while making the
recognised text a property of the image rather than of its position in the list.
"""

from io import BytesIO

from PIL import Image

from src.evidence.ocr_extractor import extract as _extract


def _fake_ocr(image_bytes):
    with Image.open(BytesIO(image_bytes)) as image:
        value = (image.text or {}).get("batch")
    if not value:
        return [], None
    return [[[[0, 0], [1, 0], [1, 1], [0, 1]], "批次号：%s" % value, 0.95]], None


def extract(context, read_material):
    return _extract(context, read_material, ocr=_fake_ocr)
