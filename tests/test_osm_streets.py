"""OpenStreetMap ways -> road graph -> street tiles, on a made-up network (no disc, no OSM data)."""
import pickle
import struct
from dataclasses import replace

import pytest

from carin.osm.graph import Filed, RoadGraph, build_graph, drivable, limit_kmh, oneway, speed_limit
from carin.osm.numbers import NONE, Address, Numbers
from carin.osm.rules import Ban, place_rules
from carin.osm.streets import (LONGEST_NUMBERED, MAX_SHAPE, SMALLEST_ROOT, STEP, Ends, _cut, _open_parts, attributes, build_street_tiles,
                               centre_street, cut_off_streets, disc_text, grid_for, label_of, link_street_tiles, main_road_lines, step_metres, street_runs)
from carin.parser.cf1.tile00 import Node, Seg, Tile00
from carin.parser.geometry import road_segments
from carin.parser.iso import to_carin, to_wgs84
from carin.serializer.scale_layer import MAIN_ROAD, ROAD
from tests.osm_fixture import GRID, PLACE, TABLE, elements, lonlat

W, H = GRID.steps


def linked(graph, **kw):
    return with_rules(graph, **kw)[:2]


def with_rules(graph, bans=(), closed=None, **kw):
    tiles = build_street_tiles(graph, GRID, TABLE, PLACE, **kw)
    placed = place_rules(tiles, GRID, graph.roads, bans, closed or {})
    ids, sector = {}, 5
    for key, s in tiles.items():
        n = -(-s.size() // 2048)
        ids[key] = sector << 8 | n
        sector += n
    link_street_tiles(tiles, ids, GRID)
    return tiles, ids, placed


def street(name="", **tags):
    return {"highway": "residential", **({"name": name} if name else {}), **tags}


# ------------------------------------------------------------------ graph
def test_ways_are_split_at_junctions_and_filtered():
    g = build_graph(elements())
    assert {r.way for r in g.roads} == {10, 11, 12, 13, 14, 15, 16, 17}      # no footway
    assert [(r.start, r.end) for r in g.roads if r.way == 10] == [(1, 2), (2, 3)]
    ring = [r for r in g.roads if r.way == 14]                               # a loop is cut in the middle
    assert len(ring) == 2 and all(r.start != r.end for r in ring)
    assert build_graph(reversed(elements())) == g


def test_ways_that_cross_in_the_middle_of_both_are_split_there():
    nodes = {1: (400, 500), 2: (600, 500), 3: (500, 400), 4: (500, 600), 5: (500, 500)}
    g = build_graph(elements(nodes, [(1, [1, 5, 2], {"highway": "residential"}), (2, [3, 5, 4], {"highway": "residential"})]))
    assert [(r.start, r.end) for r in g.roads] == [(1, 5), (5, 2), (3, 5), (5, 4)]


def test_highway_filter():
    assert drivable({"highway": "residential"}) and not drivable({"highway": "track"})
    assert not drivable({"highway": "service", "service": "driveway"})
    assert not drivable({"highway": "residential", "access": "private"})
    assert drivable({"highway": "residential", "access": "no", "motor_vehicle": "destination"})
    assert not drivable({"highway": "residential", "motorcar": "no"})


def test_tags():
    assert [oneway(t) for t in ({"oneway": "yes"}, {"oneway": "-1"}, {"junction": "roundabout"},
                                {"highway": "motorway", "oneway": "no"}, {})] == [1, -1, 1, 0, 0]


@pytest.mark.parametrize("text, limit", [
    ("50", 50), ("30 km/h", 30), ("30kmh", 30), ("32.5", 32), ("20 mph", 32), ("20mph", 32), (" 50 MPH ", 80), ("walk", 7), ("DE:walk", 7),
    ("BE:living_street", 7), ("DE:zone30", 30), ("DE:zone:30", 30), ("FR:30", 30), ("GB:zone30", 48), ("GB:zone:20", 32), ("GB:20 mph", 32),
    ("FR:zone 30", 30), ("FR: zone : 30", 30), ("GB:30 km/h", 30), ("\u0663\u0660", None), ("3 0", None),
    ("national", None), ("signals", None), ("none", None), ("FR:urban", None), ("30;50", None), ("fast", None), ("", None), (None, None)])
def test_a_speed_limit_in_km_an_hour(text, limit):
    assert limit_kmh(text) == limit


def test_a_zone_counts_where_maxspeed_has_no_number():
    assert speed_limit({"maxspeed": "50", "zone:maxspeed": "DE:30"}) == 50
    assert speed_limit({"maxspeed": "signals", "zone:maxspeed": "DE:30"}) == 30
    assert speed_limit({"source:maxspeed": "FR:zone30"}) == 30 == speed_limit({"maxspeed:type": "NL:zone30", "source:maxspeed": "FR:50"})
    assert speed_limit({"maxspeed:type": "sign", "zone:traffic": "DE:30"}) is None
    assert speed_limit({"source:maxspeed": "2019"}) is None and speed_limit({"source:maxspeed": "30"}) is None       # a year, a survey


def test_incomplete_extract_is_an_error():
    with pytest.raises(ValueError, match="node 99"):
        build_graph(elements(ways=[(1, [1, 99], {"highway": "road"})]))


# ------------------------------------------------------------------ cutting
def test_cut_at_a_tile_edge_shares_the_point():
    line, cuts = [(2000, 100), (2100, 200)], set()
    parts = list(_cut(line, (W, H), cuts))
    assert parts == [((0, 0), [(2000, 100), (2048, 148)]), ((1, 0), [(2048, 148), (2100, 200)])]
    assert [list(_cut(line, (W, H), cuts))[0][1][-1] for _ in range(3)] == [(2048, 149), (2048, 147), (2048, 150)]      # the next ones give way
    assert list(_cut(line, (W, H), None)) == parts
    low = [[(2040, 1), (2056, 1)]] * 3                                       # never onto the corner of the tile
    assert [list(_cut(p, (W, H), cuts))[0][1][-1][1] for p in low] == [1, 2, 3]


@pytest.mark.parametrize("a, b", [((2040, 1016), (2056, 1032)), ((2056, 1032), (2040, 1016)), ((2040, 1032), (2056, 1016)),
                                  ((2047, 1023), (2049, 1025)), ((100, 100), (6000, 3500)), ((1, 1), (3, 3 * H + 5))])
def test_cut_stays_inside_the_tiles_also_at_a_corner(a, b):
    parts = list(_cut([a, b], (W, H), set()))
    assert parts[0][1][0] == a and parts[-1][1][-1] == b
    for (key, run), (nxt, following) in zip(parts, parts[1:]):
        assert run[-1] == following[0] and abs(key[0] - nxt[0]) + abs(key[1] - nxt[1]) == 1
    for (i, j), run in parts:
        assert all(i * W <= u <= (i + 1) * W and j * H <= v <= (j + 1) * H for u, v in run)
        assert not any(u % W == 0 and v % H == 0 for u, v in run)


def test_loops_and_long_lines_are_split():
    loop = [(0, 0), (5, 0), (9, 9), (0, 5), (0, 0)]
    parts = _open_parts(loop, Ends((), GRID))
    assert [p[0] for p in parts] + [parts[-1][-1]] == [(0, 0), (9, 9), (0, 0)]
    long = [(i, i % 7) for i in range(1000)]
    parts = _open_parts(long, Ends((), GRID))
    assert all(len(p) <= MAX_SHAPE + 2 for p in parts) and sum(len(p) - 1 for p in parts) == 999
    assert _open_parts([(1, 1), (1, 1)], Ends((), GRID)) == []


def test_a_line_is_not_split_where_another_road_ends():
    ends = Ends((), GRID)
    ends.taken.add((99, 99))
    (a, b), loop = _open_parts([(50, 50), (99, 99), (50, 50)], ends), _open_parts([(50, 50), (99, 99), (50, 50)], ends)
    assert a == [(50, 50), (98, 99)] and b == a[::-1] and loop[0][-1] not in ((99, 99), (98, 99))       # once more, and the next one is taken too


# ------------------------------------------------------------------ tiles
def test_twins_point_at_each_other():
    tiles, ids = linked(build_graph(elements()))
    assert set(tiles) == {(0, 0), (1, 0), (1, 1)}
    by_id = {ids[k]: Tile00.parse(s.block(), TABLE, 2048) for k, s in tiles.items()}
    assert [len(t.nodes6) for t in by_id.values()] == [2, 3, 1]
    for block_id, t in by_id.items():
        assert t.tile_id == block_id and t.check() == []
        for n in t.nodes6:
            other = by_id[n.ext[0]]
            twin = {o: m for m in other.nodes6 for o in [other.offsets()[2][id(m)]]}[n.ext[1]]
            assert twin.ext[:2] == (block_id, t.offsets()[2][id(n)])
            assert t.lonlat(*n.xy) == other.lonlat(*twin.xy)
        assert {r[:4] for r in t.raw_sections[9]} == {struct.pack(">I", n.ext[0]) for n in t.nodes6}


def test_geometry_comes_back_within_one_step():
    g = build_graph(elements())
    tiles, _ = linked(g)
    step = STEP / 5_555_555
    found = {}
    for s in tiles.values():
        for r in road_segments(s.block(), TABLE):
            for p in r["coords"]:
                found.setdefault(r["name"], []).append(p)
    for road in g.roads:
        if road.highway == "service":
            assert not any(abs(x - road.points[-1][0]) < step and abs(y - road.points[-1][1]) < step
                           for points in found.values() for x, y in points)
            continue
        points = found[road.name.lower() if road.name else None]
        for lon, lat in road.points:
            assert min(max(abs(x - lon), abs(y - lat)) for x, y in points) <= step


def test_a_street_is_one_run_and_names_are_sorted():
    tiles, _ = linked(build_graph(elements()))
    for s in tiles.values():
        runs = street_runs(s)
        assert len({r.label for r in runs}) == len(runs)
        text = [s.tile.text(r[0][1]) for r in s.tile.passive[2][2:-1]]
        assert text == sorted(text) and {r.label.name for r in runs} == set(text)
        assert all(r[2] for r in s.tile.passive[2])                          # every street record names its region record
    left = {r.label.name: r for r in street_runs(tiles[0, 0])}
    assert set(left) == {"apple lane", "main street", "ring close", "zebra road"} and left["zebra road"].count == 3
    named = [x for x in tiles[1, 1].tile.segs if x.name != 1]
    assert named == [] and tiles[1, 1].tile.segs                             # the unnamed road keeps the record with the place


def test_section_2_ends_with_a_closing_record():
    tiles, _ = linked(build_graph(elements()))
    for s in tiles.values():                                                 # (1, 1) has no named street
        t = Tile00.parse(s.block(), TABLE, 2048)
        *streets, last = t.passive[2][1:]
        assert last == [0, 0, ("S", 1, 0), ("S", 14, len(t.passive[14])), 4]
        names = [b[3][2] - a[3][2] for a, b in zip(streets, streets[1:] + [last])]
        assert names == [2 if r[0] and t.text(r[0][1]) == "main street" else bool(r[0]) for r in streets]      # it has a number
        assert all(x.name < len(streets) + 1 for x in t.segs)


def test_sections_are_aligned_and_links_change_no_size():
    g = build_graph(elements())
    before = {k: s.size() for k, s in build_street_tiles(g, GRID, TABLE, PLACE).items()}
    tiles, _ = linked(g)
    for k, s in tiles.items():
        d = s.block()
        assert s.size() == before[k] and len(d) == -(-s.size() // 2048) * 2048 and not any(d[s.size():])
        assert all(struct.unpack_from(">H", d, 8 + 4 * i)[0] % 4 == 0 for i in range(15))


def test_oneway_bits_follow_the_stored_direction():
    def form(tag):
        nodes = {1: (500, 500), 2: (400, 500)}                               # drawn from east to west
        g = build_graph(elements(nodes, [(1, [1, 2], {"highway": "residential", "oneway": tag})]))
        (s,) = linked(g)[0][0, 0].tile.segs
        assert s.a.xy == (400, 500)
        return s.raw[0x0B] & 0x30
    assert [form(t) for t in ("yes", "-1", "no")] == [0x20, 0x10, 0]


def test_no_two_equal_bearings_at_a_node():
    # three roads that leave node 1 almost due east, and a second way between the same two nodes
    nodes = {1: (100, 100), 2: (900, 100), 3: (900, 101), 4: (900, 102)}
    ways = [(i, [1, n], {"highway": "residential"}) for i, n in enumerate((2, 3, 4, 2), 1)]
    t = linked(build_graph(elements(nodes, ways)))[0][0, 0].tile
    assert t.check() == []
    node = next(n for n in t.nodes5 if n.xy == (100, 100))
    assert [m[0] for m in t.members(node)] == [64, 65, 66, 67]
    for n in t.nodes5:
        assert len({m[0] for m in t.members(n)}) == len(t.members(n))


def test_box_keeps_only_the_tiles_it_touches():
    g = build_graph(elements())
    tiles, _ = linked(g, box=GRID.box((1, 0)))
    assert set(tiles) == {(1, 0)} and tiles[1, 0].tile.nodes6 == [] and tiles[1, 0].tile.check() == []


def test_a_road_that_only_dips_into_the_next_tile():
    nodes = {1: (2000, 100), 2: (2100, 500), 3: (2000, 900)}
    tiles, _ = linked(build_graph(elements(nodes, [(1, [1, 2, 3], {"highway": "residential"})])))
    assert [len(tiles[k].tile.nodes6) for k in ((0, 0), (1, 0))] == [2, 2]
    nodes[1] = nodes[3] = (2000, 500)                                        # there and back over the same place: two edge points
    tiles, _ = linked(build_graph(elements(nodes, [(1, [1, 2, 3], {"highway": "residential"})])))
    assert [sorted(n.v for n in tiles[k].tile.nodes6) for k in ((0, 0), (1, 0))] == [[500, 501], [500, 501]]
    assert all(s.tile.check() == [] for s in tiles.values())


@pytest.mark.parametrize("junction, tiles_there", [((W, 500), {(0, 0), (1, 0)}), ((500, H), {(0, 0), (0, 1)}),
                                                   ((W, H), {(0, 0), (1, 0), (1, 1)})])
def test_a_junction_on_a_tile_edge_is_moved_off_it(junction, tiles_there):
    nodes = {1: (junction[0] - 40, junction[1] - 45), 2: junction, 3: (junction[0] + 40, junction[1] + 30)}
    ways = [(1, [1, 2], {"highway": "residential"}), (2, [2, 3], {"highway": "residential"})]
    tiles, _ = linked(build_graph(elements(nodes, ways)))
    assert set(tiles) == tiles_there and all(s.tile.check() == [] for s in tiles.values())
    moved = tuple(v + (v % size == 0) for v, size in zip(junction, (W, H)))
    inner = [(i * W + n.u, j * H + n.v) for (i, j), s in tiles.items() for n in s.tile.nodes5]
    assert sorted(inner) == sorted([nodes[1], moved, nodes[3]])                 # and no dead end on the edge


def test_node_flags():
    nodes = {1: (400, 500), 2: (500, 500), 3: (600, 600), 4: (600, 400), 5: (1948, 500), 6: (2148, 500), 7: (1948, 300), 8: (2148, 700)}
    ways = [(1, [1, 2], {"highway": "residential"}), (2, [2, 3], {"highway": "residential"}), (3, [5, 6], {"highway": "residential"})]
    flags = lambda tile: {n.xy: n.flags for n in tile.nodes5 + tile.nodes6}
    found = flags(linked(build_graph(elements(nodes, ways)))[0][0, 0].tile)
    assert found == {(400, 500): 0xD100, (500, 500): 0xD500, (600, 600): 0xD100, (1948, 500): 0xD100, (W, 500): 0xE500}
    ways += [(4, [2, 4], {"highway": "residential"}), (5, [7, 8], {"highway": "residential"})]     # both cross the edge at one place
    graph = build_graph(elements(nodes, ways))
    found = flags(linked(graph)[0][0, 0].tile)
    assert found[500, 500] == 0xD000 and found[W, 500] == found[W, 501] == 0xE500
    shared = flags(linked(graph, shared_cuts=True)[0][0, 0].tile)
    assert shared[W, 500] == 0xF000 and (W, 501) not in shared


def test_neighbours_and_where_they_lie():
    tiles, ids = linked(build_graph(elements()))
    near = lambda key: [struct.unpack(">IHH", r) for r in tiles[key].tile.raw_sections[9]]
    assert near((0, 0)) == [(ids[1, 0], W, H // 2)]
    assert near((1, 0)) == [(ids[0, 0], 0, H // 2), (ids[1, 1], W // 2, H)]
    assert near((1, 1)) == [(ids[1, 0], W // 2, 0)]


@pytest.mark.parametrize("highway, stored", [("motorway_link", (0, 0x1F, 1, 1)), ("trunk_link", (2, 0x96, 8, 1)),
                                             ("motorway", (0, 0x1F, 0, 0)), ("trunk", (1, 0x90, 12, 0))])
def test_slip_roads(highway, stored):
    (s,) = linked(build_graph(elements(ways=[(1, [1, 11], {"highway": highway, "oneway": "no"})])))[0][0, 0].tile.segs
    assert (s.raw[0x10], s.raw[0x0A], s.raw[0x0B], s.raw[0x18]) == stored


@pytest.mark.parametrize("highway, form", [("motorway_link", 1), ("trunk_link", 8)])
def test_a_slip_road_has_the_form_of_what_it_is_for(highway, form):
    road = build_graph(elements(ways=[(1, [1, 11], {"highway": highway})])).roads[0]
    for slip in (1, 2, 3):
        for trunks in (False, True)[:1 + (highway == "trunk_link")]:
            tiles, _ = linked(RoadGraph((replace(road, slip=slip, trunks=trunks),)))
            s, = tiles[0, 0].tile.segs
            assert (s.raw[0x0B], s.raw[0x18]) == (form + slip - 1, slip)
            assert s.raw[0x10] == (0 if highway == "motorway_link" else 1 if trunks else 2)


@pytest.mark.parametrize("highway, road_class", [("motorway", 0), ("motorway_link", 0), ("trunk", 1), ("trunk_link", 2), ("primary", 2), ("secondary", 3)])
def test_a_roundabout_never_has_the_form_of_a_slip_road_or_a_motorway(highway, road_class):
    """Form 12 on all 77,870 of them on the GB CD GBR_IR_13_14, in the classes 0 to 2 too."""
    road = build_graph(elements(ways=[(1, [1, 11], {"highway": highway, "junction": "roundabout"})])).roads[0]
    for slip in (0, 1, 2, 3):
        s, = linked(RoadGraph((replace(road, slip=slip),)))[0][0, 0].tile.segs
        assert (s.raw[0x10], s.raw[0x0B] & 15, s.raw[0x18], s.raw[0x11]) == (road_class, 12, 0, 0x26)


def test_streets_in_another_script_have_no_name():
    tiles, _ = linked(build_graph(elements(ways=[(1, [1, 11], street("東京通り")), (2, [11, 6], street("京都通り"))])))
    assert {label.name for label in tiles[0, 0].labels} == {""} and street_runs(tiles[0, 0]) == []
    road = replace(build_graph(elements()).roads[0], filed=Filed("東京", "", ""))
    assert label_of(road, PLACE).town == "testham"                          # a town needs a name


def test_smaller_grids_keep_the_root():
    sizes, grid = [], GRID
    while grid:
        assert (grid.x0, grid.y0, grid.side) == (GRID.x0, GRID.y0, GRID.side)
        sizes.append((grid.width, grid.height))
        grid = grid.smaller()
    assert sizes == [(131_072, 65_536), (65_536, 65_536), (65_536, 32_768), (32_768, 32_768), (32_768, 16_384), (16_384, 16_384),
                     (16_384, 8_192), (8_192, 8_192)]


def test_a_tile_that_is_too_large_is_refused():
    nodes = {2 * i + k: (10 + 40 * (i % 50) + 20 * k, 10 + 30 * (i // 50)) for i in range(1500) for k in (0, 1)}
    ways = [(i, [2 * i, 2 * i + 1], {"highway": "residential"}) for i in range(1500)]
    with pytest.raises(ValueError, match="1500 segments needs .* bytes; offsets in a tile end at 65535"):
        build_street_tiles(build_graph(elements(nodes, ways)), GRID, TABLE, PLACE)


def test_streets_that_are_cut_off():
    nodes = {1: (1900, 100), 2: (2200, 100), 3: (2200, 300), 4: (100, 700), 5: (200, 700), 6: (1900, 900), 7: (2200, 900)}
    road = lambda name: {"highway": "residential", "name": name}
    ways = [(1, [1, 2], road("Long Road")), (2, [2, 3], road("Side Road")), (3, [4, 5], road("Lone Close")),
            (4, [6, 7], road("Side Road"))]                                 # over a tile edge as well
    tiles, _ = linked(build_graph(elements(nodes, ways + [(5, [3, 1], {"highway": "residential"})])))
    assert cut_off_streets(tiles, GRID) == {"lone close": True, "side road": False}
    nameless, _ = linked(build_graph(elements(nodes, ways[:3] + [(4, [6, 7], {"highway": "residential"}), (5, [3, 1], {"highway": "residential"})])))
    assert cut_off_streets(nameless, GRID) == {"lone close": True}
    assert cut_off_streets(linked(build_graph(elements()))[0], GRID) == {}


def test_attributes_and_names():
    road = build_graph(elements(ways=[(1, [1, 2], {"highway": "trunk", "oneway": "yes", "maxspeed": "50 mph",
                                                   "bridge": "yes"})])).roads[0]
    assert attributes(road) == (1, 0x96, 4, 0x20, 0x1882)
    road = build_graph(elements(ways=[(1, [1, 2], {"highway": "residential", "junction": "roundabout"})])).roads[0]
    assert attributes(road) == (4, 0x8B, 12, 0x26, 0x1080)
    assert disc_text("Église ŴYE") == "église wye" and disc_text("東 5") == "? 5" and disc_text("Where?") == "where?" and disc_text("?") == "?"
    assert disc_text("Łódź Đ") == "lódz d" and disc_text("  Two \t Blanks\u00a0") == "two blanks"
    assert disc_text("東") == disc_text("Улица") == disc_text(" ") == ""      # no letter to store: a street without a name
    assert disc_text("St George\u2019s Rd \u2013 \u201cA\u201d") == "st george's rd - \"a\"" and disc_text("\u2122 Road") == "tm road"


def limited(highway, limit, **more):
    tags = {"highway": highway, **({"maxspeed": limit} if limit else {}), **more}
    return build_graph(elements(ways=[(1, [1, 2], tags)])).roads[0]


@pytest.mark.parametrize("highway", ["residential", "unclassified", "living_street", "road", "service"])
def test_a_local_street_of_at_most_20_mph_is_class_5(highway):
    for limit in ("20 mph", "5 mph", "30", "32"):                            # without a unit it is km/h
        assert attributes(limited(highway, limit))[:2] == (5, 0x85), limit
    for limit in ("21 mph", "30 mph", "33", "50"):
        assert attributes(limited(highway, limit))[:2] == (4, 0x8B), limit
    for limit in ("signals", None):                                          # only a living street is slow without a limit
        assert attributes(limited(highway, limit))[:2] == ((5, 0x85) if highway == "living_street" else (4, 0x8B)), limit


def test_only_the_class_and_speed_of_a_slow_street_change():
    for more in ({}, {"oneway": "yes"}, {"junction": "roundabout"}, {"bridge": "yes"}):
        assert attributes(limited("residential", "20 mph", **more))[2:] == attributes(limited("residential", None, **more))[2:]
    private = replace(limited("residential", "20 mph"), restricted=True)
    assert attributes(private).road_class == 6                               # no way through goes before slow


def test_other_slow_roads_keep_their_class():
    for limit in ("20 mph", "10 mph"):
        assert attributes(limited("tertiary", limit))[:2] == (3, 0x85)
        assert attributes(limited("secondary", limit))[:2] == (3, 0x8B) and attributes(limited("primary", limit))[:2] == (2, 0x8B)
    assert attributes(limited("tertiary", "30 mph"))[:2] == (3, 0x8B)


@pytest.mark.parametrize("highway", ["tertiary", "tertiary_link"])
def test_a_tertiary_road_that_is_no_main_road_is_a_local_street(highway):
    for tags in ({}, {"oneway": "yes"}, {"maxspeed": "20 mph"}, {"maxspeed": "50", "junction": "roundabout"}):
        minor = replace(limited(highway, tags.get("maxspeed"), **tags), minor=True)
        assert minor.local and attributes(minor) == attributes(limited("residential", tags.get("maxspeed"), **tags))


def test_main_roads_as_lines():
    """Of the classes 0 to 2, and of their roundabouts only those of 0 and 1."""
    kinds = ("motorway", "motorway_link", "trunk", "trunk_link", "primary", "secondary", "tertiary", "residential")
    box = GRID.box((0, 0))
    lines = {(kind, ring): [line.category for line in main_road_lines(RoadGraph((replace(limited(kind, None), roundabout=ring),)), box)]
             for kind in kinds for ring in (False, True)}
    assert {kind: found for (kind, ring), found in lines.items() if found and not ring} == {
        "motorway": [MAIN_ROAD], "motorway_link": [MAIN_ROAD], "trunk": [MAIN_ROAD], "trunk_link": [ROAD], "primary": [ROAD]}
    assert {kind for (kind, ring), found in lines.items() if found and ring} == {"motorway", "motorway_link", "trunk"}


def test_a_street_with_a_slow_part_has_one_run_per_class():
    ways = [(1, [1, 2], {"highway": "residential", "name": "Zebra Road"}),
            (2, [2, 5], {"highway": "residential", "name": "Zebra Road", "maxspeed": "20 mph"}),
            (3, [5, 6], {"highway": "residential", "name": "Zebra Road"}),
            (4, [6, 7], {"highway": "service", "name": "Apple Lane", "maxspeed": "5 mph"})]
    street_tile, = linked(build_graph(elements(ways=ways)))[0].values()
    assert [(s.raw[0x10], s.raw[0x0A]) for s in street_tile.tile.segs] == [(4, 0x8B), (4, 0x8B), (5, 0x85), (5, 0x85)]
    assert not street_tile.tile.check()
    assert [(r.label.name, r.count) for r in street_runs(street_tile)] == [("zebra road", 2), ("apple lane", 1), ("zebra road", 1)]


def test_grid_covers_the_box():
    for box in ((0.04, 51.395, 0.11, 51.44), (-0.2, 51.3, 0.2, 51.6), (0.075, 51.417, 0.075, 51.417)):
        g = grid_for(box)
        (x0, y0), (x1, y1) = to_carin(*box[:2]), to_carin(*box[2:])
        assert g.x0 <= x0 <= x1 < g.x0 + g.side and g.y0 <= y0 <= y1 < g.y0 + g.side
    assert grid_for((0.04, 51.395, 0.11, 51.44)).side == 524_288
    for shift in range(0, 65_536, 4096):                                     # a map that only just fits, anywhere on the lattice
        x0, y0 = GRID.x0 + shift, GRID.y0 + shift
        g = grid_for(to_wgs84(x0, y0) + to_wgs84(x0 + SMALLEST_ROOT - 1000, y0 + SMALLEST_ROOT - 1000))
        assert g.x0 <= x0 and g.y0 <= y0 and x0 + SMALLEST_ROOT - 1000 < g.x0 + g.side and y0 + SMALLEST_ROOT - 1000 < g.y0 + g.side


# ------------------------------------------------------------------ labels
def index_of(t, i):
    """The names of a section 2 record: its own one, the district, and its entries (text, flags) in the name index."""
    text = lambda ref: t.text(ref[1]) if ref else ""
    name, district, (_, _, town), (_, _, first), _ = t.passive[2][i]
    last = t.passive[2][i + 1][3][2]
    return text(name), text(district), text(t.passive[1][town][0]), [(text(r[0]), r[2]) for r in t.passive[14][first:last]]


@pytest.mark.parametrize("tags, name, entries", [
    (street("Low Road"), "low road", [("low road", 0x08)]),
    (street("Low Road", ref="B12; A3"), "low road", [("low road", 0x08), ("b12", 0x11), ("a3", 0x11)]),
    (street(highway="tertiary", ref="B12;B13"), "b12", [("b12", 0x10), ("b13", 0x11)]),
    (street("Fast Way", highway="trunk", maxspeed="70 mph", ref="A20"), "a20", [("a20", 0x10), ("fast way", 0x0A)]),
    (street("Slow Way", highway="trunk", maxspeed="30 mph", ref="A20"), "slow way", [("slow way", 0x08), ("a20", 0x11)]),
    (street("Ringway", highway="motorway", ref="A1(M)"), "a1 m", [("a1 m", 0x10), ("ringway", 0x0A)]),
    (street(ref="footpath 7"), "", [])])
def test_names_and_road_numbers(tags, name, entries):
    tiles, _ = linked(build_graph(elements(ways=[(1, [1, 11], tags)])))
    t = Tile00.parse(tiles[0, 0].block(), TABLE, 2048)
    (s,) = t.segs
    assert index_of(t, s.name) == (name, "", "testham", entries)
    assert [r.label.name for r in street_runs(tiles[0, 0])] == [disc_text(tags[k]) for k in tags if k == "name"]      # a number is no street


def test_towns_and_districts_in_one_tile():
    ways = [(i, [a, b], street(name)) for i, a, b, name in ((1, 1, 11, "Low Road"), (2, 11, 6, "Low Road"), (3, 6, 7, "Low Road"), (4, 7, 8, ""))]
    g = build_graph(elements(ways=ways))
    filed = (Filed("Zedham", "", "Kent"), Filed("Testham", "Mill End", ""), None, Filed("Testham", "Hilltop", "Nowhere"))
    tiles, _ = linked(RoadGraph(tuple(replace(r, filed=f) for r, f in zip(g.roads, filed))))
    t = Tile00.parse(tiles[0, 0].block(), TABLE, 2048)
    text = lambda ref: t.text(ref[1]) if ref else ""
    assert [(text(r[0]), text(r[1])) for r in t.passive[1]] == [("", ""), ("testham", "nowhere"), ("zedham", "kent"), ("", "")]
    low = [("low road", 0x08)]
    assert {index_of(t, s.name)[:3] + (len(index_of(t, s.name)[3]),) for s in t.segs} == {
        ("low road", "", "zedham", 1), ("low road", "mill end", "testham", 1), ("low road", "", "testham", 1), ("", "hilltop", "testham", 0)}
    assert [index_of(t, i)[3] for i in range(1, len(t.passive[2]) - 1)] == [[], [], [], low, low, low]
    # country, towns, streets, districts; the ranges of both kinds of names join each other, and the last record closes them
    assert [text(r[0]) for r in t.passive[14]] == ["madeupland", "testham", "zedham"] + ["low road"] * 3 + ["hilltop", "mill end"]
    start = struct.unpack_from(">H", tiles[0, 0].block(), 8 + 4 * 14)[0]
    ends = [(r[4] - start) // 4 for r in t.passive[2][1:]]
    assert [b - a for a, b in zip(ends, ends[1:])] == [bool(r[1]) for r in t.passive[2][1:-1]]
    assert t.passive[2][-1][:4] == [0, 0, ("S", 1, 0), ("S", 14, 6)] and ends[-1] == 8 == len(t.passive[14])
    assert len(street_runs(tiles[0, 0])) == 3


def test_private_streets_and_connectors():
    ways = [(1, [1, 11], street("Gate Mews", highway="secondary", oneway="yes")), (2, [11, 6], {"highway": "service"}),
            (3, [6, 7], {"highway": "service"})]
    private, lane, left_out = build_graph(elements(ways=ways)).roads
    tiles, _ = linked(RoadGraph((replace(private, restricted=True), replace(lane, connector=True), left_out)))
    t = tiles[0, 0].tile
    assert [(s.raw[0x10], s.raw[0x0B]) for s in t.segs] == [(0x04, 12), (0x36, 0x10 | 4)]
    assert t.groups == [[0, 0]] * 4 + [[1, 2], [0, 0], [1, 1]] and label_of(lane, PLACE).name == ""


# ------------------------------------------------------------------ house numbers
def house(name, number, x, y):
    return Address(name, number, *lonlat((x, y)))


def test_numbers_are_turned_with_the_segment():
    """Odd numbers to the left of the way from 1 to 2, even ones to the right, rising."""
    def row(west, east):
        g = build_graph(elements({1: west, 2: east}, [(1, [1, 2], street("Low Road"))]))
        s = 1 if west < east else -1
        houses = [house("low road", n, west[0] + s * u, 500 + s * v) for n, u, v in ((1, 10, 9), (9, 90, 9), (2, 10, -9), (12, 90, -9))]
        (segment,), (numbers,) = (linked(g, addresses=houses)[0][0, 0].tile.segs, build_street_tiles(
            g, GRID, TABLE, PLACE, addresses=houses)[0, 0].numbers)
        assert segment.raw[0x1D] == 0x83 and segment.a.xy < segment.b.xy
        return numbers
    assert row((400, 500), (500, 500)) == Numbers(1, 2, 9, 12, 2)
    assert row((500, 500), (400, 500)) == Numbers(12, 9, 2, 1, 2)


def test_only_streets_with_houses_are_cut():
    nodes = {1: (1800, 500), 2: (2300, 500), 3: (1800, 700), 4: (2300, 700), 5: (1900, 300), 6: (1900, 900)}
    ways = [(1, [1, 2], street("Long Road")), (2, [3, 4], street("Empty Road")), (3, [5, 6], street("Bridge Road"))]    # 3 passes over 1
    g = build_graph(elements(nodes, ways))
    east, _ = step_metres(GRID)
    tiles, _ = linked(g, addresses=[house("Long Road", n, 1800 + 5 * n, 505) for n in range(2, 90, 2)] + [house("Nowhere Lane", 1, 1810, 700)])
    pieces = [(key, s, label.name, n) for key, t in tiles.items() for s, label, n in zip(t.tile.segs, t.labels, t.numbers)]
    long = sorted(((key[0] * W + s.a.u, key[0] * W + s.b.u, n) for key, s, name, n in pieces if name == "long road"))
    assert [a for a, _, _ in long] == [1800] + [b for _, b, _ in long[:-1]] and long[-1][1] == 2300                # nothing is lost
    assert all((b - a) * east <= LONGEST_NUMBERED + 1 for a, b, _ in long) and W in {a for a, _, _ in long}
    assert [name for _, _, name, _ in pieces].count("empty road") == 2                                             # cut at the edge only
    assert [name for _, _, name, _ in pieces].count("bridge road") == 1
    assert {(s.raw[0x1D] & 1, n != Numbers()) for _, s, _, n in pieces} == {(0, False), (1, True)}
    found = [m for _, _, n in long for m in (n.left_start, n.left_end) if m != NONE]
    assert found == sorted(found) and {found[0], found[-1]} == {2, 88}
    whole, _ = linked(g, addresses=[house("Long Road", 2, 1810, 505)], longest_numbered=1000)
    assert sum(len(t.tile.segs) for t in whole.values()) == 5


def test_a_roundabout_takes_no_house_numbers():
    nodes = {1: (400, 500), 2: (500, 500), 3: (550, 550), 4: (550, 450)}
    ways = [(1, [1, 2], street("Low Road")), (2, [2, 3, 4, 2], street("Low Road", junction="roundabout"))]
    t = build_street_tiles(build_graph(elements(nodes, ways)), GRID, TABLE, PLACE, addresses=[house("Low Road", 1, 540, 505)])[0, 0]
    assert {road.way for road, numbers in zip(t.roads, t.numbers) if numbers != Numbers()} == {1}


@pytest.mark.parametrize("away, centre", [(200, "main street"), (500, "side street")])        # steps of 0.8 m
def test_the_centre_of_a_town_is_a_main_road_unless_it_is_far(away, centre):
    nodes = {1: (900, 510), 2: (900, 600), 3: (900 - away, 510), 4: (900 - away, 600)}
    tiles, _ = linked(build_graph(elements(nodes, [(1, [1, 2], street("Side Street")), (2, [3, 4], street("Main Street", highway="primary"))])))
    key, offset = centre_street(tiles, GRID, GRID.x0 + 900 * STEP, GRID.y0 + 500 * STEP)
    assert tiles[key].labels[list(tiles[key].tile.offsets()[0].values()).index(offset)].name == centre


def test_a_cut_does_not_meet_another_end():
    nodes = {1: (400, 500), 2: (600, 500), 3: (500, 500), 4: (500, 600)}                    # 3 lies on the way from 1 to 2, below it
    g = build_graph(elements(nodes, [(1, [1, 2], street("High Bridge")), (2, [3, 4], street("Low Road"))]))
    t = linked(g, addresses=[house("High Bridge", 1, 410, 510)])[0][0, 0].tile
    assert len(t.segs) == 2 and all(len(t.members(n)) == 1 for n in t.nodes5)


# ------------------------------------------------------------------ banned turns and closed passages
def segment(tiles, way, at=None):
    """(key, segment, flag) of the segment of a way that ends at a point of the grid; without a point of its only one."""
    found = [(key, s, end) for key, t in tiles.items() for s, road in zip(t.tile.segs, t.roads) if road.way == way
             for end, n in enumerate((s.a, s.b)) if at in (None, (key[0] * W + n.u, key[1] * H + n.v))]
    return found[0]


def turns(tiles, ids):
    """Every entry of section 10 as (way of the owner, way of the target, flag), read from the finished blocks."""
    road_at = {(ids[key], offset): road.way for key, t in tiles.items() for offset, road in zip(t.tile.offsets()[0].values(), t.roads)}
    out = []
    for key, t in tiles.items():
        back = Tile00.parse(t.block(), TABLE, 2048)
        assert back.check() == []
        offsets = back.offsets()[0]
        out += [(road.way, road_at[there, offsets[id(target)] if isinstance(target, Seg) else target], flag)
                for s, road in zip(back.segs, t.roads) for there, target, flag in s.turns]
    return sorted(out)


ARMS = {1: (400, 500), 2: (500, 500), 3: (600, 500), 4: (500, 600)}
CROSSING = [(1, [1, 2], street("West Road")), (2, [2, 3], street("East Road")), (3, [4, 2], street("North Road"))]


def test_a_ban_names_the_end_of_its_owner():
    g = build_graph(elements(ARMS, CROSSING))
    tiles, ids, placed = with_rules(g, [Ban(0, 2, 2), Ban(1, 2, 2), Ban(2, 2, 0), Ban(2, 2, 2, word="no_u_turn"), Ban(0, 2, 2)])
    assert turns(tiles, ids) == [(1, 3, 1), (2, 3, 0), (3, 1, 0), (3, 3, 0)] and placed == (4, 0, ())


def test_a_ban_with_a_road_that_cannot_be_driven_that_way_is_left_out():
    ways = [(1, [1, 2], street("West Road", oneway="-1")), *CROSSING[1:]]
    _, _, placed = with_rules(build_graph(elements(ARMS, ways)), [Ban(0, 2, 1, relation=77)])
    assert placed.bans == 0 and [who for who, _ in placed.left_out] == ["r77"]


def test_a_ban_over_a_road_between_and_over_a_tile_edge():
    nodes = {1: (1900, 500), 2: (W - 20, 500), 3: (W + 20, 520), 4: (2200, 500), 5: (W - 20, 400), 6: (W + 20, 700)}
    ways = [(1, [1, 2], street("A")), (2, [2, 3], street("B")), (3, [3, 4], street("C")), (4, [5, 2], street("D")), (5, [3, 6], street("E"))]
    g = build_graph(elements(nodes, ways))
    before = {key: t.size() for key, t in build_street_tiles(g, GRID, TABLE, PLACE).items()}
    tiles, ids, placed = with_rules(g, [Ban(0, 2, 4, via=(1,)), Ban(4, 3, 3, via=(1,))])
    assert turns(tiles, ids) == [(1, 5, 1), (5, 4, 0)] and placed == (2, 0, ())
    (key, owner, _), (there, target, _) = segment(tiles, 1), segment(tiles, 5)
    assert (key, there) == ((0, 0), (1, 0)) and owner.turns == [[ids[there], tiles[there].tile.offsets()[0][id(target)], 1]]
    assert [s.raw[0x11] for t in tiles.values() for s, road in zip(t.tile.segs, t.roads) if road.way == 2] == [0x29, 0x29]
    assert [tiles[k].size() - before[k] for k in ((0, 0), (1, 0))] == [8, 8]


def test_a_ban_over_a_road_between_in_one_tile():
    nodes = {1: (400, 500), 2: (500, 500), 3: (520, 500), 4: (600, 500), 5: (520, 600)}
    ways = [(1, [1, 2], street("A")), (2, [2, 3], street("B")), (3, [3, 4], street("C")), (4, [3, 5], street("D")), (5, [2, 5], street("E"))]
    g = build_graph(elements(nodes, ways))
    tiles, ids, _ = with_rules(g, [Ban(0, 2, 3, via=(1,))])
    assert turns(tiles, ids) == [(1, 4, 1)]
    t = tiles[0, 0].tile
    segment(tiles, 2)[1].raw[0x11] = 0x20
    assert ["no shared node" in m for m in t.check()] == [True]
    ring = build_graph(elements(nodes, [w if w[0] != 2 else (2, [2, 3], street(junction="roundabout")) for w in ways]))
    assert with_rules(ring, [Ban(0, 2, 3, via=(1,), relation=5)])[2] == (0, 0, (("r5", "it leads over a roundabout"),))
    nodes[3] = (900, 500)
    far = with_rules(build_graph(elements(nodes, ways)), [Ban(0, 2, 3, via=(1,), relation=5)])[2]
    assert far.bans == 0 and "far apart" in far.left_out[0][1]


def test_a_ban_after_its_roads_were_cut():
    nodes = {**ARMS, 1: (100, 500), 4: (500, 900)}
    houses = [house("West Road", 1, 150, 505), house("North Road", 1, 505, 800)]
    tiles, ids, _ = with_rules(build_graph(elements(nodes, CROSSING)), [Ban(0, 2, 2)], addresses=houses)
    assert len(tiles[0, 0].tile.segs) > 7 and turns(tiles, ids) == [(1, 3, 1)]
    (_, owner, end), (_, target, _) = segment(tiles, 1, (500, 500)), segment(tiles, 3, (500, 500))
    assert end == 1 and [x[1:] for x in owner.turns] == [[target, 1]]


def test_a_closed_node_is_closed_both_ways():
    g = build_graph(elements(ARMS, CROSSING))
    tiles, ids, placed = with_rules(g, [Ban(0, 2, 1)], {2: lonlat(ARMS[2])})
    assert turns(tiles, ids) == [(1, 2, 3), (1, 3, 3), (2, 1, 2), (2, 3, 2), (3, 1, 2), (3, 2, 2)]
    assert placed == (0, 6, ())                                               # the ban adds nothing to a closed passage


def test_more_entries_than_the_software_takes_are_left_out():
    nodes = {0: (500, 500), **{i: (500 + 20 * i, 700 - 40 * i) for i in range(1, 11)}}
    ways = [(i, [0, i], street(f"Arm {i}")) for i in range(1, 11)]
    tiles, ids, placed = with_rules(build_graph(elements(nodes, ways)), (), {0: lonlat(nodes[0])})
    assert {len(s.turns) for s in tiles[0, 0].tile.segs} == {8} and placed.closed == 80
    assert len(placed.left_out) == 10 and set(placed.left_out) == {("n0", "more than 8 entries at one end of a road")}


def test_the_check_takes_the_edge_of_a_tile_for_a_way_only_over_a_road_between():
    nodes = {1: (1900, 500), 2: (W - 20, 500), 3: (W + 20, 520), 4: (1000, 100), 5: (1100, 100)}
    ways = [(1, [1, 2], street("A")), (2, [2, 3], street("B")), (3, [4, 5], street("C"))]
    tiles, ids = linked(build_graph(elements(nodes, ways)))
    (_, a, _), (_, b, _), (_, c, _) = (segment(tiles, way) for way in (1, 2, 3))
    t = tiles[0, 0].tile
    a.turns, b.turns = [[ids[0, 0], c, 1]], []
    assert b.b.sec == 6 and ["no shared node" in m for m in t.check()] == [True]
    b.raw[0x11] = 0x29                                                       # over B the way leaves the tile, and may come back
    assert t.check() == []
    b.raw[0x11], a.turns, b.turns = 0x20, [], [[ids[0, 0], c, 1]]
    assert ["no shared node" in m for m in t.check()] == [True]              # B only ends at the edge


# ------------------------------------------------------------------ Tile00.new
def test_new_tile_without_a_donor():
    t = Tile00.new(TABLE, GRID.box((0, 0)), tile_id=0x501, words=bytes(range(32)), sector=2048)
    a, b = Node(5, 1, 2, 0), Node(5, 7, 2, 0)
    s = Seg(bytes(32), 26)
    s.a, s.b, s.shape = a, b, [struct.pack(">HHH", 3, 3, 0)]                 # one shape point: 6 bytes, then a gap of 2
    t.passive[2] = [[0] * 5]
    for n in (a, b):
        t.insert_node(n, 0)
    t.insert_seg(s, 0)
    t.normalize()
    d = t.build()
    assert len(d) == 2048 and d[0x54:0x74] == bytes(range(32)) and t.check() == []
    back = Tile00.parse(d, TABLE, 2048)
    assert back.gaps[7] == b"\0\0" and back.extra_sectors == 0 and back.build() == d
    assert (back.frame, back.groups, back.used()) == (t.frame, t.groups, t.used())
    back.gaps[7], back.align = b"\1" * 6, 4                                   # with `align` the gaps of a parsed tile are not used
    assert back.build() == d


def test_tiles_that_were_written_away_and_read_again_are_linked_like_any_other():
    graph, blocks = build_graph(elements()), []
    for again in (lambda tiles: tiles, lambda tiles: pickle.loads(pickle.dumps(tiles))):
        tiles = again(build_street_tiles(graph, GRID, TABLE, PLACE))
        link_street_tiles(tiles, {key: (5 + 32 * i) << 8 | 32 for i, key in enumerate(tiles)}, GRID)
        blocks.append([s.block() for s in tiles.values()])
    assert len(blocks[0]) > 1 and blocks[0] == blocks[1] and any(s.neighbour for s in tiles.values())


def test_a_ban_into_another_tile_and_a_closed_gate_travel_with_their_tiles():
    """Each tile goes through pickle alone, so nothing of it can hang on an object of its neighbour."""
    nodes = {1: (1900, 500), 2: (W - 20, 500), 3: (W + 20, 520), 4: (2200, 500), 5: (W - 20, 400), 6: (W + 20, 700)}
    ways = [(1, [1, 2], street("A")), (2, [2, 3], street("B")), (3, [3, 4], street("C")), (4, [5, 2], street("D")), (5, [3, 6], street("E"))]
    g, found = build_graph(elements(nodes, ways)), []
    for again in (lambda tile: tile, lambda tile: pickle.loads(pickle.dumps(tile))):
        tiles = build_street_tiles(g, GRID, TABLE, PLACE)
        place_rules(tiles, GRID, g.roads, [Ban(0, 2, 4, via=(1,)), Ban(4, 3, 3, via=(1,))], {2: lonlat(nodes[2])})
        assert {there for s in tiles[0, 0].tile.segs for there, _, _ in s.turns} == {(0, 0), (1, 0)}
        tiles = {key: again(tile) for key, tile in tiles.items()}
        ids = {key: (5 + 32 * i) << 8 | 32 for i, key in enumerate(tiles)}
        link_street_tiles(tiles, ids, GRID)
        found.append((turns(tiles, ids), [s.block() for s in tiles.values()]))
    assert found[0] == found[1] and {(1, 5, 1), (5, 4, 0), (1, 2, 3), (2, 1, 2)} <= set(found[0][0])
