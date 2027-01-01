"""The reader of a rich OpenStreetMap extract, on made-up elements (no disc, no OSM data). One step of x or y is 10 m."""
import json
import math
import re
from dataclasses import replace
from pathlib import Path

import pytest

from carin.osm import extract as extract_module
from carin.osm.extract import AREA_KINDS, TAGS_READ, _read_of, area_kind, read_extract
from carin.osm.graph import Filed, Plane, Points, build_graph, overpass_elements, stream_elements
from carin.osm.pois import TagRule, read_poi_table
from tests.osm_fixture import elements

LAT = 51.4
STEP_X, STEP_Y = 1 / (11132 * math.cos(math.radians(LAT))), 1 / 11132


def lonlat(x, y):
    return x * STEP_X, LAT + y * STEP_Y


def tagged(tags):
    """`addr__street="A"` stands for the tag addr:street."""
    return {k.replace("__", ":"): v for k, v in tags.items()}


def node(i, x, y, **tags):
    lon, lat = lonlat(x, y)
    return {"type": "node", "id": i, "lon": lon, "lat": lat, "tags": tagged(tags)}


def way(i, ids, **tags):
    return {"type": "way", "id": i, "nodes": ids, "tags": tagged(tags)}


def rel(i, members, **tags):
    """Members as ("w10", "outer")."""
    kind = {"n": "node", "w": "way", "r": "relation"}
    return {"type": "relation", "id": i, "tags": tagged(tags),
            "members": [{"type": kind[m[0]], "ref": int(m[1:]), "role": role} for m, role in members]}


def square(first, x, y, side):
    """Four nodes, counter-clockwise."""
    return [node(first, x, y), node(first + 1, x + side, y), node(first + 2, x + side, y + side), node(first + 3, x, y + side)]


# a cross: node 5 in the middle, 1 west, 2 east, 3 south, 4 north
CROSS = [node(1, 0, 10), node(2, 20, 10), node(3, 10, 0), node(4, 10, 20), node(5, 10, 10),
         way(10, [1, 5], highway="residential", name="West Road"), way(11, [5, 2], highway="residential", name="East Road"),
         way(12, [3, 5, 4], highway="residential", name="Long Lane")]


def piece(data, way_id, at=None):
    """Index of the piece of a way, or of the one that ends at a node."""
    return next(i for i, r in enumerate(data.graph.roads) if r.way == way_id and at in (None, r.start, r.end))


# ------------------------------------------------------------------ roads
def test_a_plain_road_extract_gives_the_graph_of_today():
    data = read_extract(elements())
    assert data.graph == build_graph(elements())
    assert not (data.rules or data.closed or data.barriers or data.addresses or data.places or data.ground or data.notes)
    assert read_extract(reversed(elements())) == data
    assert not any(r.minor for r in data.graph.roads)
    assert [r.way for r in read_extract(elements(), tertiary="numbered").graph.roads if r.minor] == [13]     # the tertiary road; it has no number


def test_the_order_does_not_matter_and_an_element_may_come_twice():
    extras = CROSS + [node(6, 5, 11, addr__housenumber="7", addr__street="West Road", addr__city="Town"),
                      node(7, 9, 9, place="town", name="Town")]
    bare = {"type": "way", "id": 10, "tags": {"highway": "residential", "name": "West Road"}}
    assert read_extract([bare] + extras[::-1]) == read_extract(extras)


def test_a_latitude_that_is_given_is_the_one_distances_are_measured_by():
    """A park, and a street that two service roads join to the rest: the western one is longer by its steps to the north."""
    park = square(40, 0, 40, 10)
    extras = CROSS + [node(6, 5, 11, addr__housenumber="7", addr__street="West Road", addr__city="Town"), node(7, 9, 9, place="town", name="Town"),
                      node(20, 10, 35), node(21, 20, 35), node(22, 31, 20), *park, way(20, [20, 21], highway="residential", name="Far Road"),
                      way(21, [4, 20], highway="service"), way(22, [2, 22, 21], highway="service"), way(40, [40, 41, 42, 43, 40], leisure="park")]
    found = read_extract(extras)
    assert found == read_extract(extras, latitude=found.graph.roads[0].points[0][1]) and found.ground.areas[0].size == pytest.approx(10_000, rel=0.01)
    assert {r.way for r in found.graph.roads if r.connector} == {21}
    north = read_extract([dict(e, lat=e["lat"] + 1e-9) if e["id"] == 1 else e for e in extras], latitude=80.0)
    assert north.ground.areas[0].size == pytest.approx(10_000 * math.cos(math.radians(80)) / math.cos(math.radians(LAT)), rel=0.01)


def test_private_lanes_are_chosen_by_the_latitude_that_is_given():
    """Two of them join a street to the rest, one over 150 m to the north and one over 200 m to the east, which are less than 60 m at 80 degrees."""
    extras = CROSS + [node(20, 10, 35), node(21, 30, 35), node(22, 50, 35), way(20, [20, 21], highway="residential", name="Far Road"),
                      way(21, [4, 20], highway="service", access="private"), way(22, [21, 22], highway="service", access="private"),
                      way(23, [2, 22], highway="residential", name="Round")]
    for options, lane in (({}, 21), ({"latitude": 80.0}, 22)):
        assert {r.way for r in read_extract(extras, **options).graph.roads if r.connector} == {lane}


def test_a_road_with_a_missing_node_is_an_error_and_an_area_is_not():
    with pytest.raises(ValueError, match="node 99"):
        read_extract(CROSS + [way(20, [5, 99], highway="road")])
    with pytest.raises(ValueError, match="no roads"):
        read_extract(CROSS[:5])
    data = read_extract(CROSS + [way(20, [1, 2, 99, 1], leisure="park")])
    assert not data.ground and data.notes == {"ways without all nodes": 1}


def test_roads_are_filed_only_when_there_are_places():
    assert {r.filed for r in read_extract(CROSS).graph.roads} == {None}
    data = read_extract(CROSS + [node(6, 0, 0, place="town", name="Town"), way(13, [2, 1], highway="service")])
    assert {(r.on_map, r.filed) for r in data.graph.roads} == {(True, Filed("Town", "", "")), (False, None)}
    assert data.centres == {"Town": (pytest.approx(lonlat(0, 0)),)}


def test_overpass_file(tmp_path):
    good, bad = tmp_path / "good.json", tmp_path / "bad.json"
    good.write_text(json.dumps({"elements": CROSS}), encoding="utf-8")
    bad.write_text("[]", encoding="utf-8")
    assert overpass_elements(good) == CROSS
    with pytest.raises(ValueError, match="not an Overpass"):
        overpass_elements(bad)


@pytest.mark.parametrize("portion", (1, 7, 64, 1 << 20))
def test_overpass_file_in_portions(tmp_path, monkeypatch, portion):
    monkeypatch.setattr("carin.osm.graph.PORTION", portion)
    path = tmp_path / "map.json"

    def read(text):
        path.write_text(text, encoding="utf-8")
        return list(stream_elements(path))

    things = CROSS + [node(6, 1, 1, name='Caf\u00e9 "[{\u4e2d}]" \\')]
    for layout in (dict(), dict(indent=1), dict(ensure_ascii=False, separators=(",", ":"))):
        whole = json.dumps({"version": 0.6, "osm3s": {"elements": [1]}, "elements": things, "remark": "x"}, **layout)
        assert read(whole) == things == overpass_elements(path)
    assert read('{"elements": [ ] }') == []
    for none in ("", "[]", "{}", '{"remark": "elements"}', '{"elements": 3}', "no JSON"):
        with pytest.raises(ValueError, match="not an Overpass"):
            read(none)
    for cut in (whole[:len(whole) // 2], whole[:-1], whole[:-len(',"remark":"x"}')], whole.replace("},{", "}{", 1), whole + "}", whole + "x",
                whole.replace(',"remark"', ' "remark"'), whole.replace(',"elements":[{', '"elements":[{'), whole[:-1] + ",}"):
        with pytest.raises(ValueError, match="not a whole JSON"):
            read(cut)


def test_no_rule_reads_a_tag_that_is_dropped():
    """Every key that the source looks for in tags is kept: written there as a text, or in a list of keys."""
    look = re.compile(r'''tags(?:\(\w*\))?(?:\.get\(|\[)"([^"]+)"|"([^"]+)" (?:not )?in (?:\w+\.)?_?tags\b''')
    kept = _read_of(None)
    for module in ("extract", "graph", "rules", "walkways", "places", "pois", "greens", "ground", "streets"):
        text = Path(extract_module.__file__).with_name(module + ".py").read_text(encoding="utf-8")
        found = {a or b for a, b in look.findall(text)}
        assert all(map(kept, found)), (module, sorted(key for key in found if not kept(key)))
    assert not kept("source") and not kept("building") and kept("addr:place") and kept("restriction:conditional")
    asked = [rule for c in read_poi_table().categories for rule in (*c.tags, *(() if isinstance(c.national, bool) else c.national))]
    first, *others = read_poi_table().categories
    assert _read_of(replace(read_poi_table(), categories=(replace(first, national=(TagRule("heritage"),)), *others)))("heritage") and not kept("heritage")
    assert all(map(_read_of(read_poi_table()), {key for rule in asked for key in (rule.key, *(rule.with_ or ()), *(rule.unless or ()))}))


class Watched(dict):
    """Tags that remember which keys were asked for, whoever asks and however it is written."""
    asked = set()

    def get(self, key, default=None):
        self.asked.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.asked.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.asked.add(key)
        return super().__contains__(key)


def test_no_tag_that_is_dropped_is_asked_for(monkeypatch):
    """The same while a map with something of everything is read and drawn."""
    pytest.importorskip("shapely")
    from carin.osm.ground import draw_ground
    from carin.osm.streets import grid_for
    lean = extract_module._Elements._lean
    watched = lambda e, share, kept: {**lean(e, share, kept), **({"tags": Watched(e["tags"])} if e.get("tags") else {})}
    monkeypatch.setattr(extract_module._Elements, "_lean", staticmethod(watched))
    monkeypatch.setattr(Watched, "asked", set())
    things = CROSS + [node(50, 5, 10, barrier="gate"), node(51, 15, 10, barrier="bollard"), node(52, 3, 11, addr__housenumber="7", addr__street="West Road"),
                      node(53, 9, 9, place="town", name="Town"), node(54, 12, 12, amenity="cafe", name="Tea"), node(55, 30, 10), node(56, 40, 10), node(57, 40, 20),
                      node(58, 10, 30), node(59, 20, 30, entrance="main")]
    gated = {10: [1, 50, 5], 11: [5, 51, 2]}
    things = [{**e, "nodes": gated[e["id"]]} if e["type"] == "way" and e["id"] in gated else e for e in things]
    roads = [dict(highway="trunk", ref="A1", oneway="yes", maxspeed="30 mph"), dict(highway="trunk_link"), dict(highway="service"), dict(highway="tertiary", bridge="yes"),
             dict(highway="pedestrian", name="Walk"), dict(highway="residential", access="private", name="Court"), dict(highway="footway")]
    things += [way(100 + i, line, **tags) for i, (line, tags) in enumerate(zip(([2, 55], [55, 56], [56, 57], [4, 58], [58, 59], [57, 59], [1, 58]), roads))]
    for i, (key, value) in enumerate([*AREA_KINDS, ("building", "yes"), ("place", "suburb"), ("shop", "car"), ("tourism", "museum"), ("historic", "castle")]):
        x, y = 3 * (i % 8), 3 * (i // 8)
        things += square(1000 + 4 * i, x, y, 2) + [way(200 + i, [1000 + 4 * i + k for k in (0, 1, 2, 3, 0)], **{key: value, "name": f"Area {i}"})]
    things += [way(300, [1, 58], railway="rail"), way(301, [3, 2], waterway="river", name="Brook"), way(302, [3, 1], waterway="stream"),
               rel(5, [("w200", "outer")], type="multipolygon", natural="wood"), rel(6, [("w10", "from"), ("n5", "via"), ("w12", "to")], type="restriction", restriction="no_left_turn"),
               rel(7, [("w201", "outer")], type="boundary", boundary="administrative", admin_level="6", name="Shire"),
               rel(8, [("n52", "house"), ("w10", "street")], type="associatedStreet", name="West Road")]
    table = read_poi_table()
    data = read_extract(things, table)
    assert data.ground.areas and data.pois.pois and data.rules and len(data.barriers) == 2 and any(r.on_foot for r in data.graph.roads)
    grid = grid_for(data.graph.extent())
    draw_ground(data.ground, data.places, data.graph, (grid.x0, grid.y0, grid.side), 826)
    asked = Watched.asked
    assert {"highway", "barrier", "maxspeed", "natural", "restriction", "addr:street"} <= asked
    assert not {key for key in asked if not _read_of(table)(key)}


def test_no_rule_for_the_ground_reads_a_tag_that_is_dropped():
    pytest.importorskip("shapely")
    from carin.osm import greens, ground
    pairs = [*ground.CATEGORIES, *ground.BUILT_UP_TAGS, *AREA_KINDS, *greens.WITH_A_NAME, *greens.MEADOWS, *greens.PUBLIC, *greens.SCHOOLS]
    assert {key for key, _ in pairs} <= TAGS_READ


def test_points_are_like_a_tuple():
    plain = ((0.1, 51.5), (0.2, 51.25), (-0.3, 51.0))
    line = Points(plain)
    assert line == plain and plain == line and line == Points(list(plain)) and line != plain[:2] and hash(line) == hash(plain)
    assert (len(line), line[1], line[-1], line[1:], list(line), line != 3) == (3, plain[1], plain[-1], plain[1:], list(plain), True)


# ------------------------------------------------------------------ areas
def test_a_multipolygon_with_a_hole_from_loose_ways():
    data = read_extract(CROSS + square(20, 0, 0, 10) + square(30, 3, 3, 2) + [
        way(20, [20, 21, 22]), way(21, [20, 23, 22]), way(22, [30, 31, 32, 33, 30], natural="water"),
        rel(5, [("w20", "outer"), ("w21", "outer"), ("w22", "inner")], type="multipolygon", leisure="park", name="Park")])
    park, pond = data.ground.areas
    assert (park.osm, park.kind, park.name, len(park.outer), len(park.holes)) == ("r5", "park", "Park", 4, 1)
    assert (pond.osm, pond.kind, pond.holes) == ("w22", "water", ()) and not data.ground.faults
    assert park.size == pytest.approx(9600, rel=.001) and pond.size == pytest.approx(400, rel=.001)
    turn = lambda ring: sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1]))
    corner = lambda ring: [(x - ring[0][0], y - ring[0][1]) for x, y in ring]
    assert turn(corner(park.outer)) > 0 > turn(corner(park.holes[0])) and turn(corner(pond.outer)) > 0


def test_two_outer_rings_are_two_areas_and_an_outer_way_with_the_same_tag_is_not_a_third():
    data = read_extract(CROSS + square(20, 0, 0, 5) + square(30, 10, 0, 5) + square(40, 11, 1, 1) + [
        way(20, [20, 21, 22, 23, 20], natural="wood"), way(21, [30, 31, 32, 33, 30]), way(22, [40, 41, 42, 43, 40]),
        rel(5, [("w20", "outer"), ("w21", "outer"), ("w22", "inner")], type="multipolygon", natural="wood")])
    assert [(a.osm, len(a.holes)) for a in data.ground.areas] == [("r5", 0), ("r5", 1)]


def test_faults_of_a_multipolygon_are_told():
    data = read_extract(CROSS + square(20, 0, 0, 5) + [way(20, [20, 21, 22]), rel(5, [("w20", "outer"), ("w99", "outer")],
                                                                              type="multipolygon", natural="wood")])
    assert not data.ground.areas
    assert data.ground.faults == ((5, "1 ways are not in the extract"), (5, "1 ways do not close a ring"))


def test_a_hole_with_a_concave_outline_is_kept():
    outer = [(0, 0), (80, 0), (80, 60), (40, 5), (0, 60)]
    hole = [(5, 50), (10, 5), (75, 50), (10, 3)]                              # the middle of its first corners is outside the outer ring
    data = read_extract(CROSS + [node(20 + i, *p) for i, p in enumerate(outer)] + [node(30 + i, *p) for i, p in enumerate(hole)] + [
        way(20, [20, 21, 22, 23, 24, 20]), way(21, [30, 31, 32, 33, 30]),
        rel(5, [("w20", "outer"), ("w21", "inner")], type="multipolygon", leisure="park")])
    assert [len(a.holes) for a in data.ground.areas] == [1] and not data.ground.faults


def test_a_hole_that_touches_the_outer_ring_with_every_corner_is_kept():
    data = read_extract(CROSS + square(20, 0, 0, 10) + [node(30, 5, 0), node(31, 10, 5), node(32, 5, 10), node(33, 0, 5)] + [
        way(20, [20, 21, 22, 23, 20]), way(21, [30, 31, 32, 33, 30]),
        rel(5, [("w20", "outer"), ("w21", "inner")], type="multipolygon", leisure="park")])
    assert [len(a.holes) for a in data.ground.areas] == [1] and not data.ground.faults


def test_an_outline_without_a_size_is_counted():
    corners = [(0, 0), (10, 10), (10, 0), (0, 10)]                            # a figure of eight
    data = read_extract(CROSS + [node(20 + i, *p) for i, p in enumerate(corners)] + [way(20, [20, 21, 22, 23, 20], leisure="park")])
    assert not data.ground.areas and data.notes == {"areas left out, whose outline has no size": 1}


def test_members_with_geometry_need_no_ways():
    corners = [lonlat(x, y) for x, y in ((0, 0), (5, 0), (5, 5), (0, 5), (0, 0))]
    wood = rel(5, [("w20", "outer")], type="multipolygon", natural="wood")
    wood["members"][0]["geometry"] = [{"lon": x, "lat": y} for x, y in corners]
    area, = read_extract(CROSS + [wood]).ground.areas
    assert area.outer == tuple(corners[:-1]) and area.size == pytest.approx(2500, rel=.001)


def test_area_kinds():
    assert area_kind({"leisure": "park", "natural": "wood"}) == "park"
    assert area_kind({"landuse": "construction"}) == "built" and area_kind({"landuse": "flowerbed"}) is None
    assert area_kind({"natural": "water", "location": "underground"}) is None


# ------------------------------------------------------------------ lines
def test_railway_ways_that_follow_each_other_are_one_line():
    data = read_extract(CROSS + [node(40, 0, 30), node(41, 50, 30), node(42, 100, 30), node(43, 0, 31), node(44, 100, 31),
                                 way(40, [41, 42], railway="rail", name="Main Line"), way(41, [40, 41], railway="rail", name="Main Line"),
                                 way(42, [44, 43], railway="rail", name="Main Line"),
                                 way(43, [40, 44], railway="rail", service="siding"),
                                 way(44, [40, 43], railway="rail", name="Main Line", tunnel="yes"),
                                 way(45, [1, 40], waterway="canal", name="Cut")])
    assert sorted((line.kind, line.tunnel, len(line.points)) for line in data.ground.lines) == [
        ("rail", False, 2), ("rail", False, 3), ("rail", True, 2), ("river", False, 2)]


def test_a_line_that_runs_in_a_ring_ends():
    data = read_extract(CROSS + square(40, 0, 30, 9) + [way(40, [40, 41, 42], waterway="stream"), way(41, [42, 43, 40], waterway="stream")])
    line, = data.ground.lines
    assert len(line.points) == 5 and line.points[0] == line.points[-1]


# ------------------------------------------------------------------ places and addresses
def test_a_place_with_a_node_and_an_area_is_listed_once():
    data = read_extract(CROSS + square(20, 0, 0, 5) + [
        way(20, [20, 21, 22, 23, 20], place="suburb", name="Old Hill"), node(30, 1, 1, place="suburb", name="Old Hill", population="1,200"),
        rel(5, [("w20", "outer")], type="boundary", place="village", name="Area Only"), node(31, 1, 1, place="island", name="Rock"),
        node(32, 3, 3, place="quarter", name="Mill")])
    assert [(p.osm, p.kind, p.name, p.population) for p in data.places] == [
        ("n30", "suburb", "Old Hill", 1200), ("n32", "quarter", "Mill", 0), ("r5", "village", "Area Only", 0)]
    assert data.places[2].position == pytest.approx(lonlat(2.5, 2.5))
    assert set(data.centres) == {"Old Hill", "Area Only"}                     # nothing is listed under a quarter


def test_addresses_of_nodes_buildings_street_relations_and_interpolation():
    data = read_extract(CROSS + square(20, 4, 11, 2) + [
        way(20, [20, 21, 22, 23, 20], building="yes", addr__housenumber="7A", addr__street="West Road"),
        node(30, 0, 12, addr__housenumber="2", addr__street="West Road"), node(31, 9, 12, addr__housenumber="8", addr__street="West Road"),
        way(30, [30, 31], addr__interpolation="even"),
        node(32, 11, 3, addr__housenumber="5"), rel(6, [("n32", "house")], type="associatedStreet", name="Long Lane"),
        node(33, 1, 1, addr__housenumber="9"), node(34, 1, 1, addr__housenumber="Oak House", addr__street="West Road")])
    assert [(a.street, a.number, a.text, a.osm) for a in data.addresses] == [
        ("Long Lane", 5, "5", "n32"), ("West Road", 2, "2", "n30"), ("West Road", 4, "4", "w30"), ("West Road", 6, "6", "w30"),
        ("West Road", 7, "7A", "w20"), ("West Road", 8, "8", "n31")]
    seven, four = (next(a for a in data.addresses if a.number == n) for n in (7, 4))
    assert (seven.lon, seven.lat) == pytest.approx(lonlat(5, 12)) and (four.lon, four.lat) == pytest.approx(lonlat(3, 12))
    assert data.notes == {"addresses without a street": 1, "addresses without a number in the text": 1}


def test_plane():
    plane = Plane(LAT)
    assert plane.length([lonlat(0, 0), lonlat(3, 4), lonlat(3, 14)]) == pytest.approx(150)


# ------------------------------------------------------------------ points of interest
def test_points_of_interest_come_with_a_table_and_change_nothing_else():
    pytest.importorskip("tomllib")
    elements_ = CROSS + square(20, 11, 11, 8) + [node(30, 5, 11, amenity="fuel", brand="Oil Co"), way(20, [20, 21, 22, 23, 20], leisure="park", name="Park")]
    plain, data = read_extract(elements_), read_extract(elements_, read_poi_table())
    assert not (plain.pois.pois or plain.pois.left_out)
    assert [(p.name, p.category, p.source) for p in data.pois.pois] == [("oil co", 12, "n30"), ("park", 39, "w20")]
    assert replace(data, pois=plain.pois) == plain
    assert read_extract(elements_[::-1], read_poi_table()) == data
    bare = read_extract(CROSS, read_poi_table())
    assert bare == read_extract(CROSS)


@pytest.mark.parametrize("kind", ["route", "multipolygon", "site"])
def test_member_ways_of_a_relation_far_away_are_no_roads(kind):
    """A historic route brought 1,550 roads from other parts of the country into an extract."""
    far = [node(40, 900, 900), node(41, 950, 900), way(40, [40, 41], highway="primary", name="Old Street"),
           way(41, [2, 3], highway="primary", name="Old Street")]
    pytest.importorskip("tomllib")
    relation = rel(5, [("w40", ""), ("w41", ""), ("w10", "")], type=kind, historic="yes", name="Old Street")
    data = read_extract(CROSS + far + [relation], read_poi_table())
    assert {r.way for r in data.graph.roads} == {10, 11, 12, 41}              # those in the area stay, member or not
    assert [n for note, n in data.notes.items() if note.startswith("roads far from all others left out")] == [1]
    assert 40 in {r.way for r in read_extract(CROSS + far + [relation]).graph.roads}     # without points of interest every road stays


@pytest.mark.parametrize("tags", [{"type": "boundary", "boundary": "administrative", "admin_level": "10"}, {"type": "route", "route": "road", "ref": "A1"},
                                  {"type": "restriction", "restriction": "no_left_turn"}])
def test_a_road_that_leaves_the_area_in_several_ways_stays(tags):
    pytest.importorskip("tomllib")
    onward = [node(40, 90, 11), node(41, 200, 11), way(40, [2, 40], highway="primary", name="London Road"), way(41, [40, 41], highway="primary", name="London Road")]
    data = read_extract(CROSS + onward + [rel(5, [("w40", "from"), ("w41", "to")], **tags)], read_poi_table())
    assert {40, 41} <= {r.way for r in data.graph.roads} and not any("left out" in note for note in data.notes)
