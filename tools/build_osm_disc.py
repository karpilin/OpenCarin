#!/usr/bin/env python3
"""Build a small CARiN map CD image from an OpenStreetMap extract.

    python tools/build_osm_disc.py OSM.json --donor DONOR.img --out build/osm_disc/map.iso
        [--place NAME --region NAME --country NAME] [--centre LAT,LON] [--box W,S,E,N] [--cd-id N]

OSM.json is an Overpass answer (query and filter: carin/osm/graph.py). DONOR is the image of a 2013/14 BMW CD (DB-REL 34,
2048-byte units, e.g. CD-ID 21462). Only constants that nobody can compute yet are read from it, and the tool prints which;
no road, name or map block of it goes on the new disc.

The image holds street tiles with names, the main roads for the scales from 1 km up, and the lists for destination entry:
one country, one town, all named streets of the map. A street is listed under that town also when it lies in another one, and
two streets of the same name are one entry. There are no areas (water, green, buildings), no house numbers and no points of
interest. The tool names the streets that no road on the map joins to the rest, as happens at the edge of an extract; they
can still be chosen as a destination, but guidance does not reach them. Such images were run in the emulator
(tools/unit_emulator) only; nothing was tried on a real unit. Give the emulator a position inside the map: --pos LAT,LON.

The image holds bytes of the donor: do not publish or commit it. The map data in it is (c) OpenStreetMap contributors,
ODbL 1.0; the attribution is in /COPYRIGH.
"""
from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from carin.osm.disc import build_database, build_image, default_cd_id  # noqa: E402
from carin.osm.graph import load_overpass  # noqa: E402
from carin.osm.streets import Place, cut_off_streets  # noqa: E402
from carin.parser.cf1.tile00 import TileError  # noqa: E402
from carin.parser.countries import COUNTRY_IDS  # noqa: E402
from carin.parser.iso import CarinVolume, open_image  # noqa: E402
from carin.serializer.database import SECTOR, read_constants  # noqa: E402

COUNTRY_ID_OF = {iso: number for number, iso in COUNTRY_IDS.items()}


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


def parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("osm", type=Path, metavar="OSM.json", help="Overpass JSON with ways and their nodes")
    p.add_argument("--donor", type=Path, required=True, help="image of a 2013/14 BMW CD, read for constants only")
    p.add_argument("--out", type=Path, required=True, help="the image to write")
    p.add_argument("--place", default="Chislehurst", help="place of all streets (default %(default)s)")
    p.add_argument("--region", default="Kent", help="region of that place (default %(default)s)")
    p.add_argument("--country", default="United Kingdom", help="country of that place (default %(default)s)")
    p.add_argument("--country-code", default="gb", choices=sorted(COUNTRY_ID_OF), metavar="ISO",
                   help="ISO 3166 code of the country (default %(default)s)")
    p.add_argument("--centre", type=position_of, metavar="LAT,LON",
                   help="middle of the place, for a destination without a street: the nearest main road is taken "
                        "(default: the middle of the map)")
    p.add_argument("--box", type=box_of, metavar="W,S,E,N",
                   help="write only the street tiles that touch this box, in degrees (default: all of the extract); "
                        "a west below 0 needs the form --box=-0.1,51.4,0.1,51.5")
    p.add_argument("--cd-id", type=int, metavar="N",
                   help="CD-ID in /BIBLIOGR, up to five digits, not the donor's (default: 90000-99999, from the content)")
    return p.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    a = parse_args(argv)
    try:
        graph = load_overpass(a.osm)
        west, south, east, north = a.box or graph.extent()
        image = open_image(str(a.donor))
        try:
            constants = read_constants(CarinVolume(image), (west + east) / 2, (south + north) / 2)
        finally:
            image.close()
        place = Place(a.place, a.region, a.country, COUNTRY_ID_OF[a.country_code])
        built = build_database(graph, constants, place, box=a.box, centre=a.centre and (a.centre[1], a.centre[0]))
        cd_id = default_cd_id(built.data) if a.cd_id is None else a.cd_id
        iso = build_image(built.data, constants, a.place, cd_id)
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_bytes(iso)
    except (OSError, ValueError, TileError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    print("taken from the donor:")
    for line in constants.taken:
        print(f"  {line}")
    names = set()
    for key, street in built.tiles.items():
        t = street.tile
        own = {t.text(r[0][1]) for r in t.passive[2] if r[0]}
        names |= own
        print(f"tile {key}: block {built.block_ids[key]:#x}, {len(t.segs)} segments, {len(t.nodes5)} nodes, "
              f"{len(t.nodes6)} edge nodes, {len(own)} names, {street.size()} bytes")
    for block_id, count in built.lines.items():
        print(f"main roads: block {block_id:#x}, {count} lines")
    if not built.lines:
        print("note: no road is tertiary or higher, so the map is empty from 1 km up; the unit starts at 1 km, zoom in to see it")
    x0, y0, x1, y1 = (f(v) for f, v in zip((min, min, max, max), zip(*(s.tile.frame.bounds for s in built.tiles.values()))))
    print(f"area: {x0:.4f},{y0:.4f},{x1:.4f},{y1:.4f} (W,S,E,N)")
    print(f"total: {len(built.tiles)} street tiles, {sum(len(s.tile.segs) for s in built.tiles.values())} segments, "
          f"{len(names)} names, all in {a.place}, {a.region}, {a.country}")
    key, offset = built.centre
    tile = built.tiles[key].tile
    offsets = tile.offsets()[0]
    name = tile.passive[2][next(s for s in tile.segs if offsets[id(s)] == offset).name][0]
    longest = max(map(len, built.links.values()), default=0)
    print(f"destinations: {len(built.links)} streets, {sum(map(len, built.links.values()))} links, at most {longest} per street; "
          f"centre of {a.place}: tile {key}, segment at {offset:#x} ({tile.text(name[1]) if name else 'no name'})")
    cut_off = cut_off_streets(built.tiles, built.grid)
    for whole, what in ((True, "not joined to the rest of the map"), (False, "partly not joined to the rest of the map")):
        streets = [street for street, all_of_it in cut_off.items() if all_of_it == whole]
        if streets:
            print(f"note: {what}, {len(streets)} streets: {', '.join(streets)}")
    print(f"/CARINDB: {len(built.data) // SECTOR} sectors, sha256 {hashlib.sha256(built.data).hexdigest()}")
    print(f"{a.out}: {len(iso)} bytes, CD-ID {cd_id}, sha256 {hashlib.sha256(iso).hexdigest()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
