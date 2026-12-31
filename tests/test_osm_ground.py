"""The ground of the map, on made-up areas and roads (no disc, no OSM data). One step of x or y in the tests is a vertex step
of 0x16, 64 CARIN units: 0.8 m x 1.3 m."""
import math
import struct

import pytest

pytest.importorskip("shapely")

from shapely.geometry import Polygon  # noqa: E402

from carin.osm.extract import Area as OsmArea, Ground, MapLine  # noqa: E402
from carin.osm.graph import Road, RoadGraph  # noqa: E402
from carin.osm.ground import LAYERS, category_of, ground_layers, map_text  # noqa: E402
from carin.osm.names import place_size, road_numbers  # noqa: E402
from carin.osm.places import PlacePoint  # noqa: E402
from carin.parser.iso import to_wgs84  # noqa: E402
from carin.serializer.database import AREA_LAYERS  # noqa: E402
from carin.serializer.scale_layer import (BUILT_UP, GREEN, MAIN_ROAD, MOTORWAY, RAILWAY, RIVER, ROAD, SITE, WATER,  # noqa: E402
                                          BlockTooLarge)
from tests.osm_fixture import GRID, lonlat

ROOT = (GRID.x0, GRID.y0, GRID.side)
SIDE = GRID.side // 64
STEP_M2 = 111_320 ** 2 * math.cos(math.radians(lonlat((0, SIDE // 2))[1])) \
    * (lonlat((1, 0))[0] - lonlat((0, 0))[0]) * (lonlat((0, 1))[1] - lonlat((0, 0))[1])
FAR = Road(1, 1, 2, (lonlat((10, 10)), lonlat((20, 10))), "residential")                      # not on any scale layer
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


def test_an_industrial_area_is_built_up_land_too():
    assert sorted(r[0] for r in only(layers([area("w1", rect(0, 0, 900, 900), {"landuse": "industrial"})]))) == [BUILT_UP, SITE]


def test_only_larger_areas_have_a_name():
    small, large = (area(f"w{i}", rect(1000 * i, 0, 1000 * i + side, side), PARK, "Green") for i, side in ((1, 120), (2, 200)))
    assert small.size < 20_000 < large.size
    assert [r[1] for r in only(layers([small, large]))] == [None, "green"]


# ------------------------------------------------------------------ lines
def test_road_pieces_are_joined_up_to_a_fork():
    chain = [road(1, [(9, 9), (500, 9)], ref="A20"), road(2, [(1000, 300), (500, 9)], ref="A20"),
             road(3, [(1000, 300), (2000, 300)], ref="A20")]
    side = road(4, [(500, 9), (500, 900)], "secondary", ref="B1")                                # another number: no fork
    records = only(layers(roads=[*chain, side]))
    assert sorted((r[0], r[1], len(r[5])) for r in records) == [(ROAD, "a20", 4), (ROAD, "b1", 2)]
    fork = road(5, [(500, 9), (9, 900)], ref="A20")
    records = only(layers(roads=[*chain, side, fork]))
    assert sorted(r[1] for r in records) == ["a20", "a20", "a20", "b1"]


def test_categories_and_forms_of_roads():
    roads = [road(1, [(0, 0), (900, 0)], "motorway", "M25", oneway=1), road(2, [(0, 100), (900, 100)], "trunk", "A20", oneway=1),
             road(3, [(0, 200), (900, 200)], "tertiary"), road(4, [(0, 300), (900, 300)], "primary", "A208"),
             road(5, [(0, 400), (900, 400)], "primary", "A208", roundabout=True), road(6, [(0, 500), (900, 500)], "residential"),
             road(7, [(0, 600), (900, 600)], "tertiary", restricted=True)]
    assert {(r[0], r[1], r[4]) for r in only(layers(roads=roads))} == {
        (MOTORWAY, "m25", 0), (MAIN_ROAD, "a20", 4), (ROAD, None, 12), (ROAD, "a208", 12)}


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
    town = area("w3", rect(0, 4000, 3000, 7000), HOUSES)
    roads = [road(1, [(0, 0), (900, 0)], "motorway", "M25", oneway=1), road(2, [(0, 100), (900, 100)], "trunk", "A20"),
             road(3, [(0, 200), (900, 200)], "secondary", "B1"), road(4, [(0, 300), (900, 300)], "tertiary")]
    rail = MapLine("rail", None, False, (lonlat((0, 100)), lonlat((4000, 100))))
    places = [PlacePoint(f"n{i}", kind, kind.title(), lonlat((1000 + i, 1000)))
              for i, kind in enumerate(("city", "town", "suburb", "village", "hamlet", "locality"))]
    out = layers([big, small, town], [rail], roads, places)
    assert set(out) == set(AREA_LAYERS.values())
    names = {t: {r[1] for r in only(out, t) if len(r[5]) == 1} for t in LAYERS}
    assert names == {0x16: {"city", "town", "suburb", "village", "hamlet"}, 0x15: {"city", "town", "suburb", "village"},
                     0x1C: {"city", "town"}, 0x14: {"city"}, 0x1D: {"city"}, 0x1E: set()}
    areas = {t: [(r[0], r[1]) for r in only(out, t) if r[4] is None and len(r[5]) > 1] for t in LAYERS}
    assert areas == {0x16: [(GREEN, None), (GREEN, "great park"), (BUILT_UP, None)],             # the smaller first
                     0x15: [(GREEN, "great park"), (BUILT_UP, None)], 0x1C: [(GREEN, None), (BUILT_UP, None)],
                     0x14: [(BUILT_UP, None)], 0x1D: [(BUILT_UP, None)], 0x1E: []}
    lines = {t: {(r[0], r[1]) for r in only(out, t) if r[4] is not None} for t in LAYERS}
    m25, a20, b1 = (MOTORWAY, "m25"), (MAIN_ROAD, "a20"), (ROAD, "b1")
    assert lines == {0x16: {(RAILWAY, None), m25, a20, b1, (ROAD, None)}, 0x15: {m25, a20, b1}, 0x1C: {m25, a20},
                     0x14: {m25}, 0x1D: {m25}, 0x1E: set()}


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
