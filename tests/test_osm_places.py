"""Filing roads under towns and districts, on made-up places (no disc, no OSM data)."""
import math
import random
from collections import Counter
from types import SimpleNamespace

import pytest

from carin.osm.graph import Filed, Plane, Road
from carin.osm.places import (Boundary, CityAddress, Gazetteer, PlacePoint, centres, file_roads, find_places, halfway, join_rings,
                              postcode_district, signed_area, with_places, ADDRESS_REACH, NEAREST, Outline, _Boundaries, _Nearest)

PLANE = Plane(51.0)


def inside(p, rings):
    """In an odd number of the rings, by looking at every side."""
    return sum((y0 > p[1]) != (y1 > p[1]) and p[0] < (x1 - x0) * (p[1] - y0) / (y1 - y0) + x0
               for ring in rings for (x0, y0), (x1, y1) in zip(ring, [*ring[1:], ring[0]])) % 2 == 1


def gazetteer(places=(), addresses=(), boundaries=()):
    return Gazetteer([PlacePoint(f"n{i}", kind, name, (lon, 51.0)) for i, (kind, name, lon) in enumerate(places)],
                     boundaries, [CityAddress((lon, 51.0), city, code, street) for city, code, street, lon in addresses], PLANE)


def road(name, *lons, ids=(1, 2)):
    return Road(1, *ids, tuple((lon, 51.0) for lon in lons), "residential", name)


def box(x0, x1):
    return ((x0, 50.9), (x1, 50.9), (x1, 51.1), (x0, 51.1)),


def test_the_town_comes_from_addresses_and_the_district_from_the_nearest_node():
    g = gazetteer([("suburb", "Wood", 0.0), ("town", "Far", 0.1)],
                  [("Orp", "BR5 1AA", "A Road", 0.001), ("Orp", "BR5 1AB", "A Road", 0.001), ("Wrong", "BR5 1AC", "A Road", 0.0011)])
    assert file_roads([road("A Road", 0.0, 0.002)], g) == [Filed("Orp", "Wood", "")]


def test_addresses_of_the_street_itself_count_before_nearer_ones():
    g = gazetteer([], [("West", "", "Other Road", 0.001)] * 3 + [("East", "", "A Road", 0.0015)])
    assert [f.town for f in file_roads([road("A Road", 0.0, 0.002), road("Third Road", 0.0, 0.002, ids=(3, 4))], g)] == ["East", "West"]


def test_a_city_that_no_postcode_backs_is_no_post_town():
    g = gazetteer([], [("Middle Park", "", "", 0.001), ("London", "SE9 5AA", "", 0.003), ("London", "SE9 5AB", "", 0.003)])
    assert file_roads([road(None, 0.0, 0.002)], g) == [Filed("London", "", "")]


def test_not_even_when_most_addresses_nearby_name_it():
    g = gazetteer([], [("Middle Park", "", "", 0.001)] * 4 + [("London", "SE9 5AA", "", 0.003)])
    assert file_roads([road(None, 0.0, 0.002)], g) == [Filed("London", "", "")]


def test_a_street_through_two_towns_is_in_both():
    g = gazetteer([("town", "West", 0.0), ("town", "East", 0.02)])
    ends = [road("C", 0.0, 0.0099, ids=(1, 2)), road("C", 0.0099, 0.0145, ids=(2, 3))]              # 320 m of it in the second one
    assert [f.town for f in file_roads(ends, g)] == ["West", "East"]


def test_a_post_town_is_no_district_of_another():
    g = gazetteer([("town", "West", 0.0), ("town", "East", 0.02)], [("West", "BR5 1AA", "", 0.0), ("West", "BR5 1AA", "", 0.018),
                                                                   ("East", "DA1 1AA", "", 0.03)])
    assert file_roads([road("A", 0.017, 0.019), road("B", 0.029, 0.031, ids=(3, 4))], g) == [Filed("West", "", ""), Filed("East", "", "")]


def test_without_addresses_the_nearest_town_counts():
    g = gazetteer([("town", "Far", 0.1), ("suburb", "Wood", 0.0)], [("Beyond", "", "", 0.05)])           # 3.5 km away
    assert file_roads([road("B Road", 0.0, 0.002)], g) == [Filed("Far", "Wood", "")]
    assert file_roads([road("B Road", 0.0, 0.002)], gazetteer([("suburb", "Wood", 0.0)])) == [Filed("Wood", "", "")]


def test_without_places_a_road_far_from_addresses_goes_with_the_nearest_road():
    g = gazetteer([], [("West", "", "", 0.0), ("East", "", "", 0.1)])
    roads = [road("A", 0.0, 0.002), road("B", 0.03, 0.04, ids=(3, 4)), road("C", 0.1, 0.102, ids=(5, 6))]
    assert [f.town for f in file_roads(roads, g)] == ["West", "West", "East"]


def test_no_place_at_all():
    assert file_roads([road("B Road", 0.0, 0.002)], gazetteer()) == [None]
    assert file_roads([road("B Road", 0.0, 0.002)], gazetteer([], [("Beyond", "", "", 0.05)])) == [None]


def test_the_short_end_of_a_street_goes_with_the_rest():
    g = gazetteer([("town", "West", 0.0), ("town", "East", 0.02)])
    ends = [road("C", 0.0, 0.0099, ids=(1, 2)), road("C", 0.0099, 0.0106, ids=(2, 3))]
    assert [f.town for f in file_roads(ends, g)] == ["West", "West"]
    apart = [ends[0], road("C", 0.0099, 0.0106, ids=(4, 5))]                   # another street of that name
    assert [f.town for f in file_roads(apart, g)] == ["West", "East"]


def test_a_district_with_little_of_its_length_in_a_town_is_dropped_there():
    addresses = [("Orp", "BR5 1AA", "Long Road", 0.01), ("Sid", "DA1 1AA", "Side Road", 0.0201)]
    roads = [road("Long Road", 0.0, 0.02), road("Side Road", 0.02, 0.0225, ids=(2, 3))]
    assert file_roads(roads, gazetteer([("suburb", "Wood", 0.01)], addresses)) == [Filed("Orp", "Wood", ""), Filed("Sid", "", "")]


def test_an_area_beats_a_nearer_node_and_the_smaller_area_the_larger():
    places = [("town", "Town", 0.05), ("suburb", "Near", 0.0)]
    areas = [Boundary("suburb", "Large", box(-1, 1)), Boundary("suburb", "Small", box(-0.01, 0.01))]
    assert file_roads([road("A", 0.0, 0.002)], gazetteer(places, (), areas)) == [Filed("Town", "Small", "")]


def test_the_region_is_the_county_before_the_region():
    places, r = [("town", "Town", 0.0)], [road("A", 0.0, 0.002)]
    outer, county = Boundary("5", "South", box(-1, 1)), Boundary("6", "Kent", box(-1, 0.5))
    assert file_roads(r, gazetteer(places, (), [outer, county])) == [Filed("Town", "", "Kent")]
    assert file_roads(r, gazetteer(places, (), [outer, Boundary("6", "Else", box(2, 3))])) == [Filed("Town", "", "South")]


def test_postcode_districts():
    assert [postcode_district(c) for c in ("BR7 5AB", "br7", "E1W 3AB", "SE95AA", "75001", "")] == ["BR7", "BR7", "E1W", "SE9", "75001", ""]


def test_centres_have_all_places_of_a_name_nodes_before_areas_and_the_largest_first():
    p = [PlacePoint("w1", "town", "Hill", (1, 1)), PlacePoint("n1", "suburb", "Hill", (2, 2)), PlacePoint("n2", "village", "Hill", (3, 3)),
         PlacePoint("n3", "locality", "Moor", (4, 4))]
    assert centres(p) == {"Hill": ((3, 3), (2, 2), (1, 1))}


def test_rings():
    assert join_rings([[1, 2, 3], [4, 3], [4, 1], [7, 8], [5, 6, 9, 5]]) == ([[5, 6, 9], [1, 2, 3, 4]], 1)
    big, hole = [(0, 0), (9, 0), (9, 9), (0, 9)], [(3, 3), (3, 6), (6, 6), (6, 3)]
    assert (signed_area(big), signed_area(hole)) == (81, -9)
    assert inside((1, 1), [big, hole]) and not inside((4, 4), [big, hole]) and not inside((10, 4), [big])


def test_the_quick_ways_find_what_looking_at_everything_finds():
    """On coarse points, so that many lie on corners and edges, at the same distance, or on the border of a square of an index."""
    r = random.Random(7)
    at = lambda grid, n: (r.randrange(-n, n + 1) * grid, r.randrange(-n, n + 1) * grid)
    for _ in range(400):
        rings = [[at(0.01, 6) for _ in range(r.choice((3, 5, 30)))] for _ in range(r.randrange(1, 4))]
        outline, points = Outline(rings), [at(0.005, 13) for _ in range(20)] + [(math.nextafter(x, 9 * (-1) ** i), y) for i, (x, y) in enumerate(rings[0])]
        assert [outline.holds(p) for p in points] == [inside(p, rings) for p in points]
    for _ in range(100):
        boundaries = [Boundary("town", str(i), [[at(0.01, 6) for _ in range(5)]]) for i in range(6)]
        index, points = _Boundaries(boundaries), [at(0.005, 13) for _ in range(30)]
        assert [index.name_at(p) for p in points] == [next((b.name for b in boundaries if inside(p, b.rings)), None) for p in points]
    for _ in range(300):
        names = [(at(_Nearest.SIDE / r.choice((1, 2, 3)), r.choice((3, 40))), r.choice("abcdef")) for _ in range(r.choice((1, 2, 5, 30)))]
        index, points = _Nearest(names), [at(_Nearest.SIDE / 2, 30) for _ in range(20)]
        assert [index.name(p) for p in points] == [min((math.dist(p, q), name) for q, name in names)[1] for p in points]
    with_towns = 0
    for _ in range(200):
        addresses = [CityAddress((r.uniform(0, 0.012), 51 + r.uniform(0, 0.008)), r.choice(("Ash", "Elm", "Oak")), "", "") for _ in range(r.choice((3, 20, 60)))]
        g = Gazetteer([], [], addresses, PLANE)
        p = r.uniform(0.004, 0.008), 51 + r.uniform(0.003, 0.005)
        near = sorted((math.dist(PLANE(p), PLANE(a.position)), a.city) for a in addresses)
        if len(near) >= NEAREST and near[NEAREST - 1][0] < 130 < ADDRESS_REACH:              # then the first ring of cells has them all
            assert g.post_town(p) == Counter(city for _, city in near[:NEAREST]).most_common(1)[0][0]
            with_towns += 1
    assert with_towns > 20


def test_lines_that_could_make_rings_in_two_ways():
    """The first line that fits goes on, and the answer does not hang on how they are looked for."""
    assert join_rings([[1, 2], [2, 3], [2, 4], [3, 1], [4, 1]]) == ([[1, 2, 3]], 2)


def test_halfway():
    assert halfway([(0.0, 51.0), (0.0, 51.0), (0.001, 51.0), (0.004, 51.0)], PLANE) == pytest.approx((0.002, 51.0))


def test_places_can_be_found_without_the_points_of_the_roads_and_set_elsewhere():
    g = gazetteer([("town", "West", 0.0), ("town", "East", 0.02), ("suburb", "Wood", 0.012)], (), [Boundary("6", "Kent", box(-1, 1))])
    roads = [road("C", 0.0, 0.0099), road("C", 0.0099, 0.0145, ids=(2, 3)), road(None, 0.019, 0.022, ids=(4, 5))]
    filed = file_roads(roads, g)
    assert filed == [Filed("West", "", "Kent"), Filed("East", "Wood", "Kent"), Filed("East", "", "Kent")]
    lean = [SimpleNamespace(name=r.name, start=r.start, end=r.end) for r in roads]
    middles, metres = [halfway(r.points, PLANE) for r in roads], [PLANE.length(r.points) for r in roads]
    assert find_places(lean, middles, metres, g) == filed and find_places(lean, middles, metres, gazetteer()) == [None] * 3
    once = with_places(roads, {2: filed[2], 0: filed[0]})
    assert [r.filed for r in once] == [filed[0], None, filed[2]] and [r.filed for r in with_places(once, {1: filed[1]})] == [None, filed[1], None]
