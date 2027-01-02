"""The file of a whole map cut into one for every cell (no disc, no OSM data): with the command osmium where there is one, and else what is asked of it."""
import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("numpy")
osmium = pytest.importorskip("osmium")
pytest.importorskip("tomllib")

from carin.osm import cuts  # noqa: E402
from carin.osm.country import cell_folder, cells_without_roads, cut_cells, run_cell, start  # noqa: E402
from carin.osm.cuts import cut  # noqa: E402
from carin.osm.pbf import box_of  # noqa: E402
from tests.test_osm_country import BOX, NAMES, TABLE, constants, invented, job_for  # noqa: E402
from tests.test_osm_extract import node, rel, square, way  # noqa: E402
from tests.test_osm_pbf import written  # noqa: E402
from tools import build_osm_country as tool  # noqa: E402

real = pytest.mark.skipif(not shutil.which("osmium"), reason="no command osmium")
BOXES = {f"{i}_{j}": (i * 0.01, 50 + j * 0.01, i * 0.01 + 0.012, 50 + j * 0.01 + 0.012) for i in range(4) for j in range(3)}


@pytest.fixture(autouse=True)
def every_file_is_large(monkeypatch):
    monkeypatch.setattr(cuts, "FEW", 3)
    monkeypatch.setattr(cuts, "WORTH", 0)


@pytest.fixture()
def asked(monkeypatch):
    """[(source, box, file), ...]: what the command is asked for; it copies its input. asked.fail: the name of a file that it does not make."""
    class Asked(list):
        fail = ""
    seen = Asked()

    def run(command, **options):
        assert command[:2] == ["osmium", "extract"] and "--set-bounds" in command and command[command.index("--strategy") + 1] == "smart" and "--overwrite" in command
        assert "types=multipolygon,boundary,site" in command and command[command.index("-f") + 1] == "pbf"
        source, out = Path(command[-3]), Path(command[-1])
        name = out.name.removeprefix("half.")
        seen.append((source.name, tuple(map(float, command[command.index("-b") + 1].split(","))), name))
        out.write_bytes(source.read_bytes())
        return subprocess.CompletedProcess(command, int(name == seen.fail), "", "no room\n")
    monkeypatch.setattr(cuts.subprocess, "run", run)
    return seen


def names(done):
    return [c.names[0] for c in done if not c.part]


def test_large_maps_are_cut_in_halves_first(tmp_path, asked):
    (tmp_path / "map.pbf").write_bytes(b"map")
    done, parts = [], []
    for c in cut(tmp_path / "map.pbf", BOXES, tmp_path / "cuts", "1"):
        done.append(c)
        parts.append(len(list((tmp_path / "cuts" / "parts").iterdir())))
    assert max(parts) == 2                                                                           # a part goes when its cells are there
    assert sorted(names(done)) == sorted(BOXES) and {p.name for p in (tmp_path / "cuts").iterdir()} == {"marks.json", *(f"{name}.osm.pbf" for name in BOXES)}
    whole = {file for source, _, file in asked if source == "map.pbf"}
    assert len(whole) == 2 and not whole & {f"{name}.osm.pbf" for name in BOXES}                     # the whole file is read twice
    boxes = {file: box for _, box, file in asked}
    for source, box, file in asked:                                                                  # what is cut out lies in what it is cut out of
        around = boxes.get(source, (-180, -90, 180, 90))
        assert all(a <= b for a, b in zip(around[:2], box)) and all(a >= b for a, b in zip(around[2:], box)), file
    for name, box in BOXES.items():
        assert boxes[f"{name}.osm.pbf"] == pytest.approx(box)
    assert all(len(c.names) > 1 for c in done if c.part) and all(c.size == 3 for c in done)
    assert max(sum(source == part for source, _, _ in asked) for part in boxes) <= 3


def test_small_files_are_not_cut_into_parts(tmp_path, asked, monkeypatch):
    (tmp_path / "map.pbf").write_bytes(b"map")
    for worth, parts in ((30, 0), (26, 2)):                                                          # bytes: 3 + 30 / 3 cells at once, or 3 + 26 / 3
        monkeypatch.setattr(cuts, "WORTH", worth)
        assert sum(c.part for c in cut(tmp_path / "map.pbf", BOXES, tmp_path / str(worth), "1")) == parts


def test_what_is_there_is_not_cut_again(tmp_path, asked):
    (tmp_path / "map.pbf").write_bytes(b"map")
    go = lambda boxes=BOXES, mark="1", **more: names(cut(tmp_path / "map.pbf", boxes, tmp_path / "cuts", mark, **more))
    (tmp_path / "cuts").mkdir()
    (tmp_path / "cuts" / "0_0.osm.pbf").write_bytes(b"by hand")
    assert sorted(go()) == sorted(set(BOXES) - {"0_0"}) and go() == []
    assert (tmp_path / "cuts" / "0_0.osm.pbf").read_bytes() == b"by hand"                            # whatever map it is from
    assert sorted(go({**BOXES, "1_1": (0.0, 50.0, 0.1, 50.1)})) == ["1_1"] and go(empty=["2_2"], boxes={**BOXES, "1_1": (0.0, 50.0, 0.1, 50.1)}) == ["2_2"]
    (tmp_path / "cuts" / "3_1.osm.pbf").unlink()
    assert go({name: box for name, box in BOXES.items() if name not in ("1_1", "2_2")}) == ["3_1"]
    assert sorted(go(mark="2")) == sorted(set(BOXES) - {"0_0"})                                      # other map data


@pytest.mark.parametrize("failing", ["2_1.osm.pbf", "part"])
def test_a_run_that_was_broken_off_goes_on(tmp_path, asked, failing):
    (tmp_path / "map.pbf").write_bytes(b"map")
    for _ in cut(tmp_path / "map.pbf", BOXES, tmp_path / "other", "1"):
        pass
    parts = [file for _, _, file in asked if file.count("_") > 1]
    before = len(asked)
    asked.fail = failing if failing != "part" else parts[-1]
    done = []
    with pytest.raises(ValueError, match="no room"):
        for c in cut(tmp_path / "map.pbf", BOXES, tmp_path / "cuts", "1"):
            done.append(c)
    there = {p.name for p in (tmp_path / "cuts").iterdir()}
    assert there == {"marks.json", "parts", *(c.path.name for c in done if not c.part)} - (set() if names(done) else {"marks.json"}) and failing not in there
    left = {p.name for p in (tmp_path / "cuts" / "parts").iterdir()}
    assert left and not any(name.startswith("half") for name in left)
    asked.fail, asked[before:] = "", []
    again = list(cut(tmp_path / "map.pbf", BOXES, tmp_path / "cuts", "1"))
    assert sorted(names(again) + names(done)) == sorted(BOXES) and not left & {file for _, _, file in asked[before:]}       # the parts that were there are used
    assert not (tmp_path / "cuts" / "parts").exists()


def test_faults_of_the_command(tmp_path, monkeypatch):
    (tmp_path / "map.pbf").write_bytes(b"map")
    for answer, what in ((FileNotFoundError, "the command osmium is needed"), (subprocess.CompletedProcess([], -9, "", ""), "4 GB of memory"), (subprocess.CompletedProcess([], 1, "", "bad file"), "bad file")):
        def run(*args, **options):
            if answer is FileNotFoundError:
                raise answer
            return answer
        monkeypatch.setattr(cuts.subprocess, "run", run)
        with pytest.raises(ValueError, match=what):
            list(cut(tmp_path / "map.pbf", {"0_0": (0, 0, 1, 1)}, tmp_path / "cuts", "1"))


def test_a_cell_at_sea_gets_an_empty_file(tmp_path, asked):
    done = list(cut(tmp_path / "map.pbf", {"0_0": BOXES["0_0"]}, tmp_path / "cuts", "1", ["0_0"]))
    assert names(done) == ["0_0"] and not asked and box_of(done[0].path) == pytest.approx(BOXES["0_0"])
    assert not list(osmium.FileProcessor(str(done[0].path)))


# ------------------------------------------------------------------ with the command
@real
def test_objects_are_whole_in_every_cut(tmp_path):
    """A way that leaves the box, the ways of an area far outside of it, and no node of them missing."""
    elements = [node(1, 0, 0), node(2, 900, 0), *square(10, 2, 2, 800), node(30, 5, 5), node(31, 850, 850), way(1, [1, 2], highway="residential"), way(2, [10, 11, 12]), way(3, [12, 13, 10]),
                way(4, [31, 2], building="yes"), rel(1, [("w2", "outer"), ("w3", "outer")], type="multipolygon", landuse="forest"), rel(2, [("w4", "")], type="route")]
    at = {e["id"]: (e["lon"], e["lat"]) for e in elements if e["type"] == "node"}
    path = written(tmp_path / "map.osm.pbf", elements)
    (x0, y0), (x1, y1) = at[1], at[30]
    boxes = {f"{k}": (x0 - 0.001, y0 - 0.001, x1 + k * 1e-5, y1) for k in range(5)}
    done = list(cut(path, boxes, tmp_path / "cuts", "1"))
    assert any(c.part for c in done)
    for name, box in boxes.items():
        found = {}
        for o in osmium.FileProcessor(str(tmp_path / "cuts" / f"{name}.osm.pbf")):
            found.setdefault(o.type_str(), set()).add(o.id)
        assert found == {"n": {1, 2, 10, 11, 12, 13, 30}, "w": {1, 2, 3}, "r": {1}} and box_of(tmp_path / "cuts" / f"{name}.osm.pbf") == pytest.approx(box, abs=1e-6)


@real
def test_cells_from_the_cuts_have_the_same_files(tmp_path):
    path = written(tmp_path / "map.osm.pbf", invented())
    start(tmp_path / "plain", job_for(path), constants(), TABLE)
    job, _ = start(tmp_path / "work", job_for(path, cuts=str(tmp_path / "cuts")), constants(), TABLE)
    assert sorted(names(cut_cells(tmp_path / "work"))) == NAMES and list(cut_cells(tmp_path / "work")) == []
    for name in NAMES:
        found, needed = box_of(job.source_of(name)), job.read_box(name)
        assert found[0] < needed[0] - 0.06 and found[3] > needed[3] + 0.04                            # 5 km more than it reads
        run_cell(tmp_path / "plain", name), run_cell(tmp_path / "work", name)
        for file in cell_folder(tmp_path / "plain", name).iterdir():
            assert file.name == "done.json" or file.read_bytes() == (cell_folder(tmp_path / "work", name) / file.name).read_bytes(), (name, file.name)


def test_a_part_in_which_no_cell_is_missing_is_not_made(tmp_path, asked):
    (tmp_path / "map.pbf").write_bytes(b"map")
    list(cut(tmp_path / "map.pbf", BOXES, tmp_path / "cuts", "1"))
    south = ["0_0", "0_1", "1_0", "1_1", "2_0", "3_0"]                                                # the cells of the first half
    for name in south:
        (tmp_path / "cuts" / f"{name}.osm.pbf").unlink()
    done = list(cut(tmp_path / "map.pbf", BOXES, tmp_path / "cuts", "1"))
    assert sorted(names(done)) == south and {name for c in done if c.part for name in c.names} == set(south)


@real
def test_a_cut_that_ends_too_early_is_cut_again(tmp_path):
    """It is a file that can be read, with all objects but the last ones. It is put aside: somebody can have put it there."""
    path = written(tmp_path / "map.osm.pbf", invented())
    job, _ = start(tmp_path / "work", job_for(path, cuts=str(tmp_path / "cuts")), constants(), TABLE)
    list(cut_cells(tmp_path / "work"))
    file, name = job.source_of(NAMES[0]), NAMES[0]
    whole = file.read_bytes()
    written(file, [o for o in invented() if o["type"] == "node"], box=box_of(file))
    short = file.read_bytes()
    with pytest.raises(ValueError, match="damaged"):
        run_cell(tmp_path / "work", name)
    assert not file.exists() and file.with_name("damaged." + file.name).read_bytes() == short
    assert names(cut_cells(tmp_path / "work")) == [name] and file.read_bytes() == whole and run_cell(tmp_path / "work", name).counts["tiles"]


def test_a_cut_that_was_broken_off_is_no_cut_of_the_new_map(tmp_path, asked, monkeypatch):
    (tmp_path / "map.pbf").write_bytes(b"map")
    go = lambda mark: names(cut(tmp_path / "map.pbf", {"0_0": BOXES["0_0"]}, tmp_path / "cuts", mark))
    assert go("1") == ["0_0"]
    with monkeypatch.context() as broken:
        broken.setattr(cuts, "_extract", lambda *about: 1 / 0)                                        # other map data, and the power fails
        with pytest.raises(ZeroDivisionError):
            go("2")
    with monkeypatch.context() as broken:
        broken.setattr(cuts, "_sha256", lambda path: 1 / 0)                                           # the file is there, and nothing says what is in it
        with pytest.raises(ZeroDivisionError):
            go("2")
    assert go("2") == ["0_0"] and go("2") == []


# ------------------------------------------------------------------ the job
def test_damaged_squares_make_no_cell_empty(tmp_path, asked):
    path = written(tmp_path / "map.osm.pbf", invented())
    start(tmp_path / "work", job_for(path, cuts=str(tmp_path / "cuts")), constants(), TABLE)
    squares = tmp_path / "work" / "national" / "squares.npy"
    squares.write_bytes(squares.read_bytes()[:-8] + bytes(8))
    with pytest.raises(ValueError, match="squares.npy is damaged"):
        list(cut_cells(tmp_path / "work"))


def test_a_road_in_the_square_of_the_west_edge_counts(tmp_path, monkeypatch):
    """The corner of its square is west of what the cell reads, and the road is not."""
    job = job_for(written(tmp_path / "map.osm.pbf", invented()))
    west, south, _, _ = job.read_box("0_0")
    found = pytest.importorskip("numpy").array([[int(west // 0.01), int(south // 0.01) + 1]], "i4")
    (tmp_path / "national").mkdir()
    with open(tmp_path / "national" / "squares.npy", "wb") as file:
        pytest.importorskip("numpy").save(file, found)
    assert "0_0" not in cells_without_roads(tmp_path, job)


def test_cells_without_roads(tmp_path, asked):
    """A map with one road in the south-west cell. The margin of another cell reaches it or not."""
    corner = (BOX[0], BOX[1])
    road = [{"type": "node", "id": i, "lon": corner[0] + 0.001 * i, "lat": corner[1] + 0.001, "tags": {}} for i in (1, 2)] + [{"type": "way", "id": 1, "nodes": [1, 2], "tags": {"highway": "residential"}}]
    path = written(tmp_path / "map.osm.pbf", road, box=(*[v - 1 for v in BOX[:2]], *[v + 1 for v in BOX[2:]]))
    job, _ = start(tmp_path / "work", job_for(path, cuts=str(tmp_path / "cuts"), margin=1700.0), constants(), TABLE)
    assert cells_without_roads(tmp_path / "work", job) == ["0_1", "1_0", "1_1"] and cells_without_roads(tmp_path / "work", replace(job, margin=5000.0)) == []
    assert sorted(names(cut_cells(tmp_path / "work"))) == NAMES and [file for _, _, file in asked] == ["0_0.osm.pbf"]
    assert run_cell(tmp_path / "work", "1_1") is not None and run_cell(tmp_path / "work", "0_0") is not None


def test_what_cutting_needs(tmp_path, asked, capsys):
    path = written(tmp_path / "map.osm.pbf", invented())
    job, _ = start(tmp_path / "work", job_for(path), constants(), TABLE)
    with pytest.raises(ValueError, match="--cuts"):
        list(cut_cells(tmp_path / "work"))
    start(tmp_path / "work", replace(job, cuts=str(tmp_path / "cuts")), constants(), TABLE)
    assert tool.main(["cut", str(tmp_path / "work")]) == 0
    said = capsys.readouterr().out
    assert said.count("cut: cell ") == 4 and "4 files for cells" in said
    assert tool.main(["cut", str(tmp_path / "work")]) == 0
    said = capsys.readouterr().out
    assert "there already" in said and "by hand" not in said
    marks = tmp_path / "cuts" / "marks.json"
    marks.write_text(json.dumps({name: made for name, made in json.loads(marks.read_text()).items() if name != "1_0"}))
    assert tool.main(["cut", str(tmp_path / "work")]) == 0 and "1 files were put there by hand" in capsys.readouterr().out
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="map.osm.pbf"):
        list(cut_cells(tmp_path / "work"))
