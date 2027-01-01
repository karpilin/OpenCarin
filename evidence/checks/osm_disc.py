#!/usr/bin/env python3
"""Evidence check: build a small map disc from an invented road network, and see what the V32 software does with it in the emulator.

    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img unit_disc.py --expect accepted --expect-map yes
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img trace_disc.py --expect "map=12 07 08 09 00 0B 08 09 16 0A"
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img drive_route.py --country "UNITED KINGDOM" --town TESTHAM \\
        --street "WALRUS WAY" --track TRACK --streets --expect result=driven
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img drawn
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img --map full ground
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img --map full --without barriers drive_route.py --country "UNITED KINGDOM" \\
        --town TESTHAM --street "BADGER ROW" --expect route_km=1.2
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img --map points symbols
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img --map classes colours
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img --map edge edges
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img --map points poi_route.py --category "PETROL STATIONS" --pick CURLEW --route \\
        --expect result=route

The first argument is the donor: a 2013/14 BMW CD (DB-REL 34), read for constants only, as tools/build_osm_disc.py does. The
image is made in the work directory by the code of that tool (carin/osm, carin/serializer) and removed afterwards. Without
--map its roads are NODES and WAYS below: 13 made-up roads around CENTRE, a place in the North Sea, so no road, name or position on
the map can come from the donor or from OpenStreetMap. Before anything runs, the image is read back: it must hold blocks of the
types in TYPES and no other, all plain (COMPRESSION_FLAG 0), and a 0x13 block of zeros behind its header.

--map takes another made-up map, out of invented_map.py, built as tools/build_osm_disc.py builds the map of an extract: "full" has ground,
two towns, house numbers and a street for every rule about driving; "points" is the same with points of interest (POIs), chosen by the table of the build
tool, and a slow road; "cameras" has two speed cameras besides, with category 28 of that table switched on; "classes" is one road
and one roundabout whose classes can be chosen; "line" is a road of 36 km, "dense" the same in a grid of streets.
--without THING, repeatable, leaves something out of it: a FEATURE of the build tool, one of invented_map.LEAVE, or
  level-marks    the street tiles name a distance of FALSE_LEVEL metres to the three coarse road levels instead of "no such level"
  rings-listed, petrol-listed   category 48 or 12 is taken off the list in block 0x07; its POIs stay everywhere else
The image must have the types that belong to such a map (`expected_types`).

What comes next:
  unit_disc.py, trace_disc.py, drive_route.py, poi_route.py   that program with the image; the options go to it as they are, at least one
                 --expect among them. Without --pos and --track the car stands at CENTRE. TRACK as the value of --track is a file with
                 the way WAY_TO_WALRUS: Mill Street, Quarry Highway, Walrus Way; EASTWARD and WESTWARD are the ways TO_DUNLIN of the map "points",
                 along Quarry Highway past the petrol station Dunlin
  drawn          boots three discs: the network; one in which Zebra Road is called Lemur Road and Harbour Road is missing; one
                 without Ferret Close. The maps must differ where that street lies and nowhere else, see judge()
  ground         only with --map full: boots six discs, the map and the map without one of GROUND, and compares their pictures, see judge_ground()
  symbols        only with --map points: boots four discs, that map, the same without POIs, the same without "rings-listed", and "cameras", and
                 compares the maps before and after the list of a category was opened, see judge_symbols()
  colours        only with --map classes: boots the discs of COLOUR_DISCS, in which the test road has another class in the street tiles, or another line
                 or none in the scale layers, and compares colour and width of that road, see judge_colours()
  edges          only with --map edge: a trip on each of the three discs of EDGE_DISCS. The roads of that map that only cross each other have an edge
                 node each, as the build tool makes them; or both have the same one, and the links from segment to segment there come back to the first,
                 or end with 0, as on the CDs. Compares the distances, see judge_edges()

Exit codes, as in unit_disc.py and unit_tool.py: 0 every expectation holds, 1 one does not, 2 usage, 3 an error, also when the image cannot be
built or is not made of the blocks named above: that says nothing about the software. 77 the check cannot run here (not
Linux, mk4emu not installed, no compiler, no update CD, no donor; for maps with POIs, Python older than 3.11). A result is "run in the emulator", never "run on a unit".
"""

from __future__ import annotations

import struct
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Callable, Collection, Dict, List, Mapping, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import unit_disc  # noqa: E402  (puts the repository and tools/unit_emulator on sys.path)
    import unit_tool  # noqa: E402
    import poi_route  # noqa: E402
    from edit_roundtrip import PER_LETTER, Prediction, along, box_around, changed, not_as_predicted, pixel  # noqa: E402
    from unit_disc import CANNOT_RUN, ERROR, FAILS, HOLDS, USAGE, CannotRun  # noqa: E402
    from mk4emu.nav import Navigator  # noqa: E402
    from mk4emu.unit import EmulatorError, Frame, Unit  # noqa: E402
except ImportError as e:
    if __name__ != "__main__" or (e.name or "").split(".")[0] != "mk4emu":     # not installed, or a version without a name used here
        raise
    print(f"CANNOT RUN: {e}")
    sys.exit(77)
import invented_map  # noqa: E402
from carin.osm.disc import build_database, build_image, build_map, default_cd_id  # noqa: E402
from carin.osm.extract import read_extract  # noqa: E402
from carin.osm.graph import build_graph  # noqa: E402
from carin.osm.pois import SPEED_CAMERAS, PoiTable, read_poi_table  # noqa: E402
from carin.osm.streets import Place, grid_for  # noqa: E402
from carin.parser.cf1.tile00 import Tile00, TileError  # noqa: E402
from carin.parser.iso import CarinVolume, IsoImage  # noqa: E402
from carin.serializer.poi import TOWN_CENTRE  # noqa: E402
from carin.serializer.database import AREA_LAYERS, LEVEL_WORDS, STREET_WORDS, read_constants  # noqa: E402
from run_disc import count_traps  # noqa: E402
from scale_layers import LINE_CLASS, records  # noqa: E402
from tools.build_osm_disc import FEATURES, leave_out  # noqa: E402
from trace_disc import change_scale  # noqa: E402
from unit_flash import make_flash  # noqa: E402

# ---------------------------------------------------------------- the invented network
CENTRE = invented_map.CENTRE                     # lat, lon: open sea
PLACE = Place("Testham", "Nowhere", "United Kingdom", 223)
NODES = {                                        # metres east and north of CENTRE; the numbers are the OSM node ids
    1: (-1500, -100), 2: (-600, -60), 3: (-150, -40), 4: (100, -40), 5: (240, -30), 6: (700, 0), 7: (1500, 60),
    10: (-150, 900), 11: (-150, 500), 12: (-130, 120), 13: (-160, -500), 14: (-150, -900),
    20: (60, 140), 21: (240, 110), 22: (0, 350), 23: (190, 220), 24: (100, -200), 25: (-160, -210),
    30: (720, 400), 31: (1000, 600), 32: (700, 850), 40: (1200, -600), 41: (1400, -650), 50: (-1500, 700), 51: (-1000, -800)}
WAYS = (
    (101, (1, 2, 3, 4, 5, 6, 7), {"highway": "primary", "name": "Quarry Highway", "ref": "A999"}),
    (102, (10, 11, 12, 3, 25, 13, 14), {"highway": "secondary", "name": "Mill Street", "ref": "B999"}),
    (103, (10, 32, 31, 7), {"highway": "primary", "name": "Harbour Road"}),              # from 1 km up only the classes 0 to 2 are drawn
    (104, (12, 20, 21, 5), {"highway": "residential", "name": "Zebra Road"}),
    (105, (20, 22, 11), {"highway": "residential", "name": "Otter Lane"}),
    (106, (21, 23), {"highway": "residential", "name": "Ferret Close"}),
    (107, (4, 24, 25), {"highway": "residential", "name": "Badger Row"}),
    (108, (6, 30, 31), {"highway": "residential", "name": "Walrus Way"}),
    (109, (11, 50), {"highway": "unclassified", "name": "North Lane"}),
    (110, (50, 1), {"highway": "unclassified", "name": "Sunset Drive"}),
    (111, (2, 51), {"highway": "residential", "name": "Pigeon Street"}),
    (112, (51, 14), {"highway": "residential", "name": "Cactus Avenue"}),
    (113, (40, 41), {"highway": "residential", "name": "Island Close"}),           # joined to no other road
)
WAY_TO_WALRUS = (13, 25, 3, 4, 5, 6, 30)         # nodes
TYPES = (0x00, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x12, 0x13, 0x16)
BUILD_INFO = 0x13
TOOLS = ("unit_disc.py", "trace_disc.py", "drive_route.py", "poi_route.py")
DRAWN, GROUND_DRAWN, SYMBOLS, COLOURS, EDGES = "drawn", "ground", "symbols", "colours", "edges"
ROADS, FULL, POINTS, CAMERAS, CLASSES, EDGE = "roads", "full", "points", "cameras", "classes", "edge"          # values of --map; "roads" is the network above
COARSE, NUMBERS, CATEGORIES, POI_TYPES = 0x03, 0x04, 0x07, (0x06, 0x10, 0x11)
LEVEL_MARKS, FALSE_LEVEL = "level-marks", 1000
PETROL = 12
UNLISTED = {"rings-listed": TOWN_CENTRE, "petrol-listed": PETROL}
THINGS = (*FEATURES, *invented_map.LEAVE, LEVEL_MARKS, *UNLISTED)
TO_DUNLIN = {"EASTWARD": ((-380, 0), (0, 0), (390, 0)), "WESTWARD": ((1080, 0), (700, 0), (310, 0))}             # metres, as in invented_map.py


def lonlat(node: int) -> Tuple[float, float]:
    return invented_map.lonlat(NODES[node])


def elements(rename: Optional[Dict[str, str]] = None, without: Sequence[str] = ()) -> List[dict]:
    """The network as the `elements` of an Overpass answer."""
    ways = [{"type": "way", "id": i, "nodes": list(nodes), "tags": {**tags, "name": (rename or {}).get(tags["name"], tags["name"])}}
            for i, nodes, tags in WAYS if tags["name"] not in without]
    return ways + [{"type": "node", "id": i, "lon": lonlat(i)[0], "lat": lonlat(i)[1]} for i in NODES]


def line(street: str) -> List[Tuple[float, float]]:
    return [lonlat(n) for n in next(nodes for _, nodes, tags in WAYS if tags["name"] == street)]


# ---------------------------------------------------------------- the disc
class NotBuilt(RuntimeError):
    """There is no disc of the kind the claims are about; no statement about the software."""


def donor_constants(donor: Path):
    image = IsoImage(str(donor))
    try:
        return read_constants(CarinVolume(image), CENTRE[1], CENTRE[0])
    finally:
        image.close()


def build(constants, path: Path, **changes) -> str:
    """Write the image and read it back; what it is made of, in one line."""
    try:
        data = build_database(build_graph(elements(**changes)), constants, PLACE).data
        path.write_bytes(build_image(data, constants, PLACE.name, default_cd_id(data)))
    except (ValueError, TileError) as e:
        raise NotBuilt(f"the image cannot be built: {e}") from None
    return contents(path)


def expected_types(name: str, without: Collection[str]) -> Tuple[int, ...]:
    """The block types of an invented map without these THINGS."""
    more = {*TYPES} | ({COARSE} if "coarse" not in without and name != CLASSES else set())
    if name in (FULL, POINTS, CAMERAS):
        more |= {NUMBERS} if "numbers" not in without else set()
    if name in (FULL, POINTS, CAMERAS, CLASSES):
        more |= {*AREA_LAYERS} if "ground" not in without else set()
    if name in (POINTS, CAMERAS) and "pois" not in without:
        more |= {*POI_TYPES}
    return tuple(sorted(more))


def poi_table(name: str) -> Optional[PoiTable]:
    """The categories of this map: those of the build tool, for CAMERAS with 28 switched on. A map without POIs is read without a table."""
    if name not in (POINTS, CAMERAS):
        return None
    if sys.version_info < (3, 11):
        raise CannotRun("the table of the points of interest needs Python 3.11 or newer")
    table = read_poi_table()
    return replace(table, categories=tuple(replace(c, on=c.on or name == CAMERAS and c.code == SPEED_CAMERAS) for c in table.categories))


def unlist(path: Path, code: int) -> None:
    """Take a category off the list in block 0x07 of the image: the records behind it move up by one."""
    image = IsoImage(str(path))
    try:
        volume = CarinVolume(image)
        at = (volume.parts[0].lba + next(b.sector for b in volume.walk() if b.type == CATEGORIES)) * 2048
    finally:
        image.close()
    data = bytearray(path.read_bytes())
    start, count = struct.unpack_from(">HH", data, at + 8)
    records = [data[at + start + 6 * i:at + start + 6 * i + 6] for i in range(count)]
    left = [r for r in records if struct.unpack_from(">H", r)[0] != code]
    if len(left) != count - 1:
        raise NotBuilt(f"category {code} is not in the list of the disc")
    data[at + start:at + start + 6 * count] = b"".join(left) + bytes(6)
    struct.pack_into(">H", data, at + 10, count - 1)
    path.write_bytes(data)


def build_invented(constants, path: Path, name: str, without: Collection[str] = (), shared_cuts: bool = False) -> str:
    """The same as `build` for a map of invented_map.py, without these THINGS. `shared_cuts`: see carin.osm.streets.cut_roads."""
    if LEVEL_MARKS in without:
        words = bytearray(constants.street_words)
        struct.pack_into(">3I", words, LEVEL_WORDS - STREET_WORDS[0], *[FALSE_LEVEL] * 3)
        constants = replace(constants, street_words=bytes(words))
    try:
        found = read_extract(invented_map.elements(invented_map.MAPS[name], [t for t in without if t in invented_map.LEAVE]), poi_table(name))
        built = build_map(leave_out(found, without), constants, PLACE, coarse_level="coarse" not in without,
                          grid=invented_map.EDGE_GRID if name == EDGE else None, shared_cuts=shared_cuts)
        path.write_bytes(build_image(built.data, constants, PLACE.name, default_cd_id(built.data)))
    except (ValueError, TileError) as e:
        raise NotBuilt(f"the image cannot be built: {e}") from None
    lost = [*found.rules_left_out, *built.placed.left_out, *built.pois_left_out, *(p for p in found.pois.left_out if p[0] != TOWN_CENTRE)]
    if lost:
        raise NotBuilt(f"a rule or a point of the map is not on the disc: {lost}")
    for thing in without:
        if thing in UNLISTED:
            unlist(path, UNLISTED[thing])
    return contents(path, expected_types(name, without))


def contents(path: Path, types: Tuple[int, ...] = TYPES) -> str:
    """The blocks of the image, "0x00 x 6, 0x07 x 1, ..."; NotBuilt when they are not those of `types`, all plain."""
    image = IsoImage(str(path))
    try:
        volume = CarinVolume(image)
        blocks = list(volume.walk())
        whole = sum(b.length for b in blocks) == volume.sectors[0]
        empty = not any(any(volume.read_sectors(b.sector, b.length)[8:]) for b in blocks if b.type == BUILD_INFO)
    finally:
        image.close()
    count = {t: sum(b.type == t for b in blocks) for t in sorted({b.type for b in blocks})}
    text = ", ".join(f"{t:#04x} x {n}" for t, n in count.items())
    if tuple(count) != types or not whole:
        raise NotBuilt(f"the image has blocks {text}; the claims are about {' '.join('%#04x' % t for t in types)}")
    packed = [b for b in blocks if b.comp]
    if packed:
        raise NotBuilt(f"the block at sector {packed[0].sector} is not plain")
    if not empty:
        raise NotBuilt("block 0x13 is not empty")
    return text


# ---------------------------------------------------------------- "drawn"
VIEWS = (("1 km", 0), ("500 m", -1), ("200 m", -1), ("100 m", -1), ("2 km", 4), ("5 km", 1))        # detents from the view before
RENAMED = {"rename": {"Zebra Road": "Lemur Road"}, "without": ("Harbour Road",)}
SHORTER = {"without": ("Ferret Close",)}
LETTERS = 4                                      # that differ between Zebra and Lemur: Z-L, b-m, r-u, a-r; the e stays


def maps(fw, flash: Path, disc: Path, log: Path, views: Sequence[Tuple[str, int]] = VIEWS) -> Tuple[Dict[str, Frame], int]:
    """The pictures of `views`, the first of which is the map as it starts, and the number of processor exceptions."""
    out: Dict[str, Frame] = {}
    with Unit(fw, flash, disc=disc, gps=CENTRE, log_dir=log) as unit:
        unit.boot_to_menu()
        unit.open_navigation()
        out[views[0][0]] = unit.open_map()
        for name, detents in views[1:]:
            change_scale(unit, detents)
            out[name] = unit.settle(stable=3000, timeout=60000)
    return out, count_traps(log / "console.txt")


def judge(plain: Dict[str, Frame], renamed: Dict[str, Frame], shorter: Dict[str, Frame]) -> List[Tuple[bool, str]]:
    """(holds, sentence): what the three sets of pictures say."""
    out = []
    fine, coarse = ("500 m", "200 m", "100 m"), ("1 km", "2 km", "5 km")

    def differ(views, other, what, want=True):
        for v in views:
            n = changed(plain[v], other[v])["pixels"]
            out.append((bool(n) == want, f"{v}: {n} pixels differ {what}"))

    def where(view, prediction, other, what):
        faults = not_as_predicted(prediction._asdict(), plain[view], other[view])
        out.append((not faults, f"{view}: {'; '.join(faults) or what}"))

    differ(fine, shorter, "without Ferret Close")
    differ(coarse, shorter, "without Ferret Close, expected none", False)
    differ(coarse, renamed, "without Harbour Road")
    differ(("200 m",), renamed, "with another name for Zebra Road")               # Harbour Road is outside this map
    ferret, zebra = line("Ferret Close"), line("Zebra Road")
    harbour = [pixel("map_1km", CENTRE, *p) for p in line("Harbour Road")]
    where("1 km", Prediction("map_1km", box_around(harbour, 9, 9), 1, harbour[:2]), renamed,
          "Harbour Road lies on its line, and nothing else changes without it")
    where("100 m", along(CENTRE, [ferret], 1, ferret), shorter, "Ferret Close lies on its line, and nothing else changes without it")
    where("100 m", along(CENTRE, [zebra], LETTERS * PER_LETTER), renamed, "with another name only the label beside Zebra Road changes")
    return out


def drawn(donor: Path, fw, work: Path) -> int:
    constants = donor_constants(donor)
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        flash = make_flash(fw, work, "en", CENTRE)
        results = []
        for name, changes in (("plain", {}), ("renamed", RENAMED), ("shorter", SHORTER)):
            image = Path(folder) / f"{name}.iso"
            print(f"INFO {name}: blocks {build(constants, image, **changes)}")
            results.append(maps(fw, flash, image, Path(folder) / name))
    return verdict(judge(*(pictures for pictures, _ in results)), [n for _, n in results])


def verdict(checks: List[Tuple[bool, str]], traps: Sequence[int]) -> int:
    checks = [*checks, (not any(traps), f"processor exceptions: {', '.join(map(str, traps))}")]
    for holds, text in checks:
        print("PASS" if holds else "FAIL", text)
    failed = sum(not holds for holds, _ in checks)
    print("SUMMARY", "FAIL" if failed else "PASS", failed, "failed assertions (run in the emulator)")
    return FAILS if failed else HOLDS


# ---------------------------------------------------------------- "ground"
FAR = ("2 km", "5 km", "10 km", "20 km", "50 km", "100 km")
ALL_VIEWS = (*VIEWS[:5], *((name, 1) for name in FAR[1:]))
GROUND = ("town-area", "park", "railway", "map-name", "road-numbers")
LABEL = (60, 9)                                  # pixels from the point of a map name to the ends of its text, with some room
PIXEL_VIEW = {"1 km": "map_1km", "100 m": "map_100m"}          # the views whose scale is known, as edit_roundtrip.py calls them


def judge_ground(plain: Dict[str, Frame], less: Dict[str, Dict[str, Frame]]) -> List[Tuple[bool, str]]:
    """(holds, sentence): `less` has the pictures of the map without one of GROUND."""
    out = []

    def number(view: str, thing: str) -> int:
        return changed(plain[view], less[thing][view])["pixels"]

    def where(thing: str, view: str, points, least: int, margin: Tuple[int, int], line=None) -> None:
        points = [pixel(PIXEL_VIEW[view], CENTRE, *invented_map.lonlat(p)) for p in points]
        faults = not_as_predicted(Prediction(PIXEL_VIEW[view], box_around(points, *margin), least, line and points)._asdict(), plain[view], less[thing][view])
        out.append((not faults, f"{view}: {'; '.join(faults) or thing + ': drawn where it lies, and nothing else changes without it'}"))

    for view, _ in ALL_VIEWS:
        n = number(view, "town-area")
        out.append((n > 0, f"{view}: {n} pixels differ without the built-up area"))
    where("park", "100 m", invented_map.PARK, 3000, (4, 4))
    where("park", "1 km", invented_map.PARK, 40, (4, 4))
    where("railway", "1 km", invented_map.RAILWAY, 100, (0, 4))
    where("map-name", "1 km", [invented_map.FOXHOLE], 7 * PER_LETTER, LABEL)
    n = number("1 km", "road-numbers")
    out.append((n > 0, f"1 km: {n} pixels differ without road numbers"))
    return out


def ground(donor: Path, fw, work: Path) -> int:
    constants = donor_constants(donor)
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        flash = make_flash(fw, work, "en", CENTRE)
        results = {}
        for thing in ("", *GROUND):
            image = Path(folder) / f"without {thing or 'nothing'}.iso"
            print(f"INFO {image.stem}: blocks {build_invented(constants, image, FULL, [thing] if thing else [])}")
            results[thing] = maps(fw, flash, image, Path(folder) / image.stem, ALL_VIEWS if thing in ("", "town-area") else VIEWS[:4])
    pictures = {thing: found for thing, (found, _) in results.items()}
    return verdict(judge_ground(pictures.pop(""), pictures), [n for _, n in results.values()])


# ---------------------------------------------------------------- "symbols"
LOOK = (150, 0)                                  # where the car stands for the pictures, metres from CENTRE
FINE = ("500 m", "200 m", "100 m")
RING, DUNLIN, CAMERA = (0, 0), (350, 0), (300, 0)              # the town centre of Testham; the petrol station and the speed camera in view at 100 m
SYMBOL = 18                                      # pixels from the point of a symbol to its edge, with some room; it is 28 wide
LIST_LEVELS = 5                                  # pages from the list of a category back to "Destination input"
ROUNDS = 3                                       # how often the disc without points goes through the scales


def with_list(fw, flash: Path, disc: Path, log: Path, category: Optional[str]) -> Tuple[List[Dict[str, Frame]], int]:
    """([the maps at 1 km and FINE, the same after the list of `category` around the car was opened], processor exceptions). Without a
    category the same views ROUNDS times: whether a street has its label at 200 m depends on the scales that were shown before."""
    with Navigator(fw, flash, disc=disc, gps=invented_map.lonlat(LOOK)[::-1], log_dir=log) as unit:
        def views(at_1km: Callable[[], Frame]) -> Dict[str, Frame]:
            out = {"1 km": at_1km()}
            for name in FINE:
                change_scale(unit, -1)
                out[name] = unit.settle(stable=3000, timeout=60000)
            return out

        unit.boot_to_menu()
        unit.open_navigation()
        found = [views(unit.open_map)]
        change_scale(unit, len(FINE))
        if category:
            unit.push()                          # the menu of the map; its first entry leads back to "Destination input"
            unit.settle()
            unit.left(9)
            poi_route.confirm(unit)
            poi_route.choose(unit, lambda name: None, {}, poi_route.Wish(category=category, most=1))
            for _ in range(LIST_LEVELS):
                poi_route.leave(unit)
            found.append(views(unit.open_map))
        else:
            for _ in range(1, ROUNDS):
                found.append(views(lambda: unit.settle(stable=3000, timeout=60000)))
                change_scale(unit, len(FINE))
    return found, count_traps(log / "console.txt")


Pictures = Sequence[Dict[str, Frame]]                                            # before and after the list of a category was opened
SYMBOL_DISCS = {                                 # name: map, without, the category whose list is opened
    "points": (POINTS, (), "PETROL STATIONS"), "no points": (POINTS, ("pois",), None),
    "rings not listed": (POINTS, ("rings-listed",), "PETROL STATIONS"), "cameras": (CAMERAS, (), "MILITARY BASE")}


def judge_symbols(points: Pictures, none: Pictures, unlisted: Pictures, cameras: Pictures) -> List[Tuple[bool, str]]:
    """(holds, sentence): the pictures of SYMBOL_DISCS."""
    out = []

    def same(views: Sequence[str], a: Dict[str, Frame], b: Dict[str, Frame], what: str) -> None:
        for v in views:
            n = changed(a[v], b[v])["pixels"]
            out.append((not n, f"{v}: {n} pixels differ {what}, expected none"))

    def bare(views: Sequence[str], a: Dict[str, Frame], what: str) -> None:
        """Like one of the rounds of the disc without points. A label that comes and goes is no symbol, and no round has a symbol."""
        for v in views:
            n = min(changed(pictures[v], a[v])["pixels"] for pictures in none)
            out.append((not n, f"{v}: {n} pixels differ {what}, expected none"))

    def one_symbol(place: Tuple[float, float], a: Dict[str, Frame], b: Dict[str, Frame], what: str) -> None:
        box = box_around([pixel("map_100m", invented_map.lonlat(LOOK)[::-1], *invented_map.lonlat(place))], SYMBOL, SYMBOL)
        faults = not_as_predicted(Prediction("map_100m", box, 300)._asdict(), a["100 m"], b["100 m"])
        out.append((not faults, f"100 m: {'; '.join(faults) or f'the symbol of {what} is drawn at its place, and nothing else changes'}"))
        for v in FINE[:2]:
            n = changed(a[v], b[v])["pixels"]
            out.append((n > 0, f"{v}: {n} pixels differ with {what}"))

    one_symbol(RING, none[0], points[0], "the town centre, unasked,")
    same(("1 km",), none[0], points[0], "with points of interest, unasked")
    one_symbol(DUNLIN, points[0], points[1], "the petrol station, after the list was opened,")
    n = changed(points[0]["1 km"], points[1]["1 km"])["pixels"]
    out.append((n > 0, f"1 km: {n} pixels differ after the list of petrol stations was opened"))
    same(("1 km", *FINE), none[0], unlisted[0], "between no points and category 48 not listed")
    bare(FINE, unlisted[1], "between no points and category 48 not listed, after the list of petrol stations was opened")
    same(("1 km", *FINE), points[0], cameras[0], "with speed cameras as category 28, unasked")
    one_symbol(CAMERA, cameras[0], cameras[1], "category 28, after the list was opened,")
    return out


def symbols(donor: Path, fw, work: Path) -> int:
    constants = donor_constants(donor)
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        flash = make_flash(fw, work, "en", invented_map.lonlat(LOOK)[::-1])
        results = []
        for name, (map_name, without, category) in SYMBOL_DISCS.items():
            image = Path(folder) / f"{name}.iso"
            print(f"INFO {name}: blocks {build_invented(constants, image, map_name, without)}", flush=True)
            results.append(with_list(fw, flash, image, Path(folder) / name, category))
    return verdict(judge_symbols(*(found for found, _ in results)), [n for _, n in results])


# ---------------------------------------------------------------- "colours"
MainRoads = Tuple[Optional[int], Optional[int]]                                  # class of the test road, class of the ring
COLOUR_DISCS: Dict[str, Tuple[MainRoads, MainRoads]] = {                         # name: in the street tiles, as lines of the scale layers
    "nothing": ((None, None), (None, None)),
    **{f"class {c}": ((c, None), (c if c <= 2 else None, None)) for c in range(7)},
    "a slip road of class 0": ((invented_map.SLIP, None), (invented_map.SLIP, None)),
    "ring": ((None, 1), (None, 1)), "ring without a line": ((None, 1), (None, None)),
    **{f"class {c} without a line": ((c, None), (None, None)) for c in range(3)},
    **{f"class 4 with the line of class {c}": ((4, None), (c, None)) for c in range(3)}}
COARSE_VIEWS = ("1 km", "2 km", "5 km")
COLUMNS, ABOVE = range(32, 90), 104              # of the picture, between the north arrow and the car; rows above this one: only the test road lies there
RED, YELLOW, BROWN, GREY = "red", "yellow", "brown", "grey"
COLOUR_OF = (YELLOW, RED, YELLOW, YELLOW, BROWN, BROWN, GREY)                    # the middle of the road by class
MOST = 0.9                                       # of the columns: where a step of the line falls the colours are mixed
AT_ONCE = 4                                      # emulators: there are many discs
OFF = 3                                          # pixels between the place of a point by `pixel` and its picture, half the width of the road included


def colour(rgb: bytes) -> Optional[str]:
    """One of the four colours of roads; None for the mixtures at their edges and for everything else."""
    r, g, b = rgb
    if b < 0x28:
        return RED if r > 0xC0 and g < 0x28 else YELLOW if r > 0xE0 and g > 0xC0 else BROWN if 0x60 < r < 0x90 and g < 0x28 else None
    return GREY if max(rgb) - min(rgb) < 0x10 and max(rgb) < 0x48 else None


def at(frame: Frame, x: int, y: int) -> bytes:
    return frame.rgb[3 * (y * frame.width + x):][:3]


def cross_section(frame: Frame, empty: Frame) -> Tuple[float, List[str]]:
    """(width of the test road in pixels with its edges, the colours in MOST of the columns); `empty` is the picture without the road."""
    pixels, seen = 0, {}
    for x in COLUMNS:
        column = [at(frame, x, y) for y in range(ABOVE) if at(frame, x, y) != at(empty, x, y)]
        pixels += len(column)
        for name in {colour(rgb) for rgb in column} - {None}:
            seen[name] = seen.get(name, 0) + 1
    return pixels / len(COLUMNS), sorted(name for name, n in seen.items() if n >= MOST * len(COLUMNS))


def judge_colours(pictures: Dict[str, Dict[str, Frame]]) -> List[Tuple[bool, str]]:
    """(holds, sentence) for the pictures of COLOUR_DISCS."""
    out = []

    def same(views: Sequence[str], a: str, b: str) -> None:
        for v in views:
            n = changed(pictures[a][v], pictures[b][v])["pixels"]
            out.append((not n, f"{v}: {n} pixels differ between {a} and {b}, expected none"))

    def differ(views: Sequence[str], a: str, b: str) -> None:
        for v in views:
            n = changed(pictures[a][v], pictures[b][v])["pixels"]
            out.append((n > 0, f"{v}: {n} pixels differ between {a} and {b}"))

    def drawn_as(view: str, name: str, wanted: Collection[str]) -> float:
        width, seen = cross_section(pictures[name][view], pictures["nothing"][view])
        out.append((set(seen) == set(wanted), f"{view}: {name} is {' and '.join(seen) or 'not drawn in one colour'}, {width:.1f} pixels wide"))
        return width

    for v in FINE:                               # colour and width by class; at 500 m the red edges of a motorway are mixed with what is beside them
        edges = {RED} if v != "500 m" else set()
        wide = [drawn_as(v, f"class {c}", {COLOUR_OF[c]} | (edges if c == 0 else set())) for c in range(7)]
        slip = drawn_as(v, "a slip road of class 0", {RED})
        out.append((wide[0] > wide[1] == wide[2] > wide[3] >= wide[4] == wide[5] >= wide[6] and slip <= wide[1],
                    f"{v}: class 0 is the widest, 1 and 2 are equal and wider than 3, which is no narrower than 4 and 5; 6 and the slip road are no wider than these and 1"))
    same(FINE, "class 4", "class 5")

    for c in range(3):                           # from 1 km up only the line counts
        same(COARSE_VIEWS, f"class {c}", f"class 4 with the line of class {c}")
        differ(COARSE_VIEWS, f"class {c}", "nothing")
        same(COARSE_VIEWS, f"class {c} without a line", "nothing")
    for a, b in ((0, 1), (1, 2), (0, 2)):
        differ(COARSE_VIEWS, f"class {a}", f"class {b}")
    for c in (3, 4, 5, 6):
        same(COARSE_VIEWS, f"class {c}", "nothing")

    for c in (0, 1):                             # at 100 to 500 m the classes 0 and 1 are the line, and only the line
        same(FINE, f"class {c} without a line", "nothing")
        for v in FINE:
            drawn_as(v, f"class 4 with the line of class {c}", {COLOUR_OF[c]} | ({RED} if c == 0 and v != "500 m" else set()))
    same(FINE, "ring without a line", "nothing")
    differ(FINE, "ring", "nothing")
    points = [pixel("map_100m", CENTRE, *invented_map.lonlat(p)) for p in invented_map.RING_POINTS]
    near = range(-OFF, OFF + 1)
    red = sum(any(colour(at(pictures["ring"]["100 m"], x + dx, y + dy)) == RED for dx in near for dy in near) for x, y in points)
    out.append((red == len(points), f"100 m: the ring of class 1 with its line is red at {red} of {len(points)} points"))
    same(FINE, "class 2 without a line", "class 2")                              # the others are the street
    same(FINE, "class 4 with the line of class 2", "class 4")
    return out


def build_classes(constants, path: Path, in_tiles: MainRoads, as_lines: MainRoads) -> str:
    """A disc of CLASSES whose street tiles and scale layers are of two different maps. What it holds, read back; NotBuilt when that is not
    what was asked for."""
    from carin.osm.ground import GroundRules, draw_ground                        # imports shapely
    try:
        found, lines = (read_extract(invented_map.elements(invented_map.classes(*m))) for m in (in_tiles, as_lines))
        grid = grid_for(found.graph.extent())
        drawn = draw_ground(lines.ground, lines.places, lines.graph, (grid.x0, grid.y0, grid.side), PLACE.country_id, rules=GroundRules())
        data = build_database(found.graph, constants, PLACE, grid=grid, area_layers=drawn.layers, coarse_level=False).data
        path.write_bytes(build_image(data, constants, PLACE.name, default_cd_id(data)))
    except (ValueError, TileError) as e:
        raise NotBuilt(f"the image cannot be built: {e}") from None
    text = contents(path, expected_types(CLASSES, ()))
    streets, drawn_lines = classes_of(path)
    road_class = lambda c: 0 if c == invented_map.SLIP else c
    wanted = {(road_class(c), ring) for ring, c in enumerate(in_tiles) if c is not None}, {road_class(c) for c in as_lines if c is not None}
    if streets != wanted[0] or any(found != wanted[1] for found in drawn_lines.values()):
        raise NotBuilt(f"the disc has streets {streets} and lines {drawn_lines}, not {wanted}")
    return text


def classes_of(path: Path) -> Tuple[set, Dict[int, set]]:
    """({(road class, is a roundabout)} of the streets without a name, {block type: road classes of the lines} for 0x16 and 0x15)."""
    image = IsoImage(str(path))
    try:
        volume = CarinVolume(image)
        streets: set = set()
        lines: Dict[int, set] = {0x16: set(), 0x15: set()}
        for block in list(volume.walk()):
            if block.type == 0x00:
                tile = Tile00.parse(volume.block(block.sector).payload, volume.layout, volume.sector_size)
                streets |= {(s.raw[0x10] & 0x0F, int(s.raw[0x11] & 0x0F == 6)) for s in tile.segs if not tile.passive[2][s.name][0]}
            elif block.type in lines:
                lines[block.type] |= {LINE_CLASS[category] for category, _ in records(volume.block(block.sector).payload)[1]}
    finally:
        image.close()
    return streets, lines


def colours(donor: Path, fw, work: Path) -> int:
    constants = donor_constants(donor)
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        flash = make_flash(fw, work, "en", CENTRE)
        images = {name: Path(folder) / f"{number}.iso" for number, name in enumerate(COLOUR_DISCS)}
        for name, image in images.items():
            print(f"INFO {name}: blocks {build_classes(constants, image, *COLOUR_DISCS[name])}", flush=True)
        with ThreadPoolExecutor(AT_ONCE) as pool:
            results = dict(zip(images, pool.map(lambda image: maps(fw, flash, image, image.with_suffix("")), images.values())))
    return verdict(judge_colours({name: pictures for name, (pictures, _) in results.items()}), [n for _, n in results.values()])


# ---------------------------------------------------------------- "edges"
ONE_EACH, COMES_BACK, ONE_FOR_BOTH = "an edge node each", "one edge node, its chain a ring", "one edge node, its chain ends with 0"
EDGE_DISCS = {ONE_EACH: (False, False), COMES_BACK: (True, True), ONE_FOR_BOTH: (True, False)}       # name: both roads are cut at one point, the chain there comes back
SAME_TRIP = 1500                                 # metres between the distance shown, in whole kilometres, and the length of the way


def shared_edge_nodes(path: Path, close: bool) -> int:
    """How many edge nodes of the road tiles have two segments or more; with `close` the last one of each names the first as the next, as this
    repository wrote it until it read the chains of the CDs again."""
    image, data, found = IsoImage(str(path)), bytearray(path.read_bytes()), 0
    try:
        volume = CarinVolume(image)
        for block in list(volume.walk()):
            if block.type not in (0x00, COARSE):
                continue
            tile = Tile00.parse(volume.block(block.sector).payload, volume.layout, volume.sector_size)
            shared = [n for n in tile.nodes6 if len(tile.members(n)) > 1]
            found += len(shared)
            for node in shared if close else ():
                _, _, end, last = tile.members(node)[-1]
                setattr(last, "nxt_" + end, node.first)
            at, built = (volume.parts[0].lba + block.sector) * volume.sector_size, tile.build()
            data[at:at + len(built)] = built
    finally:
        image.close()
    path.write_bytes(data)
    return found


def trip(fw, flash: Path, disc: Path, log: Path) -> Tuple[Optional[float], int]:
    """(metres to Badger Row as the guidance page shows them once they have not changed for 20 s, None without a route; processor exceptions)."""
    with Navigator(fw, flash, disc=disc, gps=invented_map.lonlat(invented_map.EDGE_CAR)[::-1], log_dir=log) as unit:
        unit.boot_to_menu()
        unit.open_navigation()
        unit.enter_destination("TESTHAM", "BADGER ROW", "UNITED KINGDOM")
        route = unit.start_guidance(timeout=120_000, stable=20_000)
    return route.remaining_m if route.found else None, count_traps(log / "console.txt")


def judge_edges(trips: Mapping[str, Optional[float]]) -> List[Tuple[bool, str]]:
    """(holds, sentence) for the distances on EDGE_DISCS."""
    def check(name: str, way: float, what: str, want: bool = True) -> Tuple[bool, str]:
        shown = trips[name]
        text = "no route" if shown is None else f"a route of {shown / 1000:g} km"
        return (shown is not None and abs(shown - way) <= SAME_TRIP) == want, f"{name}: {text}; {what}, {way / 1000:.0f} km"

    return [check(ONE_EACH, invented_map.WAY_ROUND, "expected the only way there is"),
            check(COMES_BACK, invented_map.WAY_ROUND, "expected none, or another than the only way there is", False),
            check(ONE_FOR_BOTH, invented_map.SHORT_CUT, "expected the way with the turn that does not exist")]


def edges(donor: Path, fw, work: Path) -> int:
    constants = donor_constants(donor)
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        flash = make_flash(fw, work, "en", invented_map.lonlat(invented_map.EDGE_CAR)[::-1])
        results = {}
        for number, (name, (shared, ring)) in enumerate(EDGE_DISCS.items()):
            image = Path(folder) / f"{number}.iso"
            print(f"INFO {name}: blocks {build_invented(constants, image, EDGE, shared_cuts=shared)}", flush=True)
            nodes = shared_edge_nodes(image, ring)
            if bool(nodes) != shared:
                raise NotBuilt(f"{nodes} edge nodes of the disc have two segments on a side")
            results[name] = trip(fw, flash, image, Path(folder) / str(number))
    return verdict(judge_edges({name: shown for name, (shown, _) in results.items()}), [n for _, n in results.values()])


# ---------------------------------------------------------------- a tool with the disc
def tool_options(options: Sequence[str], tracks: Mapping[str, Path]) -> List[str]:
    """The options with the name of a track replaced by its file, and with the position when they name none."""
    out = [str(tracks[value]) if value in tracks and before == "--track" else value for before, value in zip(["", *options], options)]
    if not any(o.split("=")[0] in ("--pos", "--track") for o in out):
        out = ["--pos", "%r,%r" % CENTRE, *out]
    return out


def with_tool(donor: Path, tool: str, options: Sequence[str], work: Path, name: str = ROADS, without: Collection[str] = ()) -> int:
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        image = Path(folder) / "invented.iso"
        constants = donor_constants(donor)
        print(f"INFO blocks {build(constants, image) if name == ROADS else build_invented(constants, image, name, without)}", flush=True)
        tracks = {"TRACK": [lonlat(n) for n in WAY_TO_WALRUS], **{key: [invented_map.lonlat(p) for p in way] for key, way in TO_DUNLIN.items()}}
        for key, way in tracks.items():
            (Path(folder) / f"{key}.txt").write_text("".join("%.7f,%.7f\n" % p[::-1] for p in way))
        options = tool_options(options, {key: Path(folder) / f"{key}.txt" for key in tracks})
        return unit_disc.main([str(image), *options]) if tool == "unit_disc.py" else unit_tool.main([tool, str(image), *options])


def parse_map(argv: Sequence[str]) -> Tuple[str, List[str], List[str]]:
    """(map, things left out, the rest) of what follows the donor; ValueError for an unknown map or thing."""
    rest, name, without = list(argv), ROADS, []
    while len(rest) > 1 and rest[0] in ("--map", "--without"):
        option, value = rest.pop(0), rest.pop(0)
        if value not in (invented_map.MAPS if option == "--map" else THINGS):
            raise ValueError(f"{option} {value}")
        if option == "--map":
            name = value
        else:
            without.append(value)
    if without and name == ROADS:
        raise ValueError("--without goes with --map")
    return name, without, rest


def main(argv: Sequence[str]) -> int:
    usage = (f"usage: osm_disc.py DONOR {DRAWN} | DONOR --map {FULL} {GROUND_DRAWN} | DONOR --map {POINTS} {SYMBOLS} | DONOR --map {CLASSES} {COLOURS} | DONOR --map {EDGE} {EDGES} | "
             f"DONOR [--map {'|'.join(invented_map.MAPS)} [--without THING]...] {'|'.join(TOOLS)} OPTIONS (at least one --expect)\n"
             f"THING: {', '.join(THINGS)}")
    try:
        name, without, rest = parse_map(argv[1:])
    except ValueError as e:
        print(f"{e}\n{usage}", file=sys.stderr)
        return USAGE
    pictures = {(DRAWN,): (drawn, ROADS), (GROUND_DRAWN,): (ground, FULL), (SYMBOLS,): (symbols, POINTS),
                (COLOURS,): (colours, CLASSES), (EDGES,): (edges, EDGE)}.get(tuple(rest))
    if not (pictures and pictures[1] == name and not without or rest and rest[0] in TOOLS and any(o.startswith("--expect") for o in rest[1:])):
        print(usage, file=sys.stderr)
        return USAGE
    work = unit_disc.work_dir(None)
    try:
        donor = unit_disc.find_image(argv[0])
        if donor is None:
            raise CannotRun("a donor disc is needed")
        fw = unit_disc.prepare(work, unit_disc.update_cd(None))
        return pictures[0](donor, fw, work) if pictures else with_tool(donor, rest[0], rest[1:], work, name, without)
    except CannotRun as e:
        print(f"CANNOT RUN: {e}")
        return CANNOT_RUN
    except (NotBuilt, OSError, ValueError, struct.error, EmulatorError) as e:
        print(f"ERROR {e}; this says nothing about the software")
        return ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
