"""Pedestrian streets on the map: which ways they are, how they hang on the roads for cars, and what their segments say (no disc, no OSM data)."""
from collections import Counter
from dataclasses import replace

import pytest

from carin.osm.extract import read_extract
from carin.osm.graph import walkway
from carin.osm.rules import place_rules
from carin.osm.streets import STEP, attributes, build_street_tiles, centre_street, cut_off_streets, subtype
from tests.osm_fixture import GRID, PLACE, TABLE, elements, lonlat

NODES = {1: (100, 500), 2: (500, 500), 3: (900, 500), 4: (500, 700), 5: (700, 700), 6: (700, 900), 7: (1200, 900), 8: (1300, 900), 9: (900, 700),
         10: (1200, 1100), 11: (1300, 1100)}
ROAD = (1, [1, 2, 3], {"highway": "primary", "name": "High Street", "ref": "A1"})
WALKS = [(2, [2, 4, 5], {"highway": "pedestrian", "name": "High Street"}),                    # leaves the road in the middle
         (3, [5, 6], {"highway": "pedestrian", "oneway": "yes", "maxspeed": "20 mph", "motor_vehicle": "no"})]
ISLAND = (4, [7, 8], {"highway": "pedestrian", "name": "Pier Walk"})
SQUARE = (5, [4, 5, 9, 4], {"highway": "pedestrian", "area": "yes", "name": "Market Square"})


def read(*ways, extra=(), **options):
    return read_extract([*elements(NODES, ways), *extra], **options)


def built(data, closed=(), **options):
    tiles = build_street_tiles(data.graph, GRID, TABLE, PLACE, **options)
    return tiles, place_rules(tiles, GRID, data.graph.roads, data.rules, {n: lonlat(NODES[n]) for n in closed})


@pytest.mark.parametrize("tags, there", [
    ({}, True), ({"motor_vehicle": "no"}, True), ({"vehicle": "destination"}, True), ({"area": "yes"}, False), ({"foot": "private"}, False),
    ({"access": "private"}, False), ({"access": "no", "foot": "designated"}, True), ({"highway": "footway"}, False), ({"highway": "residential"}, False)])
def test_which_ways_are_pedestrian_streets(tags, there):
    assert walkway({"highway": "pedestrian", **tags}) == there


def test_a_road_is_cut_where_a_pedestrian_street_joins_it():
    data = read(ROAD, *WALKS, ISLAND, SQUARE)
    assert [(r.way, r.start, r.end, r.on_foot, r.oneway) for r in data.graph.roads] == [
        (1, 1, 2, False, 0), (1, 2, 3, False, 0), (2, 2, 5, True, 0), (3, 5, 6, True, 0)]
    assert data.notes == {"pedestrian streets left out, that join no road of the map": 1, "pedestrian squares left out": 1}
    first, second, walk, _ = data.graph.roads
    assert replace(first, end=3, points=first.points + second.points[1:]) == read(ROAD).graph.roads[0]         # all marks of the whole road
    assert not any(walk.leaves(n) or walk.arrives(n) for n in (2, 5))


def test_a_road_is_not_cut_where_a_pedestrian_street_only_has_a_node_at_the_same_place():
    there = {**NODES, 4: NODES[2]}
    data = read_extract(elements(there, [(1, [1, 2, 3], ROAD[2]), (2, [1, 4], {"highway": "pedestrian", "name": "Side Walk"})]))
    assert [(r.way, r.start, r.end) for r in data.graph.roads] == [(1, 1, 3), (2, 1, 4)]


def test_without_them_the_map_is_as_it_was():
    data = read(ROAD, *WALKS, ISLAND, SQUARE, pedestrian=False)
    assert data == read(ROAD) and not data.notes


def test_a_pedestrian_street_of_which_a_node_is_missing_is_left_out():
    data = read(ROAD, (2, [2, 99], {"highway": "pedestrian"}))
    assert data.graph == read(ROAD).graph


def test_the_segments_are_class_6_and_closed_both_ways():
    data = read(ROAD, *WALKS)
    assert [(attributes(r).road_class, subtype(r)) for r in data.graph.roads] == [(2, 0), (2, 0), (6, 6), (6, 5)]      # with a name, without one
    (tile,), _ = ([t for t in tiles.values()] if isinstance(tiles, dict) else tiles for tiles in built(data))
    raw = {(label.name, road.way): tuple(s.raw[i] for i in (0x0A, 0x0B, 0x10, 0x11)) for s, label, road in zip(tile.tile.segs, tile.labels, tile.roads)}
    assert raw == {("high street", 1): (0x8B, 12, 2, 0x20), ("high street", 2): (0x82, 0x3C, 0x66, 0x20), ("", 3): (0x82, 0x3C, 0x56, 0x20)}


def test_what_is_left_out_is_counted():
    square, private = (20, [2, 5, 6, 2], {"highway": "pedestrian", "area": "yes"}), (21, [2, 6], {"highway": "pedestrian", "foot": "private"})
    notes = lambda *ways, **more: {k: n for k, n in read(ROAD, *ways, **more).notes.items() if "pedestrian" in k}
    assert notes(*WALKS, square, private, ISLAND) == {"pedestrian squares left out": 1, "private pedestrian streets left out": 1,
                                                      "pedestrian streets left out, that join no road of the map": 1}
    assert notes(*WALKS) == {} == notes(square, private, pedestrian=False)


def test_a_ban_names_the_pieces_of_a_cut_road():
    side = (6, [3, 9], {"highway": "residential", "name": "Side Road"})
    ban = {"type": "relation", "id": 9, "tags": {"type": "restriction", "restriction": "no_left_turn"},
           "members": [{"type": "way", "ref": 1, "role": "from"}, {"type": "node", "ref": 3, "role": "via"}, {"type": "way", "ref": 6, "role": "to"}]}
    data = read(ROAD, side, *WALKS, extra=[ban])
    (found,) = data.rules
    assert [(r.way, r.start, r.end) for r in (data.graph.roads[found.source], data.graph.roads[found.target])] == [(1, 2, 3), (6, 3, 9)]


def test_a_bollard_where_a_pedestrian_street_begins_closes_nothing_more():
    data = read(ROAD, *WALKS)
    tiles, placed = built(data, closed=[2])
    assert placed.closed == 2 and {road.way for t in tiles.values() for s, road in zip(t.tile.segs, t.roads) if s.turns} == {1}


def test_the_middle_of_a_town_is_on_a_pedestrian_street_only_where_there_is_no_other():
    def centre(*ways):
        tiles, _ = built(read(*ways))
        key, offset = centre_street(tiles, GRID, GRID.x0 + 700 * STEP, GRID.y0 + 900 * STEP, lambda label: label.name != "pier road")
        return tiles[key].labels[list(tiles[key].tile.offsets()[0].values()).index(offset)].name
    lane = (7, [1, 2], {"highway": "residential"})
    assert centre(ROAD, WALKS[1]) == "high street" and centre(lane, WALKS[0]) == ""
    assert centre((7, [7, 10], {"highway": "residential", "name": "Pier Road"}), ISLAND) == "pier walk"


def test_a_street_behind_one_is_still_cut_off():
    data = read(ROAD, *WALKS, (8, [6, 7], {"highway": "residential", "name": "Lost Lane"}))
    assert cut_off_streets(built(data)[0], GRID) == {"lost lane": True}


def test_house_numbers_go_to_the_pedestrian_part():
    house = {"type": "node", "id": 50, "lon": lonlat((600, 710))[0], "lat": lonlat((600, 710))[1], "tags": {"addr:housenumber": "12", "addr:street": "High Street"}}
    data = read(ROAD, *WALKS, extra=[house])
    tiles, _ = built(data, addresses=data.addresses)
    numbered = Counter(road.way for t in tiles.values() for road, n in zip(t.roads, t.numbers) if 12 in n[:4])
    assert numbered == {2: 1}
