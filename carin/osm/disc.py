"""Road graph + constants of a donor disc -> a whole small map disc: `/carindb` and the image around it.

`build_database` does it in three steps, and what one hands to the next can be pickled:

    cell_tiles(...)        -> CellTiles     the street tiles with their turn bans and house numbers; their sizes are final
    join_tiles(cells, ...) -> JoinedTiles   what needs all of them: BLOCK_IDs, coarse level, lists of streets, points of interest
    link_tiles(cells, joined, ...)          the links into the street tiles, their bytes, the layers -> MapDatabase

The second step only reads the tiles. What the coarse level changes in them is done by the third.

For a larger map the first one is done for each cell of it alone (cells.py, country.py), and the others from the files of the cells (join.py). `join_all` and
`add_layers` are what both ways have in common: who asks them has the tiles at hand or only tables about them.
"""
from __future__ import annotations

import math
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Callable, Collection, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple, TypeVar, Union

from carin.parser.iso import to_carin
from carin.serializer.database import AREA_LAYERS, SECTOR, Box, CountryRecord, Database, DonorConstants, Sink, bibliography_with_id
from carin.serializer.iso9660 import Layout, build_iso, layout_of
from carin.serializer.numbers import NUMBERS, Range, envelope, number_block, number_block_size, numbered_header
from carin.serializer.poi import POI_LAYER, TOWN_CENTRE, Poi, PoiLists, Stretch, fitting_pois, picked, poi_tiles, tie_pois
from carin.serializer.scale_layer import build_scale_layer, line_count
from carin.serializer.search import MAX_LINKS, Link, SearchChain, Street, Town, fitting

from .coarse import COARSE, Coarse, MainStreets, coarse_over, link_below, link_coarse_tiles
from .extract import MapInput
from .graph import LonLat, RoadGraph, give_back
from .jobs import Aside, can_share
from .numbers import NO_NUMBERS, Address
from .rules import Ban, Placed, place_rules
from .streets import (LONGEST_NUMBERED, OFF_MAIN, STEP, CentreRoad, Key, Label, Place, StreetTile, TileGrid, TileTooLarge, build_street_tiles,
                      disc_text, grid_for, houses_on, link_street_tiles, main_road_lines, step_metres, street_runs)
from .thin import ROAD_TOLERANCE
from .timing import stage

if TYPE_CHECKING:                                      # it needs shapely
    from .ground import DrawnGround, GroundRules

ATTRIBUTION = "(c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright"
VOLUME_ID = "NAV_DB_OSM"
STREET_TILE = 0x00                                     # BLOCK_TYPE
STREET_LAYER, COARSE_LAYER = 0, 4                      # records of the layer directory 0x07
ROAD_LINES = 0x16                                      # type of the layer with the main roads
SCALE_WIDTH, SCALE_HEIGHT = 524_288, 262_144           # of a 0x16 tile, CARIN units

Run = Tuple[Key, int, int]                             # tile, offset of the first segment, number of segments
# what the tables of a map in cells give for a run has its place in them behind these
Lists = Mapping[Town, Mapping[Street, Sequence[Run]]]  # of the destination entry
LinksLeftOut = Dict[Tuple[Town, Street], int]          # how many runs a record of these lists had no room for
AreaLayers = Mapping[int, Sequence[Tuple[Box, bytes]]]
Block = TypeVar("Block")


@dataclass
class CellTiles:
    """Street tiles without links. Neither their sizes nor the offsets in them change any more."""
    grid: TileGrid                                     # the one asked for, or with smaller tiles
    tiles: Dict[Key, StreetTile]
    placed: Placed                                     # what became of the bans and closed barriers
    margin: Dict[Key, StreetTile] = field(default_factory=dict)        # the other tiles that were made, when they were asked for one cell of the map


@dataclass
class AllTiles:
    """What joining asks about the street tiles of a map, each once and in this order, so that who answers can load one table after the other. Everything goes by
    the keys of the tiles, in their order."""
    grid: TileGrid
    sizes: Mapping[Key, Tuple[int, int]]               # bytes of each tile, and of its block of house numbers, 0 when it gets none
    main: Callable[[], MainStreets]                    # for the coarse level
    lists: Callable[[], Tuple[Lists, LinksLeftOut]]    # of the named streets: `town_lists`, as `fitting` leaves them
    centres: Callable[[Collection[Town]], Dict[Town, Tuple[Key, int]]]            # `town_centre` of these towns
    tied: Callable[[], Tuple[Sequence[Poi], List[Tuple[Poi, str]]]]               # the points of interest at segments of the tiles, numbered, and the others
    numbers: Callable[[Run], Range]                    # the house numbers of a run; asked at the end, for every link


@dataclass
class JoinedTiles:
    """What the street tiles of a map give together. Of `db` only the street tiles and the house numbers are still empty; the layers are missing.
    `join_all` may give `lists` and `pois` that make what is asked for; `join_tiles` gives plain ones."""
    db: Database
    block_ids: Dict[Key, int]                          # of the street tiles
    number_blocks: Dict[Key, int]                      # BLOCK_ID of the house numbers of a street tile, where it has any
    coarse: Coarse                                     # finished
    coarse_ids: Dict[Key, int]                         # BLOCK_IDs of its tiles
    lists: Mapping[Town, Mapping[Street, Sequence[Link]]]                # this and the next four as in MapDatabase
    centres: Dict[Town, Tuple[Key, int]]
    links_left_out: LinksLeftOut
    pois: Sequence[Poi]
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
    joined = join_tiles(cells, constants, place, centre=home_centre(place, centre, centres, box or graph.extent()), centres=centres, coarse_level=area_layers is not None if coarse_level is None else coarse_level,
                        pois=pois)
    if area_layers is None:
        root = (cells.grid.x0, cells.grid.y0, cells.grid.side)
        area = tuple(f(c) for f, c in zip((min, min, max, max), zip(*map(cells.grid.box, cells.tiles))))
        area_layers = main_road_layer(graph, place, root, area)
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
               jobs: int = 1, shared_cuts: bool = False, cell: Optional[Box] = None) -> CellTiles:
    """The street tiles of `graph` in `grid`, or in one of smaller tiles when one of them gets too large. The options are those of `build_database`.

    `cell` is a square of the map, in CARIN units, whose sides lie on edges of the tiles: then the tiles inside it are made for a map that is built in
    such cells, each by itself. `graph` has the roads of the cell and of a margin around it. The tiles of the margin, which are not all whole, are kept apart,
    and `placed` is about those of the cell only. There may be none. A tile that is too large is an error, since all cells have tiles of one size."""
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
            inside = lambda key: cell is None or (cell[0] <= grid.box(key)[0] < cell[2] and cell[1] <= grid.box(key)[1] < cell[3])
            placed = place_rules(tiles, grid, graph.roads, rules, closed or {}, inside)
            for tile in tiles.values():
                tile.refuse_size()
            break
        except TileTooLarge:
            smaller = None if cell else grid.smaller()
            if smaller is None:
                raise
            grid = smaller
    if not tiles and not cell:
        raise ValueError("there are no roads in the area")
    return CellTiles(grid, {key: tile for key, tile in tiles.items() if inside(key)}, placed, {key: tile for key, tile in tiles.items() if not inside(key)})


def join_tiles(cells: CellTiles, constants: DonorConstants, place: Place, *, centre: Optional[LonLat] = None,
               centres: Optional[Mapping[str, Sequence[LonLat]]] = None, coarse_level: bool = False, pois: Sequence[Poi] = ()) -> JoinedTiles:
    """What needs all street tiles of a map. They stay as they are. The options are those of `build_database`; without a `centre` the town of
    `place` is looked up in `centres` like any other."""
    joined = join_all(_at_hand(cells, place, pois, places_of_towns(place, centre, centres)), constants, place, coarse_level)
    joined.lists = {town: dict(joined.lists[town]) for town in joined.lists}
    return joined


def _at_hand(cells: CellTiles, place: Place, pois: Sequence[Poi], middles: Mapping[str, Sequence[LonLat]]) -> AllTiles:
    """`middles` are the places of the towns, `places_of_towns`."""
    grid, tiles = cells.grid, cells.tiles

    def main() -> MainStreets:
        found = MainStreets(grid)
        found.add(tiles)
        return found

    @lru_cache(maxsize=None)
    def position(key: Key) -> Dict[int, int]:
        return {offset: i for i, offset in enumerate(tiles[key].tile.offsets()[0].values())}

    def numbers(run: Run) -> Range:
        key, offset, count = run
        first = position(key)[offset]
        return envelope(tiles[key].numbers[first:first + count])

    def lists() -> Tuple[Lists, LinksLeftOut]:
        everything = town_lists((run.label, (key, run.offset, run.count)) for key, tile in tiles.items() for run in street_runs(tile)) or {home_town(place): {}}
        fit = {town: fit_streets(streets) for town, streets in everything.items()}
        return {town: streets for town, (streets, _) in fit.items()}, {(town, street): n for town, (_, left_out) in fit.items() for street, n in left_out.items()}

    def town_centres(towns: Collection[Town]) -> Dict[Town, Tuple[Key, int]]:
        own = segments_by_town(tiles)
        return {town: town_centre([town_share(own.get(town, ()), tiles, grid, middles.get(town.name, ()))], grid) for town in towns}

    def tied() -> Tuple[List[Poi], List[Tuple[Poi, str]]]:
        return tie_pois(pois, _stretches(tiles, grid), (grid.x0, grid.y0, grid.side), tuple(v / STEP for v in step_metres(grid))) if pois else ([], [])

    return AllTiles(grid, {key: (tile.size(), number_block_size(len(tile.numbers)) if any(n.scheme != NO_NUMBERS for n in tile.numbers) else 0)
                           for key, tile in tiles.items()}, main, lists, town_centres, tied, numbers)


def home_town(place: Place) -> Town:
    """The town that has a list when no street of the map has a name."""
    return Town(disc_text(place.name), disc_text(place.region))


def fit_streets(streets: Mapping[Street, Sequence[Run]]) -> Tuple[Dict[Street, List[Run]], Dict[Street, int]]:
    """(the list of a town as its records can hold it, how many runs of a street had no room)."""
    kept = fitting(streets, lambda run: run[2])
    return kept, {street: len(streets[street]) - len(runs) for street, runs in kept.items() if len(runs) < len(streets[street])}


class _Made(Mapping[Town, "Mapping[Street, object]"]):
    """The lists of `lists` with something else for the runs of a street; each town is made when it is asked for."""

    def __init__(self, lists: Lists, make: Callable[[Sequence[Run]], object]):
        self._lists, self._make = lists, make

    def __getitem__(self, town: Town) -> Dict[Street, object]:
        return {street: self._make(runs) for street, runs in self._lists[town].items()}

    def __contains__(self, town: object) -> bool:
        return town in self._lists

    def __iter__(self) -> Iterator[Town]:
        return iter(self._lists)

    def __len__(self) -> int:
        return len(self._lists)


def join_all(known: AllTiles, constants: DonorConstants, place: Place, coarse_level: bool, sink: Optional[Sink] = None) -> JoinedTiles:
    """`join_tiles` for whoever has answers about the tiles, not always the tiles. The finished blocks go to `sink`, as in `Database`."""
    country, grid = _country(constants, place), known.grid
    stage("coarse road level")
    coarse = coarse_over(known.main(), known.sizes, constants.table, sector=SECTOR) if coarse_level else Coarse(grid.side, left_out="it was not asked for")
    give_back()
    stage("lists of streets")
    runs_of, left_out = known.lists()
    stage("centres of towns")
    found = known.centres(runs_of)
    stage("points of interest at their segments")
    root = (grid.x0, grid.y0, grid.side)
    tied, without_place = _with_lists(*known.tied(), runs_of)
    tied, surplus = fitting_pois(tied, disc_text(place.country), root)
    points = PoiLists(tied, disc_text(place.country)) if len(tied) else None

    stage("search blocks")
    db = Database(constants, categories=points.categories if points else None, sink=sink)
    search = SearchChain(db, _Made(runs_of, len), pois=points)
    ids = {key: db.reserve(STREET_TILE, size) for key, (size, _) in known.sizes.items()}
    number_ids = {key: db.reserve(NUMBERS, size) for key, (_, size) in known.sizes.items() if size}
    coarse_ids = {key: db.reserve(COARSE, t.size()) for key, t in coarse.tiles.items()}
    link_coarse_tiles(coarse, coarse_ids, ids, grid)
    for key, t in coarse.tiles.items():
        db.fill(coarse_ids[key], t.block())

    def link(run: Run) -> Link:
        key, offset, count = run[:3]
        x0, y0, x1, y1 = grid.box(key)
        return Link((x0 + x1) // 2, (y0 + y1) // 2, ids[key], offset, count, known.numbers(run))

    links = _Made(runs_of, lambda runs: list(map(link, runs)))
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
    for key, tile in tiles.items():
        for block_id, data in street_blocks(tile, ids[key], joined.number_blocks.get(key, 0)):
            db.fill(block_id, data)
    stage("layers, database")
    placed = add_layers(joined, grid, area_layers, db.append)
    lines = {block_id: line_count(data) for block_id, (_, data) in zip(placed.get(AREA_LAYERS[ROAD_LINES], ()), area_layers.get(AREA_LAYERS[ROAD_LINES], ()))}
    stage("database in one piece")
    return MapDatabase(db.build(), grid, tiles, ids, lines, joined.lists, joined.centres, joined.number_blocks, cells.placed, joined.coarse,
                       joined.links_left_out, joined.pois, joined.pois_left_out)


def street_blocks(tile: StreetTile, block_id: int, number_id: int) -> Iterator[Tuple[int, bytes]]:
    """(BLOCK_ID, bytes) of a street tile whose links are set, and of its house numbers when they have a BLOCK_ID, not 0."""
    if number_id:
        tile.tile.prolog = numbered_header(tile.tile.prolog, number_id)
        yield number_id, number_block(block_id, tile.numbers)
    yield block_id, tile.block()


def add_layers(joined: JoinedTiles, grid: TileGrid, area_layers: Mapping[int, Sequence[Tuple[Box, Block]]], put: Callable[[Block], int]) -> Dict[int, List[int]]:
    """Adds all layers of the map to the database. `put` gives a tile of the area layers its BLOCK_ID there; what is returned are these by record of the
    layer directory."""
    db, root, ids = joined.db, (grid.x0, grid.y0, grid.side), {}
    db.add_layer(STREET_LAYER, root, {block_id: grid.box(key) for key, block_id in joined.block_ids.items()})
    if joined.coarse.tiles:
        db.add_layer(COARSE_LAYER, root, {joined.coarse_ids[key]: t.box for key, t in joined.coarse.tiles.items()})
    for index, ready in area_layers.items():
        ids[index] = [put(block) for _, block in ready]
        db.add_layer(index, root, dict(zip(ids[index], (box for box, _ in ready))))
    if joined.symbols:
        db.append_layer(POI_LAYER, root, joined.symbols)
    return ids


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


def segments_by_town(tiles: Mapping[Key, StreetTile]) -> Dict[Town, List[Tuple[Key, int]]]:
    """(tile, index) of the segments of every town and district."""
    found: Dict[Town, List[Tuple[Key, int]]] = defaultdict(list)
    for key, street in tiles.items():
        for i, label in enumerate(street.labels):
            for town in {Town(label.town, label.region), Town(label.district, label.town)}:
                found[town].append((key, i))
    return found


def home_centre(place: Place, centre: Optional[LonLat], centres: Optional[Mapping[str, Sequence[LonLat]]], box: Tuple[float, float, float, float]
                ) -> Optional[LonLat]:
    """The middle of the town of `place`: `centre` when it is given. None when `centres` has a place of its name, else the middle of the map."""
    if centre is None and disc_text(place.name) not in map(disc_text, centres or {}):
        west, south, east, north = box
        centre = (west + east) / 2, (south + north) / 2
    return centre


def places_of_towns(place: Place, centre: Optional[LonLat], centres: Optional[Mapping[str, Sequence[LonLat]]]) -> Dict[str, List[LonLat]]:
    """Where the middle of a town or district can be, by its name as stored. `centre` is that of the town of `place`."""
    middles: Dict[str, List[LonLat]] = defaultdict(list)
    for name, at in (centres or {}).items():
        middles[disc_text(name)] += at
    if centre is not None:
        middles[disc_text(place.name)] = [centre]
    return dict(middles)


class TownShare(NamedTuple):
    """What some of the street tiles say about the centre of a town or district. `town_centre` finds it in the shares of all tiles."""
    nearest: Tuple[float, ...]                         # metres from each place of its name to the nearest start of a segment; 0 for the only one
    best: Tuple[Tuple[tuple, int], ...]                # for each place the segment at it: its `CentreRoad.rank`, its offset in the tile
    roads: Tuple[Tuple[Tuple[int, int], CentreRoad, int], ...] = ()      # of a town without a place all segments: start in CARIN units, segment, offset


def town_share(own: Sequence[Tuple[Key, int]], tiles: Mapping[Key, StreetTile], grid: TileGrid, middles: Sequence[LonLat]) -> TownShare:
    """`own` are the segments of the town in `tiles`; `middles` are the places of its name, the most important first."""
    places = [to_carin(*middle) for middle in middles]
    roads = [CentreRoad.of(tiles[key], i) for key, i in own]
    offsets: Dict[Key, List[int]] = {}

    def offset(key: Key, i: int) -> int:
        if key not in offsets:
            offsets[key] = list(tiles[key].tile.offsets()[0].values())
        return offsets[key][i]

    if len(places) == 1:
        nearest = [0.0]
    else:
        starts = [(box[0] + STEP * s.a.u, box[1] + STEP * s.a.v) for key, i in own for box, s in [(grid.box(key), tiles[key].tile.segs[i])]]
        if not places:
            return TownShare((), (), tuple((start, road, offset(road.key, road.index)) for start, road in zip(starts, roads)))
        east, north = (metres / STEP for metres in step_metres(grid))
        nearest = [min((math.hypot((x - u) * east, (y - v) * north) for u, v in starts), default=math.inf) for x, y in places]
    best = [min((road.rank(grid, x, y) for road in roads), default=None) for x, y in places]
    return TownShare(tuple(nearest), tuple((rank, offset(*rank[-2:])) for rank in best if rank))


def town_centre(shares: Sequence[TownShare], grid: TileGrid) -> Tuple[Key, int]:
    """(tile, offset of the segment) of the centre of a town or district. The first place of its name that is about as near to its segments as any is
    taken. Without one it is the middle of the segments."""
    least = [min(away) for away in zip(*(share.nearest for share in shares))]
    if least:
        first = next(k for k, metres in enumerate(least) if metres <= min(least) + OFF_MAIN)
        found = [share.best[first] for share in shares if share.best]
    else:
        roads = [road for share in shares for road in share.roads]
        x, y = (sorted(values)[len(values) // 2] for values in zip(*(start for start, *_ in roads))) if roads else (0, 0)
        found = [(road.rank(grid, x, y), offset) for _, road, offset in roads]
    if not found:
        raise ValueError("no road has the label asked for")
    rank, offset = min(found)
    return rank[-2], offset


# ------------------------------------------------------------------ points of interest
def _stretches(tiles: Mapping[Key, StreetTile], grid: TileGrid) -> Iterator[Stretch]:
    """All segments, for `tie_pois`."""
    for key, street in tiles.items():
        x0, y0 = grid.box(key)[:2]
        for offset, line, label, road in zip(street.tile.offsets()[0].values(), street.lines, street.labels, street.roads):
            yield Stretch(road.key, key, offset, [(x0 + STEP * u, y0 + STEP * v) for u, v in line], label.name, label.district, label.town,
                          label.region)


def _with_lists(tied: Sequence[Poi], left_out: Iterable[Tuple[Poi, str]], lists: Collection[Town]) -> Tuple[Sequence[Poi], List[Tuple[Poi, str]]]:
    """The points of interest whose town has a list, and those that have no place on this map. A road without a name may lie in a town that
    no street of the map is filed under; the software would look for that town in vain."""
    kept, left_out = [], list(left_out)
    for i, poi in enumerate(tied):
        if Town(poi.town, poi.region) in lists and (not poi.district or Town(poi.district, poi.town) in lists):
            kept.append(i)
        else:
            left_out.append((poi, "its town has no street with a name"))
    return picked(tied, kept), left_out


def main_road_layer(graph: RoadGraph, place: Place, root: Tuple[int, int, int], area: Box) -> Dict[int, List[Tuple[Box, bytes]]]:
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


def default_cd_id(carindb: Union[bytes, Iterable[bytes]]) -> int:
    """A CD-ID from 90000 to 99999 that follows from the content, whole or in parts, so that two different maps rarely share one."""
    found = 0
    for part in (carindb,) if isinstance(carindb, bytes) else carindb:
        found = zlib.crc32(part, found)
    return 90_000 + found % 10_000


def _small_files(constants: DonorConstants, title: str, cd_id: int) -> List[Tuple[str, bytes]]:
    return [("BIBLIOGR", bibliography_with_id(constants.bibliography, cd_id)),
            ("COPYRIGH", ATTRIBUTION.encode("ascii") + b"\r\n"),
            ("ABSTRACT", f"OpenCarin test map: {title}. Made from OpenStreetMap data.\r\n".encode("ascii", "replace"))]


def build_image(carindb: bytes, constants: DonorConstants, title: str, cd_id: int) -> bytes:
    """The ISO 9660 image: /BIBLIOGR with the CD-ID, /COPYRIGH with the OpenStreetMap attribution, /ABSTRACT, /CARINDB."""
    return build_iso([*_small_files(constants, title, cd_id), ("CARINDB", carindb)], VOLUME_ID)


def image_layout(size: int, constants: DonorConstants, title: str, cd_id: int) -> Tuple[Layout, List[bytes]]:
    """The same image for a /CARINDB of `size` bytes that is written into it by itself, the last of the files: where all of them begin, and the bytes of the others. Another
    CD-ID changes only those of the first."""
    small = _small_files(constants, title, cd_id)
    return layout_of([*((name, len(data)) for name, data in small), ("CARINDB", size)], VOLUME_ID), [data for _, data in small]
