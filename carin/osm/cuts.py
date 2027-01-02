"""The file of a whole country cut into one for every cell, by the command osmium (package osmium-tool).

    for line in cut_cells(work): print(line)                 a job (country.py) with a folder for the cuts: FOLDER/1_2.osm.pbf and so on
    for done in cut("country.osm.pbf", {"1_2": (west, south, east, north), ...}, folder, mark): ...      or any boxes

A cut has every object whole that is in its box, as `osmium extract --strategy smart` with the types multipolygon, boundary and site gives it, and says its box
(--set-bounds). The box is that which the cell reads and AROUND more on each side.

To know what belongs to one cut the command keeps marks for every id up to the largest there is: 4 GB with the ids of today, however small the cell is, and 3 seconds
to begin with. So it makes one cut at a time. What makes this bearable is the order: a large file with many cells is first cut into a part for the west and one for the
east, or for south and north, so that the whole file is read twice, its halves twice each, and a cell is cut out of a file that is not much larger than the cell.

What is cut is not cut again. marks.json in the folder has for every cut the map data and the box it was made from, and its sha256, which the cell compares before it reads the
file; a part between has the first two in its name. A file that is not in marks.json was put there by somebody else: it stays as it is, and the cell looks whether it is large
enough. Whether it is from the same map data nobody can tell. A cell without a road gets a file with nothing in it.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Dict, Iterator, List, Mapping, NamedTuple, Sequence, Tuple, Union

AROUND = 5_000.0                       # metres around what a cell reads: with the margin of 2,000 m this is 7 km around the cell
FEW, WORTH = 5, 1.2e9                  # a file is cut into parts first when it has more cells than FEW + WORTH / its bytes: measured, where that begins to save time
MARKS, PARTS = "marks.json", "parts"
SMART = ("--strategy", "smart", "--option", "types=multipolygon,boundary,site", "--set-bounds")

Box = Tuple[float, float, float, float]


class Cut(NamedTuple):
    """What was done: a file, for these cells."""
    path: Path
    names: Tuple[str, ...]
    part: bool                         # it is only there to be cut further
    seconds: float
    size: int


def _extract(source: Path, box: Box, out: Path) -> None:
    """The file gets its name when it is complete."""
    half = out.with_name("half." + out.name)
    command = ["osmium", "extract", *SMART, "--no-progress", "--overwrite", "-f", "pbf", "-b", ",".join(f"{v:.7f}" for v in box), str(source), "-o", str(half)]
    try:
        done = subprocess.run(command, capture_output=True, text=True)
    except FileNotFoundError:
        raise ValueError("to cut the map into cells the command osmium is needed (Debian and Ubuntu: the package osmium-tool)") from None
    if done.returncode:
        half.unlink(missing_ok=True)
        said = done.stderr.strip() or ("it was stopped; it needs some 4 GB of memory" if done.returncode < 0 else "no word why")
        raise ValueError(f"osmium could not cut {out.name} out of {source}: {said}")
    os.replace(half, out)


def _empty(box: Box, out: Path) -> None:
    """A file without an object that says its box."""
    import osmium
    half = out.with_name("half." + out.name)
    half.unlink(missing_ok=True)
    header = osmium.io.Header()
    header.add_box(osmium.osm.Box(*box))
    with osmium.SimpleWriter(str(half), header=header):
        pass
    os.replace(half, out)


def _around(boxes: Sequence[Box]) -> Box:
    return tuple(f(box[k] for box in boxes) for k, f in enumerate((min, min, max, max)))


def _halves(boxes: Mapping[str, Box]) -> List[Dict[str, Box]]:
    """The cells in the west and those in the east, or south and north, whichever way they reach farther."""
    west, south, east, north = _around(list(boxes.values()))
    side = 0 if (east - west) * 0.6 >= north - south else 1           # a degree of longitude is some 0.6 of one of latitude here
    order = sorted(boxes, key=lambda name: (boxes[name][side], name))
    return [{name: boxes[name] for name in order[:len(order) // 2]}, {name: boxes[name] for name in order[len(order) // 2:]}]


def cut(source: Union[str, Path], boxes: Mapping[str, Box], folder: Union[str, Path], mark: str, empty: Sequence[str] = ()) -> Iterator[Cut]:
    """Writes FOLDER/<name>.osm.pbf for every box that has none yet, and tells of each file as it is done. `mark` says which map data `source` is, such as its sha256; `empty`
    are the boxes with nothing in them."""
    source, folder = Path(source), Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    marks = _marks(folder)
    made_from = {name: [mark, *(round(v, 7) for v in box), name in empty] for name, box in boxes.items()}
    path = lambda name: folder / f"{name}.osm.pbf"
    todo = {name: box for name, box in boxes.items() if not path(name).is_file() or (name in marks and (marks[name]["from"] != made_from[name] or not marks[name]["sha256"]))}

    def told(out: Path, names: Sequence[str], part: bool, began: float) -> Cut:
        return Cut(out, tuple(names), part, time.perf_counter() - began, out.stat().st_size)

    def finish(name: str, work, *about) -> Cut:
        began = time.perf_counter()
        path(name).unlink(missing_ok=True)                             # then the mark, then the new one: a mark without a file says nothing
        marks[name] = {"from": made_from[name], "sha256": ""}
        _put(folder, marks)
        work(*about, path(name))
        marks[name]["sha256"] = _sha256(path(name))
        _put(folder, marks)
        return told(path(name), [name], False, began)

    def go_on(file: Path, some: Dict[str, Box]) -> Iterator[Cut]:
        """`some` are also those that are there already, so that the parts are the same when a run goes on."""
        left = [name for name in some if name in todo]
        if len(left) <= FEW + WORTH / max(1, file.stat().st_size):
            for name in left:
                yield finish(name, _extract, file, todo.pop(name))
            return
        for half in _halves(some):
            if todo.keys().isdisjoint(half):
                continue
            box, began = _around(list(half.values())), time.perf_counter()
            part = folder / PARTS / f"{mark[:12]}_{'_'.join(f'{v:.5f}' for v in box)}.osm.pbf"
            if not part.is_file():
                _extract(file, box, part)
                yield told(part, list(half), True, began)
            yield from go_on(part, half)
            part.unlink()

    for name in [name for name in todo if name in empty]:
        yield finish(name, _empty, todo.pop(name))
    if todo:
        (folder / PARTS).mkdir(exist_ok=True)
        yield from go_on(source, {name: box for name, box in boxes.items() if name not in empty})
        for left in (folder / PARTS).iterdir():                        # of a run that was broken off and wanted other cells
            left.unlink()
        (folder / PARTS).rmdir()


def _sha256(path: Path) -> str:
    found = hashlib.sha256()
    with open(path, "rb") as file:
        for part in iter(lambda: file.read(1 << 20), b""):
            found.update(part)
    return found.hexdigest()


def refuse_damaged_cut(path: Path, sha256: str) -> None:
    """ValueError when this file, which has this sha256 now, is a cut that `cut` made and not what it was then: one that ends too early can still be read, and its cell would be
    without the streets that are gone. It gets another name, so that the next run cuts it again and a file that somebody put in its place is not lost."""
    made = _marks(path.parent).get(path.name.removesuffix(".osm.pbf"))
    if made and made["sha256"] != sha256:
        aside = path.with_name("damaged." + path.name)
        os.replace(path, aside)
        raise ValueError(f"{path} is not what `cut` wrote: it is damaged, or another file was put in its place. It is called {aside.name} now. Run the same once more with "
                         f"`all`, or from `cut`: it cuts the file again. To use a file of your own, take its cell out of {MARKS} first")


def by_hand(folder: Union[str, Path], names: Sequence[str]) -> List[str]:
    """Those of these cells whose file is there and was not made by `cut`."""
    marks = _marks(Path(folder))
    return [name for name in names if name not in marks and (Path(folder) / f"{name}.osm.pbf").is_file()]


def _marks(folder: Path) -> Dict[str, dict]:
    try:
        return json.loads((folder / MARKS).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def _put(folder: Path, marks: Mapping[str, dict]) -> None:
    half = folder / ("half." + MARKS)
    half.write_text(json.dumps(marks, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(half, folder / MARKS)
