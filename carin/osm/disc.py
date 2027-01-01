"""Road graph + constants of a donor disc -> a whole small map disc: `/carindb` and the image around it.

`build_database` does it in three steps, and what one hands to the next can be pickled:

    cell_tiles(...)        -> CellTiles     the street tiles with their turn bans and house numbers; their sizes are final
    join_tiles(cells, ...) -> JoinedTiles   what needs all of them: BLOCK_IDs, coarse level, lists of streets, points of interest
    link_tiles(cells, joined, ...)          the links into the street tiles, their bytes, the layers -> MapDatabase

The second step only reads the tiles. What the coarse level changes in them is done by the third.
"""
from __future__ import annotations

import math
import zlib
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from carin.parser.iso import to_carin
from carin.serializer.database import AREA_LAYERS, SECTOR, Box, CountryRecord, Database, DonorConstants, bibliography_with_id
from carin.serializer.iso9660 import build_iso
from carin.serializer.numbers import NUMBERS, envelope, number_block, number_block_size, numbered_header
from carin.serializer.poi import POI_LAYER, TOWN_CENTRE, Poi, PoiLists, Stretch, fitting_pois, poi_tiles, tie_pois
from carin.serializer.scale_layer import build_scale_layer, line_count
from carin.serializer.search import MAX_LINKS, Link, SearchChain, Street, Town, fitting

from .coarse import COARSE, Coarse, build_coarse, link_below, link_coarse_tiles
from .extract import MapInput
from .graph import LonLat, RoadGraph, give_back
from .jobs import Aside, can_share
from .numbers import NO_NUMBERS, Address
from .rules import Ban, Placed, place_rules
from .streets import (LONGEST_NUMBERED, OFF_MAIN, STEP, Key, Label, Place, StreetTile, TileGrid, TileTooLarge, build_street_tiles,
                      centre_street, disc_text, grid_for, houses_on, link_street_tiles, main_road_lines, step_metres, street_runs)
from .thin import ROAD_TOLERANCE
from .timing import stage

if TYPE_CHECKING:                                      # it needs shapely
    from .ground import DrawnGround, GroundRules

ATTRIBUTION = "(c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright"
VOLUME_ID = "NAV_DB_OSM"
STREET_LAYER, COARSE_LAYER = 0, 4                      # records of the layer directory 0x07
ROAD_LINES = 0x16                                      # type of the layer with the main roads
SCALE_WIDTH, SCALE_HEIGHT = 524_288, 262_144           # of a 0x16 tile, CARIN units

Run = Tuple[Key, int, int]                             # tile, offset of the first segment, number of segments
AreaLayers = Mapping[int, Sequence[Tuple[Box, bytes]]]


@dataclass
class CellTiles:
    """Street tiles without links. Neither their sizes nor the offsets in them change any more."""
    grid: TileGrid                                     # the one asked for, or with smaller tiles
    tiles: Dict[Key, StreetTile]
    placed: Placed                                     # what became of the bans and closed barriers


@dataclass
class JoinedTiles:
    """What the street tiles of a map give together. Of `db` only the street tiles and the house numbers are still empty; the layers are missing."""
    db: Database
    block_ids: Dict[Key, int]                          # of the street tiles
    number_blocks: Dict[Key, int]                      # BLOCK_ID of the house numbers of a street tile, where it has any
    coarse: Coarse                                     # finished
    coarse_ids: Dict[Key, int]                         # BLOCK_IDs of its tiles
    lists: Dict[Town, Dict[Street, List[Link]]]        # this and the next four as in MapDatabase
    centres: Dict[Town, Tuple[Key, int]]
    links_left_out: Dict[Tuple[Town, Street], int]
    pois: List[Poi]
    pois_left_out: List[Tuple[Poi, str]]
    symbols: List[Tuple[Box, bytes]]                   # finished tiles 0x06 of the points of interest


@dataclass
class MapDatabase:
    data: bytes                                        # /carindb
    grid: TileGrid
    tiles: Dict[Key, StreetTile]
    block_ids: Dict[Key, int]                          # of the street tiles
    lines: Dict[int, int]                              # BLOCK_ID of a 0x16 tile -> number of lines
    lists: Dict[Town, Dict[Street, List[Link]]]        # the streets that can be entered as a destination, by town and district
    centres: Dict[Town, Tuple[Key, int]]               # of each of them: street tile, offset of a segment in it
    number_blocks: Dict[Key, int]                      # BLOCK_ID of the house numbers of a street tile, where it has any
    placed: Placed                                     # what became of the bans and closed barriers
    coarse: Coarse                                     # the road level 0x03
    links_left_out: Dict[Tuple[Town, Street], int]     # links that a record of the lists had no room for
    pois: List[Poi]                                    # the points of interest on the disc, tied to their segments
    pois_left_out: List[Tuple[Poi, str]]               # the others, with the reason
    ground: Optional[DrawnGround] = None               # what `build_map` drew

    def _only(self, by_town: dict):
        if len(by_town) != 1:
            raise ValueError(f"the map has {len(by_town)} towns: use `lists` and `centres`")
        return next(iter(by_town.values()))

    @property
    def links(self) -> Dict[str, List[Link]]:
        """The streets of a map with one town, by name."""
        return {street.name: links for street, links in self._only(self.lists).items()}

    @property
    def centre(self) -> Tuple[Key, int]:
        """The centre of a map with one town."""
        return self._only(self.centres)


def build_database(graph: RoadGraph, constants: DonorConstants, place: Place, *,
                   box: Optional[Tuple[float, float, float, float]] = None, grid: Optional[TileGrid] = None,
                   centre: Optional[LonLat] = None, centres: Optional[Mapping[str, Sequence[LonLat]]] = None,
                   rules: Sequence[Ban] = (),
                   closed: Optional[Mapping[int, LonLat]] = None, addresses: Sequence[Address] = (),
                   longest_numbered: float = LONGEST_NUMBERED, area_layers: Optional[AreaLayers] = None,
                   coarse_level: Optional[bool] = None, pois: Sequence[Poi] = (), road_tolerance: float = ROAD_TOLERANCE,
                   jobs: int = 1, shared_cuts: bool = False) -> MapDatabase:
    """The database of a map of `graph`, or of its street tiles that touch `box` (west, south, east, north in degrees).

    `grid` overrides the choice of the tile grid; when a street tile gets too large all of them are made smaller. Every named street can be entered as a destination in the town and the
    district it is filed under (`Road.filed`; without one in the town of `place`), see `town_lists`. The destination "town
    without a street" is a named road near the middle of the town (`centre_street`). `centres` gives these middles as
    (longitude, latitude) by name of the town or district; of several with one name, the one at its streets counts. `centre` is that of the town of `place`, by default the middle of the
    map; any other town has it in the middle of its streets.

    `rules` (indexes into `graph.roads`), `closed` and `addresses` are those of `carin.osm.extract.MapInput`: banned turns,
    nodes that no car passes, house numbers. A segment with house numbers is at most `longest_numbered` metres long.

    `area_layers` are finished tiles of the scale layers with their boxes, by record of the layer directory
    (`carin.serializer.database.AREA_LAYERS`), over the root square of the grid: all six layers, since the software then takes every
    scale from its own one. Without them the disc gets one layer, 0x16, with the main roads.

    `coarse_level` says whether the disc gets the road level 0x03 (`coarse.py`), by default when it has `area_layers`. Run in the
    emulator, street tiles alone were enough on a map of 9 x 9 km; on larger ones trips of 20 km and more through dense streets got no manoeuvre (FW-0106).

    `pois` are points of interest at pieces of road of the graph (`carin.osm.pois`). Those at a road that is not on this map are
    left out. Without any the disc has neither their blocks nor their layer, and the list of categories is the donor's.

    `road_tolerance` is by how many metres the line of a road can move for having fewer points (`thin.py`); 0 keeps all points. `jobs` processes share the work on the street tiles.

    `shared_cuts` is for tests in the emulator only: see `streets.cut_roads`.
    """
    _country(constants, place)
    cells = cell_tiles(graph, grid or grid_for(box or graph.extent()), constants, place, box=box, rules=rules, closed=closed, addresses=addresses,
                       longest_numbered=longest_numbered, pois=pois, road_tolerance=road_tolerance, jobs=jobs, shared_cuts=shared_cuts)
    if centre is None and disc_text(place.name) not in map(disc_text, centres or {}):
        west, south, east, north = box or graph.extent()
        centre = (west + east) / 2, (south + north) / 2
    joined = join_tiles(cells, constants, place, centre=centre, centres=centres, coarse_level=area_layers is not None if coarse_level is None else coarse_level,
                        pois=pois)
    if area_layers is None:
        root = (cells.grid.x0, cells.grid.y0, cells.grid.side)
        area = tuple(f(c) for f, c in zip((min, min, max, max), zip(*map(cells.grid.box, cells.tiles))))
        area_layers = _main_road_layer(graph, place, root, area)
    return link_tiles(cells, joined, area_layers)


def _country(constants: DonorConstants, place: Place) -> CountryRecord:
    country = constants.countries.get(place.country_id)
    if country is None:
        raise ValueError(f"the donor's country table has no {place.country} (COUNTRY_ID {place.country_id:#x})")
    return country


def cell_tiles(graph: RoadGraph, grid: TileGrid, constants: DonorConstants, place: Place, *,
               box: Optional[Tuple[float, float, float, float]] = None, rules: Sequence[Ban] = (),
               closed: Optional[Mapping[int, LonLat]] = None, addresses: Sequence[Address] = (),
               longest_numbered: float = LONGEST_NUMBERED, pois: Sequence[Poi] = (), road_tolerance: float = ROAD_TOLERANCE,
               jobs: int = 1, shared_cuts: bool = False) -> CellTiles:
    """The street tiles of `graph` in `grid`, or in one of smaller tiles when one of them gets too large. The options are those of `build_database`."""
    limits = to_carin(box[0], box[1]) + to_carin(box[2], box[3]) if box else None
    beside = defaultdict(list)
    for poi in pois:
        if poi.category != TOWN_CENTRE:                                 # that one lies on its road
            beside[poi.road].append(((poi.x - grid.x0) // STEP, (poi.y - grid.y0) // STEP))
    stage("house numbers by street")
    houses = houses_on(addresses, grid) if addresses else ()            # smaller tiles have the same root
    while True:
        try:
            tiles = build_street_tiles(graph, grid, constants.table, place, words=constants.street_words, sector=SECTOR, box=limits,
                                       addresses=houses, longest_numbered=longest_numbered, road_tolerance=road_tolerance, beside=beside,
                                       jobs=jobs, shared_cuts=shared_cuts)
            stage("turn bans and closed barriers")
            placed = place_rules(tiles, grid, graph.roads, rules, closed or {})
            for tile in tiles.values():
                tile.refuse_size()
            break
        except TileTooLarge:
            smaller = grid.smaller()
            if smaller is None:
                raise
            grid = smaller
    if not tiles:
        raise ValueError("there are no roads in the area")
    return CellTiles(grid, tiles, placed)


def join_tiles(cells: CellTiles, constants: DonorConstants, place: Place, *, centre: Optional[LonLat] = None,
               centres: Optional[Mapping[str, Sequence[LonLat]]] = None, coarse_level: bool = False, pois: Sequence[Poi] = ()) -> JoinedTiles:
    """What needs all street tiles of a map. They stay as they are. The options are those of `build_database`; without a `centre` the town of
    `place` is looked up in `centres` like any other."""
    country, grid, tiles = _country(constants, place), cells.grid, cells.tiles
    stage("coarse road level")
    coarse = build_coarse(tiles, grid, constants.table, sector=SECTOR) if coarse_level else Coarse(grid.side, left_out="it was not asked for")

    stage("lists of streets")
    home = Town(disc_text(place.name), disc_text(place.region))
    runs_of = town_lists((run.label, (key, run.offset, run.count)) for key, tile in tiles.items() for run in street_runs(tile))
    everything = runs_of or {home: {}}
    runs_of = {town: fitting(streets, lambda run: run[2]) for town, streets in everything.items()}
    left_out = {(town, street): len(everything[town][street]) - len(runs) for town, streets in runs_of.items()
                for street, runs in streets.items() if len(runs) < len(everything[town][street])}
    middles: Dict[str, List[LonLat]] = defaultdict(list)
    for name, at in (centres or {}).items():
        middles[disc_text(name)] += at
    if centre is not None:
        middles[home.name] = [centre]
    stage("centres of towns")
    own = _segments_by_town(tiles)
    found = {town: _centre(own.get(town, ()), tiles, grid, middles.get(town.name, ())) for town in runs_of}

    stage("points of interest at their segments")
    root = (grid.x0, grid.y0, grid.side)
    tied, without_place = _tied(pois, tiles, grid, runs_of)
    tied, surplus = fitting_pois(tied, disc_text(place.country), root)
    points = PoiLists(tied, disc_text(place.country)) if tied else None

    stage("search blocks")
    db = Database(constants, categories=points.categories if points else None)
    search = SearchChain(db, {town: {street: len(runs) for street, runs in streets.items()} for town, streets in runs_of.items()}, pois=points)
    ids = {key: db.reserve(0x00, tile.size()) for key, tile in tiles.items()}
    number_ids = {key: db.reserve(NUMBERS, number_block_size(len(tile.numbers))) for key, tile in tiles.items()
                  if any(n.scheme != NO_NUMBERS for n in tile.numbers)}
    coarse_ids = {key: db.reserve(COARSE, t.size()) for key, t in coarse.tiles.items()}
    link_coarse_tiles(coarse, coarse_ids, ids, grid)
    for key, t in coarse.tiles.items():
        db.fill(coarse_ids[key], t.block())
    position = {key: {offset: i for i, offset in enumerate(tile.tile.offsets()[0].values())} for key, tile in tiles.items()}

    def link(run: Run) -> Link:
        key, offset, count = run
        x0, y0, x1, y1 = grid.box(key)
        first = position[key][offset]
        return Link((x0 + x1) // 2, (y0 + y1) // 2, ids[key], offset, count, envelope(tiles[key].numbers[first:first + count]))

    links = {town: {street: list(map(link, runs)) for street, runs in streets.items()} for town, streets in runs_of.items()}
    search.fill(db, disc_text(place.country), country, {town: (ids[key], offset) for town, (key, offset) in found.items()}, links, tile_ids=ids)
    return JoinedTiles(db, ids, number_ids, coarse, coarse_ids, links, found, left_out, tied, without_place + surplus,
                       poi_tiles(points, root) if points else [])


def link_tiles(cells: CellTiles, joined: JoinedTiles, area_layers: AreaLayers) -> MapDatabase:
    """The finished database: writes the links into the street tiles, fills the blocks that are still empty and adds the layers.
    It does so in `cells` and `joined` themselves, so they serve once."""
    db, grid, tiles, ids = joined.db, cells.grid, cells.tiles, joined.block_ids
    stage("links between tiles")
    link_below(joined.coarse, joined.coarse_ids, tiles, grid)
    link_street_tiles(tiles, ids, grid)
    for key, block_id in joined.number_blocks.items():
        tiles[key].tile.prolog = numbered_header(tiles[key].tile.prolog, block_id)
        db.fill(block_id, number_block(ids[key], tiles[key].numbers))
    for key, tile in tiles.items():
        db.fill(ids[key], tile.block())
    stage("layers, database")
    root = (grid.x0, grid.y0, grid.side)
    db.add_layer(STREET_LAYER, root, {ids[key]: grid.box(key) for key in tiles})
    if joined.coarse.tiles:
        db.add_layer(COARSE_LAYER, root, {joined.coarse_ids[key]: t.box for key, t in joined.coarse.tiles.items()})
    lines = {}
    for index, ready in area_layers.items():
        ids_there = db.append_layer(index, root, ready)
        if index == AREA_LAYERS[ROAD_LINES]:
            lines = {block_id: line_count(data) for block_id, (_, data) in zip(ids_there, ready)}
    if joined.symbols:
        db.append_layer(POI_LAYER, root, joined.symbols)
    stage("database in one piece")
    return MapDatabase(db.build(), grid, tiles, ids, lines, joined.lists, joined.centres, joined.number_blocks, cells.placed, joined.coarse,
                       joined.links_left_out, joined.pois, joined.pois_left_out)


def build_map(data: MapInput, constants: DonorConstants, place: Place, *, box: Optional[Tuple[float, float, float, float]] = None,
              grid: Optional[TileGrid] = None, centre: Optional[LonLat] = None,
              longest_numbered: float = LONGEST_NUMBERED, coarse_level: Optional[bool] = None,
              ground_rules: Optional[GroundRules] = None, road_tolerance: float = ROAD_TOLERANCE, jobs: int = 1,
              shared_cuts: bool = False) -> MapDatabase:
    """The database of everything `carin.osm.extract.read_extract` found; the options are those of `build_database`, and which parks and
    ponds the map gets and how simple their outlines are. A map with ground (areas, railways, water) needs shapely.

    With `jobs` above 1 so many processes work at a time, where the system allows it: the ground is drawn beside the roads. The bytes are the same."""
    grid = grid or grid_for(box or data.graph.extent())
    stage("ground")
    drawn = drawing = None
    if data.ground:
        from .ground import GroundRules, draw_ground                  # imports shapely

        def draw() -> DrawnGround:
            return draw_ground(data.ground, data.places, data.graph, (grid.x0, grid.y0, grid.side), place.country_id,
                               rules=ground_rules or GroundRules(), jobs=jobs // 2)
        if jobs > 1 and can_share():
            drawing = Aside(draw)
        else:
            drawn = draw()
            give_back()
    try:
        built = build_database(data.graph, constants, place, box=box, grid=grid, centre=centre, centres=data.centres, rules=data.rules,
                               closed=data.closed, addresses=data.addresses, longest_numbered=longest_numbered,
                               area_layers=_LayersLater(drawing) if drawing else drawn and drawn.layers, coarse_level=coarse_level, pois=data.pois.pois,
                               road_tolerance=road_tolerance, jobs=jobs - jobs // 2 if drawing else jobs, shared_cuts=shared_cuts)
        built.ground = drawing.result() if drawing else drawn
    finally:
        if drawing:
            drawing.stop()
    return built


class _LayersLater(Mapping[int, Sequence[Tuple[Box, bytes]]]):
    """The layers of a ground that another process draws. Whoever looks at them waits for it."""

    def __init__(self, drawing: Aside):
        self.drawing = drawing

    def __getitem__(self, index: int) -> Sequence[Tuple[Box, bytes]]:
        return self.drawing.result().layers[index]

    def __iter__(self) -> Iterator[int]:
        return iter(self.drawing.result().layers)

    def __len__(self) -> int:
        return len(self.drawing.result().layers)


# ------------------------------------------------------------------ towns
def town_lists(runs: Iterable[Tuple[Label, Run]]) -> Dict[Town, Dict[Street, List[Run]]]:
    """The lists of the destination entry, as on the CDs: a town lists all streets filed under it, and a district of it, with
    the town as its second name, lists its own ones once more. In the list of the town a street in one district carries the
    district behind its name. A name that is in several of its parts has an entry that leads to all of them and one more for
    each part, where the town's own part carries the town."""
    parts: Dict[Tuple[Town, str], Dict[str, List[Run]]] = defaultdict(lambda: defaultdict(list))
    for label, run in runs:
        parts[Town(label.town, label.region), label.name][label.district].append(run)
    lists: Dict[Town, Dict[Street, List[Run]]] = defaultdict(dict)
    for (town, name), districts in parts.items():
        everywhere = [run for found in districts.values() for run in found]
        if len(districts) > 1 and len(everywhere) <= MAX_LINKS:
            lists[town][Street(name)] = everywhere
        for district, found in districts.items():
            lists[town][Street(name, district or (town.name if len(districts) > 1 else ""))] = found
            if district:
                lists[Town(district, town.name)][Street(name)] = found
    return dict(lists)


def _segments_by_town(tiles: Mapping[Key, StreetTile]) -> Dict[Town, List[Tuple[Key, int]]]:
    """(tile, index) of the segments of every town and district."""
    found: Dict[Town, List[Tuple[Key, int]]] = defaultdict(list)
    for key, street in tiles.items():
        for i, label in enumerate(street.labels):
            for town in {Town(label.town, label.region), Town(label.district, label.town)}:
                found[town].append((key, i))
    return found


def _centre(own: Sequence[Tuple[Key, int]], tiles: Dict[Key, StreetTile], grid: TileGrid, middles: Sequence[LonLat]) -> Tuple[Key, int]:
    """The segment at the centre of a town or district, one of its `own`. `middles` are the places of its name, the most important first: the
    first one that is about as near to its segments as any is taken. Without one it is the middle of the segments."""
    places = [to_carin(*middle) for middle in middles]
    if len(places) != 1:
        starts = [(box[0] + STEP * s.a.u, box[1] + STEP * s.a.v) for key, i in own for box, s in [(grid.box(key), tiles[key].tile.segs[i])]]
        if places:
            east, north = (metres / STEP for metres in step_metres(grid))
            away = [min(math.hypot((x - u) * east, (y - v) * north) for u, v in starts) for x, y in places]
            places = [place for place, metres in zip(places, away) if metres <= min(away) + OFF_MAIN]
        else:
            places = [tuple(sorted(values)[len(values) // 2] for values in zip(*starts))]
    x, y = places[0]
    return centre_street(tiles, grid, x, y, among=own)


# ------------------------------------------------------------------ points of interest
def _stretches(tiles: Mapping[Key, StreetTile], grid: TileGrid) -> Iterator[Stretch]:
    """All segments, for `tie_pois`."""
    for key, street in tiles.items():
        x0, y0 = grid.box(key)[:2]
        for offset, line, label, road in zip(street.tile.offsets()[0].values(), street.lines, street.labels, street.roads):
            yield Stretch(road.key, key, offset, [(x0 + STEP * u, y0 + STEP * v) for u, v in line], label.name, label.district, label.town,
                          label.region)


def _tied(pois: Sequence[Poi], tiles: Mapping[Key, StreetTile], grid: TileGrid, lists: Mapping[Town, object]
          ) -> Tuple[List[Poi], List[Tuple[Poi, str]]]:
    """The points of interest at the segments of this map, and those that have no place on it. A road without a name may lie in a town that
    no street of the map is filed under; the software would look for that town in vain."""
    if not pois:
        return [], []
    metres = tuple(v / STEP for v in step_metres(grid))
    tied, left_out = tie_pois(pois, _stretches(tiles, grid), (grid.x0, grid.y0, grid.side), metres)
    kept = []
    for poi in tied:
        if Town(poi.town, poi.region) in lists and (not poi.district or Town(poi.district, poi.town) in lists):
            kept.append(poi)
        else:
            left_out.append((poi, "its town has no street with a name"))
    return kept, left_out


def _main_road_layer(graph: RoadGraph, place: Place, root: Tuple[int, int, int], area: Box) -> Dict[int, List[Tuple[Box, bytes]]]:
    """The 0x16 layer over the root square, with the main roads inside `area`; no layer when there are none."""
    x0, y0, side = root
    if not main_road_lines(graph, area):
        return {}
    tiles = []
    for x in range(x0, x0 + side, SCALE_WIDTH):
        for y in range(y0, y0 + side, SCALE_HEIGHT):
            box = (x, y, x + SCALE_WIDTH, y + SCALE_HEIGHT)
            inside = (max(x, area[0]), max(y, area[1]), min(box[2], area[2]), min(box[3], area[3]))
            lines = main_road_lines(graph, inside) if inside[0] < inside[2] and inside[1] < inside[3] else []
            tiles.append((box, build_scale_layer(ROAD_LINES, box, [], lines, place.country_id)))
    return {AREA_LAYERS[ROAD_LINES]: tiles}


def default_cd_id(carindb: bytes) -> int:
    """A CD-ID from 90000 to 99999 that follows from the content, so that two different maps rarely share one."""
    return 90_000 + zlib.crc32(carindb) % 10_000


def build_image(carindb: bytes, constants: DonorConstants, title: str, cd_id: int) -> bytes:
    """The ISO 9660 image: /BIBLIOGR with the CD-ID, /COPYRIGH with the OpenStreetMap attribution, /ABSTRACT, /CARINDB."""
    return build_iso([("BIBLIOGR", bibliography_with_id(constants.bibliography, cd_id)),
                      ("COPYRIGH", ATTRIBUTION.encode("ascii") + b"\r\n"),
                      ("ABSTRACT", f"OpenCarin test map: {title}. Made from OpenStreetMap data.\r\n".encode("ascii", "replace")),
                      ("CARINDB", carindb)], VOLUME_ID)
