"""The ground of the map: parks, water, built-up area, railways, main roads and names -> tiles of the six scale layers.

    layers = ground_layers(data.ground, data.places, data.graph, (grid.x0, grid.y0, grid.side), country_id, rules=GroundRules())
    build_database(..., area_layers=layers)

The software takes every scale from a layer of its own (carin.serializer.scale_layer), so each layer is made from the same
features with other limits (`LAYERS`): what is too small for the scale is left out, and outlines are made simpler, by `GroundRules`.

  areas        by their tags (`CATEGORIES`), chosen by comparing OSM with 280 areas of CD 21462 around Chislehurst. What
               that CD leaves out stays the colour of the ground here too: grass, scrub, allotments, farmland. Which green areas
               0x16 gets is written in carin.osm.greens; the other layers have only large areas. Each is measured by itself, but water
               that OpenStreetMap has in pieces, such as a wide river, as a whole. The bank of a water keeps to its side of the streets.
  built-up     one area: all land with buildings on it (`BUILT_UP_TAGS`), with the gaps up to 80 m closed. Roads are such gaps. It goes
               on under the parks and grounds that lie in it, which are drawn over it, and on the far layers also over parks and woods in or
               beside it that are too small to be drawn, and over fields between them: both discs have hardly any bare land there. Land that
               is nothing but one industrial estate or the like is no built-up area as well: of two areas of one size the software drew the built-up one on top.
  railways     without tunnels; tracks beside each other are one line.
  rivers       without tunnels and brooks (`SHORTEST_RIVER`).
  main roads   of class 0 to 2, by category (motorway, class 1, others), with their number, as on both discs that were compared.
               The pieces between junctions are joined, else every piece would ask for a shield of its own. Roundabouts
               are there too: in the emulator the software draws classes 0 and 1 from 0x16 at 100 to 500 m as well, and from 1 km up all three.
  far scales   roads and rivers of the layers from 0x15 on have about as few points as those of both discs (`thin.FAR_LINES`).
  names        of areas from NAMED_FROM on; of places as areas with a single vertex, see `names.place_size`.

An area on the disc is one ring without holes, inside its tile. So areas are cut at the tile edges, where a concave one can
come apart into several, and upright through their holes. All parts keep the name, the size and the label point of the whole,
as it is drawn in the layer: with small holes filled.
A tile with more than 16 KB is halved until its parts fit.

This module needs shapely, the rest of carin.osm does not: import it only where a map with ground is built.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from math import cos, radians
from typing import Callable, Dict, FrozenSet, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple

import numpy as np
from shapely import get_coordinates, linestrings, make_valid, transform
from shapely.affinity import affine_transform, scale
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box as rectangle
from shapely.geometry.base import BaseGeometry
from shapely.ops import linemerge, polygonize, unary_union
from shapely.strtree import STRtree

from carin.parser.iso import to_carin, to_wgs84
from carin.serializer.database import AREA_LAYERS
from carin.serializer.scale_layer import (BUILT_UP, GREEN, MAIN_ROAD, METRES_PER_DEGREE, MOTORWAY, RAILWAY, RIVER, ROAD, SHIFTS, SITE,
                                          USUAL_LIMIT, WATER, Area, BlockTooLarge, Box, Line, build_scale_layer, clip_line)

from .extract import RAILWAYS, Ground, MapLine
from .graph import BETWEEN, Joined, LonLat, Road, RoadGraph, Tags, give_back
from .greens import GAP as GAP_OF_NEIGHBOURS
from .greens import LIMITS, SCHOOLS, WITH_A_NAME, Around, Patch, choose_greens, is_a, join_nameless
from .jobs import shared_out
from .names import PLACE_SIZES, place_size, road_numbers
from .places import PlacePoint
from .shapes import MITRE, Large, clean, closed, filled, grown, parts, plain, simpler, together
from .streets import DUAL, SINGLE, attributes, disc_text
from .thin import FAR_LINES, FAR_OUTLINES, MINOR_RINGS, thinned_net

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
ROAD_CATEGORIES = {0: MOTORWAY, 1: MAIN_ROAD, 2: ROAD}                # by road class
MOTORWAY_FORM = 0                                                     # gives the blue shield; another form makes it yellow. Both discs have it on
                                                                      # motorways and roads from one to another; slip roads and rings have SINGLE

# metres, square metres
GAP = 40.0                             # half the width of the gaps in built-up area that are closed
SMALLEST_HOLE = 20_000                 # in built-up area
TRACKS = 50.0                          # railway tracks this near to a longer one are not drawn
SHORTEST_TRACK = 150.0
SHORTEST_RIVER = 5_000                 # all of its length in the extract; on CD 21462 the brooks around Chislehurst are left out
LONGEST_NAME = 64                      # letters. Run in the emulator, the software restarts when it draws one of 76, with 75 it does not; the discs have at most 37
NAMED_FROM = 20_000                    # smaller areas have no name on the map: they would take the room from others
SITE_IN_TOWN = 10_000                  # smallest industrial estate, hospital and the like on 0x16: built-up land has another colour anyway. Those at most
                                       # greens.GAP apart are measured together: the discs have such a pair as one estate. With a lower limit more small
                                       # ones are drawn, but of 25 that were added that way in three areas CD 21462 has none
TOWN_HOLE = 30_000                     # in the built-up area of 0x16, when it goes on under parks
SITE_HOLE, SITE_STRIP = 5_000, 15.0    # what goes from the outline of a ground on 0x16, see `shapes.plain`
TOUCHING = 1.0                         # parts of one water, such as the pieces of a river, are not farther apart
WET = 1.0                              # so much of a street that lay beside a water can be in it afterwards: the outline has steps of that size anyway
SAME = 0.9                             # share of a built-up area in one ground from which on the two are the same
BESIDE_MOTORWAY = 80.0                 # planting along a motorway lies this near to one of its middle lines
MOTORWAYS = ("motorway", "motorway_link")


class Layer(NamedTuple):
    smallest: Mapping[int, float]      # category of areas -> m2 of the whole area; categories that are not here are not drawn.
                                       # Holes that are smaller than that are filled
    coarser: float                     # how much farther than on 0x16 an outline can move
    line_tolerance: float              # by how much a line can move, in vertex steps, where `GroundRules.far_lines` has no metres
    lines: Tuple[int, ...]             # categories
    area_names: bool
    places: FrozenSet[str]             # kinds whose names are written
    town_covers: float = 0             # m2: parks and woods from here on that are too small to be drawn, and lie in or beside built-up land, are
                                       # covered by it. 0: they are left bare


def _kinds(smallest: str) -> FrozenSet[str]:
    return frozenset(k for k, size in PLACE_SIZES.items() if size >= PLACE_SIZES[smallest])


# The smallest areas are about those of the discs. Measured on CD 21462 and on the DVD of 2016 from 50.8 to 53.6 N and 3 W to 1.2 E, in km2:
#          green           water           built-up          grounds
#   0x15   1.85 / 1.70     0.17 / 0.19     0.23 / 0.23       0.38 / 0.38
#   0x1C   2.55 / 2.26     1.86 / 1.39     1.24 / 1.43       1.98 / 1.96       built-up: 2 and 9 smaller ones of some 900 left aside
#   0x14   511 / 210       10.7 / 4.2      13.2 / 14.0       none              built-up: the smallest of 95 % of about 100
#   0x1D   511 / 501       10.7 / 4.2      none              none
#   0x1E   none            564 / 474       46 / 35           none
# In all of the CD the smallest green on 0x15 is 1.66, on 0x1C 2.3. Built-up land on 0x1D is ours: without it the scale is empty.
# Roads without a number are lines of 0x15 too, else a main road had a gap wherever a piece of it has no `ref`: on CD 21462 10,118 of 31,528
# lines of category ROAD there have none (Great Britain).
LAYERS = {
    0x16: Layer({GREEN: 0, BUILT_UP: 5_000, SITE: 2_500, WATER: 0}, 1, 3, (RAILWAY, RIVER, MOTORWAY, MAIN_ROAD, ROAD),
                True, _kinds("hamlet")),                             # green and water by GroundRules
    0x15: Layer({GREEN: 1.66e6, BUILT_UP: 230e3, SITE: 380e3, WATER: 170e3}, 4, 2, (RIVER, MOTORWAY, MAIN_ROAD, ROAD),
                True, _kinds("village"), 15e3),
    0x1C: Layer({GREEN: 2.3e6, BUILT_UP: 1.2e6, SITE: 1.9e6, WATER: 1.8e6}, 15, 2, (MOTORWAY, MAIN_ROAD), False, _kinds("town"), 25e3),
    0x14: Layer({GREEN: 500e6, BUILT_UP: 13e6, WATER: 10e6}, 30, 1, (MOTORWAY,), False, _kinds("city")),
    0x1D: Layer({GREEN: 500e6, BUILT_UP: 5e6, WATER: 10e6}, 60, 1, (MOTORWAY,), False, _kinds("city")),
    0x1E: Layer({BUILT_UP: 46e6, WATER: 470e6}, 120, 1, (), False, frozenset()),
}
LARGEST_TILE, SMALLEST_TILE = 32_768, 64                              # vertex steps along a side; the first is that of CD 21462

# What the first maps had, for `GroundRules.old`: smallest areas, and how far an outline can move in vertex steps
OLD_SMALLEST = {0x16: {GREEN: 500, BUILT_UP: 2_000, SITE: 1_000, WATER: 300}, 0x15: {GREEN: 200e3, BUILT_UP: 200e3, SITE: 300e3, WATER: 20e3},
                0x1C: {GREEN: 1e6, BUILT_UP: 400e3, SITE: 2e6, WATER: 500e3}, 0x14: {GREEN: 200e6, BUILT_UP: 1e6, WATER: 10e6},
                0x1D: {GREEN: 500e6, BUILT_UP: 5e6, WATER: 50e6}, 0x1E: {BUILT_UP: 50e6, WATER: 250e6}}
OUTLINE_STEPS = {0x16: 5, 0x15: 5, 0x1C: 4, 0x14: 3, 0x1D: 3, 0x1E: 3}


class GroundRules(NamedTuple):
    """What a build can choose."""
    area_tolerance: float = 10         # metres an outline can move on 0x16, more on the coarser layers (`Layer.coarser`); 0: OUTLINE_STEPS
    outline_tolerance: Optional[float] = None      # the same for green areas; None: like the others
    small_parks: str = "usual"         # a key of greens.LIMITS
    meadows: bool = True               # those without a name are green
    pond: float = 300                  # m2, the smallest water on 0x16
    old: bool = False                  # the ground of the first maps: every green area from 500 m2, small areas on the far layers, roads of
                                       # class 3 as lines, no roundabouts, no roads without a number on 0x15. The other fields do not count then
    far_lines: Mapping[int, float] = FAR_LINES     # layer -> metres that a road or river can move on it; without one: Layer.line_tolerance
    far_outlines: Mapping[int, float] = FAR_OUTLINES      # layer -> metres that the outline of an area can move on it; without one: Layer.coarser
    minor_rings: bool = MINOR_RINGS    # roundabouts of class 2 are lines too

    def tolerance(self, category: int) -> float:
        return self.outline_tolerance if category == GREEN and self.outline_tolerance is not None else self.area_tolerance


# ------------------------------------------------------------------ features of the whole map, in CARIN units
class Surface(NamedTuple):
    category: int
    label: Optional[str]
    size: float                        # m2 of the whole area
    at: Tuple[int, int]                # label point
    shape: BaseGeometry
    tags: Tags = {}


class Course(NamedTuple):
    category: int
    label: Optional[str]
    form: int
    shape: BaseGeometry


def map_text(name: Optional[str]) -> Optional[str]:
    """A name as it is written on the map; None when there is none, or when the disc has no letters for it. One that is too long ends after a word."""
    name = " ".join((name or "").split())
    text = disc_text(name)                                            # puts "?" for what Latin-1 does not have
    if not text or text.count("?") != name.count("?"):
        return None
    return text if len(text) <= LONGEST_NAME else text[:LONGEST_NAME + 1].rpartition(" ")[0] or text[:LONGEST_NAME]


def category_of(tags: Tags) -> Optional[int]:
    """The category of an area, None for one that is not drawn as such; it can still be a part of the built-up area."""
    if tags.get("basin") in DRY_BASINS:
        return None
    return next((category for (key, value), category in CATEGORIES.items() if tags.get(key) == value), None)


def _label_point(shape: BaseGeometry) -> Tuple[int, int]:
    p = shape.centroid
    if not shape.contains(p):
        p = max(parts(shape), key=lambda part: part.area).representative_point()
    return round(p.x), round(p.y)


class _Metres:
    """Between CARIN units and metres around a latitude."""

    def __init__(self, lat: float):
        x, y = to_carin(1, 1)
        x0, y0 = to_carin(0, 0)
        self.kx, self.ky = METRES_PER_DEGREE * cos(radians(lat)) / (x - x0), METRES_PER_DEGREE / (y - y0)

    def of(self, shape: BaseGeometry) -> BaseGeometry:
        return scale(shape, self.kx, self.ky, origin=(0, 0))

    def of_all(self, shapes: Sequence[BaseGeometry]) -> List[BaseGeometry]:
        """`of` each of them, all at once."""
        return _stretched(shapes, self.kx, self.ky)

    def back(self, shape: BaseGeometry) -> BaseGeometry:
        return scale(shape, 1 / self.kx, 1 / self.ky, origin=(0, 0))

    def area(self, shape: BaseGeometry) -> float:
        return shape.area * self.kx * self.ky


def _stretched(shapes: Sequence[BaseGeometry], kx: float, ky: float, dx: float = 0.0, dy: float = 0.0) -> List[BaseGeometry]:
    """What `affine_transform(shape, [kx, 0, 0, ky, dx, dy])` makes of each, by the same sums, in one go for all."""
    def moved(at: np.ndarray) -> np.ndarray:
        x, y = at.T
        return np.column_stack((kx * x + 0.0 * y + dx, 0.0 * x + ky * y + dy))
    return list(transform(np.array(shapes, dtype=object), moved)) if len(shapes) else []


def _street_lines(graph: RoadGraph) -> List[BaseGeometry]:
    """The roads of the map, in CARIN units."""
    lines = [_units(r.points) for r in graph.roads if r.on_map and len(set(r.points)) > 1]
    return list(linestrings(np.array([p for line in lines for p in line], dtype=float), indices=np.repeat(np.arange(len(lines)), list(map(len, lines))))) \
        if lines else []


def _units(points: Iterable[LonLat]) -> List[Tuple[int, int]]:
    return [to_carin(*p) for p in points]


def _surfaces(ground: Ground, metres: _Metres, old: bool = False) -> List[Surface]:
    """The areas of the map. Grass and gardens with a name are among them, for `choose_greens`, but not with `old`."""
    rings: Dict[str, list] = defaultdict(list)                        # the parts of one multipolygon share a name
    for a in ground.areas:
        rings[a.osm].append(a)
    out, built = [], []
    for areas in rings.values():
        tags = areas[0].tags
        category, is_built = category_of(tags), any(item in BUILT_UP_TAGS for item in tags.items())
        if category is None and not old and tags.get("name") and is_a(tags, WITH_A_NAME):
            category = GREEN
        if category is None and not is_built:
            continue
        shape = unary_union([make_valid(Polygon(_units(a.outer), [_units(h) for h in a.holes])) for a in areas])
        found = parts(shape)
        if not found:
            continue
        shape = together(found)
        if is_built:
            built.append(shape)
        if category is not None:
            size = metres.area(shape)
            out.append(Surface(category, map_text(areas[0].name) if size >= NAMED_FROM else None, size, _label_point(shape), shape, tags))
    return out + _built_up(built, metres)


def _was_rounded(shape: BaseGeometry) -> bool:
    """Whether `buffer` met a knot that it could not solve in full precision. It then rounds all points of its answer to some decimals (here five),
    so one knot moves the outlines of all parts that were grown in the same call."""
    at = get_coordinates(shape)
    return bool((np.round(at, 7) == at).all())


def _grown_by_groups(shape: BaseGeometry, by: float) -> BaseGeometry:
    """`shape.buffer(by, join_style="mitre")`, made for each group of parts that grow together: of all parts at once it takes time that grows
    faster than their number. The parts come in the order that `buffer` gives them, from the right edge to the left."""
    pieces = parts(shape)
    grown = [p.buffer(by, join_style="mitre") for p in pieces]
    tree, groups, members = STRtree(grown), Joined(), {}
    for i, g in enumerate(grown):
        groups.top(i)
        for j in tree.query(g, predicate="intersects"):
            groups.join(i, int(j))
    for i in range(len(pieces)):
        members.setdefault(groups.top(i), []).append(i)
    out = [p for m in members.values()
           for p in parts(grown[m[0]] if len(m) == 1 else MultiPolygon([pieces[i] for i in m]).buffer(by, join_style="mitre"))]
    if len(out) < 2 or len({p.bounds[2] for p in out}) < len(out) or any(map(_was_rounded, out)):
        return shape.buffer(by, join_style="mitre")                         # nothing to put in order, an order that is not known, or see there
    return MultiPolygon(sorted(out, key=lambda p: -p.bounds[2]))


def _built_up(shapes: Sequence[BaseGeometry], metres: _Metres) -> List[Surface]:
    """The land with buildings as few large areas."""
    town = _grown_by_groups(unary_union([metres.of(s) for s in shapes]), GAP).buffer(-GAP, join_style="mitre")
    shapes = [metres.back(filled(part, SMALLEST_HOLE)) for part in parts(town)]
    return [Surface(BUILT_UP, None, metres.area(shape), _label_point(shape), shape) for shape in shapes]


def _joined(lines: Sequence[Sequence[Tuple[int, int]]]) -> List[BaseGeometry]:
    """Lines put together where exactly two ends meet."""
    lines = [LineString(points) for points in lines if len(set(points)) > 1]
    return parts(linemerge(lines), "LineString") if len(lines) > 1 else lines


def _railways(lines: Iterable[MapLine], metres: _Metres) -> List[Course]:
    """The longest track stays, and what runs beside it goes."""
    tracks = _joined([_units(line.points) for line in lines if line.kind in RAILWAYS and not line.tunnel])
    out, beside = [], Polygon()
    for track in sorted(map(metres.of, tracks), key=lambda t: -t.length):
        out += [Course(RAILWAY, None, 0, metres.back(part)) for part in parts(track.difference(beside), "LineString")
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


def _motorway_form(road: Road) -> int:
    return MOTORWAY_FORM if not road.roundabout and (road.highway == "motorway" or road.slip == BETWEEN) else SINGLE


def _roads(graph: RoadGraph, old: bool, minor_rings: bool) -> List[Course]:
    """Streets without through traffic are no main roads. Without `minor_rings` the roundabouts of class 2 are missing, and the roads end at them.
    With `old` class 3 is there too, no roundabout, and slip roads have the form of the motorway."""
    categories = {**ROAD_CATEGORIES, 3: ROAD} if old else ROAD_CATEGORIES
    pieces = defaultdict(list)
    for road in graph.roads:
        road_class = attributes(road).road_class
        if road_class not in categories or road.restricted or not road.on_map or (
                road.roundabout and (old or not minor_rings and categories[road_class] == ROAD)):
            continue
        category = categories[road_class]
        form = (MOTORWAY_FORM if old else _motorway_form(road)) if category == MOTORWAY else DUAL if road.oneway else SINGLE
        pieces[category, next(iter(road_numbers(road.ref)), None), form].append(_units(road.points))
    out = []
    for (category, number, form), lines in pieces.items():
        out += [Course(category, number, form, shape) for shape in _joined(lines)]
    return out


# ------------------------------------------------------------------ what a layer gets
def _around(ground: Ground, graph: RoadGraph, metres: _Metres, surfaces: Sequence[Surface]) -> Around:
    """What `choose_greens` looks at; `surfaces` are the grounds and the built-up area of the layer, in metres."""
    line = lambda road: metres.of(LineString(_units(road.points)))
    ways = [(road, attributes(road).road_class) for road in graph.roads if len(set(road.points)) > 1]
    main = [line(road) for road, road_class in ways if road.roundabout or (road.oneway and road_class <= 3)]
    motorways = [line(road) for road, _ in ways if road.highway in MOTORWAYS]
    beside = unary_union([m.buffer(BESIDE_MOTORWAY) for m in motorways])
    schools = [metres.of(make_valid(Polygon(_units(a.outer)))) for a in ground.areas if is_a(a.tags, SCHOOLS)]
    town = unary_union([s.shape for s in surfaces if s.category == BUILT_UP])
    return Around([s.shape for s in surfaces if s.category == SITE], town, list(polygonize(unary_union(main))), schools,
                  filled(clean(beside), float("inf")))


def _neighbours(surfaces: Sequence[Surface], gap: float, same_name: bool = False) -> List[List[Surface]]:
    """Groups of areas in which each is at most `gap` from another one, and with `same_name` has its name; the largest of a group is first."""
    tree, net = STRtree([s.shape for s in surfaces]), Joined()
    for i, s in enumerate(surfaces):
        for j in map(int, tree.query(s.shape, predicate="dwithin", distance=gap)):
            if not same_name or (s.label and s.label == surfaces[j].label):
                net.join(i, j)
    groups = defaultdict(list)
    for i, s in enumerate(surfaces):
        groups[net.top(i)].append(s)
    return [sorted(group, key=lambda s: -s.shape.area) for group in groups.values()]


def _sites(sites: Sequence[Surface]) -> Tuple[List[Surface], int]:
    """The grounds of 0x16, neighbours without a name as one; and how many are left to the built-up land for their size."""
    built = [s for s in sites if any(item in BUILT_UP_TAGS for item in s.tags.items())]
    small = {id(s) for group in _neighbours(built, GAP_OF_NEIGHBOURS) if sum(s.shape.area for s in group) < SITE_IN_TOWN for s in group}
    wanted = [Patch(s.tags, s.label, s.shape) for s in sites if id(s) not in small]
    return [Surface(SITE, p.label, 0, (0, 0), plain(p.shape, SITE_STRIP, SITE_STRIP, SITE_HOLE), p.tags) for p, _ in join_nameless(wanted)], len(small)


def _whole_waters(waters: Sequence[Surface], same_name: bool = False) -> List[Surface]:
    """What OpenStreetMap has cut into pieces is one, with the name of the largest piece that has one; with `same_name` only pieces of one name."""
    out = []
    for group in _neighbours(waters, TOUCHING, same_name):
        shape = group[0].shape if len(group) == 1 else closed(unary_union([s.shape for s in group]), TOUCHING + 0.02)
        out.append(group[0]._replace(label=next((s.label for s in group if s.label), None), shape=shape, size=shape.area))
    return out


def _waters(waters: Sequence[Surface]) -> List[Surface]:
    """Those of 0x16: here two waters that touch keep their names."""
    return [Surface(WATER, p.label, 0, (0, 0), filled(p.shape, SITE_HOLE), p.tags)
            for p, _ in join_nameless([Patch(s.tags, s.label, s.shape) for s in _whole_waters(waters, same_name=True)], TOUCHING)]


def _without_doubles(surfaces: Sequence[Surface]) -> List[Surface]:
    """Without the built-up areas that are one ground of the layer and nothing else."""
    sites = [s.shape for s in surfaces if s.category == SITE]
    tree = STRtree(sites)
    return [s for s in surfaces if s.category != BUILT_UP
            or not any(sites[i].intersection(s.shape).area >= SAME * s.shape.area for i in tree.query(s.shape))]


COVERED_BY, COVERED_WITHIN = 30, 100.0          # measured on three areas: with these the town is most like that of the CD on both far layers


def _town_below(surfaces: Sequence[Surface], reach: float, hole: float, not_drawn: Sequence[BaseGeometry] = ()) -> List[Surface]:
    """The built-up area goes on under the smaller areas that lie in it: those with half of their outline within `reach` metres of it. So it does
    over parks and woods that are too small for the layer, `not_drawn`, if it is COVERED_BY times as large and
    within COVERED_WITHIN metres; a wood behind another one follows."""
    others = [s.shape for s in surfaces if s.category != BUILT_UP]
    trees = STRtree(others), STRtree(not_drawn)

    def possible(town: BaseGeometry, by: float, shapes: Sequence[BaseGeometry], tree: STRtree, times: float = 1) -> bool:
        """Whether `beside` can find anything once the town has grown by so much. Growing a large town takes long."""
        x0, y0, x1, y1 = town.bounds
        by = MITRE * by + 1                                           # as far as a corner goes
        return any(times * shapes[i].area < town.area for i in tree.query(rectangle(x0 - by, y0 - by, x1 + by, y1 + by)))

    def beside(town: BaseGeometry, near: BaseGeometry, shapes: Sequence[BaseGeometry], tree: STRtree, times: float = 1) -> Dict[int, BaseGeometry]:
        near = Large(near)
        return {i: shapes[i] for i in tree.query(near.shape) if times * shapes[i].area < town.area
                and near.part(shapes[i].boundary).length >= shapes[i].length / 2}

    out = []
    for s in surfaces:
        if s.category == BUILT_UP:
            covered: Dict[int, BaseGeometry] = {}
            town = s.shape
            while possible(town, COVERED_WITHIN, not_drawn, trees[1], COVERED_BY):
                near = grown(town, COVERED_WITHIN)
                more = {i: shape for i, shape in beside(town, near, not_drawn, trees[1], COVERED_BY).items() if i not in covered}
                if not more:
                    break
                covered.update(more)
                town = clean(unary_union([town, *more.values()]))
            around = beside(town, grown(town, reach), others, trees[0]) if possible(town, reach, others, trees[0]) else {}
            s = s._replace(shape=filled(closed(unary_union([town, *around.values()]), reach), hole))
        out.append(s)
    return out


class _Drawing:
    """The areas of every layer, with the outline that is drawn."""

    def __init__(self, ground: Ground, graph: RoadGraph, metres: _Metres, rules: GroundRules, edge: BaseGeometry,
                 streets: Sequence[BaseGeometry]):
        """`streets` as `_street_lines` gives them."""
        self.ground, self.graph, self.metres, self.rules, self.edge = ground, graph, metres, rules, edge
        self.surfaces = [_visible(s, edge) for s in _surfaces(ground, metres, rules.old) if s.shape.intersects(edge)]
        self.streets = metres.of_all(streets)
        self.street_tree = STRtree(self.streets)
        self.waters: Optional[List[Surface]] = None                   # of the far layers, in metres
        self.sizes: List[int] = []                                    # of the green areas on 0x16
        self.left_out: Counter = Counter()                            # green areas
        self.others_left_out: Counter = Counter()

    def of(self, block_type: int) -> List[Surface]:
        layer = LAYERS[block_type]
        if self.rules.old:
            smallest = OLD_SMALLEST[block_type]
            outline = lambda s: filled(s.shape, smallest[s.category] / self.metres.area(rectangle(0, 0, 1, 1)))
            # a filled hole counts for the size that is stored: it is that of what is drawn
            return [s._replace(size=self.metres.area(shape), shape=shape) for s in self.surfaces
                    if s.size >= smallest.get(s.category, float("inf")) for shape in [outline(s)]]
        found = self._close(layer, self._in_metres(lambda s: s.category in layer.smallest)) if block_type == 0x16 else self._far(layer)
        out = [s for s in map(self._drawn(layer, block_type), found) if s.size > 0]
        if block_type == 0x16:
            self.sizes = sorted(round(s.size) for s in out if s.category == GREEN)
        return [_visible(s, self.edge) for s in out]

    def _in_metres(self, wanted: Callable[[Surface], bool]) -> List[Surface]:
        return [s._replace(shape=clean(self.metres.of(s.shape))) for s in self.surfaces if wanted(s)]

    def _close(self, layer: Layer, own: Sequence[Surface]) -> List[Surface]:
        of = lambda category: [s for s in own if s.category == category]
        sites, in_town = _sites(of(SITE))
        waters = _waters(of(WATER))
        ground = [s for s in (*of(BUILT_UP), *sites) if s.shape.area >= layer.smallest[s.category]]
        drawn = [s for s in waters if s.shape.area >= self.rules.pond]
        small = sum(s.shape.area < layer.smallest[SITE] for s in sites)
        self.others_left_out = +Counter({f"grounds under {SITE_IN_TOWN} m2 in built-up land, which has its colour there": in_town,
                                         f"other grounds under {layer.smallest[SITE]} m2": small,
                                         f"waters under {self.rules.pond:g} m2": len(waters) - len(drawn)})
        ground += drawn
        greens, self.left_out = choose_greens([Patch(s.tags, s.label, s.shape) for s in of(GREEN)],
                                              _around(self.ground, self.graph, self.metres, ground), LIMITS[self.rules.small_parks],
                                              self.rules.meadows)
        ground += [Surface(GREEN, g.label, 0, (0, 0), g.shape, g.tags) for g in greens]
        return _town_below(_without_doubles(ground), 2.5 * (self.rules.area_tolerance or 10), TOWN_HOLE)

    def _far(self, layer: Layer) -> List[Surface]:
        if self.waters is None:                                       # the same on all far layers
            self.waters = _whole_waters(self._in_metres(lambda s: s.category == WATER))
        counts = lambda s: s.category != WATER and s.category in layer.smallest and (
            s.size >= layer.smallest[s.category] or s.category == GREEN and 0 < layer.town_covers <= s.size)
        own = [*self._in_metres(counts), *self.waters]
        ground = [s._replace(shape=filled(s.shape, layer.smallest[s.category])) for s in own if s.size >= layer.smallest[s.category]
                  and (s.label or s.category != GREEN or category_of(s.tags) == GREEN)]
        too_small = [s.shape for s in own if s.category == GREEN and 0 < layer.town_covers <= s.size < layer.smallest[GREEN]]
        hole = max(layer.smallest[BUILT_UP], layer.smallest.get(GREEN, 0) if layer.town_covers else 0)      # fields between such parks too
        return _town_below(_without_doubles(ground), 2.5 * layer.coarser * (self.rules.area_tolerance or 10), hole, too_small)

    def _drawn(self, layer: Layer, block_type: int) -> Callable[[Surface], Surface]:
        def drawn(s: Surface) -> Surface:
            tolerance = self.rules.far_outlines.get(block_type) or self.rules.tolerance(s.category) * layer.coarser
            fewer = self._dry_streets if block_type == 0x16 and s.category == WATER else simpler
            shape = self.metres.back(fewer(s.shape, tolerance) if tolerance else s.shape)
            return s._replace(shape=shape, size=self.metres.area(shape), at=_label_point(shape) if not shape.is_empty else s.at)
        return drawn

    def _dry_streets(self, water: BaseGeometry, tolerance: float) -> BaseGeometry:
        """`simpler`, but no street that lay beside the water is in it afterwards. One over a bridge can have more of it in the water: as
        much as its two banks can move."""
        out = []
        for p in parts(water):
            near = [self.streets[i] for i in self.street_tree.query(p, predicate="dwithin", distance=tolerance)]
            wet, by, line = [p.intersection(s).length for s in near], tolerance, p
            while near and by >= 0.5:
                fewer = simpler(p, by)
                if all(fewer.intersection(s).length <= was + (2 * by if was > WET else WET) for s, was in zip(near, wet)):
                    line = fewer
                    break
                by /= 2
            out += parts(line if near else simpler(p, tolerance))
        return clean(together(out))


def _beside_the_streets(shape: BaseGeometry, tolerance: float, streets: Sequence[BaseGeometry], tree: STRtree) -> BaseGeometry:
    """The line of a river with fewer points, that crosses the same streets as before."""
    crossed = lambda line: {int(i) for i in tree.query(line, predicate="intersects")}
    full = crossed(shape)
    while tolerance >= 0.5:
        line = shape.simplify(tolerance)
        if crossed(line) == full:
            return line
        tolerance /= 2
    return shape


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
    return [ring for half in halves for part in parts(polygon.intersection(half, grid_size=1)) for ring in _without_holes(part)]


class _Tiles:
    """The features of one layer, and its tiles."""

    def __init__(self, block_type: int, root: Tuple[int, int, int], country_id: int, limit: int, surfaces: Sequence[Surface],
                 courses: Sequence[Course], places: Sequence[PlacePoint], outline_steps: Callable[[int], int], streets: Sequence[BaseGeometry] = (),
                 line_tolerance: float = 0, metres: Optional[_Metres] = None):
        """`outline_steps`: by how many steps the outline of an area of a category can still move. `streets` that a river keeps to its side of.
        `line_tolerance`: by how many `metres` a line can move between the points where it meets others; 0: that of the layer, which does not look for such points."""
        layer = LAYERS[block_type]
        self.block_type, self.country_id, self.limit = block_type, country_id, limit
        self.corner, self.step = root[:2], 1 << SHIFTS[block_type]
        steps = lambda s: affine_transform(s, [1 / self.step, 0, 0, 1 / self.step, -root[0] / self.step, -root[1] / self.step])
        plainer = lambda shape, tolerance: shape.simplify(tolerance) if tolerance else shape
        self.surfaces = [s._replace(label=s.label if layer.area_names else None, shape=make_valid(plainer(steps(s.shape), outline_steps(s.category))))
                         for s in surfaces]
        streets = _stretched(streets, 1 / self.step, 1 / self.step, -root[0] / self.step, -root[1] / self.step)
        tree = STRtree(streets)
        line = lambda c: _beside_the_streets(steps(c.shape), layer.line_tolerance, streets, tree) if c.category == RIVER and streets \
            else steps(c.shape).simplify(layer.line_tolerance)
        own = [c for c in courses if c.category in layer.lines]
        if line_tolerance:
            fewer = thinned_net([[(round(x), round(y)) for x, y in c.shape.coords] for c in own], (metres.kx, metres.ky), line_tolerance)
            self.courses = [c._replace(shape=steps(LineString(points))) for c, points in zip(own, fewer)]
        else:
            self.courses = [c._replace(shape=line(c)) for c in own]
        self.crossing = bool(line_tolerance)                          # two sides of one line can cross after that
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
                     for part in self._inside(c.shape, edge, frame)
                     for points in [self._units(part)] if len(points) > 1]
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

    def _inside(self, line: BaseGeometry, edge: BaseGeometry, frame: Box) -> Iterable[Sequence[Tuple[float, float]]]:
        """The parts of a line in a tile. Shapely also cuts it where it crosses itself."""
        if self.crossing:
            return clip_line([(round(x), round(y)) for x, y in line.coords], frame)
        return [part.coords for part in parts(line.intersection(edge), "LineString")]

    def _areas(self, surface: Surface, edge: BaseGeometry) -> Iterator[Area]:
        for part in parts(surface.shape.intersection(edge, grid_size=1)):
            for ring in _without_holes(part):
                points = self._units(ring.exterior.coords[:-1])
                if ring.area >= 1:
                    yield Area(surface.category, surface.label, surface.size, surface.at, points)


def _visible(surface: Surface, edge: BaseGeometry) -> Surface:
    """With a label point on the map: an area that runs over its edge can have its middle outside."""
    if surface.label is None or edge.contains(Point(surface.at)):
        return surface
    inside = parts(surface.shape.intersection(edge))
    return surface._replace(at=_label_point(together(inside))) if inside else surface


class DrawnGround(NamedTuple):
    layers: Dict[int, List[Tuple[Box, bytes]]]       # the tiles of all six scale layers, by record of the layer directory
    greens: Tuple[int, ...]            # m2 of the green areas on 0x16, going up; none with `GroundRules.old`
    left_out: Mapping[str, int]        # how many green areas it does not have, by reason
    others_left_out: Mapping[str, int] = {}          # grounds and waters that are too small for it


def draw_ground(ground: Ground, places: Sequence[PlacePoint], graph: RoadGraph, root: Tuple[int, int, int], country_id: int, *,
                rules: GroundRules = GroundRules(), limit: int = USUAL_LIMIT, jobs: int = 1) -> DrawnGround:
    """The tiles of all six scale layers over the root square `root` (west, south, side; CARIN units), by record of the layer
    directory: {index: [(box, block), ...]}, as `carin.osm.disc.build_database` takes them.

    The tiles of a layer cover the root square without gaps. `limit` is the most bytes in one; BlockTooLarge is raised when a
    tile of SMALLEST_TILE steps still has more. The ground has to reach over the whole root square, which is larger than the
    box of the roads: where the extract ends, the map is bare. `country_id` is the country of the road numbers. `jobs` processes share the
    layers.
    """
    x, y, side = root
    edge = rectangle(x, y, x + side, y + side)
    metres = _Metres(to_wgs84(x, y + side // 2)[1])
    streets = _street_lines(graph)
    drawing = _Drawing(ground, graph, metres, rules, edge, streets)
    give_back()
    courses = [*_railways(ground.lines, metres), *_rivers(ground.lines, metres), *_roads(graph, rules.old, rules.minor_rings)]

    def layer(block_type: int) -> Tuple[List[Tuple[Box, bytes]], tuple]:
        """Its tiles, and what 0x16 tells about the areas."""
        outline_steps = lambda category: OUTLINE_STEPS[block_type] if rules.old or not rules.tolerance(category) else 0
        lines = [c for c in courses if c.category != ROAD or c.label] if rules.old and block_type == 0x15 else courses
        tiles = _Tiles(block_type, root, country_id, limit, drawing.of(block_type), lines, places, outline_steps,
                       streets if block_type == 0x16 and not rules.old else (), 0 if rules.old else rules.far_lines.get(block_type, 0), metres).tiles
        return tiles, (tuple(drawing.sizes), dict(drawing.left_out), dict(drawing.others_left_out))

    found = dict(zip(LAYERS, shared_out(layer, list(LAYERS), jobs)))
    return DrawnGround({AREA_LAYERS[block_type]: tiles for block_type, (tiles, _) in found.items()}, *found[0x16][1])


def ground_layers(*args, **options) -> Dict[int, List[Tuple[Box, bytes]]]:
    """The layers of `draw_ground`."""
    return draw_ground(*args, **options).layers
