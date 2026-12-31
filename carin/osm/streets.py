"""Road graph -> street tiles (BLOCK_TYPE 0x00), and the main roads as lines for the scale layer 0x16.

Steps, with the rules of docs/carindb/03-road-network.md 6.7 that they keep:

1. `cut_roads`: every point is rounded to the grid of the tiles (steps of 64 CARIN units, 0.8 m x 1.3 m in England), and
   every road is cut where it crosses a tile edge. Only cut points lie on an edge.
2. `build_street_tiles`: one `Tile00` per tile. The start node of a segment is its end with the lower (x, y), and the
   one-way bits are turned with it. A cut point is an edge node (section 6) when the tile beyond the edge exists, else a
   dead end. No two segments leave a node with the same bearing byte. Segments are sorted by road class, then name, so
   the pieces of a street with one class are one run of section 4 (`street_runs`), which is what one link of the
   street directory 0x0E can name. Names are lower case, sorted, and every segment has a place, unnamed ones too.
3. `link_street_tiles`: once the sectors of all tiles are known, edge nodes get the BLOCK_ID of the neighbour and the
   offset of their twin there. This changes no size.

Not written: turn restrictions, house numbers, signposts, TMC references, links to coarser road levels.
"""
from __future__ import annotations

import struct
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from carin.parser.cf1.tile00 import Node, Seg, Tile00
from carin.parser.geometry import VERTEX_SHIFT
from carin.parser.iso import to_carin
from carin.serializer.scale_layer import MAIN_ROAD, ROAD, Box, Line, clip_line

from .graph import Road, RoadGraph

STEP = 1 << VERTEX_SHIFT           # CARIN units per grid step
MAX_SHAPE = 253                    # shape points of one segment (OpenLion's limit; 80 is the most in a sample of a GB CD)
UNNAMED = 1                        # index of the section 2 record without a street name
MAX_TILE = 0xFFFF                  # offsets in a tile are u16

Key = Tuple[int, int]              # column and row of a tile in the grid
Point = Tuple[int, int]            # grid steps, from the south-west corner of the grid or of a tile


# ------------------------------------------------------------------ road attributes
# highway -> (road class +0x10, speed +0x0A, form of way +0x0B low nibble). Source: the BMW GB CD 21462 itself. 2,447 of its
# segments around Chislehurst were matched with OpenStreetMap by position and direction, and each row is what most of
# the segments matched with that highway value carry; the two motorway rows, for which there was no sample, follow
# 03-road-network.md 6.7. On the 2,237 matched segments of classes 0 to 5 the table gives the disc's class for 84 %, the
# speed for 86 % and the form for 98 %. The speed byte is a category per kind of road, not the limit; 0x80 in it is
# "built-up area".
MOTORWAY, ON_SLIP, DUAL, OTHER_ON_SLIP, SINGLE = 0, 1, 4, 8, 12       # form of way
SLIP_ROLE = {ON_SLIP: 1, OTHER_ON_SLIP: 1}                            # +0x18 repeats the role of a slip road
LOCAL = (4, 0x8B, SINGLE)
KINDS = {
    "motorway": (0, 0x1F, MOTORWAY), "motorway_link": (1, 0x16, ON_SLIP),
    "trunk": (1, 0x90, SINGLE), "trunk_link": (2, 0x96, OTHER_ON_SLIP),
    "primary": (2, 0x8B, SINGLE), "primary_link": (2, 0x8B, SINGLE),
    "secondary": (3, 0x8B, SINGLE), "secondary_link": (3, 0x8B, SINGLE),
    "tertiary": (3, 0x8B, SINGLE), "tertiary_link": (3, 0x8B, SINGLE),
}
FAST_TRUNK_MPH, FAST_TRUNK = 50, 0x96
SLOW_TERTIARY_MPH, SLOW_TERTIARY = 20, 0x85
DUAL_WHEN_ONEWAY = ("trunk", "primary", "secondary")
WITH_FLOW, AGAINST_FLOW = 0x10, 0x20                                  # one-way bits of +0x0B
ORDINARY, ROUNDABOUT = 0x20, 0x26                                     # junction byte +0x11
WIDE, NARROW, BRIDGE = 0x1082, 0x1080, 0x0800                         # flags +0x1C
MAIN_CLASS = 2                                                        # classes up to this one are main roads

# node flags, by the number of segments that meet (from six street tiles of the same CD)
INNER_FLAGS, INNER_JUNCTION = {1: 0xD100, 2: 0xD500}, 0xD000
EDGE_FLAGS, EDGE_JUNCTION = {1: 0xE500}, 0xF000


class Attributes(NamedTuple):
    road_class: int
    speed: int
    form: int
    junction: int
    flags: int


def attributes(road: Road) -> Attributes:
    """The attribute bytes of a road's segments (one-way bits not included)."""
    road_class, speed, form = KINDS.get(road.highway, LOCAL)
    if road.highway == "trunk" and (road.maxspeed_mph or 0) >= FAST_TRUNK_MPH:
        speed = FAST_TRUNK
    if road.highway == "tertiary" and road.maxspeed_mph == SLOW_TERTIARY_MPH:
        speed = SLOW_TERTIARY
    if road.oneway and road.highway in DUAL_WHEN_ONEWAY and not road.roundabout:
        form = DUAL
    flags = NARROW if road.oneway and road_class > MAIN_CLASS else WIDE
    return Attributes(road_class, speed, form, ROUNDABOUT if road.roundabout else ORDINARY,
                      flags | (BRIDGE if road.bridge else 0))


def on_disc(road: Road) -> bool:
    """Service roads without a name are left out, as on the BMW CDs (9 of 48 km of them in the area compared)."""
    return road.highway != "service" or bool(road.name)


# quotes and dashes without a Latin-1 form
PUNCTUATION = str.maketrans({**dict.fromkeys("\u2018\u2019\u201b\u2032", "'"), **dict.fromkeys("\u201c\u201d\u201e", '"'),
                             **dict.fromkeys("\u2010\u2011\u2012\u2013\u2014\u2015\u2212", "-")})


def disc_text(text: str) -> str:
    """A name as the disc stores it: lower case Latin-1. Curly quotes and long dashes become plain ones; other letters lose
    their accents, or become '?'."""
    out = []
    for ch in text.lower().translate(PUNCTUATION):
        if ord(ch) > 0xFF:
            ch = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        out.append(ch.encode("latin-1", "replace").decode("latin-1"))
    return "".join(out).lower().replace("\0", "")                # a sign such as (TM) comes apart into capitals


# ------------------------------------------------------------------ the grid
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


# ------------------------------------------------------------------ cutting
class Piece(NamedTuple):
    points: Tuple[Point, ...]      # two or more, in steps from the south-west corner of the grid; the ends differ
    road: Road


def _snap(lonlat: Tuple[float, float], grid: TileGrid) -> Point:
    """Nearest grid point that is not on a tile edge: edges are for cut points."""
    (x, y), (w, h) = to_carin(*lonlat), grid.steps
    u, v = round(x / STEP) - grid.x0 // STEP, round(y / STEP) - grid.y0 // STEP
    return u + (u % w == 0), v + (v % h == 0)


def _open_parts(run: Sequence[Point]) -> List[Sequence[Point]]:
    """`run` cut into parts whose ends differ and that have at most MAX_SHAPE points between the ends."""
    if len(run) < 2:
        return []
    if run[0] == run[-1]:
        far = max(range(len(run)), key=lambda i: abs(run[i][0] - run[0][0]) + abs(run[i][1] - run[0][1]))
        return _open_parts(run[:far + 1]) + _open_parts(run[far:]) if run[far] != run[0] else []
    if len(run) > MAX_SHAPE + 2:
        half = len(run) // 2
        return _open_parts(run[:half + 1]) + _open_parts(run[half:])
    return [run]


def _cut(points: Sequence[Point], steps: Tuple[int, int]) -> Iterable[Tuple[Key, List[Point]]]:
    """(tile, points) of a polyline whose points are not on tile edges; neighbouring parts share the point on the edge."""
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
            other = min(max(other, tile[j] * steps[j] + 1), (tile[j] + 1) * steps[j] - 1)        # never a tile corner
            point = (edge, other) if k == 0 else (other, edge)
            if point != run[-1]:
                run.append(point)
            yield (tile[0], tile[1]), run
            run = [point]
            tile[k] += 1 if b[k] > a[k] else -1
        if b != run[-1]:
            run.append(b)
    yield (tile[0], tile[1]), run


def cut_roads(graph: RoadGraph, grid: TileGrid) -> Dict[Key, List[Piece]]:
    """The pieces of the roads that go on the disc, per tile. Tiles outside the grid can be among them."""
    tiles: Dict[Key, List[Piece]] = defaultdict(list)
    for road in graph.roads:
        if not on_disc(road):
            continue
        points: List[Point] = []
        for p in road.points:
            q = _snap(p, grid)
            if not points or q != points[-1]:
                points.append(q)
        for key, run in _cut(points, grid.steps):
            for part in _open_parts(run):
                tiles[key].append(Piece(tuple(part), road))
    return dict(tiles)


# ------------------------------------------------------------------ tiles
class Place(NamedTuple):
    """What every street of the map is filed under; there is one place per disc."""
    name: str
    region: str
    country: str
    country_id: int                # carin.parser.countries.COUNTRY_IDS


SIDES = ((-1, 0), (1, 0), (0, -1), (0, 1))      # order of the neighbours in section 9


@dataclass
class StreetTile:
    key: Key
    tile: Tile00
    neighbour: Dict[int, Key] = field(default_factory=dict)      # id(edge node) -> tile on the other side

    def size(self) -> int:
        """Bytes used in the block; final before the links are set."""
        return self.tile.used()

    def block(self) -> bytes:
        return self.tile.build()


def _names(t: Tile00, streets: Sequence[str], place: Place) -> Dict[str, int]:
    """Sections 0 (country), 1 (region), 2 (streets), 14 (name index) and the text; -> street name: section 2 index."""
    country, town, region = (disc_text(x) for x in (place.country, place.name, place.region))
    blob, at = bytearray(), {}
    for name in (country, town, region, *streets):
        if name not in at:
            at[name] = len(blob)
            blob += name.encode("latin-1") + b"\0"
    t.blob = bytes(blob)
    text = lambda name: ("t", at[name])
    record = lambda section, i: ("S", section, i)
    end = 2 + len(streets)                                                    # one past the last name index
    t.passive[0] = [[0] * 5, [text(country), place.country_id, record(14, 0), 0, 0], [0, 0, record(14, 1), 0, 0]]
    t.passive[1] = [[0, 0, record(0, 0), 0, 0],
                    [text(town), text(region), record(0, 1), record(14, 1), record(14, end)],
                    [0, 0, record(0, 2), record(14, 2), record(14, end)]]
    t.passive[2] = [[0, 0, record(1, 0), 0, 0], [0, 0, record(1, 1), record(14, 2), 4]]
    t.passive[2] += [[text(name), 0, record(1, 1), record(14, 2 + i), 4] for i, name in enumerate(streets)]
    # The software takes the names of a record from its own first name index up to that of the next record. Without this
    # closing record the last street of the tile has no end, and guidance onto it runs into a processor exception.
    t.passive[2].append([0, 0, record(1, 0), record(14, end), 4])
    t.passive[14] = [[text(country), 2, 0], [text(town), 2, 0]] + [[text(name), 2, 8] for name in streets]
    return {name: 2 + i for i, name in enumerate(streets)}


def _segment(points: Sequence[Point], road: Road, nodes: Dict[Point, Node], name: int, t: Tile00) -> Seg:
    direction = {0: 0, 1: WITH_FLOW, -1: AGAINST_FLOW}
    oneway = road.oneway
    if points[0] > points[-1]:
        points, oneway = points[::-1], -oneway
    a = attributes(road)
    s = Seg(bytes(t.rec4), t.tail)
    s.raw[0x0A], s.raw[0x0B] = a.speed, a.form | direction[oneway]
    s.raw[0x10], s.raw[0x11] = a.road_class, a.junction
    s.raw[0x18] = SLIP_ROLE.get(a.form, 0)
    s.set16(0x1C, a.flags)
    s.a, s.b, s.name = nodes[points[0]], nodes[points[-1]], name
    s.shape = [struct.pack(">HHH", u, v, 0) for u, v in points[1:-1]]
    t.finalize(s)
    return s


def _separate_bearings(t: Tile00) -> None:
    """Move a bearing byte by a step or more where two segments leave a node with the same one."""
    for node in t.nodes5 + t.nodes6:
        used = set()
        for bearing, _, end, seg in t.members(node):
            while bearing in used:
                bearing = (bearing + 1) % 256
            used.add(bearing)
            seg.raw[0x0E if end == "a" else 0x0F] = bearing


def _street_tile(key: Key, pieces: Sequence[Piece], present: Iterable[Key], grid: TileGrid, table: dict, words: bytes,
                 place: Place, sector: int) -> StreetTile:
    w, h = grid.steps
    t = Tile00.new(table, grid.box(key), words=words, sector=sector)
    out = StreetTile(key, t)
    name_of = lambda road: disc_text(road.name) if road.name else ""
    index = _names(t, sorted({name_of(p.road) for p in pieces} - {""}), place)
    pieces = [Piece(tuple((u - key[0] * w, v - key[1] * h) for u, v in p.points), p.road) for p in pieces]
    pieces.sort(key=lambda p: (attributes(p.road).road_class, name_of(p.road)))

    degree: Counter = Counter()
    lowest: Dict[Point, int] = {}
    for points, road in pieces:
        for end in (points[0], points[-1]):
            degree[end] += 1
            lowest[end] = min(lowest.get(end, 15), attributes(road).road_class)
    nodes: Dict[Point, Node] = {}
    for (u, v), n in degree.items():
        side = {0: (-1, 0), w: (1, 0)}.get(u) or {0: (0, -1), h: (0, 1)}.get(v)
        beyond = (key[0] + side[0], key[1] + side[1]) if side else None
        if beyond in present:
            node = Node(6, u, v, EDGE_FLAGS.get(n, EDGE_JUNCTION), ext=(0, 0, 0))
            out.neighbour[id(node)] = beyond
            t.nodes6.append(node)
        else:
            node = Node(5, u, v, INNER_FLAGS.get(n, INNER_JUNCTION))
            t.insert_node(node, lowest[u, v])
        nodes[u, v] = node
    t.nodes6.sort(key=lambda n: (out.neighbour[id(n)], n.xy))
    for points, road in pieces:
        t.insert_seg(_segment(points, road, nodes, index.get(name_of(road), UNNAMED), t), attributes(road).road_class)
    _separate_bearings(t)
    t.normalize()
    t.raw_sections[9] = [bytes(8) for _ in set(out.neighbour.values())]         # filled in by link_street_tiles
    broken = t.check()
    if broken:
        raise ValueError(f"tile {key}: {broken[0]}")
    if out.size() > MAX_TILE:
        raise ValueError(f"tile {key} with {len(t.segs)} segments needs {out.size()} bytes; offsets in a tile end at {MAX_TILE}")
    return out


def build_street_tiles(graph: RoadGraph, grid: TileGrid, table: dict, place: Place, *, words: bytes = b"",
                       sector: int = 2048, box: Optional[Box] = None) -> Dict[Key, StreetTile]:
    """The street tiles of `graph` inside `grid`, by tile, without the links between them.

    `table` is the disc's RECORD_SIZE_TABLE, `words` the header bytes +0x54 on that every tile gets. With `box` (CARIN units)
    only the tiles that touch it are made. Their sizes are final, so sectors can be given out before `link_street_tiles`.
    """
    def wanted(key):
        x0, y0, x1, y1 = grid.box(key)
        return key in grid and (box is None or (x0 < box[2] and box[0] < x1 and y0 < box[3] and box[1] < y1))

    pieces = {key: found for key, found in sorted(cut_roads(graph, grid).items()) if found and wanted(key)}
    return {key: _street_tile(key, found, pieces, grid, table, words, place, sector) for key, found in pieces.items()}


def link_street_tiles(tiles: Dict[Key, StreetTile], block_ids: Dict[Key, int], grid: TileGrid) -> None:
    """Write the BLOCK_IDs into the tiles, and pair every edge node with its twin in the neighbour."""
    w, h = grid.steps
    offsets = {key: s.tile.offsets()[2] for key, s in tiles.items()}
    twins = {(key, s.neighbour[id(n)], n.xy): offsets[key][id(n)] for key, s in tiles.items() for n in s.tile.nodes6}
    for key, s in tiles.items():
        s.tile.tile_id = block_ids[key]
        s.tile.prolog = struct.pack(">I", block_ids[key]) + s.tile.prolog[4:]
        for n in s.tile.nodes6:
            beyond = s.neighbour[id(n)]
            xy = (n.u - (beyond[0] - key[0]) * w, n.v - (beyond[1] - key[1]) * h)
            if (beyond, key, xy) not in twins:
                raise ValueError(f"tile {key}: the edge node at {n.xy} has no twin in tile {beyond}")
            n.ext = (block_ids[beyond], twins[beyond, key, xy], 0)
        used = set(s.neighbour.values())
        s.tile.raw_sections[9] = [
            struct.pack(">IHH", block_ids[beyond], {-1: 0, 0: w // 2, 1: w}[dx], {-1: 0, 0: h // 2, 1: h}[dy])
            for dx, dy in SIDES for beyond in [(key[0] + dx, key[1] + dy)] if beyond in used]


def cut_off_streets(tiles: Dict[Key, StreetTile], grid: TileGrid) -> Dict[str, bool]:
    """The named streets with a piece that no chain of roads on the map joins to its largest connected part (by number of
    segments), in order; True when that holds for the whole street. One-way directions are not looked at."""
    w, h = grid.steps
    parent: Dict[Point, Point] = {}

    def top(p: Point) -> Point:
        while parent.setdefault(p, p) != p:
            parent[p] = p = parent[parent[p]]
        return p

    ends: List[Tuple[str, Point]] = []
    for (i, j), street in tiles.items():                        # twins have the same place in the grid
        t = street.tile
        for s in t.segs:
            a, b = ((i * w + n.u, j * h + n.v) for n in (s.a, s.b))
            parent[top(a)] = top(b)
            ends.append((t.text(t.passive[2][s.name][0][1]) if s.name != UNNAMED else "", a))
    main = Counter(top(a) for _, a in ends).most_common(1)[0][0]
    joined = defaultdict(set)
    for name, a in ends:
        joined[name].add(top(a) == main)
    return {name: True not in found for name, found in sorted(joined.items()) if name and False in found}


class StreetRun(NamedTuple):
    name: str                      # as stored, lower case
    offset: int                    # of the first segment in the tile
    count: int                     # consecutive segments


def street_runs(tile: Tile00) -> List[StreetRun]:
    """The named streets of a tile as runs of section 4: at most one per street and road class."""
    offsets = tile.offsets()[0]
    runs: List[StreetRun] = []
    last = UNNAMED
    for s in tile.segs:
        if s.name != UNNAMED and s.name == last:
            runs[-1] = runs[-1]._replace(count=runs[-1].count + 1)
        elif s.name != UNNAMED:
            runs.append(StreetRun(tile.text(tile.passive[2][s.name][0][1]), offsets[id(s)], 1))
        last = s.name
    return runs


def main_street(tiles: Dict[Key, StreetTile], grid: TileGrid, x: int, y: int) -> Tuple[Key, int]:
    """(tile, offset of the segment) nearest to a position in CARIN units, for the centre of a town: of the named main roads,
    or of all named streets, or of all roads when there is nothing better. Distances are measured to the points of a road."""
    def rank(key: Key, s: Seg) -> Tuple[bool, bool, int]:
        x0, y0 = grid.box(key)[:2]
        points = [s.a.xy, s.b.xy] + [struct.unpack_from(">HH", p) for p in s.shape]
        return (s.name == UNNAMED, s.raw[0x10] > MAIN_CLASS,
                min((x0 + STEP * u - x) ** 2 + (y0 + STEP * v - y) ** 2 for u, v in points))
    _, key, index = min((rank(key, s), key, i) for key, t in tiles.items() for i, s in enumerate(t.tile.segs))
    return key, tiles[key].tile.offsets()[0][id(tiles[key].tile.segs[index])]


# ------------------------------------------------------------------ main roads for the scale layer
MAIN_ROAD_MAX_CLASS, LINE_MAX_CLASS = 1, 3


def main_road_lines(graph: RoadGraph, box: Box) -> List[Line]:
    """The roads of class 0 to 3 inside `box` as lines of a 0x16 block; roundabouts are too small for its scales."""
    lines = []
    for road in graph.roads:
        a = attributes(road)
        if a.road_class > LINE_MAX_CLASS or road.roundabout:
            continue
        category = MAIN_ROAD if a.road_class <= MAIN_ROAD_MAX_CLASS else ROAD
        label = disc_text(road.ref) if road.ref and a.road_class <= MAIN_CLASS else None
        form = DUAL if road.oneway else SINGLE
        lines += [Line(category, label, form, points)
                  for points in clip_line([to_carin(*p) for p in road.points], box)]
    return lines
