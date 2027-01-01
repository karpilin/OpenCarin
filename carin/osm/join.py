"""The cells of a map that is built in cells -> one disc. country.py makes the cells; this does the rest, from their files.

    draw(work)                  the ground of the whole map, all scale layers, by one process that reads the whole map once more
    join(work)                  the tables of all cells together: BLOCK_IDs, coarse level, lists of streets, points of interest, all indexes
    link(work, "1_2")           the finished street tiles of one cell, in a process of its own, beside those of the others
    write_image(work, out)      the blocks of all of these at their places, and the image around them

Each says what it did, or None when its files are there already and made from the same. Each asks the steps before it to be done.

The result is the image of the map in one piece (`disc.build_map` with the same grid and box), byte for byte. Both ways join by `disc.join_all` and
`disc.add_layers`. Here the street tiles are never together in one process: `join` has their sizes, runs, main roads and so on from the tables of the cells
(cells.py), `link` the tiles of its cell, and of the others only where the edge nodes and targets of turns are that its own tiles name.

What is added to the work folder; every `done.json` says what its folder was made from, as for a cell:

    ground/      tiles.npy      LAYER_TILES: the tiles of the scale layers, in the order of the disc
                 tiles.bin      their blocks, one behind the other
    join/        numbers.npy    NUMBERS: the BLOCK_IDs of every street tile and its house numbers
                 above.npy      ABOVE: what the header of a street tile says of the coarse level; empty without one
                 nodes.npy      where the nodes of the coarse level are, in steps from the corner of the grid
                 ground.npy     the BLOCK_IDs of ground/tiles.npy
                 disc.npy       BLOCKS: every block of the disc, in order
                 blocks.npy     BLOCKS: those that are finished here, and
                 blocks.bin     their bytes, whole sectors
    links/1_2/   blocks.npy, blocks.bin     the same for the street tiles of a cell and their house numbers
    image.json   what the image was made from, where it is, its size and sha256

ground/ and join/ have a report.json too: numbers for who wants to know what is on the map.
"""
from __future__ import annotations

import hashlib
import io
import json
from collections import Counter, defaultdict
from dataclasses import asdict
from itertools import chain
from pathlib import Path
from typing import BinaryIO, Callable, Collection, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple, TypeVar, Union

import numpy

from carin.parser.cf1.tile00 import Tile00
from carin.parser.iso import to_wgs84
from carin.serializer.database import SECTOR, Box, sealed
from carin.serializer.numbers import Range
from carin.serializer.poi import Poi
from carin.serializer.scale_layer import line_count
from carin.serializer.search import Town

from .cells import KEY, CellNet, has_numbers, load_table
from .coarse import Above, above_streets, mark_streets
from .country import (DONE, Job, _cell_options, _hash, _poi_table, _put_mark, _said, _still_there, _table_files, _write, _write_json, cell_folder, finished_cells, load_job,
                      load_shared, program, refuse_damaged, sha256_of)
from .disc import AllTiles, JoinedTiles, Run, TownShare, add_layers, build_image, default_cd_id, join_all, main_road_layer, street_blocks
from .extract import leave_out, read_extract
from .graph import give_back
from .streets import STEP, Key, Label, StreetTile, TileGrid, link_street_tiles
from .timing import stage

JOINERS = ("carin.osm.join",)                                            # the modules that do this, with what they import
DRAWERS = (*JOINERS, "carin.osm.ground", "carin.osm.pbf")
LAYER_TILES = numpy.dtype([("layer", "u1"), ("type", "<u2"), ("box", "<i4", (4,)), ("bytes", "<u4"),       # record of the layer directory, block type
                           ("lines", "<u4")])                            # how many lines it has
NUMBERS = numpy.dtype([*KEY, ("tile", "<u4"), ("numbers", "<u4")])       # 0: it has no house numbers
ABOVE = numpy.dtype([*KEY, ("parent", "<u4"), ("away", "<u4")])          # coarse.Above
POINTS = numpy.dtype([("u", "<i4"), ("v", "<i4")])
BLOCKS = numpy.dtype([("id", "<u4"), ("type", "<u2")])

Found = TypeVar("Found")


# ------------------------------------------------------------------ files
def _save(folder: Path, name: str, rows: Iterable[tuple], kind: numpy.dtype) -> str:
    out = io.BytesIO()
    numpy.save(out, numpy.array(list(rows), kind), allow_pickle=False)
    _write(folder / f"{name}.npy", out.getvalue())
    return f"{name}.npy"


def _save_bytes(folder: Path, name: str, parts: Iterable[bytes]) -> str:
    with open(folder / f"{name}.bin.part", "wb") as file:
        file.writelines(parts)
    (folder / f"{name}.bin.part").replace(folder / f"{name}.bin")
    return f"{name}.bin"


def _save_blocks(folder: Path, blocks: Iterable[Tuple[int, int, bytes]]) -> List[str]:
    """`blocks` are (BLOCK_ID, type, bytes)."""
    rows = []

    def each() -> Iterator[bytes]:
        for block_id, block_type, data in blocks:
            rows.append((block_id, block_type))
            yield sealed(block_id, block_type, data)
    return [_save_bytes(folder, "blocks", each()), _save(folder, "blocks", rows, BLOCKS)]


def _load_blocks(folder: Path) -> Iterator[Tuple[int, bytes]]:
    with open(folder / "blocks.bin", "rb") as file:
        for block_id in _load(folder, "blocks")["id"].tolist():
            yield block_id, file.read((block_id & 0xFF) * SECTOR)


def _load(folder: Path, name: str) -> numpy.ndarray:
    return numpy.load(folder / f"{name}.npy", allow_pickle=False)


def load_report(work: Union[str, Path], step: str) -> dict:
    """The report of "ground" or "join"."""
    return json.loads((Path(work) / step / "report.json").read_text(encoding="utf-8"))


def _unless_done(folder: Path, inputs: dict, make: Callable[[], Tuple[List[str], Found]]) -> Optional[Found]:
    """What `make` gives behind the names of the files that it wrote; None when they are there already."""
    if _still_there(folder, DONE, inputs) is not None:
        return None
    folder.mkdir(parents=True, exist_ok=True)
    (folder / DONE).unlink(missing_ok=True)
    names, found = make()
    _put_mark(folder, DONE, inputs, names)
    return found


def _need(folder: Path, inputs: dict, what: str) -> Dict[str, list]:
    """The files of an earlier step: name -> size, sha256."""
    said = _still_there(folder, DONE, inputs)
    if said is None:
        raise ValueError(f"{what} is not done, or was made from something else than the work folder has now; do that first")
    return said["files"]


# ------------------------------------------------------------------ the ground
def _ground_inputs(work: Path, job: Job, cells: Collection[str]) -> dict:
    """`cells` are all of them, finished: a map without ground gets its main roads as far as its street tiles go."""
    return {"source": job.source.sha256, "options": _hash([job.box, job.tertiary, sorted(job.without), job.ground, job.place, asdict(job.grid), _area(job, _all_sizes(work, cells))]),
            "poi_table": job.poi_table, "national": _hash(_table_files(work, job)), "program": program(DRAWERS)}


def _all_sizes(work: Path, cells: Iterable[str]) -> numpy.ndarray:
    """The table `sizes` of all street tiles, in the order of their keys."""
    found = numpy.concatenate([load_table(cell_folder(work, name), "sizes") for name in cells])
    return found[numpy.lexsort((found["row"], found["column"]))]


def _area(job: Job, sizes: numpy.ndarray) -> Optional[Box]:
    """What all street tiles cover; None when there are none."""
    if not len(sizes):
        return None
    low, high = (job.grid.box((int(f(sizes["column"])), int(f(sizes["row"])))) for f in (numpy.min, numpy.max))
    return low[:2] + high[2:]


def draw(work: Union[str, Path], jobs: int = 1) -> Optional[dict]:
    """The tiles of the scale layers; `jobs` processes share the layers. It is one process that reads the whole map, as if it were built in one piece."""
    work = Path(work)
    job = load_job(work)
    stage("what the ground is made from")
    cells = finished_cells(work, job)
    job.source.refuse_changed()
    return _unless_done(work / "ground", _ground_inputs(work, job, cells), lambda: _draw(work, job, cells, jobs))


def _draw(work: Path, job: Job, cells: Mapping[str, Mapping[str, list]], jobs: int) -> Tuple[List[str], dict]:
    from .pbf import pbf_elements                                            # imports osmium when it is used
    for name, files in cells.items():
        refuse_damaged(cell_folder(work, name), files, ("sizes.npy",))
    stage("map data of the whole map")
    national, _ = load_shared(work, job)
    table, grid, root = _poi_table(work, job), job.grid, (job.grid.x0, job.grid.y0, job.grid.side)
    data = leave_out(read_extract(pbf_elements(job.source.file, job.box, table), table, job.tertiary, job.pedestrian, national=national, ground="ground" not in job.without),
                     job.without)
    give_back()
    stage("ground")
    report = {"drawn": bool(data.ground), "extent": data.graph.extent(), "notes": dict(data.notes)}
    if data.ground:
        from .ground import GroundRules, draw_ground                         # imports shapely
        drawn = draw_ground(data.ground, data.places, data.graph, root, job.place.country_id, rules=GroundRules(**job.ground), jobs=jobs)
        layers = drawn.layers
        report.update(areas=Counter(a.kind for a in data.ground.areas), lines=Counter(line.kind for line in data.ground.lines), faults=data.ground.faults, greens=drawn.greens,
                      left_out=drawn.left_out, others_left_out=drawn.others_left_out)
    else:
        layers = main_road_layer(data.graph, job.place, root, _area(job, _all_sizes(work, cells)) or (grid.x0, grid.y0, grid.x0, grid.y0))
    stage("files of the ground")
    folder = work / "ground"
    rows = [(index, int.from_bytes(block[4:6], "big"), box, len(block), line_count(block)) for index, tiles in layers.items() for box, block in tiles]
    _write_json(folder / "report.json", report)
    return [_save(folder, "tiles", rows, LAYER_TILES), _save_bytes(folder, "tiles", (block for tiles in layers.values() for _, block in tiles)), "report.json"], report


# ------------------------------------------------------------------ all cells together
def once(tied: Iterable[Tuple[Poi, Poi, float]]) -> List[Tuple[Poi, Poi]]:
    """Every object of OpenStreetMap once in each category, in the order of the whole map. Of several, the one that is nearest to its road stays; of equally near ones
    that on the road with the lower key. Cells that take their points from one table of the whole map (national.py) do not give an object twice; if they ever differ, a menu would
    list it twice."""
    best: Dict[tuple, tuple] = {}
    for poi, there, metres in tied:
        rank = metres, poi.road
        known = best.get((poi.source, poi.category))
        if known is None or rank < known[0]:
            best[poi.source, poi.category] = rank, poi, there
    return sorted(((poi, there) for _, poi, there in best.values()), key=lambda pair: pair[0])


def known_from(grid: TileGrid, parts: Sequence[Mapping[str, object]]) -> AllTiles:
    """What the cells say together. Each part has the tables of cells.py by name, all but `tiles`."""
    sizes = sorted(chain.from_iterable(part["sizes"][["column", "row", "bytes", "number_bytes"]].tolist() for part in parts))
    runs: List[Tuple[Label, Run]] = []
    ranges: Dict[Tuple[Key, int], Range] = {}
    for part in parts:
        labels = part["labels"]
        for column, row, offset, count, label, numbers in part["runs"].tolist():
            runs.append((labels[label], ((column, row), offset, count)))
            ranges[(column, row), offset] = tuple(numbers)
    runs.sort(key=lambda entry: entry[1][:2])

    def shares(towns: Collection[Town]) -> Dict[Town, List[TownShare]]:
        return {town: [part["towns"][town] for part in parts if town in part["towns"]] for town in towns}

    def tied() -> Tuple[List[Poi], List[Tuple[Poi, str]]]:
        found = once(chain.from_iterable(part["pois"].tied for part in parts))
        gone = dict(chain.from_iterable(part["pois"].left_out for part in parts))         # a road can be in several cells
        return [there._replace(number=i) for i, (_, there) in enumerate(found, 1)], sorted(gone.items(), key=lambda entry: entry[0])

    main = {key: street for part in parts for key, street in part["main"].items()}
    found = {(column, row): (size, number_size) for column, row, size, number_size in sizes}
    if len(found) < len(sizes):
        raise ValueError("two cells have the same street tile")
    return AllTiles(grid, found, {key: main.get(key) or StreetTile(key, Tile00()) for key in found}, runs, lambda run: ranges[run[0], run[1]], shares, tied)


def cut_off(nets: Mapping[str, Sequence[CellNet]]) -> Dict[str, bool]:
    """As `streets.cut_off_streets`, from the nets of every cell."""
    above: Dict[object, object] = {}

    def top(thing: object) -> object:
        while above.setdefault(thing, thing) != thing:
            above[thing] = thing = above[above[thing]]
        return thing

    every = {(name, i): net for name, own in nets.items() for i, net in enumerate(own)}
    for at, net in every.items():
        for point in net.rim:
            above[top((None, point))] = top(at)
    segments = Counter()
    for at, net in every.items():
        segments[top(at)] += net.segments
    main = max(segments, key=segments.get, default=None)
    joined = defaultdict(set)
    for at, net in every.items():
        for name in net.names:
            joined[name].add(top(at) == main)
    return {name: True not in found for name, found in sorted(joined.items()) if False in found}


def added_up(counts: Iterable[dict]) -> dict:
    """The counts of all cells (`cells.counts_of`) as one."""
    out: dict = {}
    for own in counts:
        for what, value in own.items():
            if isinstance(value, dict):
                value = Counter(out.get(what, {})) + Counter(value)
            elif isinstance(value, list):
                value = sorted({tuple(v) if isinstance(v, list) else v for v in chain(out.get(what, ()), value)})
            else:
                value += out.get(what, 0)
            out[what] = value
    elsewhere = set(out.pop("rules_elsewhere"))                              # these name a road that is in no tile, or not in those of one cell and its margin
    return {**out, "rules": [relation for relation in out["rules"] if relation not in elsewhere], "rules_elsewhere": sorted(elsewhere)}


class _Joined(NamedTuple):
    """Where the join starts from."""
    cells: Dict[str, dict]             # the files of each cell
    ground: Dict[str, list]
    inputs: dict


def _before_join(work: Path, job: Job, cells: Dict[str, dict]) -> _Joined:
    """The join follows from all that the cells follow from, so that after another job nobody takes the disc of the old one from here on. Not from the files of `--cuts`: to
    read all of them for every cell would take too long, and only `join` asks for them."""
    ground = _need(work / "ground", _ground_inputs(work, job, cells), "the ground")
    return _Joined(cells, ground, {"cells": _hash(cells), "ground": _hash(ground), "options": _hash([_cell_options(job, name) for name in cells]), "source": job.source.sha256,
                                   "donor": job.donor, "national": _hash(_table_files(work, job)), "program": program(JOINERS)})


def _files_of_cells(work: Path, job: Job) -> Dict[str, dict]:
    """Without asking whether they are still up to date: `join` has, and who comes after it compares them with what it joined."""
    found = {name: _said(cell_folder(work, name), DONE) for name in job.cells()}
    missing = [name for name, said in found.items() if said is None]
    if missing:
        raise ValueError(f"cell {missing[0]} is not finished, nor are {len(missing) - 1} others" if len(missing) > 1 else f"cell {missing[0]} is not finished")
    return {name: said["files"] for name, said in found.items()}


def join(work: Union[str, Path]) -> Optional[dict]:
    """Everything that needs all cells. It does not load their street tiles."""
    work = Path(work)
    job = load_job(work)
    stage("what the join is made from")
    before = _before_join(work, job, finished_cells(work, job))
    return _unless_done(work / "join", before.inputs, lambda: _join(work, job, before))


def _join(work: Path, job: Job, before: _Joined) -> Tuple[List[str], dict]:
    stage("tables of the cells")
    cells = before.cells
    for name, files in cells.items():
        refuse_damaged(cell_folder(work, name), files, [file for file in files if file != "tiles.pickle"])
    refuse_damaged(work / "ground", before.ground, ("tiles.npy", "report.json"))
    national, constants = load_shared(work, job)
    parts = {name: {table: load_table(cell_folder(work, name), table) for table in ("sizes", "runs", "labels", "towns", "main", "pois", "nets", "counts")} for name in cells}
    grid, places, drawn = job.grid, job.places(national), load_report(work, "ground")["drawn"]
    known = known_from(grid, list(parts.values()))
    if not known.sizes:
        raise ValueError("there are no roads in the area")
    joined = join_all(known, constants, job.place, drawn and "coarse" not in job.without)

    stage("layers")
    ready: Dict[int, List[Tuple[Box, Tuple[int, int]]]] = defaultdict(list)
    for layer, block_type, box, size, _ in _load(work / "ground", "tiles").tolist():
        ready[layer].append((tuple(box), (block_type, size)))
    ground = add_layers(joined, grid, ready, lambda block: joined.db.reserve(*block))
    joined.db.finish()
    blocks = list(joined.db.blocks())
    later = {*joined.block_ids.values(), *joined.number_blocks.values(), *chain.from_iterable(ground.values())}
    wrong = {block_id for block_id, _, data in blocks if data is None} ^ later
    if wrong:
        raise ValueError(f"block {min(wrong):#x} is filled and should not be, or the other way round")

    stage("files of the join")
    folder = work / "join"
    above = above_streets(joined.coarse, joined.coarse_ids, joined.block_ids, grid)
    report = _report(known, parts, joined, places)
    _write_json(folder / "report.json", report)
    return ["report.json", _save(folder, "numbers", ((*key, block_id, joined.number_blocks.get(key, 0)) for key, block_id in joined.block_ids.items()), NUMBERS),
            _save(folder, "above", ((*key, *found) for key, found in above.items()), ABOVE), _save(folder, "nodes", sorted(joined.coarse.nodes), POINTS),
            _save(folder, "ground", chain.from_iterable(ground.values()), numpy.dtype("<u4")), _save(folder, "disc", ((block_id, block_type) for block_id, block_type, _ in blocks), BLOCKS),
            *_save_blocks(folder, (block for block in blocks if block[2] is not None))], report


def _report(known: AllTiles, parts: Mapping[str, Mapping[str, object]], joined: JoinedTiles, places: Mapping[str, object]) -> dict:
    grid, coarse = known.grid, [t.tile for t in joined.coarse.tiles.values()]
    boxes = list(zip(*map(grid.box, known.sizes)))
    numbered: Dict[Tuple[str, str], bool] = defaultdict(bool)
    for part in parts.values():
        for run in part["runs"]:
            label = part["labels"][run["label"]]
            numbered[label.town, label.name] |= has_numbers(run)
    return {"bounds": [*to_wgs84(min(boxes[0]), min(boxes[1])), *to_wgs84(max(boxes[2]), max(boxes[3]))], "counts": added_up(part["counts"] for part in parts.values()),
            "largest": max(size for size, _ in known.sizes.values()),
            "coarse": {"left_out": joined.coarse.left_out, "tiles": len(coarse), "nodes": len(joined.coarse.nodes), "segments": sum(len(t.segs) for t in coarse),
                       "metres": sum(s.u16(0x0C) for t in coarse for s in t.segs), "turns": sum(len(s.turns) for t in coarse for s in t.segs),
                       "largest": max((t.used() for t in coarse), default=0)},
            "towns": len(joined.lists), "with_a_place": sum(town.name in places for town in joined.lists), "entries": sum(map(len, joined.lists.values())),
            "links": sum(len(links) for streets in joined.lists.values() for links in streets.values()), "links_left_out": sum(joined.links_left_out.values()),
            "streets": len(numbered), "streets_numbered": sum(numbered.values()),
            "pois": Counter(str(poi.category) for poi in joined.pois), "pois_national": sum(poi.national for poi in joined.pois), "pois_left_out": Counter(reason for _, reason in joined.pois_left_out),
            "cut_off": cut_off({name: part["nets"] for name, part in parts.items()})}


# ------------------------------------------------------------------ one cell with its links
def _beside(work: Path, job: Job, name: str) -> List[str]:
    """The cells whose tiles are named in those of this one."""
    edges, turns = (load_table(cell_folder(work, name), table) for table in ("edges", "turns"))
    return sorted({job.cell_of(key) for key in {*edges[["beyond_column", "beyond_row"]].tolist(), *turns[["to_column", "to_row"]].tolist()}})


def _link_inputs(work: Path, job: Job, name: str, cells: Mapping[str, dict], joined: Mapping[str, list]) -> dict:
    """Not all of the join: with another ground the street tiles are the same."""
    return {"cell": _hash(cells[name]), "beside": {other: _hash([cells[other][file] for file in ("edges.npy", "targets.npy")]) for other in _beside(work, job, name)},
            "join": _hash([joined[file] for file in ("numbers.npy", "above.npy", "nodes.npy")]), "options": _hash(asdict(job.grid)), "program": program(JOINERS)}


def link(work: Union[str, Path], name: str) -> Optional[int]:
    """Finishes the street tiles of a cell and says how many blocks that gives."""
    work = Path(work)
    job = load_job(work)
    job.cell_box(name)                                                       # refuses a name that is none
    stage("what the links are made from")
    before = _before_join(work, job, _files_of_cells(work, job))
    joined = _need(work / "join", before.inputs, "the join")
    return _unless_done(work / "links" / name, _link_inputs(work, job, name, before.cells, joined), lambda: _link(work, job, name, before.cells, joined))


def _link(work: Path, job: Job, name: str, cells: Mapping[str, Mapping[str, list]], joined: Mapping[str, list]) -> Tuple[List[str], int]:
    stage("street tiles of the cell")
    refuse_damaged(cell_folder(work, name), cells[name], ("tiles.pickle", "edges.npy", "turns.npy"))
    refuse_damaged(work / "join", joined, ("numbers.npy", "above.npy", "nodes.npy"))
    for other in _beside(work, job, name):
        refuse_damaged(cell_folder(work, other), cells[other], ("edges.npy", "targets.npy"))
    own, grid, folder = cell_folder(work, name), job.grid, work / "join"
    tiles: Dict[Key, StreetTile] = load_table(own, "tiles")
    ids = {(column, row): (tile, numbers) for column, row, tile, numbers in _load(folder, "numbers").tolist()}
    stage("links between tiles")
    x0, y0, x1, y1 = ((v - corner) // STEP for v, corner in zip(job.cell_box(name), (grid.x0, grid.y0) * 2))
    nodes = _load(folder, "nodes")
    nodes = nodes[(x0 <= nodes["u"]) & (nodes["u"] <= x1) & (y0 <= nodes["v"]) & (nodes["v"] <= y1)]
    mark_streets(tiles, {(column, row): Above(*found) for column, row, *found in _load(folder, "above").tolist() if (column, row) in tiles}, set(nodes.tolist()), grid)
    twins, targets = {}, {}
    for other in _beside(work, job, name):
        for column, row, u, v, x, y, offset in load_table(cell_folder(work, other), "edges").tolist():
            twins[(column, row), (x, y), (u, v)] = offset
        for column, row, index, offset, *road in load_table(cell_folder(work, other), "targets").tolist():
            targets[(column, row), index] = offset, road
    for column, row, index, _, x, y, to, *road in load_table(own, "turns").tolist():
        if targets.get(((x, y), to), (0, None))[1] != road:
            raise ValueError(f"tile {(column, row)}: a turn from segment {index} leads to segment {to} of tile {(x, y)} on way {road[0]}, and cell {job.cell_of((x, y))} has another "
                             "one there")
    link_street_tiles(tiles, {key: tile for key, (tile, _) in ids.items()}, grid, twins, {at: offset for at, (offset, _) in targets.items()})
    stage("blocks of the cell")
    blocks = [(block_id, int.from_bytes(data[4:6], "big"), data) for key, street in tiles.items() for block_id, data in street_blocks(street, *ids[key])]
    out = work / "links" / name
    return _save_blocks(out, blocks), len(blocks)


# ------------------------------------------------------------------ the image
class Written(NamedTuple):
    path: str
    size: int
    sha256: str
    cd_id: int
    carindb: str                       # its sha256


def put_blocks(out: BinaryIO, disc: numpy.ndarray, blocks: Iterable[Tuple[int, bytes]]) -> None:
    """Writes each block at its sector, counted from where `out` begins. They come in any order, but each of `disc`, the table disc.npy, once and no other."""
    missing = dict(disc.tolist())
    for block_id, data in blocks:
        if missing.pop(block_id, None) is None:
            raise ValueError(f"block {block_id:#x} is not on this disc, or there twice")
        out.seek((block_id >> 8) * SECTOR)
        out.write(data)
    if missing:
        block_id, block_type = min(missing.items())
        raise ValueError(f"{len(missing)} blocks are missing, the first is {block_id:#x} of type {block_type:#04x}")


def _ground_blocks(work: Path) -> Iterator[Tuple[int, bytes]]:
    with open(work / "ground" / "tiles.bin", "rb") as file:
        for block_id, tile in zip(_load(work / "join", "ground").tolist(), _load(work / "ground", "tiles")):
            yield block_id, sealed(block_id, int(tile["type"]), file.read(int(tile["bytes"])))


def _image_inputs(job: Job, ground: Mapping[str, list], joined: Mapping[str, list], links: Mapping[str, dict], cd_id: Optional[int]) -> dict:
    return {"join": _hash(joined), "ground": _hash(ground), "links": _hash(links), "title": job.place.name, "cd_id": cd_id, "donor": job.donor, "program": program(JOINERS)}


def write_image(work: Union[str, Path], out: Union[str, Path], cd_id: Optional[int] = None) -> Tuple[Written, bool]:
    """Writes the image and says whether that was needed. By default the CD-ID follows from the content, as for a map in one piece."""
    work, out = Path(work), Path(out).resolve()
    job = load_job(work)
    stage("what the image is made from")
    before = _before_join(work, job, _files_of_cells(work, job))
    joined = _need(work / "join", before.inputs, "the join")
    links = {name: _need(work / "links" / name, _link_inputs(work, job, name, before.cells, joined), f"linking cell {name}") for name in job.cells()}
    inputs = _image_inputs(job, before.ground, joined, links, cd_id)
    said = _still_there(work, "image.json", inputs)
    if said and list(said["files"]) == [str(out)] and sha256_of(out) == said["files"][str(out)][1]:
        return Written(**said["written"]), False
    (work / "image.json").unlink(missing_ok=True)
    stage("blocks at their places")
    for folder, files in (("join", joined), ("ground", before.ground), *((f"links/{name}", files) for name, files in links.items())):
        refuse_damaged(work / folder, files)
    _, constants = load_shared(work, job)
    carindb = io.BytesIO()
    put_blocks(carindb, _load(work / "join", "disc"), chain(_load_blocks(work / "join"), _ground_blocks(work), *(_load_blocks(work / "links" / name) for name in links)))
    data = carindb.getvalue()
    stage("image file")
    cd_id = default_cd_id(data) if cd_id is None else cd_id
    iso = build_image(data, constants, job.place.name, cd_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    _write(out, iso)
    written = Written(str(out), len(iso), sha256_of(out), cd_id, hashlib.sha256(data).hexdigest())
    _write_json(work / "image.json", {"inputs": inputs, "files": {str(out): [written.size, written.sha256]}, "written": written._asdict()})
    return written, True
