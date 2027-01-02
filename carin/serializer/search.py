"""Destination entry: country -> town -> street -> road tile, for a map with one country and any number of towns.

The blocks and what they name (docs/carindb/01-architecture.md 4.3, 4.4, 4.4.1; 03-road-network.md 6.3.1):

    0x0B letters of the countries -> 0x0A country -> 0x0D letters of its towns -> 0x0C town, with a segment at its centre
      -> 0x0F letters of its streets -> 0x0E street, with its links: tile, offset of the first segment, number of segments

    sidcup = Town("sidcup", "kent")
    chain = SearchChain(db, {sidcup: {Street("high street"): 2, ...}, ...})   # links per street: reserves the blocks, sizes are final
    ... reserve and link the road tiles ...
    chain.fill(db, "united kingdom", constants.countries[0xDF], {sidcup: centre, ...},
               {sidcup: {Street("high street"): [link, link], ...}, ...})

All names are given as stored: lower case Latin-1. A name can have a second one, which the software shows behind it: the region of a
post town ("sidcup, kent"), the post town of a district ("petts wood, orpington"), the district of a street in the list of its
town ("high street, downe"). Which lists there are is the caller's business. On the CDs a town lists all streets filed under it
and a district lists its own ones once more; a street name that occurs in several districts has one entry without a second name
that leads to all of them, and one more per district. Rules kept:

- Names are in order without regard to accents, equal names in the order of the second ones; the streets of one town follow
  those of the town before it. A block has at most 8 sectors, the largest on the GB CD 21462, and the entries of one name are never
  spread over two blocks, because no letter could tell them apart.
- A letter tree (`letter_tree`) splits a group of names by their next letter only when the group is spread over several blocks;
  letter `@` stands for the end of a name. This is the rule of 4.4.1 that rebuilds the road name trees of two CDs. A tree can go
  over several blocks (`TreeBlocks`), one list of it cannot.
- An entry has one record with all its links, at most 255 (`fitting` cuts a longer list). A link carries the range of the house numbers of its segments, and
  the record says whether any link has one (carin.serializer.numbers).
- The blocks of 0x0C, and those of 0x0E, are one chain: +0x28 names the next block, +0x2C the previous one.

With points of interest (`carin.serializer.poi.PoiLists`) a town names its categories, section 3 of 0x0C, and a category its brands,
section 5; a country names its categories in section 3 of 0x0A. The brands of a category go up to the first one of the next
record, so section 3 has a closing record that is not counted, in 0x0A too, as on the GB CD 21462.

A country has millions of these records, so nothing here keeps a list of them: `SearchChain` asks the mappings that it is given for one town at a time, twice, once for the sizes
and once to write, and keeps how many records each block has. The mappings can work out a town when it is asked for.

Not written: names with the words in another order ("road walden", flag 0x1000 on the CDs), alternative names.

The record layouts were cross-checked with OpenLion's `carin_search.py` (https://github.com/hyprninja/OpenLion, MIT); no code
is taken from it.
"""
from __future__ import annotations

import struct
import unicodedata
from array import array
from functools import lru_cache
from itertools import groupby, islice
from typing import TYPE_CHECKING, Callable, Dict, Hashable, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, TypeVar

from carin.serializer.database import COUNTRIES, FRONT_IDS, LETTERS, SECTOR, CountryRecord, Database
from carin.serializer.numbers import NO_NUMBER, Range

if TYPE_CHECKING:
    from carin.serializer.poi import PoiLists

TOWN_LETTERS, TOWNS, STREET_LETTERS, STREETS = 0x0D, 0x0C, 0x0F, 0x0E
HEADER = 48                          # of 0x0A, 0x0C and 0x0E; their section 0, the names, follows it
SECTION_3 = 8 + 4 * 3                # in it: offset and number of the records of section 3
COUNTRY_POINTS = 0x18                # the same for one country, in its record
TREE_HEADER = 12                     # of the letter trees
NAME, TREE, STREET, LINK, TOWN, POINTS = 8, 12, 6, 24, 24, 12        # record sizes, DB-REL 34
MAX_BLOCK = 8 * SECTOR
MAX_LINKS = 0xFF                     # the count in a street record is a byte
FULL_NAME = 0x0002                   # name flags: a name as people write it
NO_NUMBERS: Range = (NO_NUMBER,) * 4
END = "@"
OWN_LETTERS = "äöü"                  # letters of their own in a tree, not an accented a, o, u


# ------------------------------------------------------------------ letters
@lru_cache(maxsize=1024)
def _plain(ch: str) -> str:
    """The letter without its accent, when that is one Latin-1 letter (the micro sign would become a Greek one)."""
    base = [c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)]
    return base[0] if len(base) == 1 and base[0] < "\u0100" else ch


def sort_key(name: str) -> Tuple[str, str]:
    """The order of names on the disc: accents count only between names that are the same without them."""
    return name if name.isascii() else "".join(map(_plain, name)), name


class Item(NamedTuple):
    """Where the record of a name is: number of the block, number of the record in it."""
    name: str
    block: int
    index: int


class TreeEntry(NamedTuple):
    letter: str
    leaf: bool
    target: int                      # leaf: number of the block with the names; else number of the list one level down
    first: int                       # leaf: number of the first name in that block
    count: int                       # names, or entries of the list one level down


Tree = List[List[TreeEntry]]


def _letters(chars: Sequence[str]) -> List[str]:
    """The letters under which a group is entered: an accented letter also under its plain one."""
    return sorted(set(chars) | {_plain(c) for c in chars if c not in OWN_LETTERS})


def letter_tree(items: Sequence[Item]) -> Tree:
    """The letter tree over the records of one list in `sort_key` order. List 0 is the root."""
    lists: Tree = []
    _split(lists, items, 0)
    return lists


def _split(lists: Tree, group: Sequence[Item], depth: int) -> int:
    """Adds the list for a group whose names agree before the letter at `depth`, and those below it, and returns its number."""
    at = len(lists)
    lists.append([])
    letter = lambda item: item.name[depth] if depth < len(item.name) else END
    for _, part in groupby(group, key=lambda item: _plain(letter(item))):
        part = list(part)
        first, last = part[0], part[-1]
        if first.block == last.block:
            to = (True, first.block, first.index, len(part))
        elif all(len(item.name) <= depth for item in part):
            raise ValueError(f"the records named {first.name!r} are in two blocks, and no letter can tell them apart")
        else:
            below = _split(lists, part, depth + 1)
            to = (False, below, 0, len(lists[below]))
        lists[at] += [TreeEntry(c, *to) for c in _letters([letter(item) for item in part])]
    return at


class TreeBlocks:
    """The lists of any number of letter trees in blocks of one type, 0x0B, 0x0D or 0x0F. A country has a tree for every town and for every category of points of
    interest in it, so they are kept packed."""

    _ENTRY = struct.Struct("=IBBII")                                   # a TreeEntry; its target is the number among the lists of all trees

    def __init__(self, block_type: int, trees: Iterable[Tree] = ()):
        self.block_type = block_type
        self.counts = array("I")                                       # entries of each block
        self.ids: List[int] = []                                       # BLOCK_IDs, set before `at` and `fill`
        self._roots = array("I")                                       # of each tree: the number of its list 0 among those of all trees
        self._lists = array("I")                                       # of each list: block number, number of its first entry, number of entries
        self._entries = bytearray()
        for tree in trees:
            self.add(tree)

    def add(self, tree: Tree) -> None:
        """One more tree, behind the others."""
        room, root = (MAX_BLOCK - TREE_HEADER) // TREE, len(self._lists) // 3
        self._roots.append(root)
        for entries in tree:
            if not self.counts or self.counts[-1] + len(entries) > room:
                self.counts.append(0)
            self._lists.extend((len(self.counts) - 1, self.counts[-1], len(entries)))
            self.counts[-1] += len(entries)
            for e in entries:
                self._entries += self._ENTRY.pack(e.target if e.leaf else root + e.target, e.letter.encode("latin-1")[0], e.leaf, e.first, e.count)

    def reserve(self, db: Database) -> None:
        self.ids = [db.reserve(self.block_type, TREE_HEADER + TREE * count) for count in self.counts]

    def at(self, tree: int, number: int = 0) -> Tuple[int, int, int]:
        """BLOCK_ID, offset and count of a list of a tree; list 0 is the root."""
        return self._at(self._roots[tree] + number)

    def _at(self, number: int) -> Tuple[int, int, int]:
        block, first, count = self._lists[3 * number:3 * number + 3]
        return self.ids[block], TREE_HEADER + TREE * first, count

    def fill(self, db: Database, targets: Sequence[int]) -> None:
        """`targets` are the BLOCK_IDs of the blocks with the names."""
        entries = self._ENTRY.iter_unpack(self._entries)
        for block_id, number in zip(self.ids, self.counts):
            out = bytearray(struct.pack(">IHBBHH", 0, self.block_type, 0, 0, TREE_HEADER, number))
            for target, letter, leaf, first, count in islice(entries, number):
                block, offset = (targets[target], HEADER + NAME * first) if leaf else self._at(target)[:2]
                out += struct.pack(">IBBHHH", block, letter, leaf, offset, count, 0)
            db.fill(block_id, bytes(out))


# ------------------------------------------------------------------ records
class Town(NamedTuple):
    """An entry of the country's list. Entries of one name differ in the region."""
    name: str
    region: str = ""


class Street(NamedTuple):
    """An entry of a town's list. Entries of one name differ in the locality."""
    name: str
    locality: str = ""


class Link(NamedTuple):
    """One run of a street's segments in a tile."""
    x: int                           # centre of the tile, CARIN units
    y: int
    tile: int                        # BLOCK_ID
    offset: int                      # of the first segment
    count: int
    numbers: Range = NO_NUMBERS      # house numbers: carin.serializer.numbers.envelope of the segments


class PointList(NamedTuple):
    """The points of interest of one category in a town or country."""
    category: int
    root: Tuple[int, int, int]       # BLOCK_ID, offset and count of the root of its letter tree 0x11
    brands: Sequence[Tuple[str, Tuple[int, int, int]]] = ()              # and of those of its brands, in the order of their names


def _text(name: str) -> bytes:
    return name.encode("latin-1") + b"\0"


class _Texts:
    """The names of a block, each once."""

    def __init__(self, at: int):
        self.at, self.where, self.data = at, {}, bytearray()

    def __call__(self, name: str) -> int:
        """Offset of the name in the block; 0 for no name."""
        if not name:
            return 0
        if name not in self.where:
            self.where[name] = self.at + len(self.data)
            self.data += _text(name)
        return self.where[name]


def _size(records: int, names: Iterable[str]) -> int:
    """Bytes of a block with `records` bytes of records behind its header; every name is written once."""
    return HEADER + records + -records % 4 + sum(len(_text(n)) for n in set(names) if n)


def _streets_size(entries: Sequence[Tuple[Street, int]]) -> int:
    """`entries` are streets with their number of links."""
    return _size(sum(NAME + STREET + LINK * links for _, links in entries), (n for street, _ in entries for n in street))


def _towns_size(towns: Sequence[Town], points: Optional[Sequence[Sequence[PointList]]] = None) -> int:
    records, brands = (NAME + TOWN) * len(towns), [name for lists in points or () for p in lists for name, _ in p.brands]
    if points is not None:
        records += POINTS * (sum(map(len, points)) + 1 + len(brands))
    return _size(records, [*(n for town in towns for n in town), *brands])


def spread(groups: Iterable[Sequence], size: Callable[[Sequence], int]) -> List[List]:
    """Groups of records in order -> blocks of at most MAX_BLOCK bytes. A group is never split."""
    blocks: List[List] = []
    used = 0                                             # not less than the size of the last block
    for group in map(list, groups):
        own = size(group)
        if own > MAX_BLOCK:
            raise ValueError(f"the records with {group[0]!r} do not fit into a block of {MAX_BLOCK} bytes")
        used += own                                      # the sum counts headers and names twice: measure when it is too much
        if blocks and used > MAX_BLOCK:
            used = size(blocks[-1] + group)
        if not blocks or used > MAX_BLOCK:
            blocks.append([])
            used = own
        blocks[-1] += group
    return blocks


class Spread:
    """Blocks of at most MAX_BLOCK bytes that are filled with groups of records, as by `spread`, for who does not keep the records: what it has are the number of
    records and the size of each block."""

    def __init__(self):
        self.counts, self.sizes = array("I"), array("I")
        self._records, self._texts, self._names = 0, 0, set()          # of the last block: bytes of its records and of its names, and these

    def add(self, count: int, records: int, names: Iterable[str]) -> Tuple[int, int]:
        """Number of the block, and number in it of the first record, of a group of `count` records that have `records` bytes and these names. A group is never split."""
        names = {name for name in names if name}
        new = names - self._names
        size = self._size(records, new)
        if not self.counts or size > MAX_BLOCK:
            self.counts.append(0)
            self.sizes.append(0)
            self._records, self._texts, self._names, new = 0, 0, set(), names
            size = self._size(records, new)
            if size > MAX_BLOCK:
                raise ValueError(f"the records with {min(names)!r} do not fit into a block of {MAX_BLOCK} bytes")
        first = self.counts[-1]
        self.counts[-1] += count
        self.sizes[-1] = size
        self._records += records
        self._texts += sum(len(_text(name)) for name in new)
        self._names |= new
        return len(self.counts) - 1, first

    def _size(self, records: int, new: Set[str]) -> int:
        """Of the last block with so many bytes of records and these names more."""
        return _size(self._records + records, new) + self._texts


def _head(block_type: int, names: int, records_at: int, links_at: int, links: int, after: int, before: int) -> bytes:
    out = struct.pack(">IHBB6H", 0, block_type, 0, 0, HEADER, names, records_at, names, links_at, links)
    return out.ljust(HEADER - 8, b"\0") + struct.pack(">II", after, before)


def build_streets(entries: Sequence[Tuple[Street, Sequence[Link]]], after: int = 0, before: int = 0) -> bytes:
    """0x0E: names, streets, links, text. `after` and `before` are the next and the previous block of the chain."""
    streets_at = HEADER + NAME * len(entries)
    links_at = streets_at + STREET * len(entries)
    links_at += -links_at % 4
    total = sum(len(links) for _, links in entries)
    text, link_at = _Texts(links_at + LINK * total), links_at
    first, second, third = bytearray(), bytearray(), bytearray()
    for i, (street, links) in enumerate(entries):
        first += struct.pack(">4H", text(street.name), FULL_NAME, text(street.locality), streets_at + STREET * i)
        second += struct.pack(">HBBH", link_at, len(links), any(l.numbers != NO_NUMBERS for l in links), 0)
        for l in links:
            third += struct.pack(">ii4HIHH", l.x, l.y, *l.numbers, l.tile, l.offset, l.count)
        link_at += LINK * len(links)
    head = _head(STREETS, len(entries), streets_at, links_at, total, after, before)
    return (head + first + second).ljust(links_at, b"\0") + third + text.data


def build_towns(entries: Sequence[Tuple[Town, Tuple[int, int, int], Tuple[int, int]]], after: int = 0, before: int = 0,
                points: Optional[Sequence[Sequence[PointList]]] = None) -> bytes:
    """0x0C. An entry is a town, the BLOCK_ID, offset and count of the root of its letter tree (zeros when it has no streets), and
    its centre: BLOCK_ID of a street tile and offset of a segment in it, for a town that is chosen without a street. `points` are the
    lists of points of interest of each entry; None on a disc without any, which has no sections 3 and 5."""
    records_at = HEADER + NAME * len(entries)
    points_at = brands_at = end = records_at + TOWN * len(entries)
    if points is not None:
        brands_at = points_at + POINTS * (sum(map(len, points)) + 1)
        end = brands_at + POINTS * sum(len(p.brands) for lists in points for p in lists)
    text = _Texts(end)
    first, second, third, fifth = bytearray(), bytearray(), bytearray(), bytearray()
    for i, (town, root, centre) in enumerate(entries):
        lists = points[i] if points is not None else ()
        first += struct.pack(">4H", text(town.name), FULL_NAME, text(town.region), records_at + TOWN * i)
        second += struct.pack(">IHHHHIH6x", *root, points_at + len(third) if lists else 0, len(lists), *centre)
        for p in lists:
            third += struct.pack(">IHHHH", *p.root, p.category, brands_at + len(fifth))
            for brand, brand_root in p.brands:
                fifth += struct.pack(">IHHHH", *brand_root, text(brand), 0)
    head = bytearray(_head(TOWNS, len(entries), records_at, 0, 0, after, before))
    if points is not None:
        struct.pack_into(">6H", head, SECTION_3, points_at, len(third) // POINTS, 0, 0, brands_at, len(fifth) // POINTS)
        third += struct.pack(">10xH", end)                              # closes the brands of the last category
    return bytes(head + first + second + third + fifth + text.data)


def build_country(name: str, country: CountryRecord, towns: Tuple[int, int, int], points: Sequence[PointList] = ()) -> bytes:
    """0x0A with one country. `towns` = BLOCK_ID, offset and count of the root of the letter tree of its towns; `points` are its lists of
    points of interest, which have no brands."""
    record = HEADER + NAME
    points_at = record + len(country.record)
    text = points_at + (POINTS * (len(points) + 1) if points else 0)
    out = bytearray(struct.pack(">IHBB4H", 0, COUNTRIES, 0, 0, HEADER, 1, record, 1).ljust(HEADER, b"\0"))
    out += struct.pack(">HHI", text, country.language, record) + struct.pack(">IHH", *towns) + country.record[8:]
    if points:
        for at in (SECTION_3, record + COUNTRY_POINTS):
            struct.pack_into(">HH", out, at, points_at, len(points))
        for p in points:
            out += struct.pack(">IHHHH", *p.root, p.category, text)
        out += struct.pack(">10xH", text)
    return bytes(out) + _text(name)


# ------------------------------------------------------------------ the chain
Entry = TypeVar("Entry")


def fitting(streets: Mapping[Street, Sequence[Entry]], weight: Callable[[Entry], int]) -> Dict[Street, List[Entry]]:
    """The list of a town, {street: links}, with what its records can hold: at most MAX_LINKS links each, and the entries of one
    name in one block. When these are too large, the entry for all parts of the town goes, then the links with the least weight."""
    out = {street: list(links) for street, links in streets.items()}
    for _, group in groupby(sorted(streets, key=_by_name), key=lambda street: sort_key(street.name)[0]):
        same, most = list(group), MAX_LINKS

        def too_large() -> bool:
            return _streets_size([(street, min(most, len(out[street]))) for street in same]) > MAX_BLOCK

        if too_large():
            in_parts = {street.name for street in same if street.locality}
            for street in [s for s in same if not s.locality and s.name in in_parts]:
                same.remove(street)
                del out[street]
        while too_large():
            most -= 1
        for street in same:
            links = out[street]
            kept = sorted(sorted(range(len(links)), key=lambda i: (-weight(links[i]), i))[:most])
            out[street] = [links[i] for i in kept]
    return out


def _by_name(record: NamedTuple) -> Tuple:
    return tuple(map(sort_key, record))


def _around(ids: Sequence[int]) -> List[Tuple[int, int, int]]:
    """(block, next, previous) of a chain."""
    return list(zip(ids, [*ids[1:], 0], [0, *ids[:-1]]))


def _refuse_unfiled(pois: PoiLists, lists: Mapping[Town, Mapping[Street, int]]) -> None:
    """The software looks up the town and the street of a point of interest in the lists of the streets."""
    lost = [town for town in pois.towns if town not in lists]
    if lost:
        raise ValueError(f"there are points of interest in {', '.join(filter(None, lost[0]))!r}, which is in no list of towns")
    for town in pois.towns:
        names = {"", *(street.name for street in lists[town])}
        for p in pois.in_town(town):
            if p.street not in names and town == (p.town, p.region):
                raise ValueError(f"point of interest {p.number} ({p.name!r}) is in {p.street!r}, which is not in the list of {p.town!r}")


class SearchChain:
    """The blocks 0x0D, 0x0C, 0x0F, 0x0E of the towns of one country in `db`, then 0x11 and 0x10 of its points of interest, in this order,
    and the country list in the start blocks."""

    def __init__(self, db: Database, lists: Mapping[Town, Mapping[Street, int]], pois: Optional[PoiLists] = None):
        """Reserve the blocks. `lists` gives every town its streets with their number of links; a town may have no streets.
        `pois` are filed under these towns and streets."""
        if not lists:
            raise ValueError("a country needs a town")
        self.pois, self._lists = pois, lists
        if pois is not None:
            _refuse_unfiled(pois, lists)
        towns = sorted(lists, key=_by_name)
        blocks = Spread()                                               # one stream of streets over all towns
        self.tree_of: Dict[Town, int] = {}
        self.street_trees = TreeBlocks(STREET_LETTERS)
        for town in towns:
            items: List[Item] = []
            for _, group in groupby(self._in_order(town), key=lambda e: sort_key(e[0].name)[0]):
                same = list(group)
                block, first = blocks.add(len(same), sum(NAME + STREET + LINK * links for _, links in same), (name for street, _ in same for name in street))
                items += [Item(street.name, block, i) for i, (street, _) in enumerate(same, first)]
            if items:
                self.tree_of[town] = len(self.tree_of)
                self.street_trees.add(letter_tree(items))
        self._counts = blocks.counts
        towns_size = lambda some: _towns_size(some, self._points(some))
        self.towns: List[List[Town]] = spread((list(g) for _, g in groupby(towns, key=lambda t: sort_key(t.name)[0])), towns_size)
        self.town_tree = TreeBlocks(TOWN_LETTERS, [letter_tree(
            [Item(town.name, b, i) for b, entries in enumerate(self.towns) for i, town in enumerate(entries)])])

        self.town_tree.reserve(db)
        self.town_ids = [db.reserve(TOWNS, towns_size(entries)) for entries in self.towns]
        self.street_trees.reserve(db)
        self.street_ids = [db.reserve(STREETS, size) for size in blocks.sizes]
        if pois is not None:
            pois.reserve(db)

    def _in_order(self, town: Town) -> List[Tuple[Street, int]]:
        streets = sorted(self._lists[town].items(), key=lambda e: _by_name(e[0]))
        for street, links in streets:
            if not 0 < links <= MAX_LINKS:
                raise ValueError(f"{street} of {town} has {links} runs of segments; its record can hold 1 to {MAX_LINKS}")
        return streets

    def street_blocks(self) -> Iterator[List[Tuple[Town, Street]]]:
        """What each block 0x0E has."""
        entries = ((town, street) for towns in self.towns for town in towns for street, _ in self._in_order(town))
        return (list(islice(entries, count)) for count in self._counts)

    def _points(self, towns: Sequence[Town]) -> Optional[List[List[PointList]]]:
        return None if self.pois is None else [self.pois.of(town) for town in towns]

    def fill(self, db: Database, country: str, record: CountryRecord, centres: Mapping[Town, Tuple[int, int]],
             links: Mapping[Town, Mapping[Street, Sequence[Link]]], tile_ids: Optional[Mapping[Hashable, int]] = None) -> None:
        """Write all blocks, now that the BLOCK_IDs and offsets of the tiles are known. `centres` as in `build_towns`. With points of
        interest `tile_ids` gives the BLOCK_IDs of the street tiles by their key."""
        if self.pois is not None:
            if tile_ids is None:
                raise ValueError("points of interest need the BLOCK_IDs of the street tiles")
            self.pois.fill(db, tile_ids)
        letters = TreeBlocks(LETTERS, [letter_tree([Item(country, 0, 0)])])
        letters.ids = [FRONT_IDS[LETTERS]]
        letters.fill(db, [FRONT_IDS[COUNTRIES]])
        db.fill(FRONT_IDS[COUNTRIES], build_country(country, record, self.town_tree.at(0), self.pois.of(None) if self.pois else ()))
        self.town_tree.fill(db, self.town_ids)
        root = lambda town: self.street_trees.at(self.tree_of[town]) if town in self.tree_of else (0, 0, 0)
        for towns, (block_id, after, before) in zip(self.towns, _around(self.town_ids)):
            db.fill(block_id, build_towns([(town, root(town), centres[town]) for town in towns], after, before, self._points(towns)))
        self.street_trees.fill(db, self.street_ids)
        at, own = None, {}
        for streets, (block_id, after, before) in zip(self.street_blocks(), _around(self.street_ids)):
            entries = []
            for town, street in streets:
                if town != at:
                    at, own = town, links[town]
                entries.append((street, own[street]))
            db.fill(block_id, build_streets(entries, after, before))
