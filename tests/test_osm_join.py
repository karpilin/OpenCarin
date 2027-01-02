"""The disc of a map in cells against that of the same map in one piece (no disc, no OSM data). The map is that of tests/test_osm_country.py, where everything lies at the
corner of its four cells, with some ground."""
import gc
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from dataclasses import fields, replace
from pathlib import Path

import pytest

pytest.importorskip("osmium")
pytest.importorskip("shapely")
pytest.importorskip("tomllib")

import numpy  # noqa: E402

from carin.osm import country, join as joining  # noqa: E402
from carin.osm.cells import CellNet, load_table  # noqa: E402
from carin.osm.country import Job, cell_folder, load_job, program, run_cell, start  # noqa: E402
from carin.osm.disc import build_image, build_map, default_cd_id  # noqa: E402
from carin.osm.extract import leave_out, read_extract  # noqa: E402
from carin.osm.ground import GroundRules  # noqa: E402
from carin.osm.jobs import JobLost, apart, each_apart  # noqa: E402
from carin.osm.join import Together, cut_off, draw, join, link, load_report, put_blocks, put_image, write_image  # noqa: E402
from carin.osm.packed import Texts, TiedRows  # noqa: E402
from carin.osm.pbf import pbf_elements  # noqa: E402
from carin.osm.pois import TABLE, read_poi_table  # noqa: E402
from carin.osm.streets import Place, cut_off_streets  # noqa: E402
from carin.serializer.database import Placed  # noqa: E402
from carin.serializer.poi import Poi  # noqa: E402
from carin.serializer.search import Town  # noqa: E402
from tests.osm_fixture import GRID, NODES as ROADS_ONLY, WAYS as ROADS_ONLY_WAYS, elements, lonlat  # noqa: E402
from tests.test_osm_country import BOX, CELL, NAMES, constants, invented, job_for, node, relation, ring  # noqa: E402
from tests.test_osm_pbf import written  # noqa: E402
from tools import build_osm_country as tool  # noqa: E402

PARTS = ("the cells", "the ground", "the join", "the links", "the image")


def with_ground():
    """A park over the border, built-up land over the corner of the cells, a river and a railway through all of the map, and a street from 0_0 to 0_1 whose tiles there do not follow
    each other in the order of all tiles, a private main road, and a ban from one main road into another."""
    found = invented() + ring(200, 50, 3900, 1500, 500, leisure="park", name="Border Park") + ring(210, 51, 3000, 3000, 2200, landuse="residential") + ring(220, 52, 700, 700, 60, natural="water")
    found += [node(230 + k, 500 + 1750 * k, 7000 - 1700 * k) for k in range(5)] + [node(240 + k, 600 + 1700 * k, 4200) for k in range(5)] + [node(250, 3000, 3500), node(251, 1000, 4700), node(252, 4700, 4800)]
    return found + [node(253, 5200, 5200), relation(5, [("way", 57, "from"), ("node", 27, "via"), ("way", 17, "to")], type="restriction", restriction="no_left_turn"),
                    {"type": "way", "id": 57, "nodes": [253, 27], "tags": {"highway": "primary", "name": "Feeder Road", "ref": "A4"}},
                    {"type": "way", "id": 55, "nodes": [250, 251], "tags": {"highway": "residential", "name": "Long Climb"}},
                    {"type": "way", "id": 56, "nodes": [25, 252], "tags": {"highway": "primary", "access": "private", "name": "Works Road", "ref": "A3"}},
                    {"type": "way", "id": 53, "nodes": [230 + k for k in range(5)], "tags": {"waterway": "river", "name": "Long Water"}},
                    {"type": "way", "id": 54, "nodes": [240 + k for k in range(5)], "tags": {"railway": "rail"}}]


def in_one_piece(job):
    """(the database, its image) from what reads and builds a map in one piece, as tools/build_osm_disc.py does, with the grid of the job."""
    table = read_poi_table() if job.poi_table else None
    data = leave_out(read_extract(pbf_elements(job.source.file, job.box, table), table, job.tertiary, job.pedestrian), job.without)
    built = build_map(data, constants(), job.place, box=job.box, grid=job.grid, centre=job.centre, coarse_level=False if "coarse" in job.without else None,
                      ground_rules=GroundRules(**job.ground), road_tolerance=job.road_tolerance)
    return built, build_image(built.data, constants(), job.place.name, default_cd_id(built.data))


def run_all(work, out):
    """What was made and not there already, in the order of PARTS."""
    made = [any([run_cell(work, name) is not None for name in load_job(work).cells()]), draw(work) is not None, join(work) is not None]
    return made + [any([link(work, name) is not None for name in load_job(work).cells()]), write_image(work, out)[1]]


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """(work folder, job, image of the cells, database in one piece, its image)"""
    folder = tmp_path_factory.mktemp("join")
    job, _ = start(folder / "work", job_for(written(folder / "map.osm.pbf", with_ground())), constants(), TABLE)
    assert all(run_all(folder / "work", folder / "map.iso"))
    return folder / "work", job, folder / "map.iso", *in_one_piece(job)


@pytest.fixture()
def own(made, tmp_path):
    """A copy of the finished work folder for a test that changes it, and its image."""
    shutil.copytree(made[0], tmp_path / "work")
    shutil.copy(made[2], tmp_path / "map.iso")
    work, out = tmp_path / "work", tmp_path / "map.iso"
    assert run_all(work, out) == [False] * 4 + [True] and not any(run_all(work, out))         # the image is in another place than the first one
    return work, out


# ------------------------------------------------------------------ the same as in one piece
def test_the_image_is_that_of_the_map_in_one_piece(made):
    """And what this map is for is on it: see the names of NODES in tests/test_osm_country.py."""
    work, job, image, built, whole = made
    assert image.read_bytes() == whole
    cell = job.cell_of
    assert {cell(key) for key in built.tiles} == set(NAMES) and built.coarse.tiles and built.ground.greens and built.number_blocks and built.pois and built.placed.closed
    over = {(cell(key), cell(beyond)) for key, street in built.tiles.items() for beyond in street.neighbour.values()}
    assert over > {(a, b) for a in NAMES for b in NAMES if sum(x != y for x, y in zip(a, b)) == 1}
    key_of = {block_id: key for key, block_id in built.block_ids.items()}
    bans = {(cell(key), cell(key_of[there])) for key, street in built.tiles.items() for s in street.tile.segs for there, _, flag in s.turns if not flag & 2}
    assert ("0_0", "1_0") in bans                                             # a ban whose target is in another cell
    assert any(s.turns for t in built.coarse.tiles.values() for s in t.tile.segs)                     # and one between main roads
    long_street = built.lists[Town("lostham", "nowhere")]
    found, = (links for street, links in long_street.items() if street.name == "long street")
    assert {cell(key_of[link.tile]) for link in found} == {"0_0", "1_0"}     # one list for the town, with the street in both
    assert sum(town.name == "lostham" for town in built.centres) == 1


def test_no_step_loads_the_street_tiles_of_another_cell(own, monkeypatch):
    """Nor does the join load any."""
    work, out = own
    asked, real = [], joining.load_table
    monkeypatch.setattr(joining, "load_table", lambda folder, name: asked.append((folder.name, name)) or real(folder, name))
    shutil.rmtree(work / "join")
    shutil.rmtree(work / "links")
    join(work)
    assert asked and "tiles" not in {name for _, name in asked}
    asked.clear()
    link(work, "0_0")
    assert {folder for folder, name in asked if name == "tiles"} == {"0_0"} and {name for folder, name in asked if folder != "0_0"} == {"edges", "targets", "sizes"}
    assert ("1_1", "edges") not in asked                                      # no tile of this one is named in those of 0_0


@pytest.mark.parametrize("without, more", [
    (("ground",), {"box": (*BOX[:2], *lonlat((5000, 5000)))}), # a main road leaves the map
    (("coarse", "pois", "numbers"), {"ground": {"pond": 5000.0, "far_lines": {}}}), (("towns", "barriers", "pedestrian"), {"road_tolerance": 0.0}),
    (("numbers", "pois"), {"grid": replace(GRID, width=16_384, height=16_384)}),        # a coarse tile ends where a cell does
    (("restrictions",), {"grid": replace(GRID, width=65_536), "centre": (0.5, 51.5), "tertiary": "numbered"}), (("ground", "coarse", "pois"), {"cell_side": 2 * CELL})])
def test_with_other_options_too(tmp_path, without, more):
    job, _ = start(tmp_path / "work", job_for(written(tmp_path / "map.osm.pbf", with_ground()), without=tuple(sorted(without)), **more), constants(), None if "pois" in without else TABLE)
    run_all(tmp_path / "work", tmp_path / "map.iso")
    built, whole = in_one_piece(job)
    assert built.grid == job.grid and (tmp_path / "map.iso").read_bytes() == whole
    report = load_report(tmp_path / "work", "ground")
    assert report["drawn"] == ("ground" not in without) and bool(built.ground) == report["drawn"] and bool(built.coarse.tiles) == (not {"ground", "coarse"} & set(without))


def test_a_main_road_over_the_upper_border_of_a_cell(tmp_path):
    """The coarse level has a node there, since its tiles end where the cells do: both cells have to know it."""
    found = with_ground() + [node(300, 1000, 3000), node(301, 1000, 5000), {"type": "way", "id": 60, "nodes": [300, 301, 30], "tags": {"highway": "primary", "name": "North Road", "ref": "A5"}}]
    job, _ = start(tmp_path / "work", job_for(written(tmp_path / "map.osm.pbf", found), grid=replace(GRID, width=16_384, height=16_384)), constants(), TABLE)
    run_all(tmp_path / "work", tmp_path / "map.iso")
    built, whole = in_one_piece(job)
    assert any(y == 4096 and 990 < x < 1010 for x, y in built.coarse.nodes) and (tmp_path / "map.iso").read_bytes() == whole


def test_a_map_of_roads_alone_with_cells_that_have_none(tmp_path):
    """Without an area in the data there is no ground, though it was asked for."""
    found = [{"tags": {}, **e} for e in elements(ROADS_ONLY, ROADS_ONLY_WAYS)]
    job, _ = start(tmp_path / "work", job_for(written(tmp_path / "map.osm.pbf", found)), constants(), TABLE)
    run_all(tmp_path / "work", tmp_path / "map.iso")
    built, whole = in_one_piece(job)
    assert (tmp_path / "map.iso").read_bytes() == whole and built.lines and not load_report(tmp_path / "work", "ground")["drawn"]
    assert {job.cell_of(key) for key in built.tiles} == {"0_0"}


def test_the_reports(made):
    work, job, _, built, _ = made
    found = load_report(work, "join")
    segments = [s for street in built.tiles.values() for s in street.tile.segs]
    assert (found["counts"]["tiles"], found["counts"]["segments"], found["counts"]["ban_entries"]) == (len(built.tiles), len(segments), built.placed.bans)
    assert sum(found["counts"]["metres_by_class"].values()) == sum(s.u16(0x0C) for s in segments)
    assert found["coarse"]["tiles"] == len(built.coarse.tiles) and found["towns"] == len(built.lists) and found["links"] == sum(len(links) for streets in built.lists.values() for links in streets.values())
    assert sum(found["pois"].values()) == len(built.pois) and found["cut_off"] == cut_off_streets(built.tiles, built.grid) != {}
    assert found["counts"]["rules"] == [2, 3, 5] and found["counts"]["rules_elsewhere"] == []
    assert load_report(work, "ground")["greens"] == list(built.ground.greens)


def test_rules_that_some_cell_could_not_place_are_not_on_the_map():
    parts = [{"rules": [2, 5], "rules_elsewhere": [3], "names": ["a"], "tiles": 2, "metres": {"1": 5}}, {"rules": [3, 5], "rules_elsewhere": [], "names": ["b", "a"], "tiles": 3, "metres": {"1": 1, "2": 4}}]
    assert joining.added_up(parts) == {"rules": [2, 5], "rules_elsewhere": [3], "names": ["a", "b"], "tiles": 5, "metres": {"1": 6, "2": 4}}


# ------------------------------------------------------------------ joining
def test_one_object_is_there_once():
    """In each category, at the nearest road, of equally near ones at that with the lower key."""
    at = lambda source, way, name="x", category=11: Poi(category, name, 0, 0, (way, 1, 2), source=source)
    tied = lambda poi: poi._replace(tile=(poi.road[0], 0))
    given = [(at("r1", 7), 3.0), (at("r1", 5), 2.5), (at("r1", 9), 2.5), (at("r1", 7, category=12), 9.0), (at("n1", 7, "a"), 3.0)]
    for order in (given, given[::-1]):
        rows = TiedRows(Texts())
        for poi, metres in order:                                              # each from a cell of its own
            rows.add([(poi, tied(poi), metres)])
        found = rows.once(numpy.array([(k, 0) for k in range(10)]))
        assert [(poi.category, poi.source, poi.road[0], poi.tile[0], poi.number) for poi in found] == [(11, "n1", 7, 7, 1), (11, "r1", 5, 5, 2), (12, "r1", 7, 7, 3)]


def test_the_points_of_all_cells_are_in_the_order_of_the_whole_map():
    """Each text decides only when all before it are the same, and as it is written: an accent counts here, unlike in the lists of the disc."""
    road = (5, 1, 2)
    base = Poi(11, "b", 10, 10, road, "b", "2", "2", "b", True, "n5", tile=(3, 4), segment=116, side=1, street="s", district="d", town="t", region="r")
    pois = [base._replace(**{field: value}) for field, values in (
        ("category", (10, 12)), ("name", ("a", "c", "\xe4", "")), ("x", (9, 11, -4)), ("y", (9, 11)), ("road", ((4, 9, 9), (5, 0, 9), (5, 1, 1), (5, 1, 3))), ("brand", ("", "\xe9")), ("house", ("10", "3")),
        ("phone", ("", "3")), ("postcode", ("a", "c")), ("national", (False,)), ("source", ("n10", "n6"))) for value in values] + [base]
    pois = [poi._replace(source=f"{poi.source}{'' if poi == base or poi.source != 'n5' else k}") for k, poi in enumerate(pois)]
    rows = TiedRows(Texts())
    rows.add([(poi, poi._replace(x=7, y=8), 1.0) for poi in pois[::2]])
    rows.add([(poi, poi._replace(x=7, y=8), 1.0) for poi in pois[1::2]])
    found = rows.once(numpy.array([(0, 0), (3, 4)]))
    assert list(found) == [poi._replace(x=7, y=8, number=i) for i, poi in enumerate(sorted(pois), 1)] == [found[i] for i in range(len(found))] and len(found) == len(pois)
    with pytest.raises(ValueError, match="a street tile that no cell has"):
        rows.add([(base, base, 1.0)])
        rows.once(numpy.array([(0, 0), (3, 5)]))


def tables_of_cells(work, names=NAMES):
    return [{name: load_table(cell_folder(work, cell), name) for name in ("sizes", "runs", "labels", "towns", "main", "pois", "nets")} for cell in names]


def together(job, parts):
    return Together(job.grid, job.place, [part.__getitem__ for part in parts])


def all_tied(job, parts):
    tied, left_out = together(job, parts).tied()
    return list(tied), left_out


def test_an_object_that_two_cells_have_is_on_the_disc_once(made):
    """The university has a part beside a street of 0_0 too. A cell that did not take its points from the table of the whole map would put it there."""
    work, job, _, built, _ = made
    parts = tables_of_cells(work)
    before = all_tied(job, parts)
    assert all(metres < 6 for part in parts for *_, metres in part["pois"].tied)
    (poi, there, metres), = (entry for entry in parts[2]["pois"].tied if entry[0].name == "two sites")
    other = next(entry for entry in parts[0]["pois"].tied if entry[1].street == "edge street")
    twin = poi._replace(x=other[0].x, y=other[0].y, road=other[0].road), there._replace(x=other[1].x, y=other[1].y, tile=other[1].tile, segment=other[1].segment), metres + 1
    parts[0]["pois"] = parts[0]["pois"]._replace(tied=(*parts[0]["pois"].tied, twin))
    assert all_tied(job, parts) == before
    parts[0]["pois"] = parts[0]["pois"]._replace(tied=(*parts[0]["pois"].tied[:-1], (*twin[:2], 0.0)))
    found, _ = all_tied(job, parts)
    assert len(found) == len(before[0]) and [p.tile for p in found if p.name == "two sites"] == [other[1].tile] and [p.number for p in found] == list(range(1, len(found) + 1))


def test_points_of_interest_that_are_left_out_are_named_once(made):
    """Every cell with the road says so."""
    work, job, *_ = made
    parts = tables_of_cells(work)
    (poi, *_), *_ = parts[0]["pois"].tied
    for part in parts[:2]:
        part["pois"] = part["pois"]._replace(left_out=((poi, "its road is cut off before it"),))
    assert all_tied(job, parts)[1] == [(poi, "its road is cut off before it")]


def test_a_map_without_roads_is_refused(tmp_path):
    with pytest.raises(ValueError, match="no roads"):
        start(tmp_path / "work", job_for(written(tmp_path / "map.osm.pbf", [node(122, 3500, 680, place="town", name="Testham")])), constants(), TABLE)


def test_what_the_join_refuses(made):
    work, job, *_ = made
    with pytest.raises(ValueError, match="two cells have the same street tile"):
        together(job, tables_of_cells(work, ("0_0", "0_0")))


def test_nets_that_hang_together_over_the_border_only():
    a, b = (4, 4), (8, 4)
    nets = {"0_0": (CellNet(5, ("main",), (a,)), CellNet(2, ("bridge",), ())), "1_0": (CellNet(3, ("east",), (a, b)), CellNet(4, ("island", "main"), ())), "1_1": (CellNet(1, ("north",), (b,)),)}
    assert cut_off(nets.values) == {"bridge": True, "island": True, "main": False} and cut_off(list) == {}


def test_blocks_come_once_and_all():
    import io
    disc = numpy.array([(0x001, 0x12), (0x102, 0x00), (0x301, 0x04)], joining.BLOCKS)
    block = lambda block_id: (block_id, bytes([block_id >> 8 | 0x80]) * 2048 * (block_id & 0xFF))
    out = io.BytesIO()
    put_blocks(Placed(out), disc, map(block, (0x301, 0x001, 0x102)))
    assert [out.getvalue()[2048 * k] for k in range(4)] == [0x80, 0x81, 0x81, 0x83] and len(out.getvalue()) == 4 * 2048
    for given, what in (((0x001, 0x102), "1 blocks are missing, the first is 0x301 of type 0x04"), ((0x001, 0x102, 0x102), "0x102 is not on this disc, or there twice"), ((0x401,), "0x401 is not")):
        with pytest.raises(ValueError, match=what):
            put_blocks(Placed(io.BytesIO()), disc, map(block, given))


@pytest.mark.parametrize("cd_id", [None, 54321])
@pytest.mark.parametrize("sectors", [3, 400])
def test_an_image_in_a_file_is_that_in_memory(tmp_path, cd_id, sectors):
    """A short image is filled up with zeros, and the blocks can come in any order."""
    data = bytes(k * 7 % 251 for k in range(2048 * sectors))
    disc = numpy.array([(0x001, 0x12), (0x102, 0x00), *((k << 8 | 1, 0x04) for k in range(3, sectors))], joining.BLOCKS)
    blocks = [(block_id, data[2048 * (block_id >> 8):2048 * ((block_id >> 8) + (block_id & 0xFF))]) for block_id in disc["id"].tolist()]
    with open(tmp_path / "map.iso", "w+b") as file:
        size, number, whole, carindb = put_image(file, disc, blocks[::-1], constants(), "Testham", cd_id)
    image = build_image(data, constants(), "Testham", cd_id or default_cd_id(data))
    assert (tmp_path / "map.iso").read_bytes() == image and size == len(image) and number == (cd_id or default_cd_id(data))
    assert (whole, carindb) == tuple(hashlib.sha256(found).hexdigest() for found in (image, data))


def test_a_link_takes_the_rows_of_the_cells_it_asks_for(made):
    """The tables of the join are about all tiles of the map."""
    work, job, *_ = made
    rows = numpy.load(work / "join" / "numbers.npy")
    for names in (["0_0"], ["1_0", "0_1"], []):
        found = joining._of_cells(job, rows, names)
        assert found.tolist() == [row for row in rows.tolist() if job.cell_of(tuple(row[:2])) in names] and (len(found) > 0) == bool(names)


def test_a_block_that_nobody_is_going_to_fill_is_an_error(own, monkeypatch):
    work, _ = own
    real = joining._with_layers

    def forgotten(*args):
        joined, ground = real(*args)
        del joined.block_ids[min(joined.block_ids)]
        return joined, ground
    monkeypatch.setattr(joining, "_with_layers", forgotten)
    (work / "join" / "done.json").unlink()
    with pytest.raises(ValueError, match="is filled and should not be, or the other way round"):
        join(work)


def test_the_search_for_garbage_is_as_it_was_after_a_join(own):
    work, _ = own
    usual = gc.isenabled(), gc.get_threshold()
    try:
        for on in (True, False):
            (gc.enable if on else gc.disable)()
            (work / "join" / "done.json").unlink()
            assert join(work) is not None and (gc.isenabled(), gc.get_threshold()) == (on, usual[1])
    finally:
        (gc.enable if usual[0] else gc.disable)()


def test_an_image_that_was_broken_off_while_it_was_written(own, monkeypatch):
    """Until it is whole, its name has the old one."""
    work, out = own
    image = out.read_bytes()
    (work / "image.json").unlink()

    def stop(sink, disc, blocks):
        sink.put(0x102, 0, bytes(4096))
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(joining, "put_blocks", stop)
        with pytest.raises(KeyboardInterrupt):
            write_image(work, out)
    assert not (work / "image.json").exists() and out.read_bytes() == image
    assert write_image(work, out)[1] and out.read_bytes() == image and not list(out.parent.glob("*.part"))


# ------------------------------------------------------------------ links over a border
def changed(work, cell, table, change):
    """The table with a change, as if the cell had been made so: what its done.json says is right again."""
    folder = cell_folder(work, cell)
    rows = load_table(folder, table).copy()
    numpy.save(folder / f"{table}.npy", change(rows), allow_pickle=False)
    said = json.loads((folder / "done.json").read_text())
    said["files"][f"{table}.npy"] = [(folder / f"{table}.npy").stat().st_size, country.sha256_of(folder / f"{table}.npy")]
    (folder / "done.json").write_text(json.dumps(said))


def test_cells_that_do_not_fit_together_are_an_error(own):
    work, _ = own

    def other_road(by):
        def change(rows):
            rows["way"] += by
            return rows
        return change
    changed(work, "1_0", "targets", other_road(1))
    assert join(work) is not None
    with pytest.raises(ValueError, match="on way 5, and cell 1_0 has another one there"):
        link(work, "0_0")
    assert link(work, "0_1") is None                                          # it has no tile beside one of 1_0
    changed(work, "1_0", "targets", other_road(-1))
    changed(work, "1_0", "edges", lambda rows: rows[rows["beyond_column"] > 1])
    join(work)
    with pytest.raises(ValueError, match="has no twin in tile"):
        link(work, "0_0")
    assert not (work / "links" / "0_0" / "done.json").exists()


# ------------------------------------------------------------------ what is made again
# every field of a job: another value, and the steps whose own inputs are then others
STEPS = ("table", "cell", "ground", "join", "link", "image")
JOB_CHANGES = {
    "source": [(lambda job: job.source._replace(sha256="1"), {"table", "cell", "ground", "join"})],
    "box": [(lambda job: (*job.box[:3], job.box[3] - 0.001), {"table", "cell", "ground", "join"})],
    "grid": [(lambda job: replace(GRID, width=65_536), {"cell", "ground", "join", "link"})],
    "place": [(lambda job: job.place._replace(name="Elsewhere"), {"cell", "ground", "join", "image"}), (lambda job: job.place._replace(region="Elsewhere"), {"cell", "ground", "join"})],
    "cuts": [(lambda job: str(Path(job.source.file).parent / "cuts"), {"cell"})],
    "cell_side": [(lambda job: 2 * CELL, {"cell", "join", "link"})],
    "margin": [(lambda job: 2500.0, {"cell", "join"})],
    "centre": [(lambda job: (0.5, 51.5), {"cell", "join"})],
    "without": [(lambda job: ("numbers",), {"cell", "ground", "join"}), (lambda job: ("pedestrian",), {"table", "cell", "ground", "join"})],
    "tertiary": [(lambda job: "numbered", {"table", "cell", "ground", "join"})],
    "road_tolerance": [(lambda job: 0.5, {"cell", "join"})],
    "ground": [(lambda job: {"pond": 5.0}, {"ground"})],
    "donor": [(lambda job: "1", {"cell", "join", "image"})],
    "poi_table": [(lambda job: "1", {"table", "cell", "ground"})],
}
# and of what the steps read from each other
FILE_CHANGES = [
    ("national", "pieces.npy", {"cell", "ground", "join"}), ("0_0", "runs.npy", {"join", "link"}), ("0_0", "tiles.pickle", {"join", "link"}), ("1_0", "edges.npy", {"join", "link"}),
    ("1_0", "targets.npy", {"join", "link"}), ("1_0", "tiles.pickle", {"join"}), ("ground", "tiles.npy", {"join", "image"}), ("join", "numbers.npy", {"link", "image"}),
    ("join", "above.npy", {"link", "image"}), ("join", "nodes.npy", {"link", "image"}), ("join", "disc.npy", {"image"}), ("links", "blocks.bin", {"image"}), ("cd_id", "", {"image"})]


@pytest.fixture()
def inputs(made, monkeypatch):
    """inputs(job, folder, file) -> what each step follows from by itself, with this job and with this file of the folder changed. What the steps read from each other is the same
    for every job, so that each has to ask for the fields itself."""
    work, files = made[0], {}
    for folder in ("national", "ground", "join", "links/0_0", *(f"cells/{name}" for name in NAMES)):
        files[folder] = json.loads((work / folder / ("made.json" if folder == "national" else "done.json")).read_text())["files"]
    monkeypatch.setattr(country, "_refuse_others", lambda work, job: None)

    def of(job, folder=None, file=None):
        now = json.loads(json.dumps(files))
        if file:
            now[{"links": "links/0_0", **{name: f"cells/{name}" for name in NAMES}}.get(folder, folder)][file][1] = "1"
        monkeypatch.setattr(country, "_table_files", lambda work, job: now["national"])
        monkeypatch.setattr(joining, "_table_files", lambda work, job: now["national"])
        monkeypatch.setattr(joining, "_need", lambda folder, inputs, what: now["ground"])
        cells = {name: now[f"cells/{name}"] for name in NAMES}
        if job.cuts:
            Path(job.cuts).mkdir(exist_ok=True)
            (Path(job.cuts) / "0_0.osm.pbf").write_bytes(b"cut")
        with monkeypatch.context() as m:
            m.setattr(Job, "cells", lambda self: NAMES)
            found = (country._table_inputs(job), country._cell_inputs(country._shared_inputs(work, job), job, "0_0"), joining._ground_inputs(work, job, cells),
                     joining._before_join(work, job, cells).inputs, joining._link_inputs(work, job, "0_0", cells, now["join"]),
                     joining._image_inputs(job, now["ground"], now["join"], {"0_0": now["links/0_0"]}, 7 if folder == "cd_id" else None))
        return {step: json.dumps(one, sort_keys=True) for step, one in zip(STEPS, found)}
    return of


def differ(a, b):
    return {step for step in STEPS if a[step] != b[step]}


def test_what_each_step_follows_from(made, inputs, monkeypatch):
    job = replace(made[1], without=())
    before = inputs(job)
    assert set(JOB_CHANGES) == {f.name for f in fields(Job)} and differ(before, inputs(job)) == set()
    for field, changes in JOB_CHANGES.items():
        for value, steps in changes:
            assert differ(before, inputs(replace(job, **{field: value(job)}))) == steps, field
    for folder, file, steps in FILE_CHANGES:
        assert differ(before, inputs(job, folder, file)) == steps, (folder, file)
    for module in (country, joining):
        monkeypatch.setattr(module, "program", lambda modules: "another")
    assert differ(before, inputs(job)) == set(STEPS)


def test_the_programs_are_all_that_the_steps_load_of_this_package():
    """As in tests/test_osm_country.py for the cells."""
    for modules, more in ((joining.JOINERS, ""), (joining.DRAWERS, ", carin.osm.ground, carin.osm.pbf")):
        said = subprocess.run([sys.executable, "-c", f"import sys, carin.osm.join{more}; print(*(m for m in sys.modules if m.split('.')[0] == 'carin'))"],
                              capture_output=True, text=True, check=True, cwd=Path(country.__file__).parents[2]).stdout.split()
        assert program(said) == program(modules)
    assert program(joining.JOINERS) != program(joining.DRAWERS)


def test_another_job_does_not_get_the_image_of_the_old_one(own):
    """Step by step: whoever makes a job with another option and forgets the cells hears of it from every later step."""
    work, out = own
    job = load_job(work)
    for change in (dict(road_tolerance=0.5), dict(margin=2500.0)):
        start(work, replace(job, **change), constants(), TABLE)
        for step in (draw, join, lambda work: link(work, "0_0"), lambda work: write_image(work, out)):
            with pytest.raises(ValueError, match="made from something else"):
                step(work)
    start(work, job, constants(), TABLE)
    assert not any(run_all(work, out))


@pytest.mark.parametrize("damaged, without, made_again", [
    ("cells/1_0/runs.npy", "join", 0), ("cells/1_0/sizes.npy", "join", 0), ("cells/0_1/tiles.pickle", "links/0_1", 0), ("cells/0_0/sizes.npy", "ground", 0),
    ("cells/1_0/targets.npy", "links/0_0", 0), ("ground/tiles.npy", "join", 1), ("ground/tiles.bin", "", 1), ("join/numbers.npy", "links/1_1", 2), ("join/blocks.bin", "", 2),
    ("join/above.npy", "links/0_0", 2), ("join/nodes.npy", "links/0_0", 2), ("join/blocks.npy", "", 2), ("join/ground.npy", "", 2), ("cells/0_1/labels.pickle", "join", 0), ("cells/0_1/pois.pickle", "join", 0),
    ("join/disc.npy", "", 2), ("links/0_1/blocks.bin", "", 3), ("links/0_1/blocks.npy", "", 3), ("national/pieces.npy", "cells/0_0", None), ("national/pieces.npy", "ground", None)])
def test_a_file_with_other_bytes_of_the_same_size_does_not_get_on_the_disc(own, damaged, without, made_again):
    """A disk can lose what was written last when the power fails. `without` is a folder whose step is to be done again, so that it reads the file."""
    work, out = own
    image, whole = out.read_bytes(), (work / damaged).read_bytes()
    (work / damaged).write_bytes(whole[:-3] + bytes([whole[-3] ^ 1]) + whole[-2:])
    (work / "image.json").unlink()
    if without:
        (work / without / "done.json").unlink()
    with pytest.raises(ValueError, match=f"{Path(damaged).name} is damaged"):
        run_all(work, out)
    assert not without or not (work / without / "done.json").exists()          # that step said so, not a later one
    start(work, load_job(work), constants(), TABLE)
    again = run_all(work, out)
    assert (made_again is None or again[made_again]) and out.read_bytes() == image and (work / damaged).read_bytes() == whole


def test_the_ground_wants_the_map_data_of_the_job(own):
    """The cells can have files of their own and never look at it."""
    work, _ = own
    job = load_job(work)
    cuts = work.parent / "cuts"
    cuts.mkdir()
    for name in NAMES:
        written(cuts / f"{name}.osm.pbf", with_ground(), box=(*[v - 1 for v in BOX[:2]], *[v + 1 for v in BOX[2:]]))
    path = shutil.copy(job.source.file, work.parent / "own.osm.pbf")
    start(work, replace(job, cuts=str(cuts), source=country.Source.of(path)), constants(), TABLE)
    for name in NAMES:
        run_cell(work, name)
    written(path, with_ground() + [node(900, 100, 100, place="town", name="New")])
    with pytest.raises(ValueError, match="has changed since the job was made"):
        draw(work)


def test_only_what_follows_from_a_change_is_made_again(own):
    work, out = own
    job, image = load_job(work), out.read_bytes()
    assert start(work, job, constants(), TABLE)[1] is False and not any(run_all(work, out))
    start(work, replace(job, ground={"pond": 90000.0}), constants(), TABLE)
    assert run_all(work, out) == [False, True, True, False, True]            # the ground comes behind the street tiles on the disc
    assert out.read_bytes() != image
    start(work, replace(job, road_tolerance=0.5), constants(), TABLE)
    assert run_all(work, out)[0] and not any(run_all(work, out)) and out.read_bytes() == in_one_piece(load_job(work))[1]
    start(work, replace(job, without=("coarse",)), constants(), TABLE)
    assert run_all(work, out) == [True] * 5 and out.read_bytes() == in_one_piece(load_job(work))[1]           # the cells give the same files, and their blocks are in other places
    start(work, job, constants(), TABLE)
    run_all(work, out)
    assert out.read_bytes() == image
    (work / "links" / "1_1" / "blocks.bin").write_bytes(b"cut")
    assert run_all(work, out) == [False, False, False, True, False]          # the same again
    assert write_image(work, out, 54321)[1] and not write_image(work, out, 54321)[1] and out.read_bytes() != image
    out.write_bytes(bytes(len(image)))
    assert write_image(work, out)[1] and out.read_bytes() == image
    out.write_bytes(bytes(len(image)))
    assert write_image(work, out)[1] and out.read_bytes() == image and not write_image(work, out)[1]
    shutil.rmtree(cell_folder(work, "1_0"))
    assert run_all(work, out) == [True, False, False, False, False]          # with the same files nothing behind it changes


def test_every_step_asks_for_those_before_it(own):
    work, out = own
    (cell_folder(work, "0_1") / "done.json").unlink()
    for step in (draw, join):
        with pytest.raises(ValueError, match="1 of 4 cells are not done, .*: 0_1"):
            step(work)
    with pytest.raises(ValueError, match="cell 0_1 is not finished"):
        link(work, "0_0")
    run_cell(work, "0_1")
    for folder, steps, what in (("ground", (join, lambda work: link(work, "0_0"), lambda work: write_image(work, out)), "the ground is not done"),
                                ("join", (lambda work: link(work, "0_0"), lambda work: write_image(work, out)), "the join is not done"),
                                ("links/0_1", (lambda work: write_image(work, out),), "linking cell 0_1 is not done")):
        (work / folder / "done.json").rename(work / "aside")
        for step in steps:
            with pytest.raises(ValueError, match=what):
                step(work)
        (work / "aside").rename(work / folder / "done.json")
    with pytest.raises(ValueError, match="no cell 7_7"):
        link(work, "7_7")
    assert not any(run_all(work, out))


@pytest.mark.parametrize("step, files", [(1, ("tiles.npy", "done.json")), (2, ("blocks.bin", "numbers.npy", "blocks.npy", "done.json")), (3, ("blocks.bin", "blocks.npy", "done.json")), (4, ("map.iso", "image.json"))])
def test_a_step_that_was_broken_off_is_made_again(own, monkeypatch, step, files):
    """Over the files of an older run, which say that they are done. The steps before it are not made again."""
    work, out = own
    image, folder = out.read_bytes(), (None, work / "ground", work / "join", work / "links" / "0_0", work)[step]
    real = os.replace
    for file in files:
        (folder / ("image.json" if step == 4 else "done.json")).unlink()

        def stop(part, name):
            if Path(name).name == file:
                raise KeyboardInterrupt
            real(part, name)
        with monkeypatch.context() as m:
            m.setattr(country.os, "replace", stop)
            with pytest.raises(KeyboardInterrupt):
                run_all(work, out)
        assert not (folder / ("image.json" if step == 4 else "done.json")).exists()
        again = run_all(work, out)
        assert again[:step] == [False] * step and again[step] and out.read_bytes() == image and not any(run_all(work, out))


# ------------------------------------------------------------------ the tool
class Donor:
    def close(self):
        pass


def lost():
    os._exit(9)


def twice(x):
    return 2 * x


def test_calls_that_are_done_apart():
    assert apart(twice, 4)[0] == 8 and sorted((i, found) for i, found, stages in each_apart([(twice, k) for k in range(5)], 2)) == [(k, 2 * k) for k in range(5)]
    with pytest.raises(JobLost, match="too little memory"):
        apart(lost)
    begun = []
    with pytest.raises(ValueError, match="no job.json"):
        for i, *_ in each_apart([(load_job, "nowhere"), *[(twice, k) for k in range(20)]], 1):
            begun.append(i)
    assert len(begun) < 20


def sleeping(path):
    Path(path).write_text(str(os.getpid()))
    time.sleep(60)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="looks at /proc")
def test_a_process_ends_with_the_one_that_started_it(tmp_path):
    """Else it would go on after the tool was killed, and write into the folder beside the next run."""
    said = tmp_path / "pid"
    code = f"from carin.osm.jobs import apart; from tests.test_osm_join import sleeping; apart(sleeping, {str(said)!r})"
    parent = subprocess.Popen([sys.executable, "-c", code], cwd=Path(country.__file__).parents[2])
    until = time.monotonic() + 30
    while not (said.exists() and said.read_text()) and time.monotonic() < until:
        time.sleep(0.05)
    other = Path("/proc") / said.read_text() / "cmdline"
    assert other.exists()
    parent.send_signal(signal.SIGKILL)
    parent.wait()
    until = time.monotonic() + 10
    while other.exists() and other.read_bytes() and time.monotonic() < until:     # without a command line it has ended and nobody has asked for its exit code
        time.sleep(0.05)
    assert not (other.exists() and other.read_bytes())


def test_the_tool(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tool, "open_image", lambda path: Donor())
    monkeypatch.setattr(tool, "CarinVolume", lambda image: image)
    monkeypatch.setattr(tool, "read_constants", lambda volume, lon, lat: constants())
    path, work, out = written(tmp_path / "map.osm.pbf", with_ground()), str(tmp_path / "work"), tmp_path / "o" / "map.iso"
    options = [str(path), "--donor", "d.img", "--box=" + ",".join(map(repr, BOX)), "--grid", f"{GRID.x0},{GRID.y0},{GRID.side}", "--cell-side", str(CELL), "--place", "Testham",
               "--region", "Nowhere", "--country", "Madeupland", "--pond", "100"]
    assert tool.main(["all", work, *options, "--out", str(out), "--jobs", "2", "--timing"]) == 0
    said = capsys.readouterr().out
    built, whole = in_one_piece(load_job(work))
    assert out.read_bytes() == whole and load_job(work).ground["pond"] == 100
    for what in ("table of the whole map: made", "cell 1_1: ", "ground: drawn", "join: ", "links of cell 0_1: ", "  time: ", "sha256 ", f"total: {len(built.tiles)} street tiles", "destinations: ",
                 "turn restrictions: 2 no_left_turn, 1 no_right_turn; 3 entries on the disc; 1 a member is missing left out", "points of interest: ", "not joined to the rest"):
        assert what in said, what
    assert tool.main(["all", work, *options, "--out", str(out), "--jobs", "2"]) == 0
    again = capsys.readouterr().out
    assert again.count("there already") == 1 + 4 + 1 + 1 + 4 + 1 and said.splitlines()[-5:] == again.splitlines()[-5:]
    assert tool.main(["all", work, *options, "--out", str(out), "--cd-id", "54321"]) == 0 and "CD-ID 54321" in capsys.readouterr().out
    shutil.rmtree(work)
    assert tool.main(["job", work, *options]) == 0
    for name in NAMES:
        assert tool.main(["cell", work, name]) == 0
    assert tool.main(["join", work]) == 1 and "error: the ground is not done" in capsys.readouterr().err
    for command in (["ground", work, "--timing"], ["join", work], *(["link", work, name] for name in NAMES), ["image", work, "--out", str(tmp_path / "b.iso"), "--cd-id", "54321"], ["report", work]):
        assert tool.main(command) == 0
    said = capsys.readouterr().out
    assert "CD-ID 54321" in said and "area: " in said and (tmp_path / "b.iso").read_bytes() == build_image(built.data, constants(), "Testham", 54321)
    for wrong in (["all", work, *options], ["all", work, *options, "--out", "x", "--jobs", "0"], ["link", work], ["image", work]):
        with pytest.raises(SystemExit):
            tool.main(wrong)
    monkeypatch.undo()


def test_a_cell_that_fails_ends_the_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tool, "open_image", lambda path: Donor())
    monkeypatch.setattr(tool, "CarinVolume", lambda image: image)
    monkeypatch.setattr(tool, "read_constants", lambda volume, lon, lat: constants())
    (tmp_path / "cuts").mkdir()
    path = written(tmp_path / "map.osm.pbf", with_ground(), box=(*[v - 1 for v in BOX[:2]], *[v + 1 for v in BOX[2:]]))
    for name in NAMES[:3]:
        shutil.copy(path, tmp_path / "cuts" / f"{name}.osm.pbf")
    written(tmp_path / "cuts" / "1_1.osm.pbf", with_ground())                  # it does not say its box
    command = ["all", str(tmp_path / "work"), str(path), "--donor", "d.img", "--box=" + ",".join(map(repr, BOX)), "--grid", f"{GRID.x0},{GRID.y0},{GRID.side}", "--cell-side", str(CELL),
               "--place", "Testham", "--cuts", str(tmp_path / "cuts"), "--out", str(tmp_path / "map.iso")]
    assert tool.main(command) == 1
    said = capsys.readouterr()
    assert "1_1.osm.pbf" in said.err and said.out.count("street tiles,") == 3 and not (tmp_path / "work" / "ground").exists()
    shutil.copy(path, tmp_path / "cuts" / "1_1.osm.pbf")
    assert tool.main(command) == 0
    said = capsys.readouterr().out
    assert said.count("there already") == 2 + 3 and (tmp_path / "map.iso").read_bytes() == in_one_piece(load_job(tmp_path / "work"))[1]
