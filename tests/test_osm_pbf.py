"""The reader of OpenStreetMap files in PBF, on a made-up file (no disc, no OSM data). One step of x or y is 10 m, as in test_osm_extract.py."""
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from carin.osm import timing
from carin.osm.extract import read_extract
from carin.osm.pbf import box_of, pbf_elements
from carin.osm.pois import read_poi_table
from tests.test_osm_extract import CROSS, lonlat, node, rel, square, way
from tools import build_osm_disc as tool

osmium = pytest.importorskip("osmium")
pytest.importorskip("numpy")
pytest.importorskip("tomllib")
BOX = (*lonlat(-50, -50), *lonlat(50, 50))


def written(path, elements, box=None):
    """A file with the elements in the order that such files have; `box` is what it says it was cut with."""
    header = osmium.io.Header()
    if box:
        header.add_box(osmium.osm.Box(*box))
    Path(path).unlink(missing_ok=True)
    with osmium.SimpleWriter(str(path), header=header) as out:
        for e in sorted(elements, key=lambda e: (("node", "way", "relation").index(e["type"]), e["id"])):
            common = dict(id=e["id"], version=1, visible=True, tags=e["tags"])
            if e["type"] == "node":
                out.add_node(osmium.osm.mutable.Node(location=(e["lon"], e["lat"]), **common))
            elif e["type"] == "way":
                out.add_way(osmium.osm.mutable.Way(nodes=e["nodes"], **common))
            else:
                out.add_relation(osmium.osm.mutable.Relation(members=[(m["type"][0], m["ref"], m["role"]) for m in e["members"]], **common))
    return path


def test_the_box_that_a_file_was_cut_with(tmp_path):
    assert box_of(written(tmp_path / "a.osm.pbf", INSIDE, box=(-0.5, 51.0, 0.25, 51.5))) == pytest.approx((-0.5, 51.0, 0.25, 51.5))
    assert box_of(written(tmp_path / "b.osm.pbf", INSIDE)) is None
    (tmp_path / "c.osm.pbf").write_bytes(b"no such file")
    with pytest.raises(ValueError, match="c.osm.pbf"):
        box_of(tmp_path / "c.osm.pbf")


def as_stored(elements):
    """Positions have seven decimals in such a file."""
    return [{**e, "lon": round(e["lon"], 7), "lat": round(e["lat"], 7)} if e["type"] == "node" else e for e in elements]


INSIDE = CROSS + square(20, 0, 0, 10) + square(30, 70, 0, 9) + [
    node(6, 5, 11, addr__housenumber="7", addr__street="West Road", addr__city="Town"), node(7, 9, 9, place="town", name="Town"),
    node(8, 300, 9, place="village", name="Near"), node(9, 12, 12, amenity="cafe", name="Tea"), node(50, 60, 10, barrier="gate"),
    way(13, [2, 50, 30], highway="residential", name="Long Road"),                     # leaves the box, with a gate there
    way(20, [20, 21, 22, 23, 20], leisure="park", name="Park"), way(21, [20, 21, 22], building="yes", addr__housenumber="9", addr__street="West Road"),
    way(30, [30, 31, 32, 33, 30]), way(31, [20, 21]),
    rel(5, [("w20", "outer"), ("w30", "outer")], type="multipolygon", landuse="forest", name="Wood"),      # with a member outside the box
    node(51, 60, 30, addr__housenumber="11", addr__street="West Road"), rel(6, [("w10", "from"), ("n5", "via"), ("w11", "to")], type="restriction",
                                                                            restriction="no_left_turn")]
PATH = way(32, [5, 51], highway="footway")                             # nobody reads it, but the house at its end beyond the box
OUTSIDE = square(40, 200, 200, 9) + [
    node(60, 900, 9, place="village", name="Far"), node(61, 200, 11, amenity="cafe", name="Far Tea"), node(62, 10, 12, natural="tree"),
    way(40, [40, 41, 42, 43, 40], leisure="park"), way(41, [40, 41], highway="residential"), way(42, [20, 21], building="yes"),
    way(43, [1, 2], natural="tree_row"), rel(7, [("w40", "outer")], type="multipolygon", landuse="forest"),
    rel(8, [("w10", ""), ("w41", "")], type="route", route="bus")]


def test_the_same_map_input_as_from_an_overpass_answer(tmp_path):
    table = read_poi_table()
    found = list(pbf_elements(written(tmp_path / "map.pbf", INSIDE + OUTSIDE + [PATH]), BOX, table))
    assert sorted((e["type"], e["id"]) for e in found) == sorted((e["type"], e["id"]) for e in INSIDE if (e["type"], e["id"]) != ("way", 31))
    data = read_extract(found, table)
    assert data == read_extract(as_stored(INSIDE), table)
    assert data.closed == {} and len(data.barriers) == 1 and len(data.rules) == 1 and len(data.ground.areas) == 3
    assert {p.name for p in data.places} == {"Town", "Near"} and len(data.addresses) == 3 and len(data.pois.pois) == 2


def test_points_of_interest_by_the_table(tmp_path):
    path = written(tmp_path / "map.pbf", INSIDE)
    assert not any(e["id"] == 9 for e in pbf_elements(path, BOX))
    table = read_poi_table()
    only = replace(table, categories=tuple(c for c in table.categories if not any(rule.key == "amenity" for rule in c.tags)))
    assert not any(e["id"] == 9 for e in pbf_elements(path, BOX, only))


def test_read_in_another_process(tmp_path):
    table = read_poi_table()
    path = written(tmp_path / "map.pbf", INSIDE + OUTSIDE)
    assert tool.read_apart(path, BOX, table, "all", True) == read_extract(pbf_elements(path, BOX, table), table)
    timing.watch()
    timing.stage("file")
    assert tool.read_apart(path, BOX, table, "all", True).graph.roads
    lines = timing.report()
    assert lines.index("time: of this, the process that read the file:") > 1 and any(line.endswith("MB  towns of the roads") for line in lines)
    with pytest.raises(ValueError, match="none.pbf"):
        tool.read_apart(tmp_path / "none.pbf", BOX, table, "all", True)


def test_faults_of_the_file(tmp_path):
    with pytest.raises(ValueError, match="none.pbf"):
        list(pbf_elements(tmp_path / "none.pbf", BOX))
    (tmp_path / "text.pbf").write_text("no such file")
    with pytest.raises(ValueError, match="text.pbf"):
        list(pbf_elements(tmp_path / "text.pbf", BOX))
    with osmium.SimpleWriter(str(tmp_path / "mixed.pbf")) as out:
        for i in (2, 1):
            out.add_node(osmium.osm.mutable.Node(id=i, location=lonlat(i, i), tags={"place": "town"}))
    with pytest.raises(ValueError, match="not sorted"):
        list(pbf_elements(tmp_path / "mixed.pbf", BOX))
    lost = written(tmp_path / "lost.pbf", INSIDE + [way(44, [1, 999], waterway="stream")])
    assert read_extract(pbf_elements(lost, BOX)).notes["ways without all nodes"] == 1
    (tmp_path / "LOST.PBF").write_bytes(lost.read_bytes())
    assert list(tool.elements_of(tmp_path / "LOST.PBF", BOX, None)) == list(pbf_elements(lost, BOX))
    with pytest.raises(ValueError, match="needs --box"):
        tool.elements_of(lost, None, None)


def ids(found):
    return {e["type"][0] + str(e["id"]) for e in found}


def test_a_line_that_crosses_the_box_without_a_node_in_it(tmp_path):
    """Over a corner of the box, as where four cells of a large map meet; and one that only comes near the corner. A node on the border is in the box."""
    more = [node(70, -100, 30), node(71, 30, -100), node(72, -100, -20), node(73, -20, -100), node(74, 50, 50), node(75, 90, 90), node(76, -100, -122),
            node(77, 50, 0, addr__housenumber="1"), node(78, 51, 0, addr__housenumber="2"),
            way(70, [70, 71], highway="motorway"), way(71, [72, 73], highway="motorway"), way(72, [74, 75], highway="residential")]
    found = ids(pbf_elements(written(tmp_path / "map.pbf", CROSS + more), BOX))
    assert {"w70", "n70", "n71", "w72", "n75", "n77"} <= found and not {"w71", "n72", "n78"} & found
    with_gap = written(tmp_path / "gap.pbf", CROSS + [way(70, [70, 999, 71], highway="motorway"), way(71, [76, 999], highway="motorway"), more[0], more[1], more[6]])        # a node that is not there joins nothing
    assert not {"w70", "w71"} & ids(pbf_elements(with_gap, BOX))


def test_a_part_of_a_map(tmp_path):
    """What the whole map would take and has something in the part, each whole. A road that leaves the map is there as well in a part beyond its edge."""
    path = written(tmp_path / "map.pbf", INSIDE + OUTSIDE)
    table = read_poi_table()
    whole = {(e["type"], e["id"]): e for e in pbf_elements(path, BOX, table)}
    assert {(e["type"], e["id"]): e for e in pbf_elements(path, BOX, table, part=(*lonlat(-900, -900), *lonlat(900, 900)))} == whole
    beyond = list(pbf_elements(path, BOX, table, part=(*lonlat(55, 5), *lonlat(400, 400))))
    assert all(whole[e["type"], e["id"]] == e for e in beyond)
    assert {"w13", "n2", "n50", "w30", "r5", "w20", "n8"} <= ids(beyond) and not {"w10", "w11", "n9", "n6", "r6", "w41", "n60"} & ids(beyond)
    assert "w13" not in ids(pbf_elements(path, (*lonlat(55, 15), *lonlat(400, 400)), table))         # the box alone is another map
    assert not list(pbf_elements(path, BOX, table, part=(*lonlat(-40, -40), *lonlat(-35, -35))))


def county(i, side, name, member=()):
    """A square around the middle as a relation of two ways, with the nodes and the ways from 10 * i on."""
    first = 10 * i
    return [node(first + k, x, y) for k, (x, y) in enumerate(((-side, -side), (side, -side), (side, side), (-side, side)))] + [
        way(first, [first, first + 1, first + 2]), way(first + 1, [first + 2, first + 3, first]),
        rel(i, [(f"w{first}", "outer"), (f"w{first + 1}", "outer"), *member], type="boundary", boundary="administrative", admin_level="6", name=name)]


def test_the_county_around_the_box(tmp_path):
    """No part of its boundary is in the box. Its town far away is no place of the map."""
    town = node(60, 1500, 9, place="city", name="Capital")
    shire = county(100, 2000, "Shire", [("n60", "admin_centre")])
    elsewhere = [{**e, "lon": e["lon"] + 1} if e["type"] == "node" else e for e in county(101, 2000, "Elsewhere")]
    data = read_extract(pbf_elements(written(tmp_path / "map.pbf", INSIDE + [town] + shire + elsewhere), BOX))
    assert {r.filed.region for r in data.graph.roads} == {"Shire"} and {p.name for p in data.places} == {"Town", "Near"}
    cut = [e for e in shire if (e["type"], e["id"]) != ("way", 1001)]
    found = ids(pbf_elements(written(tmp_path / "cut.pbf", INSIDE + [town] + cut + elsewhere), BOX))
    assert not found & {"r100", "r101", "w1000", "n1000"}


def test_a_county_whose_boundary_is_in_the_box(tmp_path):
    data = read_extract(pbf_elements(written(tmp_path / "map.pbf", INSIDE + county(100, 40, "Shire")), BOX))
    assert {r.filed.region for r in data.graph.roads if r.way in (10, 11, 12)} == {"Shire"}
    beside = [{**e, "lon": e["lon"] + 70 * (lonlat(1, 0)[0])} if e["type"] == "node" else e for e in county(100, 40, "Shire", [("n60", "label")])]      # x = 30 to 110
    found = list(pbf_elements(written(tmp_path / "beside.pbf", INSIDE + [node(60, 1500, 9, place="city", name="Capital")] + beside), BOX))
    assert "r100" in ids(found) and "n60" not in ids(found)                # its label far away is no place of this map


def test_places_that_are_relations(tmp_path):
    """3 km from the box, like one that is a node; with the ways of it that are not there otherwise. One that is 20 km away is not taken."""
    def place(i, x):
        return square(10 * i, x, 0, 20) + [way(i, [10 * i + k for k in (0, 1, 2, 3, 0)]), rel(i, [(f"w{i}", "outer")], type="boundary", boundary="place", place="suburb", name=f"Place {i}")]

    data = read_extract(pbf_elements(written(tmp_path / "map.pbf", INSIDE + place(80, 350) + place(81, 2000)), BOX))
    assert {p.name for p in data.places} == {"Town", "Near", "Place 80"}


def test_houses_of_a_street_relation_count_only_near_the_box(tmp_path):
    """However large the file is."""
    def street(i, x):
        return [node(i, x, 3, addr__housenumber=str(i)), rel(i, [(f"n{i}", "house")], type="associatedStreet", name="West Road")]

    data = read_extract(pbf_elements(written(tmp_path / "map.pbf", INSIDE + street(90, 3) + street(91, 300)), BOX))
    assert {a.text for a in data.addresses} == {"7", "9", "90"}


def test_without_a_working_osmium(tmp_path, monkeypatch):
    """Not installed, or installed without the system library that it needs."""
    (tmp_path / "osmium.py").write_text("raise ImportError('libexpat.so.1: cannot open shared object file')")
    for found in ("No module|import of osmium", "libexpat.so.1: cannot open"):
        with monkeypatch.context() as m:
            if "libexpat" in found:
                m.syspath_prepend(str(tmp_path))
                m.delitem(sys.modules, "osmium")
            else:
                m.setitem(sys.modules, "osmium", None)
            with pytest.raises(ValueError, match=f"needs the package osmium .({found}).*libexpat1"):
                next(tool.elements_of(tmp_path / "map.pbf", BOX, None))
