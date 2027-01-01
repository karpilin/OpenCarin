"""The table of a whole map, and the parts of the map that are read with it (no disc, no OSM data). One step of x or y is 10 m.

Every map here has a part that is judged otherwise when it is read alone: that is asked for first, and then that the table puts it right."""
from dataclasses import fields, replace

import pytest

numpy = pytest.importorskip("numpy")

from carin.osm import national as national_files  # noqa: E402
from carin.osm.extract import read_extract  # noqa: E402
from carin.osm.graph import BETWEEN, OFF, ON, Filed  # noqa: E402
from carin.osm.national import ARRAYS, load_national, make_national  # noqa: E402
from carin.osm.pois import read_poi_table  # noqa: E402
from carin.osm.streets import build_street_tiles  # noqa: E402
from tests import osm_fixture as fixture  # noqa: E402
from tests.test_osm_extract import node, rel, square, way  # noqa: E402

HOME = {"highway": "residential"}


def pieces(data, ways=None):
    return [replace(r, points=tuple(r.points)) for r in data.graph.roads if ways is None or r.way in ways]


def only(elements, *ways):
    """The elements without the ways that are not named. The nodes stay, as they do no harm."""
    return [e for e in elements if e["type"] != "way" or e["id"] in ways]


def read_part(elements, *ways, **options):
    """(the whole map, the part with these ways read alone, and with the table), where the last has the pieces of the whole."""
    whole, part = read_extract(elements, **options), only(elements, *ways)
    given = read_extract(part, national=make_national(elements, **options), **options)
    assert pieces(given) == pieces(whole, ways) and read_extract(elements, national=make_national(elements, **options), **options) == whole
    return whole, read_extract(part, **options), given


# ------------------------------------------------------------------ what a part cannot know
def test_the_larger_group_of_the_net_is_beyond_the_part():
    """The two streets of ways 1 and 2 are the largest group of the part. In the whole map they are a small one, which lane 3 joins to the rest."""
    elements = [node(1, 0, 0), node(2, 10, 0), node(3, 20, 0), node(4, 30, 0), node(5, 40, 0), node(6, 50, 0), node(7, 60, 0), way(1, [1, 2], **HOME, name="A"),
                way(2, [2, 3], **HOME, name="B"), way(3, [3, 4], highway="service"), *(way(i, [i, i + 1], **HOME, name="C") for i in (4, 5, 6))]
    whole, alone, given = read_part(elements, 1, 2, 3)
    assert [[r.way for r in data.graph.roads if r.connector] for data in (whole, alone, given)] == [[3], [], [3]]


def test_a_private_lane_that_joins_a_street_to_the_rest():
    """Of two private lanes the whole map takes the one that leads to its largest group, and the street is no way through then. The part has neither lane."""
    elements = [node(1, 0, 0), node(2, 10, 0), node(4, 30, 0), node(5, 40, 0), node(6, 50, 0), node(8, 0, 10), way(1, [1, 2], **HOME, name="A"),
                way(2, [2, 4], highway="service", access="private"), way(3, [1, 8], highway="service", access="private"),
                way(4, [4, 5], **HOME, name="C"), way(5, [5, 6], **HOME, name="C")]
    whole, alone, given = read_part(elements, 1, 2, 3)
    assert [[(r.way, r.connector, r.restricted) for r in data.graph.roads] for data in (whole, alone, given)] == [
        [(1, False, True), (2, True, True), (4, False, False), (5, False, False)], [(1, False, False)], [(1, False, True), (2, True, True)]]


def test_the_next_junction_of_a_road_is_beyond_the_part():
    elements = [*(node(i, 10 * i, 0) for i in range(1, 7)), node(7, 50, 10), way(1, [1, 2, 3, 4, 5, 6], highway="tertiary", name="Long Road"), way(2, [5, 7], **HOME)]
    _, alone, given = read_part(elements, 1, tertiary="numbered")
    assert [(r.start, r.end) for r in alone.graph.roads] == [(1, 6)] and [(r.start, r.end) for r in given.graph.roads] == [(1, 5), (5, 6)]
    assert all(r.minor for r in given.graph.roads) and not any(r.minor for r in read_part(elements, 1)[2].graph.roads)


def test_the_end_of_a_chain_of_slip_roads_is_beyond_the_part():
    """Way 2 comes from the motorway, over way 3, and way 5 leads from it to the trunk road beyond way 6."""
    slip = {"highway": "motorway_link", "oneway": "yes"}
    elements = [*(node(i, 10 * i, 0) for i in range(1, 9)), way(1, [1, 2], highway="primary"), way(2, [3, 2], **slip), way(3, [4, 3], **slip),
                way(4, [5, 4], highway="motorway"), way(5, [3, 6], highway="trunk_link", oneway="yes"), way(6, [6, 7], highway="trunk_link", oneway="yes"),
                way(7, [7, 8], highway="trunk")]
    found = [{r.way: (r.slip, r.trunks) for r in data.graph.roads if r.way in (2, 5)} for data in read_part(elements, 1, 2, 5)]
    assert found[0] == found[2] == {2: (OFF, False), 5: (BETWEEN, True)} and found[1] == {2: (ON, False), 5: (ON, True)}


def test_the_post_town_follows_from_addresses_beyond_the_part():
    """One address in the part, and it names the village; most of its postcode district names the town."""
    address = dict(addr__street="Green Lane", addr__postcode="ZZ9 1AA")
    near = [node(1, 0, 0), node(2, 10, 0), node(3, 5, 1, **address, addr__city="Village"), way(1, [1, 2], **HOME, name="Green Lane")]
    far = [node(10, 200, 0), node(11, 210, 0), *(node(20 + i, 200 + i, 1, **address, addr__city="Town") for i in range(3)), way(2, [10, 11], **HOME, name="Far Lane")]
    whole, table = read_extract(near + far), make_national(near + far)
    assert pieces(read_extract(near))[0].filed == Filed("Village", "", "")
    assert pieces(read_extract(near, national=table)) == pieces(whole, [1]) and pieces(whole)[0].filed == Filed("Town", "", "")


def test_whether_a_gate_closes_depends_on_the_net_beyond_the_part():
    """The ends of the street with the gate hang together over ways 3 and 4; the bollard is on way 5, beyond the part. Without these the gate is the way in, and what lies behind it is restricted."""
    elements = [*(node(i, 10 * i, 0, **({"barrier": "gate"} if i == 3 else {})) for i in range(1, 6)), node(6, 30, 20), node(7, 30, 30, barrier="bollard"), node(8, 30, 40),
                way(1, [1, 2], **HOME, name="A"), way(5, [6, 7, 8], **HOME, name="North"), way(2, [2, 3, 4], **HOME, name="Gate Street"), way(3, [1, 6], **HOME, name="Round"), way(4, [6, 4], **HOME, name="Round"),
                rel(1, [("w1", "from"), ("n2", "via"), ("w2", "to")], type="restriction", restriction="no_straight_on")]
    whole, alone, given = read_part(elements, 1, 2)
    assert [b.outcome for b in alone.barriers] == ["way in"] and not alone.closed and [r.restricted for r in alone.graph.roads] == [False, False, True]
    assert set(whole.closed) == {3, 7} and given.barriers == tuple(b for b in whole.barriers if b.node == 3) and set(given.closed) == {3} and not any(r.restricted for r in given.graph.roads)
    assert given.rules == alone.rules == whole.rules and len(given.rules) == 1


def test_a_pedestrian_street_and_what_it_joins_beyond_the_part():
    """Way 2 hangs on the map by ways 4 and 5, which the part lacks; the first meets it on its way, the second cuts way 1. The drive that crosses it
    stays in one piece. Way 6 hangs on nothing."""
    elements = [*(node(i, 10 * i, 0) for i in range(1, 5)), node(5, 20, 10), node(6, 20, 20), node(7, 10, 10), node(8, 30, 10), node(9, 30, 20), node(10, 20, 30), node(11, 90, 0), node(12, 99, 0),
                way(1, [1, 2, 3], **HOME, name="A"), way(6, [11, 12], highway="pedestrian"), way(2, [5, 6, 10], highway="pedestrian", name="Walk"), way(3, [7, 5, 8], highway="service"),
                way(4, [6, 9], **HOME, name="North"), way(5, [2, 5], highway="pedestrian", name="Walk")]
    whole, _, given = read_part(elements, 1, 3)
    assert [(r.way, r.start, r.end) for r in given.graph.roads] == [(1, 1, 2), (1, 2, 3), (3, 7, 8)]
    whole, alone, given = read_part(elements, 1, 2, 3, 6)
    assert [r.way for r in alone.graph.roads] == [1, 3] and [(r.way, r.start, r.end) for r in given.graph.roads[2:]] == [(3, 7, 8), (2, 5, 6), (2, 6, 10)]
    assert [data.notes["pedestrian streets left out, that join no road of the map"] for data in (whole, alone, given)] == [1, 2, 1]


def test_where_two_nodes_have_one_place_a_piece_is_named_as_in_the_whole_map():
    """A pedestrian street joins way 2, which has a node of its own where way 1 has node 2: that cuts way 1 too, at the node of the other."""
    elements = [node(1, 0, 0), node(2, 10, 0), node(3, 20, 0), node(4, 10, 0), node(5, 10, 10), node(6, 10, 20), way(1, [1, 2, 3], **HOME, name="A"),
                way(2, [5, 4], **HOME, name="B"), way(3, [4, 6], highway="pedestrian", name="Walk")]
    _, alone, given = read_part(elements, 1)
    assert [(r.start, r.end) for r in alone.graph.roads] == [(1, 3)] and [(r.start, r.end) for r in given.graph.roads] == [(1, 4), (4, 3)]


def test_town_centres_and_places_are_those_of_the_whole_map():
    """Four of the five shops of the town are beyond the part, and so is the place itself."""
    pytest.importorskip("tomllib")
    table = read_poi_table()
    shop = dict(shop="supermarket", addr__street="High Street")
    near = [node(1, 0, 0), node(2, 20, 0), way(1, [1, 2], **HOME, name="High Street"), node(9, 12, 1, name="Shop 9", **shop)]
    far = [node(3, 40, 0), way(2, [2, 3], **HOME, name="Long Street"), *(node(10 + i, 24 + i, 1, name=f"Shop {i}", **shop) for i in range(5)),
           node(5, 15, 1, place="town", name="Town"), node(6, 300, 0, place="village", name="Away"), node(7, 36, 1, place="suburb", name="Side")]
    whole, national = read_extract(near + far, table), make_national(near + far, table)
    ring = [p for p in whole.pois.pois if p.category == table.centres.code]
    assert len(ring) == 1 and ring[0].road == (1, 1, 2) and whole.pois.left_out
    alone, given = read_extract(near, table), read_extract(near, table, national=national)
    assert not alone.places and {p.category for p in alone.pois.pois} == {p.category for p in given.pois.pois} - {table.centres.code}
    assert [p for p in given.pois.pois if p.category == table.centres.code] == ring and (given.places, given.centres) == (whole.places, whole.centres)
    assert read_extract(near + far, table, national=national) == whole
    beyond = read_extract(far + [near[1]], table, national=national)                       # it has the town and the shops, and not the road of any of them
    assert beyond.pois == whole.pois._replace(pois=()) and {p.road for p in whole.pois.pois} == {(1, 1, 2)}


def test_a_point_of_interest_is_at_its_road_in_the_whole_map_or_not_in_the_part():
    """The park lies nearest to way 2, which the first part lacks: read alone it puts the park at way 1, whose line would then keep more points."""
    pytest.importorskip("tomllib")
    table = read_poi_table()
    elements = [node(1, 0, 0), node(2, 0, 20), node(3, 13, 0), node(4, 13, 20), *square(10, 2, 5, 10), node(20, 1, 18, amenity="pub", name="The Bell"),
                way(1, [1, 2], **HOME, name="West"), way(2, [3, 4], **HOME, name="East"), way(3, [2, 4], **HOME, name="North"),
                way(10, [10, 11, 12, 13, 10], leisure="park", name="Green")]
    whole, national = read_extract(elements, table), make_national(elements, table)
    at = lambda data: {p.name: p.road for p in data.pois.pois}
    west, east = only(elements, 1, 10), only(elements, 2, 10)
    assert at(whole) == {"green": (2, 3, 4), "the bell": (1, 1, 2)} and at(read_extract(west, table))["green"] == (1, 1, 2)
    parts = [read_extract(part, table, national=national) for part in (west, east)]
    assert [at(part) for part in parts] == [{"the bell": (1, 1, 2)}, {"green": (2, 3, 4)}]
    assert tuple(sorted(p for part in parts for p in part.pois.pois)) == whole.pois.pois


def test_a_road_far_from_all_others_is_left_out_of_every_part():
    """The part has nothing but that road, and so cannot see that it is far away. Its neighbour, which the park has too, is no such road."""
    pytest.importorskip("tomllib")
    table = read_poi_table()
    elements = [node(1, 0, 0), node(2, 20, 0), node(3, 900, 0), node(4, 910, 0), node(5, 5, 5), way(1, [1, 2], **HOME, name="A"), way(2, [3, 4], **HOME, name="Far"),
                way(3, [2, 5], **HOME, name="B"), rel(1, [("w2", ""), ("w3", "")], type="multipolygon", leisure="park", name="Park")]
    whole, national = read_extract(elements, table), make_national(elements, table)
    assert {r.way for r in whole.graph.roads} == {1, 3} and national.strays == {2}
    part = only(elements, 2, 3)
    assert {r.way for r in read_extract(part, table).graph.roads} == {2, 3}
    given = read_extract(part, table, national=national)
    assert pieces(given) == pieces(whole, [3]) and sum(given.notes.values()) == 1
    with pytest.raises(ValueError, match="no roads"):
        read_extract(only(elements, 2), table, national=national)


def test_a_latitude_that_is_given_is_in_the_table():
    elements = [node(1, 0, 0), node(2, 20, 5), way(1, [1, 2], **HOME), *square(10, 0, 10, 10), way(2, [10, 11, 12, 13, 10], leisure="park")]
    assert make_national(elements).latitude == elements[0]["lat"]
    national = make_national(elements, latitude=60.0)
    assert read_extract(elements, national=national) == read_extract(elements, latitude=60.0) != read_extract(elements)


def test_turns_and_rows_of_houses_of_a_part_are_measured_by_the_latitude_of_the_whole_map():
    """Who comes from the south-west goes straight on to the east or to the north, and the houses stand around a corner."""
    elements = [node(1, 0, 0), node(2, 10, 10), node(3, 20, 11), node(4, 10, 20), way(1, [1, 2], **HOME, name="A"), way(2, [3, 2, 4], **HOME, name="B"), way(3, [1, 3], **HOME),
                rel(1, [("w1", "from"), ("n2", "via"), ("w2", "to")], type="restriction", restriction="no_straight_on"),
                node(10, 0, 30, addr__housenumber="1", addr__street="B"), node(11, 10, 30), node(12, 10, 40, addr__housenumber="9", addr__street="B"),
                way(10, [10, 11, 12], addr__interpolation="odd")]
    usual, whole = read_extract(elements), read_extract(elements, latitude=80.0)
    assert usual.rules != whole.rules and usual.addresses != whole.addresses and len(whole.addresses) == 5
    assert read_extract(elements, national=make_national(elements, latitude=80.0)) == whole


# ------------------------------------------------------------------ the tiles of a part
def test_a_tile_of_a_part_is_that_of_the_whole_map():
    """The part is what touches the western tile, and the eastern one decides the town, the next junction and the connector there."""
    w, h = fixture.GRID.steps
    nodes = {1: (200, 300), 2: (900, 300), 3: (w - 100, 300), 4: (w + 400, 310), 5: (w + 900, 300), 6: (w + 400, 800), 7: (1300, 700), 8: (300, 700), 9: (w + 500, 900),
             10: (w + 300, 900), 11: (200, 340), 12: (w + 420, 340), 13: (w + 430, 340), 14: (w + 440, 340), 20: (w - 500, 700)}
    ways = [(1, [1, 2], {**HOME, "name": "First Street"}), (2, [2, 3, 4, 5], {**HOME, "name": "Long Road"}), (3, [4, 6], {**HOME, "name": "Side Road"}),
            (4, [7, 8], {**HOME, "name": "Lone Lane"}), (5, [7, 20, 10], {"highway": "service"}), (6, [10, 9], {**HOME, "name": "North"}), (7, [9, 6], {**HOME, "name": "North"})]
    address = {"addr:street": "First Street", "addr:postcode": "ZZ9 1AA", "addr:housenumber": "1"}
    city = {11: "Village", 12: "Town", 13: "Town", 14: "Town"}
    elements = [{**e, "tags": {**address, "addr:city": city[e["id"]]}} if e["type"] == "node" and e["id"] in city else e for e in fixture.elements(nodes, ways)]
    part = [e for e in elements if (e["type"] == "way" and e["id"] in (1, 2, 4, 5)) or (e["type"] == "node" and e["id"] not in (12, 13, 14))]

    def west(data):
        tile = build_street_tiles(data.graph, fixture.GRID, fixture.TABLE, fixture.PLACE, addresses=data.addresses)[0, 0]
        return tile.block(), tile.neighbour, tile.labels, tile.numbers, tile.lines
    whole, alone = west(read_extract(elements)), west(read_extract(part))
    assert west(read_extract(part, national=make_national(elements))) == whole != alone
    assert len(whole[1]) == 2 and len(alone[1]) == 1 and {label.town for label in whole[2]} == {"town"} and "village" in {label.town for label in alone[2]}


# ------------------------------------------------------------------ files, and what does not fit together
def test_a_table_that_was_written_away_is_the_same_table(tmp_path):
    pytest.importorskip("tomllib")
    table = read_poi_table()
    elements = [*(node(i, 10 * i + 0.123456789, 0.1 * i, **({"barrier": "gate"} if i == 2 else {})) for i in range(1, 7)), node(7, 30, 10), node(8, 45, 9, place="town", name="T\u00f6wn"),
                node(5_000_000_000, 60, 10), way(1, [5, 4, 3, 2, 1], **HOME, name="A"), way(2, [5, 6], highway="service", access="private"), way(5_000_000_003, [6, 5_000_000_000], **HOME, name="B"),
                way(4, [3, 7], highway="pedestrian"), way(5, [1, 7, 1], highway="trunk_link"), way(-6, [5_000_000_000, 7], highway="trunk"),
                node(40, 11, 1, amenity="hospital", name="St. \u00c9lan's", addr__street="A", addr__housenumber="12A", addr__postcode="ZZ9 1AA", phone="020 7946 0000"),
                node(41, 41, 1, amenity="fuel", brand="BP")]
    made = make_national(elements, table)
    made.save(tmp_path / "national")
    read = load_national(tmp_path / "national")
    for f in fields(made):
        a, b = getattr(made, f.name), getattr(read, f.name)
        assert a.dtype == b.dtype and numpy.array_equal(a, b) and len(a) if f.name in ARRAYS else a == b and type(a) == type(b), f.name
    assert isinstance(read.pieces, numpy.memmap) and made.cuts and made.barriers and made.places and len(made.filed) > 1 and len(set(made.pieces["marks"].tolist())) > 2
    assert sorted(p.name for p in (tmp_path / "national").iterdir()) == ["junctions.npy", "pieces.npy", "pois.npy", "rest.pickle"]
    assert {p.name: (p.house, p.phone, p.postcode, p.brand) for p in read.pois_on(read_extract(elements, table).graph.roads).pois} == {
        "st. \u00e9lan's": ("12a", "+442079460000", "zz9 1", ""), "bp": ("", "", "", "bp")}
    assert read_extract(elements, table, national=read) == read_extract(elements, table)
    made.save(tmp_path / "national")                                          # over the old one


def test_a_table_that_was_broken_off_cannot_be_loaded(tmp_path, monkeypatch):
    """The second one would else have the pieces of the one map and the towns of the other."""
    elements = [node(1, 0, 0), node(2, 10, 0), way(1, [1, 2], **HOME), node(5, 5, 5, place="town", name="Town")]
    make_national(elements).save(tmp_path)
    real = national_files.os.replace

    def stop(part, name):
        if name.name == national_files.REST:
            raise OSError("no space left")
        real(part, name)
    monkeypatch.setattr(national_files.os, "replace", stop)
    with pytest.raises(OSError, match="no space"):
        make_national(elements + [way(2, [2, 1], **HOME)]).save(tmp_path)
    with pytest.raises(FileNotFoundError):
        load_national(tmp_path)


def test_a_part_of_another_map_is_an_error():
    elements = [node(1, 0, 0), node(2, 10, 0), node(3, 20, 0), node(4, 10, 10), way(1, [1, 2, 3], **HOME), way(2, [2, 4], **HOME)]
    national = make_national(elements)
    for other, what in ((elements + [way(3, [3, 4], **HOME)], "way 3 has a piece from node 3 to 4"), ([*elements[:4], way(1, [1, 3], **HOME)], "way 1 has a piece from node 1 to 3"),
                        ([*elements[:4], way(1, [1, 2], **HOME)], "way 1 has more pieces")):
        with pytest.raises(ValueError, match=what):
            read_extract(other, national=national)
    for options, what in ((dict(tertiary="numbered"), "tertiary"), (dict(pedestrian=False), "pedestrian")):
        with pytest.raises(ValueError, match=what):
            read_extract(elements, national=national, **options)
        assert read_extract(elements, national=make_national(elements, **options), **options) == read_extract(elements, **options)
    with pytest.raises(ValueError, match="latitude"):
        read_extract(elements, national=national, latitude=51.0)
    with pytest.raises(ValueError, match="points of interest"):
        pytest.importorskip("tomllib")
        read_extract(elements, read_poi_table(), national=national)
