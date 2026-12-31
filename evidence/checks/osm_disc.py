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

The first argument is the donor: a 2013/14 BMW CD (DB-REL 34), read for constants only, as tools/build_osm_disc.py does. The
image is made in the work directory by the code of that tool (carin/osm, carin/serializer) and removed afterwards. Without
--map its roads are NODES and WAYS below: 13 made-up roads around CENTRE, a place in the North Sea, so no road, name or position on
the map can come from the donor or from OpenStreetMap. Before anything runs, the image is read back: it must hold blocks of the
types in TYPES and no other, all plain (COMPRESSION_FLAG 0), and a 0x13 block of zeros behind its header.

--map takes another made-up map, out of invented_map.py, built as tools/build_osm_disc.py builds the map of an extract: "full" has ground,
two towns, house numbers and a street for every rule about driving; "line" is a road of 36 km, "dense" the same in a grid of streets.
--without THING, repeatable, leaves something out of it: a FEATURE of the build tool, one of invented_map.LEAVE, or "level-marks":
then the street tiles name a distance of FALSE_LEVEL metres to the three coarse road levels instead of "no such level". The image must have the
types that belong to such a map (`expected_types`).

What comes next:
  unit_disc.py, trace_disc.py, drive_route.py   that program with the image; the options go to it as they are, at least one
                 --expect among them. Without --pos and --track the car stands at CENTRE. TRACK as the value of --track is a file with
                 the way WAY_TO_WALRUS: Mill Street, Quarry Highway, Walrus Way
  drawn          boots three discs: the network; one in which Zebra Road is called Lemur Road and Harbour Road is missing; one
                 without Ferret Close. The maps must differ where that street lies and nowhere else, see judge()
  ground         only with --map full: boots six discs, the map and the map without one of GROUND, and compares their pictures, see judge_ground()

Exit codes, as in unit_disc.py and unit_tool.py: 0 every expectation holds, 1 one does not, 2 usage, 3 an error, also when the image cannot be
built or is not made of the blocks named above: that says nothing about the software. 77 the check cannot run here (not
Linux, mk4emu not installed, no compiler, no update CD, no donor). A result is "run in the emulator", never "run on a unit".
"""

from __future__ import annotations

import struct
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Collection, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import unit_disc  # noqa: E402  (puts the repository and tools/unit_emulator on sys.path)
    import unit_tool  # noqa: E402
    from edit_roundtrip import PER_LETTER, Prediction, along, box_around, changed, not_as_predicted, pixel  # noqa: E402
    from unit_disc import CANNOT_RUN, ERROR, FAILS, HOLDS, USAGE, CannotRun  # noqa: E402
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
from carin.osm.streets import Place  # noqa: E402
from carin.parser.cf1.tile00 import TileError  # noqa: E402
from carin.parser.iso import CarinVolume, IsoImage  # noqa: E402
from carin.serializer.database import AREA_LAYERS, LEVEL_WORDS, STREET_WORDS, read_constants  # noqa: E402
from run_disc import count_traps  # noqa: E402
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
    (103, (10, 32, 31, 7), {"highway": "tertiary", "name": "Harbour Road"}),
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
TOOLS = ("unit_disc.py", "trace_disc.py", "drive_route.py")
DRAWN, GROUND_DRAWN, TRACK = "drawn", "ground", "TRACK"
ROADS, FULL = "roads", "full"                    # values of --map; "roads" is the network above
COARSE, NUMBERS = 0x03, 0x04
LEVEL_MARKS, FALSE_LEVEL = "level-marks", 1000
THINGS = (*FEATURES, *invented_map.LEAVE, LEVEL_MARKS)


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
    more = {*TYPES} | ({COARSE} if "coarse" not in without else set())
    if name == FULL:
        more |= ({NUMBERS} if "numbers" not in without else set()) | ({*AREA_LAYERS} if "ground" not in without else set())
    return tuple(sorted(more))


def build_invented(constants, path: Path, name: str, without: Collection[str] = ()) -> str:
    """The same as `build` for a map of invented_map.py, without these THINGS."""
    if LEVEL_MARKS in without:
        words = bytearray(constants.street_words)
        struct.pack_into(">3I", words, LEVEL_WORDS - STREET_WORDS[0], *[FALSE_LEVEL] * 3)
        constants = replace(constants, street_words=bytes(words))
    try:
        found = read_extract(invented_map.elements(invented_map.MAPS[name], [t for t in without if t in invented_map.LEAVE]))
        built = build_map(leave_out(found, without), constants, PLACE, coarse_level="coarse" not in without)
        path.write_bytes(build_image(built.data, constants, PLACE.name, default_cd_id(built.data)))
    except (ValueError, TileError) as e:
        raise NotBuilt(f"the image cannot be built: {e}") from None
    lost = [*found.rules_left_out, *built.placed.left_out]
    if lost:
        raise NotBuilt(f"a rule of the map is not on the disc: {lost}")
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


# ---------------------------------------------------------------- a tool with the disc
def tool_options(options: Sequence[str], track: Path) -> List[str]:
    """The options with TRACK replaced by the file, and with the position when they name none."""
    out = [str(track) if value == TRACK and before == "--track" else value for before, value in zip(["", *options], options)]
    if not any(o.split("=")[0] in ("--pos", "--track") for o in out):
        out = ["--pos", "%r,%r" % CENTRE, *out]
    return out


def with_tool(donor: Path, tool: str, options: Sequence[str], work: Path, name: str = ROADS, without: Collection[str] = ()) -> int:
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        image, track = Path(folder) / "invented.iso", Path(folder) / "track.txt"
        constants = donor_constants(donor)
        print(f"INFO blocks {build(constants, image) if name == ROADS else build_invented(constants, image, name, without)}", flush=True)
        track.write_text("".join("%.7f,%.7f\n" % lonlat(n)[::-1] for n in WAY_TO_WALRUS))
        options = tool_options(options, track)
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
    usage = (f"usage: osm_disc.py DONOR {DRAWN} | DONOR --map {FULL} {GROUND_DRAWN} | "
             f"DONOR [--map {'|'.join(invented_map.MAPS)} [--without THING]...] {'|'.join(TOOLS)} OPTIONS (at least one --expect)\n"
             f"THING: {', '.join(THINGS)}")
    try:
        name, without, rest = parse_map(argv[1:])
    except ValueError as e:
        print(f"{e}\n{usage}", file=sys.stderr)
        return USAGE
    pictures = {(DRAWN,): (drawn, ROADS), (GROUND_DRAWN,): (ground, FULL)}.get(tuple(rest))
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
