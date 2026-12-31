"""The ground of the map: parks, water, built-up area, railways, main roads and names -> tiles of the six scale layers.

    layers = ground_layers(data.ground, data.places, data.graph, (grid.x0, grid.y0, grid.side), country_id)
    build_database(..., area_layers=layers)

The software takes every scale from a layer of its own (carin.serializer.scale_layer), so each layer is made from the same
features with other limits (`LAYERS`): what is too small for the scale is left out, and outlines are made simpler.

  areas        by their tags (`CATEGORIES`), chosen by comparing OSM with 280 areas of CD 21462 around Chislehurst. What
               that CD leaves out stays the colour of the ground here too: grass, scrub, allotments, farmland.
  built-up     one area: all land with buildings on it (`BUILT_UP_TAGS`), with the gaps up to 80 m closed. Roads are such gaps.
  railways     without tunnels; tracks beside each other are one line.
  rivers       without tunnels and brooks (`SHORTEST_RIVER`).
  main roads   of class 0 to 3, by category (motorway, class 1, others), with their number. The pieces between junctions are
               joined, else every piece would ask for a shield of its own.
  names        of areas from NAMED_FROM on; of places as areas with a single vertex, see `names.place_size`.

An area on the disc is one ring without holes, inside its tile. So areas are cut at the tile edges, where a concave one can
come apart into several, and upright through their holes. All parts keep the name, the size and the label point of the whole,
as it is drawn in the layer: with small holes filled.
A tile with more than 16 KB is halved until its parts fit.

This module needs shapely, the rest of carin.osm does not: import it only where a map with ground is built.
"""
from __future__ import annotations

from collections import defaultdict
from math import cos, radians
from typing import Dict, FrozenSet, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from shapely import make_valid
from shapely.affinity import affine_transform, scale
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box as rectangle
from shapely.geometry.base import BaseGeometry
from shapely.ops import linemerge, unary_union

from carin.parser.iso import to_carin, to_wgs84
from carin.serializer.database import AREA_LAYERS
from carin.serializer.scale_layer import (BUILT_UP, GREEN, MAIN_ROAD, METRES_PER_DEGREE, MOTORWAY, RAILWAY, RIVER, ROAD, SHIFTS, SITE,
                                          USUAL_LIMIT, WATER, Area, BlockTooLarge, Box, Line, build_scale_layer)

from .extract import RAILWAYS, Ground, MapLine
from .graph import LonLat, RoadGraph, Tags
from .names import PLACE_SIZES, place_size, road_numbers
from .places import PlacePoint
from .streets import DUAL, SINGLE, attributes, disc_text

# ------------------------------------------------------------------ what is drawn as what
CATEGORIES = {                                                        # the first tag that an area has decides
    ("natural", "water"): WATER, ("landuse", "reservoir"): WATER, ("landuse", "basin"): WATER,
    ("waterway", "riverbank"): WATER, ("waterway", "dock"): WATER,
    ("leisure", "park"): GREEN, ("natural", "wood"): GREEN, ("landuse", "forest"): GREEN, ("leisure", "nature_reserve"): GREEN,
    ("leisure", "common"): GREEN, ("landuse", "village_green"): GREEN, ("landuse", "meadow"): GREEN, ("natural", "heath"): GREEN,
    ("leisure", "golf_course"): SITE, ("leisure", "sports_centre"): SITE, ("leisure", "stadium"): SITE,
    ("landuse", "recreation_ground"): SITE, ("landuse", "playing_fields"): SITE,
    ("landuse", "cemetery"): SITE, ("amenity", "grave_yard"): SITE, ("landuse", "industrial"): SITE,
    ("landuse", "commercial"): SITE, ("amenity", "hospital"): SITE, ("amenity", "university"): SITE,
    ("amenity", "college"): SITE, ("aeroway", "aerodrome"): SITE,
    ("boundary", "national_park"): GREEN,
}
BUILT_UP_TAGS = frozenset(
    [("landuse", v) for v in ("residential", "commercial", "retail", "industrial", "education", "religious", "garages",
                              "construction", "railway", "depot", "brownfield")]
    + [("amenity", v) for v in ("school", "college", "university", "hospital")])
DRY_BASINS = ("detention", "infiltration")                            # values of `basin`: water only after rain
ROAD_CATEGORIES = {0: MOTORWAY, 1: MAIN_ROAD, 2: ROAD, 3: ROAD}       # by road class
MOTORWAY_FORM = 0                                                     # gives the blue shield; another form makes it yellow

# metres, square metres
GAP = 40.0                             # half the width of the gaps in built-up area that are closed
SMALLEST_HOLE = 20_000                 # in built-up area
TRACKS = 50.0                          # railway tracks this near to a longer one are not drawn
SHORTEST_TRACK = 150.0
SHORTEST_RIVER = 5_000                 # all of its length in the extract; on CD 21462 the brooks around Chislehurst are left out
NAMED_FROM = 20_000                    # smaller areas have no name on the map: they would take the room from others


class Layer(NamedTuple):
    smallest: Mapping[int, float]      # category of areas -> m2 of the whole area; categories that are not here are not drawn.
                                       # Holes that are smaller than that are filled
    area_tolerance: float              # by how much an outline can move, in vertex steps
    line_tolerance: float
    lines: Tuple[int, ...]             # categories
    unnumbered: bool                   # roads of category ROAD without a number too
    area_names: bool
    places: FrozenSet[str]             # kinds whose names are written


def _kinds(smallest: str) -> FrozenSet[str]:
    return frozenset(k for k, size in PLACE_SIZES.items() if size >= PLACE_SIZES[smallest])


LAYERS = {
    0x16: Layer({GREEN: 500, BUILT_UP: 2_000, SITE: 1_000, WATER: 300}, 5, 3, (RAILWAY, RIVER, MOTORWAY, MAIN_ROAD, ROAD),
                True, True, _kinds("hamlet")),
    0x15: Layer({GREEN: 200e3, BUILT_UP: 200e3, SITE: 300e3, WATER: 20e3}, 5, 2, (RIVER, MOTORWAY, MAIN_ROAD, ROAD),
                False, True, _kinds("village")),
    0x1C: Layer({GREEN: 1e6, BUILT_UP: 400e3, SITE: 2e6, WATER: 500e3}, 4, 2, (MOTORWAY, MAIN_ROAD), False, False, _kinds("town")),
    0x14: Layer({GREEN: 200e6, BUILT_UP: 1e6, WATER: 10e6}, 3, 1, (MOTORWAY,), False, False, _kinds("city")),
    0x1D: Layer({GREEN: 500e6, BUILT_UP: 5e6, WATER: 50e6}, 3, 1, (MOTORWAY,), False, False, _kinds("city")),
    0x1E: Layer({BUILT_UP: 50e6, WATER: 250e6}, 3, 1, (), False, False, frozenset()),
}
LARGEST_TILE, SMALLEST_TILE = 32_768, 64                              # vertex steps along a side; the first is that of CD 21462


# ------------------------------------------------------------------ features of the whole map, in CARIN units
class Surface(NamedTuple):
    category: int
    label: Optional[str]
    size: float                        # m2 of the whole area
    at: Tuple[int, int]                # label point
    shape: BaseGeometry


class Course(NamedTuple):
    category: int
    label: Optional[str]
    form: int
    shape: BaseGeometry


def map_text(name: Optional[str]) -> Optional[str]:
    """A name as it is written on the map; None when there is none, or when the disc has no letters for it."""
    name = " ".join((name or "").split())
    text = disc_text(name)                                            # puts "?" for what Latin-1 does not have
    return text if text and text.count("?") == name.count("?") else None


def category_of(tags: Tags) -> Optional[int]:
    """The category of an area, None for one that is not drawn as such; it can still be a part of the built-up area."""
    if tags.get("basin") in DRY_BASINS:
        return None
    return next((category for (key, value), category in CATEGORIES.items() if tags.get(key) == value), None)


def _parts(shape: BaseGeometry, kind: str) -> List[BaseGeometry]:
    """The polygons (or lines) in a result, which can hold points and lines where two shapes only touch."""
    if shape.geom_type == kind:
        return [] if shape.is_empty else [shape]
    return [part for g in getattr(shape, "geoms", ()) for part in _parts(g, kind)]


def _together(parts: Sequence[BaseGeometry]) -> BaseGeometry:
    return parts[0] if len(parts) == 1 else MultiPolygon(parts)


def _filled(shape: BaseGeometry, smallest: float) -> BaseGeometry:
    """Without the holes that are smaller, in the unit of the shape."""
    return _together([Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area >= smallest]) for p in _parts(shape, "Polygon")])


def _label_point(shape: BaseGeometry) -> Tuple[int, int]:
    p = shape.centroid
    if not shape.contains(p):
        p = max(_parts(shape, "Polygon"), key=lambda part: part.area).representative_point()
    return round(p.x), round(p.y)


class _Metres:
    """Between CARIN units and metres around a latitude."""

    def __init__(self, lat: float):
        x, y = to_carin(1, 1)
        x0, y0 = to_carin(0, 0)
        self.kx, self.ky = METRES_PER_DEGREE * cos(radians(lat)) / (x - x0), METRES_PER_DEGREE / (y - y0)

    def of(self, shape: BaseGeometry) -> BaseGeometry:
        return scale(shape, self.kx, self.ky, origin=(0, 0))

    def back(self, shape: BaseGeometry) -> BaseGeometry:
        return scale(shape, 1 / self.kx, 1 / self.ky, origin=(0, 0))

    def area(self, shape: BaseGeometry) -> float:
        return shape.area * self.kx * self.ky


def _units(points: Iterable[LonLat]) -> List[Tuple[int, int]]:
    return [to_carin(*p) for p in points]


def _surfaces(ground: Ground, metres: _Metres) -> List[Surface]:
    rings: Dict[str, list] = defaultdict(list)                        # the parts of one multipolygon share a name
    for a in ground.areas:
        rings[a.osm].append(a)
    out, built = [], []
    for areas in rings.values():
        tags = areas[0].tags
        category, is_built = category_of(tags), any(item in BUILT_UP_TAGS for item in tags.items())
        if category is None and not is_built:
            continue
        shape = unary_union([make_valid(Polygon(_units(a.outer), [_units(h) for h in a.holes])) for a in areas])
        parts = _parts(shape, "Polygon")
        if not parts:
            continue
        shape = _together(parts)
        if is_built:
            built.append(shape)
        if category is not None:
            size = metres.area(shape)
            out.append(Surface(category, map_text(areas[0].name) if size >= NAMED_FROM else None, size, _label_point(shape), shape))
    return out + _built_up(built, metres)


def _built_up(shapes: Sequence[BaseGeometry], metres: _Metres) -> List[Surface]:
    """The land with buildings as few large areas."""
    town = unary_union([metres.of(s) for s in shapes]).buffer(GAP, join_style="mitre").buffer(-GAP, join_style="mitre")
    shapes = [metres.back(_filled(part, SMALLEST_HOLE)) for part in _parts(town, "Polygon")]
    return [Surface(BUILT_UP, None, metres.area(shape), _label_point(shape), shape) for shape in shapes]


def _joined(lines: Sequence[Sequence[Tuple[int, int]]]) -> List[BaseGeometry]:
    """Lines put together where exactly two ends meet."""
    lines = [LineString(points) for points in lines if len(set(points)) > 1]
    return _parts(linemerge(lines), "LineString") if len(lines) > 1 else lines


def _railways(lines: Iterable[MapLine], metres: _Metres) -> List[Course]:
    """The longest track stays, and what runs beside it goes."""
    tracks = _joined([_units(line.points) for line in lines if line.kind in RAILWAYS and not line.tunnel])
    out, beside = [], Polygon()
    for track in sorted(map(metres.of, tracks), key=lambda t: -t.length):
        out += [Course(RAILWAY, None, 0, metres.back(part)) for part in _parts(track.difference(beside), "LineString")
                if part.length >= SHORTEST_TRACK]
        beside = beside.union(track.buffer(TRACKS))
    return out


def _rivers(lines: Iterable[MapLine], metres: _Metres) -> List[Course]:
    rivers: Dict[Optional[str], List[MapLine]] = defaultdict(list)
    for line in lines:
        if line.kind == "river":
            rivers[line.name].append(line)
    length = lambda line: metres.of(LineString(_units(line.points))).length
    return [Course(RIVER, map_text(name), 0, shape) for name, parts in rivers.items() if sum(map(length, parts)) >= SHORTEST_RIVER
            for shape in _joined([_units(line.points) for line in parts if not line.tunnel])]


def _roads(graph: RoadGraph) -> List[Course]:
    """Roundabouts are too small to be drawn, and streets without through traffic are no main roads."""
    pieces = defaultdict(list)
    for road in graph.roads:
        road_class = attributes(road).road_class
        if road_class not in ROAD_CATEGORIES or road.roundabout or road.restricted or not road.on_map:
            continue
        category = ROAD_CATEGORIES[road_class]
        form = MOTORWAY_FORM if category == MOTORWAY else DUAL if road.oneway else SINGLE
        pieces[category, next(iter(road_numbers(road.ref)), None), form].append(_units(road.points))
    out = []
    for (category, number, form), lines in pieces.items():
        out += [Course(category, number, form, shape) for shape in _joined(lines)]
    return out


# ------------------------------------------------------------------ tiles, in vertex steps from the corner of the root square
def _without_holes(polygon: Polygon) -> List[Polygon]:
    """Rings that together are the polygon: it is cut upright through its largest hole, again and again."""
    if not polygon.interiors:
        return [polygon]
    x0, y0, x1, y1 = polygon.bounds
    middle = round(max((Polygon(r) for r in polygon.interiors), key=lambda hole: hole.area).centroid.x)
    if not x0 < middle < x1:                                          # a hole as narrow as a step
        return [Polygon(polygon.exterior)]
    halves = (rectangle(x0, y0, middle, y1), rectangle(middle, y0, x1, y1))
    return [ring for half in halves for part in _parts(polygon.intersection(half, grid_size=1), "Polygon") for ring in _without_holes(part)]


class _Tiles:
    """The features of one layer, and its tiles."""

    def __init__(self, block_type: int, root: Tuple[int, int, int], country_id: int, limit: int,
                 surfaces: Sequence[Surface], courses: Sequence[Course], places: Sequence[PlacePoint], metres: _Metres):
        layer = LAYERS[block_type]
        self.block_type, self.country_id, self.limit = block_type, country_id, limit
        self.corner, self.step = root[:2], 1 << SHIFTS[block_type]
        steps = lambda s: affine_transform(s, [1 / self.step, 0, 0, 1 / self.step, -root[0] / self.step, -root[1] / self.step])
        outline = lambda s: _filled(s.shape, layer.smallest[s.category] / metres.area(rectangle(0, 0, 1, 1)))
        # a filled hole counts for the size that is stored: it is that of what is drawn
        self.surfaces = [s._replace(label=s.label if layer.area_names else None, size=metres.area(filled),
                                    shape=make_valid(steps(filled).simplify(layer.area_tolerance)))
                         for s in surfaces if s.size >= layer.smallest.get(s.category, float("inf")) for filled in [outline(s)]]
        self.courses = [c._replace(shape=steps(c.shape).simplify(layer.line_tolerance)) for c in courses
                        if c.category in layer.lines and (layer.unnumbered or c.category != ROAD or c.label)]
        self.places = [Area(BUILT_UP, map_text(p.name), place_size(p), to_carin(*p.position), (to_carin(*p.position),))
                       for p in places if p.kind in layer.places and map_text(p.name)]
        side = root[2] // self.step
        self.tiles = list(self._tiles((0, 0, side, side), self.surfaces, self.courses))

    def _units(self, points: Iterable[Tuple[float, float]]) -> Tuple[Tuple[int, int], ...]:
        """Without points that fall together."""
        out: List[Tuple[int, int]] = []
        for x, y in points:
            p = self.corner[0] + round(x) * self.step, self.corner[1] + round(y) * self.step
            if not out or p != out[-1]:
                out.append(p)
        return tuple(out)

    def _tiles(self, frame: Box, surfaces: Sequence[Surface], courses: Sequence[Course]) -> Iterator[Tuple[Box, bytes]]:
        """The tile of `frame`, or those of its halves. The features are those that can reach it."""
        x0, y0, x1, y1 = frame
        edge = rectangle(*frame)
        surfaces = [s for s in surfaces if s.shape.intersects(edge)]
        courses = [c for c in courses if c.shape.intersects(edge)]
        width, height = x1 - x0, y1 - y0
        if max(width, height) <= LARGEST_TILE:
            low, high = self._units([(x0, y0)])[0], self._units([(x1, y1)])[0]
            box = (*low, *high)
            areas = [area for s in surfaces for area in self._areas(s, edge)]
            areas += [p for p in self.places if low[0] <= p.at[0] < high[0] and low[1] <= p.at[1] < high[1]]
            lines = [Line(c.category, c.label, c.form, points) for c in courses
                     for part in _parts(c.shape.intersection(edge), "LineString")
                     for points in [self._units(part.coords)] if len(points) > 1]
            try:
                block = build_scale_layer(self.block_type, box, areas, lines, self.country_id, limit=self.limit)
            except BlockTooLarge:
                if max(width, height) <= SMALLEST_TILE:
                    raise
            else:
                yield box, block
                return
        x, y = x0 + width // 2, y0 + height // 2
        for half in ((x0, y0, x1, y), (x0, y, x1, y1)) if height >= width else ((x0, y0, x, y1), (x, y0, x1, y1)):
            yield from self._tiles(half, surfaces, courses)

    def _areas(self, surface: Surface, edge: BaseGeometry) -> Iterator[Area]:
        for part in _parts(surface.shape.intersection(edge, grid_size=1), "Polygon"):
            for ring in _without_holes(part):
                points = self._units(ring.exterior.coords[:-1])
                if ring.area >= 1:
                    yield Area(surface.category, surface.label, surface.size, surface.at, points)


def _visible(surface: Surface, edge: BaseGeometry) -> Surface:
    """With a label point on the map: an area that runs over its edge can have its middle outside."""
    if surface.label is None or edge.contains(Point(surface.at)):
        return surface
    parts = _parts(surface.shape.intersection(edge), "Polygon")
    return surface._replace(at=_label_point(_together(parts))) if parts else surface


def ground_layers(ground: Ground, places: Sequence[PlacePoint], graph: RoadGraph, root: Tuple[int, int, int], country_id: int, *,
                  limit: int = USUAL_LIMIT) -> Dict[int, List[Tuple[Box, bytes]]]:
    """The tiles of all six scale layers over the root square `root` (west, south, side; CARIN units), by record of the layer
    directory: {index: [(box, block), ...]}, as `carin.osm.disc.build_database` takes them.

    The tiles of a layer cover the root square without gaps. `limit` is the most bytes in one; BlockTooLarge is raised when a
    tile of SMALLEST_TILE steps still has more. The ground has to reach over the whole root square, which is larger than the
    box of the roads: where the extract ends, the map is bare. `country_id` is the country of the road numbers.
    """
    x, y, side = root
    edge = rectangle(x, y, x + side, y + side)
    metres = _Metres(to_wgs84(x, y + side // 2)[1])
    surfaces = [_visible(s, edge) for s in _surfaces(ground, metres) if s.shape.intersects(edge)]
    courses = [*_railways(ground.lines, metres), *_rivers(ground.lines, metres), *_roads(graph)]
    return {AREA_LAYERS[block_type]: _Tiles(block_type, root, country_id, limit, surfaces, courses, places, metres).tiles
            for block_type in LAYERS}
