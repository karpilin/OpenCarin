"""Fewer shape points on the pieces of road of a street tile.

OpenStreetMap has a point every 10 m of road in a town, many of them on straight road; the CD 21462 has one every 38 m and the DVD 21729
every 30 m. Both look as if their lines had been thinned by distance: that way with 3 m gives the number of points of the CD on 80 % of
its segments, with 1.75 m that of the DVD on 71 %.

`thinned` leaves points out as long as the line moves by at most the tolerance: ROAD_TOLERANCE metres, and RING_TOLERANCE on
roundabouts, which stay round with it. What it keeps:

  the ends of every piece, so junctions, cuts at tile edges and at house numbers, and all that hangs on them: turn bans, closed
  passages, twins. The points left are points of the full line, in order.
  what the map shows: no two lines cross that did not, no line crosses itself, two lines with the same ends do not become one, the
  roads around a node keep their order, and a point of interest stays on its side of its road. Where that would happen, the pieces
  concerned are thinned less: with half the tolerance, a quarter, and then not at all.

`streets.py` takes the length and the direction bytes of a segment from the full line, `coarse.py` and the points of interest use the
full line too (`StreetTile.lines`).

`thinned_net` is for the lines of the far scales, which move by much more: FAR_LINES metres. It needs nothing but the lines of one layer.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Dict, List, NamedTuple, Sequence, Set, Tuple

from .numbers import nearest_on

ROAD_TOLERANCE, RING_TOLERANCE = 2.0, 1.0      # metres; 2 gives a map of Chislehurst 7.8 points per km of road, CD 21462 has 6.9 there and DVD 21729 10.0
LEAST_TOLERANCE = 0.4                          # metres: a piece that needs less is not thinned

# Metres that a road or river can move on the layers of the far scales. On CD 21462 and DVD 21729 a road there is the line of its streets with fewer
# points: with these tolerances, and with every end and junction kept, 80 to 98 % of the points of the CD come out (seven areas in England). The
# largest distances between a street and its line are 90 to 100 m on 0x15, 361 to 374 on 0x1C, 510 to 519 on 0x14 and 1,094 to 1,223 on 0x1D.
# 0x16 is not here: the software draws motorways and roads of class 1 from it at 100 to 500 m as well.
FAR_LINES = {0x15: 100.0, 0x1C: 375.0, 0x14: 500.0, 0x1D: 1200.0}
FAR_OUTLINES: Dict[int, float] = {}            # the same for outlines of areas; on a layer that is not here they go by `ground.Layer.coarser`
MINOR_RINGS = True                             # roundabouts of class 2 are lines too, as on both discs

Point = Tuple[int, int]                        # grid steps
Line = Sequence[Point]
Step = Tuple[float, float]                     # metres of a grid step in x and in y


class Whole(NamedTuple):
    """A piece of road before it is thinned."""
    points: Line
    tolerance: float                           # metres
    beside: Sequence[Point] = ()               # points of interest at this piece


def simpler(points: Line, step: Step, tolerance: float) -> List[Point]:
    """Douglas and Peucker's way to drop points of a line: none of them is more than `tolerance` metres away from the line that is left."""
    keep, todo = {0, len(points) - 1}, [(0, len(points) - 1)]
    while todo:
        first, last = todo.pop()
        (ax, ay), (bx, by) = ((x * step[0], y * step[1]) for x, y in (points[first], points[last]))
        dx, dy = bx - ax, by - ay
        far, at = tolerance, None
        for i in range(first + 1, last):
            px, py = points[i][0] * step[0] - ax, points[i][1] * step[1] - ay
            t = min(1.0, max(0.0, (px * dx + py * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
            away = math.hypot(px - t * dx, py - t * dy)
            if away > far:
                far, at = away, i
        if at is not None:
            keep.add(at)
            todo += [(first, at), (at, last)]
    return [points[i] for i in sorted(keep)]


def thinned_net(lines: Sequence[Line], step: Step, tolerance: float) -> List[List[Point]]:
    """Lines that meet, with fewer points. Every end stays, and every point where more than two ways lead off, so nothing that was joined comes apart;
    between these points each line is thinned by itself. A loop keeps three points, and of several ways between the same two points
    only one becomes straight: so a roundabout with two roads still has an inside."""
    ways = Counter(p for line in lines for i, p in enumerate(line) for _ in range(2 if 0 < i < len(line) - 1 else 1))
    pieces: List[Tuple[Line, List[Point]]] = []
    pieces_of: List[range] = []
    for line in lines:
        kept = [0, *(i for i in range(1, len(line) - 1) if ways[line[i]] > 2), len(line) - 1]
        first = len(pieces)
        for a, b in zip(kept, kept[1:]):
            full = line[a:b + 1]
            fewer = simpler(full, step, tolerance)
            pieces.append((full, _triangle(full, step) if full[0] == full[-1] and len(fewer) < 4 else fewer))
        pieces_of.append(range(first, len(pieces)))
    straight: Dict[frozenset, List[int]] = defaultdict(list)
    for i, (full, fewer) in enumerate(pieces):
        if len(fewer) == 2:
            straight[frozenset((full[0], full[-1]))].append(i)
    for same in straight.values():
        bends = sorted((_farthest(pieces[i][0], step), i) for i in same) if len(same) > 1 else []
        for (away, at), i in bends[1:]:
            full = pieces[i][0]
            if away > 0:
                pieces[i] = full, [full[0], full[at], full[-1]]
    return [[lines[n][0], *(p for i in own for p in pieces[i][1][1:])] for n, own in enumerate(pieces_of)]


def _farthest(points: Line, step: Step) -> Tuple[float, int]:
    """How far the farthest point of a line is from the straight way between its ends, in metres, and its number."""
    (ax, ay), (bx, by) = ((x * step[0], y * step[1]) for x, y in (points[0], points[-1]))
    dx, dy = bx - ax, by - ay
    n = dx * dx + dy * dy

    def away(p: Point) -> float:
        px, py = p[0] * step[0] - ax, p[1] * step[1] - ay
        t = min(1.0, max(0.0, (px * dx + py * dy) / n)) if n else 0.0
        return math.hypot(px - t * dx, py - t * dy)
    return max(((away(p), i) for i, p in enumerate(points)), key=lambda found: found[0])


def _triangle(loop: Line, step: Step) -> List[Point]:
    """A closed line with its first point, the one farthest from it and the one farthest from the way between these two."""
    top = _farthest(loop, step)[1]
    (left, i), (right, j) = (_farthest(half, step) for half in (loop[:top + 1], loop[top:]))
    return [loop[k] for k in (0, *sorted((top, i if left > right else top + j)), len(loop) - 1)]


def thinned(pieces: Sequence[Whole], step: Step) -> List[List[Point]]:
    """The points left of every piece of a tile."""
    old = [list(p.points) for p in pieces]
    tolerance = [p.tolerance for p in pieces]
    new = [simpler(p, step, t) if t > 0 else p for p, t in zip(old, tolerance)]
    boxes, before = [_box(line) for line in old], _around(old, step)
    while True:
        spoilt = {i for i in _spoilt(old, new, step, boxes, before) | _changed_sides(pieces, new, step) if new[i] != old[i]}
        if not spoilt:
            return new
        for i in spoilt:
            tolerance[i] /= 2
            new[i] = simpler(old[i], step, tolerance[i]) if tolerance[i] >= LEAST_TOLERANCE else old[i]


# ------------------------------------------------------------------ what must not change
def _spoilt(old: Sequence[Line], new: Sequence[Line], step: Step, boxes: Sequence[Tuple[int, int, int, int]], before: dict) -> Set[int]:
    """The pieces whose thinned lines meet others or themselves where the full ones do not, and those around a node where they come in
    another order. `boxes` are those of the full lines, and the thinned ones are inside them too; `before` is `_around` of the full ones."""
    out: Set[int] = set()
    thinner = [n != o for n, o in zip(new, old)]
    active: List[int] = []
    for i in sorted(range(len(old)), key=lambda i: boxes[i][0]):
        a = boxes[i]
        active = [j for j in active if boxes[j][2] >= a[0]]
        for j in active:
            b = boxes[j]
            if b[1] > a[3] or a[1] > b[3] or not (thinner[i] or thinner[j]):
                continue
            if _same(new[i], new[j]) and not _same(old[i], old[j]):
                out |= {i, j}
                continue
            meetings = _meetings(new[i], new[j])
            if meetings and meetings > _meetings(old[i], old[j]):            # mostly there are none
                out |= {i, j}
        active.append(i)
    out |= {i for i, line in enumerate(new) if len(line) < len(old[i]) for loops in [_loops(line)] if loops and loops > _loops(old[i])}
    for node, arms in _around(new, step).items():
        if arms != before[node]:
            out |= {i for i, _ in arms}
    return out


def _changed_sides(pieces: Sequence[Whole], new: Sequence[Line], step: Step) -> Set[int]:
    """The pieces with a point of interest on the other side than before."""
    def side(p: Point, line: Line) -> bool:
        if line[0] > line[-1]:                                               # seen as the segment is stored: a point can be on the line
            line = line[::-1]
        return nearest_on((p[0] * step[0], p[1] * step[1]), [(x * step[0], y * step[1]) for x, y in line])[2]

    return {i for i, piece in enumerate(pieces) if piece.beside and len(new[i]) < len(piece.points)
            and any(side(p, piece.points) != side(p, new[i]) for p in piece.beside)}


def _box(line: Line) -> Tuple[int, int, int, int]:
    xs, ys = zip(*line)
    return min(xs), min(ys), max(xs), max(ys)


def _same(one: Line, two: Line) -> bool:
    return one[0] in (two[0], two[-1]) and (list(one) == list(two) or list(one) == list(two)[::-1])


def _around(lines: Sequence[Line], step: Step) -> Dict[Point, List[Tuple[int, int]]]:
    """(piece, end) of the roads that leave each node, clockwise; the first one is the same however the lines run."""
    arms = defaultdict(list)
    for i, line in enumerate(lines):
        for end, a, b in ((0, line[0], line[1]), (1, line[-1], line[-2])):
            arms[a].append((math.atan2((b[0] - a[0]) * step[0], (b[1] - a[1]) * step[1]), i, end))
    out = {}
    for node, found in arms.items():
        if len(found) > 2:                                                   # two are always in the same order
            order = [arm[1:] for arm in sorted(found)]
            first = order.index(min(order))
            out[node] = order[first:] + order[:first]
    return out


def _side(a: Point, b: Point, p: Point) -> int:
    turn = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
    return (turn > 0) - (turn < 0)


def _apart(a: Point, b: Point, c: Point, d: Point) -> bool:
    """The boxes around the lines a-b and c-d have no point in common."""
    (ax, ay), (bx, by), (cx, cy), (dx, dy) = a, b, c, d
    return (ax < cx and ax < dx and bx < cx and bx < dx or cx < ax and cx < bx and dx < ax and dx < bx
            or ay < cy and ay < dy and by < cy and by < dy or cy < ay and cy < by and dy < ay and dy < by)


def _meet(a: Point, b: Point, c: Point, d: Point) -> bool:
    """The straight lines a-b and c-d have a point in common that is not an end of both."""
    if _apart(a, b, c, d):
        return False
    c_side, d_side, a_side, b_side = _side(a, b, c), _side(a, b, d), _side(c, d, a), _side(c, d, b)
    if c_side * d_side < 0 and a_side * b_side < 0:
        return True
    ends = {a, b} & {c, d}
    return any(side == 0 and p not in ends and not _apart(u, v, p, p)
               for side, u, v, p in ((c_side, a, b, c), (d_side, a, b, d), (a_side, c, d, a), (b_side, c, d, b)))


def _meetings(one: Line, two: Line) -> int:
    x0, y0, x1, y1 = _box(two)
    low, high, legs, found = (x0, y0), (x1, y1), list(zip(two, two[1:])), 0
    for a, b in zip(one, one[1:]):
        if not _apart(a, b, low, high):
            for c, d in legs:
                if _meet(a, b, c, d):
                    found += 1
    return found


def _loops(line: Line) -> int:
    """How often a line meets itself."""
    legs = list(zip(line, line[1:]))
    return sum(_meet(*legs[i], *legs[j]) for i in range(len(legs)) for j in range(i + 2, len(legs)))
