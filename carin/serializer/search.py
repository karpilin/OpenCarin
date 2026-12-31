"""Destination entry: country -> town -> street -> road tile, for a map with one country and one town.

The blocks and what they name (docs/carindb/01-architecture.md 4.3, 4.4, 4.4.1; 03-road-network.md 6.3.1):

    0x0B letters of the countries -> 0x0A country -> 0x0D letters of its towns -> 0x0C town, with a segment at its centre
      -> 0x0F letters of its streets -> 0x0E street, with its links: tile, offset of the first segment, number of segments

    chain = SearchChain(db, {"high street": 2, ...})        # street -> number of links: reserves the blocks, sizes are final
    ... reserve and link the road tiles ...
    chain.fill(db, "united kingdom", constants.countries[0xDF], "chislehurst", "kent", centre, {"high street": [link, link], ...})

All names are given as stored: lower case Latin-1. Rules kept:

- Names are in order without regard to accents, and a street block has at most 8 sectors, the largest on the GB CD 21462.
- A letter tree (`letter_tree`) splits a group of names by their next letter only when the group is spread over several blocks;
  letter `@` stands for the end of a name. This is the rule of 4.4.1 that rebuilds the road name trees of two CDs.
- A street has one record with all its links. Its links go over the whole map: two streets of one name are one entry of the
  unit's list, because there is only one town to tell them apart by.

Not written: house numbers (every link says "none"), names with the words in another order ("road walden", flag 0x1000 on
the CDs), alternative names, points of interest of a town or a country.

The record layouts were cross-checked with OpenLion's `carin_search.py` (https://github.com/hyprninja/OpenLion, MIT); no code
is taken from it.
"""
from __future__ import annotations

import struct
import unicodedata
from itertools import groupby
from typing import Dict, List, Mapping, NamedTuple, Sequence, Tuple

from carin.serializer.database import COUNTRIES, FRONT_IDS, LETTERS, SECTOR, CountryRecord, Database

TOWN_LETTERS, TOWNS, STREET_LETTERS, STREETS = 0x0D, 0x0C, 0x0F, 0x0E
HEADER = 48                          # of 0x0A, 0x0C and 0x0E; their section 0, the names, follows it
TREE_HEADER = 12                     # of the letter trees
NAME, TREE, STREET, LINK, TOWN = 8, 12, 6, 24, 24                    # record sizes, DB-REL 34
MAX_BLOCK = 8 * SECTOR
MAX_LINKS = 0xFF                     # the count in a street record is a byte
FULL_NAME = 0x0002                   # name flags: a name as people write it
NO_NUMBERS = (0x7FFF,) * 4
END = "@"
OWN_LETTERS = "äöü"                  # letters of their own in a tree, not an accented a, o, u


# ------------------------------------------------------------------ letters
def _plain(ch: str) -> str:
    """The letter without its accent, when that is one Latin-1 letter (the micro sign would become a Greek one)."""
    base = [c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)]
    return base[0] if len(base) == 1 and base[0] < "\u0100" else ch


def sort_key(name: str) -> Tuple[str, str]:
    """The order of names on the disc: accents count only between names that are the same without them."""
    return "".join(map(_plain, name)), name


class TreeEntry(NamedTuple):
    letter: str
    leaf: bool
    target: int                      # leaf: number of the block with the names; else number of the list one level down
    first: int                       # leaf: number of the first name in that block
    count: int                       # names, or entries of the list one level down


def _letters(chars: Sequence[str]) -> List[str]:
    """The letters under which a group is entered: an accented letter also under its plain one."""
    return sorted(set(chars) | {_plain(c) for c in chars if c not in OWN_LETTERS})


def letter_tree(blocks: Sequence[Sequence[str]]) -> List[List[TreeEntry]]:
    """The letter tree over names in `sort_key` order, given as they are spread over blocks. List 0 is the root."""
    lists: List[List[TreeEntry]] = []

    def split(group: Sequence[Tuple[str, int, int]], depth: int) -> int:
        at = len(lists)
        lists.append([])
        letter = lambda item: item[0][depth] if depth < len(item[0]) else END
        for _, part in groupby(group, key=lambda item: _plain(letter(item))):
            part = list(part)
            (_, block, first), last = part[0], part[-1][1]
            if block == last:
                to = (True, block, first, len(part))
            else:
                below = split(part, depth + 1)
                to = (False, below, 0, len(lists[below]))
            lists[at] += [TreeEntry(c, *to) for c in _letters([letter(item) for item in part])]
        return at

    split([(name, b, i) for b, names in enumerate(blocks) for i, name in enumerate(names)], 0)
    return lists


def tree_size(lists: Sequence[Sequence[TreeEntry]]) -> int:
    return TREE_HEADER + TREE * sum(map(len, lists))


def build_letter_tree(block_type: int, lists: Sequence[Sequence[TreeEntry]], own_id: int, targets: Sequence[int]) -> bytes:
    """0x0B, 0x0D or 0x0F. `targets` are the BLOCK_IDs of the blocks with the names."""
    offsets = [TREE_HEADER + TREE * sum(map(len, lists[:i])) for i in range(len(lists))]
    out = struct.pack(">IHBBHH", own_id, block_type, 0, 0, TREE_HEADER, sum(map(len, lists)))
    for e in (e for entries in lists for e in entries):
        block, offset = (targets[e.target], HEADER + NAME * e.first) if e.leaf else (own_id, offsets[e.target])
        out += struct.pack(">IBBHHH", block, e.letter.encode("latin-1")[0], e.leaf, offset, e.count, 0)
    return out


# ------------------------------------------------------------------ records
class Link(NamedTuple):
    """One run of a street's segments in a tile."""
    x: int                           # centre of the tile, CARIN units
    y: int
    tile: int                        # BLOCK_ID
    offset: int                      # of the first segment
    count: int


def _text(name: str) -> bytes:
    return name.encode("latin-1") + b"\0"


def _streets_size(names: int, links: int, text: int) -> int:
    records = HEADER + (NAME + STREET) * names
    return records + -records % 4 + LINK * links + text


def spread_streets(links: Mapping[str, int]) -> List[List[str]]:
    """The streets, given with their number of links, in order and spread over blocks of at most MAX_BLOCK bytes."""
    blocks: List[List[str]] = []
    count = total = text = 0
    for _, group in groupby(sorted(links, key=sort_key), key=lambda name: sort_key(name)[0]):
        group = list(group)                              # names that differ in accents only cannot be split by a letter
        for name in group:
            if not 0 < links[name] <= MAX_LINKS:
                raise ValueError(f"street {name!r} has {links[name]} runs of segments; its record can hold 1 to {MAX_LINKS}")
        more = len(group), sum(links[n] for n in group), sum(len(_text(n)) for n in group)
        if not blocks or _streets_size(count + more[0], total + more[1], text + more[2]) > MAX_BLOCK:
            blocks.append([])
            count = total = text = 0
        blocks[-1] += group
        count, total, text = count + more[0], total + more[1], text + more[2]
        if _streets_size(count, total, text) > MAX_BLOCK:
            raise ValueError(f"the streets named {group[0]!r} do not fit into a block")
    return blocks


def build_streets(names: Sequence[str], links: Mapping[str, Sequence[Link]], after: int = 0, before: int = 0) -> bytes:
    """0x0E: names, streets, links, text. `after` and `before` are the next and the previous block of the chain."""
    streets_at = HEADER + NAME * len(names)
    links_at = streets_at + STREET * len(names)
    links_at += -links_at % 4
    total = sum(len(links[n]) for n in names)
    text_at, link_at = links_at + LINK * total, links_at
    first, second, third, text = b"", b"", b"", b""
    for i, name in enumerate(names):
        first += struct.pack(">4H", text_at + len(text), FULL_NAME, 0, streets_at + STREET * i)
        second += struct.pack(">HBBH", link_at, len(links[name]), 0, 0)
        for l in links[name]:
            third += struct.pack(">ii4HIHH", l.x, l.y, *NO_NUMBERS, l.tile, l.offset, l.count)
        link_at += LINK * len(links[name])
        text += _text(name)
    head = struct.pack(">IHBB6H", 0, STREETS, 0, 0, HEADER, len(names), streets_at, len(names), links_at, total)
    head = head.ljust(HEADER - 8, b"\0") + struct.pack(">II", after, before)
    return (head + first + second).ljust(links_at, b"\0") + third + text


def _town_size(name: str, region: str) -> int:
    return HEADER + NAME + TOWN + len(_text(name)) + len(_text(region))


def build_town(name: str, region: str, streets: Tuple[int, int, int], centre: Tuple[int, int]) -> bytes:
    """0x0C with one town. `streets` = BLOCK_ID, offset and count of the root of its letter tree; `centre` = BLOCK_ID of a
    street tile and offset of a segment in it, the destination when a town is chosen without a street."""
    record = HEADER + NAME
    text = record + TOWN
    out = struct.pack(">IHBB4H", 0, TOWNS, 0, 0, HEADER, 1, record, 1).ljust(HEADER, b"\0")
    out += struct.pack(">4H", text, FULL_NAME, text + len(_text(name)) if region else 0, record)
    out += struct.pack(">IHHHHIH6x", *streets, 0, 0, *centre)
    return out + _text(name) + _text(region)


def build_country(name: str, country: CountryRecord, towns: Tuple[int, int, int]) -> bytes:
    """0x0A with one country. `towns` = BLOCK_ID, offset and count of the root of the letter tree of its towns."""
    record = HEADER + NAME
    text = record + len(country.record)
    out = struct.pack(">IHBB4H", 0, COUNTRIES, 0, 0, HEADER, 1, record, 1).ljust(HEADER, b"\0")
    out += struct.pack(">HHI", text, country.language, record)
    return out + struct.pack(">IHH", *towns) + country.record[8:] + _text(name)


# ------------------------------------------------------------------ the chain
class SearchChain:
    """The blocks 0x0D, 0x0C, 0x0F, 0x0E of one town in `db`, in this order, and the country list in the start blocks."""

    def __init__(self, db: Database, town: str, region: str, links: Mapping[str, int]):
        """Reserve the blocks. `links` gives the number of links of every street; there may be no street at all."""
        self.town, self.region = town, region
        self.streets = spread_streets(links)
        self.town_tree = letter_tree([[town]])
        self.street_tree = letter_tree(self.streets) if self.streets else []
        size = tree_size(self.street_tree)
        if size > MAX_BLOCK:
            raise ValueError(f"the letter tree of {len(links)} streets needs {size} bytes; one block of {MAX_BLOCK} is written")
        self.town_tree_id = db.reserve(TOWN_LETTERS, tree_size(self.town_tree))
        self.town_id = db.reserve(TOWNS, _town_size(town, region))
        self.street_tree_id = db.reserve(STREET_LETTERS, size) if self.streets else 0
        self.street_ids = [
            db.reserve(STREETS, _streets_size(len(names), sum(links[n] for n in names), sum(len(_text(n)) for n in names)))
            for names in self.streets]

    def fill(self, db: Database, country: str, record: CountryRecord, centre: Tuple[int, int],
             links: Mapping[str, Sequence[Link]]) -> None:
        """Write all blocks, now that the BLOCK_IDs and offsets of the tiles are known."""
        letters, countries = FRONT_IDS[LETTERS], FRONT_IDS[COUNTRIES]
        db.fill(letters, build_letter_tree(LETTERS, letter_tree([[country]]), letters, [countries]))
        root = (self.town_tree_id, TREE_HEADER, len(self.town_tree[0]))
        db.fill(countries, build_country(country, record, root))
        db.fill(self.town_tree_id, build_letter_tree(TOWN_LETTERS, self.town_tree, self.town_tree_id, [self.town_id]))
        root = (self.street_tree_id, TREE_HEADER, len(self.street_tree[0])) if self.streets else (0, 0, 0)
        db.fill(self.town_id, build_town(self.town, self.region, root, centre))
        if self.streets:
            db.fill(self.street_tree_id,
                    build_letter_tree(STREET_LETTERS, self.street_tree, self.street_tree_id, self.street_ids))
        around = [0, *self.street_ids, 0]
        for i, (block_id, names) in enumerate(zip(self.street_ids, self.streets)):
            db.fill(block_id, build_streets(names, links, after=around[i + 2], before=around[i]))
