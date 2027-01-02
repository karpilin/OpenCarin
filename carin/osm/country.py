"""A map that is too large for one process, made in cells: the job, its work folder, and the run of one cell. join.py makes the disc of them;
tools/build_osm_country.py is the command.

    start(work, job, constants, poi_table)      writes the work folder: what all cells share, and the table of the whole map (national.py, made by light.py)
    cut_cells(work)                             a file with map data for every cell, out of that of the whole map (cuts.py), when the job has a folder for them
    run_cell(work, "1_2")                       the files of one cell (cells.py), in a process of its own, before, after or beside those of the others

A cell is a square of `Job.cell_side` CARIN units, counted from the south-west corner of the grid of the map: "1_2" is the second column, the third row.
It owns the street tiles whose south-west corner is in it, lower sides included. It reads its square and a margin around it, with every object whole, and
makes the same tiles as the map in one piece. All tiles have the size that the job says.

The work folder:

    job.json               the job: all options, so that no cell can be made with others. Written last, and with it the cells and their squares to look at
    donor.pickle           the constants of the donor disc
    poi_categories.toml    the table of points of interest, a copy; not for a map without them
    national/              the table of the whole map, squares.npy: where it has roads, and made.json: what they were made from, sha256 of its files
    cells/1_2/             the files of a cell, and done.json: what they were made from, size and sha256 of each

made.json and done.json come last and go first. So a run that was broken off leaves none, and its work is done again, while work whose inputs are still the same
is not. Inputs are the file with the map data, the options that matter for it, the tables above, and the program: the source of the modules that do the work,
and the versions of Python and of the libraries that they use. Who reads the files of an earlier step compares their sha256 first.

Two runs of one cell at the same time would write over each other; nothing stops that.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
import pickle
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from platform import python_version
from typing import TYPE_CHECKING, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Tuple, Union

from carin.parser.iso import to_carin, to_wgs84
from carin.serializer.database import LARGEST_CELL, Box, DonorConstants, cell_size

from .cells import CellTables, tables_of
from .disc import CellTiles, cell_tiles, home_centre, places_of_towns
from .extract import NoRoads, leave_out, read_extract
from .graph import LonLat, Plane, RoadGraph
from .national import National, load_national
from .places import centres
from .pois import PoiTable, read_poi_table
from .rules import Placed
from .streets import Key, Place, TileGrid, TileTooLarge
from .timing import stage

if TYPE_CHECKING:
    from .cuts import Cut

CELL_SIDE = 2_097_152                  # CARIN units: 42 km from south to north, 26 km from west to east at 51 N. A street cell 0x09 of the GB CD 21462
MARGIN = 2_000.0                       # metres around a cell: enough for its house numbers in Birmingham and London, where 300 m was not
FORMAT = 1                             # of the files of a cell; a new number makes all of them again
JOB, MADE, DONE, DONOR, POI_TABLE = "job.json", "made.json", "done.json", "donor.pickle", "poi_categories.toml"
SQUARES = "squares.npy"
READERS = ("carin.osm.light",)                         # the modules that make the table of the whole map; with what they import
MAKERS = ("carin.osm.national", "carin.osm.pbf", "carin.osm.country")        # and those that make a cell
LIBRARIES = ("numpy", "osmium", "shapely")             # another version of them can give other bytes


class Source(NamedTuple):
    """A file with map data, as it was when the job was made."""
    file: str
    size: int
    modified: int                      # nanoseconds
    sha256: str

    @classmethod
    def of(cls, path: Union[str, Path]) -> "Source":
        path = Path(path).resolve()
        found = path.stat()
        return cls(str(path), found.st_size, found.st_mtime_ns, sha256_of(path))

    def refuse_changed(self) -> None:
        """ValueError when the file is another one now. It is read through only when its time or size says so."""
        now = Path(self.file).stat()
        if now.st_size != self.size or (now.st_mtime_ns != self.modified and sha256_of(self.file) != self.sha256):
            raise ValueError(f"{self.file} has changed since the job was made; make the job again")


@dataclass(frozen=True)
class Job:
    source: Source                     # a file in PBF with all of the map
    box: Tuple[float, float, float, float]     # of the map: west, south, east, north in degrees
    grid: TileGrid                     # of the street tiles of the whole map. Their size is final
    place: Place
    cuts: Optional[str] = None         # a folder with a file <cell>.osm.pbf for every cell, cut out of `source`; None: every cell reads `source`
    cell_side: int = CELL_SIDE
    margin: float = MARGIN
    centre: Optional[LonLat] = None    # of the town of `place`, when it was given
    without: Tuple[str, ...] = ()      # features left out
    tertiary: str = "all"
    road_tolerance: float = 2.0
    ground: Mapping[str, object] = field(default_factory=dict)      # what a build can choose about the ground: fields of ground.GroundRules. No cell reads them
    donor: str = ""                    # sha256 of donor.pickle
    poi_table: Optional[str] = None    # and of the table of points of interest; None: a map without them

    def __post_init__(self):
        if self.cell_side <= 0 or self.cell_side % self.grid.width or self.cell_side % self.grid.height:
            raise ValueError(f"a cell of {self.cell_side} units does not hold whole tiles of {self.grid.width} x {self.grid.height}")
        grid = self.grid
        if cell_size(grid.side // min(grid.width, grid.height), 1) > LARGEST_CELL:
            raise ValueError(f"the index of the disc cannot hold a square of {grid.side} units in tiles of {grid.width} x {grid.height}: the map is too large for tiles of this size")
        plane = Plane(min(map(abs, self.box[1::2])))
        (west, south), (east, north) = to_wgs84(0, 0), to_wgs84(self.grid.width, self.grid.height)
        needed = max((east - west) * plane.kx, (north - south) * plane.ky)
        if self.margin < needed:                                             # a ban names a segment of the next tile by its index: that tile must be whole
            raise ValueError(f"a margin of {self.margin:g} m is less than a street tile, {math.ceil(needed)} m")
        if not self.cells():
            raise ValueError(f"the map box {self.box} is outside the grid")

    # -------------------------------------------------------------- cells
    def cells(self) -> List[str]:
        """The cells that have a part of the map box."""
        west, south, east, north = self.limits
        across = lambda low, high, corner: range(max(0, (low - corner) // self.cell_side), min(-(-self.grid.side // self.cell_side), -((corner - high) // self.cell_side)))
        return [f"{i}_{j}" for i in across(west, east, self.grid.x0) for j in across(south, north, self.grid.y0)]

    @property
    def limits(self) -> Box:
        """The map box in CARIN units."""
        return to_carin(*self.box[:2]) + to_carin(*self.box[2:])

    def cell_box(self, name: str) -> Box:
        """The square of a cell, CARIN units."""
        if name not in self.cells():
            raise ValueError(f"the map has no cell {name}; it has {', '.join(self.cells())}")
        i, j = map(int, name.split("_"))
        x, y = self.grid.x0 + i * self.cell_side, self.grid.y0 + j * self.cell_side
        return x, y, x + self.cell_side, y + self.cell_side

    def cell_of(self, key: Key) -> str:
        """The cell that owns a street tile."""
        return f"{key[0] * self.grid.width // self.cell_side}_{key[1] * self.grid.height // self.cell_side}"

    def read_box(self, name: str, more: float = 0.0) -> Tuple[float, float, float, float]:
        """The square of a cell with its margin, and so many metres `more`, in degrees."""
        x0, y0, x1, y1 = self.cell_box(name)
        (west, south), (east, north) = to_wgs84(x0, y0), to_wgs84(x1, y1)
        plane = Plane(max(abs(south), abs(north)))
        dx, dy = (self.margin + more) / plane.kx, (self.margin + more) / plane.ky
        return west - dx, south - dy, east + dx, north + dy

    def source_of(self, name: str) -> Path:
        """The file that a cell reads."""
        return Path(self.cuts) / f"{name}.osm.pbf" if self.cuts else Path(self.source.file)

    # -------------------------------------------------------------- what follows from the whole map
    @property
    def pedestrian(self) -> bool:
        return "pedestrian" not in self.without

    def places(self, national: National) -> Dict[str, List[LonLat]]:
        """Where the middle of each town and district can be (`disc.places_of_towns`), the same as for the map in one piece."""
        known = {} if "towns" in self.without else centres(national.places)
        return places_of_towns(self.place, home_centre(self.place, self.centre, known, self.box), known)

    # -------------------------------------------------------------- file
    def save(self, work: Union[str, Path]) -> None:
        _write_json(Path(work) / JOB, {**asdict(self), "cells": {name: self.cell_box(name) for name in self.cells()}})


def load_job(work: Union[str, Path]) -> Job:
    path = Path(work) / JOB
    if not path.is_file():
        raise ValueError(f"{work} has no {JOB}: make the job first")
    found = json.loads(path.read_text(encoding="utf-8"))
    del found["cells"]
    found.update(source=Source(*found["source"]), grid=TileGrid(**found["grid"]), place=Place(*found["place"]), box=tuple(found["box"]),
                 centre=found["centre"] and tuple(found["centre"]), without=tuple(found["without"]),
                 ground={name: {int(layer): metres for layer, metres in value.items()} if isinstance(value, dict) else value for name, value in found["ground"].items()})
    return Job(**found)


# ------------------------------------------------------------------ files and what they were made from
def sha256_of(path: Union[str, Path]) -> str:
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else _digest(file)


def _digest(file) -> str:
    """The same before Python 3.11."""
    found = hashlib.sha256()
    for part in iter(lambda: file.read(1 << 20), b""):
        found.update(part)
    return found.hexdigest()


def _write(path: Path, data: bytes) -> None:
    """It gets its name when it is complete."""
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    os.replace(part, path)


def _write_json(path: Path, data: object) -> None:
    _write(path, json.dumps(data, indent=1, sort_keys=True).encode())


def _hash(data: object) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def program(modules: Iterable[str]) -> str:
    """sha256 of the source of these modules and of all of this package that they import at their head, whatever the line ends, and of the versions of Python and of
    the LIBRARIES that any of them names. What a function imports from this package when it runs, such as the ground, is not among them."""
    top, found, todo = Path(__file__).resolve().parents[2], {"python": python_version()}, list(modules)
    while todo:
        name = todo.pop()
        if name in LIBRARIES:
            found[name] = _version(name)
            continue
        path = top.joinpath(*name.split("."))
        path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
        if name in found or not path.is_file():                              # a name can also be one of a class or function
            continue
        now = path.stat()
        found[name], imported = _source(name, path, now.st_mtime_ns, now.st_size)
        todo += imported
    return _hash(found)


def _version(library: str) -> Optional[str]:
    try:
        return version(library)
    except PackageNotFoundError:                                             # a job without ground needs no shapely
        return None


@lru_cache(maxsize=None)
def _source(name: str, path: Path, modified: int, size: int) -> Tuple[str, Tuple[str, ...]]:
    """sha256 of the source of a module, and the names that it imports from this package, with the LIBRARIES that it uses anywhere; read again when the file has
    another time or size."""
    text, todo = path.read_bytes().replace(b"\r\n", b"\n"), [name.rpartition(".")[0] or name]
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)) and not getattr(node, "level", 0):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module]
            todo += [library for library in (name.split(".")[0] for name in names) if library in LIBRARIES]
    for node in tree.body:
        if isinstance(node, ast.Import):
            todo += [alias.name for alias in node.names if alias.name.startswith("carin.")]
        elif isinstance(node, ast.ImportFrom):
            base = ".".join(filter(None, (package.rsplit(".", node.level - 1)[0] if node.level else "", node.module)))
            if base.split(".")[0] == "carin":
                todo += [base, *(f"{base}.{alias.name}" for alias in node.names)]
    return hashlib.sha256(text).hexdigest(), tuple(todo)


def _said(folder: Path, mark: str) -> Optional[dict]:
    """What `mark` says of the files in a folder, when they are all there."""
    try:
        said = json.loads((folder / mark).read_text(encoding="utf-8"))
        whole = "inputs" in said and all((folder / name).stat().st_size == size for name, (size, _) in said["files"].items())
    except (OSError, ValueError, KeyError):
        return None
    return said if whole else None


def _still_there(folder: Path, mark: str, inputs: object) -> Optional[dict]:
    """The same, when they were made from these inputs."""
    said = _said(folder, mark)
    return said if said and said["inputs"] == inputs else None


def refuse_damaged(folder: Path, files: Mapping[str, list], names: Optional[Iterable[str]] = None) -> None:
    """ValueError when one of these files, by default all, has other bytes than those that were written: a disk can lose the last ones when the power fails, and keeps the
    size, which is all that `_said` looks at. The mark of the folder goes, so that the next run makes them again."""
    for name in files if names is None else names:
        if sha256_of(folder / name) != files[name][1]:
            for mark in (MADE, DONE):
                (folder / mark).unlink(missing_ok=True)
            raise ValueError(f"{folder / name} is damaged. Run the same once more with `all`, or from the step that wrote it: it makes the file again")


def _put_mark(folder: Path, mark: str, inputs: object, names: Iterable[str]) -> None:
    _write_json(folder / mark, {"inputs": inputs, "files": {name: [(folder / name).stat().st_size, sha256_of(folder / name)] for name in names}})


# ------------------------------------------------------------------ the job
def _table_inputs(job: Job) -> dict:
    return {"source": job.source.sha256, "options": _hash([job.box, job.tertiary, job.pedestrian]), "poi_table": job.poi_table, "program": program(READERS)}


def start(work: Union[str, Path], job: Job, constants: DonorConstants, poi_table: Optional[Path] = None) -> Tuple[Job, bool]:
    """Writes the work folder for `job`, over an older one, and says whether the table of the whole map had to be made. `donor` and `poi_table` of the
    job are filled in. `poi_table` is the file with the table; None for a map without points of interest."""
    work = Path(work)
    work.mkdir(parents=True, exist_ok=True)
    (work / JOB).unlink(missing_ok=True)
    _write(work / DONOR, pickle.dumps(constants, 5))
    if poi_table:
        _write(work / POI_TABLE, Path(poi_table).read_bytes())
    job = Job(**{**vars(job), "donor": sha256_of(work / DONOR), "poi_table": sha256_of(work / POI_TABLE) if poi_table else None})
    folder, inputs = work / "national", _table_inputs(job)
    made = _still_there(folder, MADE, inputs) is None
    if made:
        (folder / MADE).unlink(missing_ok=True)
        _make_table(folder, job, _poi_table(work, job))
        _put_mark(folder, MADE, inputs, sorted(p.name for p in folder.iterdir() if p.suffix in (".npy", ".pickle")))
    job.save(work)
    return job, made


def _make_table(folder: Path, job: Job, table: Optional[PoiTable]) -> None:
    import numpy
    from .light import national_of_file
    national, squares = national_of_file(job.source.file, job.box, table, job.tertiary, job.pedestrian, scratch=folder)
    national.save(folder)
    with open(folder / SQUARES, "wb") as file:
        numpy.save(file, squares, allow_pickle=False)


def cells_without_roads(work: Union[str, Path], job: Job) -> List[str]:
    """The cells that read no road, by the table of the whole map: those at sea, and a few mountains."""
    import numpy
    from .light import SQUARE
    from .pbf import UNITS
    x, y = numpy.load(Path(work) / "national" / SQUARES, allow_pickle=False).T * (SQUARE / UNITS)
    size, found = SQUARE / UNITS, []
    for name in job.cells():
        west, south, east, north = job.read_box(name)
        if not ((x + size >= west) & (x <= east) & (y + size >= south) & (y <= north)).any():
            found.append(name)
    return found


def cut_cells(work: Union[str, Path]) -> Iterator["Cut"]:
    """Cuts the map data into the files that the job says the cells read, those that are not there."""
    from .cuts import AROUND, cut
    job = load_job(work)
    if not job.cuts:
        raise ValueError("the job has no folder for the files of its cells: make it with --cuts FOLDER")
    refuse_damaged(Path(work) / "national", _table_files(Path(work), job), (SQUARES,))
    job.source.refuse_changed()
    yield from cut(job.source.file, {name: job.read_box(name, AROUND) for name in job.cells()}, job.cuts, job.source.sha256, cells_without_roads(work, job))


def _poi_table(work: Path, job: Job) -> Optional[PoiTable]:
    return read_poi_table(work / POI_TABLE) if job.poi_table else None


def load_shared(work: Union[str, Path], job: Job) -> Tuple[National, DonorConstants]:
    """The table of the whole map and the constants of the donor."""
    work = Path(work)
    _refuse_others(work, job)
    said = _said(work / "national", MADE)
    if said is None:
        raise ValueError(f"{work / 'national'} is not finished; make the job again")
    refuse_damaged(work / "national", said["files"])
    return load_national(work / "national"), load_constants(work, job)


def load_constants(work: Union[str, Path], job: Job) -> DonorConstants:
    """Those of the donor alone."""
    _refuse_others(Path(work), job)
    with open(Path(work) / DONOR, "rb") as file:
        return pickle.load(file)


# ------------------------------------------------------------------ one cell
def cell_folder(work: Union[str, Path], name: str) -> Path:
    return Path(work) / "cells" / name


def _table_files(work: Path, job: Job) -> Dict[str, list]:
    """Size and sha256 of the files of the table of the whole map. ValueError when it is not that of the job."""
    table = _still_there(work / "national", MADE, _table_inputs(job))
    if table is None:
        raise ValueError(f"{work / 'national'} is not the table of this job, or was made by another version of the program; make the job again")
    return table["files"]


def _refuse_others(work: Path, job: Job) -> None:
    for file, known in ((DONOR, job.donor), (POI_TABLE, job.poi_table)):
        if known and sha256_of(work / file) != known:
            raise ValueError(f"{work / file} is not that of the job; make the job again")


def _shared_inputs(work: Path, job: Job) -> dict:
    """What the files of every cell follow from. ValueError when the work folder does not belong together."""
    _refuse_others(work, job)
    return {"donor": job.donor, "poi_table": job.poi_table, "national": _hash(_table_files(work, job)), "program": program(MAKERS)}


def _cell_options(job: Job, name: str) -> list:
    """What of the job the files of a cell follow from. `join` and all that comes after it ask for the same of all cells."""
    return [FORMAT, job.box, asdict(job.grid), job.cell_box(name), job.margin, job.place, job.centre, sorted(job.without), job.tertiary, job.road_tolerance]


def _cell_inputs(shared: dict, job: Job, name: str) -> dict:
    """What the files of a cell follow from: `_shared_inputs`, and its own."""
    if job.cuts:
        from .cuts import refuse_damaged_cut
        source = sha256_of(job.source_of(name))
        refuse_damaged_cut(job.source_of(name), source)
    else:
        job.source.refuse_changed()
        source = job.source.sha256
    return {**shared, "source": source, "options": _hash(_cell_options(job, name))}


def finished_cells(work: Union[str, Path], job: Job) -> Dict[str, Dict[str, list]]:
    """Size and sha256 of the files of every cell, by its name and theirs. ValueError when one of the cells is not there, or made from something else than the
    work folder has now."""
    shared = _shared_inputs(Path(work), job)
    found = {name: _still_there(cell_folder(work, name), DONE, _cell_inputs(shared, job, name)) for name in job.cells()}
    missing = [name for name, said in found.items() if said is None]
    if missing:
        raise ValueError(f"{len(missing)} of {len(found)} cells are not done, or were made from something else than the work folder has now: {' '.join(missing)}")
    return {name: said["files"] for name, said in found.items()}


def run_cell(work: Union[str, Path], name: str) -> Optional[CellTables]:
    """Makes the files of a cell and returns what is in them; None when they are there already. A cell without roads has files too, with nothing in them."""
    work = Path(work)
    job = load_job(work)
    stage("what the cell is made from")
    job.cell_box(name)                                                       # refuses a name that is none
    folder, inputs = cell_folder(work, name), _cell_inputs(_shared_inputs(work, job), job, name)
    if _still_there(folder, DONE, inputs) is not None:
        return None
    (folder / DONE).unlink(missing_ok=True)
    tables = make_cell(work, job, name)
    stage("files of the cell")
    _put_mark(folder, DONE, inputs, tables.save(folder))
    return tables


def _refuse_small_cut(job: Job, name: str) -> None:
    """ValueError when the file of a cell does not reach as far as the cell reads. Of roads that are missing one would hear later, but not of houses: they would only
    be gone from the disc."""
    from .pbf import box_of
    path, found = job.source_of(name), box_of(job.source_of(name))           # also of one that cuts.py made: with another margin it can be too small
    if found is None:
        raise ValueError(f"{path} does not say which box it was cut with: cut it with `osmium extract --set-bounds`")
    needed = tuple(f(a, b) for f, a, b in zip((max, max, min, min), job.read_box(name), job.box))             # nothing is read beyond the map
    if any(a > b + 1e-6 for a, b in zip((*found[:2], *needed[2:]), (*needed[:2], *found[2:]))):
        raise ValueError(f"{path} was cut with the box {','.join(f'{v:.5f}' for v in found)}, and cell {name} reads {','.join(f'{v:.5f}' for v in needed)}: cut it with a larger one")


def make_cell(work: Path, job: Job, name: str) -> CellTables:
    """The tables of a cell, from its file with map data and what all cells share."""
    from .pbf import pbf_elements                                            # imports osmium when it is used
    if job.cuts:
        _refuse_small_cut(job, name)
    national, constants = load_shared(work, job)
    table, places, square = _poi_table(work, job), job.places(national), job.cell_box(name)
    stage("map data of the cell")
    try:
        data = leave_out(read_extract(pbf_elements(job.source_of(name), job.box, table, part=job.read_box(name)), table, job.tertiary, job.pedestrian,
                                      national=national, ground=False), job.without)
    except NoRoads:
        return tables_of(CellTiles(job.grid, {}, Placed(0, 0, ())), RoadGraph(()), (), (), places)
    try:
        cells = cell_tiles(data.graph, job.grid, constants, job.place, box=job.box, rules=data.rules, closed=data.closed, addresses=data.addresses,
                           pois=data.pois.pois, road_tolerance=job.road_tolerance, cell=square)
    except TileTooLarge as e:
        raise TileTooLarge(f"cell {name}: {e}. All street tiles of a job have one size, here {job.grid.width} x {job.grid.height} units: make the job with smaller ones") from None
    stage("tables of the cell")
    return tables_of(cells, data.graph, data.rules, data.pois.pois, places)
