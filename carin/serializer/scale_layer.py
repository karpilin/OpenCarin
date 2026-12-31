"""Writer of plain (CF=0) scale layer blocks: the map from 1 km up, and the ground of the finer scales.

There are six types, each with its own vertex step. The software takes one of them per scale: 0x16 up to 1 km, 0x15 at 2 and
5 km, 0x1C at 10 km, 0x14 at 20 and 50 km, 0x1D at 100 and 200 km, 0x1E above; a 0x16 layer alone is used for coarser scales as
well, see `carin.serializer.database`. Layout: docs/carindb/01-architecture.md 4.4, "scale layers", and 02-geo.md 8.4.

  S0  categories, u8 code, u8 0 area / 1 line, u16 first record; then a closing record
  S1  areas, 20 bytes: name, first vertex, u32 size, label point as 2 x i32, 0, first name record; then a closing record
  S2  lines, 16 bytes: name, first vertex, u32 length in metres, end of section 4, form of way, first name record, country;
      then a closing record
  S3  vertices, u16 x, y from the south-west corner in vertex steps
  S4  not written
  S5  names, u16 text, u8 language, u8 flags

Rules kept, all from CD 21462 (43,861 areas compared):

- The closing record of S0 names the closing record of the last section used: that of the lines, or that of the areas when the
  tile has no lines. A tile with areas only whose S0 ended behind that record gave processor exceptions in the emulator.
- A section without records is {0, 0} and has no closing record. (A tile with nothing in it keeps the closing record of S1,
  because S0 needs one to name.)
- An area is one ring, clockwise, not closed, without holes. The size is that of the whole area in square metres, before it was
  cut at the tile (`size_field`). The software draws the largest first, so a pond stays visible in a wood by being smaller; of two
  names that are too near to each other it drops the one with the smaller size.
- Inside a category records go up by size, or by length.
- A built-up area with one vertex is a name without ground: the way to write the name of a place.
- The name of a road is its number, with language 0 and flag 0x10; without them the software draws no road sign.

The u32 at S2 +4 is the length in metres: on CD 21462 it is within 1 % of the length of the vertices for most of 431
sampled lines longer than 300 m (median ratio 1.001).
"""
from __future__ import annotations

import struct
from itertools import groupby
from math import cos, hypot, isqrt, radians
from typing import List, NamedTuple, Optional, Sequence, Tuple, Union

from carin.parser.iso import to_wgs84

SHIFTS = {0x16: 6, 0x15: 7, 0x1C: 8, 0x14: 9, 0x1D: 10, 0x1E: 11}      # block type -> a vertex step is 1 << shift CARIN units
PROLOGUE = 52
CATEGORY, AREA, LINE, VERTEX, NAME = 4, 20, 16, 4, 4                    # record sizes
# areas: water, green space, built-up, grounds of an own use (golf, sports, industry, cemetery), island
WATER, GREEN, BUILT_UP, SITE, ISLAND = 0x01, 0x03, 0x05, 0x06, 0x08
RIVER, RAILWAY, BORDER, MOTORWAY, MAIN_ROAD, ROAD = 0x65, 0x66, 0x67, 0x68, 0x69, 0x6A      # lines
AREA_ORDER = (GREEN, BUILT_UP, SITE, ISLAND, WATER)                     # of the categories in S0
LINE_ORDER = (RAILWAY, RIVER, BORDER, MOTORWAY, MAIN_ROAD, ROAD)
ROADS = (MOTORWAY, MAIN_ROAD, ROAD)                                     # carry a number and a country
ROAD_NUMBER = (0, 0x10)                                                 # language and flags of a road number
ENGLISH = 2                                                             # language of the other names, flags 0
LARGE_AREA = 1 << 30                                                    # m2; `size_field` packs sizes from here on
MAX_OFFSET = 0xFFFF                                                     # offsets in a block are u16
USUAL_LIMIT = 0x4000                                                    # no block of CD 21462 has more bytes, unpacked
METRES_PER_DEGREE = 111_320.0

Box = Tuple[int, int, int, int]
Point = Tuple[int, int]


class BlockTooLarge(ValueError):
    """The features do not fit in one block; smaller tiles are needed."""


class Area(NamedTuple):
    category: int                      # WATER to ISLAND
    label: Optional[str]               # as it is stored (lower case)
    size: float                        # m2 of the whole area, not of the part in this tile
    at: Point                          # of the label, CARIN units; the same in every tile with a part, can lie outside the box
    points: Tuple[Point, ...]          # CARIN units, inside the box: a ring without its first point repeated, or one point


class Line(NamedTuple):
    category: int                      # RIVER to ROAD
    label: Optional[str]               # road number or name, as it is stored (lower case)
    form: int                          # form of way of a road segment, 03-road-network.md 6.7; 0 for other lines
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


def size_field(square_metres: float) -> int:
    """The u32 at S1 +4: square metres, from 2^30 on 2^30 + the root of the rest."""
    whole = round(square_metres)
    return max(1, whole) if whole < LARGE_AREA else LARGE_AREA + isqrt(whole - LARGE_AREA)


def _ring(area: Area, points: Tuple[Point, ...]) -> Tuple[Point, ...]:
    """The vertices of an area, clockwise."""
    if len(points) == 1 and area.category == BUILT_UP:
        return points
    if len(set(points)) < 3 or points[0] == points[-1]:
        raise ValueError("an area needs three vertices or more and no closing one; only the name of a place has a single vertex")
    twice = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1]))
    return points if twice <= 0 else points[::-1]


def build_scale_layer(block_type: int, box: Box, areas: Sequence[Area], lines: Sequence[Line], country_id: int, *,
                      language: int = ENGLISH, limit: int = MAX_OFFSET) -> bytes:
    """The bytes of the block, not padded, with BLOCK_ID 0 (carin.serializer.database fills it in).

    `language` is that of all names but road numbers. BlockTooLarge is raised when the block needs more than `limit` bytes.
    """
    if block_type not in SHIFTS:
        raise ValueError(f"{block_type:#04x} is no scale layer")
    shift = SHIFTS[block_type]
    x0, y0, x1, y1 = box
    if max(x1 - x0, y1 - y0) >> shift > 0xFFFF:
        raise ValueError(f"a box of {x1 - x0} x {y1 - y0} units is too large for u16 vertices")
    for features, order in ((areas, AREA_ORDER), (lines, LINE_ORDER)):
        for f in features:
            if f.category not in order:
                raise ValueError(f"no category {f.category:#04x} of {'areas' if order is AREA_ORDER else 'lines'}")
            if not all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in f.points):
                raise ValueError("a vertex is not inside the box")
    if any(len(line.points) < 2 for line in lines):
        raise ValueError("a line needs two points or more")
    steps = lambda f: tuple(((x - x0) >> shift, (y - y0) >> shift) for x, y in f.points)
    first = sorted(((a, size_field(a.size), _ring(a, steps(a))) for a in areas),
                   key=lambda r: (AREA_ORDER.index(r[0].category), r[1]))
    second = sorted(((l, max(1, _metres(l.points)), steps(l)) for l in lines),
                    key=lambda r: (LINE_ORDER.index(r[0].category), r[1]))
    both: List[Tuple[Union[Area, Line], int, Tuple[Point, ...]]] = first + second
    labels = [f.label for f, _, _ in both if f.label]
    vertices = sum(len(points) for _, _, points in both)

    # (code, draw flag, number of the first record of the category)
    groups = [(code, flag, next(group)[0]) for flag, records in ((0, first), (1, second))
              for code, group in groupby(enumerate(records), key=lambda r: r[1][0].category)]
    s1 = PROLOGUE + CATEGORY * (len(groups) + 1)
    s2 = s1 + (AREA * (len(first) + 1) if first or not second else 0)
    s3 = s2 + (LINE * (len(second) + 1) if second else 0)
    s5 = s3 + VERTEX * vertices
    text = s5 + NAME * len(labels)
    blob, text_at = bytearray(), {}
    for label in labels:
        if label not in text_at:
            text_at[label] = text + len(blob)
            blob += label.encode("latin-1") + b"\0"
    if text + len(blob) > min(limit, MAX_OFFSET):
        raise BlockTooLarge(f"{len(first)} areas and {len(second)} lines with {vertices} vertices need {text + len(blob)} bytes, "
                            f"more than {min(limit, MAX_OFFSET)}: use smaller boxes")

    section = lambda at, count: (at, count) if count else (0, 0)
    out = bytearray(struct.pack(">IHBB", 0, block_type, 0, 0))
    out += struct.pack(">12H", PROLOGUE, len(groups), *section(s1, len(first)), *section(s2, len(second)), s3, vertices,
                       0, 0, *section(s5, len(labels)))
    out += struct.pack(">4iHH", *box, 1, shift)                 # 1 = vertices of 4 bytes
    record_at = lambda flag, i: s2 + LINE * i if flag else s1 + AREA * i
    out += b"".join(struct.pack(">BBH", code, flag, record_at(flag, i)) for code, flag, i in groups)
    out += struct.pack(">BBH", 0, 0, record_at(1, len(second)) if second else record_at(0, len(first)))
    vertex, name, names = s3, s5, bytearray()
    for i, (f, size, points) in enumerate(both):
        if i < len(first):
            out += struct.pack(">HHIiiHH", text_at.get(f.label, 0), vertex, size, *f.at, 0, name)
        else:
            out += struct.pack(">HHIHHHH", text_at.get(f.label, 0), vertex, size, s5, f.form, name,
                               country_id if f.category in ROADS else 0)
        vertex += VERTEX * len(points)
        if f.label:
            names += struct.pack(">HBB", text_at[f.label], *(ROAD_NUMBER if f.category in ROADS else (language, 0)))
            name += NAME
        if i == len(first) - 1:
            out += struct.pack(">HHIiiHH", 0, vertex, 0, 0, 0, 0, name)
    if not both:
        out += struct.pack(">HHIiiHH", 0, vertex, 0, 0, 0, 0, name)
    if second:
        out += struct.pack(">HHIHHHH", 0, vertex, 0, s5, 0, name, 0)
    out += b"".join(struct.pack(">HH", *p) for _, _, points in both for p in points)
    return bytes(out + names + blob)



def line_count(block: bytes) -> int:
    """The number of lines of a block."""
    return struct.unpack_from(">H", block, 18)[0]
