"""Street tiles -> the coarse road level 0x03 above them, over which the software plans long routes.

What the level is, with the rules of docs/carindb/03-road-network.md 6.7 that it keeps. All of them hold on the GB CD 21462:

- It has every street segment of the road classes 0 to 2, and no other.
- A coarse segment is a chain of street segments that agree in road class, form of way, direction, built-up bit and slip role. Its
  length is the sum of theirs, its two bearings are the outer ones of the first and the last of them. It keeps some of the points of
  the full roads, whether the street segments have them or not (`thin.py`).
- A chain ends where the number of roads of the level is not two, where one of those attributes changes, and at the edge of a coarse
  tile; not at the edge of a street tile, nor where a smaller road joins. So every coarse node is a street node. Bits 15-14 of the node
  flags name the highest level that has the node, on both levels alike. Bit 13 says that the node is at the edge of its own tile.
- Banned turns and closed passages between two roads of the level are repeated on it. Here a chain ends at each of them.
- Section 8 of a coarse tile is a grid of cells, each with the BLOCK_ID of the street tile under its middle, and the header of a street
  tile names the coarse tile above it (+0x58).

The header of a street tile also has the distance to each of the levels 0x01, 0x02 and 0x03 (+0x60, +0x64, +0x68). They decide whether the
planner goes up: run in the emulator, a finite distance to a level that is not there made it refuse most trips of more than 6 km.
`carin.serializer.database.read_constants` sets all three to NO_LEVEL, and `link_below` writes the one of the level 0x03.

A level in pieces is worse than none: run in the emulator, long trips were refused over a level of a few loose roads. So there is none when
less than JOINED of its roads hang together. The levels 0x02 (classes 0 and 1) and 0x01 (class 0) are not written; on maps of
up to 40 km, run in the emulator, 0x02 changed no route.

    coarse = build_coarse(tiles, grid, table)           # after rules.place_rules, before streets.link_street_tiles
    link_coarse_tiles(coarse, coarse_ids, ids, grid)    # once all tiles have a BLOCK_ID; of the street tiles it needs no more than that
    link_below(coarse, coarse_ids, tiles, grid)         # for any of the street tiles; `above_streets`, which needs the keys only, and `mark_streets`

Of a street tile the level needs its main roads only: `build_coarse` gives the same for the tiles that `main_roads` makes of them.
"""
from __future__ import annotations

import math
import struct
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import AbstractSet, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Sequence, Set, Tuple

from carin.parser.cf1.tile00 import Node, Seg, Tile00
from carin.serializer.database import NO_LEVEL, Box

from .rules import INSIDE_JUNCTION
from .streets import (MAIN_CLASS, MAX_SHAPE, MAX_TILE, ORDINARY, SIDES, STEP, Key, Point, StreetTile, TileGrid, separate_bearings,
                      step_metres)
from .thin import simpler

COARSE = 0x03                         # BLOCK_TYPE
LARGEST_SIDE = 524_288                # of a tile, CARIN units: the smallest that the GB CD has, and what it has around London
MOST_CELLS = 16                       # of section 8 along a side, the most on the GB CD
USUAL_LIMIT = 0x4000                  # bytes of a tile; the largest coarse tile of the GB CD has 14,868
MAX_LENGTH = 0xFFFF                   # metres of a segment
JOINED = 0.9                          # share of the street segments of the level that must hang together
TOLERANCE = 8.0                       # metres that the line of a coarse segment may be off the streets
LEVEL_BITS, ON_COARSE = 0xC000, 0x8000                                   # node flags: the highest level is 0x03 (0xC000: the street level)
AT_EDGE = 0x2000                                                         # and: an edge node (section 6)
PARENT, CELL_SIDE, COARSE_AWAY = 0x58, 0x5C, 0x68                        # header words
WORDS = struct.pack(">8I", 0, 0, 0, NO_LEVEL, NO_LEVEL, NO_LEVEL, 0, 0x00010000)      # +0x54 on, as on every coarse tile of the GB CD
OTHER_WAY = {0: 0, 1: 2, 2: 1, 3: 3}                                     # one-way bits seen from the other end


class _Street(NamedTuple):
    """A street segment of the level; points in steps from the corner of the grid."""
    seg: Seg
    key: Key
    index: int                         # of the segment in its tile
    points: Tuple[Point, ...]

    def end(self, end: int) -> Point:
        return self.points[-end]

    def seen_from(self, end: int) -> tuple:
        """What must be the same all along a coarse segment, for someone who leaves from this end."""
        r = self.seg.raw
        way = r[0x0B] >> 4 & 3
        return r[0x10], r[0x0B] & 0xCF, r[0x0A] & 0x80, r[0x18], OTHER_WAY[way] if end else way


Stop = Tuple[_Street, int]             # a street and one of its ends, 0 or 1
Arms = Mapping[Point, Sequence[Stop]]  # the streets of the level that meet in a point


class _Ban(NamedTuple):
    """An entry of section 10: `owner` is left at its end, `target` is entered at its own."""
    owner: Stop
    target: Stop
    kind: int                          # rules.PHYSICAL or 0


@dataclass
class CoarseTile:
    key: Key                           # column and row among the coarse tiles
    box: Box
    tile: Tile00
    below: List[Key]                   # its street tiles
    neighbour: Dict[Point, Key] = field(default_factory=dict)            # edge node, by its place in the tile -> coarse tile on the other side

    def size(self) -> int:
        """Bytes used in the block; final before the links are set."""
        return self.tile.used()

    def block(self) -> bytes:
        return self.tile.build()


@dataclass
class Coarse:
    side: int                          # of every tile, CARIN units
    tiles: Dict[Key, CoarseTile] = field(default_factory=dict)           # none when the level is left out
    nodes: Set[Point] = field(default_factory=set)
    left_out: str = ""                 # why there is no level


def build_coarse(tiles: Mapping[Key, StreetTile], grid: TileGrid, table: dict, *, sector: int = 2048,
                 limit: int = USUAL_LIMIT) -> Coarse:
    """The coarse tiles over `tiles`, without the links between the tiles; their sizes are final. The section 10 entries of the street
    segments must still be [key of a tile, index of a segment in it, flag], as `rules.place_rules` leaves them.

    The street tiles stay as they are. Tiles of more than `limit` bytes are made smaller, all of them."""
    side = grid.side if grid.side % LARGEST_SIDE else LARGEST_SIDE
    while side // min(grid.width, grid.height) > MOST_CELLS:            # small street tiles
        side //= 2
    streets = list(_streets(tiles, grid))
    if not streets:
        return Coarse(side, left_out="no road is of the classes 0 to 2")
    arms: Dict[Point, List[Stop]] = defaultdict(list)
    for street in streets:
        for end in (0, 1):
            arms[street.end(end)].append((street, end))
    joined = _joined(streets)
    if joined < JOINED:
        return Coarse(side, left_out=f"only {100 * joined:.0f} % of the roads of the classes 0 to 2 hang together")
    bans = list(_bans(streets, arms))
    flags = {point: node.flags & ~LEVEL_BITS | ON_COARSE for point, node in _street_nodes(tiles, grid)}
    while True:
        chains = _chains(arms, bans, side // STEP, grid)
        coarse = _tiles(chains, bans, flags, tiles, grid, side, table, sector)
        largest = max(t.size() for t in coarse.tiles.values())
        if largest <= limit or side // 2 < max(grid.width, grid.height):
            break
        side //= 2
    if largest > MAX_TILE:
        raise ValueError(f"a coarse tile needs {largest} bytes; offsets in a tile end at {MAX_TILE}")
    return coarse


# ------------------------------------------------------------------ the streets of the level
def main_roads(street: StreetTile) -> StreetTile:
    """The tile with no more than its segments of the level and their ends, for `build_coarse`. They are the first ones of the tile, so each keeps its
    index, by which the entries of section 10 name it. It is no tile to be written."""
    found = [s for s in street.tile.segs if s.raw[0x10] & 15 <= MAIN_CLASS]
    if any(a is not b for a, b in zip(found, street.tile.segs)):
        raise ValueError(f"tile {street.key}: its segments are not in the order of their classes")
    out, ends = Tile00(), {}
    for s in found:
        for n in (s.a, s.b):
            if id(n) not in ends:
                ends[id(n)] = there = Node(n.sec, n.u, n.v, n.flags, ext=n.ext)
                (out.nodes5 if n.sec == 5 else out.nodes6).append(there)
        copy = s.clone()
        copy.a, copy.b, copy.turns = ends[id(s.a)], ends[id(s.b)], [list(entry) for entry in s.turns]
        out.segs.append(copy)
    return StreetTile(street.key, out, lines=street.lines[:len(found)])


def _streets(tiles: Mapping[Key, StreetTile], grid: TileGrid) -> Iterator[_Street]:
    w, h = grid.steps
    for key, street in tiles.items():
        for i, (s, points) in enumerate(zip(street.tile.segs, street.lines)):
            if s.raw[0x10] & 15 <= MAIN_CLASS:
                yield _Street(s, key, i, tuple((key[0] * w + u, key[1] * h + v) for u, v in points))


def _street_nodes(tiles: Mapping[Key, StreetTile], grid: TileGrid) -> Iterator[Tuple[Point, Node]]:
    w, h = grid.steps
    for key, street in tiles.items():
        for node in street.tile.nodes5 + street.tile.nodes6:
            yield (key[0] * w + node.u, key[1] * h + node.v), node


def _joined(streets: Sequence[_Street]) -> float:
    """Share of the streets in the largest part that hangs together."""
    above: Dict[Point, Point] = {}

    def top(p: Point) -> Point:
        while above.setdefault(p, p) != p:
            above[p] = p = above[above[p]]
        return p

    for street in streets:
        above[top(street.end(0))] = top(street.end(1))
    return Counter(top(street.end(0)) for street in streets).most_common(1)[0][1] / len(streets)


def _bans(streets: Sequence[_Street], arms: Arms) -> Iterator[_Ban]:
    """The entries of section 10 between two streets of the level. The two meet, or roads of junction type 9 of the level lie between."""
    of = {(street.key, street.index): street for street in streets}
    for owner in streets:
        for there, index, flag in owner.seg.turns:
            target = of.get((there, index))
            if target is None:
                continue
            todo, seen = [owner.end(flag & 1)], {owner.end(flag & 1)}
            for point in todo:                                           # grows while it is read
                if point in (target.end(0), target.end(1)):
                    yield _Ban((owner, flag & 1), (target, int(point != target.end(0))), flag & 2)
                    break
                for street, end in arms[point]:
                    if street.seg.raw[0x11] == INSIDE_JUNCTION and street.end(1 - end) not in seen:
                        seen.add(street.end(1 - end))
                        todo.append(street.end(1 - end))


# ------------------------------------------------------------------ chains of streets
class _Chain:
    """The streets of a coarse segment, each with the end at which it is entered, from the end with the lower (x, y)."""

    def __init__(self, parts: Sequence[Stop]):
        first, last = parts[0][0].end(parts[0][1]), parts[-1][0].end(1 - parts[-1][1])
        if first > last:
            parts = [(street, 1 - end) for street, end in reversed(parts)]
            first, last = last, first
        self.parts, self.ends = list(parts), (first, last)

    def length(self) -> int:
        return sum(street.seg.u16(0x0C) for street, _ in self.parts)

    def stop(self, end: int) -> Stop:
        """The outer end of the first (0) or the last street (1)."""
        street, entered = self.parts[-end]
        return street, 1 - entered if end else entered

    def shape(self, grid: TileGrid) -> List[Point]:
        """The points between the ends, without those that move the line by less than TOLERANCE."""
        points = [self.ends[0]]
        for street, entered in self.parts:
            points += (street.points[::-1] if entered else street.points)[1:]
        return simpler(points, step_metres(grid, self.parts[0][0].key[1]), TOLERANCE)[1:-1]


def _chains(arms: Arms, bans: Iterable[_Ban], side: int, grid: TileGrid) -> List[_Chain]:
    """All streets of the level as chains; `side` is that of a coarse tile, in steps."""
    nodes = {street.end(end) for ban in bans for street, end in (ban.owner, ban.target)}
    for point, stops in arms.items():
        if len(stops) != 2 or point[0] % side == 0 or point[1] % side == 0:
            nodes.add(point)
            continue
        one, two = (street.seen_from(end) for street, end in stops)
        if one[:-1] != two[:-1] or one[-1] != OTHER_WAY[two[-1]]:         # leaving over one is arriving over the other
            nodes.add(point)
    done: Set[int] = set()
    chains: List[_Chain] = []

    def follow(stop: Stop) -> None:
        parts = [stop]
        while (point := parts[-1][0].end(1 - parts[-1][1])) not in nodes:
            parts.append(next(s for s in arms[point] if s[0] is not parts[-1][0]))
        done.update(id(street) for street, _ in parts)
        chains.extend(_cut(parts, grid))

    for point in sorted(nodes):
        for stop in arms[point]:
            if id(stop[0]) not in done:
                follow(stop)
    for point in sorted(arms):                                           # what is left are rings without a node
        for stop in arms[point]:
            if id(stop[0]) not in done:
                nodes.add(point)
                follow(stop)
    return chains


def _cut(parts: Sequence[Stop], grid: TileGrid) -> List[_Chain]:
    """The chain, halved where it comes back to its start, is too long or has too many points."""
    chain = _Chain(parts)
    if chain.ends[0] != chain.ends[1] and chain.length() <= MAX_LENGTH and len(chain.shape(grid)) <= MAX_SHAPE:
        return [chain]
    half, i, run = chain.length() / 2, 1, parts[0][0].seg.u16(0x0C)
    while i < len(parts) - 1 and run < half:
        run += parts[i][0].seg.u16(0x0C)
        i += 1
    return _cut(parts[:i], grid) + _cut(parts[i:], grid)


# ------------------------------------------------------------------ tiles
def _segment(chain: _Chain, nodes: Mapping[Point, Node], corner: Point, t: Tile00, grid: TileGrid) -> Seg:
    s = Seg(bytes(t.rec4), t.tail)
    (first, start), (last, finish) = chain.stop(0), chain.stop(1)
    speeds: Counter = Counter()
    for street, _ in chain.parts:
        speeds[street.seg.raw[0x0A]] += street.seg.u16(0x0C)
    junctions = {street.seg.raw[0x11] for street, _ in chain.parts}
    road_class, form, _, slip_role, direction = first.seen_from(start)
    s.raw[0x0A] = max(speeds, key=lambda speed: (speeds[speed], speed))  # that of the longest part
    s.raw[0x0B] = form | direction << 4
    s.set16(0x0C, chain.length())
    s.raw[0x0E], s.raw[0x0F] = first.seg.raw[0x0E + start], last.seg.raw[0x0E + finish]
    s.raw[0x10], s.raw[0x11], s.raw[0x18] = road_class, junctions.pop() if len(junctions) == 1 else ORDINARY, slip_role
    s.a, s.b = (nodes[p] for p in chain.ends)
    s.shape = [struct.pack(">HHH", x - corner[0], y - corner[1], 0) for x, y in chain.shape(grid)]
    return s


def _tiles(chains: Sequence[_Chain], bans: Iterable[_Ban], flags: Mapping[Point, int], tiles: Mapping[Key, StreetTile], grid: TileGrid,
           side: int, table: dict, sector: int) -> Coarse:
    def above(key: Key) -> Key:
        return key[0] * grid.width // side, key[1] * grid.height // side

    found: Dict[Key, List[_Chain]] = defaultdict(list)
    for chain in chains:
        found[above(chain.parts[0][0].key)].append(chain)
    ending: Dict[Point, Set[Key]] = defaultdict(set)                     # the coarse tiles that have a node there
    for key, there in found.items():
        for chain in there:
            for point in chain.ends:
                ending[point].add(key)
    coarse = Coarse(side, nodes=set(ending))
    at: Dict[Tuple[int, int], Tuple[Key, Seg, int]] = {}                 # (id of a street, its end) -> coarse tile, segment, its end
    for key in sorted(found):
        x0, y0 = grid.x0 + key[0] * side, grid.y0 + key[1] * side
        t = Tile00.new(table, (x0, y0, x0 + side, y0 + side), words=WORDS, sector=sector, block_type=COARSE)
        out = coarse.tiles[key] = CoarseTile(key, (x0, y0, x0 + side, y0 + side), t, [k for k in tiles if above(k) == key])
        corner = key[0] * side // STEP, key[1] * side // STEP
        there = sorted(found[key], key=lambda c: (c.parts[0][0].seg.raw[0x10], c.ends, c.length()))
        lowest: Dict[Point, int] = {}
        for chain in there:
            for point in chain.ends:
                lowest.setdefault(point, chain.parts[0][0].seg.raw[0x10] & 15)
        nodes: Dict[Point, Node] = {}
        for point, road_class in lowest.items():
            beyond = next(iter(ending[point] - {key}), None)
            nodes[point] = node = Node(5 if beyond is None else 6, point[0] - corner[0], point[1] - corner[1], flags[point], ext=(0, 0, 0))
            if beyond is None:
                node.flags &= ~AT_EDGE                                   # can be set when a chain is halved at the edge of a street tile
                t.insert_node(node, road_class)
            else:
                t.nodes6.append(node)
                out.neighbour[node.xy] = beyond
        t.nodes6.sort(key=lambda n: (out.neighbour[n.xy], n.xy))
        for chain in there:
            s = _segment(chain, nodes, corner, t, grid)
            t.insert_seg(s, s.raw[0x10] & 15)
            for end in (0, 1):
                street, outer = chain.stop(end)
                at[id(street), outer] = key, s, end
        separate_bearings(t)
        t.normalize()
        cells = side // min(grid.width, grid.height)
        t.raw_sections[8] = [bytes(4)] * cells ** 2                      # filled in by link_coarse_tiles, like section 9
        t.raw_sections[9] = [bytes(8) for _ in set(out.neighbour.values())]
    index = {id(s): i for t in coarse.tiles.values() for i, s in enumerate(t.tile.segs)}
    for (owner, end), (target, entered), kind in bans:
        (_, s, own_end), (key, to, _) = at[id(owner), end], at[id(target), entered]
        named = [key, index[id(to)]]
        if not any(x[:2] == named and x[2] & 1 == own_end for x in s.turns):
            s.turns.append([*named, own_end | kind])
    return coarse


# ------------------------------------------------------------------ links
def link_coarse_tiles(coarse: Coarse, coarse_ids: Mapping[Key, int], ids: Mapping[Key, int], grid: TileGrid) -> None:
    """Write the BLOCK_IDs into the coarse tiles, those of the street tiles (`ids`) too, pair their edge nodes, and turn their entries of
    section 10 into what the disc has. Then they are finished."""
    side = coarse.side // STEP
    offsets = {key: t.tile.offsets() for key, t in coarse.tiles.items()}
    segments = {key: list(found.values()) for key, (found, *_) in offsets.items()}
    twins = {(key, t.neighbour[n.xy], n.xy): offsets[key][2][id(n)] for key, t in coarse.tiles.items() for n in t.tile.nodes6}
    cell = min(grid.width, grid.height)
    for key, t in coarse.tiles.items():
        for n in t.tile.nodes6:
            beyond = t.neighbour[n.xy]
            n.ext = (coarse_ids[beyond], twins[beyond, key, (n.u - (beyond[0] - key[0]) * side, n.v - (beyond[1] - key[1]) * side)], 0)
        used = set(t.neighbour.values())
        t.tile.raw_sections[9] = [struct.pack(">IHH", coarse_ids[beyond], (dx + 1) * side // 2, (dy + 1) * side // 2)
                                  for dx, dy in SIDES for beyond in [(key[0] + dx, key[1] + dy)] if beyond in used]
        middles = [v * cell + cell // 2 for v in range(coarse.side // cell)]
        t.tile.raw_sections[8] = [
            struct.pack(">I", ids.get(((key[0] * coarse.side + x) // grid.width, (key[1] * coarse.side + y) // grid.height), 0))
            for x in middles for y in middles]
        for owner in t.tile.segs:
            owner.turns = [[coarse_ids[there], t.tile.segs[index] if there == key else segments[there][index], flag]
                           for there, index, flag in owner.turns]
        t.tile.tile_id = coarse_ids[key]
        prolog = bytearray(t.tile.prolog)
        struct.pack_into(">I", prolog, 0, coarse_ids[key])
        struct.pack_into(">I", prolog, CELL_SIDE, cell)
        t.tile.prolog = bytes(prolog)
        broken = t.tile.check()
        if broken:
            raise ValueError(f"coarse tile {key}: {broken[0]}")


def link_below(coarse: Coarse, coarse_ids: Mapping[Key, int], tiles: Mapping[Key, StreetTile], grid: TileGrid) -> None:
    """Write into the street tiles what they get from the level. `tiles` can be some of those that it was made from: each gets the same as among all of
    them."""
    mark_streets(tiles, above_streets(coarse, coarse_ids, tiles, grid), coarse.nodes, grid)


class Above(NamedTuple):
    """What the header of a street tile says of the level."""
    parent: int                        # BLOCK_ID of the coarse tile above it, 0 for none
    away: int                          # metres, `_away`


def above_streets(coarse: Coarse, coarse_ids: Mapping[Key, int], keys: Iterable[Key], grid: TileGrid) -> Dict[Key, Above]:
    """For the street tiles with these keys; nothing when there is no level."""
    if not coarse.tiles:
        return {}
    parent = {below: coarse_ids[key] for key, t in coarse.tiles.items() for below in t.below}
    squares: Dict[Key, List[Point]] = defaultdict(list)                  # the nodes of the level by street tile
    for u, v in coarse.nodes:
        squares[u // grid.steps[0], v // grid.steps[1]].append((u, v))
    return {key: Above(parent.get(key, 0), _away(key, squares, grid)) for key in keys}


def mark_streets(tiles: Mapping[Key, StreetTile], above: Mapping[Key, Above], nodes: AbstractSet[Point], grid: TileGrid) -> None:
    """Mark the `nodes` of the level in these street tiles, and write what is `above` them into their headers. This changes no size."""
    for point, node in _street_nodes(tiles, grid):
        if point in nodes:
            node.flags = node.flags & ~LEVEL_BITS | ON_COARSE
    for key, street in tiles.items():
        if key in above:
            if above[key].parent:
                _set_word(street, PARENT, above[key].parent)
            _set_word(street, COARSE_AWAY, above[key].away)


def _set_word(street: StreetTile, at: int, value: int) -> None:
    street.tile.prolog = street.tile.prolog[:at] + struct.pack(">I", value) + street.tile.prolog[at + 4:]


def _away(key: Key, nodes: Mapping[Key, Sequence[Point]], grid: TileGrid) -> int:
    """Metres from the corner of a street tile that is farthest from the level to the nearest node of it, by the length of a degree at the tile;
    `nodes` by street tile. On the GB CD the value is near this one, how it is made exactly is not known."""
    (w, h), (east, north) = grid.steps, step_metres(grid, key[1])

    def nearest(x: int, y: int) -> float:
        i, j, best, r = x // w, y // h, math.inf, 0
        while best > (r - 1) * min(w * east, h * north) - 1:             # all nodes nearer than that are in the squares looked at
            ring = [(a, b) for a in range(i - r, i + r + 1) for b in (range(j - r, j + r + 1) if abs(a - i) == r else (j - r, j + r))]
            best = min([best, *(math.hypot((x - u) * east, (y - v) * north) for square in ring for u, v in nodes.get(square, ()))])
            r += 1
        return best

    return max(1, round(max(nearest(x, y) for x in (key[0] * w, key[0] * w + w) for y in (key[1] * h, key[1] * h + h))))
