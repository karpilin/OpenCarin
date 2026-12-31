#!/usr/bin/env python3
"""Structure check of a small map disc made by tools/build_osm_disc.py. Exit code 0 only when every rule holds.

    python tools/verify/check_osm_disc.py IMAGE [--osm OSM.json | --graph GRAPH.json] [--partial] [--donor DONOR.img] [--max N]

The image is read with carin.parser and the small parsers below; no code of the builder (carin/osm, carin/serializer) is used,
also not for the OpenStreetMap filter and the spelling of names, which are written down here a second time on purpose.

Always checked:
  ISO 9660   volume id, volume set id, both-endian fields, directory, path tables, length; CD-ID; OpenStreetMap attribution
  database   superblock, block chain, 0x07, grids 0x08 / 0x09, BLOCK_MAP; every BLOCK_ID named anywhere is a block of the
             image with that type and length; every tile is reached through the grid and lies where the grid says
  tiles      0x00: Tile00.check() (node order, level groups, cycles), twins of the edge nodes, bearings, alignment, sorted
             names with a closing record, a place for every segment, one run per street and class, size. 0x16: lines and vertices
  search     when there are blocks 0x0C to 0x0F: from the country letters down to every link of every street; a link lands on
             segments of its own street, and each list links every segment of every street filed under its place
With --osm (Overpass JSON) or --graph (nodes / segments JSON): names, lengths and geometry against the input, see `Roads`.
  --partial: the image holds only a part of the input, so roads outside its tiles are no fault.
With --donor: blocks whose stored bytes from +8 on equal a donor block (zeros at the end aside; blocks of zeros are not
  counted). Start-up blocks may be equal, any other type is a fault. A donor block that was unpacked or edited is not found.

What the check cannot say: whether the unit takes the disc. That needs a run in the emulator (tools/unit_emulator).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import struct
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import cos, hypot, radians
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from carin.parser.cf1.tile00 import Tile00, TileError  # noqa: E402
from carin.parser.iso import CarinVolume, IsoImage, K, open_image, to_carin, to_wgs84  # noqa: E402
from carin.parser.spatial import parse_cell, parse_grid_block, parse_layer_directory  # noqa: E402

UNIT, DB_REL, SUBREL = 2048, 34, 8            # of the 2013/14 BMW CDs, which the discs follow
STEP = 64                                     # CARIN units per grid step of a street tile
START_UP = (0x12, 0x13, 0x07, 0x0B, 0x0A)
STREETS, SCALE = 0x00, 0x16
LETTERS, COUNTRIES, PLACE_TRIE, PLACES, STREET_TRIE, STREET_LIST = 0x0B, 0x0A, 0x0D, 0x0C, 0x0F, 0x0E
SECTIONS = {0x00: 15, 0x07: 3, 0x08: 1, 0x09: 2, 0x0A: 4, 0x0B: 1, 0x0C: 6, 0x0D: 1, 0x0E: 6, 0x0F: 1, 0x16: 6}  # descriptors at +8
BOX_AT = {STREETS: 0x44, SCALE: 0x20}         # 4 x i32
BROKEN = (struct.error, ValueError, IndexError, KeyError, TileError)      # what reading a damaged block can raise

MAX_STEPS = 1.5                               # half a step of rounding, one more next to a tile edge (only cuts lie on edges)
MAX_OFF = MAX_STEPS * 2 ** 0.5                # the same in x and in y, as a distance from a slanting road
CORNER_STEP = 1.0                             # a cut point is kept off the tile corners by one step more
TOTAL_TOLERANCE = 0.005                       # street length of the whole disc
NAME_TOLERANCE, NAME_METRES = 0.01, 10.0      # street length per name: the larger of the two
SHORT = 5.0                                   # metres: a shorter bit of a road at a tile edge may be lost in the rounding

Box = Tuple[int, int, int, int]
Point = Tuple[float, float]


@dataclass(frozen=True)
class Fault:
    kind: str
    text: str


class Report:
    def __init__(self):
        self.faults: List[Fault] = []
        self.facts: List[str] = []

    def fault(self, kind: str, text: str) -> None:
        self.faults.append(Fault(kind, text))

    def fact(self, text: str) -> None:
        self.facts.append(text)

    def kinds(self) -> Counter:
        return Counter(f.kind for f in self.faults)

    def text(self, most: int = 10) -> str:
        out = list(self.facts)
        for kind, count in self.kinds().items():
            found = [f.text for f in self.faults if f.kind == kind]
            out.append(f"FAULT {kind}: {count}")
            out += [f"  {t}" for t in found[:most]] + ([f"  ... and {count - most} more"] if count > most else [])
        return "\n".join(out + [f"SUMMARY {'FAIL' if self.faults else 'PASS'} {len(self.faults)} faults"])


# ------------------------------------------------------------------ names and lengths
STRAIGHT = {"\u2018": "'", "\u2019": "'", "\u201b": "'", "\u2032": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2010": "-",
            "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-"}


def spelling(name: str) -> str:
    """An OpenStreetMap name as the disc has it: lower case Latin-1, plain quotes and dashes, other letters without accents
    or as '?'."""
    def letter(ch: str) -> str:
        ch = STRAIGHT.get(ch, ch)
        if ch < "\u0100":
            return ch
        plain = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        return "".join(c if c < "\u0100" else "?" for c in plain)
    return "".join(map(letter, name.lower())).lower()


def fold(name: str) -> str:
    """For comparing a tile's name with a search list, and for the order of a list: without accents. A letter that is more
    than one Latin-1 letter without its accent, such as a fraction, stays."""
    def letter(ch: str) -> str:
        base = [c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)]
        return base[0] if len(base) == 1 and base[0] < "\u0100" else ch
    return "".join(map(letter, name.lower()))


def metres(points: Sequence[Point]) -> float:
    """Length of a polyline in CARIN units."""
    return sum(hypot((bx - ax) * cos(radians((ay + by) / 2 / K)), by - ay) for (ax, ay), (bx, by) in zip(points, points[1:])
               ) / K * 111_320.0


def clip(a: Point, b: Point, box: Box) -> Optional[Tuple[Point, Point]]:
    """The part of the line a -> b inside `box`, halving the parameter range by each side."""
    t0, t1 = 0.0, 1.0
    for k in (0, 1):
        d = b[k] - a[k]
        if d == 0:
            if not box[k] <= a[k] < box[k + 2]:
                return None
            continue
        lo, hi = sorted(((box[k] - a[k]) / d, (box[k + 2] - a[k]) / d))
        t0, t1 = max(t0, lo), min(t1, hi)
    if t0 >= t1:
        return None
    return tuple((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])) for t in (t0, t1))


def steps_to_line(p: Point, a: Point, b: Point) -> float:
    """Distance of a point from a line a -> b in grid steps."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = min(1.0, max(0.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n)) if n else 0.0
    return hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy) / STEP


# ------------------------------------------------------------------ the input
class Way(NamedTuple):
    name: Optional[str]
    points: Tuple[Tuple[int, int], ...]       # CARIN units


CLASSES = {c + link for c in ("motorway", "trunk", "primary", "secondary", "tertiary") for link in ("", "_link")} | {
    "unclassified", "residential", "living_street", "road", "service"}


def for_cars(tags: dict) -> bool:
    """The roads that belong on the disc: the filter of carin/osm/graph.py, and no service roads without a name."""
    kind, service = tags.get("highway"), tags.get("service")
    vehicles = next((tags[k] for k in ("motorcar", "motor_vehicle", "vehicle") if tags.get(k)), None)
    if kind not in CLASSES or tags.get("area") == "yes" or vehicles in ("no", "private"):
        return False
    if kind == "service" and (service in ("driveway", "parking_aisle", "drive-through", "emergency_access") or not tags.get("name")):
        return False
    return tags.get("access") not in ("no", "private") or vehicles in ("yes", "designated", "permissive", "destination")


def read_osm(path: Path) -> List[Way]:
    """The ways of an Overpass answer."""
    elements = json.loads(path.read_text(encoding="utf-8"))["elements"]
    at = {e["id"]: to_carin(e["lon"], e["lat"]) for e in elements if e["type"] == "node"}
    return [Way(spelling(e["tags"].get("name", "")) or None, tuple(at[n] for n in e["nodes"]))
            for e in elements if e["type"] == "way" and for_cars(e.get("tags", {}))]


def read_graph(path: Path) -> List[Way]:
    """`{"nodes": [{id, lon, lat}], "segments": [{from, to, shape: [[lon, lat]], highway, name}]}`, filtered already."""
    graph = json.loads(path.read_text(encoding="utf-8"))
    at = {n["id"]: (n["lon"], n["lat"]) for n in graph["nodes"]}
    return [Way(spelling(s.get("name") or "") or None, tuple(to_carin(*p) for p in (at[s["from"]], *s["shape"], at[s["to"]])))
            for s in graph["segments"] if s["highway"] != "service" or s.get("name")]


# ------------------------------------------------------------------ the image
class Segment(NamedTuple):
    name: Optional[str]
    place: Optional[str]
    points: Tuple[Tuple[int, int], ...]       # CARIN units
    metres: int                               # as stored


class StreetTile:
    """A parsed 0x00 block with what the checks look up in it."""

    def __init__(self, tile: Tile00):
        self.tile = tile
        f = tile.frame
        self.box = (f.x0, f.y0, f.x0 + f.width, f.y0 + f.height)
        segs, _, edge = tile.offsets()
        self.segment_at = {segs[id(s)]: i for i, s in enumerate(tile.segs)}
        self.edge_offset = {id(n): edge[id(n)] for n in tile.nodes6}
        self.edge_at = {edge[id(n)]: n for n in tile.nodes6}
        self.segments = [self._segment(s) for s in tile.segs]

    def at(self, node) -> Tuple[int, int]:
        return self.box[0] + node.u * STEP, self.box[1] + node.v * STEP

    def _text(self, field) -> Optional[str]:
        return self.tile.text(field[1]) if isinstance(field, tuple) else None

    def _segment(self, s) -> Segment:
        streets, places = self.tile.passive[2], self.tile.passive[1]
        record = streets[s.name] if s.name < len(streets) else None
        place = places[record[2][2]] if record and record[2] and record[2][2] < len(places) else None
        shape = (struct.unpack_from(">HH", e) for e in s.shape)
        points = (self.at(s.a), *((self.box[0] + u * STEP, self.box[1] + v * STEP) for u, v in shape), self.at(s.b))
        return Segment(self._text(record[0]) if record else None, self._text(place[0]) if place else None, points, s.u16(0x0C))


class Disc:
    """The checks of one image. The blocks are kept in memory, so this is for small images only."""

    def __init__(self, path: Path, report: Report):
        self.path, self.r = Path(path), report
        self.types: Dict[int, int] = {}       # BLOCK_ID -> type
        self.data: Dict[int, bytes] = {}      # BLOCK_ID -> decoded bytes
        self.stored: Dict[int, bytes] = {}
        self.named: Set[int] = set()          # BLOCK_IDs a pointer leads to
        self.tiles: Dict[int, StreetTile] = {}
        self.cd_id: Optional[int] = None

    def run(self) -> None:
        raw = self.path.read_bytes()
        self.r.fact(f"{self.path.name}: {len(raw)} bytes, sha256 {hashlib.sha256(raw).hexdigest()}")
        try:
            image = IsoImage(str(self.path))
        except BROKEN as e:
            return self.r.fault("iso", f"the image cannot be opened: {e}")
        try:
            self._step("iso", self._iso, raw)
            self._step("iso", self._files, image)
            if self._step("database", self._load, image):
                for check in (self._superblock, self._directory, self._block_map, self._tiles, self._twins, self._scale_layers,
                              self._alignment, self._search, self._reached):
                    self._step(check.__name__.strip("_").replace("_", " "), check)
        finally:
            image.close()

    def _step(self, kind: str, check, *args) -> bool:
        try:
            check(*args)
            return True
        except BROKEN as e:
            self.r.fault(kind, f"cannot be read further: {type(e).__name__}: {e}")
            return False

    def ref(self, where: str, block_id: int, *types: int) -> bool:
        """`block_id` is a block of the image with one of `types`."""
        found = self.types.get(block_id)
        if found in types:
            self.named.add(block_id)
            return True
        what = " or ".join(f"{t:#04x}" for t in types)
        self.r.fault("block id", f"{where} names {block_id:#x}, " + (
            f"a block of type {found:#04x}, not {what}" if found is not None else f"no block of the image (expected type {what})"))
        return False

    def of_type(self, block_type: int) -> List[int]:
        return [i for i, t in self.types.items() if t == block_type]

    # -------------------------------------------------------------- ISO 9660
    def _iso(self, raw: bytes) -> None:
        bad = lambda text: self.r.fault("iso", text)
        pvd = raw[16 * UNIT:17 * UNIT]

        def both(data: bytes, at: int, size: int, what: str) -> int:
            little, big = (int.from_bytes(data[at + k * size:at + (k + 1) * size], order) for k, order in enumerate(("little", "big")))
            if little != big:
                bad(f"{what}: {little} in little-endian, {big} in big-endian")
            return little

        volume_id, volume_set = (pvd[a:b].decode("latin-1").rstrip(" ") for a, b in ((40, 72), (190, 318)))
        if not volume_id.startswith("NAV_DB"):
            bad(f"volume id {volume_id!r} does not begin with NAV_DB")
        if volume_set != "CARIN":
            bad(f"volume set id is {volume_set!r}, not 'CARIN': the V32 software refuses the disc")
        if both(pvd, 128, 2, "sector size") != UNIT:
            bad("the sector size is not 2048")
        size = both(pvd, 80, 4, "volume size")
        if len(raw) < size * UNIT:
            bad(f"the image has {len(raw)} bytes, its volume size says {size} sectors = {size * UNIT}")
        sector, last = 17, False
        while not last and sector < 32:
            last, sector = raw[sector * UNIT:sector * UNIT + 6] == b"\xffCD001", sector + 1
        if not last:
            bad("there is no volume descriptor set terminator")

        root = (both(pvd, 158, 4, "root directory"), both(pvd, 166, 4, "root directory size"))
        directories, used = [root], []
        for lba, length in directories:                       # grows while it is read
            if not length or length % UNIT or (lba * UNIT + length) > len(raw):
                bad(f"the directory at sector {lba} has {length} bytes, or lies outside the image")
                continue
            used.append((lba, length, "a directory"))
            entries = list(self._entries(raw[lba * UNIT:lba * UNIT + length]))
            if [e[33:33 + e[32]] for e in entries[:2]] != [b"\0", b"\1"] or both(entries[0], 2, 4, "entry .") != lba or \
                    both(entries[0], 10, 4, "size of entry .") != length:
                bad(f"the directory at sector {lba} does not begin with the entries of itself and its parent")
            for e in entries[2:]:
                name = e[33:33 + e[32]].decode("latin-1")
                extent = both(e, 2, 4, name), both(e, 10, 4, f"size of {name}")
                if e[25] & 2:
                    directories.append(extent)
                else:
                    used.append((*extent, name))
        used.sort()
        for (lba, length, name), following in zip(used, used[1:] + [(size, 0, "the end of the volume")]):
            if lba + -(-length // UNIT) > following[0]:
                bad(f"{name} at sector {lba} with {length} bytes runs into {following[2]}")

        length = both(pvd, 132, 4, "path table size")
        tables = [self._path_table(raw[struct.unpack_from(o + "I", pvd, at)[0] * UNIT:][:length], o) for o, at in (("<", 140), (">", 148))]
        if tables[0] != tables[1] or sorted(tables[0] or ()) != sorted(d[0] for d in directories):
            bad(f"the path tables (size {length}) do not list the directories of the image")
        self.r.fact(f"iso: volume id {volume_id}, volume set {volume_set or 'blank'}, {size} sectors, {len(directories)} directory")

    @staticmethod
    def _entries(directory: bytes) -> Iterator[bytes]:
        at = 0
        while at < len(directory):
            if directory[at]:
                yield directory[at:at + directory[at]]
                at += directory[at]
            else:
                at = (at // UNIT + 1) * UNIT

    @staticmethod
    def _path_table(table: bytes, order: str) -> Optional[List[int]]:
        """Sectors of the directories, None when the table does not end with an entry."""
        out, at = [], 0
        while at + 8 <= len(table):
            out.append(struct.unpack_from(order + "I", table, at + 2)[0])
            at += 8 + table[at] + table[at] % 2
        return out if at == len(table) else None

    def _files(self, image: IsoImage) -> None:
        files = {p.upper().strip("/"): f for p, f in image.files.items()}
        read = lambda name: image.read(files[name], 0, files[name].size) if name in files else b""
        self.cd_id = cd_id_of(read("BIBLIOGR"))
        if self.cd_id is None:
            self.r.fault("files", "/BIBLIOGR is missing or does not begin with a CD-ID")
        notice = read("COPYRIGH").decode("latin-1")
        for part in ("OpenStreetMap contributors", "ODbL", "openstreetmap.org/copyright"):
            if part not in notice:
                self.r.fault("files", f"/COPYRIGH does not have {part!r}: {notice.strip()[:120]!r}")
        self.r.fact(f"files: {', '.join(sorted(files))}; CD-ID {self.cd_id}")

    # -------------------------------------------------------------- database
    def _load(self, image: IsoImage) -> None:
        vol = CarinVolume(image)
        self.table = vol.layout
        end = 0
        for head in vol.walk():
            if head.sector != end:
                self.r.fault("database", f"sectors {end} to {head.sector - 1} belong to no block")
            block = vol.block(head.sector)
            block_id = head.sector << 8 | head.length
            end = head.sector + head.length
            self.types[block_id], self.stored[block_id], self.data[block_id] = block.type, block.raw, block.payload
        if end * vol.sector_size != vol.parts[0].size:
            self.r.fault("database", f"the blocks end at sector {end}, /carindb has {vol.parts[0].size} bytes")
        if vol.sector_size != UNIT:
            self.r.fault("database", f"the blocks count {vol.sector_size}-byte units, not {UNIT}")
        kinds = Counter(self.types.values())
        self.r.fact(f"database: {end} sectors, blocks " + ", ".join(f"{n} x {t:#04x}" for t, n in sorted(kinds.items())))

    def _superblock(self) -> None:
        sb = self.data[next(iter(self.types))]
        u16, u32 = (lambda at: struct.unpack_from(">H", sb, at)[0]), (lambda at: struct.unpack_from(">I", sb, at)[0])
        if struct.unpack_from(">H", sb, 4)[0] != 0x12:
            self.r.fault("superblock", "the first block is not of type 0x12")
        for what, at, want in (("unit", 0x2C, UNIT), ("DB-REL", 0x1A, DB_REL), ("sub-revision", 0x22, SUBREL)):
            if u16(at) != want:
                self.r.fault("superblock", f"{what} at {at:#x} is {u16(at)}, not {want}")
        for at, block_type in ((0x0C, LETTERS), (0x44, LETTERS), (0x14, 0x13), (0x60, 0x07)):
            self.ref(f"superblock +{at:#x}", u32(at), block_type)

    def _directory(self) -> None:
        """0x07 -> 0x08 -> 0x09 -> tiles."""
        self.layers: Dict[int, int] = {}                      # 0x08 BLOCK_ID -> type of its tiles
        d = self.data[self.of_type(0x07)[0]]
        if struct.unpack_from(">I", d, 0x168)[0]:
            self.r.fault("layers", f"0x07 +0x168 names {struct.unpack_from('>I', d, 0x168)[0]:#x}, a block these discs do not have")
        at, count = struct.unpack_from(">HH", d, 0x0C)
        for i in range(count):
            self.ref(f"0x07 TMC table {i}", struct.unpack_from(">I", d, at + 20 * i)[0], 0x18)
        for layer in parse_layer_directory(d):
            if layer.grid and self.ref(f"0x07 layer {layer.index}", layer.grid, 0x08):
                self._layer(layer.index, layer.grid, layer.root)
        if STREETS not in self.layers.values():
            self.r.fault("layers", "0x07 has no layer of street tiles")

    def _layer(self, index: int, grid: int, root: Box) -> None:
        bad = lambda text: self.r.fault("layers", f"layer {index}: {text}")
        side, cells = parse_grid_block(self.data[grid])
        width, height = root[2] - root[0], root[3] - root[1]
        if width <= 0 or width != height or side <= 0 or width % side or len(cells) != (width // side) ** 2:
            return bad(f"root {root} and {len(cells)} cells of {side} units do not fit together")
        n, found = width // side, {}
        for k, cell in enumerate(cells):
            if not cell or not self.ref(f"0x08 cell {k}", cell, 0x09):
                continue
            node = parse_cell(self.data[cell])
            q = side // node.item_side if node.item_side > 0 else 0
            if q * node.item_side != side or len(node.pointers) != q * q:
                bad(f"cell {cell:#x}: {len(node.pointers)} items of {node.item_side} units in a cell of {side}")
                continue
            x0, y0 = root[0] + k // n * side, root[1] + k % n * side
            items = defaultdict(list)
            for j, pointer in enumerate(node.pointers):
                i, rest = divmod(pointer - node.s1, 4)
                if pointer and (rest or not 0 <= i < len(node.tiles)):
                    bad(f"cell {cell:#x}: item {j} points at {pointer:#x}, not at a tile")
                elif pointer:
                    items[i].append((x0 + j // q * node.item_side, y0 + j % q * node.item_side))
            for i, tile in enumerate(node.tiles):
                if self.ref(f"0x09 {cell:#x} tile {i}", tile, STREETS, SCALE):
                    found.setdefault(tile, []).extend((x, y, node.item_side) for x, y in items[i])
        kinds = {self.types[t] for t in found}
        if len(kinds) != 1:
            return bad(f"tiles of types {sorted(kinds)}")
        self.layers[grid] = kinds.pop()
        for tile, items in found.items():
            box = struct.unpack_from(">4i", self.data[tile], BOX_AT[self.types[tile]])
            area = sum(s * s for _, _, s in items)
            if area != (box[2] - box[0]) * (box[3] - box[1]) or any(
                    not (box[0] <= x and x + s <= box[2] and box[1] <= y and y + s <= box[3]) for x, y, s in items):
                bad(f"the items of tile {tile:#x} do not cover its box {box}")

    def _block_map(self) -> None:
        sb = self.data[next(iter(self.types))]
        at, count = struct.unpack_from(">HH", sb, 0x4C)
        mapped = {}
        for i in range(count):
            block_type, _, grid, first, last = struct.unpack_from(">HHIII", sb, at + 16 * i)
            mapped[block_type] = first, last
            name = f"BLOCK_MAP entry of type {block_type:#04x}"
            if grid and self.ref(f"{name}, grid", grid, 0x08) and self.layers.get(grid) != block_type:
                self.r.fault("block map", f"{name}: the grid {grid:#x} leads to other tiles")
            if not grid and block_type in self.layers.values():
                self.r.fault("block map", f"{name} has no grid, but there is a layer of these tiles")
            for block_id in {first, last} - {0}:
                self.ref(name, block_id, block_type)
        for block_type in sorted(set(self.types.values()) - {0x08, 0x09}):
            ids = self.of_type(block_type)
            if mapped.get(block_type) != (min(ids), max(ids)):
                has = "is missing" if block_type not in mapped else "has first {:#x}, last {:#x}".format(*mapped[block_type])
                self.r.fault("block map", f"the entry of type {block_type:#04x} {has}; the blocks are {min(ids):#x} to {max(ids):#x}")

    def _alignment(self) -> None:
        for block_id, block_type in self.types.items():
            for i in range(SECTIONS.get(block_type, 0)):
                at = struct.unpack_from(">H", self.data[block_id], 8 + 4 * i)[0]
                if at % 4:
                    self.r.fault("alignment", f"block {block_id:#x} of type {block_type:#04x}: section {i} starts at {at}, "
                                              "not at a multiple of 4")

    def _reached(self) -> None:
        for block_id, block_type in self.types.items():
            if block_id not in self.named and block_type not in START_UP:
                self.r.fault("unreachable", f"no pointer leads to block {block_id:#x} of type {block_type:#04x}")

    # -------------------------------------------------------------- street tiles
    def _tiles(self) -> None:
        for block_id in self.of_type(STREETS):
            try:
                self.tiles[block_id] = StreetTile(Tile00.parse(self.data[block_id], self.table, UNIT))
            except BROKEN as e:
                self.r.fault("tile", f"tile {block_id:#x} cannot be read: {type(e).__name__}: {e}")
        for block_id, t in self.tiles.items():
            self._tile(block_id, t)
        segments = [s for t in self.tiles.values() for s in t.segments]
        self.r.fact(f"street tiles: {len(self.tiles)}, {len(segments)} segments, {len({s.name for s in segments} - {None})} names, "
                    f"{sum(len(t.tile.nodes6) for t in self.tiles.values())} edge nodes, "
                    f"{sum(s.metres for s in segments) / 1000:.1f} km as stored, "
                    f"largest {max((t.tile.used() for t in self.tiles.values()), default=0)} bytes")

    def _tile(self, block_id: int, t: StreetTile) -> None:
        bad = lambda kind, text: self.r.fault(kind, f"tile {block_id:#x}: {text}")
        tile, w, h = t.tile, (t.box[2] - t.box[0]) // STEP, (t.box[3] - t.box[1]) // STEP
        for text in tile.check():
            bad("tile rules", text)
        if tile.used() > 0x10000:
            bad("tile size", f"{tile.used()} bytes; offsets in a tile are u16")
        for at, block_type in ((0x54, 0x04), (0x58, 0x03)):
            other = struct.unpack_from(">I", self.data[block_id], at)[0]
            if other:
                self.ref(f"tile {block_id:#x} +{at:#x}", other, block_type)

        names = [t._text(r[0]) for r in tile.passive[2] if r[0]]
        if any(not a.encode("latin-1") < b.encode("latin-1") for a, b in zip(names, names[1:])):
            wrong = next((a, b) for a, b in zip(names, names[1:]) if not a.encode("latin-1") < b.encode("latin-1"))
            bad("names", f"section 2 is not sorted: {wrong[0]!r} stands before {wrong[1]!r}")
        for record in tile.passive[2]:
            label = record[3] and record[3][2] < len(tile.passive[14]) and tile.passive[14][record[3][2]][0]
            if record[0] and (not label or t._text(label) != t._text(record[0])):
                bad("names", f"the record of {t._text(record[0])!r} does not lead to its label in section 14")
        *_, before, closing = [[0] * 5] * 2 + tile.passive[2]
        if any(closing[:2]) or not closing[3] or not before[3] or closing[3][2] != before[3][2] + bool(before[0]) or any(
                s.name == len(tile.passive[2]) - 1 for s in tile.segs):
            bad("names", "section 2 does not end with a closing record: no text, no segment, and the end of the names in section 14")

        runs, last = Counter(), None
        for i, (s, raw) in enumerate(zip(t.segments, tile.segs)):
            if not s.place:
                bad("place", f"segment {i} ({s.name or 'unnamed'}) has no place")
            if abs(s.metres - metres(s.points)) > 2 + 0.01 * s.metres:
                bad("segment length", f"segment {i} ({s.name or 'unnamed'}) says {s.metres} m, its points make {metres(s.points):.0f} m")
            if any(not (0 <= u <= w and 0 <= v <= h) for u, v in [raw.a.xy, raw.b.xy] + [struct.unpack_from(">HH", e) for e in raw.shape]):
                bad("geometry", f"segment {i} ({s.name or 'unnamed'}) leaves the tile")
            key = (raw.raw[0x10] & 15, s.name) if s.name else None
            runs[key] += key != last
            last = key
        for key, count in runs.items():
            if key and count > 1:
                bad("runs", f"street {key[1]!r} of class {key[0]} is in {count} runs of section 4, not one")
        for node in tile.nodes5 + tile.nodes6:
            for bearing, n in Counter(m[0] for m in tile.members(node)).items():
                if n > 1:
                    bad("bearings", f"{n} segments leave the node at {node.xy} with the same bearing byte {bearing}")

    def _twins(self) -> None:
        """Edge nodes: the BLOCK_ID, the offset and the place of the twin, both ways; turn targets and neighbour lists."""
        for block_id, t in self.tiles.items():
            neighbours = [struct.unpack_from(">I", r)[0] for r in t.tile.raw_sections[9]]
            for other in neighbours + [struct.unpack_from(">I", r)[0] for r in t.tile.raw_sections[8]]:
                self.ref(f"tile {block_id:#x} section 9", other, STREETS)
            for other in {x[0] for s in t.tile.segs for x in s.turns + s.tolls}:
                self.ref(f"tile {block_id:#x} section 10 or 13", other, STREETS)
            for node in t.tile.nodes6:
                other, offset = node.ext[:2]
                where = f"tile {block_id:#x}, edge node at {node.xy}"
                if not self.ref(where, other, STREETS) or other not in self.tiles:
                    continue
                bad = lambda text: self.r.fault("twins", f"{where}: {text}")
                if other not in neighbours:
                    bad(f"its neighbour {other:#x} is not in section 9")
                there, (x, y) = self.tiles[other], t.at(node)
                twin = there.edge_at.get(offset)
                if twin is None:
                    bad(f"offset {offset} in tile {other:#x} is no edge node")
                elif twin.ext[:2] != (block_id, t.edge_offset[id(node)]):
                    bad(f"its twin in tile {other:#x} at offset {offset} points at another node")
                elif there.at(twin) != (x, y):
                    bad(f"its twin in tile {other:#x} is at another position")
                elif not (x in (t.box[0], t.box[2]) or y in (t.box[1], t.box[3])):
                    bad("it does not lie on an edge of the tile")
            for node in t.tile.nodes5:
                x, y = t.at(node)
                beyond = [(x - (x == t.box[0]), y)] if x in (t.box[0], t.box[2]) else []
                beyond += [(x, y - (y == t.box[1]))] if y in (t.box[1], t.box[3]) else []
                for other in (i for p in beyond for i, o in self.tiles.items()
                              if i != block_id and o.box[0] <= p[0] < o.box[2] and o.box[1] <= p[1] < o.box[3]):
                    self.r.fault("twins", f"tile {block_id:#x}: the node at {node.xy} lies on the edge to tile {other:#x} without a twin")

    # -------------------------------------------------------------- main roads
    def _scale_layers(self) -> None:
        count = 0
        for block_id in self.of_type(SCALE):
            d = self.data[block_id]
            bad = lambda text: self.r.fault("scale layer", f"block {block_id:#x}: {text}")
            (lines, n), (points, n_points) = struct.unpack_from(">HH", d, 16), struct.unpack_from(">HH", d, 20)
            box = struct.unpack_from(">4i", d, BOX_AT[SCALE])
            limits = (box[2] - box[0]) // STEP, (box[3] - box[1]) // STEP
            starts = [struct.unpack_from(">H", d, lines + 16 * i + 2)[0] for i in range(n + 1)]
            if n and (starts[0] != points or starts[-1] != points + 4 * n_points or
                      any(b - a < 8 or (b - a) % 4 for a, b in zip(starts, starts[1:]))):
                bad(f"the {n} lines do not share out the {n_points} vertices")
            outside = sum(not (u <= limits[0] and v <= limits[1])
                          for u, v in struct.iter_unpack(">HH", d[points:points + 4 * n_points]))
            if outside:
                bad(f"{outside} vertices lie outside the box")
            count += n
        self.r.fact(f"main roads: {len(self.of_type(SCALE))} blocks 0x16, {count} lines")

    # -------------------------------------------------------------- search
    def _string(self, block_id: int, at: int) -> str:
        d = self.data[block_id]
        return d[at:d.index(b"\0", at)].decode("latin-1") if at else ""

    def _inside(self, where: str, block_id: int, section: int, size: int, at: int, count: int) -> bool:
        """Records `at` .. of `count` lie in `section` of the block, on record boundaries."""
        start, n = struct.unpack_from(">HH", self.data[block_id], 8 + 4 * section)
        i, rest = divmod(at - start, size)
        if rest or i < 0 or not count or i + count > n:
            self.r.fault("search pointers", f"{where} names {count} records at {at:#x} of block {block_id:#x}, "
                                            f"whose section {section} has {n} of {size} bytes at {start:#x}")
            return False
        return True

    def _records(self, where: str, trie: int, root: Tuple[int, int, int], prefix: str = "", depth: int = 0) -> Iterator[Tuple[int, int, str]]:
        """(block, offset of the section 0 record, name) of every name below a slice of a letter trie, in order."""
        target_type = {LETTERS: COUNTRIES, PLACE_TRIE: PLACES, STREET_TRIE: STREET_LIST}[trie]
        block_id, at, count = root
        if depth > 64:
            raise ValueError(f"{where}: the letter trie goes in circles")
        if not self.ref(where, block_id, trie) or not self._inside(where, block_id, 0, 12, at, count):
            return
        for i in range(count):
            target, letter, leaf, offset, n, _ = struct.unpack_from(">IBBHHH", self.data[block_id], at + 12 * i)
            end = letter in (0, 0x40)                         # 0x40 on the BMW discs, 0 on the others
            path = prefix + ("" if end else chr(letter))
            here = f"{trie:#04x} block {block_id:#x} entry {at + 12 * i:#x} ({path!r})"
            if not leaf:
                yield from self._records(here, trie, (target, offset, n), path, depth + 1)
            elif self.ref(here, target, target_type) and self._inside(here, target, 0, 8, offset, n):
                for k in range(n):
                    name = self._string(target, struct.unpack_from(">H", self.data[target], offset + 8 * k)[0])
                    if not fold(name).startswith(fold(path)) or end and fold(name) != fold(path):
                        self.r.fault("search names", f"{here} leads to {name!r}")
                    yield target, offset + 8 * k, name

    def _search(self) -> None:
        found = {t for t in (PLACE_TRIE, PLACES, STREET_TRIE, STREET_LIST) if self.of_type(t)}
        if not found:
            return self.r.fact("search: none of the blocks 0x0C to 0x0F, so no destination entry")
        sb = self.data[next(iter(self.types))]
        streets = defaultdict(set)                            # (place, street) -> {(tile, segment index)}
        for block_id, t in self.tiles.items():
            for i, s in enumerate(t.segments):
                if s.name:
                    streets[fold(s.place or ""), fold(s.name)].add((block_id, i))

        reached: Set[Tuple[int, int]] = set()
        countries = list(self._records("superblock +0xc", LETTERS, struct.unpack_from(">IHH", sb, 0x0C)))
        for _ in self._records("superblock +0x44", LETTERS, struct.unpack_from(">IHH", sb, 0x44)):
            pass                                              # the second pointer to the letters has to lead somewhere, too
        roots = {}
        for block_id, at, name in countries:
            record = struct.unpack_from(">H", self.data[block_id], at + 6)[0]
            if self._inside(f"country {name!r}", block_id, 1, 56, record, 1):
                roots.setdefault(struct.unpack_from(">IHH", self.data[block_id], record), name)
        lists = 0
        for root, country in roots.items():
            for block_id, at, place in list(self._records(f"country {country!r}", PLACE_TRIE, root)):
                reached.add((block_id, at))
                record = struct.unpack_from(">H", self.data[block_id], at + 6)[0]
                if self._inside(f"place {place!r}", block_id, 1, 24, record, 1):
                    lists += 1
                    self._place(place, struct.unpack_from(">IHHHHIHH", self.data[block_id], record), streets, reached)
        for block_type in (PLACES, STREET_LIST):
            for block_id in self.of_type(block_type):
                start, n = struct.unpack_from(">HH", self.data[block_id], 8)
                lost = sum((block_id, start + 8 * i) not in reached for i in range(n))
                if lost:
                    self.r.fault("unreachable", f"{lost} of {n} names in block {block_id:#x} of type {block_type:#04x} are in no letter trie")
                after, before = struct.unpack_from(">II", self.data[block_id], 0x28)
                for other in {after, before} - {0}:
                    self.ref(f"{block_type:#04x} block {block_id:#x} chain", other, block_type)
        self.r.fact(f"search: countries {', '.join(c[2] for c in countries)}; {lists} place lists over {len(streets)} streets")

    def _place(self, place: str, record: Sequence[int], streets: Dict[tuple, Set[tuple]], reached: Set[tuple]) -> None:
        """One 0x0C record: the city centre, and its list of streets with all links."""
        everything = place.strip() == "*"                     # the list of the whole country: "street, place"
        *root, poi, pois, centre, offset, _ = record
        if centre and self.ref(f"place {place!r}, centre", centre, STREETS) and offset and centre in self.tiles and \
                offset not in self.tiles[centre].segment_at:
            self.r.fault("search links", f"place {place!r}: its centre {offset} in tile {centre:#x} is no segment")
        linked, listed, seen, previous = defaultdict(set), set(), set(), ""
        for block_id, at, name in self._records(f"place {place!r}", STREET_TRIE, tuple(root)):
            if (block_id, at) in seen:
                continue                                      # one group can hang on two letters, an accented and a plain one
            seen.add((block_id, at))
            if fold(name) < previous:
                self.r.fault("search names", f"list of {place!r}: {name!r} stands behind {previous!r}")
            previous = fold(name)
            street, _, town = name.rpartition(", ") if everything else (name, "", place)
            key = fold(town), fold(street)
            listed.add(fold(name))
            pointer = struct.unpack_from(">H", self.data[block_id], at + 6)[0]
            where = f"street {name!r} in the list of {place!r}"
            if not self._inside(where, block_id, 1, 6, pointer, 1):
                continue
            first, count = struct.unpack_from(">HB", self.data[block_id], pointer)
            if not self._inside(where, block_id, 2, 24, first, count):
                continue
            for k in range(count):
                x, y, *_, tile_id, offset, n = struct.unpack_from(">iiHHHHIHH", self.data[block_id], first + 24 * k)
                if not self.ref(where, tile_id, STREETS) or tile_id not in self.tiles:
                    continue
                t = self.tiles[tile_id]
                i = t.segment_at.get(offset)
                if i is None or not n or i + n > len(t.segments):
                    self.r.fault("search links", f"{where}: {n} segments at {offset} of tile {tile_id:#x} do not exist")
                    continue
                strange = next((s.name for s in t.segments[i:i + n] if fold(s.name or "") != key[1]), "")
                if strange != "":
                    self.r.fault("search links", f"{where}: link {k} leads to {strange or 'an unnamed road'!r} in tile {tile_id:#x}")
                    continue
                if (x, y) != ((t.box[0] + t.box[2]) // 2, (t.box[1] + t.box[3]) // 2):
                    self.r.fault("search links", f"{where}: link {k} has a position that is not the centre of tile {tile_id:#x}")
                linked[key] |= {(tile_id, j) for j in range(i, i + n)}
        for (town, street), segments in sorted(streets.items()):
            if not everything and town != fold(place):
                continue
            label = f"{street}, {town}" if everything else street
            missing = segments - linked[town, street]
            if label not in listed:
                self.r.fault("search records", f"list of {place!r}: street {label!r} has no record")
            elif missing:
                self.r.fault("unlinked pieces", f"list of {place!r}: {len(missing)} of {len(segments)} segments of {label!r} have no link")
        reached |= seen
        self.r.fact(f"search: list of {place!r}: {len(seen)} street records")


def cd_id_of(bibliography: bytes) -> Optional[int]:
    match = re.match(rb"CD-ID\s+(\d{1,5})\b", bibliography)
    return int(match[1]) if match else None


# ------------------------------------------------------------------ against the input
class Roads:
    """The roads of the input against the segments of the disc.

    Of a road only what lies inside the street tiles counts; the rest is a fault unless `partial`. Then:
      names      the two sets of names are equal
      length     all roads together agree within TOTAL_TOLERANCE, each name within NAME_TOLERANCE or NAME_METRES
      geometry   every input point inside has a vertex of a segment with its name within MAX_STEPS in x and y, and every vertex is
                 at most MAX_OFF away from a line of a road with its name, on a tile edge CORNER_STEP more
    """

    def __init__(self, ways: List[Way], tiles: Dict[int, StreetTile], report: Report, partial: bool = False):
        self.ways, self.tiles, self.r, self.partial = ways, tiles, report, partial

    def run(self) -> None:
        legs = defaultdict(list)                              # (tile, name) -> lines that come near the tile
        want, outside = defaultdict(float), 0.0
        for way in self.ways:
            for a, b in zip(way.points, way.points[1:]):
                inside = 0.0
                for block_id, t in self.tiles.items():
                    x0, y0, x1, y1 = t.box
                    margin = 4 * STEP
                    if max(a[0], b[0]) < x0 - margin or min(a[0], b[0]) > x1 + margin or \
                            max(a[1], b[1]) < y0 - margin or min(a[1], b[1]) > y1 + margin:
                        continue
                    legs[block_id, way.name].append((a, b))
                    part = clip(a, b, t.box)
                    inside += metres(part) if part else 0.0
                want[way.name] += inside
                outside += max(0.0, metres((a, b)) - inside)
        have = defaultdict(float)
        for t in self.tiles.values():
            for s in t.segments:
                have[s.name] += metres(s.points)
        self.r.fact(f"input: {sum(want.values()) / 1000:.2f} km inside the street tiles, {outside / 1000:.2f} km outside; "
                    f"disc {sum(have.values()) / 1000:.2f} km")
        if outside > SHORT and not self.partial:
            self.r.fault("coverage", f"{outside / 1000:.2f} km of road lie outside the street tiles")
        self._lengths(want, have)
        self._geometry(legs)

    def _lengths(self, want: Dict[Optional[str], float], have: Dict[Optional[str], float]) -> None:
        total, on_disc = sum(want.values()), sum(have.values())
        if abs(total - on_disc) > TOTAL_TOLERANCE * total:
            self.r.fault("length", f"{on_disc / 1000:.2f} km on the disc, {total / 1000:.2f} km in the input (tolerance {TOTAL_TOLERANCE:.1%})")
        worst = 0.0
        for name in sorted(set(want) | set(have), key=lambda n: n or ""):
            label = repr(name) if name else "unnamed roads"
            if name not in have:
                if want[name] > SHORT:
                    self.r.fault("name set", f"{label} ({want[name]:.0f} m) is not on the disc")
            elif name not in want or not want[name]:
                self.r.fault("name set", f"{label} ({have[name]:.0f} m) is on the disc, but not in the input")
            else:
                gap = abs(want[name] - have[name])
                worst = max(worst, gap)
                if gap > max(NAME_METRES, NAME_TOLERANCE * want[name]):
                    self.r.fault("length", f"{label}: {have[name]:.0f} m on the disc, {want[name]:.0f} m in the input")
        self.r.fact(f"names: {sum(1 for n in want if n and want[n])} in the input there, {len(set(have) - {None})} on the disc; "
                    f"largest difference in length of one name {worst:.1f} m")

    def _geometry(self, legs: Dict[tuple, list]) -> None:
        cell = 2 * STEP
        vertices = defaultdict(list)
        far = 0.0
        for block_id, t in self.tiles.items():
            for i, s in enumerate(t.segments):
                lines = legs.get((block_id, s.name), ())
                off = beyond = 0.0
                for p in s.points:
                    vertices[s.name, p[0] // cell, p[1] // cell].append(p)
                    steps = min((steps_to_line(p, a, b) for a, b in lines), default=float("inf"))
                    on_edge = p[0] in t.box[::2] or p[1] in t.box[1::2]
                    off, beyond = max(off, steps), max(beyond, steps - MAX_OFF - CORNER_STEP * on_edge)
                far = max(far, off)
                if beyond > 0:
                    self.r.fault("geometry", f"tile {block_id:#x}, segment {i} ({s.name or 'unnamed'}): a vertex is {off:.1f} grid steps "
                                             "away from every road of the input with that name")
        on_tile = lambda x, y: any(t.box[0] <= x < t.box[2] and t.box[1] <= y < t.box[3] for t in self.tiles.values())
        reach = MAX_STEPS * STEP                              # nearer to the end of the map a point can round to beyond it
        points = missing = 0
        for name, p in {(w.name, p) for w in self.ways for p in w.points}:
            if not all(on_tile(p[0] + dx, p[1] + dy) for dx in (-reach, reach) for dy in (-reach, reach)):
                continue
            points += 1
            near = (v for i in (-1, 0, 1) for j in (-1, 0, 1) for v in vertices.get((name, p[0] // cell + i, p[1] // cell + j), ()))
            if not any(max(abs(v[0] - p[0]), abs(v[1] - p[1])) <= reach for v in near):
                missing += 1
                lon, lat = to_wgs84(*p)
                self.r.fault("geometry", f"input point {lat:.5f},{lon:.5f} of {name or 'an unnamed road'!r} has no vertex within {MAX_STEPS} steps")
        self.r.fact(f"geometry: {points} input points, {missing} without a vertex; the vertex farthest from its road is {far:.2f} steps away")


# ------------------------------------------------------------------ against the donor
def compare_donor(disc: Disc, donor: Path, report: Report) -> None:
    """Blocks with the bytes of a donor block, and the CD-ID."""
    content = lambda raw: raw[8:].rstrip(b"\0")
    wanted = defaultdict(list)
    for block_id, raw in disc.stored.items():
        if content(raw):
            wanted[raw[8:32]].append(block_id)
    image = open_image(str(donor))
    try:
        equal = set()
        vol, count = CarinVolume(image), 0
        for head in vol.walk():
            count += 1
            start = vol.read_sectors(head.sector, 1)[8:32]
            if start in wanted:
                raw = vol.read_sectors(head.sector, head.length)
                equal |= {(i, head.sector) for i in wanted[start] if content(raw) == content(disc.stored[i])}
        path = next((p for p in image.files if p.upper() == "/BIBLIOGR"), None)
        theirs = cd_id_of(image.read(image.files[path], 0, 64)) if path else None
    finally:
        image.close()
    if not count:
        report.fault("donor", f"no blocks were found in {donor.name}")
    report.fact(f"donor: {count} blocks compared, CD-ID {theirs}, blocks with the bytes of a donor block: {len({i for i, _ in equal})}")
    for block_id, sector in sorted(equal):
        block_type = disc.types[block_id]
        text = f"block {block_id:#x} of type {block_type:#04x} has the bytes of the donor's block at sector {sector}"
        report.fact(f"  {text}") if block_type in START_UP else report.fault("donor", text)
    if theirs is not None and theirs == disc.cd_id:
        report.fault("donor", f"the CD-ID {theirs} is the donor's")


# ------------------------------------------------------------------ command line
def check_image(path: Path, ways: Optional[List[Way]] = None, partial: bool = False, donor: Optional[Path] = None) -> Report:
    report = Report()
    disc = Disc(path, report)
    disc.run()
    if ways is not None and disc.tiles:
        Roads(ways, disc.tiles, report, partial).run()
    if donor is not None:
        compare_donor(disc, donor, report)
    return report


def main(argv: Optional[Iterable[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("image", type=Path)
    source = p.add_mutually_exclusive_group()
    source.add_argument("--osm", type=Path, metavar="OSM.json", help="the Overpass JSON the disc was built from")
    source.add_argument("--graph", type=Path, metavar="GRAPH.json", help="the same as a list of nodes and segments")
    p.add_argument("--partial", action="store_true", help="the image holds only a part of the input")
    p.add_argument("--donor", type=Path, metavar="DONOR.img", help="the disc the constants came from")
    p.add_argument("--max", type=int, default=10, metavar="N", help="faults shown of each kind (default %(default)s)")
    a = p.parse_args(argv)
    try:
        ways = read_osm(a.osm) if a.osm else read_graph(a.graph) if a.graph else None
        report = check_image(a.image, ways, a.partial, a.donor)
    except (OSError, ValueError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    print(report.text(a.max))
    return 1 if report.faults else 0


if __name__ == "__main__":
    sys.exit(main())
