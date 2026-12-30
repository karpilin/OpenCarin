"""From sectors of a disc image to the blocks of its CARINdb: number, type, map layer, area.

    blocks = DiscBlocks.open("dataset/GBR_IR_13_14.img")
    for hit in blocks.covering(lba=93632, count=64):       # sectors of 2048 bytes, as in reads.csv
        print(hit.block.sector, hit.block.type, hit.units)

A block number is BLOCK_ID >> 8, in block units of the disc: 2048 bytes in the /carindb of the CDs, 512 in /DB/DB_0 and
/DB/DB_1, which form one address space. Layout, unit and decoding come from carin.parser; the BLOCK_MAP of the superblock,
which carin.parser does not read, is read here (docs/carindb/01-architecture.md, 3.1).
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Tuple, Union

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from carin.parser.iso import BLOCK_HDR, CARIN_WINDOW, ISO_SECTOR, CarinVolume, IsoImage, to_carin, to_wgs84  # noqa: E402
from carin.parser.spatial import TYPE_CELL, TYPE_GRID  # noqa: E402

SUPERBLOCK, LAYER_DIRECTORY = 0x12, 0x07
MAX_LENGTH = 255                 # BLOCK_ID has 8 bits for the length

# What a type holds, after docs/carindb (01-architecture.md 1.2 and 4, 02-geo.md 8, 03-road-network.md 6)
TYPE_NAMES = {
    0x00: "road tile, finest", 0x01: "road tile, coarsest", 0x02: "road tile, coarser", 0x03: "road tile, coarse",
    0x04: "house numbers", 0x06: "POI tile", 0x07: "country info, layer directory", 0x08: "layer grid",
    0x09: "layer cell", 0x0A: "country table", 0x0B: "alphabetical index", 0x0C: "administrative parcel",
    0x0D: "city name trie", 0x0E: "street name parcel", 0x0F: "street name trie", 0x10: "POI parcel",
    0x11: "POI name trie", 0x12: "superblock", 0x13: "CD info", 0x14: "area/line layer 14", 0x15: "area/line layer 15",
    0x16: "area/line layer 16", 0x17: "TMC table 17", 0x18: "TMC table 18", 0x19: "TMC table 19", 0x1A: "TMC table 1A",
    0x1B: "TMC position index", 0x1C: "area/line layer 1C", 0x1D: "area/line layer 1D", 0x1E: "area/line layer 1E"}

# offset of the box (4 x i32) in the plain start of a tile, 02-geo.md 7.4
BOX_OFFSET = {0x00: 0x44, 0x01: 0x44, 0x02: 0x44, 0x03: 0x44, 0x06: 0x10,
              0x14: 0x20, 0x15: 0x20, 0x16: 0x20, 0x1C: 0x20, 0x1D: 0x20, 0x1E: 0x20}


def type_name(block_type: int) -> str:
    return "%02X %s" % (block_type, TYPE_NAMES.get(block_type, "?"))


class Block(NamedTuple):
    sector: int                  # block number
    length: int                  # units on the disc
    type: int
    comp: int                    # COMPRESSION_FLAG


class Hit(NamedTuple):
    """The part of a block that a run of sectors covers."""
    block: Block
    first: int                   # first covered unit, counted from the start of the block
    units: int                   # covered units

    @property
    def whole(self) -> bool:
        return self.units == self.block.length


class MapEntry(NamedTuple):
    """One entry of the superblock's BLOCK_MAP; the three are BLOCK_IDs, 0 = none."""
    type: int
    index: int                   # first 0x08 block of the type's layer
    first: int
    last: int


def parse_block_map(superblock: bytes) -> List[MapEntry]:
    offset, count = struct.unpack_from(">HH", superblock, 0x4C)
    if offset + 16 * count > len(superblock):
        raise ValueError("the BLOCK_MAP lies outside the superblock")
    out = []
    for i in range(count):
        block_type, _, index, first, last = struct.unpack_from(">HHIII", superblock, offset + 16 * i)
        out.append(MapEntry(block_type, index, first, last))
    return out


class DiscBlocks:
    def __init__(self, volume: CarinVolume):
        self.volume = volume
        self.unit = volume.sector_size
        self._per_sector = ISO_SECTOR // self.unit
        root = volume.read_sectors(0, 1024 // self.unit or 1)        # 512-byte unit: the root is longer than it declares
        self.block_map = {e.type: e for e in parse_block_map(root)}
        self._root = root
        self._layer_of: Optional[Dict[int, int]] = None

    @classmethod
    def open(cls, path: Union[str, Path]) -> "DiscBlocks":
        return cls(CarinVolume(IsoImage(str(path))))

    def close(self) -> None:
        self.volume.image.close()

    # ---- addresses
    def units_of(self, lba: int, count: int) -> List[Tuple[int, int]]:
        """(first block unit, number of units) of the database in a run of disc sectors, one entry per file."""
        out = []
        for i, part in enumerate(self.volume.parts):
            end = part.lba + (part.size + ISO_SECTOR - 1) // ISO_SECTOR
            first, last = max(lba, part.lba), min(lba + count, end)
            if first < last:
                start = (first - part.lba) * self._per_sector
                stop = min((last - part.lba) * self._per_sector, self.volume.sectors[i])
                if start < stop:
                    out.append((i * CARIN_WINDOW + start, stop - start))
        return out

    def unit_at(self, path: str, offset: int) -> int:
        """Block unit at a byte offset in one of the database files."""
        for i, part in enumerate(self.volume.parts):
            if part.path.lower() == path.lower():
                return i * CARIN_WINDOW + offset // self.unit
        raise ValueError(f"{path} is not part of the database")

    # ---- blocks
    def _headers(self, start: int, stop: int) -> List[Optional[Block]]:
        """What the units start..stop-1 say when they are taken for the start of a block; None = no valid header."""
        data = self.volume.read_sectors(start, stop - start)
        out: List[Optional[Block]] = []
        for i in range(stop - start):
            head = data[i * self.unit:i * self.unit + 8]
            block = None
            if len(head) == 8:
                block_id, block_type, comp, _ = struct.unpack(BLOCK_HDR, head)
                if block_id >> 8 == start + i and block_id & 0xFF:
                    block = Block(start + i, block_id & 0xFF, block_type, comp)
            out.append(block)
        return out

    def blocks_in(self, first: int, units: int) -> List[Hit]:
        """The blocks that cover these units (of one file), in disc order.

        A block has no pointer to the one before it, so the chain is picked up by looking back as far as a block can be
        long. A header counts only if the block it announces ends at another header or at the end of the file; data that
        look like a header by chance do not pass that. The superblock on 512-byte units is longer than it declares; the
        unit after it belongs to no block here.
        """
        part, local = divmod(first, CARIN_WINDOW)
        base, size = part * CARIN_WINDOW, self.volume.sectors[part]
        end = min(local + units, size)
        start = max(0, local - MAX_LENGTH)
        stop = min(size, end + MAX_LENGTH + 1)
        headers = self._headers(base + start, base + stop)
        out, at = [], start
        while at < end:
            block = headers[at - start]
            if block is not None:
                after = at + block.length
                if after < size and at and headers[after - start] is None:
                    block = None
            if block is None:
                at += 1
                continue
            after = at + block.length
            if after > local:
                low, high = max(at, local), min(after, end)
                out.append(Hit(block, low - at, high - low))
            at = after
        return out

    def covering(self, lba: int, count: int) -> List[Hit]:
        """The blocks in a run of disc sectors; empty when it does not touch the database."""
        return [hit for first, units in self.units_of(lba, count) for hit in self.blocks_in(first, units)]

    # ---- attribution
    def _layers(self) -> Dict[int, int]:
        """Number of each 0x08 and 0x09 block -> type of the tiles that its layer holds."""
        if self._layer_of is None:
            self._layer_of = {}
            for entry in self.block_map.values():
                sector = entry.index >> 8
                while entry.index and sector not in self._layer_of:
                    try:
                        block = self.volume.block(sector)
                    except (ValueError, struct.error):
                        break
                    if block.type != TYPE_GRID or block.data is None:
                        break
                    self._layer_of[sector] = entry.type
                    offset, count = struct.unpack_from(">HH", block.data, 8)
                    for cell in struct.unpack_from(f">{count}I", block.data, offset):
                        if cell:
                            self._layer_of[cell >> 8] = entry.type
                    sector += block.length                   # a grid goes on in the next block
                    if any(e.index >> 8 == sector for e in self.block_map.values()):
                        break
        return self._layer_of

    def layer_type(self, block: Block) -> Optional[int]:
        """Type of the tiles of the layer a block belongs to: the block's own type for a tile, else through the grids."""
        if block.type in BOX_OFFSET:
            return block.type
        return self._layers().get(block.sector) if block.type in (TYPE_GRID, TYPE_CELL) else None

    def in_block_map(self, block: Block) -> Optional[bool]:
        """Whether the block lies between the first and last block the BLOCK_MAP gives for its type; None = no entry."""
        entry = self.block_map.get(block.type)
        return entry.first >> 8 <= block.sector <= entry.last >> 8 if entry and entry.first else None

    def box(self, block: Block) -> Optional[Tuple[int, int, int, int]]:
        """Area of a tile as x0, y0, x1, y1 in CARiN units; None for other types and for packed tiles whose box is packed."""
        offset = BOX_OFFSET.get(block.type)
        if offset is None:
            return None
        raw = self.volume.read_sectors(block.sector, 1)
        if block.comp == 2:
            decoded = self.volume.block(block.sector).data
            if decoded is None:
                return None
            raw = decoded
        x0, y0, x1, y1 = struct.unpack_from(">4i", raw, offset)
        return (x0, y0, x1, y1) if x0 < x1 and y0 < y1 else None

    def holds(self, block: Block, position: Tuple[float, float]) -> Optional[bool]:
        """Whether a tile's area holds (lat, lon); None when the block has no area."""
        box = self.box(block)
        if box is None:
            return None
        x, y = to_carin(position[1], position[0])
        return box[0] <= x < box[2] and box[1] <= y < box[3]

    def area(self, block: Block) -> str:
        """Area of a tile, "lat0,lon0..lat1,lon1" in degrees, or ""."""
        box = self.box(block)
        if box is None:
            return ""
        (lon0, lat0), (lon1, lat1) = to_wgs84(*box[:2]), to_wgs84(*box[2:])
        return "%.3f,%.3f..%.3f,%.3f" % (lat0, lon0, lat1, lon1)


def format_types(hits: Iterable[Hit]) -> str:
    """Block types in the order of the disc with the number of blocks: "0E*3 11*1"."""
    counts: Dict[int, int] = {}
    for hit in hits:
        counts[hit.block.type] = counts.get(hit.block.type, 0) + 1
    return " ".join("%02X*%d" % item for item in counts.items())
