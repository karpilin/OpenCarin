#!/usr/bin/env python3
"""Edit the database with the project's code, give the edit to the emulated unit as a disc patch, compare the maps.

    python tools/unit_emulator/edit_roundtrip.py dataset/GBR_IR_13_14.img
    python tools/unit_emulator/edit_roundtrip.py dataset/GBR_IR_13_14.img --only place-name,new-street
    python tools/unit_emulator/edit_roundtrip.py dataset/GBR_IR_13_14.img --repack 1      # no unit: encoder check

The emulator is the package mk4emu: pip install -r tools/unit_emulator/requirements.txt, or put
"uv run --with-requirements tools/unit_emulator/requirements.txt" before the command.

Every scenario edits the tile under the car (St Mary Cray, 51.3905 N 0.1050 E) and most look for names that were found there
on CD 21462 (GBR_IR_13_14) and DVD 21729; on another disc the scenarios that do not fit are skipped:

  reencode      the 0x00 street tile, decoded and packed again without a change
  street-name   the 0x00 tiles around: a street gets another name of the same length
  new-street    the 0x00 tile: a street that does not exist joins the ends of two others (cf1.tile00)
  place-name    the 0x16 scale layer tiles around: a place gets another name of the same length
  one-tile      place-name in the tile under the car only: the unit must go on showing the old name (control of the check)
  shift         the 0x16 scale layer tile: the area of a place and its label move 801 m to the west or east
  bad-id, bad-count, bad-offset, bad-size   one field of a tile is damaged on purpose, see DAMAGE

Each runs from power-on to the map at 1 km (the start-up scale) and then at 100 m, and is compared with the same run without a patch.
An edit passes when the parser reads the intended block, the console and the disc reads equal those of the unpatched run and
the map changed where the edit predicts and nowhere else. A damaged block passes when the unit did what OUTCOMES says.
On the discs in KNOWN_MAPS both maps must also have the digests of the pictures that were looked at.
Pictures, patches and logs go to <work>/edit/<image>/<scenario>/, the summary to result.json next to them.
Exit codes: 0 every scenario that fits the disc passed; 1 one did not, none fits, or an error; 2 usage.
--strict is for commands whose exit code has to prove a statement: a scenario that is skipped, or that has no known picture,
fails too, and so does a block that --repack gives other bits, even when they decode to the same content.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import struct
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from carin.parser import cf1  # noqa: E402
from carin.parser.cf1.constants import T_REC_S1_141516  # noqa: E402
from carin.parser.cf1.decoder_14 import s3_record_size  # noqa: E402
from carin.parser.cf1.tile00 import Tile00  # noqa: E402
from carin.parser.geometry import road_segments, tile_frame  # noqa: E402
from carin.parser.iso import K, CarinBlock, CarinVolume, IsoImage, to_carin, to_wgs84  # noqa: E402
from carin.parser.spatial import SpatialIndex  # noqa: E402
from carin.parser.volume_edit import FitError, pack  # noqa: E402
from disc import FileMap, is_database  # noqa: E402
from image_patch import BlockEdit, disc_offset, patch_blocks, save_patch, touched_blocks  # noqa: E402
from run_disc import ACCEPTED, controls, verdict  # noqa: E402
from mk4emu.unit import EmulatorError, Frame, Unit  # noqa: E402
from unit_firmware import ISO, extract, work_dir  # noqa: E402
from unit_flash import POSITION, make_flash  # noqa: E402

STREETS, FINEST_AREAS = 0, 7             # records of the 0x07 layer directory: 0x00 tiles, 0x16 blocks
SCALE_TYPES = (0x14, 0x15, 0x16, 0x1C, 0x1D, 0x1E)
STREET, NEW_STREET = "hood avenue", "carin alley"
SECOND_STREET = "hayfield road"
# place: its new name; how far `shift` moves it to the east, in units of 64 CARIN units (1000 = 0.01152 degrees = 801 m here).
# The first place that lies in the tile under the car is used.
PLACES = {"derry downs": ("edited name", -1000), "petts wood": ("other name", 1000)}

# ---------------------------------------------------------------- reading a scale layer
class Area(NamedTuple):
    record: int                  # offset of the S1 record in the decoded block
    category: int
    name: str
    label: Tuple[float, float]   # lon, lat
    vertices: range              # offsets of the S3 records


def _string(data: bytes, at: int) -> str:
    return data[at:data.index(b"\0", at)].decode("latin-1") if at else ""


def areas(data: bytes, table: dict) -> List[Area]:
    """The areas (section 1) of a decoded scale layer block."""
    (s0, n0), (s1, n1), _, (s3, n3) = (struct.unpack_from(">HH", data, 8 + 4 * i) for i in range(4))
    rec, vertex = table[T_REC_S1_141516], s3_record_size(data, table)
    starts = [struct.unpack_from(">BBH", data, s0 + 4 * i) for i in range(n0 + 1)] if n0 else []
    out = []
    for k in range(n1):
        at = s1 + rec * k
        name, first = struct.unpack_from(">HH", data, at)
        end = struct.unpack_from(">H", data, at + rec + 2)[0]
        category = [c for c, _, p in starts if p <= at][-1]
        label = to_wgs84(*struct.unpack_from(">ii", data, at + 8))
        out.append(Area(at, category, _string(data, name), label, range(first, end, vertex)))
    return out


def vertex_range(data: bytes, area: Area) -> List[int]:
    """[lowest x, lowest y, highest x, highest y] of an area in tile units."""
    points = [struct.unpack_from(">HH", data, at) for at in area.vertices]
    return [min(p[0] for p in points), min(p[1] for p in points), max(p[0] for p in points), max(p[1] for p in points)]


def _index(vol: CarinVolume) -> SpatialIndex:
    try:
        return SpatialIndex(vol)
    except ValueError as e:                  # another DB-REL, or no layer directory
        raise NotHere(str(e)) from e


def tile_under(vol: CarinVolume, layer: int, position: Tuple[float, float]) -> CarinBlock:
    bid = _index(vol).tile_at_xy(layer, *to_carin(position[1], position[0]))
    if bid is None:
        raise NotHere("the disc has no data at %g,%g" % position)
    return vol.block(bid >> 8)


# ---------------------------------------------------------------- the edits
class NotHere(ValueError):
    """The scenario does not fit this disc."""


class Prediction(NamedTuple):
    """Where the map changes, in pixels of the picture."""
    view: str
    box: List[int]                           # x0, y0, x1, y1: no pixel outside may change
    least: int                               # number of pixels that must change
    line: Optional[List[List[int]]] = None   # two points: the pixels between them must change


class Change(NamedTuple):
    blocks: List[Tuple[CarinBlock, bytes]]   # blocks as they were, and their new bytes on the disc
    read: Callable[[bytes, dict], object]    # what to look at in a decoded block
    wanted: List[object]                     # what `read` has to give for each block of the patched disc
    payloads: Optional[List[bytes]] = None   # the decoded blocks that the edit asked for; None for damaged blocks
    predicted: Optional[Prediction] = None   # None: no pixel changes (or a damaged block)


# The map with north up: the car's pixel, the last pixel of the pane, metres per pixel. Measured on the pictures of CD 21462.
CAR, PANE = (112, 100), (223, 209)
METRES = {"map_1km": 20.0, "map_100m": 2.5}
MARGIN = 15                                  # pixels; a street's label stands beside its line
PER_LETTER = 25                              # fewest pixels that change for a letter of a label (seen: 57 to 70)


def pixel(view: str, position: Tuple[float, float], lon: float, lat: float) -> List[int]:
    north = (lat - position[0]) * 111200 / METRES[view]
    east = (lon - position[1]) * 111320 * math.cos(math.radians(position[0])) / METRES[view]
    return [round(CAR[0] + east), round(CAR[1] - north)]


def box_around(points: Sequence[Sequence[int]], x: int = MARGIN, y: int = MARGIN) -> List[int]:
    """The box of the points with a margin, cut to the map pane."""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return [max(0, min(xs) - x), max(0, min(ys) - y), min(PANE[0], max(xs) + x), min(PANE[1], max(ys) + y)]


def label_box(position: Tuple[float, float], area: Area) -> List[int]:
    """Where the name of an area stands at 1 km: centred on its label point, letters of up to 8 x 10 pixels."""
    return box_around([pixel("map_1km", position, *area.label)], 4 * len(area.name) + 4, 9)


def along(position: Tuple[float, float], lines: Sequence[Sequence[Sequence[float]]], least: int,
          new: Optional[Sequence[Sequence[float]]] = None) -> Prediction:
    """The 100 m map changes along these lines of (lon, lat) points: a street with its label. `new`: a line that is drawn."""
    points = [pixel("map_100m", position, *p) for line in lines for p in line]
    return Prediction("map_100m", box_around(points), least, new and [pixel("map_100m", position, *p) for p in new])


def _whole_name(name: str) -> "re.Pattern[bytes]":
    """The string with its closing NUL, at the start of the text or after another string; the last byte of the record
    before the text is no printable character."""
    return re.compile(rb"(?<![\x20-\xff])" + re.escape(name.encode("latin-1")) + rb"\0")


def rename(data: bytes, old: str, new: str) -> bytes:
    """Replace every whole string `old` by `new`, which must have the same length."""
    if len(old) != len(new):
        raise ValueError("the names must have the same length")
    out, found = _whole_name(old).subn(lambda _: new.encode("latin-1") + b"\0", data)
    if not found:
        raise ValueError(f"no name {old!r} in this block")
    return out


def blocks_with(vol: CarinVolume, layer: int, position: Tuple[float, float], reach: float, name: str) -> List[CarinBlock]:
    """The tiles within `reach` degrees of the car that hold this name. A place or street that crosses a tile border is
    stored in each of the tiles, and the unit may take its label from any of them."""
    index, steps = _index(vol), range(-4, 5)
    found = {index.tile_at_xy(layer, *to_carin(position[1] + reach * i / 4, position[0] + reach * j / 4))
             for i in steps for j in steps} - {None}
    blocks = [vol.block(bid >> 8) for bid in sorted(found)]
    return [b for b in blocks if _whole_name(name).search(b.payload)]


def _streets(names: Sequence[str]):
    def read(data: bytes, table: dict):
        out: Dict[str, List[list]] = {n: [] for n in names}
        for s in road_segments(data, table):
            if s["name"] in out:
                out[s["name"]].append([[round(c, 5) for c in p] for p in s["coords"]])
        return out
    return read


def _places(names: Sequence[str]):
    def read(data: bytes, table: dict):
        return [{"name": a.name, "category": a.category, "label": [round(c, 5) for c in a.label],
                 "vertices": len(a.vertices), "range": vertex_range(data, a)}
                for a in areas(data, table) if a.name in names]
    return read


def reencode(vol: CarinVolume, position) -> Change:
    block = tile_under(vol, STREETS, position)
    read = lambda data, table: {"segments": len(road_segments(data, table)), "decoded bytes": len(data)}  # noqa: E731
    return Change([(block, pack(vol, block, block.payload))], read, [read(block.payload, vol.layout)], [block.payload])


def street_name(vol: CarinVolume, position) -> Change:
    blocks = blocks_with(vol, STREETS, position, 0.004, STREET)
    if not blocks:
        raise NotHere(f"no tile around the car holds {STREET!r}")
    read = _streets((STREET, NEW_STREET))
    data = [rename(b.payload, STREET, NEW_STREET) for b in blocks]
    lines = [read(b.payload, vol.layout)[STREET] for b in blocks]
    return Change([(b, pack(vol, b, d)) for b, d in zip(blocks, data)], read, [{STREET: [], NEW_STREET: s} for s in lines],
                  data, along(position, [line for tile in lines for line in tile], PER_LETTER * len(NEW_STREET)))


def new_street(vol: CarinVolume, position) -> Change:
    """One more segment, a copy of STREET's, from the north end of STREET to the east end of SECOND_STREET."""
    block = tile_under(vol, STREETS, position)
    tile = Tile00.parse(block.payload, vol.layout)
    tile.frame = tile_frame(block.payload, vol.layout)

    def named(name: str) -> list:
        texts = [tile.text(r[0][1]) if r[0] else None for r in tile.passive[2]]
        found = [s for s in tile.segs if texts[s.name] == name]
        if not found:
            raise NotHere(f"no street {name!r} in the tile under the car")
        return found

    def ends_of(name: str) -> list:
        return [n for s in named(name) for n in (s.a, s.b)]

    template = named(STREET)[-1]
    ends = sorted((max(ends_of(STREET), key=lambda n: n.v), max(ends_of(SECOND_STREET), key=lambda n: n.u)), key=lambda n: n.xy)
    segment = template.clone()
    segment.a, segment.b = ends
    tile.finalize(segment)
    group = template.raw[0x10] & 15
    tile.insert_seg(segment, group, tile.segs.index(template) + 1 - tile.seg_slice(group)[0])
    tile.normalize()
    if tile.check():
        raise ValueError("the edited tile breaks the rules: " + "; ".join(tile.check()[:3]))
    read = _streets((STREET,))
    line = [[round(c, 5) for c in tile.lonlat(*n.xy)] for n in ends]
    wanted = {STREET: read(block.payload, vol.layout)[STREET] + [line]}
    data = tile.build()
    ends_px = [pixel("map_100m", position, *p) for p in line]
    length = max(abs(ends_px[0][i] - ends_px[1][i]) for i in (0, 1))
    return Change([(block, pack(vol, block, data))], read, [wanted], [data],
                  along(position, wanted[STREET], length, line))      # all of the street: its label moves


def _place_here(vol: CarinVolume, block: CarinBlock) -> str:
    here = {a.name for a in areas(block.payload, vol.layout)}
    for place in PLACES:
        if place in here:
            return place
    raise NotHere("none of the places lies in the tile under the car")


def place_name(vol: CarinVolume, position, everywhere: bool = True) -> Change:
    here = tile_under(vol, FINEST_AREAS, position)
    old = _place_here(vol, here)
    new = PLACES[old][0]
    blocks = blocks_with(vol, FINEST_AREAS, position, 0.04, old)
    if not everywhere:
        if len(blocks) < 2:
            raise NotHere("only one tile holds the name")
        blocks = [b for b in blocks if b.sector == here.sector]
    read = _places((old, new))
    data = [rename(b.payload, old, new) for b in blocks]
    area = next(a for a in areas(here.payload, vol.layout) if a.name == old)
    return Change([(b, pack(vol, b, d)) for b, d in zip(blocks, data)], read,
                  [[dict(a, name=new) for a in read(b.payload, vol.layout)] for b in blocks], data,
                  Prediction("map_1km", label_box(position, area), PER_LETTER * len(new)))


def one_tile(vol: CarinVolume, position) -> Change:
    return place_name(vol, position, everywhere=False)


def _corners(data: bytes, area: Area) -> List[Tuple[int, int]]:
    x0, y0, x1, y1 = vertex_range(data, area)
    return [(x0, y0), (x1, y1)]


def _tile_point(block: CarinBlock, x: int, y: int) -> Tuple[float, float]:
    """lon, lat of a vertex: tile units count from the lower left corner of the tile's bounding box."""
    left, bottom = struct.unpack_from(">2i", block.payload, 0x20)
    unit = struct.unpack_from(">H", block.payload, 0x32)[0]
    return to_wgs84(left + (x << unit), bottom + (y << unit))


def shift(vol: CarinVolume, position) -> Change:
    """Only the part of the area in the tile under the car moves, with its label; the rest stays in the next tile."""
    block = tile_under(vol, FINEST_AREAS, position)
    place = _place_here(vol, block)
    east = PLACES[place][1]
    data = bytearray(block.payload)
    moved = [a for a in areas(block.payload, vol.layout) if a.name == place]
    for area in moved:
        for at in area.vertices:
            x = struct.unpack_from(">H", data, at)[0] + east
            if x < 0:
                raise ValueError("the area would leave the tile")
            struct.pack_into(">H", data, at, x)
        step = east << struct.unpack_from(">H", data, 0x32)[0]
        struct.pack_into(">i", data, area.record + 8, struct.unpack_from(">i", data, area.record + 8)[0] + step)
    read = _places((place,))
    wanted = []
    for found, area in zip(read(block.payload, vol.layout), moved):
        x0, y0, x1, y1 = found["range"]
        wanted.append(dict(found, range=[x0 + east, y0, x1 + east, y1],
                           label=[round(area.label[0] + east * 64 / K, 5), found["label"][1]]))
    corners = []
    for content in (block.payload, bytes(data)):                      # before and after
        for area in areas(content, vol.layout):
            if area.name == place:
                x0, y0, x1, y1 = label_box(position, area)
                corners += [[x0, y0], [x1, y1]]
                corners += [pixel("map_1km", position, *_tile_point(block, x, y)) for x, y in _corners(content, area)]
    return Change([(block, pack(vol, block, bytes(data)))], read, [wanted], [bytes(data)],
                  Prediction("map_1km", box_around(corners, 3, 3), PER_LETTER * len(place)))


# damaged on purpose: layer of the tile, offset in the block on the disc, new u16, what it is
DAMAGE = {
    "bad-id": (FINEST_AREAS, 0x00, 0xFFFF, "upper 16 of the 24 bits of the sector number in the BLOCK_ID"),
    "bad-count": (FINEST_AREAS, 0x16, 0xFFFF, "number of vertices in the section descriptor"),
    "bad-offset": (FINEST_AREAS, 0x0C, 0xFFF0, "start of section 1 in the section descriptor"),
    "bad-size": (STREETS, 0x06, 0x0114, "COMPRESSION_FLAG and decoded length in sectors (20)"),
}


class Outcome(NamedTuple):
    """What the unit does with a damaged block."""
    disc_state: str
    dies: bool                               # an exception in the firmware's process dbq (and in none but dbq and dbpa)
    same_reads: bool                         # the disc reads equal those of the unpatched run
    changes: Tuple[str, ...]                 # the maps that differ from the undamaged ones; the others are equal
    tile_blank: bool = False                 # at 1 km the ground of the tile has one colour


NO_REACTION = "no reaction to the keys"
OUTCOMES = {
    "bad-id": Outcome(ACCEPTED, False, True, ("map_1km", "map_100m"), True),
    "bad-count": Outcome(NO_REACTION, True, False, ()),
    "bad-offset": Outcome(ACCEPTED, True, False, ("map_1km", "map_100m"), True),
    "bad-size": Outcome(ACCEPTED, True, False, ("map_100m",)),
}


def damage(name: str):
    def edit(vol: CarinVolume, position) -> Change:
        layer, at, value, _ = DAMAGE[name]
        block = tile_under(vol, layer, position)
        if at >= 8 and block.comp == 2:
            raise NotHere("the section descriptor of this block is inside its zlib stream")
        if name == "bad-size" and not block.comp & 1:
            raise NotHere("the street tile is not packed with CF=1")
        raw = bytearray(block.raw)
        if struct.unpack_from(">H", raw, at)[0] == value:
            raise ValueError("the block has this value already")
        struct.pack_into(">H", raw, at, value)
        return Change([(block, bytes(raw))], lambda data, table: {"decoded bytes": len(data)}, [None])
    return edit


SCENARIOS: Dict[str, Callable] = {
    "reencode": reencode, "street-name": street_name, "new-street": new_street, "place-name": place_name,
    "one-tile": one_tile, "shift": shift,
    **{name: damage(name) for name in DAMAGE}}


BLANK = 0.85                                 # share of one colour from which a tile counts as left out

# Digests (first 12 digits) of the 1 km and the 100 m map, per disc, which is recognised by those of the unpatched run. The
# pictures were read by eye once: they show what the scenario says.
KNOWN_MAPS: Dict[str, Dict[str, Tuple[str, str]]] = {
    "bb0e424a62f544fc3806171d": {  # GBR_IR_13_14
        "reencode": ("bb0e424a62f5", "44fc3806171d"),
        "street-name": ("bb0e424a62f5", "6c47a6585ca9"),
        "new-street": ("bb0e424a62f5", "d2dcb584b5b2"),
        "place-name": ("7ba80bdc0dd0", "44fc3806171d"),
        "one-tile": ("e1a9bb8d4cac", "44fc3806171d"),
        "shift": ("3a9bfb2c7ae1", "44fc3806171d"),
        "bad-id": ("875855cec7c3", "da792ead6c3e"),
        "bad-count": ("", ""),
        "bad-offset": ("f8c87fc8df9f", "25d1dc39f469"),
        "bad-size": ("bb0e424a62f5", "051e7d68e931"),
    },
    "5dd27d5303c32bc7806b539e": {  # NAV_DB_21729
        "reencode": ("5dd27d5303c3", "2bc7806b539e"),
        "street-name": ("5dd27d5303c3", "a0eaedb1e6bc"),
        "new-street": ("5dd27d5303c3", "c5c16864c7a7"),
        "place-name": ("66a9e3f0ae6b", "2bc7806b539e"),
        "shift": ("3ea3883db03f", "2bc7806b539e"),
        "bad-id": ("a86432b462b9", "55b74e34f933"),
        "bad-size": ("5dd27d5303c3", "26110baf2d0c"),
    },
}


# ---------------------------------------------------------------- the unit
def scale(unit: Unit, detents: int) -> Frame:
    """From the map: push, "Scale" (three detents to the right of the first entry), turn, push. One detent to the left
    is one step closer: 1 km, 500 m, 200 m, 100 m. The scale entry closes itself after about 2 s, hence no settle()."""
    unit.push()
    unit.settle()
    unit.right(3)
    unit.push()
    unit.run(300)
    unit.turn(detents, 300)
    unit.push()
    unit.run(5000)
    return unit.settle(stable=3000, timeout=60000)


def changed(a: Frame, b: Frame) -> dict:
    """Number of pixels that differ and their bounding box [x0, y0, x1, y1], ends included."""
    box: Optional[List[int]] = None
    count = 0
    for i in range(0, len(a.rgb), 3):
        if a.rgb[i:i + 3] != b.rgb[i:i + 3]:
            y, x = divmod(i // 3, a.width)
            box = [x, y, x, y] if box is None else [min(box[0], x), min(box[1], y), max(box[2], x), max(box[3], y)]
            count += 1
    return {"pixels": count, "box": box}


VIEWS = ("map_1km", "map_100m")


def drive(fw, flash: Path, control: Dict[str, str], disc: Path, position, out: Path, patch: Optional[Path]) -> dict:
    """One run from power-on to both maps. The frames are in the result; an emulator that stops is a result too."""
    out.mkdir(parents=True, exist_ok=True)
    for name in VIEWS:
        (out / f"{name}.png").unlink(missing_ok=True)
    result: dict = {"disc_state": None, "stopped": None, "frames": {}}
    image = IsoImage(str(disc))
    files = FileMap.of(image)
    image.close()
    unit = Unit(fw, flash, disc=disc, gps=position, patches=[patch] if patch else [], log_dir=out / "log")
    try:
        menu = unit.boot_to_menu()
        page = unit.open_navigation()
        page.save(out / "navigation.png")
        sectors = sum(n for p, n in files.totals(unit.reads()).items() if is_database(p))
        result["disc_state"] = verdict(unit.status()["drive"], sectors, page.sha256, control)
        if page == menu:                     # the keys had no effect; verdict() would call that accepted
            result["disc_state"] = NO_REACTION
        if result["disc_state"] == ACCEPTED:
            for name, step in zip(VIEWS, (unit.open_map, lambda: scale(unit, -3))):
                frame = result["frames"][name] = step()
                frame.save(out / f"{name}.png")
        status = unit.status()
        result.update(reads=unit.reads(), ms=unit.ms, read_errors=status["read_errors"], drive=status["drive"])
    except EmulatorError as e:
        result["stopped"] = str(e)
        try:
            result.update(reads=unit.reads(), ms=unit.ms)
        except EmulatorError:
            result.update(reads=[], ms=unit.ms)
    finally:
        unit.close()
    result["console"] = (out / "log" / "console.txt").read_bytes()
    return result


def scenario(name: str, disc: Path, position, out: Path, fw, flash: Path, control) -> dict:
    """Make the edit, read it back through the overlay, run the unit."""
    image = IsoImage(str(disc))
    try:
        vol = CarinVolume(image)
        change = SCENARIOS[name](vol, position)
        patches = patch_blocks(vol, [BlockEdit(b.sector, 0, raw, True) for b, raw in change.blocks])
        if not patches:
            raise NotHere("the new block has the bytes of the disc, there is nothing to test")
        spans = [(disc_offset(vol, b.sector), len(raw)) for b, raw in change.blocks]
        table = vol.layout
    finally:
        image.close()
    out.mkdir(parents=True, exist_ok=True)
    patch = out / "patch.txt"
    save_patch(patch, patches, f"{name}, made by edit_roundtrip.py")
    touched, outside = touched_blocks(disc, patches)
    after = [f"not readable: {t.error}" if t.after is None else change.read(t.after.payload, table) for t in touched]
    decoded = [None if t.after is None else t.after.payload for t in touched]
    tile = change.blocks[0][0]
    result = drive(fw, flash, control, disc, position, out, patch)
    result.update(
        scenario=name, blocks=["%#x" % t.block for t in touched], type="%#04x" % touched[0].before.type,
        compression=touched[0].before.comp, patches=len(patches), patched_bytes=sum(len(d) for _, d in patches),
        before=[change.read(t.before.payload, table) for t in touched], after=after,
        parser_reads_edit=after == change.wanted and decoded == change.payloads and outside == 0,
        predicted=change.predicted and change.predicted._asdict(),
        tile_box=tile_box(tile.payload, position) if tile.type in SCALE_TYPES else None,
        blocks_read_at_ms=[[r.ms for r in result["reads"] if r.lba * 2048 < at + size and at < (r.lba + r.count) * 2048]
                           for at, size in spans])
    if name in DAMAGE:
        _, at, value, what = DAMAGE[name]
        result["edit"] = f"{what}: {struct.unpack_from('>H', change.blocks[0][0].raw, at)[0]:#x} -> {value:#x}"
    return result


def tile_box(payload: bytes, position) -> List[int]:
    """Where a scale layer tile lies in the 1 km map, from the bounding box in its prologue."""
    x0, y0, x1, y1 = struct.unpack_from(">4i", payload, 0x20)
    return box_around([pixel("map_1km", position, *to_wgs84(x, y)) for x, y in ((x0, y0), (x1, y1))], 0, 0)


def _ground(frame: Frame, box: Sequence[int]) -> float:
    """Share of the most frequent colour in a box."""
    colours = Counter(frame.rgb[3 * (y * frame.width + x):3 * (y * frame.width + x) + 3]
                      for y in range(box[1], box[3] + 1) for x in range(box[0], box[2] + 1))
    return max(colours.values()) / sum(colours.values())


def not_as_predicted(p: dict, before: Frame, after: Frame) -> List[str]:
    """What speaks against the statement that the edit, and nothing but the edit, is drawn."""
    diff, box, out = changed(before, after), p["box"], []
    if diff["pixels"] < p["least"]:
        out.append(f"{p['view']}: {diff['pixels']} pixels changed, at least {p['least']} were expected")
    if diff["box"] and not (box[0] <= diff["box"][0] and box[1] <= diff["box"][1] and diff["box"][2] <= box[2] and diff["box"][3] <= box[3]):
        out.append(f"{p['view']}: pixels changed in {diff['box']}, outside the predicted box {box}")
    if p["line"]:
        (xa, ya), (xb, yb) = p["line"]
        n = max(abs(xa - xb), abs(ya - yb))
        hits = 0
        for i in range(n + 1):
            x, y = round(xa + (xb - xa) * i / n), round(ya + (yb - ya) * i / n)
            hits += any(before.rgb[k:k + 3] != after.rgb[k:k + 3] for dy in range(-2, 3) for dx in range(-2, 3)
                        for k in [3 * ((y + dy) * before.width + x + dx)])
        if hits < 0.9 * (n + 1):
            out.append(f"{p['view']}: only {hits} of {n + 1} points on the new line changed")
    return out


def problems(name: str, result: dict, original: dict, known: Optional[Tuple[str, str]] = None) -> List[str]:
    """Why a scenario did not do what is expected of it; empty = passed. `original`: the run without a patch.
    `known`: digests of the two maps (a run without maps has none), when this disc has been measured."""
    out: List[str] = []

    def need(condition: object, text: str) -> None:
        if not condition:
            out.append(text)

    frames, plain = result["frames"], original["frames"]
    pixels = {v: changed(plain[v], f)["pixels"] for v, f in frames.items()}
    need(result["stopped"] is None, f"the emulator stopped: {result['stopped']}")
    need(all(result["blocks_read_at_ms"]), "an edited block was not read")
    need(not result.get("read_errors"), f"{result.get('read_errors')} read errors")
    if known is not None:
        digests = tuple(frames[v].sha256[:12] if v in frames else "" for v in VIEWS)
        need(digests == known, f"the maps {digests} are not the known ones {known}")
    if name in DAMAGE:
        o = OUTCOMES[name]
        dead = {t.split(":")[0] for t in result["traps"]}
        need(result["disc_state"] == o.disc_state, f"{result['disc_state']}, expected: {o.disc_state}")
        need("dbq" in dead if o.dies else not dead, f"exceptions in {sorted(dead)}, expected: {['dbq'] if o.dies else []}")
        need(dead <= {"dbq", "dbpa"}, f"exceptions in {sorted(dead)}")
        need(o.same_reads == result["same_reads"], f"same_reads is {result['same_reads']}")
        need(tuple(v for v in VIEWS if pixels.get(v)) == o.changes, f"changed pixels {pixels}, expected in {o.changes}")
        if o.tile_blank and "map_1km" in frames:
            before, after = (_ground(f["map_1km"], result["tile_box"]) for f in (plain, frames))
            need(before < BLANK <= after, f"one colour covers {after:.0%} of the tile, {before:.0%} without the damage")
        return out
    need(result["disc_state"] == ACCEPTED, f"the disc is not accepted: {result['disc_state']}")
    need(set(frames) == set(VIEWS), "a map is missing")
    need(not result["traps"], f"{len(result['traps'])} processor exceptions")
    need(result["parser_reads_edit"], "the parser does not read the intended block")
    need(result["same_reads"], "the disc reads differ from the unpatched run")
    need(result["console"] == original["console"], "the console differs from the unpatched run")
    if out:
        return out
    p = result["predicted"]
    for v in VIEWS:
        if p is None or v != p["view"]:
            need(not pixels[v], f"{v}: {pixels[v]} pixels changed, none was expected")
    if name == "one-tile":                   # the prediction of place-name must fail here, or it could not find a missing edit
        x0, y0, x1, y1 = p["box"]
        same = all(plain[p["view"]].rgb[3 * (y * f.width + x0):3 * (y * f.width + x1 + 1)]
                   == f.rgb[3 * (y * f.width + x0):3 * (y * f.width + x1 + 1)] for f in [frames[p["view"]]] for y in range(y0, y1 + 1))
        need(same, "the label changed although one tile still holds the old name")
        need(not_as_predicted(p, plain[p["view"]], frames[p["view"]]), "the check would have passed this as a drawn edit")
    elif p is not None:
        out += not_as_predicted(p, plain[p["view"]], frames[p["view"]])
    return out


def _job(args) -> dict:
    name, disc, position, out, fw, flash, control = args
    if name is None:
        return drive(fw, flash, control, disc, position, out, None)
    try:
        return scenario(name, disc, position, out, fw, flash, control)
    except NotHere as e:
        return {"scenario": name, "skipped": str(e)}
    except Exception as e:                   # one scenario that breaks must not take the results of the others with it
        return {"scenario": name, "error": f"{type(e).__name__}: {e}"}


# ---------------------------------------------------------------- the encoder against a whole disc
def _repack(args) -> str:
    path, sector = args
    image = IsoImage(str(path))
    try:
        vol = CarinVolume(image)
        block = vol.block(sector)
        raw = pack(vol, block, block.payload)
        if raw == block.raw:
            return "equal"
        again = cf1.decode_block(raw, vol.layout, vol.db_rel, vol.subrel, vol.sector_size)
        return "other bits, same content" if again == block.payload else "other content"
    except (cf1.Cf1Error, FitError) as e:
        return f"error: {e}"
    finally:
        image.close()


def repack(disc: Path, step: int, jobs: int, strict: bool = False) -> int:
    """Pack every `step`-th CF=1 scale layer block again and compare it with the disc. 0: all decode to the same content;
    with `strict`: all are equal bit for bit."""
    image = IsoImage(str(disc))
    blocks = [b.sector for b in CarinVolume(image).walk() if b.type in SCALE_TYPES and b.comp & 1][::step]
    image.close()
    counts: Dict[str, int] = {}
    with ProcessPoolExecutor(jobs) as pool:
        for answer in pool.map(_repack, [(disc, s) for s in blocks], chunksize=16):
            counts[answer] = counts.get(answer, 0) + 1
    print(f"{disc.name}: {len(blocks)} packed scale layer blocks: {counts}")
    good = {"equal"} if strict else {"equal", "other bits, same content"}
    return 0 if blocks and set(counts) <= good else 1


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("disc", type=Path)
    ap.add_argument("--only", default=",".join(SCENARIOS), help="scenarios, separated by commas (default: all)")
    ap.add_argument("--repack", type=int, metavar="N", help="only check the scale layer encoder on every N-th packed block")
    ap.add_argument("--strict", action="store_true",
                    help="also fail for a skipped scenario, a missing known picture, and other bits in --repack")
    ap.add_argument("--jobs", type=int, default=4, help="runs at the same time")
    ap.add_argument("--iso", type=Path, default=ISO, help="the BMW V32 update CD, needed once")
    ap.add_argument("--work", help="work directory (default: $OCUE_WORK, then build/unit_emulator)")
    a = ap.parse_args(argv)
    names = list(dict.fromkeys(a.only.split(",")))
    if not a.disc.is_file():
        ap.error(f"no such image: {a.disc}")
    if set(names) - set(SCENARIOS):
        ap.error("scenarios: " + ", ".join(SCENARIOS))
    if a.repack is not None and a.repack < 1:
        ap.error("--repack needs a positive number")
    try:
        if a.repack:
            return repack(a.disc, a.repack, a.jobs, a.strict)
        work = work_dir(a.work)
        out = work / "edit" / a.disc.stem
        for name in ("original", *names):        # nothing of an earlier run, or of another image of this name, may look like a result
            for old in (*(out / name).glob("*.png"), out / name / "patch.txt", out / "result.json"):
                old.unlink(missing_ok=True)
        fw = extract(work, a.iso)
        flash = make_flash(fw, work, "en", POSITION)
        control = controls(fw, flash, work)
        jobs = [(n, a.disc, POSITION, out / (n or "original"), fw, flash, control) for n in [None, *names]]
        with ProcessPoolExecutor(a.jobs) as pool:
            original, *results = pool.map(_job, jobs)
    except (OSError, ValueError, RuntimeError, FitError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if original["stopped"] or len(original["frames"]) != len(VIEWS):
        print(f"error: the run without a patch gives no map: {original['disc_state']}, {original['stopped']}", file=sys.stderr)
        return 1
    summary = {"disc": a.disc.name, "position": list(POSITION), "original": _plain(original), "scenarios": {}}
    known = KNOWN_MAPS.get(original["frames"]["map_1km"].sha256[:12] + original["frames"]["map_100m"].sha256[:12], {})
    if a.strict:
        results = [{"scenario": r["scenario"], "error": f"skipped: {r['skipped']}"} if "skipped" in r else r for r in results]
    for r in results:
        if "skipped" in r or "error" in r:
            summary["scenarios"][r["scenario"]] = r
            print(f"{'skip' if 'skipped' in r else 'FAIL'} {r['scenario']:12s} {r.get('skipped') or r['error']}")
            continue
        r["changed"] = {v: changed(original["frames"][v], f) for v, f in r["frames"].items()}
        r["console_equal"] = r["console"] == original["console"]
        r["traps"] = traps(r["console"])
        r["same_reads"] = [x[1:] for x in r["reads"]] == [x[1:] for x in original["reads"]]
        r["known_map"] = r["scenario"] in known
        r["problems"] = problems(r["scenario"], r, original, known.get(r["scenario"]))
        if a.strict and not r["known_map"]:
            r["problems"].append("no known picture to compare with")
        summary["scenarios"][r["scenario"]] = _plain(r)
        print(f"{'FAIL' if r['problems'] else 'ok  '} {r['scenario']:12s} block {' '.join(r['blocks'])} type {r['type']}: "
              f"{r['patched_bytes']} bytes in {r['patches']} patches; {r['stopped'] or r['disc_state']}; "
              f"{len(r['traps'])} traps; changed pixels "
              + ", ".join(f"{v} {c['pixels']} {c['box'] or ''}".rstrip() for v, c in r["changed"].items())
              + ("" if r["known_map"] else "; no known picture to compare with"))
        for text in r["problems"]:
            print(f"     {text}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "result.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(out / "result.json")
    done = [r for r in results if "skipped" not in r]
    if not done:
        print("error: no scenario fits this disc", file=sys.stderr)
    return 0 if done and all(r.get("problems") == [] for r in done) else 1


def traps(console: bytes) -> List[str]:
    """Processor exceptions the firmware reports on its console, "module: message"; empty in a sound run."""
    out, process = [], "?"
    for line in console.decode("latin-1").splitlines():
        if " (pid " in line:
            process = line.split(" (pid ")[0].strip()
        if line.startswith("Trap #"):
            out.append(f"{process}: {line.strip()}")
    return out


def _plain(result: dict) -> dict:
    out = {k: v for k, v in result.items() if k != "console"}
    out["frames"] = {k: f.sha256 for k, f in result["frames"].items()}
    out["reads"] = len(result["reads"])
    return out


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
