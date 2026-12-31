"""Writer of plain (CF=0) scale layer blocks with road lines, type 0x16: the roads of the map at 1 km and coarser.

Layout: docs/carindb/01-architecture.md 4.4, "scale layers", and 02-geo.md 8.4. The block has no areas and no place names:

  S0  categories, u8 code, u8 draw flag, u16 first record; one area category without records, the line categories, the end
  S1  areas: the terminator only
  S2  lines, 16 bytes: name, first vertex, u32 length in metres, end of section 4, form of way, first e5 record, country
  S3  vertices, u16 x, y from the south-west corner in steps of 64 CARIN units
  e5  names, u16 text, u8 2, u8 0

The u32 at S2 +4 is the length in metres: on the GB CD 21462 it is within 1 % of the length of the vertices for most of 431
sampled lines longer than 300 m (median ratio 1.001).
"""
from __future__ import annotations

import struct
from math import cos, hypot, radians
from typing import List, NamedTuple, Optional, Sequence, Tuple

from carin.parser.iso import to_wgs84

SCALE_LAYER = 0x16
SHIFT = 6                              # a vertex step is 64 CARIN units
STEP = 1 << SHIFT
PROLOGUE = 52
AREA_CATEGORY = 3                      # green space; here only an empty area category in front of the lines
MAIN_ROAD, ROAD = 0x69, 0x6A           # line categories (02-geo.md 8.4): the road classes of the 1 km map
METRES_PER_DEGREE = 111_320.0

Box = Tuple[int, int, int, int]
Point = Tuple[int, int]


class Line(NamedTuple):
    category: int                      # MAIN_ROAD, ROAD, or another line category
    label: Optional[str]               # road number, as it is stored (lower case)
    form: int                          # form of way of the road segment, 03-road-network.md 6.7
    points: Tuple[Point, ...]          # CARIN units, inside the box of the block


def clip_leg(a: Point, b: Point, box: Box) -> Optional[Tuple[Point, Point]]:
    """The part of the straight line a -> b inside `box` (Liang-Barsky), None if there is none."""
    t0, t1 = 0.0, 1.0
    x0, y0, x1, y1 = box
    for p, q in ((a[0] - b[0], a[0] - x0), (b[0] - a[0], x1 - a[0]), (a[1] - b[1], a[1] - y0), (b[1] - a[1], y1 - a[1])):
        if p == 0:
            if q < 0:
                return None
        elif p < 0:
            t0 = max(t0, q / p)
        else:
            t1 = min(t1, q / p)
    if t0 >= t1:
        return None
    at = [(round(a[0] + t * (b[0] - a[0])), round(a[1] + t * (b[1] - a[1]))) for t in (t0, t1)]
    return at[0], at[1]


def clip_line(points: Sequence[Point], box: Box) -> List[Tuple[Point, ...]]:
    """The parts of a polyline inside `box`."""
    parts: List[List[Point]] = []
    for a, b in zip(points, points[1:]):
        leg = clip_leg(a, b, box)
        if leg is None:
            continue
        if parts and parts[-1][-1] == leg[0] == a:             # goes on where the last leg ended
            parts[-1].append(leg[1])
        else:
            parts.append(list(leg))
    return [tuple(p) for p in parts]


def _metres(points: Sequence[Point]) -> int:
    degrees = [to_wgs84(*p) for p in points]
    k = cos(radians(degrees[0][1]))
    return round(METRES_PER_DEGREE * sum(hypot((b[0] - a[0]) * k, b[1] - a[1]) for a, b in zip(degrees, degrees[1:])))


def build_scale_layer(box: Box, lines: Sequence[Line], country_id: int) -> bytes:
    """The bytes of the block, not padded, with BLOCK_ID 0 (carin.serializer.database fills it in)."""
    x0, y0, x1, y1 = box
    if max(x1 - x0, y1 - y0) >> SHIFT > 0xFFFF:
        raise ValueError(f"a box of {x1 - x0} x {y1 - y0} units is too large for u16 vertices")
    for line in lines:
        if len(line.points) < 2 or not all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in line.points):
            raise ValueError("a line needs two points or more, all inside the box")
    lines = sorted(lines, key=lambda l: (l.category, len(l.points)))
    categories = sorted({l.category for l in lines})
    labels = [l.label for l in lines if l.label]
    vertices = sum(len(l.points) for l in lines)

    s0 = PROLOGUE
    s1 = s0 + 4 * (len(categories) + 2)                         # + the area category and the terminator
    s2 = s1 + 20
    s3 = s2 + 16 * (len(lines) + 1)
    e5 = s3 + 4 * vertices
    text = e5 + 4 * len(labels)
    blob, text_at = bytearray(), {}
    for label in labels:
        if label not in text_at:
            text_at[label] = text + len(blob)
            blob += label.encode("latin-1") + b"\0"
    if text + len(blob) > 0xFFFF:
        raise ValueError(f"{len(lines)} lines with {vertices} vertices do not fit in one block of 64 KiB: use smaller boxes")

    first = {c: next(i for i, l in enumerate(lines) if l.category == c) for c in categories}
    out = bytearray(struct.pack(">IHBB", 0, SCALE_LAYER, 0, 0))
    out += struct.pack(">12H", s0, len(categories) + 1, s1, 0, s2, len(lines), s3, vertices, 0, 0, e5, len(labels))
    out += struct.pack(">4iHH", *box, 1, SHIFT)                 # 1 = vertices of 4 bytes
    out += struct.pack(">BBH", AREA_CATEGORY, 0, s1)
    out += b"".join(struct.pack(">BBH", c, 1, s2 + 16 * first[c]) for c in categories)
    out += struct.pack(">BBH", 0, 0, s2 + 16 * len(lines))
    out += struct.pack(">HHIiiHH", 0, s3, 0, 0, 0, 0, e5)
    records, points, names = bytearray(), bytearray(), bytearray()
    for line in lines:
        records += struct.pack(">HHIHHHH", text_at.get(line.label, 0), s3 + len(points), max(1, _metres(line.points)),
                               e5, line.form, e5 + len(names), country_id)
        points += b"".join(struct.pack(">HH", (x - x0) // STEP, (y - y0) // STEP) for x, y in line.points)
        if line.label:
            names += struct.pack(">HBB", text_at[line.label], 2, 0)
    records += struct.pack(">HHIHHHH", 0, s3 + len(points), 0, e5, 0, e5 + len(names), 0)
    return bytes(out + records + points + names + blob)
