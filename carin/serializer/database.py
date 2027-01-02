"""A small `/carindb` from blocks: block placement, the start blocks, and the grids that lead to the map tiles.

Order on the disc, as on the 2013/14 CDs (2048-byte sectors): 0x12 superblock, 0x13, 0x07, 0x0B, 0x0A in sectors 0 to 4, then
whatever is reserved or appended, without gaps. A BLOCK_ID is `sector << 8 | length in sectors`, so a block's id is final as
soon as its size is known:

    db = Database(constants)
    a = db.reserve(0x0D, size)              # an id now, the bytes later: for blocks that name each other
    b = db.append(block)                    # reserve and fill in one step
    db.fill(a, block_that_names_b)
    db.fill(FRONT_IDS[0x0A], countries)     # start blocks that are never filled stay empty: a header and zeros
    db.add_layer(0, root, {tile_id: tile_box, ...})
    db.append_layer(AREA_LAYERS[0x16], root, [(box, block), ...])        # tiles that are ready: append them, then add_layer
    carindb = db.build()                    # writes 0x07 and the BLOCK_MAP of 0x12

`fill` hands each finished block to a sink and keeps none. By default that is a `Placed` in memory, whose bytes `build` returns. A map that is too large for that gives
another one, over a file (`Placed`, `InARow`), and ends with `finish` instead of `build`.

The menus of the points of interest offer the categories that section 0 of 0x07 lists. `Database(constants, categories)` lists those
that the map has; without `categories` the list is the donor's.

What cannot be computed is read from a donor disc when the disc is built (`read_constants`): the superblock with its
RECORD_SIZE_TABLE, the country records of 0x0A, and parameters of 0x07 and of the street tiles. Every block is plain (CF=0).
As in the plain blocks of the GB CD 21462 (38,100 of them), header byte +7 is 0.

Each layer record of 0x07 ends with four parameters, also that of a layer the disc does not have. Run in the emulator: the
software draws areas and railways, and takes for each scale the layer made for it, only when the parameters of the absent area
layers are there too. When those are zero it draws the roads of a 0x16 layer at every scale from 1 km up, and no areas. So a
disc whose only area layer is 0x16 with roads gets the parameters of its own layers, and a disc with more area layers gets
those of all 12 records.
"""
from __future__ import annotations

import io
import re
import struct
from array import array
from dataclasses import dataclass, field
from typing import BinaryIO, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Set, Tuple, Union

from carin.parser.iso import CarinVolume, to_carin
from carin.parser.spatial import (DIR_OFFSET, DIR_RECORD_SIZE, DIR_RECORDS, SpatialIndex, TYPE_CELL, TYPE_DIRECTORY,
                                  TYPE_GRID, layer_directory)

SECTOR = 2048
DB_REL = 34
SUPERBLOCK, BUILD_INFO, LETTERS, COUNTRIES = 0x12, 0x13, 0x0B, 0x0A
FRONT_IDS = {t: s << 8 | 1 for s, t in enumerate((SUPERBLOCK, BUILD_INFO, TYPE_DIRECTORY, LETTERS, COUNTRIES))}
MAX_LENGTH = 0xFF                                   # sectors of one block

BLOCK_MAP_DESC = 0x4C                               # superblock: u16 offset, u16 count of the BLOCK_MAP
BLOCK_MAP_ENTRY = 16
LETTERS_AT = (0x0C, 0x44)                           # superblock: u32 BLOCK_ID, u16 offset, u16 count of 0x0B, twice
COUNTRY_RECORD = 56                                 # 0x0A section 1
UNMAPPED = (TYPE_GRID, TYPE_CELL)                   # block types without a BLOCK_MAP entry
LAYER_PARAMS = 20                                   # 0x07 layer record: four u16 after BLOCK_ID and root square
DIR_TAIL = DIR_OFFSET + DIR_RECORDS * DIR_RECORD_SIZE
CATEGORY = struct.Struct(">HHH")                     # 0x07 section 0: category of points of interest, its name (all are empty), 0
EXTRA_CATEGORIES = (28,)                            # the software knows it ("MILITARY BASE"), but the CDs do not list it
LARGEST_CELL = 0xFFFF                               # bytes of a block 0x09: its offsets are u16
STREET_WORDS = (0x54, 0x74)                         # street tile header, after the bbox
LEVEL_WORDS, NO_LEVEL = 0x60, 0x0020C49B             # in it: metres to the road levels 0x01, 0x02, 0x03; the value for "no such level"
AREA_LAYERS = {0x14: 5, 0x15: 6, 0x16: 7, 0x1C: 9, 0x1D: 10, 0x1E: 11}       # tile type -> record in 0x07
ROADS_ONLY = 0x16                                   # the area layer that can stand alone, with roads

Box = Tuple[int, int, int, int]


# ------------------------------------------------------------------ the donor
class CountryRecord(NamedTuple):
    language: int                                   # of the country's name in 0x0A
    record: bytes                                   # its record, with 0 for the town list and the points of interest


@dataclass(frozen=True)
class DonorConstants:
    """What a build takes from a donor disc. `taken` says it in words."""
    table: Dict[int, int]                           # RECORD_SIZE_TABLE
    superblock: bytes                               # block 0x12, one sector; its BLOCK_MAP is written anew
    directory_head: bytes                           # 0x07 +0x08..+0x13
    layer_params: Tuple[bytes, ...]                 # 0x07, last 8 bytes of each layer record
    directory_tail: bytes                           # 0x07 +0x164 to the end: trailer, POI categories, country record
    street_words: bytes                             # street tile header +0x54..+0x73, without BLOCK_IDs and distances to coarse levels
    bibliography: bytes                             # /BIBLIOGR: CD-ID, DB-REL and the software releases
    taken: Tuple[str, ...] = ()
    countries: Mapping[int, CountryRecord] = field(default_factory=dict)     # COUNTRY_ID -> what 0x0A says about it


def read_countries(block: bytes) -> Dict[int, CountryRecord]:
    """The records of a plain 0x0A block by COUNTRY_ID, without what points to other blocks."""
    out: Dict[int, CountryRecord] = {}
    offset, count = struct.unpack_from(">HH", block, 8)
    for at in range(offset, offset + 8 * count, 8):
        _, language, record_at = struct.unpack_from(">HHI", block, at)
        record = bytearray(block[record_at:record_at + COUNTRY_RECORD])
        record[0:8], record[0x18:0x1C] = bytes(8), bytes(4)
        out.setdefault(struct.unpack_from(">H", record, 0x28)[0], CountryRecord(language, bytes(record)))
    return out


def read_constants(vol: CarinVolume, lon: float, lat: float) -> DonorConstants:
    """Read the constants from a CD of the 2013/14 kind. The street tile words come from its tile at (lon, lat), or from its
    first street tile when it has none there."""
    if vol.sector_size != SECTOR or vol.db_rel != DB_REL:
        raise ValueError(f"the donor must be a CD with DB-REL {DB_REL} and 2048-byte units, "
                         f"this one has DB-REL {vol.db_rel} and {vol.sector_size}-byte units")
    superblock = vol.read_sectors(0, 1)
    directory = layer_directory(vol)
    d = directory.payload
    tile = SpatialIndex(vol).tile_at_xy(0, *to_carin(lon, lat))
    sector = tile >> 8 if tile else next(b.sector for b in vol.walk() if b.type == 0)
    words = bytearray(vol.read_sectors(sector, 1)[slice(*STREET_WORDS)])     # the header is not packed
    struct.pack_into(">II", words, 0, 0, 0)                                  # +0x54 its 0x04 block, +0x58 its 0x03 tile
    # The distances say where the donor has a coarse road level. Run in the emulator: with them on a disc without such a level the
    # planner refuses most trips of more than 6 km. NO_LEVEL is what the coarse tiles of the CDs have there; no street tile of the GB CD
    # has it, so that it works in a street tile is seen in the emulator only.
    struct.pack_into(">3I", words, LEVEL_WORDS - STREET_WORDS[0], NO_LEVEL, NO_LEVEL, NO_LEVEL)
    struct.pack_into(">I", words, 0x70 - STREET_WORDS[0], 0x00010000)        # as on tiles without a 0x04 block
    params = tuple(d[at + LAYER_PARAMS:at + DIR_RECORD_SIZE]
                   for at in range(DIR_OFFSET, DIR_TAIL, DIR_RECORD_SIZE))
    path = next((p for p in vol.image.files if p.upper() == "/BIBLIOGR"), None)
    if path is None:
        raise ValueError("the donor has no /BIBLIOGR")
    bibliography = vol.image.read(vol.image.files[path], 0, vol.image.files[path].size)
    countries = read_countries(vol.block(FRONT_IDS[COUNTRIES] >> 8).payload)
    return DonorConstants(
        vol.layout, superblock, d[8:DIR_OFFSET], params, d[DIR_TAIL:], bytes(words), bibliography,
        ("block 0x12 (sector 0): 2048 bytes, the BLOCK_MAP and the size of the country list in it are replaced",
         f"block 0x07 (sector {directory.sector}): +0x08..+0x13, the 4 x u16 parameters of the layers written "
         f"(of all {DIR_RECORDS} records when there are area layers besides {ROADS_ONLY:#x}), "
         f"and +{DIR_TAIL:#x} to the end ({len(d) - DIR_TAIL} bytes)",
         f"street tile at sector {sector}: header +0x5c and +0x6c (8 bytes)",
         f"/BIBLIOGR: {len(bibliography)} bytes, the CD-ID in it is replaced",
         f"block 0x0A (sector {FRONT_IDS[COUNTRIES] >> 8}): the {COUNTRY_RECORD}-byte record of the map's country, "
         f"without its links"),
        countries)


def donor_categories(constants: DonorConstants) -> Dict[int, int]:
    """The categories of points of interest that the donor lists -> offset of their names in 0x07."""
    at, count = struct.unpack_from(">HH", constants.directory_head)
    records = constants.directory_tail[at - DIR_TAIL:][:CATEGORY.size * count] if count else b""
    return {code: name for code, name, _ in CATEGORY.iter_unpack(records)}


def bibliography_with_id(text: bytes, cd_id: int) -> bytes:
    """/BIBLIOGR with another CD-ID. The unit keeps blocks of a disc in a cache by CD-ID, so every disc needs its own."""
    match = re.match(rb"(CD-ID\s+)(\d+)", text)
    if not match:
        raise ValueError("/BIBLIOGR does not begin with a CD-ID")
    if not 0 < cd_id <= 99_999:
        raise ValueError(f"CD-ID {cd_id} is not a number of up to five digits")
    if int(match[2]) == cd_id:
        raise ValueError(f"CD-ID {cd_id} is the donor's")
    return match[1] + b"%05d" % cd_id + text[match.end():]


# ------------------------------------------------------------------ grids
def build_grid(cell_side: int, cells: List[int]) -> bytes:
    """0x08: the 0x09 BLOCK_ID of each cell, column by column from the south-west."""
    return struct.pack(">IHBBHHI", 0, TYPE_GRID, 0, 0, 0x10, len(cells), cell_side) + struct.pack(f">{len(cells)}I", *cells)


def cell_size(across: int, tiles: int) -> int:
    """Bytes of an index block 0x09 with `across` x `across` items that name so many tiles."""
    items = 0x14 + 2 * across * across
    return items + -items % 4 + 4 * tiles


def build_cell(root: Tuple[int, int, int], tiles: Mapping[int, Box]) -> bytes:
    """0x09 over the square `root` = (x0, y0, side): which tile covers each item. An item is the shortest tile side."""
    x0, y0, side = root
    item = min(min(b[2] - b[0], b[3] - b[1]) for b in tiles.values())
    q = side // item
    ids = sorted(tiles)
    first, second = 0x14, cell_size(q, 0)
    if side % item or cell_size(q, len(ids)) > LARGEST_CELL:
        raise ValueError(f"a cell of {side} units cannot hold {len(ids)} tiles in items of {item} units")
    pointers = [0] * (q * q)
    for i, block_id in enumerate(ids):
        bx0, by0, bx1, by1 = tiles[block_id]
        if any((v - o) % item for v, o in ((bx0, x0), (by0, y0), (bx1, x0), (by1, y0))):
            raise ValueError(f"tile {block_id:#x} does not lie on the items of {item} units")
        for column in range((bx0 - x0) // item, (bx1 - x0) // item):
            for row in range((by0 - y0) // item, (by1 - y0) // item):
                if not (0 <= column < q and 0 <= row < q) or pointers[column * q + row]:
                    raise ValueError(f"tile {block_id:#x} is outside the root square or overlaps another tile")
                pointers[column * q + row] = second + 4 * i
    out = struct.pack(">IHBB4HI", 0, TYPE_CELL, 0, 0, first, q * q, second, len(ids), item)
    return (out + struct.pack(f">{q * q}H", *pointers)).ljust(second, b"\0") + struct.pack(f">{len(ids)}I", *ids)


# ------------------------------------------------------------------ the database
def sealed(block_id: int, block_type: int, data: bytes) -> bytes:
    """The block as it is on the disc: its BLOCK_ID is written into it, and the rest up to the last sector is 0."""
    if struct.unpack_from(">H", data, 4)[0] != block_type:
        raise ValueError(f"block {block_id:#x} was reserved for type {block_type:#04x}")
    size = (block_id & 0xFF) * SECTOR
    if len(data) > size:
        raise ValueError(f"block {block_id:#x} has room for {size} bytes, not {len(data)}")
    return (struct.pack(">I", block_id) + data[4:]).ljust(size, b"\0")


class Placed:
    """A sink that puts every block where it is on the disc. `file` can be on a disk or in memory; `/carindb` begins at byte `at` of it."""

    def __init__(self, file: BinaryIO, at: int = 0):
        self.file, self.at = file, at

    def put(self, block_id: int, block_type: int, data: bytes) -> None:
        """`data` are whole sectors."""
        self.file.seek(self.at + (block_id >> 8) * SECTOR)
        self.file.write(data)


class InARow:
    """A sink that writes the blocks one behind the other as they come, for who puts them at their places later. `ids` and `types` say which they are."""

    def __init__(self, file: BinaryIO):
        self.file, self.ids, self.types = file, array("I"), array("H")

    def put(self, block_id: int, block_type: int, data: bytes) -> None:
        self.ids.append(block_id)
        self.types.append(block_type)
        self.file.write(data)


Sink = Union[Placed, InARow]


class Database:
    def __init__(self, constants: DonorConstants, categories: Optional[Iterable[int]] = None, sink: Optional[Sink] = None):
        """`categories` are those of the points of interest on the map; without points, None. `sink` gets the finished blocks; None: they stay in memory, for `build`."""
        self.constants = constants
        self.sink: Sink = Placed(io.BytesIO()) if sink is None else sink
        self._categories = None if categories is None else sorted(set(categories))
        self._category_list()                                 # refuses categories that the donor does not have
        self._types: Dict[int, int] = {}                      # BLOCK_ID -> type, in disc order
        self._filled: Set[int] = set()                        # BLOCK_IDs
        self._letters = b""                                   # the block 0x0B, of which 0x12 repeats some
        self._layers: Dict[int, Tuple[int, int, Tuple[int, int, int]]] = {}      # 0x07 index -> 0x08 id, tile type, root
        self._next = 0
        for block_type in FRONT_IDS:
            self.reserve(block_type, SECTOR)

    def _category_list(self) -> bytes:
        """The records of section 0 of 0x07 for the categories of the map, as many bytes as the donor has."""
        if self._categories is None:
            return b""
        categories, donors = self._categories, donor_categories(self.constants)
        unknown = set(categories) - set(donors) - set(EXTRA_CATEGORIES)
        if unknown:
            raise ValueError(f"the donor lists no category {min(unknown)} of points of interest")
        if len(categories) > len(donors):
            raise ValueError(f"the list of categories has room for {len(donors)}, not {len(categories)}")
        no_name = next(iter(donors.values()), 0)
        return b"".join(CATEGORY.pack(c, donors.get(c, no_name), 0) for c in categories).ljust(CATEGORY.size * len(donors), b"\0")

    @property
    def sectors(self) -> int:
        return self._next

    def reserve(self, block_type: int, size: int) -> int:
        """The BLOCK_ID of a new block of `size` bytes in the next free sectors. `fill` must follow before `build`."""
        length = -(-size // SECTOR)
        if not 1 <= length <= MAX_LENGTH:
            raise ValueError(f"a block of {size} bytes does not fit: a block has 1 to {MAX_LENGTH} sectors")
        block_id = self._next << 8 | length
        self._types[block_id] = block_type
        self._next += length
        return block_id

    def fill(self, block_id: int, data: bytes) -> None:
        """Set the bytes of a reserved block, as `sealed` makes them."""
        data = sealed(block_id, self._types[block_id], data)
        if block_id == FRONT_IDS[LETTERS]:
            self._letters = data
        self._filled.add(block_id)
        self.sink.put(block_id, self._types[block_id], data)

    def append(self, data: bytes) -> int:
        """Place a finished block in the next free sectors; its BLOCK_ID field is set."""
        block_id = self.reserve(struct.unpack_from(">H", data, 4)[0], len(data))
        self.fill(block_id, data)
        return block_id

    def add_layer(self, index: int, root: Tuple[int, int, int], tiles: Mapping[int, Box]) -> int:
        """Append the 0x09 and 0x08 blocks that lead to `tiles` {BLOCK_ID: box} and list them as layer `index` of 0x07.

        `root` = (x0, y0, side) is one cell, which is enough for a small map. Index 0 is the street layer, 4 the coarse road
        level 0x03; for the area layers see AREA_LAYERS.
        """
        types = {self._types[t] for t in tiles}
        if len(types) != 1:
            raise ValueError("a layer has tiles of one type, and at least one tile")
        if index in self._layers:
            raise ValueError(f"layer {index} is there already")
        block_type = types.pop()
        if AREA_LAYERS.get(block_type, index) != index:
            raise ValueError(f"tiles of type {block_type:#04x} belong to layer {AREA_LAYERS[block_type]}, not {index}")
        cell = self.append(build_cell(root, tiles))
        grid = self.append(build_grid(root[2], [cell]))
        self._layers[index] = (grid, block_type, root)
        return grid

    def append_layer(self, index: int, root: Tuple[int, int, int], tiles: Iterable[Tuple[Box, bytes]]) -> Dict[int, Box]:
        """Append finished tiles, given with their boxes, and the blocks that lead to them; -> {BLOCK_ID: box}."""
        boxes = {self.append(data): box for box, data in tiles}
        self.add_layer(index, root, boxes)
        return boxes

    def _directory(self) -> bytes:
        c = self.constants
        out = bytearray(struct.pack(">IHBB", 0, TYPE_DIRECTORY, 0, 0) + c.directory_head).ljust(DIR_TAIL, b"\0")
        types = {block_type for _, block_type, _ in self._layers.values()}
        every = bool(types & set(AREA_LAYERS) - {ROADS_ONLY})             # see the top of this file
        for index in range(DIR_RECORDS) if every else self._layers:
            struct.pack_into(">8s", out, DIR_OFFSET + DIR_RECORD_SIZE * index + LAYER_PARAMS, c.layer_params[index])
        for index, (grid, _, (x0, y0, side)) in self._layers.items():
            struct.pack_into(">I4i", out, DIR_OFFSET + DIR_RECORD_SIZE * index, grid, x0, y0, x0 + side, y0 + side)
        out += c.directory_tail
        if self._categories is not None:
            at, records = struct.unpack_from(">H", out, 8)[0], self._category_list()
            struct.pack_into(">H", out, 10, len(self._categories))
            out[at:at + len(records)] = records
        return bytes(out)

    def _superblock(self) -> bytes:
        out = bytearray(self.constants.superblock)
        at, count = struct.unpack_from(">HH", out, BLOCK_MAP_DESC)
        for where in LETTERS_AT:
            struct.pack_into(">I4s", out, where, FRONT_IDS[LETTERS], self._letters[8:12])
        grids = {block_type: grid for grid, block_type, _ in self._layers.values()}
        first: Dict[int, int] = {}
        last: Dict[int, int] = {}
        for block_id, block_type in self._types.items():              # the ids go up
            first.setdefault(block_type, block_id)
            last[block_type] = block_id
        mapped = set()
        for entry in range(at, at + BLOCK_MAP_ENTRY * count, BLOCK_MAP_ENTRY):
            block_type = struct.unpack_from(">H", out, entry)[0]
            struct.pack_into(">III", out, entry + 4, grids.get(block_type, 0), first.get(block_type, 0), last.get(block_type, 0))
            mapped.add(block_type)
        missing = set(self._types.values()) - mapped - set(UNMAPPED)
        if missing:
            raise ValueError(f"the donor's BLOCK_MAP has no entry for type {min(missing):#04x}")
        return bytes(out)

    def finish(self) -> None:
        """Write the start blocks, once all blocks are reserved and all layers are there. For this nothing else has to be filled."""
        self.fill(FRONT_IDS[TYPE_DIRECTORY], self._directory())
        for block_type in (BUILD_INFO, LETTERS, COUNTRIES):
            if FRONT_IDS[block_type] not in self._filled:
                self.fill(FRONT_IDS[block_type], struct.pack(">IHBB", 0, block_type, 0, 0))
        self.fill(FRONT_IDS[SUPERBLOCK], self._superblock())

    def blocks(self) -> Iterator[Tuple[int, int, bool]]:
        """(BLOCK_ID, type, whether it is filled) of every block in the order of the disc."""
        return ((block_id, block_type, block_id in self._filled) for block_id, block_type in self._types.items())

    def build(self) -> bytes:
        """The bytes of `/carindb`, of a database without a sink of its own."""
        self.finish()
        empty = [i for i in self._types if i not in self._filled]
        if empty:
            raise ValueError(f"block {empty[0]:#x} (type {self._types[empty[0]]:#04x}) was reserved but not filled")
        return self.sink.file.getvalue()
