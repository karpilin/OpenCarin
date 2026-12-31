"""Road graph + constants of a donor disc -> a whole small map disc: `/carindb` and the image around it."""
from __future__ import annotations

import zlib
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from carin.parser.iso import to_carin
from carin.serializer.database import SECTOR, Database, DonorConstants, bibliography_with_id
from carin.serializer.iso9660 import build_iso
from carin.serializer.scale_layer import build_scale_layer
from carin.serializer.search import Link, SearchChain

from .graph import RoadGraph
from .streets import (Key, Place, StreetTile, TileGrid, build_street_tiles, disc_text, grid_for, link_street_tiles,
                      main_road_lines, main_street, street_runs)

ATTRIBUTION = "(c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright"
VOLUME_ID = "NAV_DB_OSM"
STREET_LAYER, SCALE_LAYER_16 = 0, 7                    # records of the layer directory 0x07
SCALE_WIDTH, SCALE_HEIGHT = 524_288, 262_144           # of a 0x16 tile, CARIN units


@dataclass
class MapDatabase:
    data: bytes                                        # /carindb
    grid: TileGrid
    tiles: Dict[Key, StreetTile]
    block_ids: Dict[Key, int]                          # of the street tiles
    lines: Dict[int, int]                              # BLOCK_ID of a 0x16 tile -> number of lines
    links: Dict[str, List[Link]]                       # of the streets that can be entered as a destination
    centre: Tuple[Key, int]                            # of the town: street tile, offset of a segment in it


def build_database(graph: RoadGraph, constants: DonorConstants, place: Place, *,
                   box: Optional[Tuple[float, float, float, float]] = None, grid: Optional[TileGrid] = None,
                   centre: Optional[Tuple[float, float]] = None) -> MapDatabase:
    """The database of a map of `graph`, or of its street tiles that touch `box` (west, south, east, north in degrees).

    `grid` overrides the choice of the tile grid. Every named street can be entered as a destination, in the one town and the
    one country of `place`. `centre` (longitude, latitude) is the middle of that town, by default the middle of the map; the
    destination "town without a street" is the named main road nearest to it.
    """
    country = constants.countries.get(place.country_id)
    if country is None:
        raise ValueError(f"the donor's country table has no {place.country} (COUNTRY_ID {place.country_id:#x})")
    if grid is None:
        grid = grid_for(box or graph.extent())
    if centre is None:
        west, south, east, north = box or graph.extent()
        centre = (west + east) / 2, (south + north) / 2
    limits = to_carin(box[0], box[1]) + to_carin(box[2], box[3]) if box else None
    tiles = build_street_tiles(graph, grid, constants.table, place, words=constants.street_words, sector=SECTOR, box=limits)
    if not tiles:
        raise ValueError("there are no roads in the area")

    runs: Dict[str, List[Tuple[Key, int, int]]] = defaultdict(list)          # offsets do not change any more
    for key, tile in tiles.items():
        for run in street_runs(tile.tile):
            runs[run.name].append((key, run.offset, run.count))
    middle = main_street(tiles, grid, *to_carin(*centre))

    db = Database(constants)
    search = SearchChain(db, disc_text(place.name), disc_text(place.region), {name: len(r) for name, r in runs.items()})
    ids = {key: db.reserve(0x00, tile.size()) for key, tile in tiles.items()}
    link_street_tiles(tiles, ids, grid)
    for key, tile in tiles.items():
        db.fill(ids[key], tile.block())
    links = {name: [_link(grid.box(key), ids[key], offset, count) for key, offset, count in r] for name, r in runs.items()}
    search.fill(db, disc_text(place.country), country, (ids[middle[0]], middle[1]), links)
    root = (grid.x0, grid.y0, grid.side)
    boxes = {ids[key]: grid.box(key) for key in tiles}
    db.add_layer(STREET_LAYER, root, boxes)
    lines = _add_main_roads(db, graph, place, root, tuple(f(c) for f, c in zip((min, min, max, max), zip(*boxes.values()))))
    return MapDatabase(db.build(), grid, tiles, ids, lines, links, middle)


def _link(box: Tuple[int, int, int, int], tile: int, offset: int, count: int) -> Link:
    return Link((box[0] + box[2]) // 2, (box[1] + box[3]) // 2, tile, offset, count)


def _add_main_roads(db: Database, graph: RoadGraph, place: Place, root: Tuple[int, int, int], area) -> Dict[int, int]:
    """The 0x16 layer over the root square, with the main roads inside `area`; no layer when there are none."""
    x0, y0, side = root
    count, boxes = {}, {}
    if not main_road_lines(graph, area):
        return count
    for x in range(x0, x0 + side, SCALE_WIDTH):
        for y in range(y0, y0 + side, SCALE_HEIGHT):
            box = (x, y, x + SCALE_WIDTH, y + SCALE_HEIGHT)
            inside = (max(x, area[0]), max(y, area[1]), min(box[2], area[2]), min(box[3], area[3]))
            lines = main_road_lines(graph, inside) if inside[0] < inside[2] and inside[1] < inside[3] else []
            block_id = db.append(build_scale_layer(box, lines, place.country_id))
            count[block_id], boxes[block_id] = len(lines), box
    db.add_layer(SCALE_LAYER_16, root, boxes)
    return count


def default_cd_id(carindb: bytes) -> int:
    """A CD-ID from 90000 to 99999 that follows from the content, so that two different maps rarely share one."""
    return 90_000 + zlib.crc32(carindb) % 10_000


def build_image(carindb: bytes, constants: DonorConstants, title: str, cd_id: int) -> bytes:
    """The ISO 9660 image: /BIBLIOGR with the CD-ID, /COPYRIGH with the OpenStreetMap attribution, /ABSTRACT, /CARINDB."""
    return build_iso([("BIBLIOGR", bibliography_with_id(constants.bibliography, cd_id)),
                      ("COPYRIGH", ATTRIBUTION.encode("ascii") + b"\r\n"),
                      ("ABSTRACT", f"OpenCarin test map: {title}. Made from OpenStreetMap data.\r\n".encode("ascii", "replace")),
                      ("CARINDB", carindb)], VOLUME_ID)
