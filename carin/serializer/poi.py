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

The points can be a list, or for a country any sequence that makes each `Poi` when it is asked for (`carin.osm.packed.PackedPois`). So what is kept here of a point are numbers, and
the points of one town at a time are there as objects.
"""
from __future__ import annotations

import math
import struct
from array import array
from collections import Counter, defaultdict
from itertools import groupby, islice
from typing import Callable, Collection, Dict, Hashable, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from carin.parser.geometry import VERTEX_SHIFT
from carin.serializer.database import Box, Database
from carin.serializer.search import (FULL_NAME, HEADER, MAX_BLOCK, NAME, Item, PointList, Spread, Town, TreeBlocks, _around, _text, _Texts, _towns_size,
                                     letter_tree, sort_key)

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
    if not len(pois):
        raise ValueError("there are no points of interest")
    numbers = array("I")
    for p in pois:
        numbers.append(p.number)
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
    numbers = sorted(numbers)
    if numbers[0] < 1 or any(a == b for a, b in zip(numbers, numbers[1:])):
        raise ValueError("every point of interest needs a number of its own")


IN_TOWN, IN_DISTRICT, IN_COUNTRY = 0, 1, 2                                   # a POI in one list as a number: 4 * its place among all + one of these


class _Filed:
    """What stands in the lists of every town and district, and with None in those of the country."""

    def __init__(self, pois: Sequence[Poi], country: str):
        self.pois, self.country = pois, country
        self.by_town: Dict[Optional[Town], array] = {}                       # -> numbers as above, in the order of the points
        for i, p in enumerate(pois):
            self._file(Town(p.town, p.region), 4 * i + IN_TOWN)
            if p.district:
                self._file(Town(p.district, p.town), 4 * i + IN_DISTRICT)
            if p.national:
                self._file(None, 4 * i + IN_COUNTRY)

    def _file(self, town: Optional[Town], number: int) -> None:
        found = self.by_town.get(town)
        if found is None:
            found = self.by_town[town] = array("I")
        found.append(number)

    def entry(self, number: int, pois: Optional[Sequence[Poi]] = None) -> Entry:
        """`pois` are others in the same places that differ in the brand."""
        p = (self.pois if pois is None else pois)[number >> 2]
        if number & 3 == IN_DISTRICT:
            return Entry(p, "", Town(p.district, p.town), self.country)
        return Entry(p, p.district, Town(p.town, p.region), self.country)

    def in_order(self, town: Optional[Town], pois: Optional[Sequence[Poi]] = None) -> List[Tuple[int, Entry]]:
        """The lists of a town one behind the other, each by name."""
        return sorted(((number, self.entry(number, pois)) for number in self.by_town[town]), key=lambda e: (e[1].poi.category, _by_name(e[1])))


class PoiLists:
    """The lists of POIs of a map with one country, and their blocks 0x11 and 0x10. The POIs come from `tie_pois`."""

    def __init__(self, pois: Sequence[Poi], country: str):
        """`country` is the name of the country as stored."""
        _refuse_faults(pois)
        self.pois = pois
        self._filed = _Filed(pois, country)
        self._of: Dict[Optional[Town], List[Tuple[int, int, List[Tuple[str, int]]]]] = {}    # -> (category, list, [(brand, list)])
        self._records = array("I")                                           # of all blocks: a number of `_Filed` for each
        self._blocks = Spread()
        self._symbols = array("Q", bytes(8 * len(pois)))                     # for each point the block, and in the low half the offset, of the record that 0x06 names
        self.trees = TreeBlocks(POINT_LETTERS)                               # the number of a list is that of its tree
        self.ids: List[int] = []                                             # BLOCK_IDs of the blocks 0x10, set by `reserve`
        lists, categories = 0, set()

        with_brands = []                                                     # category lists: first record, last one, the brands
        for town in sorted(self._filed.by_town, key=lambda t: tuple(map(sort_key, t or ()))):
            self._of[town] = []
            for category, group in groupby(self._filed.in_order(town), key=lambda e: e[1].poi.category):
                group, brands, start = list(group), [], len(self._records)
                categories.add(category)
                self._of[town].append((category, lists, brands))
                lists += 1
                self._add(group, town is not None)
                if town and any(e.poi.brand for _, e in group):
                    with_brands.append((start, len(self._records), brands))
        for start, end, brands in with_brands:
            group = [(number, self._filed.entry(number)) for number in self._records[start:end]]
            for brand in sorted({e.poi.brand for _, e in group} - {""}, key=sort_key):
                brands.append((brand, lists))
                lists += 1
                self._add([entry for entry in group if entry[1].poi.brand == brand])
        self.categories: List[int] = sorted(categories)                      # those that have POIs

    def _add(self, entries: Sequence[Tuple[int, Entry]], symbols: bool = False) -> None:
        """One more list. Those of the categories of a town have the records that the symbols name."""
        items = []
        for _, same in groupby(entries, key=lambda e: sort_key(e[1].poi.name)[0]):
            same = list(same)
            block, first = self._blocks.add(len(same), (NAME + DETAIL + SEGMENT) * len(same), (text for _, e in same for text in e.texts))
            for k, (number, e) in enumerate(same, first):
                items.append(Item(e.poi.name, block, k))
                self._records.append(number)
                if symbols and e.town == (e.poi.town, e.poi.region):
                    self._symbols[number >> 2] = block << 32 | HEADER + NAME * k
        self.trees.add(letter_tree(items))

    @property
    def towns(self) -> List[Town]:
        """The towns and districts with lists."""
        return [town for town in self._of if town]

    def in_town(self, town: Town) -> Iterator[Poi]:
        """The POIs in the lists of a town or district."""
        return (self.pois[number >> 2] for number in self._filed.by_town[town])

    def _root(self, number: int) -> Tuple[int, int, int]:
        return self.trees.at(number) if self.trees.ids else (0, 0, 0)

    def of(self, town: Optional[Town]) -> List[PointList]:
        """The lists of a town or district, or with None those of the country. Their pointers are 0 until the blocks are reserved."""
        return [PointList(category, self._root(i), [(brand, self._root(j)) for brand, j in brands]) for category, i, brands in self._of.get(town, ())]

    def reserve(self, db: Database) -> None:
        self.trees.reserve(db)
        self.ids = [db.reserve(DETAILS, size) for size in self._blocks.sizes]

    def fill(self, db: Database, tile_ids: Mapping[Hashable, int]) -> None:
        """Write the blocks 0x11 and 0x10. `tile_ids` are the BLOCK_IDs of the street tiles by `Poi.tile`."""
        self.trees.fill(db, self.ids)
        for entries, (block_id, after, before) in zip(self.detail_blocks(), _around(self.ids)):
            db.fill(block_id, build_details(entries, tile_ids, after, before))

    def detail_blocks(self) -> Iterator[List[Entry]]:
        """What each block 0x10 has."""
        records = iter(self._records)
        return ([self._filed.entry(number) for number in islice(records, count)] for count in self._blocks.counts)

    def record(self, place: int) -> Tuple[int, int]:
        """BLOCK_ID and offset of the name record in 0x10 that the symbol of a POI names, by its place in `pois`."""
        return self.ids[self._symbols[place] >> 32], self._symbols[place] & 0xFFFFFFFF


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


def _parts(pois: Sequence[Poi], root: Tuple[int, int, int]) -> List[Tuple[Box, array]]:
    """The boxes of the tiles 0x06 with the places of their POIs in `pois`. The root square is halved into a lower and an upper part, these into squares, while a
    part has more than MOST_SYMBOLS or does not fit into a block. A part without POIs has no tile."""
    x0, y0, side = root
    smallest = max(SMALLEST_TILE, side // MOST_ITEMS)
    out: List[Tuple[Box, array]] = []
    xs, ys = array("i"), array("i")
    for p in pois:
        xs.append(p.x)
        ys.append(p.y)

    def within(box: Box, places: Iterable[int]) -> array:
        return array("I", (i for i in places if box[0] <= xs[i] < box[2] and box[1] <= ys[i] < box[3]))

    def split(box: Box, places: array) -> None:
        x, y, x1, y1 = box
        if (len(places) > MOST_SYMBOLS or _tile_size([pois[i] for i in places]) > MAX_BLOCK) and y1 - y > smallest:
            middle = (x + x1) // 2, (y + y1) // 2
            for half in ([(x, y, x1, middle[1]), (x, middle[1], x1, y1)] if x1 - x == y1 - y else
                         [(x, y, middle[0], y1), (middle[0], y, x1, y1)]):
                split(half, within(half, places))
        elif places:
            out.append((box, places))

    whole = x0, y0, x0 + side, y0 + side
    inside = within(whole, range(len(xs)))
    if len(inside) < len(xs):
        raise ValueError(f"{len(xs) - len(inside)} points of interest lie outside the map")
    split(whole, inside)
    return out


def poi_tiles(lists: PoiLists, root: Tuple[int, int, int]) -> List[Tuple[Box, bytes]]:
    """The tiles 0x06 over the root square, for `Database.append_layer`, after the blocks of `lists` are reserved."""
    return [(box, build_poi_tile(box, [lists.pois[i] for i in places], [lists.record(i) for i in places])) for box, places in _parts(lists.pois, root)]


# ------------------------------------------------------------------ what there is room for
def _most(things: Sequence, size: Callable[[Sequence], int]) -> int:
    """How many of them, from the first one on, fit into a block. `size` grows with their number."""
    fits, too_many = 0, len(things) + 1
    while too_many - fits > 1:
        n = (fits + too_many + 1) // 2 if too_many <= len(things) else len(things)       # mostly all of them do
        fits, too_many = (n, too_many) if size(things[:n]) <= MAX_BLOCK else (fits, n)
    return fits


def fitting_pois(pois: Sequence[Poi], country: str, root: Tuple[int, int, int]) -> Tuple[List[Poi], List[Tuple[Poi, str]]]:
    """(the POIs that the blocks have room for, those left out with the reason), for more of them than any CD has in one town. Both are in the order of `pois`.

    The lists of a town, with those of its brands, have to fit into one block 0x0C: the brands with the fewest POIs go, and these POIs
    are kept without a brand. All records of one name in a list have to fit into one block 0x10, since no letter could tell them apart:
    the last ones of the list are left out. And so are the last ones of every category where the smallest tile 0x06 is too full."""
    filed = _Filed(pois, country)
    same_name = lambda town: sort_key(town.name)[0]
    bare = set()                                                             # places of those that lose their brand
    for _, group in groupby(sorted(set(filed.by_town) - {None}, key=lambda town: (same_name(town), town)), key=same_name):
        towns = list(group)                                                  # those of one name are in one block
        entries = {town: [(number, pois[number >> 2]) for number in filed.by_town[town]] for town in towns}
        of_brand = Counter((town, p.category, p.brand) for town in towns for _, p in entries[town] if p.brand)
        lists = sorted({(town, p.category) for town in towns for _, p in entries[town]})

        def size(kept: Sequence[Tuple[Town, int, str]]) -> int:
            brands = defaultdict(list)
            for town, category, brand in kept:
                brands[town, category].append((brand, (0, 0, 0)))
            return _towns_size(towns, [[PointList(c, (0, 0, 0), brands[t, c]) for t, c in lists if t == town] for town in towns])

        ranked = sorted(of_brand, key=lambda b: (-of_brand[b], b))
        lost = set(ranked[_most(ranked, size):])
        bare.update(number >> 2 for town in towns for number, p in entries[town] if (town, p.category, p.brand) in lost)
    pois = picked(pois, range(len(pois)), bare)

    left_out: Dict[int, str] = {}                                            # place -> reason
    for town in filed.by_town:
        for _, group in groupby(filed.in_order(town, pois), key=lambda e: (e[1].poi.category, sort_key(e[1].poi.name)[0])):
            same = list(group)
            for number, e in same[_most([e for _, e in same], _details_size):]:
                left_out.setdefault(number >> 2, f"there are too many called {e.poi.name!r} in {', '.join(filter(None, town)) if town else country}")
    rest = array("I", (i for i in range(len(pois)) if i not in left_out))
    for _, places in _parts(picked(pois, rest), root):
        some = [(rest[i], pois[rest[i]]) for i in places]
        if _tile_size([p for _, p in some]) > MAX_BLOCK:
            before: Counter = Counter()                                      # category -> how many of it came before
            ranked = []
            for i, p in some:
                ranked.append((before[p.category], p.category, p.number, i, p))
                before[p.category] += 1
            ranked.sort(key=lambda r: r[:3])
            left_out.update((i, f"there are too many at one place in {p.town}") for *_, i, p in ranked[_most([p for *_, p in ranked], _tile_size):])
    return picked(pois, [i for i in range(len(pois)) if i not in left_out]), [(pois[i], left_out[i]) for i in sorted(left_out)]


def picked(pois: Sequence[Poi], places: Sequence[int], bare: Collection[int] = ()) -> Sequence[Poi]:
    """Those at these places, and those at the places `bare` without their brand: a list, or packed like `pois` when these have a way of their own."""
    own = getattr(pois, "picked", None)
    return own(places, bare) if own else [pois[i]._replace(brand="") if i in bare else pois[i] for i in places]
