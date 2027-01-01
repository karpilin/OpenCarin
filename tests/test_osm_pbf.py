"""The reader of OpenStreetMap files in PBF, on a made-up file (no disc, no OSM data). One step of x or y is 10 m, as in test_osm_extract.py."""
from dataclasses import replace

import pytest

from carin.osm.extract import read_extract
from carin.osm.pbf import pbf_elements
from carin.osm.pois import read_poi_table
from tests.test_osm_extract import CROSS, lonlat, node, rel, square, way
from tools import build_osm_disc as tool

osmium = pytest.importorskip("osmium")
pytest.importorskip("numpy")
pytest.importorskip("tomllib")
BOX = (*lonlat(-50, -50), *lonlat(50, 50))


def written(path, elements):
    """A file with the elements in the order that such files have."""
    with osmium.SimpleWriter(str(path)) as out:
        for e in sorted(elements, key=lambda e: (("node", "way", "relation").index(e["type"]), e["id"])):
            common = dict(id=e["id"], version=1, visible=True, tags=e["tags"])
            if e["type"] == "node":
                out.add_node(osmium.osm.mutable.Node(location=(e["lon"], e["lat"]), **common))
            elif e["type"] == "way":
                out.add_way(osmium.osm.mutable.Way(nodes=e["nodes"], **common))
            else:
                out.add_relation(osmium.osm.mutable.Relation(members=[(m["type"][0], m["ref"], m["role"]) for m in e["members"]], **common))
    return path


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
    with pytest.raises(ValueError, match="needs --box"):
        tool.elements_of(lost, None, None)
