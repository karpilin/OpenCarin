"""Barriers, private streets, connectors and turn restrictions, on made-up elements (no disc, no OSM data)."""
from types import SimpleNamespace

import pytest

from carin.osm.extract import read_extract
from carin.osm.graph import Plane, build_graph, split_ways
from carin.osm.rules import (BLOCKED, DESTINATION, FREE, GATE, NUMBERED, OPEN, PERMIT, PRIVATE, SHUT, TERTIARY_RULES, Slip, car_access, find_connectors,
                             find_minor, find_restricted, find_slips, for_cars, mark_connectors, mark_minor, mark_restricted, mark_slips, restriction_word,
                             verdict, with_marks, with_slips, _end)
from carin.osm.streets import attributes
from tests.test_osm_extract import CROSS, node, piece, rel, way


# ------------------------------------------------------------------ who may pass
@pytest.mark.parametrize("tags, access", [
    ({}, None), ({"foot": "yes"}, None), ({"access": "no"}, SHUT), ({"access": "no", "motor_vehicle": "private"}, PERMIT),
    ({"motor_vehicle": "no", "motorcar": "destination"}, DESTINATION), ({"vehicle": "agricultural;forestry"}, SHUT),
    ({"access": "agricultural; private"}, PERMIT), ({"access": "private;yes"}, FREE), ({"access": "permissive"}, FREE)])
def test_the_most_special_tag_says_who_may_pass(tags, access):
    assert car_access(tags) == access


@pytest.mark.parametrize("kind, tags, expected", [
    ("bollard", {}, BLOCKED), ("block", {}, BLOCKED), ("cycle_barrier", {}, BLOCKED), ("kissing_gate", {}, BLOCKED), ("chain", {}, BLOCKED),
    ("bollard", {"maxwidth": "2.1"}, OPEN), ("bollard", {"bollard": "rising"}, GATE), ("bollard", {"motor_vehicle": "yes"}, OPEN),
    ("bollard", {"access": "private"}, PRIVATE), ("bollard", {"maxwidth": "2.1", "motor_vehicle": "no"}, BLOCKED),
    ("gate", {}, GATE), ("lift_gate", {}, GATE), ("swing_gate", {}, GATE), ("yes", {}, GATE), ("gate", {"foot": "yes"}, GATE),
    ("gate", {"motor_vehicle": "no"}, BLOCKED), ("gate", {"access": "yes", "motorcar": "no"}, BLOCKED), ("gate", {"vehicle": "bus"}, BLOCKED),
    ("gate", {"access": "private"}, PRIVATE), ("gate", {"access": "customers"}, PRIVATE), ("swing_gate", {"locked": "yes"}, PRIVATE),
    ("gate", {"access": "yes", "locked": "yes"}, OPEN), ("gate", {"access": "private", "vehicle": "destination"}, GATE),
    ("gate", {"access": "private", "motorcar": "yes"}, OPEN), ("gate", {"access": "permissive"}, OPEN),
    ("height_restrictor", {}, OPEN), ("kerb", {}, OPEN), ("cattle_grid", {}, OPEN), ("entrance", {}, OPEN), ("no", {}, OPEN), ("unheard_of", {}, OPEN)])
def test_verdict(kind, tags, expected):
    assert verdict({"barrier": kind, **tags}) == expected


def test_roads_of_the_full_map():
    assert for_cars({"highway": "residential"}) and for_cars({"highway": "residential", "access": "private"})
    assert for_cars({"highway": "service", "name": "Mews", "access": "private"}) and for_cars({"highway": "service"})
    assert not for_cars({"highway": "service", "access": "private"}) and not for_cars({"highway": "residential", "motorcar": "no"})
    assert not for_cars({"highway": "residential", "vehicle": "agricultural"}) and not for_cars({"highway": "track"})
    assert not for_cars({"highway": "service", "service": "driveway", "name": "Mews"})


# ------------------------------------------------------------------ barriers
def ring_road(**barrier):
    """1 - 6 (barrier) - 2 along the south, and a way round over the north."""
    return [node(1, 0, 0), node(6, 10, 0, **barrier), node(2, 20, 0), node(3, 10, 20),
            way(1, [1, 6, 2], highway="residential", name="Short Cut"), way(2, [1, 3, 2], highway="residential", name="Way Round")]


@pytest.mark.parametrize("barrier, outcome", [
    ({"barrier": "bollard"}, "blocked"), ({"barrier": "gate"}, "through road"), ({"barrier": "gate", "access": "private"}, "through road"),
    ({"barrier": "gate", "access": "yes"}, "open"), ({"barrier": "kerb"}, "open")])
def test_a_gate_on_a_road_that_goes_on_is_closed(barrier, outcome):
    data = read_extract(ring_road(**barrier))
    b, = data.barriers
    closed = outcome != "open"
    assert (b.node, b.kind, b.outcome, b.closed, b.ways) == (6, barrier["barrier"], outcome, closed, (1,))
    assert set(data.closed) == ({6} if closed else set()) and data.closed.get(6, b.position) == b.position
    assert [(r.start, r.end) for r in data.graph.roads if r.way == 1] == ([(1, 6), (6, 2)] if closed else [(1, 2)])
    assert not any(r.restricted for r in data.graph.roads)                    # the street is a destination from both sides


def test_a_node_with_another_tag_is_no_barrier():
    data = read_extract(ring_road(highway="crossing"))
    assert not data.barriers and data.graph == build_graph(ring_road())


def street(**barrier):
    return CROSS + [node(6, 30, 10, **barrier), node(7, 40, 10), node(8, 50, 10), way(13, [2, 6, 7], highway="residential", name="Gated Mews"),
                    way(14, [7, 8], highway="residential", name="Inner Close")]


def restricted(data):
    return [(r.way, r.start, r.end) for r in data.graph.roads if r.restricted]


@pytest.mark.parametrize("barrier", [{"barrier": "gate"}, {"barrier": "gate", "access": "private"}, {"barrier": "gate", "vehicle": "destination"}])
def test_a_gate_that_is_the_only_way_in_stays_open_and_the_streets_behind_are_restricted(barrier):
    data = read_extract(street(**barrier))
    assert [b.outcome for b in data.barriers] == ["way in"] and not data.closed
    assert restricted(data) == [(13, 6, 7), (14, 7, 8)]                       # up to the gate the street is open


def test_a_bollard_closes_also_the_only_way_in():
    data = read_extract(street(barrier="bollard"))
    assert [b.outcome for b in data.barriers] == ["blocked"] and set(data.closed) == {6} and restricted(data) == []


def test_all_gates_of_an_estate_stay_ways_in():
    data = read_extract(street(barrier="gate") + [node(9, 50, 20, barrier="gate"), way(15, [8, 9, 4], highway="residential", name="North Way")])
    assert [b.outcome for b in data.barriers] == ["way in", "way in"]
    assert restricted(data) == [(13, 6, 7), (14, 7, 8), (15, 8, 9)]


def test_an_area_with_a_main_road_behind_gates_is_not_restricted_and_keeps_one_way_in():
    data = read_extract(street(barrier="gate", access="private") + [
        node(9, 50, 20, barrier="gate"), way(15, [8, 9, 4], highway="residential", name="North Way"),
        way(16, [7, 9], highway="secondary", name="Main Road")])
    assert restricted(data) == []
    assert [(b.node, b.outcome) for b in data.barriers] == [(9, "way in"), (6, "through road")]     # the one that is not private


def test_a_gate_at_the_end_of_a_road_or_off_the_map_does_nothing():
    data = read_extract(CROSS + [node(6, 30, 10, barrier="gate"), node(7, 40, 10), node(8, 35, 5, barrier="bollard"), node(9, 30, 0),
                                 way(13, [2, 6], highway="residential", name="Short Road"), way(14, [6, 7], highway="service"),
                                 way(15, [7, 8, 9], highway="service")])
    assert {b.node: b.outcome for b in data.barriers} == {6: "end of road", 8: "not on the map"} and not data.closed


# ------------------------------------------------------------------ tertiary roads
HIGH = [node(i, 10 * i, 0) for i in range(1, 7)]
SLOW_TAG = {"maxspeed": "20 mph"}


def high_street(*tags, highway="tertiary"):
    """A street of one name, west to east, made of a way for each of `tags`: ways 1, 2 ..."""
    return HIGH + [way(i, [i, i + 1], highway=highway, name="High Street", **t) for i, t in enumerate(tags, 1)]


def main_roads(elements, *rule):
    """Way -> is it a main road."""
    return {r.way: not r.local for r in read_extract(elements, None, *rule).graph.roads}


@pytest.mark.parametrize("highway", ["tertiary", "tertiary_link"])
def test_a_tertiary_way_is_a_main_road_by_its_own_number(highway):
    """Whatever the other ways of the street are. An empty number is none."""
    elements = high_street({"ref": "C12"}, {}, {"ref": ""}, {"ref": " "}, {"ref": "B99;B100", **SLOW_TAG}, highway=highway)
    numbered = {1: True, 2: False, 3: False, 4: False, 5: True}
    assert main_roads(elements, "numbered") == main_roads(elements[::-1], "numbered") == numbered
    assert main_roads(elements) == main_roads(elements, "all") == dict.fromkeys(numbered, True)


@pytest.mark.parametrize("highway, main", [("motorway", True), ("trunk", True), ("primary", True), ("secondary", True), ("secondary_link", True),
                                           ("unclassified", False), ("residential", False)])
def test_the_number_says_nothing_about_other_roads(highway, main):
    for rule in TERTIARY_RULES:
        assert main_roads(high_street({}, {"ref": "C12"}, highway=highway), rule) == {1: main, 2: main}


@pytest.mark.parametrize("rule, tags, expected", [
    ("numbered", {"ref": "C12"}, (3, 0x8B)), ("numbered", {"ref": "C12", **SLOW_TAG}, (3, 0x85)), ("numbered", {}, (4, 0x8B)),
    ("numbered", SLOW_TAG, (5, 0x85)), ("all", {}, (3, 0x8B)), ("all", SLOW_TAG, (3, 0x85))])
def test_class_and_speed_of_a_tertiary_road(rule, tags, expected):
    road, = read_extract(high_street(tags), tertiary=rule).graph.roads
    assert attributes(road)[:2] == expected


@pytest.mark.parametrize("rule", TERTIARY_RULES)
def test_a_slow_secondary_road_keeps_its_class(rule):
    road, = read_extract(high_street(SLOW_TAG, highway="secondary"), tertiary=rule).graph.roads
    assert attributes(road)[:2] == (3, 0x8B)                                  # and its speed, unlike a tertiary one


def test_a_rule_that_is_not_there():
    for word in ("some", ""):
        with pytest.raises(ValueError, match=f"'{word}' is no rule for tertiary roads: all, numbered"):
            read_extract(high_street({}), tertiary=word)
    for rule in TERTIARY_RULES:
        assert read_extract(high_street({}), tertiary=rule).tertiary == rule
    assert read_extract(high_street({})).tertiary == "all"


@pytest.mark.parametrize("highway, ref, tertiary, behind", [
    ("secondary", None, "numbered", False), ("tertiary", None, "all", False), ("tertiary", "C12", "numbered", False), ("tertiary", None, "numbered", True),
    ("residential", None, "all", True)])
def test_a_tertiary_road_that_is_a_local_street_does_not_open_a_gated_estate(highway, ref, tertiary, behind):
    elements = street(barrier="gate", access="private") + [node(9, 50, 20), way(16, [8, 9], highway=highway, name="Back Lane", **({"ref": ref} if ref else {}))]
    data = read_extract(elements, tertiary=tertiary)
    assert restricted(data) == ([(13, 6, 7), (14, 7, 8), (16, 8, 9)] if behind else [])
    assert (attributes(data.graph.roads[piece(data, 16)]).road_class == 6) == behind


# ------------------------------------------------------------------ slip roads
# a main road 1 - 2 - 3 to the east, another one 4 - 5 - 6 north of it, a side road 7 - 8 - 9 in the south
JUNCTION = [node(i, 100 * ((i - 1) % 3), (0, 100, -100)[(i - 1) // 3]) for i in range(1, 10)] + [node(10, 150, 50), node(11, 150, -50)]
FLOW = {"oneway": "yes"}


def junction(main, other, side, *links):
    return JUNCTION + [way(1, [1, 2, 3], highway=main, **FLOW), way(2, [4, 5, 6], highway=other, **FLOW), way(3, [7, 8, 9], highway=side), *links]


def slips(elements):
    return {r.way: (r.slip, r.trunks) for r in read_extract(elements).graph.roads if r.highway.endswith("_link") and r.on_map}


@pytest.mark.parametrize("kind, main, other, side, expected", [
    ("motorway_link", "motorway", "motorway", "primary", {20: (3, False), 21: (3, False), 22: (2, False), 23: (1, False)}),
    ("motorway_link", "motorway", "trunk", "primary", {20: (2, False), 21: (2, False), 22: (2, False), 23: (1, False)}),
    ("trunk_link", "trunk", "trunk", "primary", {20: (3, True), 21: (3, True), 22: (2, False), 23: (1, False)}),
    ("trunk_link", "trunk", "motorway", "tertiary", {20: (3, True), 21: (3, True), 22: (2, False), 23: (1, False)}),
    ("trunk_link", "trunk", "primary", "trunk", {20: (2, False), 21: (2, False), 22: (3, True), 23: (3, True)}),
    ("primary_link", "trunk", "trunk", "trunk", {20: (0, False), 21: (0, False), 22: (0, False), 23: (0, False)})])
def test_what_a_slip_road_is_for(kind, main, other, side, expected):
    """20 and 21 lead from the main road to the other one, 22 from it to the side road, 23 from there onto it."""
    links = [way(20, [2, 10], highway=kind, **FLOW), way(21, [10, 5], highway=kind, **FLOW), way(22, [2, 11, 8], highway=kind, **FLOW),
             way(23, [2, 7], highway=kind, oneway="-1")]
    assert slips(junction(main, other, side, *links)) == expected


def test_a_slip_road_to_a_ring_and_one_that_leads_nowhere():
    ring = [way(4, [5, 10, 6, 5], highway="trunk", junction="roundabout")]
    links = [way(20, [2, 10], highway="trunk_link", **FLOW), way(21, [6, 3], highway="trunk_link", **FLOW), way(22, [2, 11], highway="trunk_link", **FLOW)]
    found = slips([e for e in junction("trunk", "residential", "residential", *links) if e.get("id") != 2 or e["type"] != "way"] + ring)
    assert found == {20: (2, True), 21: (1, True), 22: (2, True)}             # the ring is a trunk road, but not the main road
    over = [way(20, [2, 11, 8], highway="trunk_link", **FLOW), way(21, [8, 9, 3], highway="trunk_link", **FLOW)]          # off, over the side road, on
    assert slips(junction("trunk", "residential", "tertiary", *over)) == {20: (2, False), 21: (1, False)}
    lane = [way(20, [2, 11], highway="motorway_link"), way(21, [11, 8], highway="service")]           # two-way, and a lane off the map
    assert slips(junction("motorway", "residential", "residential", *lane)) == {20: (2, False)}


@pytest.mark.parametrize("main, other, nodes, expected", [
    ("trunk", "primary", [2, 5], (2, False)), ("trunk", "primary", [5, 2], (2, False)), ("trunk", "trunk", [2, 5], (3, True)),
    ("primary", "primary", [2, 5], (2, False)), ("trunk", "motorway", [5, 2], (3, True))])
def test_a_slip_road_open_both_ways_is_looked_at_end_by_end(main, other, nodes, expected):
    """A trunk road at one end alone does not make it a road from trunk road to trunk road; the same over a second link."""
    found = lambda *links: slips(junction(main, other, "residential", *links))
    assert found(way(20, nodes, highway="trunk_link")) == {20: expected}
    assert found(way(20, [nodes[0], 10], highway="trunk_link"), way(21, [10, nodes[1]], highway="trunk_link")) == {20: expected, 21: expected}


# ------------------------------------------------------------------ private streets
def test_a_street_behind_a_private_street_is_restricted_too():
    data = read_extract(CROSS + [node(6, 30, 10), node(7, 40, 10), way(13, [2, 6], highway="residential", name="Private Way", access="private"),
                                 way(14, [6, 7], highway="residential", name="Public Close")])
    assert restricted(data) == [(13, 2, 6), (14, 6, 7)]


def test_a_private_street_between_two_roads_keeps_both_ends():
    data = read_extract(CROSS + [way(13, [4, 2], highway="residential", name="Private Way", access="private")])
    assert restricted(data) == [(13, 4, 2)] and not data.closed
    assert not [r for r in build_graph(CROSS + [way(13, [4, 2], highway="residential", access="private")]).roads if r.way == 13]


def test_a_street_that_the_map_does_not_join_is_not_restricted():
    apart = [node(6, 60, 10), node(7, 70, 10), way(13, [6, 7], highway="residential", name="Island Close")]
    assert restricted(read_extract(CROSS + apart)) == []


# ------------------------------------------------------------------ connectors
LANES = CROSS + [node(6, 30, 10), node(7, 40, 10), node(8, 10, 30), way(13, [2, 6], highway="service"),
                 way(14, [6, 7], highway="residential", name="Island Close"), way(15, [4, 8], highway="service")]


def test_a_service_road_that_joins_a_street_is_a_connector():
    roads = read_extract(LANES).graph.roads
    assert {r.way: (r.connector, r.on_map) for r in roads if r.highway == "service"} == {13: (True, True), 15: (False, False)}
    assert not any(r.restricted for r in roads)


def test_a_connector_with_a_gate_makes_the_street_restricted():
    gate = [node(9, 25, 10, barrier="gate"), way(13, [2, 9, 6], highway="service")]
    data = read_extract([e for e in LANES if (e["type"], e["id"]) != ("way", 13)] + gate)
    assert [r.connector for r in data.graph.roads if r.way == 13] == [True, True] and restricted(data) == [(13, 9, 6), (14, 6, 7)]
    gate[0] = node(9, 25, 10, barrier="bollard")
    data = read_extract([e for e in LANES if (e["type"], e["id"]) != ("way", 13)] + gate)
    assert not any(r.connector for r in data.graph.roads)


def test_connectors_go_through_several_lanes_and_take_the_shortest_way():
    data = read_extract(CROSS + [node(6, 25, 10), node(7, 40, 10), node(8, 50, 10), node(9, 30, 40), way(13, [2, 6], highway="service"),
                                 way(14, [6, 7], highway="service"), way(15, [2, 9, 7], highway="service"),
                                 way(16, [7, 8], highway="residential", name="Island Close")])
    assert {r.way for r in data.graph.roads if r.connector} == {13, 14}


def test_a_private_service_road_is_a_connector_only_where_nothing_else_joins_a_street():
    street = [node(6, 30, 10), node(7, 40, 10), way(14, [6, 7], highway="residential", name="Public Close")]
    private = way(13, [2, 6], highway="service", access="private")
    data = read_extract(CROSS + street + [private])
    assert [r.way for r in data.graph.roads if r.connector] == [13] and restricted(data) == [(13, 2, 6), (14, 6, 7)]
    around = [node(8, 30, 40), way(15, [2, 8, 6], highway="service")]          # longer, but open to all
    data = read_extract(CROSS + street + [private] + around)
    assert {r.way for r in data.graph.roads if r.connector} == {15} and restricted(data) == []
    assert data.graph == read_extract(CROSS + street + around).graph          # the private one splits no other road
    assert not any(r.connector for r in read_extract(CROSS + street + [way(13, [2, 6], highway="service", service="driveway")]).graph.roads)


def test_the_ends_of_roads_at_gates_are_apart_on_a_large_map():
    """Of 60 million roads, at ids as large as there are. An array of 64 bits holds them."""
    found = [_end(node, road) for node in (13_000_000_000, 13_000_000_001) for road in (-1, 0, 60_000_000)]
    assert found == sorted(set(found)) and found[-1] < 1 << 63


def test_a_connector_is_not_longer_than_its_reach():
    def joined(metres):
        x = 20 + metres / 10
        data = read_extract(CROSS + [node(6, x, 10), node(7, x + 10, 10), way(13, [2, 6], highway="service"),
                                     way(14, [6, 7], highway="residential", name="Far Close")])
        return any(r.connector for r in data.graph.roads)
    assert joined(950) and not joined(1050)


# ------------------------------------------------------------------ turn restrictions
def restriction(word, source="w10", via="n5", target="w12", **tags):
    return rel(1, [(source, "from"), (via, "via"), (target, "to")], type="restriction", restriction=word, **tags)


def test_a_way_that_runs_through_the_junction_is_banned_on_the_side_the_word_means():
    left, right = (read_extract(CROSS + [restriction(w)]) for w in ("no_left_turn", "no_right_turn"))
    assert [(b.source, b.node, b.target) for b in left.rules] == [(piece(left, 10), 5, piece(left, 12, 4))]     # going east, north is left
    assert [(b.target, b.word, b.relation) for b in right.rules] == [(piece(right, 12, 3), "no_right_turn", 1)]


def test_only_bans_the_other_ways_out():
    data = read_extract(CROSS + [restriction("only_straight_on", target="w11")])
    assert [b.target for b in data.rules] == [piece(data, 12, 3), piece(data, 12, 4)]


def test_only_does_not_ban_what_a_oneway_road_forbids():
    into = [node(6, 20, 0), way(13, [6, 5], highway="residential", name="Inward Road", oneway="yes")]
    data = read_extract(CROSS + into + [restriction("only_straight_on", target="w11")])
    assert piece(data, 13) not in {b.target for b in data.rules} and len(data.rules) == 2


def test_a_u_turn_on_the_same_road():
    data = read_extract(CROSS + [restriction("no_u_turn", target="w10")])
    assert [(b.source, b.target) for b in data.rules] == [(piece(data, 10),) * 2]


def test_no_entry_from_two_roads():
    data = read_extract(CROSS + [rel(1, [("w10", "from"), ("w11", "from"), ("n5", "via"), ("w13", "to")], type="restriction", restriction="no_entry"),
                                 node(6, 20, 20), way(13, [5, 6], highway="residential", name="Side Road")])
    assert [(b.source, b.target) for b in data.rules] == [(piece(data, 10), piece(data, 13)), (piece(data, 11), piece(data, 13))]


def test_the_word_for_cars_counts():
    word = lambda **tags: restriction_word({k.replace("__", ":"): v for k, v in tags.items()})
    assert word(restriction="no_left_turn", restriction__motorcar="no_right_turn") == ("no_right_turn", "")
    assert word(restriction__hgv="no_left_turn")[1] == "not for cars"
    assert word(restriction__conditional="no_left_turn @ (Mo-Fr)")[1] == "conditional"
    assert word(restriction="no_left_turn", **{"except": "bus; motorcar"})[1] == "cars are excepted"
    assert word(restriction="no_left_turn", **{"except": "motor_vehicle"})[1] == "cars are excepted"
    assert word(restriction="no_left_turn", hour_on="07:00")[1] == "at certain hours"
    assert word(restriction="no_dancing")[0] is None


@pytest.mark.parametrize("relation, reason", [
    (restriction("no_left_turn", source="w99"), "starts from is not on the map"), (restriction("no_left_turn", target="w99"), "leads to is not on the map"),
    (restriction("no_left_turn", source="w12", target="w10"), "runs through the junction"), (restriction("no_left_turn", via="n1"), "no road that can be driven"),
    (restriction("no_left_turn", via="n3"), "no road that leads to the junction"),
    (rel(1, [("w10", "from"), ("w12", "to")], type="restriction", restriction="no_left_turn"), "a member is missing")])
def test_relations_that_ban_nothing_are_listed(relation, reason):
    data = read_extract(CROSS + [relation])
    assert not data.rules and len(data.rules_left_out) == 1 and reason in data.rules_left_out[0][1]


SIDE = CROSS + [node(6, 20, 20), node(7, 30, 10), way(13, [2, 6], highway="residential", name="Side Road"),
                way(14, [2, 7], highway="residential", name="Far Road")]


def test_a_ban_over_a_way_names_the_roads_between():
    data = read_extract(SIDE + [restriction("no_u_turn", via="w11", target="w13")])
    assert data.rules == ((piece(data, 10), 5, piece(data, 13), (piece(data, 11),), "no_u_turn", 1),)
    data = read_extract(SIDE + [restriction("only_straight_on", via="w11", target="w14")])
    assert [(b.source, b.via, b.target) for b in data.rules] == [(piece(data, 10), (piece(data, 11),), piece(data, 13))]


def test_a_ban_over_a_way_in_several_pieces():
    split = [node(8, 15, 10), node(9, 15, 0), way(11, [5, 8, 2], highway="residential", name="East Road"),
             way(15, [8, 9], highway="residential", name="Between")]
    data = read_extract([e for e in SIDE if (e["type"], e["id"]) != ("way", 11)] + split + [restriction("no_left_turn", via="w11", target="w13")])
    assert [b.via for b in data.rules] == [(piece(data, 11, 5), piece(data, 11, 2))]


def test_a_restriction_may_split_a_way_where_no_road_meets():
    data = read_extract([node(1, 0, 0), node(2, 10, 0), node(3, 20, 0), way(1, [1, 2, 3], highway="residential", name="Long Road"),
                         rel(1, [("w1", "from"), ("n2", "via"), ("w1", "to")], type="restriction", restriction="no_u_turn")])
    assert [(r.start, r.end) for r in data.graph.roads] == [(1, 2), (2, 3)]
    assert data.rules == () and "runs through" in data.rules_left_out[0][1]


# ------------------------------------------------------------------ marks that are found in one place and set in another
def lean(roads, plane=None):
    """The roads as another record, one that has lost its points."""
    return [SimpleNamespace(way=r.way, start=r.start, end=r.end, highway=r.highway, ref=r.ref, oneway=r.oneway, roundabout=r.roundabout, local=r.local,
                            on_map=r.on_map, leaves=r.leaves, arrives=r.arrives, metres=plane and plane.length(r.points)) for r in roads]


MARKED = CROSS + [
    node(6, 30, 10, barrier="gate"), node(7, 40, 10), node(8, 50, 10), node(20, 10, 30), node(21, 10, 40), node(22, 20, 40), node(30, 0, 20), node(31, 0, 30), node(32, 0, 40),
    way(13, [2, 6, 7], highway="residential", name="Gated Mews"), way(14, [7, 8], highway="residential", name="Inner Close"),
    way(20, [4, 20], highway="service"), way(21, [20, 21], highway="residential", name="Far Road"), way(22, [21, 22], highway="tertiary", name="Farther Road"),
    way(23, [4, 30], highway="service"), way(24, [30, 20], highway="service"), way(30, [1, 31], highway="trunk", name="Long Trunk"),
    way(31, [31, 32], highway="trunk_link", oneway="yes")]


def test_finding_on_one_record_and_setting_on_another_is_marking():
    plain = split_ways([e for e in MARKED if e["type"] == "way"], {e["id"]: (e["lon"], e["lat"]) for e in MARKED if e["type"] == "node"}, (6,))
    plane = Plane(51.4)
    roads = mark_connectors(plain, {3}, plane)
    found = find_connectors(lean(plain, plane), {3}, lambda r: r.metres)
    assert {plain[i].way for i in found} == {20} and with_marks(plain, found, connector=True) == roads != list(plain)
    assert find_connectors([], set(), None) == set() and mark_connectors([], set(), plane) == []
    assert {plain[i].way for i in find_connectors(lean(plain, plane), {3}, lambda r: r.metres, avoid=[20])} == {23, 24}
    minor = mark_minor(roads, NUMBERED)
    found = find_minor(lean(roads), NUMBERED)
    assert {roads[i].way for i in found} == {22} and with_marks(roads, found, minor=True) == minor != roads
    slips = mark_slips(minor)
    found = find_slips(lean(minor))
    assert {minor[i].way: marks for i, marks in found.items()} == {31: Slip(2, True)} and with_slips(minor, found) == slips != minor
    tags, verdicts = {r.way: {"access": "private"} if r.way == 21 else {} for r in slips}, {6: GATE}
    restricted = mark_restricted(slips, tags, verdicts)
    found = find_restricted(lean(slips), tags, verdicts)
    assert {slips[i].way for i in found} == {13, 14, 21, 22} and with_marks(slips, found, restricted=True) == restricted != slips
