"""What one cell of a map that is built in cells hands to those who join them: its street tiles, and tables about them, as files.

    tables = tables_of(cell_tiles(..., cell=box), graph, rules, pois, places)
    tables.save(folder)
    sizes = load_table(folder, "sizes")                one table, without reading the others
    tables = load_tables(folder)                       all of them

A cell holds the tiles whose south-west corner is in its square, and every table is about these tiles only. So what the tables count adds up over
the cells, and a list of the whole map is the lists of its cells one behind the other, by the key of the tile. Tiles are named by their key
(column, row) in the grid of the whole map.

    tiles.pickle    {key: StreetTile}, in the order of the keys, as `streets.build_street_tiles` and `rules.place_rules` leave them: no links yet, entries of
                    section 10 by key and index. With their labels and house numbers; `roads` and `lines` are empty, what asks for them is below
    sizes.npy       SIZES: every tile. With these sizes BLOCK_IDs can be given out
    edges.npy       EDGES: the edge nodes at the border of the cell. The twin of each is a row of another cell with the two keys changed over
    turns.npy       TURNS: the entries of section 10 that lead into another cell
    targets.npy     TARGETS: the segments of this cell that such entries of other cells name
    runs.npy        RUNS: the runs of named streets, with what a link of the destination entry says of them
    labels.pickle   (Label, ...): what the runs are called
    towns.pickle    {Town: TownShare}: for the centre of every town and district
    main.pickle     {key: StreetTile}: the tiles that have main roads, by `coarse.main_roads`, for the coarse level
    pois.pickle     TiedPois: points of interest at segments of the tiles
    nets.pickle     (CellNet, ...): which roads hang together, for the streets that nothing joins to the rest
    counts.json     what is counted, `counts_of`

An entry of `turns` was worked out with the tiles of the margin, and its target by this cell with its own. Both have the piece of road and both keys, so that
who joins them sees when the two do not mean the same segment.

Load only what this program wrote: a pickle can run code.
"""
from __future__ import annotations

import json
import os
import pickle
from collections import Counter
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Dict, List, Mapping, NamedTuple, Sequence, Tuple, Union

import numpy

from carin.serializer.numbers import NO_NUMBER, envelope, number_block_size
from carin.serializer.poi import Poi, _beside, tie_pois
from carin.serializer.search import Town

from .coarse import main_roads
from .disc import CellTiles, TownShare, _stretches, segments_by_town, town_share
from .graph import LonLat, RoadGraph
from .numbers import NO_NUMBERS
from .rules import TERTIARY, Ban
from .streets import STEP, Key, Label, Point, StreetTile, step_metres, street_nets, street_runs

KEY = [("column", "<i4"), ("row", "<i4")]
ROAD = [("way", "<i8"), ("start", "<i8"), ("end", "<i8")]                # Road.key
SIZES = numpy.dtype([*KEY, ("bytes", "<u4"),                             # of the tile
                     ("number_bytes", "<u4"),                            # of its block of house numbers 0x04, 0 when it gets none
                     ("segments", "<u4"), ("nodes", "<u4"), ("edge_nodes", "<u4"), ("names", "<u4")])      # how many it has; names: of streets
EDGES = numpy.dtype([*KEY, ("u", "<i4"), ("v", "<i4"),                   # where the node is in its tile
                     ("beyond_column", "<i4"), ("beyond_row", "<i4"), ("offset", "<u2")])        # the tile on the other side; offset of the node
TURNS = numpy.dtype([*KEY, ("index", "<u4"), ("flag", "u1"),             # the segment that has the entry; the flag of the entry
                     ("to_column", "<i4"), ("to_row", "<i4"), ("to_index", "<u4"), *ROAD])       # the segment it leads to, and the piece of road of that
TARGETS = numpy.dtype([*KEY, ("index", "<u4"), ("offset", "<u2"), *ROAD])
RUNS = numpy.dtype([*KEY, ("offset", "<u2"), ("count", "<u4"), ("label", "<u4"),                 # first segment, number of segments, index in `labels`
                    ("numbers", "<u2", (4,))])                           # `carin.serializer.numbers.envelope`


class TiedPois(NamedTuple):
    """Those at a road of this cell or its margin. One that is left out is so in every cell that has its road, for the same reason."""
    tied: Tuple[Tuple[Poi, Poi, float], ...]  # (as the whole map has it, which says its place among all; tied to its segment; metres from that). POI_IDs are still 0
    left_out: Tuple[Tuple[Poi, str], ...]


class CellNet(NamedTuple):
    """Roads of the cell that hang together inside it. Two nets with a point in common, here or in another cell, are one."""
    segments: int
    names: Tuple[str, ...]
    rim: Tuple[Point, ...]                    # its edge nodes at the border of the cell, in steps from the corner of the grid


@dataclass
class CellTables:
    """The files of the same names."""
    tiles: Dict[Key, StreetTile]
    sizes: numpy.ndarray
    edges: numpy.ndarray
    turns: numpy.ndarray
    targets: numpy.ndarray
    runs: numpy.ndarray
    labels: Tuple[Label, ...]
    towns: Dict[Town, TownShare]
    main: Dict[Key, StreetTile]
    pois: TiedPois
    nets: Tuple[CellNet, ...]
    counts: dict

    def save(self, folder: Union[str, Path]) -> List[str]:
        """Writes them and says how the files are called. Each gets its name when it is complete."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        return [_write(folder, f.name, getattr(self, f.name)) for f in fields(self)]


def file_of(name: str) -> str:
    """The file of a table."""
    return name + {"counts": ".json"}.get(name, ".npy" if name in ("sizes", "edges", "turns", "targets", "runs") else ".pickle")


def _write(folder: Path, name: str, table: object) -> str:
    final = file_of(name)
    part = folder / (final + ".part")
    with open(part, "wb") as file:
        if final.endswith(".npy"):
            numpy.save(file, table, allow_pickle=False)
        elif final.endswith(".json"):
            file.write(json.dumps(table, indent=1, sort_keys=True).encode())
        else:
            pickle.dump(table, file, 5)
    os.replace(part, folder / final)
    return final


def load_table(folder: Union[str, Path], name: str):
    """One of the tables that `CellTables.save` wrote there, by the name of the field."""
    path = Path(folder) / file_of(name)
    if path.suffix == ".npy":
        return numpy.load(path, allow_pickle=False)
    with open(path, "rb") as file:
        return json.load(file) if path.suffix == ".json" else pickle.load(file)


def load_tables(folder: Union[str, Path]) -> CellTables:
    return CellTables(**{f.name: load_table(folder, f.name) for f in fields(CellTables)})


# ------------------------------------------------------------------ making them
def tables_of(cells: CellTiles, graph: RoadGraph, rules: Sequence[Ban], pois: Sequence[Poi], places: Mapping[str, Sequence[LonLat]]) -> CellTables:
    """The tables of the tiles of a cell, made with `disc.cell_tiles` from this graph with these turn bans and points of interest. `places` are the places of the
    towns of the whole map (`disc.places_of_towns`)."""
    grid, tiles = cells.grid, cells.tiles
    offsets = {key: tuple(tuple(found.values()) for found in street.tile.offsets()) for key, street in tiles.items()}
    everywhere = {**tiles, **cells.margin}
    sizes, edges, turns, runs = [], [], [], []
    labels: Dict[Label, int] = {}
    for key, street in tiles.items():
        t = street.tile
        sizes.append((*key, street.size(), number_block_size(len(t.segs)) if any(n.scheme != NO_NUMBERS for n in street.numbers) else 0,
                      len(t.segs), len(t.nodes5), len(t.nodes6), len({label.name for label in street.labels if label.name})))
        edges += [(*key, *n.xy, *street.neighbour[n.xy], offset) for n, offset in zip(t.nodes6, offsets[key][2]) if street.neighbour[n.xy] not in tiles]
        turns += [(*key, i, flag, *there, index, *everywhere[there].roads[index].key) for i, s in enumerate(t.segs) for there, index, flag in s.turns
                  if there not in tiles]
        first = {offset: i for i, offset in enumerate(offsets[key][0])}
        runs += [(*key, run.offset, run.count, labels.setdefault(run.label, len(labels)),
                  envelope(street.numbers[first[run.offset]:first[run.offset] + run.count])) for run in street_runs(street)]
    targets = {(there, index) for street in cells.margin.values() for s in street.tile.segs for there, index, _ in s.turns if there in tiles}
    return CellTables(
        {key: replace(street, roads=[], lines=[]) for key, street in tiles.items()},
        numpy.array(sizes, SIZES), numpy.array(edges, EDGES), numpy.array(turns, TURNS),
        numpy.array([(*key, i, offsets[key][0][i], *tiles[key].roads[i].key) for key, i in sorted(targets)], TARGETS), numpy.array(runs, RUNS), tuple(labels),
        {town: town_share(own, tiles, grid, places.get(town.name, ())) for town, own in sorted(segments_by_town(tiles).items()) if town.name},
        {key: main for key, street in tiles.items() for main in [main_roads(street)] if main.tile.segs},
        _tied(cells, pois), _nets(cells), counts_of(cells, graph, rules))


def _tied(cells: CellTiles, pois: Sequence[Poi]) -> TiedPois:
    """A point belongs to the cell that has the tile of its segment, wherever it lies itself. It is looked for among all segments of its road."""
    grid, wanted = cells.grid, {poi.road for poi in pois}
    stretches = [s for s in _stretches(dict(sorted({**cells.tiles, **cells.margin}.items())), grid) if s.road in wanted]
    east, north = (v / STEP for v in step_metres(grid))
    tied, left_out = tie_pois(pois, stretches, (grid.x0, grid.y0, grid.side), (east, north))
    line = {(s.tile, s.segment): [(x * east, y * north) for x, y in s.line] for s in stretches}
    gone = {id(poi) for poi, _ in left_out}
    return TiedPois(tuple((poi, there._replace(number=0), _beside((there.x * east, there.y * north), line[there.tile, there.segment])[0])
                          for poi, there in zip((poi for poi in pois if id(poi) not in gone), tied) if there.tile in cells.tiles), tuple(left_out))


def _nets(cells: CellTiles) -> Tuple[CellNet, ...]:
    w, h = cells.grid.steps
    rim = {(key[0] * w + u, key[1] * h + v) for key, street in cells.tiles.items() for (u, v), beyond in street.neighbour.items() if beyond not in cells.tiles}
    return tuple(CellNet(net.segments, net.names, tuple(point for point in net.points if point in rim)) for net in street_nets(cells.tiles, cells.grid))


def counts_of(cells: CellTiles, graph: RoadGraph, rules: Sequence[Ban]) -> dict:
    """What a report says about the tiles, of these tiles only. Numbers add up over the cells, names are put together. What is said about the input as one, such as
    restrictions that are not understood, is in the table of the whole map (national.py).

    `rules` and `rules_elsewhere` are about every turn restriction that the cell has read, also those of its margin: they are on the map when a cell has them in
    the first list and none in the second."""
    rows = [(s, road, label, numbers, line, s.u16(0x0C)) for street in cells.tiles.values()
            for s, road, label, numbers, line in zip(street.tile.segs, street.roads, street.labels, street.numbers, street.lines)]
    by_class, tertiary = Counter(), Counter()
    for s, road, *_, metres in rows:
        by_class[str(s.raw[0x10] & 15)] += metres
        if road.highway in TERTIARY:
            tertiary["restricted" if road.restricted else "minor" if road.minor else "main"] += metres
    here = {road.key for street in (*cells.tiles.values(), *cells.margin.values()) for road in street.roads}
    elsewhere = {ban.relation for ban in rules if any(graph.roads[i].key not in here for i in (ban.source, *ban.via, ban.target))}
    return {
        "tiles": len(cells.tiles), "segments": len(rows), "restricted": sum(road.restricted for _, road, *_ in rows), "connectors": sum(road.connector for _, road, *_ in rows),
        "numbered": sum(numbers.scheme != NO_NUMBERS for *_, numbers, _, _ in rows),
        "points": sum(len(line) - 2 for *_, line, _ in rows), "points_drawn": sum(len(s.shape) for s, *_ in rows),
        "metres_by_class": dict(by_class), "metres_tertiary": dict(tertiary),
        "walkways": sum(road.on_foot for _, road, *_ in rows), "walkway_metres": sum(metres for _, road, *_, metres in rows if road.on_foot),
        "walkway_names": sorted({label.name for _, road, label, *_ in rows if road.on_foot and label.name}),
        "names_without_letters": sorted({road.name for _, road, label, *_ in rows if road.name and not label.name}),
        "ban_entries": cells.placed.bans, "closed_entries": cells.placed.closed, "entries_left_out": [list(entry) for entry in cells.placed.left_out],
        "rules": sorted({ban.relation for ban in rules} - elsewhere), "rules_elsewhere": sorted(elsewhere)}


def has_numbers(run: numpy.void) -> bool:
    """Whether a segment of this row of `runs` has a house number."""
    return any(n != NO_NUMBER for n in run["numbers"].tolist())
