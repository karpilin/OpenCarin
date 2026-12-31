"""House numbers from OpenStreetMap, put on the pieces of the streets they name.

    addresses = numbered(...)                      one Address per number of an OSM object
    located, notes = locate(addresses, lines, to_plane)
    by_line = number_ranges(located)               {index of the line: Numbers}

The disc has, for each segment, a number at its start and at its end on the left and on the right side, and nothing for
a single house; a letter behind a number has no field. `lines` are any polylines with a street name: pieces of the road
graph, or the pieces of a tile, so that the ranges are made for what is written. An address goes to the nearest line of the
street it names. Between the houses nothing is filled in: run in the emulator, the V32 software takes a number that is there
instead of one that is not.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict
from statistics import median
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from .graph import LonLat, Plane, Road

NONE = 0x7FFF                          # "no number" on the disc
NO_NUMBERS, MIXED, ONE_PARITY = 0, 1, 2   # scheme: a side with odd and even numbers; every side odd only or even only
REACH = 120.0                          # metres from an address to its street
STRAY_NEIGHBOURS, STRAY_REACH = 6, 150.0

XY = Tuple[float, float]


class Address(NamedTuple):
    street: str
    number: int
    lon: float
    lat: float
    text: str = ""                     # as in OSM: "12a", "12-16"
    osm: str = ""                      # "n123", "w123", "r123"


class Numbers(NamedTuple):
    """The numbers of a segment, seen from its start to its end; the five fields of a record of block 0x04, in its order."""
    left_start: int = NONE
    right_start: int = NONE
    left_end: int = NONE
    right_end: int = NONE
    scheme: int = NO_NUMBERS

    def turned(self) -> "Numbers":
        """The same numbers for a segment that is stored from its end to its start."""
        return Numbers(self.right_end, self.left_end, self.right_start, self.left_start, self.scheme)


class Located(NamedTuple):
    address: Address
    line: int                          # index in `lines`
    along: float                       # 0 at the start of the line, 1 at its end
    left: bool
    distance: float                    # metres


# ------------------------------------------------------------------ reading
_NUMBER = re.compile(r"(\d+)\s*[a-z]?(?:\s*[-\u2013]\s*(\d+)\s*[a-z]?)?", re.IGNORECASE)


def parse_number(text: str) -> List[int]:
    """`12`, `12A` -> [12]; `12-16` -> [12, 16], its ends; `12;14`, `12, 14`, `12/14` -> each; a name or a flat -> []."""
    found = set()
    for part in re.split(r"[;,/&]", text):
        m = _NUMBER.fullmatch(part.strip())
        if m:
            found.update(int(x) for x in m.groups() if x and 0 < int(x) < NONE)
    return sorted(found)


def numbered(osm: str, street: str, text: str, position: LonLat) -> List[Address]:
    """The addresses of one object."""
    return [Address(street, n, *position, text, osm) for n in parse_number(text)]


def interpolated(osm: str, rule: str, first: Address, last: Address, points: Sequence[LonLat], plane: Plane) -> List[Address]:
    """The numbers between the two ends of a way with `addr:interpolation` = odd, even or all."""
    step = {"odd": 2, "even": 2, "all": 1}.get(rule)
    if step is None or first.number == last.number:
        return []
    lo, hi = sorted((first.number, last.number))
    flat = [plane(p) for p in points]
    lengths = [math.dist(a, b) for a, b in zip(flat, flat[1:])]
    out = []
    for n in range(lo + step, hi, step):
        left = sum(lengths) * (n - first.number) / (last.number - first.number)
        for (a, b), length in zip(zip(points, points[1:]), lengths):
            if left <= length and length:
                f = left / length
                out.append(Address(first.street, n, a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]), str(n), osm))
                break
            left -= length
    return out


def spelling(name: str) -> str:
    """A street name for comparing: letters and digits only, without case and accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", name).lower() if c.isalnum())


# ------------------------------------------------------------------ on the streets
def nearest_on(p: XY, points: Sequence[XY]) -> Tuple[float, float, bool]:
    """(distance, position from 0 to 1, left of the line) of a point beside a polyline."""
    best, at = (math.inf, 0.0, 0.0), 0.0
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        dx, dy, px, py = x1 - x0, y1 - y0, p[0] - x0, p[1] - y0
        n = math.hypot(dx, dy)
        if n:
            t = min(1.0, max(0.0, (px * dx + py * dy) / (n * n)))
            d = math.hypot(px - t * dx, py - t * dy)
            if d < best[0] - 1e-9:
                best = d, at + t * n, dx * py - dy * px
            at += n
    return best[0], best[1] / at if at else 0.0, best[2] > 0


def without_strays(points: Sequence[Tuple[XY, Address]]) -> List[Tuple[XY, Address]]:
    """The addresses of one street without those whose number is far from the numbers of their neighbours of the same parity:
    slips of the mapper, which would stretch the range of a segment."""
    keep = []
    for p, a in points:
        near = sorted((math.dist(p, q), b.number) for q, b in points if b is not a and (a.number - b.number) % 2 == 0)
        numbers = [n for d, n in near[:STRAY_NEIGHBOURS] if d <= STRAY_REACH]
        if len(numbers) >= 3:
            middle = median(numbers)
            if abs(a.number - middle) > 3 * median(abs(n - middle) for n in numbers) + 20:
                continue
        keep.append((p, a))
    return keep


def road_lines(roads: Iterable[Road], plane: Plane) -> List[Tuple[Optional[str], List[XY]]]:
    """Roads as `lines` for `locate`. Roundabouts and roads that are not on the map take no address."""
    return [(r.name if r.on_map and not r.roundabout else None, [plane(p) for p in r.points]) for r in roads]


def locate(addresses: Iterable[Address], lines: Sequence[Tuple[Optional[str], Sequence[XY]]], to_plane: Callable[[LonLat], XY],
           reach: float = REACH) -> Tuple[List[Located], Counter]:
    """Every address on the nearest line of its street, and how many were not used and why.

    `lines` are (street name, points in metres), and `to_plane` puts (lon, lat) on the same plane; a line without a name takes
    no address."""
    by_name: Dict[str, List[Tuple[int, Sequence[XY], Tuple[float, float, float, float]]]] = defaultdict(list)
    for i, (name, points) in enumerate(lines):
        if name:
            xs, ys = zip(*points)
            by_name[spelling(name)].append((i, points, (min(xs), min(ys), max(xs), max(ys))))
    streets: Dict[str, List[Tuple[XY, Address]]] = defaultdict(list)
    for a in addresses:
        streets[spelling(a.street)].append((to_plane((a.lon, a.lat)), a))
    notes: Counter = Counter()
    located = []
    for name, points in sorted(streets.items()):
        if name not in by_name:
            notes["street not on the map"] += len(points)
            continue
        kept = without_strays(points)
        notes["number far from its neighbours"] += len(points) - len(kept)
        for p, a in kept:
            best: Optional[Tuple[float, float, bool, int]] = None
            for i, line, (x0, y0, x1, y1) in by_name[name]:
                limit = best[0] if best else reach
                if max(x0 - p[0], p[0] - x1, y0 - p[1], p[1] - y1) > limit:
                    continue
                d, along, left = nearest_on(p, line)
                if d <= reach and (best is None or d < best[0]):
                    best = d, along, left, i
            if best is None:
                notes["too far from its street"] += 1
                continue
            notes["used"] += 1
            located.append(Located(a, best[3], best[1], best[2], best[0]))
    return located, +notes


def _side(entries: Sequence[Tuple[float, int]]) -> Tuple[int, int]:
    """[(position, number)] of one side -> (number at the start, number at the end): the lowest and the highest, in the order
    in which the numbers run."""
    if not entries:
        return NONE, NONE
    lo, hi = min(n for _, n in entries), max(n for _, n in entries)
    mt, mn = (sum(v) / len(entries) for v in zip(*entries))
    return (lo, hi) if sum((t - mt) * (n - mn) for t, n in entries) >= 0 else (hi, lo)


def number_ranges(located: Iterable[Located]) -> Dict[int, Numbers]:
    """The numbers of every line that has any."""
    sides: Dict[int, Tuple[list, list]] = defaultdict(lambda: ([], []))
    for f in located:
        sides[f.line][0 if f.left else 1].append((f.along, f.address.number))
    out = {}
    for line, (left, right) in sorted(sides.items()):
        mixed = any(len({n % 2 for _, n in side}) > 1 for side in (left, right))
        (a, c), (b, d) = _side(left), _side(right)
        out[line] = Numbers(a, b, c, d, MIXED if mixed else ONE_PARITY)
    return out
