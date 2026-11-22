# -*- coding: utf-8 -*-
"""B adapter entrypoint for the pipeline config (team-0.2).

Identical signature to ``src.evidence.ocr_extractor:extract`` but with the
extended field vocabulary enabled (A's interface decision §8.1) plus the
``objects[]`` / ``relations[]`` structures required by C's B001 contract
(``src.pipeline._check_b001_extract``). Point ``artifact.config.extractor``
at this module to use it:

    "extractor": "src.evidence.ocr_full:extract"
"""

from .ocr_extractor import extract as _extract


def _full(context, read_material, *, ocr=None):
    result = _extract(context, read_material, ocr=ocr, extended=True)
    if result.get("execution_status") == "completed":
        # C's B001 validation requires both collection arrays to be lists even
        # when the unit carries no photos at all.
        result.setdefault("objects", [])
        result.setdefault("relations", [])
    return result


extract = _full
