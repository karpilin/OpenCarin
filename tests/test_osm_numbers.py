"""House numbers on street lines, on made-up addresses (no disc, no OSM data). Positions are metres."""
import pytest

from carin.osm.graph import Plane, Road
from carin.osm.numbers import (MIXED, NO_NUMBERS, NONE, ONE_PARITY, Address, Numbers, interpolated, locate, nearest_on, number_ranges,
                               numbered, parse_number, road_lines, spelling)

SAME = lambda p: p                     # the addresses below are in metres already


def house(number, x, y, street="High Street"):
    return Address(street, number, x, y)


@pytest.mark.parametrize("text, numbers", [
    ("12", [12]), ("12A", [12]), ("12 a", [12]), ("12-16", [12, 16]), ("12a \u2013 16b", [12, 16]), ("12;14", [12, 14]), ("14, 12, 12a", [12, 14]),
    ("1/3", [1, 3]), ("Flat 3", []), ("Oak House", []), ("", []), ("0", []), ("32767", []), ("32766", [32766]), ("12;Oak House", [12])])
def test_parse_number(text, numbers):
    assert parse_number(text) == numbers


def test_an_object_with_two_numbers_is_two_addresses():
    assert numbered("w1", "High Street", "2-6", (1.0, 2.0)) == [Address("High Street", n, 1.0, 2.0, "2-6", "w1") for n in (2, 6)]


def test_interpolation_follows_the_line_in_both_directions():
    plane, line = Plane(0), [(0.0, 0.0), (0.003, 0.0), (0.003, 0.001)]
    at = lambda *a: [(x.number, round(x.lon, 6), round(x.lat, 6)) for x in interpolated("w1", *a, line, plane)]
    assert at("odd", house(1, 0, 0), house(9, 0, 0)) == [(3, 0.001, 0), (5, 0.002, 0), (7, 0.003, 0)]
    assert at("all", house(5, 0, 0), house(1, 0, 0)) == [(2, 0.003, 0), (3, 0.002, 0), (4, 0.001, 0)]
    assert at("alphabetic", house(1, 0, 0), house(9, 0, 0)) == [] and at("odd", house(3, 0, 0), house(3, 0, 0)) == []


def test_spelling():
    assert spelling("St. Mary\u2019s Way") == spelling("st marys way") and spelling("Caf\u00e9 Row") == "caferow"


def test_nearest_on():
    line = [(0, 0), (0, 0), (100, 0), (100, 100)]
    assert nearest_on((50, 5), line) == (5, .25, True) and nearest_on((50, -5), line) == (5, .25, False)
    assert nearest_on((90, 50), line) == (10, .75, True) and nearest_on((-3, 4), line)[:2] == (5, 0)


@pytest.mark.parametrize("line, expected", [
    ([(0, 0), (100, 0)], Numbers(1, 2, 9, 8, ONE_PARITY)), ([(100, 0), (0, 0)], Numbers(8, 9, 2, 1, ONE_PARITY))])
def test_side_and_direction(line, expected):
    houses = [house(1, 10, 20), house(5, 50, 20), house(9, 90, 20), house(2, 10, -20), house(8, 90, -20)]
    located, notes = locate(houses, [("High Street", line)], SAME)
    assert number_ranges(located) == {0: expected} and notes == {"used": 5}
    assert expected.turned().turned() == expected


def test_the_same_street_the_other_way_round_has_the_turned_numbers():
    houses = [house(1, 10, 20), house(9, 90, 20), house(4, 50, -20)]
    a, b = (number_ranges(locate(houses, [("High Street", line)], SAME)[0])[0] for line in ([(0, 0), (100, 0)], [(100, 0), (0, 0)]))
    assert a.turned() == b == Numbers(4, 9, 4, 1, ONE_PARITY)


def test_schemes():
    line = [("High Street", [(0, 0), (100, 0)])]
    mixed = number_ranges(locate([house(1, 10, 9), house(2, 50, 9), house(3, 90, 9)], line, SAME)[0])[0]
    assert mixed == Numbers(1, NONE, 3, NONE, MIXED)
    assert number_ranges([]) == {} and Numbers() == (NONE, NONE, NONE, NONE, NO_NUMBERS)


def test_an_address_goes_to_the_nearest_line_of_its_own_street():
    lines = [("High Street", [(0, 0), (100, 0)]), ("Other Road", [(0, 30), (200, 30)]), ("high street", [(100, 0), (200, 0)]), (None, [(0, 25), (200, 25)])]
    located, notes = locate([house(1, 150, 20), house(3, 50, 121), house(5, 50, 20, "Nowhere"), house(7, 350, 0)], lines, SAME)
    assert [(f.address.number, f.line, f.along, f.left, f.distance) for f in located] == [(1, 2, .5, True, 20)]
    assert notes == {"used": 1, "too far from its street": 2, "street not on the map": 1}


def test_a_stray_number_is_left_out():
    row = [house(n, 10 * n, 10) for n in (1, 3, 5, 7, 9)]
    located, notes = locate(row + [house(901, 45, 10)], [("High Street", [(0, 0), (100, 0)])], SAME)
    assert [f.address.number for f in located] == [1, 3, 5, 7, 9] and notes == {"used": 5, "number far from its neighbours": 1}


@pytest.mark.parametrize("number, stays", [(25, True), (45, False)])       # 5 plus 3 times 4 plus 20 is 37
def test_how_far_a_number_may_be_from_its_neighbours(number, stays):
    row = [house(n, 10 * n, 10) for n in (1, 3, 5, 7, 9)]
    located, _ = locate(row + [house(number, 45, 10)], [("High Street", [(0, 0), (100, 0)])], SAME)
    assert (number in {f.address.number for f in located}) == stays


def test_roads_that_take_no_address():
    road = lambda **k: Road(1, 1, 2, ((0.0, 0.0), (0.001, 0.0)), **{"highway": "residential", "name": "High Street", **k})
    names = [n for n, _ in road_lines([road(), road(roundabout=True), road(highway="service", name=None)], Plane(0))]
    assert names == ["High Street", None, None]
