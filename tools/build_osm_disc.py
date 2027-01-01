#!/usr/bin/env python3
"""Build a CARiN map CD image from an OpenStreetMap extract.

    python tools/build_osm_disc.py OSM.json --donor DONOR.img --out build/osm_disc/map.iso
        [--box W,S,E,N] [--without FEATURE ...] [--centre LAT,LON] [--cd-id N]
        [--place NAME --region NAME --country NAME] [--poi-table FILE] [--tertiary RULE] [--jobs N] [--timing]
    python tools/build_osm_disc.py OSM.pbf --box W,S,E,N --donor DONOR.img --out build/osm_disc/map.iso

OSM.json is an Overpass answer: that of tools/build_osm_disc.overpassql for a full map, or an extract of roads alone (query in
carin/osm/graph.py). OSM.pbf is a piece of an OpenStreetMap file, some 7 km larger than the box on every side; carin/osm/pbf.py says how to cut
it. That way is for large maps, and needs the package osmium. DONOR is the image of a 2013/14 BMW CD (DB-REL 34, 2048-byte units, e.g. CD-ID 21462). Only constants
that nobody can compute yet are read from it, and the tool prints which; no road, name or map block of it goes on the new
disc.

What the extract holds goes on the disc:
  streets        with names and road numbers; private and gated ones as destinations that no route leads through
  towns          and districts with their streets, for destination entry; a town without a street leads to its centre
  numbers        of houses, where OSM has them. The software replaces one that the disc does not have by one that it has
  restrictions   on turns; those for certain hours only are left out
  barriers       gates and bollards that no route passes
  ground         parks, woods, water, built-up land, railways and place names at all scales. Needs shapely
  coarse         the main roads once more as a coarse road level, for planning long routes. Not on a map without ground, and not when
                 they do not hang together; the tool says so
  pedestrian     pedestrian streets (highway=pedestrian): class 6, closed to cars in both directions, with names and house numbers. A route can end
                 in one, but leads through none. Squares are left out, and what joins no road of the map
  pois           points of interest: petrol stations, car parks, hospitals, restaurants and so on, for the menus and as symbols on the map.
                 Which ones is written in carin/osm/poi_categories.toml; --poi-table takes an edited copy of it. Speed cameras are switched
                 off there: the software has no category for them and gives no warning. Needs Python 3.11, to read the table
Woods, parks and ponds of OpenStreetMap are far more and far finer than on the CDs. The build takes about as many small ones as those
have: --small-parks, --meadows, --pond; the rules are in carin/osm/greens.py.
Its lines have three to five times as many points as those of the CDs, too. Three options say by how many metres a line can move for having
fewer: --road-tolerance for roads (carin/osm/thin.py), --area-tolerance for areas, --outline-tolerance for parks, woods and meadows. 0 gives
the lines of the first maps: every point of a road, and areas thinned only by steps of the map's grid. No junction moves, and length and
direction of a road stay those of the full line.
--old-ground gives the ground as the first maps had it.
The class of a road is that of its OSM highway value: motorway 0, trunk 1, primary 2, secondary 3, local streets 4, and 5 with a limit of
20 mph or less. Only the classes 0 to 2 are on the map from 1 km up. A tertiary road is a main road, class 3 and yellow on the map;
with --tertiary numbered only when OSM has a road number for it (a ref tag), and else a local street.
A map of roads alone has the main roads for the scales from 1 km up, and one town, --place, with all named streets. --without
leaves a feature out.

The tool says what it could not place, and names the streets that no road on the map joins to the rest, as happens at the
edge of an extract; they can still be chosen as a destination, but no road of the map leads to them. Such images were run in the
emulator (tools/unit_emulator) only; nothing was tried on a real unit, and what this text says of the software was seen there. Give the emulator a position inside the map: --pos LAT,LON.

The image is for private use: it holds some bytes of the donor. Its map data is (c) OpenStreetMap contributors, ODbL 1.0;
/COPYRIGH on the disc says so.
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import sys
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import replace
from multiprocessing import get_context
from pathlib import Path
from typing import Callable, Collection, Dict, Iterable, List, Mapping, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from carin.osm.disc import MapDatabase, build_image, build_map, default_cd_id  # noqa: E402
from carin.osm import timing  # noqa: E402
from carin.osm.extract import Ground, MapInput, read_extract  # noqa: E402
from carin.osm.graph import Plane, RoadGraph, stream_elements  # noqa: E402
from carin.osm.jobs import JobLost, can_share, end_with_parent  # noqa: E402
from carin.osm.numbers import NO_NUMBERS  # noqa: E402
from carin.osm.pois import TABLE, PoisFound, PoiTable, read_poi_table  # noqa: E402
from carin.osm.rules import (ALL, CLOSED_BLOCKED, CLOSED_THROUGH, OFF_MAP, PASSABLE, ROAD_END, TERTIARY, TERTIARY_RULES,  # noqa: E402
                             WAY_IN)
from carin.osm.streets import Place, TileGrid, cut_off_streets  # noqa: E402
from carin.osm.thin import FAR_LINES, FAR_OUTLINES, MINOR_RINGS, RING_TOLERANCE, ROAD_TOLERANCE  # noqa: E402
from carin.parser.cf1.tile00 import TileError  # noqa: E402
from carin.parser.countries import COUNTRY_IDS  # noqa: E402
from carin.parser.iso import CarinVolume, open_image, to_wgs84  # noqa: E402
from carin.serializer.database import SECTOR, donor_categories, read_constants  # noqa: E402

COUNTRY_ID_OF = {iso: number for number, iso in COUNTRY_IDS.items()}
FEATURES = ("towns", "numbers", "restrictions", "barriers", "ground", "coarse", "pois", "pedestrian")
OUTCOMES = {                       # of a barrier, in the order in which they are printed
    CLOSED_BLOCKED: "closed, no car passes", CLOSED_THROUGH: "closed, on a road that goes on at both sides",
    WAY_IN: "a way in but not a way through", ROAD_END: "at the end of a road", PASSABLE: "open to cars"}
MOST_IDS = 20                      # OSM ids in a note about points of interest; of more only the number is told
GREEN_BANDS = (1000, 2500, 5000, 10000, 50000)      # m2, the sizes by which green areas are counted
FAR_LAYERS = (0x15, 0x1C, 0x14, 0x1D, 0x1E)            # 2 and 5 km, 10 km, 20 and 50 km, 100 and 200 km, 500 and 1000 km
BARE = 500                         # metres the map square may reach beyond the roads without a word


def box_of(text: str) -> Tuple[float, float, float, float]:
    try:
        west, south, east, north = map(float, text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not W,S,E,N in degrees")
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise argparse.ArgumentTypeError(f"{text!r}: west must be less than east, south less than north")
    return west, south, east, north


def position_of(text: str) -> Tuple[float, float]:
    try:
        lat, lon = map(float, text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not LAT,LON in degrees")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise argparse.ArgumentTypeError(f"{text!r} is not a position on Earth")
    return lat, lon


def amount(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = -1
    if not 0 <= value < float("inf"):
        raise argparse.ArgumentTypeError(f"{text!r} is not a number from 0 up")
    return value


def metres_by_layer(usual: Mapping[int, float], layers: Collection[int]) -> Callable[[str], Dict[int, float]]:
    """For an option such as 15:100,1C:375. A layer that is not named has its `usual` value; 0 alone is 0 for all."""
    def read(text: str) -> Dict[int, float]:
        if text == "0":
            return {}
        out = dict(usual)
        for item in text.split(","):
            layer, _, metres = item.partition(":")
            try:
                out[{f"{t:02X}": t for t in layers}[layer.upper()]] = amount(metres)
            except KeyError:
                raise argparse.ArgumentTypeError(f"{item!r} is not LAYER:METRES with a layer of {', '.join(f'{t:02X}' for t in layers)}")
        return {layer: metres for layer, metres in out.items() if metres}
    return read


def by_layer(metres: Mapping[int, float]) -> str:
    """As the options have it."""
    return ",".join(f"{layer:02X}:{m:g}" for layer, m in metres.items())


def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("osm", type=Path, metavar="OSM.json", help="Overpass JSON with ways and their nodes, or with --box a file in PBF (*.pbf)")
    p.add_argument("--donor", type=Path, required=True, help="image of a 2013/14 BMW CD, read for constants only")
    p.add_argument("--out", type=Path, required=True, help="the image to write")
    p.add_argument("--box", type=box_of, metavar="W,S,E,N",
                   help="write only the street tiles that touch this box, in degrees (default: all of the extract); "
                        "a west below 0 needs the form --box=-0.1,51.4,0.1,51.5")
    p.add_argument("--without", action="append", default=[], choices=FEATURES, metavar="FEATURE",
                   help=f"leave a feature out, repeatable: {', '.join(FEATURES)}. Without towns all streets are in --place; without "
                        "barriers gates and bollards are open, and private streets are ordinary ones")
    p.add_argument("--poi-table", type=Path, default=TABLE, metavar="FILE",
                   help="which objects become points of interest, an edited copy of carin/osm/poi_categories.toml (default: that file). Tags that "
                        "are new in it have to be in the query too, tools/build_osm_disc.overpassql")
    p.add_argument("--road-tolerance", type=amount, default=ROAD_TOLERANCE, metavar="M",
                   help="metres by which the line of a road can move, to have fewer points; roundabouts at most %.0f m. 0: every point of OpenStreetMap "
                        "(default %%(default)g)" % RING_TOLERANCE)
    p.add_argument("--far-line-tolerance", type=metres_by_layer(FAR_LINES, tuple(FAR_LINES)), default=FAR_LINES, metavar="LAYER:M,...",
                   help="metres by which a road or river can move between its junctions on the layers of the far scales: 15 (2 and 5 km), 1C (10), 14 (20 and "
                        "50), 1D (100 and 200). A layer that is not named keeps its default; 0: as fine as the maps before (default "
                        f"{by_layer(FAR_LINES)})")
    p.add_argument("--far-outline-tolerance", type=metres_by_layer(FAR_OUTLINES, FAR_LAYERS), default=FAR_OUTLINES, metavar="LAYER:M,...",
                   help="the same for the outlines of areas, also on 1E (500 and 1000 km). A layer without a value goes by --area-tolerance "
                        f"(default: {by_layer(FAR_OUTLINES) or 'no values'})")
    p.add_argument("--rings", choices=("main", "all"), default="all" if MINOR_RINGS else "main",
                   help="roundabouts at 1 to 5 km: all of the main roads, or only those of trunk roads and motorways; the other roads then end at theirs "
                        "(default %(default)s)")
    p.add_argument("--area-tolerance", type=amount, default=10.0, metavar="M",
                   help="metres by which the outline of an area can move at 1 km and closer, to have fewer corners, more at the coarser scales; 0: as "
                        "fine as the first maps (default %(default)g)")
    p.add_argument("--outline-tolerance", type=amount, metavar="M", help="the same as --area-tolerance for parks, woods and meadows (default: that of --area-tolerance)")
    p.add_argument("--small-parks", choices=("few", "usual", "all"), default="usual",
                   help="small green areas at 1 km and closer. usual: about as many as the CDs have, parks from 300 m2, woods from 1000 m2 in town and "
                        "2500 m2 elsewhere, away from larger ones; few: nothing under 2500 m2; all: from 500 m2, parks from 300 m2, wherever they are. "
                        "Areas of 10000 m2 and more are always there (default %(default)s)")
    p.add_argument("--meadows", choices=("named", "all"), default="all", help="which meadows and heaths are green: all, or those with a name (default %(default)s)")
    p.add_argument("--pond", type=amount, default=300.0, metavar="M2", help="the smallest water at 1 km and closer, in m2 (default %(default)g)")
    p.add_argument("--old-ground", action="store_true", help="the ground of the first maps, whatever the options for areas, parks and ponds above say: every green area from 500 m2, "
                                                             "smaller areas and roads of class 3 at the coarser scales, no roundabouts of main roads")
    p.add_argument("--tertiary", choices=TERTIARY_RULES, default=ALL,
                   help="which tertiary roads are main roads (class 3); the others are local streets. all: every one; numbered: those with "
                        "a road number, a ref tag (default %(default)s)")
    p.add_argument("--place", default="Chislehurst",
                   help="the name of the map; also the town of all streets when the extract has no places (default %(default)s)")
    p.add_argument("--region", default="Kent",
                   help="region of that place, and of every town whose region is not in the extract (default %(default)s)")
    p.add_argument("--country", default="United Kingdom", help="country of the map (default %(default)s)")
    p.add_argument("--country-code", default="gb", choices=sorted(COUNTRY_ID_OF), metavar="ISO",
                   help="ISO 3166 code of the country (default %(default)s)")
    p.add_argument("--centre", type=position_of, metavar="LAT,LON",
                   help="middle of --place, for a destination without a street: a main road near it is taken "
                        "(default: where the extract has the place, else the middle of the map)")
    p.add_argument("--cd-id", type=int, metavar="N",
                   help="CD-ID in /BIBLIOGR, up to five digits, not the donor's (default: 90000-99999, from the content)")
    p.add_argument("--timing", action="store_true", help="print how many seconds and how much memory every stage took, behind the report; the processes of --jobs are not counted")
    p.add_argument("--jobs", type=int, default=1, metavar="N",
                   help="how many processes work at a time, on Linux; each needs memory of its own. The image is the same (default %(default)s)")
    a = p.parse_args(argv)
    if a.jobs < 1:
        p.error("--jobs: one process at least")
    return a


def in_pbf(path: Path) -> bool:
    return path.suffix.lower() == ".pbf"


def elements_of(path: Path, box: Optional[Tuple[float, float, float, float]], table: Optional[PoiTable]) -> Iterable[dict]:
    """The elements of an Overpass answer, or of a file in PBF for the box."""
    if not in_pbf(path):
        return stream_elements(path)
    if box is None:
        raise ValueError(f"{path}: a file in PBF needs --box")
    from carin.osm.pbf import pbf_elements                            # imports osmium when it is used
    return pbf_elements(path, box, table)


def read_apart(path: Path, *options) -> MapInput:
    """`read_input` in a process of its own. Reading takes several times the memory of what it finds, and Python gives little of that back, so a
    large map would be built on top of it."""
    with ProcessPoolExecutor(1, get_context("spawn")) as other:
        try:
            data, stages = other.submit(_read_alone, path, timing.running(), *options).result()
            timing.also(stages)
            return data
        except BrokenProcessPool:
            raise ValueError(f"{path}: the process that reads the file was ended from outside; did it need too much memory?") from None


def _read_alone(path: Path, timed: bool, *options) -> Tuple[MapInput, List[timing.Stage]]:
    end_with_parent()
    gc.disable()                                                      # as `main` does; this process ends with its answer
    if timed:
        timing.watch()
    return read_input(path, *options), timing.stages()


def read_input(path: Path, box: Optional[Tuple[float, float, float, float]], table: Optional[PoiTable], tertiary: str, pedestrian: bool,
               jobs: int = 1) -> MapInput:
    return read_extract(elements_of(path, box, table), table, tertiary, pedestrian, jobs)


def leave_out(data: MapInput, features: Collection[str]) -> MapInput:
    """The input without these FEATURES; "coarse" is no part of it, and "pedestrian" is for `read_extract`. The roads and their order stay, since the turn restrictions count on it."""
    def roads(**changes) -> RoadGraph:
        return RoadGraph(tuple(replace(r, **changes) for r in data.graph.roads))

    if "towns" in features:
        data = replace(data, graph=roads(filed=None), centres={})
    if "numbers" in features:
        data = replace(data, addresses=())
    if "restrictions" in features:
        data = replace(data, rules=(), rules_left_out=())
    if "barriers" in features:
        data = replace(data, graph=roads(restricted=False), closed={}, barriers=())
    if "ground" in features:
        data = replace(data, ground=Ground())
    if "pois" in features:
        data = replace(data, pois=PoisFound())
    return data


# ------------------------------------------------------------------ what is printed
def counted(things: Iterable[str]) -> str:
    return ", ".join(f"{n} {thing}" for thing, n in Counter(things).most_common()) or "none"


def by_reason(what: str, left_out: Iterable[Tuple[str, str]]) -> List[str]:
    """One line per reason, with the OSM ids."""
    ids: Dict[str, List[str]] = defaultdict(list)
    for osm, reason in left_out:
        ids[reason].append(osm)
    return [f"note: {what} left out, {reason} ({len(found)}): {', '.join(found)}" for reason, found in ids.items()]


def bounds_of(built: MapDatabase) -> Tuple[float, float, float, float]:
    """West, south, east, north of the street tiles, in degrees."""
    return tuple(f(v) for f, v in zip((min, min, max, max), zip(*(s.tile.frame.bounds for s in built.tiles.values()))))


def bare_edge(built: MapDatabase, extent: Tuple[float, float, float, float]) -> float:
    """How far the map square reaches beyond the roads of the extract, in metres."""
    grid = built.grid
    (west, south), (east, north) = to_wgs84(grid.x0, grid.y0), to_wgs84(grid.x0 + grid.side, grid.y0 + grid.side)
    plane = Plane((south + north) / 2)
    return max((extent[0] - west) * plane.kx, (east - extent[2]) * plane.kx,
               (extent[1] - south) * plane.ky, (north - extent[3]) * plane.ky)


def streets_report(built: MapDatabase) -> List[str]:
    out = []
    for key, street in built.tiles.items():
        t = street.tile
        names = {label.name for label in street.labels if label.name}
        out.append(f"tile {key}: block {built.block_ids[key]:#x}, {len(t.segs)} segments, {len(t.nodes5)} nodes, "
                   f"{len(t.nodes6)} edge nodes, {len(names)} names, {street.size()} bytes")
    out += [f"main roads: block {block_id:#x}, {count} lines" for block_id, count in built.lines.items()]
    if not built.lines:
        out.append("note: no road is primary or higher, so the map is empty from 1 km up; in the emulator the software starts at 1 km, zoom in to see it")
    x0, y0, x1, y1 = bounds_of(built)
    roads = [road for street in built.tiles.values() for road in street.roads]
    out.append(f"area: {x0:.4f},{y0:.4f},{x1:.4f},{y1:.4f} (W,S,E,N)")
    out.append(f"total: {len(built.tiles)} street tiles, {len(roads)} segments, {sum(r.restricted for r in roads)} of them in private or "
               f"gated streets, {sum(r.connector for r in roads)} in service roads that join a street to the rest")
    metres = Counter()
    for street in built.tiles.values():
        for s in street.tile.segs:
            metres[s.raw[0x10] & 15] += s.u16(0x0C)
    out.append(f"road classes: {', '.join(f'{road_class}: {metres[road_class] / 1000:.1f} km' for road_class in sorted(metres))}")
    full = sum(len(line) - 2 for street in built.tiles.values() for line in street.lines)
    drawn = sum(len(s.shape) for street in built.tiles.values() for s in street.tile.segs)
    out.append(f"shape points of the roads: {drawn} of {full}, {1000 * drawn / max(1, sum(metres.values())):.1f} per km")
    if built.grid.width < TileGrid.width:
        out.append(f"note: the streets are dense, so all street tiles are {built.grid.width} x {built.grid.height} CARIN units, not "
                   f"{TileGrid.width} x {TileGrid.height}")
    unwritable = {road.name for street in built.tiles.values() for road, label in zip(street.roads, street.labels) if road.name and not label.name}
    if unwritable:
        out.append(f"note: {len(unwritable)} street names have no letter that the disc can store; these streets are on it without a name")
    return out


def tertiary_report(built: MapDatabase, data: MapInput) -> List[str]:
    """What the rule for tertiary roads did on this map."""
    metres = Counter()
    for street in built.tiles.values():
        for s, road in zip(street.tile.segs, street.roads):
            if road.highway in TERTIARY:
                metres["restricted" if road.restricted else "minor" if road.minor else "main"] += s.u16(0x0C)
    if not metres:
        return []
    return [f"tertiary roads, by the rule {data.tertiary!r}: {metres['main'] / 1000:.1f} km are main roads, {metres['minor'] / 1000:.1f} km local streets, "
            f"{metres['restricted'] / 1000:.1f} km private or gated"]


def walkways_report(built: MapDatabase) -> List[str]:
    """The pedestrian streets; how many were left out is among the notes of the extract."""
    found = [(s.u16(0x0C), label.name) for street in built.tiles.values() for s, road, label in zip(street.tile.segs, street.roads, street.labels) if road.on_foot]
    if not found:
        return []
    return [f"pedestrian streets: {sum(metres for metres, _ in found) / 1000:.1f} km in {len(found)} segments, {len({name for _, name in found if name})} names; "
            "no route leads through one"]


def coarse_report(built: MapDatabase) -> List[str]:
    coarse = built.coarse
    if not coarse.tiles:
        return [f"note: no coarse road level 0x03, {coarse.left_out}; in the emulator most routes of more than some 20 km got no manoeuvre without it"]
    tiles = [t.tile for t in coarse.tiles.values()]
    segments = [s for t in tiles for s in t.segs]
    return [f"coarse road level 0x03: {len(tiles)} tiles, {len(segments)} segments, {sum(s.u16(0x0C) for s in segments) / 1000:.0f} km, "
            f"{len(coarse.nodes)} nodes, {sum(len(s.turns) for s in segments)} entries for turns and barriers, "
            f"at most {max(t.used() for t in tiles)} bytes"]


def regions_report(data: MapInput, region: str) -> List[str]:
    """Towns whose region nobody knows. On a map cut out of a county only some of them can have one."""
    towns = {road.filed.town: road.filed.region for road in data.graph.roads if road.filed}
    bare = sorted(town for town, known in towns.items() if not known)
    return [f"note: {len(bare)} of {len(towns)} towns have no region in the extract and are in {region}: {', '.join(bare[:MOST_IDS])}"
            f"{' ...' if len(bare) > MOST_IDS else ''}"] if bare else []


def places_report(built: MapDatabase) -> List[str]:
    out = []
    for town, streets in built.lists.items():
        key, offset = built.centres[town]
        street = built.tiles[key]
        label = street.labels[list(street.tile.offsets()[0].values()).index(offset)]
        links = [len(found) for found in streets.values()]
        out.append(f"destinations: {town.name}{', ' + town.region if town.region else ''}: {len(streets)} streets, {sum(links)} links, "
                   f"at most {max(links, default=0)} per street; centre: tile {key}, segment at {offset:#x} ({label.name or 'no name'})")
    out += [f"note: {', '.join(filter(None, street))} in {town.name}: {n} pieces are not in its record, which is full"
            for (town, street), n in built.links_left_out.items()]
    numbered = {(label.town, label.name): False for street in built.tiles.values() for label in street.labels if label.name}
    segments = 0
    for street in built.tiles.values():
        for label, numbers in zip(street.labels, street.numbers):
            if numbers.scheme != NO_NUMBERS:
                numbered[label.town, label.name] = True
                segments += 1
    if segments:
        without = sum(not has for has in numbered.values())
        out.append(f"house numbers: {segments} segments in {len(numbered) - without} streets; {without} of {len(numbered)} streets "
                   f"({100 * without / len(numbered):.0f} %) have none")
    return out


def rules_report(built: MapDatabase, data: MapInput) -> List[str]:
    """Restrictions and barriers of the map; the extract can be larger."""
    out = []
    here = {road.key for street in built.tiles.values() for road in street.roads}
    word_of = {rule.relation: rule.word for rule in data.rules}
    elsewhere = {rule.relation for rule in data.rules
                 if any(data.graph.roads[i].key not in here for i in (rule.source, *rule.via, rule.target))}
    if data.rules or data.rules_left_out:
        out.append(f"turn restrictions: {counted(word for relation, word in word_of.items() if relation not in elsewhere)}; "
                   f"{built.placed.bans} entries on the disc")
        if elsewhere:
            out.append(f"note: {len(elsewhere)} turn restrictions name roads that are not in the tiles of the map")
        out += by_reason("turn restrictions", ((f"r{relation}", reason) for relation, reason in data.rules_left_out))
    west, south, east, north = bounds_of(built)
    barriers = [b for b in data.barriers if b.outcome != OFF_MAP and west <= b.position[0] <= east and south <= b.position[1] <= north]
    if barriers:
        out.append(f"barriers on the roads of the map: {len(barriers)}; {built.placed.closed} entries on the disc")
        for outcome, text in OUTCOMES.items():
            found = [b for b in barriers if b.outcome == outcome]
            if found:
                out.append(f"  {text}: {counted(b.kind for b in found)}")
        out += [f"  closed: {b.kind} n{b.node} at {b.position[1]:.5f},{b.position[0]:.5f}" for b in barriers if b.closed]
    ids = {f"r{relation}" for relation in elsewhere}
    return out + by_reason("entries for turns and barriers", (entry for entry in built.placed.left_out if entry[0] not in ids))


def ground_report(built: MapDatabase, data: MapInput) -> List[str]:
    if not data.ground:
        return []
    out = [f"ground: {counted(a.kind for a in data.ground.areas)}", f"lines: {counted(line.kind for line in data.ground.lines)}"]
    out += by_reason("parts of areas", ((f"r{relation}", fault) for relation, fault in data.ground.faults))
    drawn = built.ground
    if drawn and drawn.greens:
        bands = Counter(next((f"under {limit}" for limit in GREEN_BANDS if size < limit), f"from {GREEN_BANDS[-1]}") for size in drawn.greens)
        names = [*(f"under {limit}" for limit in GREEN_BANDS), f"from {GREEN_BANDS[-1]}"]
        out.append(f"green areas at 1 km and closer: {len(drawn.greens)}; by m2 {', '.join(f'{name}: {bands[name]}' for name in names)}")
    if drawn and drawn.left_out:
        out.append(f"green areas not drawn: {', '.join(f'{n} {reason}' for reason, n in sorted(drawn.left_out.items(), key=lambda r: (-r[1], r[0])))}")
    if drawn and drawn.others_left_out:
        out.append(f"not drawn as areas of their own at 1 km and closer: {', '.join(f'{n} {what}' for what, n in drawn.others_left_out.items())}")
    edge = bare_edge(built, data.graph.extent())
    if edge > BARE:
        out.append(f"note: the map square reaches {edge / 1000:.1f} km beyond the roads of the extract; the ground is bare there")
    return out


def pois_report(built: MapDatabase, found: PoisFound, table: PoiTable) -> List[str]:
    """What is on the disc, by category, and what is not and why. An object can be in several categories."""
    if not (found.pois or found.left_out):
        return ["note: there are no points of interest in the extract; the query tools/build_osm_disc.overpassql asks for them"]
    count = Counter(p.category for p in built.pois)
    out = [f"points of interest: {len(built.pois)} in {len(count)} categories, {sum(p.national for p in built.pois)} of them in the lists of the "
           f"country too"]
    out += [f"  {code} {table.names[code]}: {n}" for code, n in sorted(count.items())]
    out += [f"note: {n} points of interest left out, {reason}" for reason, n in Counter(reason for _, reason in built.pois_left_out).items()]
    if not any(p.source[0] == "n" and not (p.house or p.postcode) for p in found.pois if p.category != table.centres.code):
        out.append("note: every point of interest that is a node has an address; an extract made with an older query has only those")
    ids: Dict[Tuple[int, str], List[str]] = defaultdict(list)
    for code, osm, reason in found.left_out:
        ids[code, reason].append(osm)
    out += [f"note: {code} {table.names[code]}, left out, {reason}: {len(them)}{' (' + ', '.join(them) + ')' if len(them) <= MOST_IDS else ''}"
            for (code, reason), them in sorted(ids.items())]
    brand_of = {(p.source, p.category): p.brand for p in found.pois}
    bare = Counter(p.town for p in built.pois if brand_of[p.source, p.category] and not p.brand)
    out += [f"note: {n} points of interest in {town} have no brand on the disc, since its list of brands is full" for town, n in bare.items()]
    same: Dict[int, List[str]] = defaultdict(list)
    for code, osm, larger in found.twice:
        same[code].append(f"{osm} is {larger}")
    out += [f"note: {code} {table.names[code]}, mapped twice: {', '.join(them)}" for code, them in sorted(same.items())]
    if found.notes:
        out.append(f"note: points of interest, {', '.join(f'{n} {what}' for what, n in found.notes.items())}")
    return out


def cut_off_report(built: MapDatabase) -> List[str]:
    out = []
    cut_off = cut_off_streets(built.tiles, built.grid)
    for whole, what in ((True, "not joined to the rest of the map"), (False, "partly not joined to the rest of the map")):
        streets = [street for street, all_of_it in cut_off.items() if all_of_it == whole]
        if streets:
            out.append(f"note: {what}, {len(streets)} streets: {', '.join(streets)}")
    return out


def main(argv: Optional[List[str]] = None) -> int:
    """`build` without Python's search for cyclic garbage: there is next to none here, and looking through millions of elements again and again
    takes a seventh of the time."""
    searching = gc.isenabled()
    gc.disable()
    try:
        return build(argv)
    finally:
        if searching:
            gc.enable()


def build(argv: Optional[List[str]] = None) -> int:
    a = parse_args(argv)
    if a.timing:
        timing.watch()
        timing.stage("OSM file and table of points of interest")
    if a.jobs > 1 and not can_share():
        print("note: --jobs does nothing here, processes are shared out on Linux only", file=sys.stderr)
    try:
        table = None if "pois" in a.without else read_poi_table(a.poi_table)
        read = read_apart if in_pbf(a.osm) else read_input
        data = leave_out(read(a.osm, a.box, table, a.tertiary, "pedestrian" not in a.without, a.jobs), a.without)
        timing.stage("donor")
        west, south, east, north = a.box or data.graph.extent()
        image = open_image(str(a.donor))
        try:
            constants = read_constants(CarinVolume(image), (west + east) / 2, (south + north) / 2)
        finally:
            image.close()
        if table:
            table.refuse_unknown(donor_categories(constants))
        place = Place(a.place, a.region, a.country, COUNTRY_ID_OF[a.country_code])
        rules = None
        if data.ground:
            from carin.osm.ground import GroundRules                  # imports shapely
            rules = GroundRules(a.area_tolerance, a.outline_tolerance, a.small_parks, a.meadows == "all", a.pond, a.old_ground,
                                a.far_line_tolerance, a.far_outline_tolerance, a.rings == "all")
        built = build_map(data, constants, place, box=a.box, centre=a.centre and (a.centre[1], a.centre[0]),
                          coarse_level=False if "coarse" in a.without else None, ground_rules=rules,
                          road_tolerance=a.road_tolerance, jobs=a.jobs)
        timing.stage("image file")
        cd_id = default_cd_id(built.data) if a.cd_id is None else a.cd_id
        iso = build_image(built.data, constants, a.place, cd_id)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_bytes(iso)
    except ModuleNotFoundError as e:
        if e.name != "shapely":
            raise
        print("error: the ground needs the package shapely; install it or build --without ground", file=sys.stderr)
        return 1
    except (OSError, ValueError, TileError, JobLost) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    timing.stage("report")
    print("taken from the donor:")
    for line in constants.taken:
        print(f"  {line}")
    for line in (*streets_report(built), *tertiary_report(built, data), *walkways_report(built), *coarse_report(built), *places_report(built), *regions_report(data, a.region), *rules_report(built, data), *ground_report(built, data),
                 *(pois_report(built, data.pois, table) if table else ()), *cut_off_report(built)):
        print(line)
    if data.notes:
        print(f"note: in the extract, {', '.join(f'{n} {what}' for what, n in data.notes.items())}")
    print(f"/CARINDB: {len(built.data) // SECTOR} sectors, sha256 {hashlib.sha256(built.data).hexdigest()}")
    print(f"{a.out}: {len(iso)} bytes, CD-ID {cd_id}, sha256 {hashlib.sha256(iso).hexdigest()}")
    for line in timing.report() if a.timing else ():
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
