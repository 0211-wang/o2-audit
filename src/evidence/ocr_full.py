# -*- coding: utf-8 -*-
"""B adapter entrypoint for the pipeline config (team-0.2).

Identical signature to ``src.evidence.ocr_extractor:extract`` but with the
extended field/relation vocabulary enabled (A's interface decision §8.1).
Point ``artifact.config.extractor`` at this module to use it:

    "extractor": "src.evidence.ocr_full:extract"
"""

from functools import partial

from .ocr_extractor import extract as _extract

extract = partial(_extract, extended=True)
