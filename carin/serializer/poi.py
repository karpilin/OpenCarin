"""Points of interest (POIs): the lists of the menus and the symbols on the map.

    0x0C town, section 3: categories of the town -> section 5: brands of a category            (carin.serializer.search)
    0x0A country, section 3: categories of the country                                         (carin.serializer.search)
      each of them -> 0x11 letters of the names -> 0x10 the POIs, with the street segment each belongs to
    0x07 layer 1 -> 0x08 -> 0x09 -> 0x06 the POIs of a part of the map -> 0x10

    tied, left_out = tie_pois(pois, stretches, root, metres)      # the street segments, once the street tiles are finished
    tied, surplus = fitting_pois(tied, "united kingdom", root)    # what the blocks can hold; matters in a city only
    lists = PoiLists(tied, "united kingdom")
    db = Database(constants, categories=lists.categories)
    chain = SearchChain(db, streets, pois=lists)                  # reserves the blocks 0x11 and 0x10
    ... reserve and link the road tiles ...
    chain.fill(db, ..., tile_ids=tile_ids)                        # writes them
    db.append_layer(POI_LAYER, root, poi_tiles(lists, root))

All rules are those of the GB CD 21462, unless it says otherwise:

- A POI has a record in 0x10 for every list it is in, all with the same POI_ID: the list of its post town, where the district is its
  second name, the list of its district, where the post town takes the place of the region, that of the country if it is of
  `national` importance, and each time it is in a town's list once more in the list of its brand. Its symbol in 0x06 names the record
  in the list of the post town.
- The records of a list are neighbours in 0x10, also from one block to the next, in the order of the names (`sort_key`). First come the
  category lists of the country, then those of the towns, then the brand lists of the towns.
- Town, district and street are written as in the lists of streets: the software looks them up there when a POI is chosen.
- A POI lies beside its street, not on the building. The segment decides to which street a route leads, the position where on that street it
  ends and where the flag stands (run in the emulator).
- The software writes the names of the categories itself; the disc has only their numbers.
"""
from __future__ import annotations

import math
import struct
from collections import Counter, defaultdict
from itertools import groupby
from typing import Callable, Dict, Hashable, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from carin.parser.geometry import VERTEX_SHIFT
from carin.serializer.database import Box, Database
from carin.serializer.search import (FULL_NAME, HEADER, MAX_BLOCK, NAME, Item, PointList, Town, TreeBlocks, _around, _text, _Texts, _towns_size,
                                     letter_tree, sort_key, spread)

DETAILS, POINT_LETTERS, POINT_TILE = 0x10, 0x11, 0x06
POI_LAYER = 1                        # record of the layer directory 0x07
STEP = 1 << VERTEX_SHIFT             # CARIN units: positions lie on the grid of the street tiles
DETAIL, SEGMENT, SYMBOL = 40, 8, 28                                  # record sizes, DB-REL 34
TILE_HEADER = 32
LEFT, RIGHT, ON_ROAD = 0, 1, 2       # side of the segment, seen from its start node
TOWN_CENTRE = 48                     # category of the rings around the middle of a town
MAX_AWAY = 6.0                       # metres from the segment; no POI around Chislehurst is farther away on CD 21462
LONGEST_NAME = 59                    # letters
LONGEST_HOUSE = 10
MOST_SYMBOLS = 500                   # of a tile; the fullest one of CD 21462 has 570
SMALLEST_TILE = 8_192                # CARIN units
MOST_ITEMS = 128                     # smallest tiles along a side of the root: 0x09 can name 180


class Poi(NamedTuple):
    """One object in one category. What the reader of the map data knows comes first; `tie_pois` sets the rest."""
    category: int
    name: str                        # as stored: lower case, Latin-1 letters and digits, space ' , .
    x: int                           # CARIN units
    y: int
    road: Tuple[int, int, int]       # carin.osm.graph.Road.key of the piece of road it belongs to
    brand: str = ""                  # as stored
    house: str = ""                  # house number
    phone: str = ""                  # +44...
    postcode: str = ""               # without the last two letters: "br7 5"
    national: bool = False           # also in the list of the country
    source: str = ""                 # OpenStreetMap object, "n123"; not on the disc
    number: int = 0                  # POI_ID
    tile: Hashable = None            # key of the street tile
    segment: int = 0                 # offset of the segment in it
    side: int = ON_ROAD
    street: str = ""                 # where the segment is filed (carin.osm.streets.Label)
    district: str = ""
    town: str = ""
    region: str = ""


class Stretch(NamedTuple):
    """A segment of a finished street tile, as `tie_pois` needs it."""
    road: Tuple[int, int, int]
    tile: Hashable
    segment: int                     # offset in the tile
    line: Sequence[Tuple[int, int]]  # from the start node to the end node, CARIN units
    street: str
    district: str
    town: str
    region: str


# ------------------------------------------------------------------ to the finished tiles
def _beside(p: Tuple[float, float], line: Sequence[Tuple[float, float]]) -> Tuple[float, int]:
    """Distance of a point from a line, and its side where the line is nearest."""
    best = math.inf, ON_ROAD
    for (ax, ay), (bx, by) in zip(line, line[1:]):
        dx, dy, u, v = bx - ax, by - ay, p[0] - ax, p[1] - ay
        n = dx * dx + dy * dy
        if n:
            t = min(1.0, max(0.0, (u * dx + v * dy) / n))
            away = math.hypot(u - t * dx, v - t * dy)
            if away < best[0]:
                best = away, LEFT if dx * v - dy * u > 0 else RIGHT
    return best


def tie_pois(pois: Iterable[Poi], stretches: Iterable[Stretch], root: Tuple[int, int, int], metres: Tuple[float, float]
             ) -> Tuple[List[Poi], List[Tuple[Poi, str]]]:
    """(the POIs with their segment, side, texts and number; those left out with the reason).

    A piece of road is cut at the edges of the tiles and between houses, and a segment can be stored against it, so a POI gets the
    segment of its road that is nearest to it. `root` = (x0, y0, side) is the square of the map, `metres` the length of a CARIN unit
    in x and in y."""
    of_road: Dict[Tuple[int, int, int], List[Tuple[Stretch, List[Tuple[float, float]]]]] = defaultdict(list)
    plane = lambda x, y: ((x - root[0]) * metres[0], (y - root[1]) * metres[1])
    pois = tuple(pois)
    wanted = {poi.road for poi in pois}
    for s in stretches:
        if s.road in wanted:                                          # most roads of a map have none
            of_road[s.road].append((s, [plane(*p) for p in s.line]))
    tied, left_out = [], []
    for poi in pois:
        x, y = (v - (v - o) % STEP for v, o in ((poi.x, root[0]), (poi.y, root[1])))
        if not (0 <= x - root[0] < root[2] and 0 <= y - root[1] < root[2]):
            left_out.append((poi, "outside the map"))
        elif poi.road not in of_road:
            left_out.append((poi, "its road is not on the map"))
        else:
            (away, side), s = min(((_beside(plane(x, y), line), s) for s, line in of_road[poi.road]), key=lambda found: found[0][0])
            if away > MAX_AWAY:
                left_out.append((poi, "its road is cut off before it"))
                continue
            tied.append(poi._replace(x=x, y=y, number=len(tied) + 1, tile=s.tile, segment=s.segment,
                                     side=ON_ROAD if poi.category == TOWN_CENTRE else side,
                                     street=s.street, district=s.district, town=s.town, region=s.region))
    return tied, left_out


# ------------------------------------------------------------------ the records 0x10
class Entry(NamedTuple):
    """A POI in one list."""
    poi: Poi
    second: str                      # of its name: the district, in the lists of a post town and of the country
    town: Town                       # as the town or district of the list is called in 0x0C
    country: str

    @property
    def texts(self) -> Tuple[str, ...]:
        p = self.poi
        return p.name, self.second, p.brand, p.street, *self.town, self.country, p.house, p.phone, p.postcode


def _by_name(entry: Entry) -> Tuple:
    return sort_key(entry.poi.name), sort_key(entry.second), sort_key(entry.poi.street), entry.poi.number


def _details_size(entries: Sequence[Entry]) -> int:
    return HEADER + (NAME + DETAIL + SEGMENT) * len(entries) + sum(len(_text(t)) for t in {t for e in entries for t in e.texts} if t)


def build_details(entries: Sequence[Entry], tile_ids: Mapping[Hashable, int], after: int = 0, before: int = 0) -> bytes:
    """0x10: names, details, street segments, text. `after` and `before` are the next and the previous block of the chain."""
    details_at = HEADER + NAME * len(entries)
    segments_at = details_at + DETAIL * len(entries)
    text = _Texts(segments_at + SEGMENT * len(entries))
    names, details, segments = bytearray(), bytearray(), bytearray()
    for i, e in enumerate(entries):
        p = e.poi
        names += struct.pack(">4H", text(p.name), FULL_NAME, text(e.second), details_at + DETAIL * i)
        details += struct.pack(">ii7HI", p.x, p.y, segments_at + SEGMENT * i, 1, text(p.brand), text(p.street), text(e.town.name),
                               text(e.town.region), text(e.country), 0)                        # 1 = one segment
        details += struct.pack(">HIHHI", text(p.house), p.number, text(p.phone), text(p.postcode), 0)
        segments += struct.pack(">IHH", tile_ids[p.tile], p.segment, p.side)
    n = len(entries)
    head = struct.pack(">IHBB10H", 0, DETAILS, 0, 0, HEADER, n, details_at, n, 0, 0, 0, 0, segments_at, n)
    return head.ljust(HEADER - 8, b"\0") + struct.pack(">II", after, before) + bytes(names + details + segments + text.data)


# ------------------------------------------------------------------ the lists
def _refuse_faults(pois: Sequence[Poi]) -> None:
    if not pois:
        raise ValueError("there are no points of interest")
    if len({p.number for p in pois}) < len(pois) or min(p.number for p in pois) < 1:
        raise ValueError("every point of interest needs a number of its own")
    for p in pois:
        def bad(what: str) -> ValueError:
            return ValueError(f"point of interest {p.number} ({p.name!r}, {p.source or 'no source'}): {what}")
        for text in (p.name, p.brand):
            if text != text.lower() or any(c > "\u00ff" or not (c.isalnum() or c in " ',.") for c in text):
                raise bad(f"{text!r} has letters that no name on the disc has")
            if len(text) > LONGEST_NAME:
                raise bad(f"{text!r} is longer than {LONGEST_NAME} letters")
        if not p.name.strip():
            raise bad("it has no name")
        if not p.town or p.tile is None:
            raise bad("it is not tied to a street")
        if len(p.house) > LONGEST_HOUSE:
            raise bad(f"the house number {p.house!r} is longer than {LONGEST_HOUSE} letters")


def _by_town(pois: Iterable[Poi], country: str) -> Dict[Optional[Town], List[Entry]]:
    """What stands in the lists of every town and district, and with None in those of the country."""
    out: Dict[Optional[Town], List[Entry]] = defaultdict(list)
    for p in pois:
        town = Town(p.town, p.region)
        out[town].append(Entry(p, p.district, town, country))
        if p.district:
            district = Town(p.district, p.town)
            out[district].append(Entry(p, "", district, country))
        if p.national:
            out[None].append(Entry(p, p.district, town, country))
    return out


class PoiLists:
    """The lists of POIs of a map with one country, and their blocks 0x11 and 0x10. The POIs come from `tie_pois`."""

    def __init__(self, pois: Sequence[Poi], country: str):
        """`country` is the name of the country as stored."""
        _refuse_faults(pois)
        self.pois = list(pois)
        by_town = _by_town(self.pois, country)

        lists: List[List[Entry]] = []                                        # in disc order: number of a list = number of its tree
        self._of: Dict[Optional[Town], List[Tuple[int, int, List[Tuple[str, int]]]]] = {}    # -> (category, list, [(brand, list)])
        with_brands = []
        for town in sorted(by_town, key=lambda t: tuple(map(sort_key, t or ()))):
            self._of[town] = []
            in_order = sorted(by_town[town], key=lambda e: (e.poi.category, _by_name(e)))
            for category, group in groupby(in_order, key=lambda e: e.poi.category):
                group, brands = list(group), []
                self._of[town].append((category, len(lists), brands))
                lists.append(group)
                if town:
                    with_brands.append((group, brands))
        for group, brands in with_brands:
            for brand in sorted({e.poi.brand for e in group} - {""}, key=sort_key):
                brands.append((brand, len(lists)))
                lists.append([e for e in group if e.poi.brand == brand])

        same_name = ([(i, e) for e in part] for i, entries in enumerate(lists)
                     for _, part in groupby(entries, key=lambda e: sort_key(e.poi.name)[0]))
        blocks = spread(same_name, lambda records: _details_size([e for _, e in records]))
        self.blocks: List[List[Entry]] = [[e for _, e in records] for records in blocks]
        items: List[List[Item]] = [[] for _ in lists]
        towns = {i for town, found in self._of.items() if town for _, i, _ in found}
        self._symbols: Dict[int, Tuple[int, int]] = {}                       # POI_ID -> block, offset of the record that 0x06 names
        for b, records in enumerate(blocks):
            for k, (i, e) in enumerate(records):
                items[i].append(Item(e.poi.name, b, k))
                if i in towns and e.town == (e.poi.town, e.poi.region):
                    self._symbols[e.poi.number] = b, HEADER + NAME * k
        self.trees = TreeBlocks(POINT_LETTERS, [letter_tree(found) for found in items])
        self.ids: List[int] = []                                             # BLOCK_IDs of the blocks 0x10, set by `reserve`

    @property
    def categories(self) -> List[int]:
        """The categories that have POIs."""
        return sorted({p.category for p in self.pois})

    @property
    def towns(self) -> List[Town]:
        """The towns and districts with lists."""
        return [town for town in self._of if town]

    def _root(self, number: int) -> Tuple[int, int, int]:
        return self.trees.at(number) if self.trees.ids else (0, 0, 0)

    def of(self, town: Optional[Town]) -> List[PointList]:
        """The lists of a town or district, or with None those of the country. Their pointers are 0 until the blocks are reserved."""
        return [PointList(category, self._root(i), [(brand, self._root(j)) for brand, j in brands]) for category, i, brands in self._of.get(town, ())]

    def reserve(self, db: Database) -> None:
        self.trees.reserve(db)
        self.ids = [db.reserve(DETAILS, _details_size(entries)) for entries in self.blocks]

    def fill(self, db: Database, tile_ids: Mapping[Hashable, int]) -> None:
        """Write the blocks 0x11 and 0x10. `tile_ids` are the BLOCK_IDs of the street tiles by `Poi.tile`."""
        self.trees.fill(db, self.ids)
        for entries, (block_id, after, before) in zip(self.blocks, _around(self.ids)):
            db.fill(block_id, build_details(entries, tile_ids, after, before))

    def record(self, poi: Poi) -> Tuple[int, int]:
        """BLOCK_ID and offset of the name record in 0x10 that the symbol of a POI names."""
        block, offset = self._symbols[poi.number]
        return self.ids[block], offset


# ------------------------------------------------------------------ the map
def build_poi_tile(box: Box, pois: Sequence[Poi], records: Sequence[Tuple[int, int]]) -> bytes:
    """0x06: the POIs inside `box`, with BLOCK_ID and offset of the name record in 0x10 of each."""
    text = _Texts(TILE_HEADER + SYMBOL * len(pois))
    out = bytearray()
    for p, record in sorted(zip(pois, records), key=lambda e: (e[0].x, e[0].y, e[0].number)):
        if not (box[0] <= p.x < box[2] and box[1] <= p.y < box[3]):
            raise ValueError(f"point of interest {p.number} ({p.name!r}) lies outside the box of its tile")
        out += struct.pack(">I6HI8x", *record, (p.x - box[0]) // STEP, (p.y - box[1]) // STEP, p.category, text(p.brand), p.national, p.number)
    if TILE_HEADER + len(out) + len(text.data) > MAX_BLOCK:
        raise ValueError(f"{len(pois)} points of interest do not fit into a tile of {MAX_BLOCK} bytes")
    return struct.pack(">IHBBHHI4i", 0, POINT_TILE, 0, 0, TILE_HEADER, len(pois), 0, *box) + bytes(out + text.data)


def _tile_size(pois: Sequence[Poi]) -> int:
    return TILE_HEADER + SYMBOL * len(pois) + sum(len(_text(brand)) for brand in {p.brand for p in pois} - {""})


def _parts(pois: Sequence[Poi], root: Tuple[int, int, int]) -> List[Tuple[Box, List[Poi]]]:
    """The boxes of the tiles 0x06 with their POIs. The root square is halved into a lower and an upper part, these into squares, while a
    part has more than MOST_SYMBOLS or does not fit into a block. A part without POIs has no tile."""
    x0, y0, side = root
    smallest = max(SMALLEST_TILE, side // MOST_ITEMS)
    out: List[Tuple[Box, List[Poi]]] = []

    def split(box: Box, pois: List[Poi]) -> None:
        x, y, x1, y1 = box
        if (len(pois) > MOST_SYMBOLS or _tile_size(pois) > MAX_BLOCK) and y1 - y > smallest:
            middle = (x + x1) // 2, (y + y1) // 2
            for half in ([(x, y, x1, middle[1]), (x, middle[1], x1, y1)] if x1 - x == y1 - y else
                         [(x, y, middle[0], y1), (middle[0], y, x1, y1)]):
                split(half, [p for p in pois if half[0] <= p.x < half[2] and half[1] <= p.y < half[3]])
        elif pois:
            out.append((box, pois))

    inside = [p for p in pois if x0 <= p.x < x0 + side and y0 <= p.y < y0 + side]
    if len(inside) < len(pois):
        raise ValueError(f"{len(pois) - len(inside)} points of interest lie outside the map")
    split((x0, y0, x0 + side, y0 + side), inside)
    return out


def poi_tiles(lists: PoiLists, root: Tuple[int, int, int]) -> List[Tuple[Box, bytes]]:
    """The tiles 0x06 over the root square, for `Database.append_layer`, after the blocks of `lists` are reserved."""
    return [(box, build_poi_tile(box, pois, [lists.record(p) for p in pois])) for box, pois in _parts(lists.pois, root)]


# ------------------------------------------------------------------ what there is room for
def _most(things: Sequence, size: Callable[[Sequence], int]) -> int:
    """How many of them, from the first one on, fit into a block. `size` grows with their number."""
    fits, too_many = 0, len(things) + 1
    while too_many - fits > 1:
        n = (fits + too_many + 1) // 2 if too_many <= len(things) else len(things)       # mostly all of them do
        fits, too_many = (n, too_many) if size(things[:n]) <= MAX_BLOCK else (fits, n)
    return fits


def fitting_pois(pois: Sequence[Poi], country: str, root: Tuple[int, int, int]) -> Tuple[List[Poi], List[Tuple[Poi, str]]]:
    """(the POIs that the blocks have room for, those left out with the reason), for more of them than any CD has in one town.

    The lists of a town, with those of its brands, have to fit into one block 0x0C: the brands with the fewest POIs go, and these POIs
    are kept without a brand. All records of one name in a list have to fit into one block 0x10, since no letter could tell them apart:
    the last ones of the list are left out. And so are the last ones of every category where the smallest tile 0x06 is too full."""
    pois = list(pois)
    entries = _by_town(pois, country)
    same_name = lambda town: sort_key(town.name)[0]
    for _, group in groupby(sorted(set(entries) - {None}, key=lambda town: (same_name(town), town)), key=same_name):
        towns = list(group)                                                  # those of one name are in one block
        of_brand = Counter((town, e.poi.category, e.poi.brand) for town in towns for e in entries[town] if e.poi.brand)
        lists = sorted({(town, e.poi.category) for town in towns for e in entries[town]})

        def size(kept: Sequence[Tuple[Town, int, str]]) -> int:
            brands = defaultdict(list)
            for town, category, brand in kept:
                brands[town, category].append((brand, (0, 0, 0)))
            return _towns_size(towns, [[PointList(c, (0, 0, 0), brands[t, c]) for t, c in lists if t == town] for town in towns])

        ranked = sorted(of_brand, key=lambda b: (-of_brand[b], b))
        lost = set(ranked[_most(ranked, size):])
        if lost:
            pois = [p._replace(brand="") if not lost.isdisjoint((town, p.category, p.brand) for town in (Town(p.town, p.region), Town(p.district, p.town)))
                    else p for p in pois]

    left_out: Dict[int, str] = {}                                            # POI_ID -> reason
    for town, entries in _by_town(pois, country).items():
        for _, group in groupby(sorted(entries, key=lambda e: (e.poi.category, _by_name(e))), key=lambda e: (e.poi.category, sort_key(e.poi.name)[0])):
            same = list(group)
            for e in same[_most(same, _details_size):]:
                left_out.setdefault(e.poi.number, f"there are too many called {e.poi.name!r} in {', '.join(filter(None, town)) if town else country}")
    kept = [p for p in pois if p.number not in left_out]
    for _, some in _parts(kept, root):
        if _tile_size(some) > MAX_BLOCK:
            before: Counter = Counter()                                      # category -> how many of it came before
            ranked = []
            for p in some:
                ranked.append((before[p.category], p.category, p.number, p))
                before[p.category] += 1
            ranked = [p for *_, p in sorted(ranked, key=lambda r: r[:3])]
            left_out.update((p.number, f"there are too many at one place in {p.town}") for p in ranked[_most(ranked, _tile_size):])
    return [p for p in pois if p.number not in left_out], [(p, left_out[p.number]) for p in pois if p.number in left_out]
