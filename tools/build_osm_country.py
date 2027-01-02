#!/usr/bin/env python3
"""Build a CARiN map CD image from OpenStreetMap in cells, for a map that is too large for one process.

    python tools/build_osm_country.py all WORK MAP.osm.pbf --box W,S,E,N --donor DONOR.img --out MAP.iso [--jobs N] [--cd-id N] [--timing]
        [--cuts FOLDER] [--tile W,H] [--cell-side N] [--margin M] [--grid X0,Y0,SIDE] [the options of tools/build_osm_disc.py that say what the map is]

does all steps, each by a process of its own, N cells at a time. Or one step at a time:

    python tools/build_osm_country.py job WORK MAP.osm.pbf --box W,S,E,N --donor DONOR.img [the other options about the map]
    python tools/build_osm_country.py list WORK
    python tools/build_osm_country.py cut WORK              with --cuts: a file with map data for every cell
    python tools/build_osm_country.py cell WORK CELL        for every cell
    python tools/build_osm_country.py ground WORK [--jobs N]
    python tools/build_osm_country.py join WORK
    python tools/build_osm_country.py link WORK CELL        for every cell
    python tools/build_osm_country.py image WORK --out MAP.iso [--cd-id N]
    python tools/build_osm_country.py report WORK

`job` writes the folder WORK: all options, what is taken from the donor, and the table of the whole map, by which a cell is judged as the map in one
piece would be. This goes through the file of the whole map four times and keeps of it what the table needs. `list` prints the names of the cells. `cell` makes the street
tiles of one cell and tables about them. `ground` draws the areas, railways, rivers and main roads of all scales; for this step the map is still one piece, and is read once more. `join` puts the tables of the cells together: where each block is
on the disc, the coarse road level, the lists for destination entry and of points of interest. `link` writes the links between the street tiles of one cell and those around
them. `image` puts all blocks together. `report` says what is on the map, as far as it is known without all street tiles.

A cell reads nothing of the others, and `link` only finished files, so as many can run at a time as there is memory for, in any order:

    python tools/build_osm_country.py list WORK | xargs -P 2 -n 1 python tools/build_osm_country.py cell WORK

What is finished is not made again, unless what it is made from has changed: map data, options, tables, the program, or the files of an earlier step. So after a fault, or with
another option, the same line once more does what is missing. Do not run two of them in one folder at a time.

The image is that of tools/build_osm_disc.py for the same box, byte for byte, when that map has tiles of the same size. Here the size does not change by itself: a tile that is
too large is an error, and --tile gives the job smaller ones.

MAP is a file in PBF with all of the map, cut as carin/osm/pbf.py says. Without --cuts every cell looks through all of MAP, so a large map needs them. FOLDER then has a
file CELL.osm.pbf for each cell, cut out of MAP with the same command and a box some 7 km larger than the cell. `cut`, and `all` after the job, makes those that are missing, with
the command osmium (package osmium-tool) and 4 GB of memory; files that you put there yourself stay, and have to be from the
same map data. One that was cut closer than the cell reads is an error.

Such images were run in the emulator only; nothing was tried on a real unit.
What is written in WORK holds some bytes of the donor and map data (c) OpenStreetMap contributors, ODbL 1.0: it is for private use, like the image. What this
program reads back it must have written itself: some of the files are pickles, which can run code.
"""
from __future__ import annotations

import argparse
import gc
import sys
from collections import Counter
from pathlib import Path
from typing import Iterator, List, NamedTuple, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from carin.osm import join, timing  # noqa: E402
from carin.osm.country import CELL_SIDE, MARGIN, POI_TABLE, Job, Source, cut_cells, load_job, load_shared, run_cell, start  # noqa: E402
from carin.osm.cuts import by_hand  # noqa: E402
from carin.osm.jobs import JobLost, apart, each_apart  # noqa: E402
from carin.osm.pois import read_poi_table  # noqa: E402
from carin.osm.streets import Place, TileGrid, grid_for  # noqa: E402
from carin.parser.cf1.tile00 import TileError  # noqa: E402
from carin.parser.iso import CarinVolume, open_image  # noqa: E402
from carin.serializer.database import DonorConstants, donor_categories, read_constants  # noqa: E402
from tools.build_osm_disc import COUNTRY_ID_OF, MOST_IDS, add_map_options, amount, bare_edge, counted, ground_lines, ground_options, in_pbf  # noqa: E402


def whole_numbers(count: int, what: str):
    def read(text: str) -> tuple:
        try:
            found = tuple(map(int, text.split(",")))
        except ValueError:
            found = ()
        if len(found) != count:
            raise argparse.ArgumentTypeError(f"{text!r} is not {what} in CARIN units")
        return found
    return read


def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)

    def command(name: str, what: str) -> argparse.ArgumentParser:
        found = commands.add_parser(name, help=what)
        found.add_argument("work", type=Path, metavar="WORK")
        return found
    everything, job = command("all", "do all steps"), command("job", "write the work folder")
    for wanted in (everything, job):
        wanted.add_argument("osm", type=Path, metavar="MAP.osm.pbf", help="a file in PBF with all of the map")
        wanted.add_argument("--donor", type=Path, required=True, help="image of a 2013/14 BMW CD, read for constants only")
        wanted.add_argument("--cuts", type=Path, metavar="FOLDER", help="has a file CELL.osm.pbf for each cell, or gets it from `cut` (default: each cell reads all of MAP)")
        wanted.add_argument("--tile", type=whole_numbers(2, "W,H"), default=(TileGrid.width, TileGrid.height), metavar="W,H",
                            help=f"size of all street tiles in CARIN units (default {TileGrid.width},{TileGrid.height})")
        wanted.add_argument("--grid", type=whole_numbers(3, "X0,Y0,SIDE"), metavar="X0,Y0,SIDE",
                            help="the square of the map in CARIN units, from whose corner tiles and cells are counted (default: as tools/build_osm_disc.py takes it for the box)")
        wanted.add_argument("--cell-side", type=int, default=CELL_SIDE, metavar="N", help="side of a cell in CARIN units (default %(default)s)")
        wanted.add_argument("--margin", type=amount, default=MARGIN, metavar="M", help="metres that a cell reads around its square (default %(default)g)")
        add_map_options(wanted)
    command("list", "print the names of the cells")
    cell, ground, joining = command("cell", "make the files of one cell"), command("ground", "draw the ground of the whole map"), command("join", "put the tables of the cells together")
    cutting = command("cut", "cut the map into a file for each cell")
    linking, image = command("link", "finish the street tiles of one cell"), command("image", "write the image")
    command("report", "say what is on the map")
    for wanted in (cell, linking):
        wanted.add_argument("name", metavar="CELL")
    for wanted in (everything, ground):
        wanted.add_argument("--jobs", type=int, default=1, metavar="N",
                            help="how many processes work at a time, each with memory of its own; those of the ground on Linux only (default %(default)s)")
    for wanted in (everything, image):
        wanted.add_argument("--out", type=Path, required=True, metavar="MAP.iso", help="the image to write")
        wanted.add_argument("--cd-id", type=int, metavar="N", help="CD-ID in /BIBLIOGR, up to five digits, not the donor's (default: 90000-99999, from the content)")
    for wanted in (everything, job, cutting, cell, ground, joining, linking, image):
        wanted.add_argument("--timing", action="store_true", help="print how many seconds and how much memory every stage took" if wanted is not everything else
                            "print how many seconds and how much memory every process took")
    a = p.parse_args(argv)
    if a.command in ("all", "job"):
        if a.box is None:
            p.error("--box: a map in cells needs one")
        if not in_pbf(a.osm):
            p.error(f"{a.osm}: a map in cells is read from a file in PBF")
    if "jobs" in a and a.jobs < 1:
        p.error("--jobs: one process at least")
    return a


# ------------------------------------------------------------------ the steps, each says what it did
class Begun(NamedTuple):
    """What `start` is called with."""
    work: Path
    job: Job
    constants: DonorConstants
    table: Optional[Path]


def begin(a: argparse.Namespace) -> Begun:
    timing.stage("donor")
    west, south, east, north = a.box
    image = open_image(str(a.donor))
    try:
        constants = read_constants(CarinVolume(image), (west + east) / 2, (south + north) / 2)
    finally:
        image.close()
    table = None if "pois" in a.without else a.poi_table
    if table:
        read_poi_table(table).refuse_unknown(donor_categories(constants))
    timing.stage("sha256 of the map data")
    job = Job(source=Source.of(a.osm), box=a.box, grid=_grid(a),
              place=Place(a.place, a.region, a.country, COUNTRY_ID_OF[a.country_code]), cuts=str(a.cuts.resolve()) if a.cuts else None, cell_side=a.cell_side,
              margin=a.margin, centre=a.centre and (a.centre[1], a.centre[0]), without=tuple(sorted(set(a.without))), tertiary=a.tertiary,
              road_tolerance=a.road_tolerance, ground=ground_options(a))
    return Begun(a.work, job, constants, table)


def _grid(a: argparse.Namespace) -> TileGrid:
    """The one asked for, or over the square that tools/build_osm_disc.py takes for the same box."""
    usual = grid_for(a.box)
    return TileGrid(*(a.grid or (usual.x0, usual.y0, usual.side)), *a.tile)


def about_job(begun: Begun, made: bool) -> List[str]:
    grid, cells = begun.job.grid, begun.job.cells()
    return ["taken from the donor:", *(f"  {line}" for line in begun.constants.taken),
            f"grid: corner {grid.x0},{grid.y0}, side {grid.side}, street tiles of {grid.width} x {grid.height} units",
            f"table of the whole map: {'made' if made else 'there already'}", f"cells: {len(cells)}, {' '.join(cells)}"]


def start_job(*begun: object) -> bool:
    return start(*begun)[1]


def make_cuts(work: Path) -> Iterator[str]:
    files = Counter()
    for done in cut_cells(work):
        files[done.part] += 1
        what = f"a part with {len(done.names)} cells, to cut them out of" if done.part else f"cell {done.names[0]}"
        yield f"cut: {what}: {done.seconds:.1f} s, {done.size / 1e6:.1f} MB"
    yield f"cut: {files[False]} files for cells, {files[True]} parts in between" if files else "cut: there already"
    job = load_job(work)
    others = by_hand(job.cuts, job.cells())
    if others:
        yield f"cut: {len(others)} files were put there by hand. A street that is missing in them is missing on the disc, so they have to be from the same map data: {' '.join(others)}"


def make_cell(work: Path, name: str) -> List[str]:
    tables = run_cell(work, name)
    if tables is None:
        return [f"cell {name}: there already"]
    c = tables.counts
    return [f"cell {name}: {c['tiles']} street tiles, {c['segments']} segments, {sum(c['metres_by_class'].values()) / 1000:.1f} km, {len(tables.runs)} runs of named streets, "
            f"{len(tables.pois.tied)} points of interest, {len(tables.edges)} edge nodes at its border" if c["tiles"] else f"cell {name}: no roads"]


def make_ground(work: Path, jobs: int) -> List[str]:
    made = join.draw(work, jobs)
    return ["ground: there already" if made is None else "ground: drawn" if made["drawn"] else "ground: none, the main roads alone"]


def make_join(work: Path) -> List[str]:
    made = join.join(work)
    return ["join: there already"] if made is None else [f"join: {made['counts']['tiles']} street tiles, {made['coarse']['tiles']} coarse tiles, {made['towns']} towns and districts, "
                                                         f"{sum(made['pois'].values())} points of interest"]


def make_links(work: Path, name: str) -> List[str]:
    blocks = join.link(work, name)
    return [f"links of cell {name}: {'there already' if blocks is None else f'{blocks} blocks'}"]


def make_image(work: Path, out: Path, cd_id: Optional[int]) -> List[str]:
    image, new = join.write_image(work, out, cd_id)
    return [*([] if new else ["image: there already"]), f"/CARINDB: sha256 {image.carindb}", f"{image.path}: {image.size} bytes, CD-ID {image.cd_id}, sha256 {image.sha256}"]


def make_all(a: argparse.Namespace) -> Iterator[str]:
    """All steps. Each is a process of its own: what one of them had in memory is not in the way of the next."""
    def told(lines: Sequence[str], stages: Sequence[timing.Stage]) -> Iterator[str]:
        yield from lines
        if a.timing:
            peaks = [s.peak for s in stages if s.peak is not None]
            yield f"  time: {stages[-1].ended - stages[0].began:.1f} s" + (f", at most {max(peaks) / 2 ** 20:.0f} MB" if peaks else "")

    begun = begin(a)
    made, stages = apart(start_job, *begun)
    yield from told(about_job(begun, made), stages)
    if a.cuts:
        yield from make_cuts(a.work)
    names = begun.job.cells()
    for steps in ([(make_cell, a.work, name) for name in names], [(make_ground, a.work, a.jobs)], [(make_join, a.work)], [(make_links, a.work, name) for name in names],
                  [(make_image, a.work, a.out, a.cd_id)]):
        for _, lines, stages in each_apart(steps, a.jobs):
            yield from told(lines, stages)
    yield from report(a.work)


# ------------------------------------------------------------------ what is on the map
def report(work: Path) -> List[str]:
    """The main lines of what tools/build_osm_disc.py says of a map. A country has too many towns and streets to name them all."""
    job = load_job(work)
    (national, _), found, ground = load_shared(work, job), join.load_report(work, "join"), join.load_report(work, "ground")
    c, coarse, km = found["counts"], found["coarse"], sum(found["counts"]["metres_by_class"].values()) / 1000
    some = lambda names: f"{', '.join(names[:MOST_IDS])}{' ...' if len(names) > MOST_IDS else ''}"
    out = [f"area: {','.join(f'{v:.4f}' for v in found['bounds'])} (W,S,E,N)",
           f"total: {c['tiles']} street tiles, at most {found['largest']} bytes; {c['segments']} segments, {c['restricted']} of them in private or gated streets, {c['connectors']} in service "
           "roads that join a street to the rest",
           f"road classes: {', '.join(f'{road_class}: {metres / 1000:.1f} km' for road_class, metres in sorted(c['metres_by_class'].items()))}",
           f"shape points of the roads: {c['points_drawn']} of {c['points']}, {c['points_drawn'] / max(km, 0.001):.1f} per km"]
    if c["names_without_letters"]:
        out.append(f"note: {len(c['names_without_letters'])} street names have no letter that the disc can store; these streets are on it without a name")
    if c["walkways"]:
        out.append(f"pedestrian streets: {c['walkway_metres'] / 1000:.1f} km in {c['walkways']} segments, {len(c['walkway_names'])} names; no route leads through one")
    out.append(f"coarse road level 0x03: {coarse['tiles']} tiles, {coarse['segments']} segments, {coarse['metres'] / 1000:.0f} km, {coarse['nodes']} nodes, {coarse['turns']} entries for turns and "
               f"barriers, at most {coarse['largest']} bytes" if coarse["tiles"] else f"note: no coarse road level 0x03, {coarse['left_out']}")
    out.append(f"destinations: {found['towns']} towns and districts, {found['towns'] - found['with_a_place']} of them without a place of that name on the map; {found['entries']} streets in their lists, "
               f"{found['links']} links" + (f"; {found['links_left_out']} links more had no room" if found["links_left_out"] else ""))
    out.append(f"house numbers: {c['numbered']} segments in {found['streets_numbered']} of {found['streets']} streets")
    if c["rules"] or national.rules_left_out:
        out.append(f"turn restrictions: {counted(national.rules[relation] for relation in c['rules'])}; {c['ban_entries']} entries on the disc; "
                   f"{counted(reason for _, reason in national.rules_left_out)} left out")
    out.append(f"closed barriers: {c['closed_entries']} entries on the disc")
    out += [f"note: {n} entries for turns and barriers left out, {reason}" for reason, n in Counter(reason for _, reason in c["entries_left_out"]).items()]
    if ground["drawn"]:
        edge = bare_edge(job.grid, ground["extent"])
        out += ground_lines(ground["areas"], ground["lines"], [], ground["greens"], ground["left_out"], ground["others_left_out"], edge)
        out += [f"note: parts of areas left out, {fault}: {n}" for fault, n in Counter(fault for _, fault in ground["faults"]).items()]
    if job.poi_table:
        names = read_poi_table(Path(work) / POI_TABLE).names
        out.append(f"points of interest: {sum(found['pois'].values())} in {len(found['pois'])} categories, {found['pois_national']} of them in the lists of the country too")
        out += [f"  {code} {names[int(code)]}: {n}" for code, n in sorted(found["pois"].items(), key=lambda entry: int(entry[0]))]
        out += [f"note: {n} points of interest left out, {reason}" for reason, n in found["pois_left_out"].items()]
    for whole, what in ((True, "not joined to the rest of the map"), (False, "partly not joined to the rest of the map")):
        streets = [street for street, all_of_it in found["cut_off"].items() if all_of_it == whole]
        if streets:
            out.append(f"note: {what}, {len(streets)} streets: {some(streets)}")
    if national.notes:
        out.append(f"note: in the map data, {', '.join(f'{n} {what}' for what, n in national.notes.items())}")
    return out


def steps(a: argparse.Namespace) -> Iterator[str]:
    """What the command says."""
    if a.command == "all":
        yield from make_all(a)
    elif a.command == "job":
        begun = begin(a)
        yield from about_job(begun, start_job(*begun))
    else:
        yield from {"list": lambda: load_job(a.work).cells(), "cut": lambda: make_cuts(a.work), "cell": lambda: make_cell(a.work, a.name), "ground": lambda: make_ground(a.work, a.jobs), "join": lambda: make_join(a.work),
                    "link": lambda: make_links(a.work, a.name), "image": lambda: make_image(a.work, a.out, a.cd_id), "report": lambda: report(a.work)}[a.command]()


def main(argv: Optional[List[str]] = None) -> int:
    """Without Python's search for cyclic garbage, like tools/build_osm_disc.py."""
    a = parse_args(argv)
    searching = gc.isenabled()
    gc.disable()
    try:
        timed = a.command != "all" and getattr(a, "timing", False)
        if timed:
            timing.watch()
        for line in steps(a):
            print(line, flush=True)
        for line in timing.report() if timed else ():
            print(line)
    except ModuleNotFoundError as e:
        if e.name != "shapely":
            raise
        print("error: the ground needs the package shapely; install it or make the job --without ground", file=sys.stderr)
        return 1
    except (OSError, ValueError, TileError, JobLost) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        if searching:
            gc.enable()
    return 0


if __name__ == "__main__":
    sys.exit(main())
