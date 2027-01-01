"""The ground of the map, on made-up areas and roads (no disc, no OSM data). One step of x or y in the tests is a vertex step
of 0x16, 64 CARIN units: 0.8 m x 1.3 m."""
import hashlib
import math
import random
import struct
from dataclasses import replace

import pytest

pytest.importorskip("shapely")

from shapely.geometry import LineString, Polygon  # noqa: E402

from carin.osm.extract import Area as OsmArea, Ground, MapLine, read_extract  # noqa: E402
from carin.osm.graph import BETWEEN, ON, Road, RoadGraph  # noqa: E402
from carin.osm.ground import LAYERS, GroundRules, category_of, draw_ground, ground_layers, map_text  # noqa: E402
from carin.osm.names import place_size, road_numbers  # noqa: E402
from carin.osm.places import PlacePoint  # noqa: E402
from carin.osm.streets import grid_for  # noqa: E402
from carin.parser.iso import to_carin, to_wgs84  # noqa: E402
from carin.serializer.database import AREA_LAYERS  # noqa: E402
from carin.serializer.scale_layer import (BUILT_UP, GREEN, MAIN_ROAD, MOTORWAY, RAILWAY, RIVER, ROAD, SITE, WATER,  # noqa: E402
                                          BlockTooLarge)
from evidence.checks.invented_map import MAPS, elements as invented
from tests.osm_fixture import GRID, lonlat

ROOT = (GRID.x0, GRID.y0, GRID.side)
SIDE = GRID.side // 64
STEP_M2 = 111_320 ** 2 * math.cos(math.radians(lonlat((0, SIDE // 2))[1])) \
    * (lonlat((1, 0))[0] - lonlat((0, 0))[0]) * (lonlat((0, 1))[1] - lonlat((0, 0))[1])
FAR = Road(1, 1, 2, (lonlat((10, 10)), lonlat((20, 10))), "residential")                      # not on any scale layer
OLD = GroundRules(old=True)
PARK, WOOD, HOUSES = {"leisure": "park"}, {"natural": "wood"}, {"landuse": "residential"}


def area(osm, points, tags, name=None, holes=()):
    size = STEP_M2 * (Polygon(points).area - sum(Polygon(h).area for h in holes))
    ring = lambda r: tuple(map(lonlat, r))
    return OsmArea(osm, "", name, ring(points), tuple(map(ring, holes)), size, tags)


def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def road(way, points, highway="primary", ref=None, **more):
    return Road(way, 10 * way, 10 * way + 1, tuple(map(lonlat, points)), highway, ref=ref, **more)


def layers(areas=(), lines=(), roads=(FAR,), places=(), **more):
    return ground_layers(Ground(tuple(areas), tuple(lines)), places, RoadGraph(tuple(roads)), ROOT, 223, **more)


def read(block):
    """[(category, label, size or metres, label point or None, form or None, vertices)], areas first."""
    u16, u32 = (lambda at: struct.unpack_from(">H", block, at)[0]), (lambda at: struct.unpack_from(">I", block, at)[0])
    sections = [struct.unpack_from(">HH", block, 8 + 4 * i) for i in range(6)]
    text = lambda at: block[at:block.index(b"\0", at)].decode("latin-1") if at else None
    out = []
    for i in range(sections[0][1]):
        code, line, first = struct.unpack_from(">BBH", block, 52 + 4 * i)
        end, record = u16(52 + 4 * i + 6), 16 if line else 20
        count = sections[2 if line else 1]
        for at in range(first, min(end, count[0] + record * count[1]), record):
            points = [struct.unpack_from(">HH", block, v) for v in range(u16(at + 2), u16(at + record + 2), 4)]
            out.append((code, text(u16(at)), u32(at + 4), None if line else struct.unpack_from(">ii", block, at + 8),
                        u16(at + 10) if line else None, points))
    return out


def only(tiles, block_type=0x16):
    """The records of a layer that has one tile."""
    (box, block), = tiles[AREA_LAYERS[block_type]]
    assert box == (ROOT[0], ROOT[1], ROOT[0] + ROOT[2], ROOT[1] + ROOT[2])
    return read(block)


# ------------------------------------------------------------------ names
@pytest.mark.parametrize("ref, numbers", [
    ("A20", ("a20",)), ("A1(M)", ("a1 m",)), ("A20;A2", ("a20", "a2")), ("B 263", ("b263",)), ("a 1; A1", ("a1",)),
    ("NCN 21", ()), ("E15;M25", ("m25",)), ("A1;A2;A3", ("a1", "a2")), ("A12345", ()), ("", ()), (None, ())])
def test_road_numbers(ref, numbers):
    assert road_numbers(ref) == numbers


def test_place_sizes_keep_the_kinds_in_order():
    size = lambda kind, people=0: place_size(PlacePoint("n1", kind, "X", (0, 0), people))
    kinds = ["hamlet", "quarter", "village", "suburb", "town", "city"]
    assert all(size(a, 10 ** 8) < size(b) for a, b in zip(kinds, kinds[1:]))
    assert size("town", 30_000) > size("town", 20_000)
    assert size("locality") is None


def test_map_text():
    assert map_text("  St  Paul\u2019s Cray ") == "st paul's cray"
    assert map_text("Where?") == "where?"
    assert map_text("\u041f\u0430\u0440\u043a") is None and map_text(" ") is None and map_text(None) is None


def test_a_name_that_is_too_long_ends_after_a_word():
    """The software restarts when it draws one of 76 letters."""
    assert map_text("Cuckoo Wood & the Long Dingle Local Nature Reserve/ SSSI/ Old Country Geosite") == "cuckoo wood & the long dingle local nature reserve/ sssi/ old"
    for name in ("a" * 64, "a" * 32 + " " + "b" * 31):
        assert map_text(name) == name and map_text(name + " c") == name
    assert map_text(name + "b") == "a" * 32 and map_text("a" * 65) == "a" * 64


def test_categories():
    assert category_of({"leisure": "park", "natural": "wood"}) == category_of({"natural": "wood"}) == GREEN
    assert category_of({"landuse": "basin"}) == WATER and category_of({"landuse": "basin", "basin": "detention"}) is None
    assert category_of({"landuse": "grass"}) is None


# ------------------------------------------------------------------ areas
def test_an_area_with_a_hole_becomes_rings_that_add_up():
    outer, hole = rect(1000, 1000, 3000, 3000), rect(1500, 1500, 2000, 2500)
    records = only(layers([area("w1", outer, PARK, "Ring Park", [hole])]))
    assert len(records) == 2
    assert {r[:4] for r in records} == {(GREEN, "ring park", records[0][2], records[0][3])}      # one name, size and label point
    rings = [Polygon(r[5]) for r in records]
    assert all(r.is_valid for r in rings) and sum(r.area for r in rings) == 2000 * 2000 - 500 * 1000
    assert not any(r.intersects(Polygon(hole).buffer(-1)) for r in rings)
    assert records[0][2] == pytest.approx(STEP_M2 * 3_500_000, rel=1e-3)


def test_a_hole_too_small_for_the_scale_is_filled():
    lake = area("w1", rect(0, 0, 4000, 4000), {"natural": "water"}, holes=[rect(1000, 1000, 1100, 1100)])     # 0.01 of 17 km2
    out = layers([lake])
    assert len(only(out)) == 2 and len(only(out, 0x15)) == 1
    size = lambda records: records[0][2] / STEP_M2
    assert size(only(out)) == pytest.approx(16e6 - 1e4, rel=1e-4) and size(only(out, 0x15)) == pytest.approx(16e6, rel=1e-4)    # as drawn


def test_a_park_too_small_for_a_far_layer_is_covered_by_the_town_beside_it():
    """A town with a bay in it, 1.1 km wide and 2.6 km deep, full of woods; a wood behind it; and one alone in the fields."""
    m2 = lambda x0, y0, x1, y1: STEP_M2 * (x1 - x0) * (y1 - y0)
    town = [(0, 0), (6000, 0), (6000, 5000), (3700, 5000), (3700, 3000), (3000, 3000), (3000, 5000), (0, 5000)]
    first, behind, alone, large = rect(3050, 3050, 3650, 4200), rect(3080, 4230, 3620, 4900), rect(5000, 7000, 6000, 8000), rect(6050, 100, 8100, 3000)
    assert m2(3050, 3050, 3650, 4200) < 1.66e6 < m2(6050, 100, 8100, 3000)
    areas = [area("w1", town, HOUSES), *(area(f"w{i}", r, WOOD, name) for i, (r, name) in enumerate(((first, "First"), (behind, None), (alone, "Alone"), (large, "Large")), 2))]
    records = only(layers(areas), 0x15)
    drawn = Polygon(next(r[5] for r in records if r[0] == BUILT_UP)).buffer(0)
    to_steps = lambda r: Polygon([(x / 2, y / 2) for x, y in r])
    covered = lambda r: drawn.intersection(to_steps(r)).area / to_steps(r).area
    assert [r[1] for r in records if r[0] == GREEN] == ["large"]
    assert covered(first) > 0.99 and covered(behind) > 0.9 and covered(alone) == 0
    assert "first" in {r[1] for r in only(layers(areas)) if r[0] == GREEN}                             # at 1 km the wood is there itself


def test_a_far_layer_has_no_bare_field_inside_the_town():
    """A field with houses all around: no hole at 2 km, as on the discs; at 1 km it is the ground it is."""
    field = rect(2000, 2000, 3000, 3000)
    assert 0.23e6 < STEP_M2 * 1000 * 1000 < 1.66e6
    around = [area(f"w{i}", r, HOUSES) for i, r in enumerate((rect(0, 0, 5000, 2000), rect(0, 3000, 5000, 5000), rect(0, 2000, 2000, 3000), rect(3000, 2000, 5000, 3000)), 1)]
    out = layers(around)
    town = lambda layer, steps: any(Polygon(r[5]).buffer(0).contains(Polygon([(x / steps, y / steps) for x, y in field]).centroid) for r in only(out, layer) if r[0] == BUILT_UP)
    assert town(0x15, 2) and not town(0x16, 1)


def test_the_outer_rings_of_one_multipolygon_are_one_area():
    parts = [area("r7", rect(x, 1000, x + 500, 1500), WOOD, "Two Woods") for x in (1000, 3000)]
    records = only(layers(parts))
    assert len(records) == 2 and len({r[:4] for r in records}) == 1
    assert records[0][2] == pytest.approx(STEP_M2 * 500_000, rel=1e-3)


def test_a_concave_area_at_a_tile_edge_gives_separate_rings():
    middle = SIDE // 2                      # a comb whose back lies south of the edge and whose teeth lie north of it
    comb = [(1000, middle - 500), (3000, middle - 500), (3000, middle + 500), (2500, middle + 500), (2500, middle - 200),
            (1500, middle - 200), (1500, middle + 500), (1000, middle + 500)]
    other = area("w2", rect(6000, 0, 6500, 500), PARK)                                          # makes it too much for one tile
    tiles = layers([area("w1", comb, PARK, "Comb"), other], limit=170)[AREA_LAYERS[0x16]]
    found = {box[1]: read(block) for box, block in tiles if box[0] == ROOT[0] and read(block)}
    south, north = (found[y] for y in sorted(found))
    assert (len(south), len(north)) == (1, 2)
    assert {r[:4] for r in south + north} == {south[0][:4]}
    assert sum(Polygon(r[5]).area for r in south + north) == Polygon(comb).area
    assert sorted(min(x for x, _ in r[5]) for r in north) == [1000, 2500]                       # no bridge along the edge


def test_a_label_point_outside_the_map_moves_inside():
    west = area("w1", rect(-6000, 1000, 500, 2000), PARK, "West Park")
    inside = area("w2", rect(1000, 1000, 2000, 2000), PARK, "Park")
    at = {r[1]: ((r[3][0] - ROOT[0]) / 64, (r[3][1] - ROOT[1]) / 64) for r in only(layers([west, inside]))}
    assert at["west park"] == pytest.approx((250, 1500), abs=1) and at["park"] == pytest.approx((1500, 1500), abs=1)


def test_built_up_area_closes_over_roads_but_not_over_parks():
    houses = [area(f"w{i}", rect(x, 1000, x + 900, 2000), HOUSES, "Estate") for i, x in enumerate((1000, 1920, 4000))]
    records = only(layers(houses))
    assert [(r[0], r[1]) for r in records] == [(BUILT_UP, None)] * 2
    assert sorted(max(x for x, _ in r[5]) - min(x for x, _ in r[5]) for r in records) == pytest.approx([900, 1820], abs=2)


def test_an_industrial_estate_alone_is_not_a_built_up_area_as_well():
    """Of two areas of one size the software drew the built-up one on top, so an estate had the colour of a town."""
    works = area("w1", rect(0, 0, 900, 900), {"landuse": "industrial"})
    assert [r[0] for r in only(layers([works]))] == [SITE] and sorted(r[0] for r in only(layers([works], rules=OLD))) == [BUILT_UP, SITE]
    records = only(layers([works, area("w2", rect(900, 0, 1800, 900), HOUSES)]))
    assert [r[0] for r in records] == [BUILT_UP, SITE] and records[0][2] > 1.9 * records[1][2]    # in a town the software draws it later
    small = area("w3", rect(0, 0, 80, 80), {"landuse": "industrial"})                            # too small for a ground of its own
    assert [r[0] for r in only(layers([small]))] == [BUILT_UP]


def test_a_named_place_of_grass_is_green():
    grass = area("w1", rect(0, 0, 200, 200), {"landuse": "grass", "name": "Nut Green"}, "Nut Green")
    assert [(r[0], r[1]) for r in only(layers([grass]))] == [(GREEN, "nut green")] and only(layers([grass], rules=OLD)) == []


def test_ponds_from_the_smallest_size_on():
    ponds = [area(f"w{i}", rect(1000 * i, 0, 1000 * i + side, side), {"natural": "water"}) for i, side in enumerate((15, 18, 25))]
    assert [round(p.size) for p in ponds] == [233, 335, 647]
    count = lambda **rules: len(only(layers(ponds, rules=GroundRules(**rules))))
    assert (count(), count(pond=600), count(pond=0)) == (2, 1, 3)
    river = [area(f"w{i}", rect(100 * i, 0, 100 * i + 100, 30), {"natural": "water"}) for i in range(5)]
    assert len(only(layers(river))) == 1


def test_a_river_in_pieces_is_measured_as_a_whole_on_the_far_layers():
    """Ten pieces of 0.13 km2 that touch, with a name and without, are a river of 1.3 km2; the same lakes apart are ten small ones."""
    pieces = lambda apart, name=None: [area(f"w{i}", rect((400 + apart) * i, 0, (400 + apart) * i + 400, 250), {"natural": "water"}, name) for i in range(10)]
    assert all(100_000 < p.size < 170_000 for p in pieces(0))
    waters = lambda areas, layer: [(r[1], round(r[2] / STEP_M2 / 1000)) for r in only(layers(areas), layer) if r[0] == WATER]
    assert waters(pieces(0), 0x15) == [(None, 1000)] and waters(pieces(0, "Great River"), 0x15) == [("great river", 1000)]
    assert waters(pieces(50), 0x15) == [] and len(waters(pieces(50), 0x16)) == 10
    assert waters(pieces(0, "Great River"), 0x16) == [("great river", 1000)]                     # its name stands there once
    dock = area("w20", rect(4000, 0, 4300, 250), {"natural": "water"}, "Dock")
    assert sorted(waters([*pieces(0, "Great River"), dock], 0x16)) == [("dock", 75), ("great river", 1000)]
    assert waters([*pieces(0, "Great River"), dock], 0x15) == [("great river", 1075)]


@pytest.mark.parametrize("side, drawn", [(260, False), (440, True)])
def test_the_smallest_water_at_2_km(side, drawn):
    lake = area("w1", rect(0, 0, side, side), {"natural": "water"})
    assert (lake.size >= 170_000) == drawn and lake.size > 60_000
    assert bool(only(layers([lake]), 0x15)) == drawn and only(layers([lake]))


def test_estates_side_by_side_are_measured_together():
    """Two of 7,900 m2, with names: one ground when a road of 8 m is between them, in the colour of the town when 40 m are."""
    def found(apart):
        pair = [area(f"w{i}", rect(x, 0, x + 85, 90), {"landuse": "industrial", "name": name}, name) for i, (x, name) in enumerate(((0, "Moor Works"), (85 + apart, "Gate Works")))]
        assert all(7_500 < p.size < 8_500 for p in pair)
        drawn = draw_ground(Ground(tuple(pair)), (), RoadGraph((FAR,)), ROOT, 223)
        return [r[0] for r in only(drawn.layers)].count(SITE), drawn.others_left_out
    assert found(10) == (1, {}) and found(50) == (0, {"grounds under 10000 m2 in built-up land, which has its colour there": 2})


def test_small_grounds_and_waters_that_are_left_out_are_counted():
    areas = (area("w1", rect(0, 0, 40, 40), {"leisure": "sports_centre"}), area("w2", rect(900, 0, 912, 12), {"natural": "water"}))
    assert draw_ground(Ground(areas), (), RoadGraph((FAR,)), ROOT, 223).others_left_out == {"other grounds under 2500 m2": 1, "waters under 300 m2": 1}


def test_the_bank_of_a_lake_stays_on_its_side_of_a_street():
    """A street winds 4 m north of a winding bank: with fewer corners the bank would run straight across its bends."""
    bends = [(x + dx, dy) for x in range(1000, 2000, 50) for dx, dy in ((0, 0), (12, -7), (25, 0))]
    lake = area("w1", [(x, 500 + y) for x, y in bends] + [(1975, 200), (1000, 200)], {"natural": "water"})
    street = [(x, 503 + y) for x, y in bends]
    drawn = lambda roads: Polygon(only(layers([lake], roads=roads))[0][5])
    wet = lambda roads: LineString(street).intersection(drawn(roads)).length
    beside = [road(9, street, "residential")]
    assert wet([FAR]) > 200 and wet(beside) < 3
    short = street[:9]
    in_lake = lambda roads: LineString(short).intersection(drawn(roads)).length
    assert in_lake([FAR]) > 10 and in_lake([road(9, short, "residential")]) < 3
    bridge = [road(9, [(1512, 900), (1512, 100)], "residential")]                                # a street over the lake changes nothing
    assert drawn(bridge).equals(drawn([FAR])) and len(drawn(bridge).exterior.coords) < 10 < 40 < len(drawn(beside).exterior.coords)


def test_a_park_that_is_large_beside_its_town_is_not_covered():
    """At 2 km, where neither park is drawn: one of a thirteenth of the town's size stays bare ground, one of a hundredth is covered."""
    town = area("w1", rect(0, 0, 2000, 2000), HOUSES)
    for wide, high, covered in ((200, 1500, False), (190, 190, True)):
        size = (2000, 100, 2000 + wide, 100 + high)
        records = only(layers([town, area("w2", rect(*size), PARK)]), 0x15)
        drawn = Polygon(next(r[5] for r in records if r[0] == BUILT_UP)).buffer(0)
        assert [r[0] for r in records] == [BUILT_UP] and drawn.contains(Polygon([(x / 2, y / 2) for x, y in rect(*size)]).centroid) == covered


def test_the_town_goes_on_under_a_park():
    houses = area("w1", rect(0, 0, 3000, 3000), HOUSES, holes=[rect(1000, 1000, 1400, 1400)])
    park = area("w2", rect(1000, 1000, 1390, 1400), PARK)
    town = next(r for r in only(layers([houses, park])) if r[0] == BUILT_UP)
    assert Polygon(town[5]).area == 9_000_000 and len([r for r in only(layers([houses])) if r[0] == BUILT_UP]) == 2


def test_the_outline_moves_by_the_tolerance():
    ragged = [(0, 0), *((40 * i, 6 * (i % 2)) for i in range(1, 50)), (2000, 0), (2000, 1500), (0, 1500)]        # teeth of 8 m
    corners = lambda tags=WOOD, **rules: len(only(layers([area("w1", ragged, tags)], rules=GroundRules(**rules)))[0][5])
    assert corners() < 8 < 45 < corners(area_tolerance=0)
    assert corners(outline_tolerance=1) > 45 and corners({"natural": "water"}, outline_tolerance=1) < 8


def test_a_river_stays_on_its_side_of_a_street():
    bank = [(x, 100 + 2.5 * (x // 100 % 2)) for x in range(0, 9001, 100)]                                 # a zigzag of 3 m
    river = MapLine("river", "Long River", False, tuple(map(lonlat, bank)))
    beside = [road(9, [(1500, 101.8), (1500, 60)], "residential")]                                       # ends short of the water
    line = lambda roads: LineString(next(r[5] for r in only(layers(lines=[river], roads=roads)) if r[0] == RIVER))
    street = LineString([(1500, 101.8), (1500, 60)])
    assert len(line([FAR]).coords) == 2 and line([FAR]).intersects(street) and not line(beside).intersects(street)


def test_only_larger_areas_have_a_name():
    small, large = (area(f"w{i}", rect(1000 * i, 0, 1000 * i + side, side), PARK, "Green") for i, side in ((1, 120), (2, 200)))
    assert small.size < 20_000 < large.size
    assert [r[1] for r in only(layers([small, large]))] == [None, "green"]


# ------------------------------------------------------------------ lines
def test_road_pieces_are_joined_up_to_a_fork():
    chain = [road(1, [(9, 9), (500, 9)], ref="A20"), road(2, [(1000, 300), (500, 9)], ref="A20"),
             road(3, [(1000, 300), (2000, 300)], ref="A20")]
    side = road(4, [(500, 9), (500, 900)], ref="B1")                                # another number: no fork
    records = only(layers(roads=[*chain, side]))
    assert sorted((r[0], r[1], len(r[5])) for r in records) == [(ROAD, "a20", 4), (ROAD, "b1", 2)]
    fork = road(5, [(500, 9), (9, 900)], ref="A20")
    records = only(layers(roads=[*chain, side, fork]))
    assert sorted(r[1] for r in records) == ["a20", "a20", "a20", "b1"]


def test_categories_and_forms_of_roads():
    roads = [road(1, [(0, 0), (900, 0)], "motorway", "M25", oneway=1), road(2, [(0, 100), (900, 100)], "trunk", "A20", oneway=1),
             road(3, [(0, 200), (900, 200)], "tertiary"), road(4, [(0, 300), (900, 300)], "primary", "A208"),
             road(5, [(0, 400), (900, 400)], "primary", "A208", roundabout=True), road(6, [(0, 500), (900, 500)], "residential"),
             road(7, [(0, 600), (900, 600)], "primary", restricted=True), road(8, [(0, 700), (900, 700)], "secondary", "B1"),
             road(9, [(0, 800), (900, 800)], "primary")]
    found = lambda **more: {(r[0], r[1], r[4]) for r in only(layers(roads=roads, **more))}
    assert found() == {(MOTORWAY, "m25", 0), (MAIN_ROAD, "a20", 4), (ROAD, "a208", 12), (ROAD, None, 12)}
    assert found(rules=OLD) == found() | {(ROAD, "b1", 12)}                                       # class 3 is no line any more


@pytest.mark.parametrize("highway, rules, drawn", [("trunk", GroundRules(minor_rings=False), True), ("primary", GroundRules(minor_rings=False), False),
                                                   ("primary", GroundRules(minor_rings=True), True)])
def test_a_roundabout_is_drawn(highway, rules, drawn):
    """The software draws classes 0 and 1 from this layer at close scales too: without the ring its arms ended in the open."""
    ring = [(round(1000 + 60 * math.cos(math.radians(a))), round(1000 + 40 * math.sin(math.radians(a)))) for a in range(0, 361, 20)]
    circle = road(1, ring, highway, "A20", oneway=1, roundabout=True)
    records = only(layers(roads=[circle], rules=rules))
    assert bool(records) == drawn and only(layers(roads=[circle], rules=OLD)) == []
    if drawn:
        assert records[0][0] == (MAIN_ROAD if highway == "trunk" else ROAD) and Polygon(records[0][5]).area > 0.9 * Polygon(ring).area


def test_only_a_motorway_and_a_road_between_two_have_its_form():
    link = lambda way, y, slip: replace(road(way, [(0, y), (900, y)], "motorway_link", oneway=1), slip=slip)
    roads = [road(1, [(0, 0), (900, 0)], "motorway", oneway=1), link(2, 300, BETWEEN), link(3, 600, ON)]
    forms = lambda **more: sorted(r[4] for r in only(layers(roads=roads, **more)) if r[0] == MOTORWAY)
    assert forms() == [0, 0, 12] and forms(rules=OLD) == [0, 0, 0]


def test_tracks_beside_each_other_are_one_line():
    track = lambda y, kind="rail", tunnel=False: MapLine(kind, None, tunnel, (lonlat((0, y)), lonlat((4000, y))))
    records = only(layers(lines=[track(100), track(110), track(1000, "tram"), track(2000, tunnel=True)]))
    assert [r[0] for r in records] == [RAILWAY, RAILWAY]


def test_brooks_are_left_out():
    line = lambda name, y, length: MapLine("river", name, False, (lonlat((0, y)), lonlat((length, y))))
    records = only(layers(lines=[line("Long River", 100, 8000), line("Brook", 900, 1000)]))
    assert [(r[0], r[1]) for r in records] == [(RIVER, "long river")]


# ------------------------------------------------------------------ layers and tiles
def test_what_each_layer_shows():
    big = area("w1", rect(0, 0, 3000, 3000), PARK, "Great Park")                                 # 9.6 km2
    small = area("w2", rect(4000, 0, 4100, 100), PARK)
    middling = [area(f"w{10 + i}", rect(4000 + 1300 * i, 1000, 5250 + 1300 * i, 2200), PARK) for i in range(3)]       # 1.6 km2 each, side by side
    town = area("w3", rect(0, 4000, 3000, 7000), HOUSES)
    roads = [road(1, [(0, 0), (900, 0)], "motorway", "M25", oneway=1), road(2, [(0, 100), (900, 100)], "trunk", "A20"),
             road(3, [(0, 200), (900, 200)], "primary", "A208"), road(4, [(0, 300), (900, 300)], "secondary", "B1"),
             road(5, [(0, 400), (900, 400)], "primary")]
    rail = MapLine("rail", None, False, (lonlat((0, 100)), lonlat((4000, 100))))
    places = [PlacePoint(f"n{i}", kind, kind.title(), lonlat((1000 + i, 1000)))
              for i, kind in enumerate(("city", "town", "suburb", "village", "hamlet", "locality"))]
    out = layers([big, small, *middling, town], [rail], roads, places)
    assert set(out) == set(AREA_LAYERS.values())
    names = {t: {r[1] for r in only(out, t) if len(r[5]) == 1} for t in LAYERS}
    assert names == {0x16: {"city", "town", "suburb", "village", "hamlet"}, 0x15: {"city", "town", "suburb", "village"},
                     0x1C: {"city", "town"}, 0x14: {"city"}, 0x1D: {"city"}, 0x1E: set()}
    areas = {t: [(r[0], r[1]) for r in only(out, t) if r[4] is None and len(r[5]) > 1] for t in LAYERS}
    assert areas == {0x16: [(GREEN, None)] * 4 + [(GREEN, "great park"), (BUILT_UP, None)],      # the smaller first
                     0x15: [(GREEN, "great park"), (BUILT_UP, None)],                            # the three are too small, each by itself
                     0x1C: [(GREEN, None), (BUILT_UP, None)], 0x14: [], 0x1D: [(BUILT_UP, None)], 0x1E: []}
    shown = lambda out: {t: {(r[0], r[1]) for r in only(out, t) if r[4] is not None} for t in LAYERS}
    m25, a20, a208, bare = (MOTORWAY, "m25"), (MAIN_ROAD, "a20"), (ROAD, "a208"), (ROAD, None)
    assert shown(out) == {0x16: {(RAILWAY, None), m25, a20, a208, bare}, 0x15: {m25, a20, a208, bare}, 0x1C: {m25, a20},
                          0x14: {m25}, 0x1D: {m25}, 0x1E: set()}
    assert shown(layers((), [], roads, rules=OLD))[0x15] == {m25, a20, a208, (ROAD, "b1")}       # a road without a number was a gap there


def test_a_place_is_one_vertex_and_lies_in_one_tile():
    middle = (SIDE // 2, SIDE // 2)                                                              # the corner of four tiles
    places = [PlacePoint("n1", "town", "Testham", lonlat(middle), 5000), PlacePoint("n2", "hamlet", "End", lonlat((9, 9)))]
    tiles = layers(places=places, limit=130)[AREA_LAYERS[0x16]]
    assert len(tiles) == 2
    (category, label, size, at, _, points), = [r for _, block in tiles for r in read(block) if r[1] == "testham"]
    assert (category, label, size, points) == (BUILT_UP, "testham", 8_005_000, [(middle[0], 0)])
    assert at == (ROOT[0] + middle[0] * 64, ROOT[1] + middle[1] * 64)


def test_a_tile_over_the_limit_is_halved():
    parks = [area(f"w{i}", rect(400 * (i % 20), 400 * (i // 20), 400 * (i % 20) + 300, 400 * (i // 20) + 300), PARK, f"Park {i}")
             for i in range(400)]
    place = PlacePoint("n1", "town", "Testham", lonlat((SIDE // 2, SIDE // 2)))
    tiles = layers(parks, places=[place])[AREA_LAYERS[0x16]]
    assert len(tiles) > 1 and all(len(block) <= 0x4000 for _, block in tiles)
    assert sum((x1 - x0) * (y1 - y0) for (x0, y0, x1, y1), _ in tiles) == GRID.side ** 2          # no gap
    names = [r[1] for _, block in tiles for r in read(block)]
    assert {f"park {i}" for i in range(400)} < set(names) and names.count("testham") == 1
    assert sum(Polygon(r[5]).area for _, block in tiles for r in read(block) if len(r[5]) > 1) == 400 * 300 * 300


def test_a_tile_that_can_not_be_halved_any_more():
    with pytest.raises(BlockTooLarge):
        layers([area("w1", rect(1000, 1000, 1200, 1200), PARK)], limit=60)


def test_a_map_without_ground_has_empty_tiles():
    assert all(only(layers(), t) == [] for t in LAYERS)


def test_points_are_where_the_extract_has_them():
    (_, _, _, _, _, points), = only(layers([area("w1", rect(1000, 2000, 1500, 2600), PARK)]))
    assert sorted(points) == sorted(rect(1000, 2000, 1500, 2600))
    assert to_wgs84(ROOT[0] + 64 * 1000, ROOT[1] + 64 * 2000) == lonlat((1000, 2000))


# ------------------------------------------------------------------ the rules of the first maps
def digest(tiles):
    h = hashlib.sha256()
    for index in sorted(tiles):
        for box, block in tiles[index]:
            h.update(struct.pack(">i4iI", index, *box, len(block)) + block)
    return h.hexdigest()[:16]


def patchwork(**more):
    """Something of every kind."""
    areas = [area("w1", rect(0, 0, 9000, 3000), HOUSES), area("w2", rect(100, 100, 700, 500), PARK, "Great Park", [rect(300, 200, 330, 230)]),
             area("w3", rect(702, 100, 740, 130), WOOD), area("w4", rect(9100, 100, 9400, 400), {"landuse": "industrial"}),
             area("w5", [(1000, 100), (1400, 103), (1800, 98), (1800, 400), (1000, 400)], {"leisure": "golf_course"}, "Links"),
             area("w6", rect(1100, 150, 1150, 200), WOOD), area("w7", rect(2000, 200, 2020, 230), {"natural": "water"}),
             area("w8", rect(3000, 3100, 3600, 3600), {"landuse": "meadow"}), area("w9", rect(200, 4000, 1200, 6000), WOOD, "Far Wood"),
             area("w10", rect(2500, 100, 2700, 300), {"landuse": "grass", "name": "Green"}, "Green")]
    lines = [MapLine("river", "Long River", False, tuple(lonlat((x, 3500 + x // 100 % 3)) for x in range(0, 9000, 100))),
             MapLine("rail", None, False, (lonlat((0, 900)), lonlat((9000, 1000))))]
    roads = [road(1, [(0, 0), (900, 0)], "motorway", "M25", oneway=1), road(2, [(0, 700), (3000, 700)], "trunk", "A20"),
             road(3, [(3000, 700), (3050, 740), (3100, 700), (3050, 660), (3000, 700)], "trunk", "A20", oneway=1, roundabout=True),
             road(4, [(0, 1300), (900, 1400)], "secondary", "B1"), road(5, [(0, 1500), (900, 1500)], "primary", "A208")]
    return layers(areas, lines, roads, [PlacePoint("n1", "town", "Testham", lonlat((1000, 1000)), 9)], **more)


def test_the_old_rules_give_the_old_bytes():
    """The digests were taken from the code that had no other rules (commit 489aaf8)."""
    assert digest(patchwork(rules=OLD)) == "1271351da4dc1dcc" != digest(patchwork())


@pytest.mark.parametrize("name, old", [("full", "c80a798f33cb31c4"), ("points", "5802b11378402e2b")])
def test_the_made_up_maps_with_the_old_rules(name, old):
    data = read_extract(invented(MAPS[name]), tertiary="all")
    grid = grid_for(data.graph.extent())
    drawn = draw_ground(data.ground, data.places, data.graph, (grid.x0, grid.y0, grid.side), 223, rules=OLD)
    assert digest(drawn.layers) == old and drawn.greens == () and not drawn.left_out


def test_what_was_left_out_is_counted():
    drawn = draw_ground(Ground((area("w1", rect(0, 0, 20, 20), WOOD), area("w2", rect(0, 900, 200, 1100), PARK))), (), RoadGraph((FAR,)), ROOT, 223)
    assert dict(drawn.left_out) == {"too small": 1} and [round(m2) for m2 in drawn.greens] == [round(STEP_M2 * 200 * 200)]


def test_land_grown_in_groups_is_that_grown_at_once():
    """The same bytes, also where GEOS meets a knot and rounds its answer. This hangs on how GEOS works; when it fails with a new version of shapely, build a map with
    `shape.buffer` in the place of `_grown_by_groups` and see what differs."""
    import shapely
    from carin.osm.ground import GAP, _grown_by_groups, _Metres, _was_rounded
    r, metres, rounded, several = random.Random(1), _Metres(51.4), 0, 0
    x0, y0 = (round(v) for v in to_carin(0.1, 51.4))
    for _ in range(500):
        land = []
        for _ in range(r.choice((3, 12, 40))):
            x, y = x0 + 1100 * r.randrange(-30, 31), y0 + 1100 * r.randrange(-30, 31)
            corners = [(x + 1100 * r.randrange(-8, 9), y + 1100 * r.randrange(-8, 9)) for _ in range(r.randrange(3, 12))]
            land += [p for p in shapely.get_parts(shapely.make_valid(Polygon(corners))) if p.geom_type == "Polygon"]
        shape = shapely.union_all([metres.of(p) for p in land])
        if not shape.is_empty:
            plain = shape.buffer(GAP, join_style="mitre")
            assert shapely.to_wkb(_grown_by_groups(shape, GAP)) == shapely.to_wkb(plain)
            rounded, several = rounded + _was_rounded(plain), several + (plain.geom_type == "MultiPolygon" and not _was_rounded(plain))
    assert rounded > 5 and several > 50


# ------------------------------------------------------------------ fewer points on the far layers
METRES = {0x15: 100.0, 0x1C: 375.0}


def test_a_far_line_keeps_its_junctions_and_moves_by_the_tolerance():
    """A road with bends of 48 and 161 m, and another one that leaves it half way down the first: on the layer of 2 km the small bend goes, the junction stays."""
    main = [(0, 1000), (500, 1020), (1000, 1050), (1500, 1020), (2000, 1000), (3000, 1124), (4000, 1000)]
    roads = [road(1, main, "trunk", "A20"), road(2, [(500, 1020), (500, 3000)], "trunk", "A30")]
    lines = lambda layer=0x15, **rules: {r[1]: r[5] for r in only(layers(roads=roads, rules=GroundRules(**{"far_lines": METRES, **rules})), layer)}
    assert lines() == {"a20": [(0, 500), (250, 510), (1000, 500), (1500, 562), (2000, 500)], "a30": [(250, 510), (250, 1500)]}
    assert lines(0x1C) == {"a20": [(0, 250), (125, 255), (1000, 250)], "a30": [(125, 255), (125, 750)]}
    assert len(lines(far_lines={0x15: 30})["a20"]) == 6 and len(lines(0x1C, far_lines={0x15: 30})["a20"]) == 5      # by steps, as before
    assert lines(0x16) == lines(0x16, far_lines={})                                               # never at 1 km and closer


def test_a_far_river_has_fewer_points_too():
    bends = tuple(lonlat((x, 2000 + 30 * (x // 200 % 2))) for x in range(0, 8001, 200))
    river = lambda **rules: next(r[5] for r in only(layers(lines=[MapLine("river", "Long River", False, bends)], rules=GroundRules(**{"far_lines": METRES, **rules})), 0x15) if r[0] == RIVER)
    assert len(river()) == 2 and len(river(far_lines={})) == len(bends)


def test_far_lines_go_on_over_the_edge_of_a_tile():
    """Many short side roads, so that the layer needs several tiles; each tile has the cut at the same point."""
    main = [(x, 4000 + 20 * (x // 100 % 2)) for x in range(0, 8001, 100)]
    sides = [road(2 + i, [p, (p[0], 4000 + 400 * (-1) ** i)], "trunk") for i, p in enumerate(main[1:-1])]
    tiles = layers(roads=[road(1, main, "trunk", "A20"), *sides], rules=GroundRules(far_lines=METRES), limit=2048)[AREA_LAYERS[0x15]]
    assert len(tiles) > 1
    ends = [(box[0] + 128 * u, box[1] + 128 * v) for box, block in tiles for r in read(block) for u, v in (r[5][0], r[5][-1])]
    cut = [p for p in ends if any(p[0] in box[::2] or p[1] in box[1::2] for box, _ in tiles) and ROOT[0] < p[0] < ROOT[0] + ROOT[2] and ROOT[1] < p[1]]
    assert cut and all(cut.count(p) % 2 == 0 for p in cut)


def test_a_far_line_that_crosses_itself_stays_one_line():
    """There and back beside each other, as the two sides of a main road that is one line: with fewer points the way back can cross the way there."""
    there, back = [(0, 1000), (1000, 930), (2000, 1000)], [(2000, 1030), (1000, 934), (0, 1030)]      # bends of 91 m and of more than 100
    line, = only(layers(roads=[road(1, [*there, *back], "trunk", "A20")], rules=GroundRules(far_lines=METRES)), 0x15)
    assert not LineString(line[5]).is_simple and len(line[5]) < len(there) + len(back)


def test_the_outline_of_an_area_on_one_far_layer():
    teeth = [(0, 0), *((200 * i, 200 * (i % 2)) for i in range(1, 40)), (8000, 0), (8000, 8000), (0, 8000)]
    corners = lambda layer, **rules: len(only(layers([area("w1", teeth, HOUSES)], rules=GroundRules(**{"far_outlines": {}, **rules})), layer)[0][5])
    assert corners(0x1C) > 30 and corners(0x1C, far_outlines={0x1C: 375}) < 8 and corners(0x15, far_outlines={0x1C: 375}) == corners(0x15) > 30
