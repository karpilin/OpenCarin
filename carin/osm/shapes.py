"""Work on outlines, for the ground of the map: polygons in, a polygon or several as one shape out. Needs shapely."""
from __future__ import annotations

from typing import Iterator, List, Optional, Sequence

from shapely import get_num_coordinates, make_valid, prepare
from shapely.geometry import MultiPolygon, Polygon, box as rectangle
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

MITRE = 2                              # longest corner of a grown outline, in widths


def parts(shape: BaseGeometry, kind: str = "Polygon") -> List[BaseGeometry]:
    """The polygons (or lines) in a result, which can hold points and lines where two shapes only touch."""
    if shape.geom_type == kind:
        return [] if shape.is_empty else [shape]
    return [part for g in getattr(shape, "geoms", ()) for part in parts(g, kind)]


def together(polygons: Sequence[BaseGeometry]) -> BaseGeometry:
    return Polygon() if not polygons else polygons[0] if len(polygons) == 1 else MultiPolygon(polygons)


class Large:
    """A large shape that is asked about many small ones, in a few microseconds where it holds all or nothing of them."""

    def __init__(self, shape: BaseGeometry):
        self.shape = shape
        self._tree: Optional[STRtree] = None
        prepare(shape)

    def part(self, of: BaseGeometry) -> BaseGeometry:
        """What lies in it of an area or a line; for what it holds whole that itself, which has the same size."""
        return Polygon() if not self.shape.intersects(of) else of if self.shape.contains_properly(of) else self.shape.intersection(of)


    def has_most(self, of: BaseGeometry) -> bool:
        """Whether more than half of an area lies in it. That is added up over pieces of the large shape; where rounding could decide, the whole
        shape does."""
        if not self.shape.intersects(of):
            return False
        if self.shape.contains_properly(of):
            return True
        if self._tree is None:
            self._tree = STRtree(list(_pieces(self.shape)))
        half = of.area / 2
        inside = sum(self._tree.geometries[i].intersection(of).area for i in self._tree.query(of))
        return inside > half if abs(inside - half) > 1e-6 * half else self.shape.intersection(of).area > half


def _pieces(shape: BaseGeometry, most: int = 500) -> Iterator[BaseGeometry]:
    """The polygons of a shape cut into pieces of at most so many corners."""
    todo = parts(shape)
    while todo:
        p = todo.pop()
        if get_num_coordinates(p) <= most:
            yield p
            continue
        x0, y0, x1, y1 = p.bounds
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        halves = ((x0, y0, x, y1), (x, y0, x1, y1)) if x1 - x0 > y1 - y0 else ((x0, y0, x1, y), (x0, y, x1, y1))
        todo += [part for half in halves for part in parts(p.intersection(rectangle(*half)))]


def filled(shape: BaseGeometry, smallest: float) -> BaseGeometry:
    """Without the holes that are smaller, in the unit of the shape."""
    return together([Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area >= smallest]) for p in parts(shape)])


def clean(shape: BaseGeometry) -> BaseGeometry:
    """Valid, and polygons only."""
    return together(parts(shape if shape.is_valid else make_valid(shape)))


def grown(shape: BaseGeometry, by: float) -> BaseGeometry:
    """With the outline moved outwards, or inwards when `by` is negative; corners stay corners."""
    return clean(shape.buffer(by, join_style="mitre", mitre_limit=MITRE))


def closed(shape: BaseGeometry, gap: float) -> BaseGeometry:
    """With gaps and bays narrower than `gap` filled."""
    return grown(grown(shape, gap / 2), -gap / 2)


def plain(shape: BaseGeometry, strip: float, bay: float, hole: float) -> BaseGeometry:
    """Without strips narrower than `strip`, bays narrower than `bay` and holes smaller than `hole`. An area that would lose more
    than half with its strips is narrow as a whole and keeps them."""
    out = []
    for p in parts(shape):
        p = filled(p, hole)
        opened = clean(grown(grown(p, -strip / 2), strip / 2).intersection(p))
        out.append(filled(closed(p if opened.area < p.area / 2 else opened, bay), hole))
    return clean(unary_union(out))


def simpler(shape: BaseGeometry, tolerance: float) -> BaseGeometry:
    """With fewer corners: the outline moves by at most `tolerance`, less on a small area (a fifth of the root of its size), and half
    of that, or a quarter and so on, where more than a fifth of the area would no longer be covered, as with a narrow one."""
    out = []
    for p in parts(shape):
        by, line = min(tolerance, p.area ** 0.5 / 5), p
        for part in (1, 2, 4, 8):
            fewer = clean(p.simplify(by / part))
            if fewer.intersection(p).area >= 0.8 * p.area:
                line = fewer
                break
        out += parts(line)
    return clean(together(out))
