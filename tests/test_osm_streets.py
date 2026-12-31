"""OpenStreetMap ways -> road graph -> street tiles, on a made-up network (no disc, no OSM data)."""
import struct

import pytest

from carin.osm.graph import build_graph, drivable, maxspeed_mph, oneway
from carin.osm.streets import (MAX_SHAPE, SMALLEST_ROOT, STEP, _cut, _open_parts, attributes, build_street_tiles, cut_off_streets,
                               disc_text, grid_for, link_street_tiles, street_runs)
from carin.parser.cf1.tile00 import Node, Seg, Tile00
from carin.parser.geometry import road_segments
from carin.parser.iso import to_carin, to_wgs84
from tests.osm_fixture import GRID, PLACE, TABLE, elements

W, H = GRID.steps


def linked(graph, **kw):
    tiles = build_street_tiles(graph, GRID, TABLE, PLACE, **kw)
    ids, sector = {}, 5
    for key, s in tiles.items():
        n = -(-s.size() // 2048)
        ids[key] = sector << 8 | n
        sector += n
    link_street_tiles(tiles, ids, GRID)
    return tiles, ids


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
    assert [maxspeed_mph(v) for v in ("30 mph", "48", "national", None)] == [30, 30, None, None]


def test_incomplete_extract_is_an_error():
    with pytest.raises(ValueError, match="node 99"):
        build_graph(elements(ways=[(1, [1, 99], {"highway": "road"})]))


# ------------------------------------------------------------------ cutting
def test_cut_at_a_tile_edge_shares_the_point():
    parts = list(_cut([(2000, 100), (2100, 200)], (W, H)))
    assert parts == [((0, 0), [(2000, 100), (2048, 148)]), ((1, 0), [(2048, 148), (2100, 200)])]


@pytest.mark.parametrize("a, b", [((2040, 1016), (2056, 1032)), ((2056, 1032), (2040, 1016)), ((2040, 1032), (2056, 1016)),
                                  ((2047, 1023), (2049, 1025)), ((100, 100), (6000, 3500)), ((1, 1), (3, 3 * H + 5))])
def test_cut_stays_inside_the_tiles_also_at_a_corner(a, b):
    parts = list(_cut([a, b], (W, H)))
    assert parts[0][1][0] == a and parts[-1][1][-1] == b
    for (key, run), (nxt, following) in zip(parts, parts[1:]):
        assert run[-1] == following[0] and abs(key[0] - nxt[0]) + abs(key[1] - nxt[1]) == 1
    for (i, j), run in parts:
        assert all(i * W <= u <= (i + 1) * W and j * H <= v <= (j + 1) * H for u, v in run)
        assert not any(u % W == 0 and v % H == 0 for u, v in run)


def test_loops_and_long_lines_are_split():
    loop = [(0, 0), (5, 0), (9, 9), (0, 5), (0, 0)]
    parts = _open_parts(loop)
    assert [p[0] for p in parts] + [parts[-1][-1]] == [(0, 0), (9, 9), (0, 0)]
    long = [(i, i % 7) for i in range(1000)]
    parts = _open_parts(long)
    assert all(len(p) <= MAX_SHAPE + 2 for p in parts) and sum(len(p) - 1 for p in parts) == 999
    assert _open_parts([(1, 1), (1, 1)]) == []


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
        runs = street_runs(s.tile)
        assert len({r.name for r in runs}) == len(runs)
        text = [s.tile.text(r[0][1]) for r in s.tile.passive[2][2:-1]]
        assert text == sorted(text) and {r.name for r in runs} == set(text)
        assert all(r[2] for r in s.tile.passive[2])                          # every street record names its region record
    left = {r.name: r for r in street_runs(tiles[0, 0].tile)}
    assert set(left) == {"apple lane", "main street", "ring close", "zebra road"} and left["zebra road"].count == 3
    named = [x for x in tiles[1, 1].tile.segs if x.name != 1]
    assert named == [] and tiles[1, 1].tile.segs                             # the unnamed road keeps the record with the place


def test_section_2_ends_with_a_closing_record():
    tiles, _ = linked(build_graph(elements()))
    for s in tiles.values():                                                 # (1, 1) has no named street
        t = Tile00.parse(s.block(), TABLE, 2048)
        *streets, last = t.passive[2][1:]
        assert last == [0, 0, ("S", 1, 0), ("S", 14, len(t.passive[14])), 4]
        assert [b[3][2] - a[3][2] for a, b in zip(streets, streets[1:] + [last])] == [bool(r[0]) for r in streets]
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
    nodes[1] = nodes[3] = (2000, 500)                                        # there and back over the same edge point
    tiles, _ = linked(build_graph(elements(nodes, [(1, [1, 2, 3], {"highway": "residential"})])))
    assert [len(tiles[k].tile.nodes6) for k in ((0, 0), (1, 0))] == [1, 1]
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
    ways += [(4, [2, 4], {"highway": "residential"}), (5, [7, 8], {"highway": "residential"})]     # both cross the edge at one point
    found = flags(linked(build_graph(elements(nodes, ways)))[0][0, 0].tile)
    assert found[500, 500] == 0xD000 and found[W, 500] == 0xF000


def test_neighbours_and_where_they_lie():
    tiles, ids = linked(build_graph(elements()))
    near = lambda key: [struct.unpack(">IHH", r) for r in tiles[key].tile.raw_sections[9]]
    assert near((0, 0)) == [(ids[1, 0], W, H // 2)]
    assert near((1, 0)) == [(ids[0, 0], 0, H // 2), (ids[1, 1], W // 2, H)]
    assert near((1, 1)) == [(ids[1, 0], W // 2, 0)]


@pytest.mark.parametrize("highway, stored", [("motorway_link", (1, 0x16, 1, 1)), ("trunk_link", (2, 0x96, 8, 1)),
                                             ("motorway", (0, 0x1F, 0, 0)), ("trunk", (1, 0x90, 12, 0))])
def test_slip_roads(highway, stored):
    (s,) = linked(build_graph(elements(ways=[(1, [1, 11], {"highway": highway, "oneway": "no"})])))[0][0, 0].tile.segs
    assert (s.raw[0x10], s.raw[0x0A], s.raw[0x0B], s.raw[0x18]) == stored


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
    assert cut_off_streets(linked(build_graph(elements()))[0], GRID) == {}


def test_attributes_and_names():
    road = build_graph(elements(ways=[(1, [1, 2], {"highway": "trunk", "oneway": "yes", "maxspeed": "50 mph",
                                                   "bridge": "yes"})])).roads[0]
    assert attributes(road) == (1, 0x96, 4, 0x20, 0x1882)
    road = build_graph(elements(ways=[(1, [1, 2], {"highway": "residential", "junction": "roundabout"})])).roads[0]
    assert attributes(road) == (4, 0x8B, 12, 0x26, 0x1080)
    assert disc_text("Église ŴYE") == "église wye" and disc_text("東") == "?"
    assert disc_text("St George\u2019s Rd \u2013 \u201cA\u201d") == "st george's rd - \"a\"" and disc_text("\u2122 Road") == "tm road"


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
