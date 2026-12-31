#!/usr/bin/env python3
"""Evidence check: build a small map disc from an invented road network, and see what the V32 software does with it in the emulator.

    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img unit_disc.py --expect accepted --expect-map yes
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img trace_disc.py --expect "map=12 07 08 09 00 0B 08 09 16 0A"
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img drive_route.py --country "UNITED KINGDOM" --town TESTHAM \\
        --street "WALRUS WAY" --track TRACK --streets --expect result=driven
    python evidence/checks/osm_disc.py dataset/GBR_IR_13_14.img drawn

The first argument is the donor: a 2013/14 BMW CD (DB-REL 34), read for constants only, as tools/build_osm_disc.py does. The
image is made in the work directory by the code of that tool (carin/osm, carin/serializer) and removed afterwards. Its roads
are NODES and WAYS below: 13 made-up roads around CENTRE, a place in the North Sea, so no road, name or position on
the map can come from the donor or from OpenStreetMap. Before anything runs, the image is read back: it must hold blocks of the
types in TYPES and no other, all plain (COMPRESSION_FLAG 0), and a 0x13 block of zeros behind its header.

What comes next:
  unit_disc.py, trace_disc.py, drive_route.py   that program with the image; the options go to it as they are, at least one
                 --expect among them. Without --pos and --track the car stands at CENTRE. TRACK as the value of --track is a file with
                 the way WAY_TO_WALRUS: Mill Street, Quarry Highway, Walrus Way
  drawn          boots three discs: the network; one in which Zebra Road is called Lemur Road and Harbour Road is missing; one
                 without Ferret Close. The maps must differ where that street lies and nowhere else, see judge()

Exit codes, as in unit_disc.py and unit_tool.py: 0 every expectation holds, 1 one does not, 2 usage, 3 an error, also when the image cannot be
built or is not made of the blocks named above: that says nothing about the software. 77 the check cannot run here (not
Linux, mk4emu not installed, no compiler, no update CD, no donor). A result is "run in the emulator", never "run on a unit".
"""

from __future__ import annotations

import math
import struct
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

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
from carin.osm.disc import build_database, build_image, default_cd_id  # noqa: E402
from carin.osm.graph import build_graph  # noqa: E402
from carin.osm.streets import Place  # noqa: E402
from carin.parser.cf1.tile00 import TileError  # noqa: E402
from carin.parser.iso import CarinVolume, IsoImage  # noqa: E402
from carin.serializer.database import read_constants  # noqa: E402
from run_disc import count_traps  # noqa: E402
from trace_disc import change_scale  # noqa: E402
from unit_flash import make_flash  # noqa: E402

# ---------------------------------------------------------------- the invented network
CENTRE = (54.0, 2.0)                             # lat, lon: open sea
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
DRAWN, TRACK = "drawn", "TRACK"


def lonlat(node: int) -> Tuple[float, float]:
    east, north = NODES[node]
    return CENTRE[1] + east / (111320 * math.cos(math.radians(CENTRE[0]))), CENTRE[0] + north / 111200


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


def contents(path: Path) -> str:
    """The blocks of the image, "0x00 x 6, 0x07 x 1, ..."; NotBuilt when they are not those of TYPES, all plain."""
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
    if tuple(count) != TYPES or not whole:
        raise NotBuilt(f"the image has blocks {text}; the claims are about {' '.join('%#04x' % t for t in TYPES)}")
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


def maps(fw, flash: Path, disc: Path, log: Path) -> Tuple[Dict[str, Frame], int]:
    """The pictures of VIEWS and the number of processor exceptions."""
    out: Dict[str, Frame] = {}
    with Unit(fw, flash, disc=disc, gps=CENTRE, log_dir=log) as unit:
        unit.boot_to_menu()
        unit.open_navigation()
        out[VIEWS[0][0]] = unit.open_map()
        for name, detents in VIEWS[1:]:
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
    checks = judge(*(pictures for pictures, _ in results))
    checks.append((not any(n for _, n in results), f"processor exceptions: {', '.join(str(n) for _, n in results)}"))
    for holds, text in checks:
        print("PASS" if holds else "FAIL", text)
    failed = sum(not holds for holds, _ in checks)
    print("SUMMARY", "FAIL" if failed else "PASS", failed, "failed assertions (run in the emulator)")
    return FAILS if failed else HOLDS


# ---------------------------------------------------------------- a tool with the disc
def tool_options(options: Sequence[str], track: Path) -> List[str]:
    """The options with TRACK replaced by the file, and with the position when they name none."""
    out = [str(track) if value == TRACK and before == "--track" else value for before, value in zip(["", *options], options)]
    if not any(o.split("=")[0] in ("--pos", "--track") for o in out):
        out = ["--pos", "%r,%r" % CENTRE, *out]
    return out


def with_tool(donor: Path, tool: str, options: Sequence[str], work: Path) -> int:
    with tempfile.TemporaryDirectory(prefix="osm-", dir=work) as folder:
        image, track = Path(folder) / "invented.iso", Path(folder) / "track.txt"
        print(f"INFO blocks {build(donor_constants(donor), image)}", flush=True)
        track.write_text("".join("%.7f,%.7f\n" % lonlat(n)[::-1] for n in WAY_TO_WALRUS))
        options = tool_options(options, track)
        return unit_disc.main([str(image), *options]) if tool == "unit_disc.py" else unit_tool.main([tool, str(image), *options])


def main(argv: Sequence[str]) -> int:
    usage = f"usage: osm_disc.py DONOR {DRAWN} | DONOR {'|'.join(TOOLS)} OPTIONS (at least one --expect)"
    if len(argv) < 2 or not (argv[1] == DRAWN and len(argv) == 2
                             or argv[1] in TOOLS and any(o.startswith("--expect") for o in argv[2:])):
        print(usage, file=sys.stderr)
        return USAGE
    work = unit_disc.work_dir(None)
    try:
        donor = unit_disc.find_image(argv[0])
        if donor is None:
            raise CannotRun("a donor disc is needed")
        fw = unit_disc.prepare(work, unit_disc.update_cd(None))
        return drawn(donor, fw, work) if argv[1] == DRAWN else with_tool(donor, argv[1], argv[2:], work)
    except CannotRun as e:
        print(f"CANNOT RUN: {e}")
        return CANNOT_RUN
    except (NotBuilt, OSError, ValueError, struct.error, EmulatorError) as e:
        print(f"ERROR {e}; this says nothing about the software")
        return ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
