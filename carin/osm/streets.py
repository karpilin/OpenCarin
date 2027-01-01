"""Road graph -> street tiles (BLOCK_TYPE 0x00), and the main roads as lines for the scale layer 0x16.

Steps, with the rules of docs/carindb/03-road-network.md 6.7 that they keep:

1. `cut_roads`: every point is rounded to the grid of the tiles (steps of 64 CARIN units, 0.8 m x 1.3 m in England), and
   every road is cut where it crosses a tile edge. Only cut points lie on an edge, and no two cuts share a point: the second road
   at a point takes the next free one along the edge. Ends of roads that are not one node in OpenStreetMap stay apart too.
2. `number_pieces`, for a map with addresses: long pieces with houses along them are cut, because the software leads to a
   whole segment and not to a house on it (run in the emulator), and every piece gets the numbers of its houses.
3. `build_street_tiles`: one `Tile00` per tile. The start node of a segment is its end with the lower (x, y), and the
   one-way bits and the house numbers are turned with it. A cut point is an edge node (section 6) when the tile beyond the
   edge exists, else a dead end. No two segments leave a node with the same bearing byte. Segments are sorted by road
   class, then `Label`, so the pieces of a street with one class are one run of section 4 (`street_runs`), which is what one
   link of the street directory 0x0E can name. Names are lower case, sorted, and every segment has a place, unnamed ones
   too. Shape points that the line hardly needs are left out (`thin.py`); length and bearings are those of the full line.
4. `rules.place_rules` may add banned turns and closed passages (section 10).
5. `link_street_tiles`: once the sectors of all tiles are known, edge nodes get the BLOCK_ID of the neighbour and the
   offset of their twin there, and the entries of section 10 the BLOCK_ID and offset of their target. This changes no size.

`coarse.py` makes the coarser road level from finished tiles, between steps 4 and 5. Not written: signposts, TMC references.
"""
from __future__ import annotations

import math
import struct
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from dataclasses import dataclass, field
from functools import lru_cache
from typing import AbstractSet, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

from carin.parser.cf1.tile00 import Node, Seg, Tile00
from carin.parser.geometry import VERTEX_SHIFT
from carin.parser.iso import to_carin, to_wgs84
from carin.serializer.scale_layer import MAIN_ROAD, ROAD, Box, Line, clip_line
from carin.serializer.search import sort_key

from .graph import BETWEEN, OFF, ON, WALKWAYS, Filed, Joined, LonLat, Plane, Road, RoadGraph
from .jobs import shared_out
from .names import road_numbers
from .numbers import NO_NUMBERS, Address, Houses, Numbers, locate, nearest_on, number_ranges
from .thin import RING_TOLERANCE, ROAD_TOLERANCE, Whole, thinned
from .timing import stage

STEP = 1 << VERTEX_SHIFT           # CARIN units per grid step
MAX_SHAPE = 253                    # shape points of one segment (OpenLion's limit; 80 is the most in a sample of a GB CD)
MAX_TILE = 0xFFFF                  # offsets in a tile are u16

Key = Tuple[int, int]              # column and row of a tile in the grid
Point = Tuple[int, int]            # grid steps, from the south-west corner of the grid or of a tile


# ------------------------------------------------------------------ road attributes
# highway -> (road class +0x10, speed +0x0A, form of way +0x0B low nibble). Source: the BMW GB CD 21462 itself. 2,447 of its
# segments around Chislehurst were matched with OpenStreetMap by position and direction, and each row is what most of
# the segments matched with that highway value carry. On the 2,237 matched segments of classes 0 to 5 the table gives the disc's
# class for 84 %, the speed for 86 % and the form for 98 %. The speed byte is a category per kind of road, not the limit; 0x80 in
# it is "built-up area". Those shares were measured before slow streets were told apart: class 5 is the street of a 20 mph zone, with
# the 20 mph category that class 4 never has. OSM has `maxspeed` for them; docs/carindb/14-osm-disc.md 3.1 says how well it fits.
#
# Motorways and slip roads were measured in the same way at junction 3 of the M25, around Kidbrooke and around Chislehurst, and are
# alike on that CD and on DVD 21729. All 6.5 km of motorway_link are class 0. They have the form of what they are for: 1 onto the
# motorway, 2 off it, 3 from one to another. For a trunk_link no tag tells the class, but the roads at its ends do
# (`rules.mark_slips`): from trunk road to trunk road it is class 1 (2.1 of 3.0 km on both discs), else class 2 (4.7 of 6.5 km, the
# rest class 3). Its forms are the same three from 8 on; the CD writes 8 or 9 for some of those between two trunk roads.
#
# Pedestrian streets (`graph.WALKWAYS`) were measured in nine places, from Bromley to Leeds: 29.4 km of highway=pedestrian lines. The
# commonest row on both discs is class 6, closed in both directions, with the speed byte 0x82 and the form 12.
MOTORWAY, DUAL, SINGLE = 0, 4, 12                                     # form of way
MOTORWAY_SLIP, OTHER_SLIP = 0, 7                                      # and of slip roads: this plus ON, OFF or BETWEEN
LOCAL = (4, 0x8B, SINGLE)
KINDS = {
    "motorway": (0, 0x1F, MOTORWAY), "motorway_link": (0, 0x1F, MOTORWAY_SLIP + ON),
    "trunk": (1, 0x90, SINGLE), "trunk_link": (2, 0x96, OTHER_SLIP + ON),
    "primary": (2, 0x8B, SINGLE), "primary_link": (2, 0x8B, SINGLE),
    "secondary": (3, 0x8B, SINGLE), "secondary_link": (3, 0x8B, SINGLE),
    "tertiary": (3, 0x8B, SINGLE), "tertiary_link": (3, 0x8B, SINGLE),
}
TRUNKS_CLASS = 1                                                      # of a trunk_link between two trunk roads
FAST_TRUNK_KMH, FAST_TRUNK = 80, 0x96                                 # 50 mph
SLOW_KMH, SLOW = 32, 0x85                                             # a limit up to this one, 20 mph, and its speed byte
WALKWAY = (6, 0x82, SINGLE)
SLOW_LOCAL_CLASS = 5                                                  # tertiary roads that are main roads keep class 3
DUAL_WHEN_ONEWAY = ("trunk", "primary", "secondary")
WITH_FLOW, AGAINST_FLOW = 0x10, 0x20                                  # one-way bits of +0x0B; both: closed to vehicles
ORDINARY, ROUNDABOUT = 0x20, 0x26                                     # junction byte +0x11
WIDE, NARROW, BRIDGE = 0x1082, 0x1080, 0x0800                         # flags +0x1C
MAIN_CLASS = 2                                                        # classes up to this one are main roads
RESTRICTED_CLASS, RESTRICTED_SUBTYPE = 6, 3                           # +0x10 of a destination that is no way through: 0x36
HAS_NUMBERS = 0x01                                                    # bit of +0x1D

# node flags, by the number of segments that meet (from six street tiles of the same CD)
INNER_FLAGS, INNER_JUNCTION = {1: 0xD100, 2: 0xD500}, 0xD000
EDGE_FLAGS, EDGE_JUNCTION = {1: 0xE500}, 0xF000


class Attributes(NamedTuple):
    road_class: int
    speed: int
    form: int
    junction: int
    flags: int


def slow(road: Road) -> bool:
    """With a limit of 20 mph or less. A living street without a limit is one too."""
    return road.limit_kmh <= SLOW_KMH if road.limit_kmh is not None else road.highway == "living_street"


def slip_role(form: int) -> int:
    """ON, OFF or BETWEEN for the form of a slip road, else 0. The byte +0x18 repeats it."""
    return next((form - first for first in (MOTORWAY_SLIP, OTHER_SLIP) if form - first in (ON, OFF, BETWEEN)), 0)


def attributes(road: Road) -> Attributes:
    """The attribute bytes of a road's segments (one-way bits not included)."""
    if road.on_foot:
        return Attributes(*WALKWAY, ORDINARY, NARROW | (BRIDGE if road.bridge else 0))
    road_class, speed, form = LOCAL if road.local else KINDS[road.highway]
    if road.highway == "trunk" and (road.limit_kmh or 0) >= FAST_TRUNK_KMH:
        speed = FAST_TRUNK
    if slow(road):
        if road.local:
            road_class, speed = SLOW_LOCAL_CLASS, SLOW
        elif road.highway == "tertiary":
            speed = SLOW
    if road.slip:
        form = (MOTORWAY_SLIP if road.highway == "motorway_link" else OTHER_SLIP) + road.slip
    if road.trunks:
        road_class = TRUNKS_CLASS
    if road.oneway and road.highway in DUAL_WHEN_ONEWAY:
        form = DUAL
    if road.roundabout:
        form = SINGLE                                                 # whatever road it is part of: all 77,870 on the GB CD GBR_IR_13_14
    flags = NARROW if road.oneway and road_class > MAIN_CLASS else WIDE
    return Attributes(RESTRICTED_CLASS if road.restricted else road_class, speed, form,
                      ROUNDABOUT if road.roundabout else ORDINARY, flags | (BRIDGE if road.bridge else 0))


def subtype(road: Road) -> int:
    """Bits 4 to 6 of +0x10: what kind of class 6 a road is, 0 in the other classes."""
    if road.on_foot:
        return WALKWAYS[road.highway][not road.name]
    return RESTRICTED_SUBTYPE if road.restricted else 0


def on_disc(road: Road) -> bool:
    """Service roads without a name are left out, as on the BMW CDs (9 of 48 km of them in the area compared), except those
    that join a street to the rest of the map."""
    return road.on_map


# quotes and dashes without a Latin-1 form
PUNCTUATION = str.maketrans({**dict.fromkeys("\u2018\u2019\u201b\u2032", "'"), **dict.fromkeys("\u201c\u201d\u201e", '"'),
                             **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")})
STROKES = str.maketrans("\u0142\u0111\u0127\u0167\u0131", "ldhti")            # letters that Unicode does not take apart


def disc_text(text: str) -> str:
    """A name as the disc stores it: lower case Latin-1, single blanks. Curly quotes and long dashes become plain ones; other
    letters lose their accents, or become '?'. Nothing is left of a name in another script, else all of them would be '??'."""
    if text.isascii():                                         # most names: nothing to take apart
        return " ".join(text.lower().replace("\0", "").split())
    out = []
    for ch in text.lower().translate(PUNCTUATION).translate(STROKES):
        if ord(ch) > 0xFF:
            ch = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        out.append(ch.encode("latin-1", "replace").decode("latin-1"))
    name = " ".join("".join(out).lower().replace("\0", "").split())            # a sign such as (TM) comes apart into capitals
    return "" if any(map(str.isalnum, text)) and not any(map(str.isalnum, name)) else name


# ------------------------------------------------------------------ the grid
SMALLEST_TILE = 8_192             # CARIN units, a side of a street tile: 100 m x 160 m in England


@dataclass(frozen=True)
class TileGrid:
    """Equal tiles over a square root. The defaults are the tile size of the BMW GB CD around London."""
    x0: int                       # south-west corner, CARIN units
    y0: int
    side: int                     # of the root square, CARIN units
    width: int = 131_072          # of a tile
    height: int = 65_536

    def __post_init__(self):
        if self.side % self.width or self.side % self.height or self.width % STEP or self.height % STEP:
            raise ValueError("the root must hold whole tiles, and a tile whole grid steps")

    @property
    def steps(self) -> Tuple[int, int]:
        """Grid steps of a tile in x and y."""
        return self.width // STEP, self.height // STEP

    def __contains__(self, key: Key) -> bool:
        return 0 <= key[0] < self.side // self.width and 0 <= key[1] < self.side // self.height

    def smaller(self) -> Optional["TileGrid"]:
        """The same root in tiles of half the size, the longer side halved; None when they are as small as they get."""
        width, height = (self.width // 2, self.height) if self.width > self.height else (self.width, self.height // 2)
        return TileGrid(self.x0, self.y0, self.side, width, height) if min(width, height) >= SMALLEST_TILE else None

    def box(self, key: Key) -> Box:
        x, y = self.x0 + key[0] * self.width, self.y0 + key[1] * self.height
        return x, y, x + self.width, y + self.height


SMALLEST_ROOT = 524_288           # CARIN units: 6.6 km x 10.5 km in England
ROOT_LATTICE = 32_768             # corners are rounded to this


def grid_for(box: Tuple[float, float, float, float]) -> TileGrid:
    """The grid for a map of (west, south, east, north) in degrees: the smallest root around the middle of the box."""
    (x0, y0), (x1, y1) = to_carin(box[0], box[1]), to_carin(box[2], box[3])
    if x0 > x1 or y0 > y1:
        raise ValueError(f"box {box}: west and south must come first")
    side = SMALLEST_ROOT
    while side < max(x1 - x0, y1 - y0) + ROOT_LATTICE:
        side *= 2
    corner = [round(((a + b) / 2 - side / 2) / ROOT_LATTICE) * ROOT_LATTICE for a, b in ((x0, x1), (y0, y1))]
    return TileGrid(corner[0], corner[1], side)


@lru_cache(maxsize=4096)
def step_metres(grid: TileGrid, row: Optional[int] = None) -> Tuple[float, float]:
    """Length of a grid step in x and in y, in metres: in the middle of a row of tiles, or of the root. A step in x is shorter farther north, by
    a fifth from the south of England to the north of Scotland."""
    x, y = grid.x0, grid.y0 + (grid.side // 2 if row is None else row * grid.height + grid.height // 2)
    (lon0, lat0), (lon1, lat1) = to_wgs84(x, y), to_wgs84(x + STEP, y + STEP)
    plane = Plane(lat0)
    return (lon1 - lon0) * plane.kx, (lat1 - lat0) * plane.ky


# ------------------------------------------------------------------ cutting
class Piece(NamedTuple):
    points: Tuple[Point, ...]      # two or more, in steps from the south-west corner of the grid; the ends differ
    road: Road
    numbers: Numbers = Numbers()   # of its houses, seen from the first point to the last


def snap(lonlat: LonLat, grid: TileGrid) -> Point:
    """Nearest grid point that is not on a tile edge: edges are for cut points."""
    (x, y), (w, h) = to_carin(*lonlat), grid.steps
    u, v = round(x / STEP) - grid.x0 // STEP, round(y / STEP) - grid.y0 // STEP
    return u + (u % w == 0), v + (v % h == 0)


NEAR = sorted(((du, dv) for du in range(-4, 5) for dv in range(-4, 5)), key=lambda d: (d[0] ** 2 + d[1] ** 2, d))


def _free_inside(point: Point, taken: AbstractSet[Point], steps: Tuple[int, int]) -> Point:
    """The nearest grid point to `point`, itself to begin with, that is not in `taken`, in the same tile and not on its edge."""
    (u, v), (w, h) = point, steps
    for du, dv in NEAR:
        if 0 < u % w + du < w and 0 < v % h + dv < h and (u + du, v + dv) not in taken:
            return u + du, v + dv
    raise ValueError(f"too many roads end at the grid point {point}")


class Ends:
    """Where the ends of roads lie: each at the grid point nearest to its node of OpenStreetMap (`snap`), but two nodes get one point
    only when roads too short for the grid join them. Otherwise the disc would have a junction that does not exist. The node
    that comes first in the order of the roads keeps its point, the other ones take the nearest free one."""

    def __init__(self, roads: Iterable[Road], grid: TileGrid):
        self.grid = grid
        self.moved: Dict[int, Point] = {}                    # OSM node -> its point, where that is not the nearest one
        at: Dict[Point, Dict[int, None]] = defaultdict(dict)                   # its nodes, in order
        joined = Joined()
        for road in roads:
            if on_disc(road):
                for node, position in ((road.start, road.points[0]), (road.end, road.points[-1])):
                    at[snap(position, grid)][node] = None
                if self.vanishes(road):
                    joined.join(road.start, road.end)
        self.taken: Set[Point] = set(at)
        for point, nodes in at.items():
            if len(nodes) > 1:
                places = {joined.top(next(iter(nodes))): point}
                for node in nodes:
                    top = joined.top(node)
                    if top not in places:
                        places[top] = _free_inside(point, self.taken, grid.steps)
                        self.taken.add(places[top])
                    if places[top] != point:
                        self.moved[node] = places[top]

    def vanishes(self, road: Road) -> bool:
        """The road is shorter than a grid step: it lies on one grid point."""
        first = snap(road.points[0], self.grid)
        return all(snap(p, self.grid) == first for p in road.points[1:])

    def point(self, node: int, position: LonLat) -> Point:
        return self.moved.get(node) or snap(position, self.grid)

    def split(self, point: Point) -> Point:
        """A free point at or beside `point`, for a cut inside a road, where no other road may begin."""
        free = _free_inside(point, self.taken, self.grid.steps)
        self.taken.add(free)
        return free


def _open_parts(run: List[Point], ends: Ends) -> List[List[Point]]:
    """`run` cut into parts whose ends differ and that have at most MAX_SHAPE points between the ends."""
    if len(run) < 2:
        return []
    if run[0] == run[-1]:
        at = max(range(len(run)), key=lambda i: abs(run[i][0] - run[0][0]) + abs(run[i][1] - run[0][1]))
        if run[at] == run[0]:
            return []
    elif len(run) > MAX_SHAPE + 2:
        at = len(run) // 2
    else:
        return [run]
    cut = ends.split(run[at])
    return _open_parts([p for p in run[:at] if p != cut] + [cut], ends) + _open_parts([cut] + [p for p in run[at + 1:] if p != cut], ends)


def _cut(points: Sequence[Point], steps: Tuple[int, int], cuts: Optional[Set[Point]]) -> Iterable[Tuple[Key, List[Point]]]:
    """(tile, points) of a polyline whose points are not on tile edges; neighbouring parts share the point on the edge. `cuts` are
    the points on edges where a road is cut already: a cut takes the nearest free one along the edge and is added. None: cuts can share a point."""
    tile = [points[0][0] // steps[0], points[0][1] // steps[1]]
    run = [points[0]]
    for a, b in zip(points, points[1:]):
        crossings = []
        for k in (0, 1):
            lo, hi = sorted((a[k], b[k]))
            for edge in range((lo // steps[k] + 1) * steps[k], hi, steps[k]):
                crossings.append(((edge - a[k]) / (b[k] - a[k]), k, edge))
        for t, k, edge in sorted(crossings):
            j = 1 - k
            other = round(a[j] + t * (b[j] - a[j]))
            lowest, highest = tile[j] * steps[j] + 1, (tile[j] + 1) * steps[j] - 1               # never a tile corner
            other = min(max(other, lowest), highest)
            point = (edge, other) if k == 0 else (other, edge)
            if cuts is not None:
                places = (p for d in range(steps[j]) for p in (other + d, other - d) if lowest <= p <= highest)
                point = next(p for p in ((edge, q) if k == 0 else (q, edge) for q in places) if p not in cuts)
                cuts.add(point)
            if point != run[-1]:
                run.append(point)
            yield (tile[0], tile[1]), run
            run = [point]
            tile[k] += 1 if b[k] > a[k] else -1
        if b != run[-1]:
            run.append(b)
    yield (tile[0], tile[1]), run


def cut_roads(graph: RoadGraph, grid: TileGrid, *, shared_cuts: bool = False) -> Dict[Key, List[Piece]]:
    """The pieces of the roads that go on the disc, per tile. Tiles outside the grid can be among them.

    No two roads are cut at one point of a tile edge, nor is one road cut there twice: at an edge node the software goes on in the
    neighbour tile, and one with two roads would join them although they do not meet. The roads are cut in the order of the graph, the later one gives way.
    `shared_cuts` leaves that out, to show in the emulator what it is good for (evidence/checks/osm_disc.py)."""
    tiles: Dict[Key, List[Piece]] = defaultdict(list)
    ends = Ends(graph.roads, grid)
    cuts: Optional[Set[Point]] = None if shared_cuts else set()
    for road in graph.roads:
        if not on_disc(road) or ends.vanishes(road):
            continue
        points = [ends.point(road.start, road.points[0])]
        for q in [snap(p, grid) for p in road.points[1:-1]] + [ends.point(road.end, road.points[-1])]:
            if q != points[-1]:
                points.append(q)
        for key, run in _cut(points, grid.steps, cuts):
            for part in _open_parts(run, ends):
                tiles[key].append(Piece(tuple(part), road))
    return dict(tiles)


# ------------------------------------------------------------------ house numbers
LONGEST_NUMBERED = 100.0           # metres of a segment with house numbers


def houses_on(addresses: Sequence[Address], grid: TileGrid) -> Houses:
    """The addresses in metres from the corner of the grid. They are the same for all grids over one root square, whatever the size of the tiles."""
    east, north = step_metres(grid)

    def to_plane(lonlat: LonLat) -> Tuple[float, float]:
        x, y = to_carin(*lonlat)
        return (x - grid.x0) / STEP * east, (y - grid.y0) / STEP * north

    return Houses(addresses, to_plane)


def _found_numbers(tiles: Mapping[Key, Sequence[Piece]], houses: Houses, grid: TileGrid) -> Dict[Tuple[Key, int], Numbers]:
    """The numbers of the pieces that have any, by tile and index of the piece."""
    east, north = step_metres(grid)
    where = [(key, i) for key, pieces in tiles.items() for i in range(len(pieces))]
    lines = [(None if p.road.roundabout else p.road.name, [(u * east, v * north) for u, v in p.points])
             for pieces in tiles.values() for p in pieces]
    located, _ = locate(houses, lines, None)
    return {where[line]: numbers for line, numbers in number_ranges(located).items()}


def _in_parts(piece: Piece, longest: float, grid: TileGrid, row: int, taken: Set[Point]) -> List[Piece]:
    """`piece` in equal parts of at most `longest` metres. A cut is left out where it would meet a tile edge or a point of
    `taken`, the ends of all pieces: roads that only pass each other must not meet there."""
    (w, h), (east, north) = grid.steps, step_metres(grid, row)
    points = piece.points
    legs = [math.hypot((b[0] - a[0]) * east, (b[1] - a[1]) * north) for a, b in zip(points, points[1:])]
    parts = math.ceil(sum(legs) / longest)
    cuts = [sum(legs) * k / parts for k in range(1, parts)]
    runs, done = [[points[0]]], 0.0
    for a, b, leg in zip(points, points[1:], legs):
        while cuts and cuts[0] <= done + leg:
            f = (cuts.pop(0) - done) / leg
            q = round(a[0] + f * (b[0] - a[0])), round(a[1] + f * (b[1] - a[1]))
            if q in taken or q[0] % w == 0 or q[1] % h == 0:
                continue
            taken.add(q)
            if q != runs[-1][-1]:
                runs[-1].append(q)
            runs.append([q])
        if b != runs[-1][-1]:
            runs[-1].append(b)
        done += leg
    return [piece._replace(points=tuple(run)) for run in runs]


def number_pieces(tiles: Dict[Key, List[Piece]], addresses: Union[Houses, Sequence[Address]], grid: TileGrid,
                  longest: float = LONGEST_NUMBERED) -> Dict[Key, List[Piece]]:
    """The pieces with the house numbers of `addresses`, those with houses along them cut to at most `longest` metres.
    `houses_on` can have made the addresses ready for the grid."""
    houses = addresses if isinstance(addresses, Houses) else houses_on(addresses, grid)
    numbered = _found_numbers(tiles, houses, grid)
    if not numbered:
        return tiles
    taken = {end for pieces in tiles.values() for p in pieces for end in (p.points[0], p.points[-1])}
    tiles = {key: [part for i, p in enumerate(pieces)
                   for part in (_in_parts(p, longest, grid, key[1], taken) if (key, i) in numbered else [p])]
             for key, pieces in tiles.items()}
    numbered = _found_numbers(tiles, houses, grid)
    return {key: [p._replace(numbers=numbered.get((key, i), p.numbers)) for i, p in enumerate(pieces)]
            for key, pieces in tiles.items()}


# ------------------------------------------------------------------ what a segment is called
class Place(NamedTuple):
    """The country of the map, and the town of every road that has none of its own (`Road.filed`)."""
    name: str
    region: str                    # also of a town whose region is not known
    country: str
    country_id: int                # carin.parser.countries.COUNTRY_IDS


class Label(NamedTuple):
    """What a segment is called and where it is filed, as stored: one record of section 2."""
    name: str                      # "" for a road without a name
    town: str
    region: str
    district: str = ""             # "" = the town itself
    numbers: Tuple[str, ...] = ()  # road numbers, "a20"
    number_first: bool = False     # the number is what the road is called, its name comes second


def label_of(road: Road, place: Place) -> Label:
    """The number goes first on a road without a name, a motorway and a fast trunk road. Run in the emulator: a road with the
    number first has a shield on the map from 500 m down, but neither the map nor guidance shows its name."""
    town, district, region = road.filed or Filed(place.name, "", place.region)
    numbers = road_numbers(road.ref)
    first = bool(numbers) and (not road.name or road.highway.startswith("motorway")
                               or (road.highway == "trunk" and (road.limit_kmh or 0) >= FAST_TRUNK_KMH))
    return Label(disc_text(road.name or ""), disc_text(town) or disc_text(place.name), disc_text(region or place.region), disc_text(district),
                 numbers, first)


# flags in the name index, section 14
PLACE_NAME, STREET_NAME, SECOND_NAME, NUMBER, SECOND_NUMBER = 0x00, 0x08, 0x0A, 0x10, 0x11
LANGUAGE = 2                       # English
NO_DISTRICTS = 4                   # section 2 +8 in a tile without a district, on all tiles of that kind of the GB CD


def _entries(label: Label) -> List[Tuple[str, int]]:
    """The names of a record in the name index with their flags; the first one is what the map shows."""
    if label.number_first:
        first, *more = label.numbers
        return [(first, NUMBER)] + [(n, SECOND_NUMBER) for n in more] + ([(label.name, SECOND_NAME)] if label.name else [])
    return ([(label.name, STREET_NAME)] if label.name else []) + [(n, SECOND_NUMBER) for n in label.numbers]


def _names(t: Tile00, labels: Iterable[Label], place: Place) -> Dict[Label, int]:
    """Sections 0 (country), 1 (towns), 2 (streets), 14 (name index) and the text; -> label: section 2 index.

    A record owns the names from its own first name index up to that of the next record, so each of these sections ends with a
    record that closes the range. Run in the emulator without the one of section 2: guidance onto the last street of the tile
    runs into a processor exception. The index has the country, the towns, the names of the streets, the districts. The CDs
    have the names of the regions before the districts; the software then takes a town chosen without a street as an area and ends
    the route at its first road, and without them it leads to the centre that 0x0C names (both run in the emulator).
    """
    country = disc_text(place.country)
    found = set(labels)
    towns = sorted({(l.town, l.region) for l in found}, key=lambda town: (sort_key(town[0]), town[1]))
    ordered = sorted(found | {Label("", *town) for town in towns})              # each town has a record without a name, first
    streets = [_entries(l) for l in ordered]
    districts = [l.district for l in ordered if l.district]
    blob, at = bytearray(), {}
    for name in (country, *(x for town in towns for x in town), *(name for s in streets for name, _ in s), *districts):
        if name and name not in at:
            at[name] = len(blob)
            blob += name.encode("latin-1") + b"\0"
    t.blob = bytes(blob)

    def text(name):
        return ("t", at[name]) if name else 0

    def record(section, i):
        return "S", section, i

    t.passive[14] = [[text(country), LANGUAGE, PLACE_NAME]] + [[text(town), LANGUAGE, PLACE_NAME] for town, _ in towns]
    first_street = len(t.passive[14])
    t.passive[14] += [[text(name), LANGUAGE, flags] for s in streets for name, flags in s]
    first_district = len(t.passive[14])
    t.passive[14] += [[text(name), LANGUAGE, PLACE_NAME] for name in districts]

    t.passive[0] = [[0] * 5, [text(country), place.country_id, record(14, 0), 0, 0], [0, 0, record(14, 1), 0, 0]]
    t.passive[1] = [[0, 0, record(0, 0), 0, 0]]
    t.passive[1] += [[text(town), text(region), record(0, 1), record(14, i), record(14, first_district)]
                     for i, (town, region) in enumerate(towns, 1)]
    t.passive[1] += [[0, 0, record(0, 2), record(14, first_street), record(14, first_district)]]
    town_index = {town: i for i, town in enumerate(towns, 1)}
    t.passive[2] = [[0, 0, record(1, 0), 0, 0]]
    name, district = first_street, first_district

    def ranges():
        return [record(14, name), record(14, district) if districts else NO_DISTRICTS]

    for l, entries in zip(ordered, streets):
        t.passive[2].append([text(entries[0][0] if entries else ""), text(l.district), record(1, town_index[l.town, l.region])] + ranges())
        name += len(entries)
        district += bool(l.district)
    t.passive[2].append([0, 0, record(1, 0)] + ranges())
    return {l: i for i, l in enumerate(ordered, 1)}


# ------------------------------------------------------------------ tiles
SIDES = ((-1, 0), (1, 0), (0, -1), (0, 1))      # order of the neighbours in section 9


class TileTooLarge(ValueError):
    """A street tile needs more bytes than its offsets can name: make the tiles smaller (`TileGrid.smaller`)."""


@dataclass
class StreetTile:
    """A tile, and what its segments were made from: `labels`, `roads`, `numbers` and `lines` have an entry for each, in the order of
    section 4. The numbers are seen from the start node to the end node, and so are the lines: all points of the road, in steps from
    the corner of the tile, also those that are not among the shape points of the segment."""
    key: Key
    tile: Tile00
    neighbour: Dict[Point, Key] = field(default_factory=dict)    # edge node, by its place in the tile -> tile on the other side
    labels: List[Label] = field(default_factory=list)
    roads: List[Road] = field(default_factory=list)
    numbers: List[Numbers] = field(default_factory=list)
    lines: List[Tuple[Point, ...]] = field(default_factory=list)

    def size(self) -> int:
        """Bytes used in the block; final before the links are set."""
        return self.tile.used()

    def block(self) -> bytes:
        return self.tile.build()

    def refuse_faults(self) -> None:
        """ValueError when the tile breaks a rule of `Tile00.check`, TileTooLarge when it is too large."""
        broken = self.tile.check()
        if broken:
            raise ValueError(f"tile {self.key}: {broken[0]}")
        self.refuse_size()

    def refuse_size(self) -> None:
        if self.size() > MAX_TILE:
            raise TileTooLarge(f"tile {self.key} with {len(self.tile.segs)} segments needs {self.size()} bytes; "
                               f"offsets in a tile end at {MAX_TILE}")


def _segment(piece: Piece, drawn: Sequence[Point], nodes: Dict[Point, Node], name: int, t: Tile00) -> Tuple[Seg, Numbers, Tuple[Point, ...]]:
    """The segment of a piece, its numbers and its full line in the direction in which it is stored. `drawn` are the points that the
    segment gets."""
    direction = {0: 0, 1: WITH_FLOW, -1: AGAINST_FLOW}
    points, road, numbers = piece
    oneway = road.oneway
    if points[0] > points[-1]:
        points, drawn, oneway, numbers = points[::-1], drawn[::-1], -oneway, numbers.turned()
    a = attributes(road)
    s = Seg(bytes(t.rec4), t.tail)
    s.raw[0x0A], s.raw[0x0B] = a.speed, a.form | (WITH_FLOW | AGAINST_FLOW if road.on_foot else direction[oneway])
    s.raw[0x10], s.raw[0x11] = a.road_class | subtype(road) << 4, a.junction
    s.raw[0x18] = slip_role(a.form)
    s.set16(0x1C, a.flags | (HAS_NUMBERS if numbers.scheme != NO_NUMBERS else 0))
    s.a, s.b, s.name = nodes[points[0]], nodes[points[-1]], name

    def shape(line: Sequence[Point]) -> List[bytes]:
        return [struct.pack(">HHH", u, v, 0) for u, v in line[1:-1]]

    s.shape = shape(points)
    t.finalize(s)                                              # length and bearings of the full line
    s.shape = shape(drawn)
    return s, numbers, points


def separate_bearings(t: Tile00) -> None:
    """Move a bearing byte by a step or more where two segments leave a node with the same one."""
    members = t.all_members()                                     # the bearings of a node are those of its own ends: no other node changes them
    for node in t.nodes5 + t.nodes6:
        used = set()
        for bearing, _, end, seg in members.get(id(node), ()):
            while bearing in used:
                bearing = (bearing + 1) % 256
            used.add(bearing)
            seg.raw[0x0E if end == "a" else 0x0F] = bearing


def _drawn(pieces: Sequence[Piece], grid: TileGrid, row: int, tolerance: float, beside: Mapping[tuple, Sequence[Point]]) -> List[Sequence[Point]]:
    """The points that the segments of the pieces of a tile of this row get. `beside`: see `build_street_tiles`."""
    if tolerance <= 0:
        return [p.points for p in pieces]
    east, north = step_metres(grid, row)
    at: Dict[int, List[Point]] = defaultdict(list)            # piece -> what lies beside it
    of_road = defaultdict(list)
    for i, p in enumerate(pieces):
        if p.road.key in beside:
            of_road[p.road.key].append((i, [(u * east, v * north) for u, v in p.points]))
    for road, lines in of_road.items():
        for u, v in beside[road]:                             # the road can be cut; one point belongs to the nearest piece
            at[min(lines, key=lambda line: nearest_on((u * east, v * north), line[1])[0])[0]].append((u, v))
    return thinned([Whole(p.points, min(tolerance, RING_TOLERANCE) if p.road.roundabout else tolerance, at[i])
                    for i, p in enumerate(pieces)], (east, north))


def _street_tile(key: Key, pieces: Sequence[Piece], present: AbstractSet[Key], grid: TileGrid, table: dict, words: bytes,
                 place: Place, sector: int, drawn: Sequence[Sequence[Point]]) -> StreetTile:
    """The tile of `pieces`; `drawn` are the points that their segments get."""
    w, h = grid.steps
    t = Tile00.new(table, grid.box(key), words=words, sector=sector)
    out = StreetTile(key, t)

    def in_tile(points: Sequence[Point]) -> Tuple[Point, ...]:
        return tuple((u - key[0] * w, v - key[1] * h) for u, v in points)

    labelled = [(label_of(p.road, place), p._replace(points=in_tile(p.points)), in_tile(line)) for p, line in zip(pieces, drawn)]
    index = _names(t, (label for label, *_ in labelled), place)
    labelled.sort(key=lambda x: (attributes(x[1].road).road_class, x[0]))

    degree: Counter = Counter()
    lowest: Dict[Point, int] = {}
    for _, (points, road, _), _ in labelled:
        for end in (points[0], points[-1]):
            degree[end] += 1
            lowest[end] = min(lowest.get(end, 15), attributes(road).road_class)
    nodes: Dict[Point, Node] = {}
    for (u, v), n in degree.items():
        side = {0: (-1, 0), w: (1, 0)}.get(u) or {0: (0, -1), h: (0, 1)}.get(v)
        beyond = (key[0] + side[0], key[1] + side[1]) if side else None
        if beyond in present:
            node = Node(6, u, v, EDGE_FLAGS.get(n, EDGE_JUNCTION), ext=(0, 0, 0))
            out.neighbour[node.xy] = beyond
            t.nodes6.append(node)
        else:
            node = Node(5, u, v, INNER_FLAGS.get(n, INNER_JUNCTION))
            t.insert_node(node, lowest[u, v])
        nodes[u, v] = node
    t.nodes6.sort(key=lambda n: (out.neighbour[n.xy], n.xy))
    for label, piece, line in labelled:
        segment, numbers, full = _segment(piece, line, nodes, index[label], t)
        t.insert_seg(segment, attributes(piece.road).road_class)                # the order stays: it goes by class first
        out.labels.append(label)
        out.roads.append(piece.road)
        out.numbers.append(numbers)
        out.lines.append(full)
    separate_bearings(t)
    t.normalize()
    t.raw_sections[9] = [bytes(8) for _ in set(out.neighbour.values())]         # filled in by link_street_tiles
    out.refuse_faults()
    return out


def build_street_tiles(graph: RoadGraph, grid: TileGrid, table: dict, place: Place, *, words: bytes = b"",
                       sector: int = 2048, box: Optional[Box] = None, addresses: Union[Houses, Sequence[Address]] = (),
                       longest_numbered: float = LONGEST_NUMBERED, road_tolerance: float = ROAD_TOLERANCE,
                       beside: Optional[Mapping[tuple, Sequence[Point]]] = None, jobs: int = 1,
                       shared_cuts: bool = False) -> Dict[Key, StreetTile]:
    """The street tiles of `graph` inside `grid`, by tile, without the links between them.

    `table` is the disc's RECORD_SIZE_TABLE, `words` the header bytes +0x54 on that every tile gets. With `box` (CARIN units)
    only the tiles that touch it are made. With `addresses` the segments get house numbers, and one with numbers is at most
    `longest_numbered` metres long. Unless `rules.place_rules` adds entries, the sizes of the tiles are final, so sectors can
    be given out before `link_street_tiles`.

    The segments get only the shape points that keep their lines within `road_tolerance` metres of the full ones, roundabouts within
    RING_TOLERANCE (`thin.py`); with 0 they get all. `beside` are points in steps from the corner of the grid by `Road.key`: points of
    interest, that have to stay on their side of that road. `jobs` processes share the thinning. `shared_cuts`: see `cut_roads`.
    """
    def wanted(key):
        x0, y0, x1, y1 = grid.box(key)
        return key in grid and (box is None or (x0 < box[2] and box[0] < x1 and y0 < box[3] and box[1] < y1))

    stage("roads cut at the edges of the tiles")
    cut = cut_roads(graph, grid, shared_cuts=shared_cuts)
    fullest_first = grid.smaller() is not None                # the caller has another try: say soon that it is needed
    if fullest_first:
        for key, found in cut.items():
            if wanted(key) and _least_size(found, table) > MAX_TILE:
                raise TileTooLarge(f"tile {key} with {len(found)} segments needs at least {_least_size(found, table)} bytes; "
                                   f"offsets in a tile end at {MAX_TILE}")
    if addresses:
        stage("house numbers at the roads")
        cut = number_pieces(cut, addresses, grid, longest_numbered)
    pieces = {key: found for key, found in sorted(cut.items()) if found and wanted(key)}
    stage("street tiles, points thinned")
    order = sorted(pieces, key=lambda key: -len(pieces[key])) if fullest_first else pieces
    order = list(order)
    with closing(shared_out(lambda key: _drawn(pieces[key], grid, key[1], road_tolerance, beside or {}), order, jobs)) as lines:
        tiles = {key: _street_tile(key, pieces[key], pieces.keys(), grid, table, words, place, sector, drawn) for key, drawn in zip(order, lines)}
    return {key: tiles[key] for key in pieces}


def _least_size(pieces: Sequence[Piece], table: dict) -> int:
    """Bytes that the tile of these pieces needs at least, also when house numbers cut them further: a record for every segment and node."""
    size = Tile00.record_sizes(table)
    return size[4] * len(pieces) + min(size[5], size[6]) * len({end for p in pieces for end in (p.points[0], p.points[-1])})


def link_street_tiles(tiles: Mapping[Key, StreetTile], block_ids: Mapping[Key, int], grid: TileGrid, twins: Mapping[Tuple[Key, Key, Point], int] = {},
                      targets: Mapping[Tuple[Key, int], int] = {}) -> None:
    """Write the BLOCK_IDs into the tiles, pair every edge node with its twin in the neighbour, and turn the entries of section
    10 from [key of a tile, index of a segment in it, flag], as `rules.place_rules` leaves them, into what the disc has.

    When `tiles` are only some of the map, these are offsets in the others: of the `twins` by (key of their tile, key of the tile on the other side,
    place in their tile), and of the segments that entries of section 10 lead to by (key of their tile, index)."""
    w, h = grid.steps
    segments = {key: list(s.tile.offsets()[0].values()) for key, s in tiles.items()}
    offsets = {key: s.tile.offsets()[2] for key, s in tiles.items()}
    twins = {**twins, **{(key, s.neighbour[n.xy], n.xy): offsets[key][id(n)] for key, s in tiles.items() for n in s.tile.nodes6}}
    for key, s in tiles.items():
        s.tile.tile_id = block_ids[key]
        s.tile.prolog = struct.pack(">I", block_ids[key]) + s.tile.prolog[4:]
        for n in s.tile.nodes6:
            beyond = s.neighbour[n.xy]
            xy = (n.u - (beyond[0] - key[0]) * w, n.v - (beyond[1] - key[1]) * h)
            if (beyond, key, xy) not in twins:
                raise ValueError(f"tile {key}: the edge node at {n.xy} has no twin in tile {beyond}")
            n.ext = (block_ids[beyond], twins[beyond, key, xy], 0)
        used = set(s.neighbour.values())
        s.tile.raw_sections[9] = [
            struct.pack(">IHH", block_ids[beyond], {-1: 0, 0: w // 2, 1: w}[dx], {-1: 0, 0: h // 2, 1: h}[dy])
            for dx, dy in SIDES for beyond in [(key[0] + dx, key[1] + dy)] if beyond in used]
        for owner in s.tile.segs:
            owner.turns = [[block_ids[there], s.tile.segs[index] if there == key else segments[there][index] if there in segments else targets[there, index], flag]
                           for there, index, flag in owner.turns]
        s.refuse_faults()


class Net(NamedTuple):
    """Roads that hang together."""
    segments: int
    names: Tuple[str, ...]         # of its streets, in order
    points: Tuple[Point, ...]      # where its segments end, in steps from the corner of the grid


def street_nets(tiles: Mapping[Key, StreetTile], grid: TileGrid) -> List[Net]:
    """The nets of the roads in these tiles. One-way directions, closed passages and private roads are not looked at. Pedestrian streets join nothing and
    are not among them."""
    w, h = grid.steps
    parent: Dict[Point, Point] = {}

    def top(p: Point) -> Point:
        while parent.setdefault(p, p) != p:
            parent[p] = p = parent[parent[p]]
        return p

    ends: List[Tuple[str, Point]] = []
    for (i, j), street in tiles.items():                        # twins have the same place in the grid
        for s, label, road in zip(street.tile.segs, street.labels, street.roads):
            if road.on_foot:
                continue
            a, b = ((i * w + n.u, j * h + n.v) for n in (s.a, s.b))
            parent[top(a)] = top(b)
            ends.append((label.name, a))
    segments = Counter(top(a) for _, a in ends)
    names, points = defaultdict(set), defaultdict(list)
    for name, a in ends:
        names[top(a)].add(name)
    for point in list(parent):
        points[top(point)].append(point)
    return [Net(n, tuple(sorted(names[first] - {""})), tuple(sorted(points[first]))) for first, n in segments.items()]


def cut_off_streets(tiles: Dict[Key, StreetTile], grid: TileGrid) -> Dict[str, bool]:
    """The named streets with a piece that no chain of roads on the map joins to its largest connected part (by number of
    segments), in order; True when that holds for the whole street. What hangs together is said by `street_nets`."""
    nets = street_nets(tiles, grid)
    main = max(nets, key=lambda net: net.segments)
    joined = defaultdict(set)
    for net in nets:
        for name in net.names:
            joined[name].add(net is main)
    return {name: True not in found for name, found in sorted(joined.items()) if False in found}


class StreetRun(NamedTuple):
    label: Label
    offset: int                    # of the first segment in the tile
    count: int                     # consecutive segments


def street_runs(street: StreetTile) -> List[StreetRun]:
    """The named streets of a tile as runs of section 4: at most one per label and road class."""
    offsets = street.tile.offsets()[0]
    runs: List[StreetRun] = []
    last = None
    for s, label in zip(street.tile.segs, street.labels):
        if label.name and label == last:
            runs[-1] = runs[-1]._replace(count=runs[-1].count + 1)
        elif label.name:
            runs.append(StreetRun(label, offsets[id(s)], 1))
        last = label
    return runs


OFF_MAIN = 300                     # metres: a main road this much farther from the middle of a town still is its centre


class CentreRoad(NamedTuple):
    """A segment, for the question whether it is the centre of its town."""
    on_foot: bool
    nameless: bool
    main: bool                     # of the classes of main roads
    key: Key
    index: int                     # in its tile
    line: Tuple[Point, ...]        # all points of the road, in steps from the corner of the tile

    @classmethod
    def of(cls, street: StreetTile, index: int) -> "CentreRoad":
        road = street.roads[index]
        return cls(road.on_foot, not street.labels[index].name, attributes(road).road_class <= MAIN_CLASS, street.key, index, street.lines[index])

    def rank(self, grid: TileGrid, x: int, y: int) -> Tuple[bool, bool, float, Key, int]:
        """The segment with the least rank is the centre, when the middle of the town is at this position in CARIN units."""
        (x0, y0), (east, north) = grid.box(self.key)[:2], step_metres(grid, self.key[1])
        px, py = (x - x0) / STEP, (y - y0) / STEP
        away = min([math.hypot((u - px) * east, (v - py) * north) for u, v in self.line])
        return self.on_foot, self.nameless, away + OFF_MAIN * (not self.main), self.key, self.index


def centre_street(tiles: Dict[Key, StreetTile], grid: TileGrid, x: int, y: int,
                  wanted: Callable[[Label], bool] = lambda label: True, among: Optional[Iterable[Tuple[Key, int]]] = None) -> Tuple[Key, int]:
    """(tile, offset of the segment) of the centre of a town: of the named roads with a `wanted` label, `among` these segments (tile, index) when they
    are given, the one nearest to a position in CARIN units, where a road that is no main road counts as OFF_MAIN farther away. A road without a name is taken
    only when there is no other, and a pedestrian street only when there is nothing else, as on Sark: on CD 21462 26 of 35,576
    centres lie on one. Distances are measured to the points of a road."""
    best = None
    for key, i in ((key, i) for key, street in tiles.items() for i in range(len(street.labels))) if among is None else among:
        if wanted(tiles[key].labels[i]):
            rank = CentreRoad.of(tiles[key], i).rank(grid, x, y)
            best = min(best, rank) if best else rank
    if best is None:
        raise ValueError("no road has the label asked for")
    *_, key, i = best
    return key, tiles[key].tile.offsets()[0][id(tiles[key].tile.segs[i])]


# ------------------------------------------------------------------ main roads for the scale layer
MAIN_ROAD_MAX_CLASS, LINE_MAX_CLASS = 1, 2                            # the CD and the DVD have no line of class 3 or lower


def main_road_lines(graph: RoadGraph, box: Box) -> List[Line]:
    """The roads of class 0 to 2 inside `box` as lines of a 0x16 block. Run in the emulator, the software draws the roads of class 0 and 1
    from this layer at 100 to 500 m too, so their roundabouts are among them; others are too small for its own scales."""
    lines = []
    for road in graph.roads:
        a = attributes(road)
        if a.road_class > LINE_MAX_CLASS or road.roundabout and a.road_class > MAIN_ROAD_MAX_CLASS:
            continue
        category = MAIN_ROAD if a.road_class <= MAIN_ROAD_MAX_CLASS else ROAD
        numbers = road_numbers(road.ref)
        form = DUAL if road.oneway else SINGLE
        lines += [Line(category, numbers[0] if numbers else None, form, points)
                  for points in clip_line([to_carin(*p) for p in road.points], box)]
    return lines
