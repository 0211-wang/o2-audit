"""Deterministic graphics primitives for F05 rules (R025–R030).

The public development set renders package faces synthetically: light paper
background, dark strokes, and crisp geometric marks.  This module recovers the
marks with plain Pillow + pure Python connected components, so it has no
numpy/scipy dependency and stays reproducible in the scoring container.

Nothing here decides a rule; ``team_a`` maps primitives to verdicts so the
rule-specific thresholds stay next to the rule text.

Coordinate system: normalized ``[x0, y0, x1, y1]`` with the origin at the
top-left corner, matching the protocol's bbox convention.
"""

from __future__ import annotations

from collections import deque

try:  # Pillow is a declared dependency; the import error is explicit if missing.
    from PIL import Image
except Exception:  # pragma: no cover - only in broken environments
    Image = None

DARK_THRESHOLD = 150
"""Grayscale cut for a "printed mark" pixel (paper is ~235-250)."""

MIN_COMPONENT_AREA = 24
"""Below this a component is anti-aliasing noise, not a mark."""

MAX_ANALYSIS_WIDTH = 720
"""Downscale so connected components stay fast on large packaging photos."""

HOLE_MIN_AREA = 40
"""A hole must cover enough pixels to be a real interior, not a stroke gap."""

TRIANGLE_HOLE_FILL = (0.35, 0.62)
CIRCLE_HOLE_FILL = (0.68, 0.88)
SQUARE_HOLE_FILL = (0.88, 1.01)

SOLID_ROUND_FILL = 0.60
"""A filled dot fills this share of its bbox (circle ~0.78)."""

COLOR_SPREAD = 60
"""Channel spread above which a pixel counts as ink even when it is bright.

R028 needs colour dots: a yellow dot is not *dark* (luma ≈ 200) but it is
clearly separated from the near-neutral print, so saturation is the second
ink test.
"""


def _is_ink(red, green, blue):
    luma = (red * 299 + green * 587 + blue * 114) // 1000
    if luma < DARK_THRESHOLD:
        return True
    return max(red, green, blue) - min(red, green, blue) > COLOR_SPREAD


def analyze(path):
    """Return detected primitives for one image, or ``None`` if unreadable."""
    if Image is None or not path:
        return None
    try:
        with Image.open(path) as handle:
            image = handle.convert("RGB")
            width, height = image.size
            if width <= 0 or height <= 0:
                return None
            if width > MAX_ANALYSIS_WIDTH:
                ratio = MAX_ANALYSIS_WIDTH / float(width)
                image = image.resize(
                    (MAX_ANALYSIS_WIDTH, max(1, int(round(height * ratio)))),
                    Image.LANCZOS if hasattr(Image, "LANCZOS") else Image.BILINEAR,
                )
            width, height = image.size
            rgb = image.tobytes()
            gray = image.convert("L").tobytes()
    except Exception:
        return None

    mask = bytearray(width * height)
    for index in range(width * height):
        base = index * 3
        if _is_ink(rgb[base], rgb[base + 1], rgb[base + 2]):
            mask[index] = 1
    components = _components(mask, width, height)
    marks = []
    for component in components:
        described = _describe_component(mask, width, height, component)
        if described is not None:
            marks.append(described)
    return {"width": width, "height": height, "marks": marks, "rgb": rgb}


def marks_of(result, kind=None, min_box=0):
    """Filter marks by kind and minimum bbox side (in pixels)."""
    if not result:
        return []
    marks = result.get("marks") or []
    if kind is not None:
        marks = [mark for mark in marks if mark["kind"] == kind]
    if min_box:
        marks = [mark for mark in marks if min(mark["box"][0], mark["box"][1]) >= min_box]
    return marks


def center(mark):
    """Pixel centre of a mark's bbox as ``(x, y)`` floats."""
    x0, y0, x1, y1 = mark["pixels"]
    return ((x0 + x1) / 2.0, (y0 + y1) / 2.0)


def hole_contains(mark, x, y):
    """True when pixel ``(x, y)`` falls in the mark's enclosed interior.

    The hole mask marks only *background* pixels, so a dot drawn inside a ring
    is not part of it. Fill each row between its leftmost and rightmost hole
    pixel instead: the interior of a ring is contiguous per row, so enclosed
    symbols (the dot of a triangle mark) map back inside the interior.
    """
    mask = mark.get("hole_mask")
    box = mark.get("hole_local_box")
    if not mask or not box:
        return False
    hx0, hy0, hx1, hy1 = box
    px, py = int(round(x)), int(round(y))
    if not (hx0 <= px <= hx1 and hy0 <= py <= hy1):
        return False
    row_w = hx1 - hx0 + 1
    base = (py - hy0) * row_w
    left = right = None
    for offset in range(row_w):
        if mask[base + offset]:
            if left is None:
                left = offset
            right = offset
    if left is None:
        return False
    return left <= px - hx0 <= right


def inside(mark, x, y):
    """True when pixel ``(x, y)`` falls inside a mark's outer bbox."""
    x0, y0, x1, y1 = mark["pixels"]
    return x0 <= x <= x1 and y0 <= y <= y1


def mean_color(result, mark):
    """Mean RGB of the darkest pixels inside a mark's bbox (``None`` if no data)."""
    if not result or not result.get("rgb") or not mark:
        return None
    width = result["width"]
    rgb = result["rgb"]
    x0, y0, x1, y1 = mark["pixels"]
    totals = [0, 0, 0]
    count = 0
    for y in range(y0, y1 + 1):
        base = (y * width + x0) * 3
        for x in range(x0, x1 + 1):
            offset = base + (x - x0) * 3
            red, green, blue = rgb[offset], rgb[offset + 1], rgb[offset + 2]
            if _is_ink(red, green, blue):
                totals[0] += red
                totals[1] += green
                totals[2] += blue
                count += 1
    if not count:
        return None
    return tuple(int(round(value / float(count))) for value in totals)


def color_name(rgb):
    """Coarse colour bucket for R028 (blue / yellow / gray / other)."""
    if not rgb:
        return "unknown"
    red, green, blue = rgb
    spread = max(rgb) - min(rgb)
    if spread <= 24:
        return "gray"
    if blue >= 110 and blue - red >= 40 and blue - green >= 20:
        return "blue"
    if red >= 150 and green >= 130 and red - blue >= 60:
        return "yellow"
    return "other"


def _components(mask, width, height):
    """Connected components over a binary mask (8-connectivity, run-length runs)."""
    parent = {}

    def find(node):
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    def union(left, right):
        left_root, right_root = find(left), find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    runs = []
    previous = []
    for y in range(height):
        base = y * width
        x = 0
        current = []
        while x < width:
            if mask[base + x]:
                start = x
                while x < width and mask[base + x]:
                    x += 1
                run_id = len(runs)
                runs.append((y, start, x - 1))
                parent[run_id] = run_id
                current.append((start, x - 1, run_id))
                for prev_start, prev_end, prev_id in previous:
                    if prev_end >= start and prev_start <= x - 1:
                        union(prev_id, run_id)
            else:
                x += 1
        previous = current

    grouped = {}
    for run_id, (y, start, end) in enumerate(runs):
        root = find(run_id)
        entry = grouped.setdefault(
            root, {"area": 0, "x0": width, "y0": height, "x1": -1, "y1": -1}
        )
        entry["area"] += end - start + 1
        entry["x0"] = min(entry["x0"], start)
        entry["x1"] = max(entry["x1"], end)
        entry["y0"] = min(entry["y0"], y)
        entry["y1"] = max(entry["y1"], y)

    components = [entry for entry in grouped.values() if entry["area"] >= MIN_COMPONENT_AREA]
    return components


def _describe_component(mask, width, height, component):
    x0, y0, x1, y1 = component["x0"], component["y0"], component["x1"], component["y1"]
    box_w, box_h = x1 - x0 + 1, y1 - y0 + 1
    box_area = float(box_w * box_h)
    fill = component["area"] / box_area if box_area else 0.0
    hole = _interior(mask, width, height, x0, y0, x1, y1)
    mark = {
        "bbox": [_norm(x0, width), _norm(y0, height), _norm(x1 + 1, width), _norm(y1 + 1, height)],
        "pixels": [x0, y0, x1, y1],
        "area": component["area"],
        "box": [box_w, box_h],
        "fill": round(fill, 3),
        "kind": "unknown",
        "hole_fill": None,
        "hole_pixels": None,
        "hole_bbox": None,
    }
    if hole is None:
        if _looks_solid(box_w, box_h, fill):
            mark["kind"] = "solid"
        elif _looks_star(box_w, box_h, fill):
            mark["kind"] = "star"
        else:
            mark["kind"] = "glyph"
        return mark

    hole_area, hole_mask, hole_box = hole
    hole_w, hole_h = hole_box[2] - hole_box[0] + 1, hole_box[3] - hole_box[1] + 1
    hole_fill = hole_area / float(hole_w * hole_h) if hole_w * hole_h else 0.0
    mark["hole_fill"] = round(hole_fill, 3)
    mark["hole_mask"] = hole_mask
    mark["hole_local_box"] = hole_box
    mark["hole_bbox"] = [
        _norm(hole_box[0], width),
        _norm(hole_box[1], height),
        _norm(hole_box[2] + 1, width),
        _norm(hole_box[3] + 1, height),
    ]
    if TRIANGLE_HOLE_FILL[0] <= hole_fill <= TRIANGLE_HOLE_FILL[1]:
        mark["kind"] = "triangle_ring"
    elif CIRCLE_HOLE_FILL[0] <= hole_fill <= CIRCLE_HOLE_FILL[1]:
        mark["kind"] = "circle_ring"
    elif SQUARE_HOLE_FILL[0] <= hole_fill <= SQUARE_HOLE_FILL[1]:
        mark["kind"] = "square_ring"
    else:
        mark["kind"] = "ring"
    return mark


def _interior(mask, width, height, x0, y0, x1, y1):
    """Flood background from the bbox border; leftover background is the hole.

    Returns ``(area, pixels, (hx0, hy0, hx1, hy1))`` in absolute coordinates or
    ``None`` when the component has no enclosed background region.
    """
    local_w = x1 - x0 + 1
    local_h = y1 - y0 + 1
    if local_w < 3 or local_h < 3:
        return None
    outside = bytearray(local_w * local_h)
    queue = deque()

    def visit(x, y):
        position = y * local_w + x
        if outside[position] or mask[(y0 + y) * width + x0 + x]:
            return
        outside[position] = 1
        queue.append((x, y))

    for x in range(local_w):
        visit(x, 0)
        visit(x, local_h - 1)
    for y in range(local_h):
        visit(0, y)
        visit(local_w - 1, y)
    while queue:
        x, y = queue.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < local_w and 0 <= ny < local_h:
                visit(nx, ny)

    hole_area = 0
    hx0, hy0, hx1, hy1 = local_w, local_h, -1, -1
    for y in range(local_h):
        row = y * local_w
        for x in range(local_w):
            position = row + x
            if outside[position] or mask[(y0 + y) * width + x0 + x]:
                continue
            hole_area += 1
            hx0 = min(hx0, x)
            hx1 = max(hx1, x)
            hy0 = min(hy0, y)
            hy1 = max(hy1, y)
    if hole_area < HOLE_MIN_AREA:
        return None
    hole_w = hx1 - hx0 + 1
    hole_h = hy1 - hy0 + 1
    hole_mask = bytearray(hole_w * hole_h)
    for y in range(hy0, hy1 + 1):
        for x in range(hx0, hx1 + 1):
            if not outside[y * local_w + x] and not mask[(y0 + y) * width + x0 + x]:
                hole_mask[(y - hy0) * hole_w + (x - hx0)] = 1
    return hole_area, hole_mask, (x0 + hx0, y0 + hy0, x0 + hx1, y0 + hy1)


def _looks_solid(box_w, box_h, fill):
    if fill < SOLID_ROUND_FILL:
        return False
    aspect = box_w / float(box_h) if box_h else 0.0
    return 0.60 <= aspect <= 1.67


def _looks_star(box_w, box_h, fill):
    aspect = box_w / float(box_h) if box_h else 0.0
    return 0.30 <= fill <= 0.62 and 0.60 <= aspect <= 1.67


def _norm(value, total):
    return round(value / float(total), 6) if total else 0.0


def ink_fraction(path, x0, y0, x1, y1):
    """归一化矩形内的墨迹覆盖率（0~1），用于识别斜纹格；失败返回 None。

    坐标系与 ``analyze`` 一致（归一化 bbox），坐标缩放不变，因此在原始
    分辨率上直接采样即可；斜纹格约 0.11、空白格约 0.015、黑点格约 0.01。
    """
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            width, height = im.size
            px0 = max(0, int(x0 * width))
            py0 = max(0, int(y0 * height))
            px1 = min(width, max(px0 + 1, int(x1 * width)))
            py1 = min(height, max(py0 + 1, int(y1 * height)))
            dark = 0
            total = (px1 - px0) * (py1 - py0)
            for y in range(py0, py1):
                for x in range(px0, px1):
                    red, green, blue = im.getpixel((x, y))
                    if _is_ink(red, green, blue):
                        dark += 1
            return dark / float(total) if total else None
    except Exception:
        return None


def describe(path):  # pragma: no cover - debugging helper
    result = analyze(path)
    if result is None:
        return "unreadable"
    lines = []
    for mark in result["marks"]:
        if mark["kind"] == "glyph":
            continue
        lines.append(
            "%s bbox=%s area=%d fill=%.2f hole=%s"
            % (mark["kind"], mark["bbox"], mark["area"], mark["fill"], mark["hole_fill"])
        )
    return "\n".join(lines) or "no marks"


if __name__ == "__main__":  # pragma: no cover
    import sys

    print(describe(sys.argv[1]))
