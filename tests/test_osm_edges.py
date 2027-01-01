"""Roads at the edges of tiles, in every shape that went wrong or could: one road per edge point, and the same ways through as in the
source (no disc, no OSM data).

The maps are made up of main roads, so they are on the coarse level 0x03 too. Each is laid over an edge of street tiles and over one of
coarse tiles. `ways_through` compares the map with the source: for any two nodes of the source the quickest way over the segments of the
tiles has the length of the quickest way over the roads, so no road is broken and none joins another where the two do not meet.
"""
import heapq
import math
from collections import Counter, defaultdict

import pytest

from carin.osm import coarse as level
from carin.osm.graph import build_graph
from carin.osm.rules import PHYSICAL, Ban, place_rules
from carin.osm.streets import Ends, TileGrid, build_street_tiles, step_metres
from tests.osm_fixture import PLACE, TABLE, elements
from tests.test_osm_coarse import WIDE, linked

W, H = WIDE.steps
EAST, NORTH = step_metres(WIDE)
MAIN = {"highway": "primary"}
ONE_WAY = {"highway": "trunk", "oneway": "yes"}
MOTORWAY, SLIP = {"highway": "motorway", "oneway": "yes"}, {"highway": "motorway_link", "oneway": "yes"}


def ring(u, v, radius, n=12):
    return [(u + radius * math.cos(2 * math.pi * k / n), v + radius * math.sin(2 * math.pi * k / n)) for k in range(n)]


AROUND = ring(0, 300, 14)
# points in steps from a corner of four tiles; the upright edge is u = 0, the level one v = 0. Points with the same numbers are one node.
SHAPES = {
    "slip road behind the edge": [([(-600, 200), (8, 300), (600, 340)], MOTORWAY), ([(-600, 100), (-300, 250), (8, 300)], SLIP)],
    "along the edge": [([(-300, 200), (0, 260), (0, 400), (0, 600), (-300, 700)], MAIN), ([(0, 400), (300, 410)], MAIN)],
    "weaving over the edge": [([(-300, 200), (1, 260), (-1, 262), (1, 264), (-1, 262), (1, 260.4), (300, 300)], MAIN)],
    "junction on the edge": [([(-300, 200), (0, 300)], MAIN), ([(0, 300), (300, 300)], MAIN), ([(-300, 300), (0, 300)], MAIN), ([(-300, 400), (0, 300)], MAIN),
                             ([(300, 400), (0, 300)], MAIN)],
    "junction on the corner": [([(-300, -200), (0, 0)], MAIN), ([(0, 0), (300, 200)], MAIN), ([(-300, 200), (0, 0)], MAIN), ([(300, -200), (0, 0)], MAIN)],
    "touches and turns back": [([(-300, 200), (4, 300), (-300, 400)], MAIN), ([(-300, 300), (5, 300)], MAIN), ([(-300, 200), (-300, 300)], MAIN)],
    "there and back": [([(-300, 300), (40, 300), (60, 310), (40, 300.3), (-300, 300.3)], MAIN)],
    "roundabout on the edge": [(AROUND + AROUND[:1], {**ONE_WAY, "junction": "roundabout"}), ([(-400, 300), AROUND[6]], MAIN), ([AROUND[0], (400, 300)], MAIN),
                               ([(-30, 700), AROUND[3]], MAIN), ([(-30, 100), AROUND[9]], MAIN)],
    "carriageways side by side": [([(-500, 100), (-400, 300), (400, 300), (500, 100)], ONE_WAY), ([(500, 100), (400, 300.3), (-400, 300.3), (-500, 100)], ONE_WAY),
                                  ([(-500, 50), (-500, 100)], MAIN)],
    "three crossings in a few steps": [([(-300, 300), (3, 300), (-3, 302), (300, 304)], MAIN), ([(-300, 200), (300, 400)], MAIN),
                                       ([(-300, 200), (-300, 300)], MAIN)],
    "bridge over the edge": [([(-300, 200), (300, 400)], MAIN), ([(-300, 400), (300, 200)], MAIN), ([(-300, 300), (300, 300)], MAIN),
                             ([(-300, 200), (-300, 300)], MAIN), ([(-300, 300), (-300, 400)], MAIN)],
}


def source(shape, corner):
    """(graph, OSM node by point) of a shape at the corner of four tiles."""
    points = {p: i for i, p in enumerate(dict.fromkeys(p for line, _ in shape for p in line), 1)}
    nodes = {i: (corner[0] + u, corner[1] + v) for (u, v), i in points.items()}
    return build_graph(elements(nodes, [(k, [points[p] for p in line], tags) for k, (line, tags) in enumerate(shape, 1)])), points


def metres(points):
    return sum(math.hypot((b[0] - a[0]) * EAST, (b[1] - a[1]) * NORTH) for a, b in zip(points, points[1:]))


def quickest(legs, start):
    """Metres from `start` to every point that can be driven to. `legs`: (from, to, metres, one-way bits of +0x0B)."""
    out = defaultdict(list)
    for a, b, length, bits in legs:
        out[a] += [(b, length)] * (bits in (0, 1))
        out[b] += [(a, length)] * (bits in (0, 2))
    best, todo = {}, [(0.0, start)]
    while todo:
        away, here = heapq.heappop(todo)
        if here not in best:
            best[here] = away
            for there, length in out[here]:
                heapq.heappush(todo, (away + length, there))
    return best


def legs_of(tiles, side):
    return [((i * side[0] + s.a.u, j * side[1] + s.a.v), (i * side[0] + s.b.u, j * side[1] + s.b.v), s.u16(0x0C), s.raw[0x0B] >> 4 & 3)
            for (i, j), t in tiles.items() for s in t.tile.segs]


def ways_through(graph, legs, among=None):
    """No road is broken, and no two roads meet that do not meet in the source."""
    ends = Ends(graph.roads, WIDE)
    at = {node: ends.point(node, p) for r in graph.roads for node, p in ((r.start, r.points[0]), (r.end, r.points[-1]))}
    inside = lambda lonlat: ends.point(0, lonlat)
    roads = [(at[r.start], at[r.end], metres([at[r.start], *map(inside, r.points[1:-1]), at[r.end]]), {0: 0, 1: 1, -1: 2}[r.oneway]) for r in graph.roads]
    points = set(at.values()) if among is None else among & set(at.values())
    assert len(points) > 1
    for start in points:
        then, now = quickest(roads, start), quickest(legs, start)
        assert {p for p in points if p in then} == {p for p in points if p in now}
        for p in points & set(then):
            assert abs(then[p] - now[p]) < 12, (start, p, then[p], now[p])


def one_road_per_edge_node(tiles):
    """One segment at every edge node, and it has no successor there. Returns how many edge nodes there are."""
    for t in tiles.values():
        ends = Counter(id(n) for s in t.tile.segs for n in (s.a, s.b))
        assert t.tile.check() == [] and all(ends[id(n)] == 1 for n in t.tile.nodes6)
        for n in t.tile.nodes6:
            assert (n.first.nxt_a if n.first.a is n else n.first.nxt_b) is None
    return sum(len(t.tile.nodes6) for t in tiles.values())


@pytest.mark.parametrize("corner", [(W, H), (4 * W, 8 * H)], ids=["street tiles", "coarse tiles"])
@pytest.mark.parametrize("shape", SHAPES)
def test_roads_at_an_edge(shape, corner):
    graph, _ = source(SHAPES[shape], corner)
    tiles = build_street_tiles(graph, WIDE, TABLE, PLACE)
    coarse = level.build_coarse(tiles, WIDE, TABLE)
    linked(tiles, coarse)                                                     # every edge node has its twin
    assert one_road_per_edge_node(tiles) >= 2
    ways_through(graph, legs_of(tiles, (W, H)))
    side = coarse.side // 64
    assert (one_road_per_edge_node(coarse.tiles) > 0) == (len(coarse.tiles) > 1) == (corner != (W, H))
    ways_through(graph, legs_of(coarse.tiles, (side, side)), {(i * side + n.u, j * side + n.v) for (i, j), t in coarse.tiles.items() for n in t.tile.nodes5})
    assert not any(n.flags & level.AT_EDGE for t in coarse.tiles.values() for n in t.tile.nodes5)


def test_what_sharing_an_edge_point_did():
    """Without the rule the two roads of a junction behind the edge, and two that only cross each other, have one edge node."""
    for shape in ("slip road behind the edge", "bridge over the edge"):
        tiles = build_street_tiles(source(SHAPES[shape], (W, H))[0], WIDE, TABLE, PLACE, shared_cuts=True)
        with pytest.raises(AssertionError):
            one_road_per_edge_node(tiles)


def test_a_chain_halved_at_the_edge_of_a_street_tile(monkeypatch):
    """Its node is an edge node in the street tiles and none in the coarse tile, and says so on both levels."""
    monkeypatch.setattr(level, "MAX_LENGTH", 1000)
    graph, _ = source([([(-900, 300), (900, 300)], MAIN)], (W, H))
    tiles = build_street_tiles(graph, WIDE, TABLE, PLACE)
    coarse = level.build_coarse(tiles, WIDE, TABLE)
    level.link_below(coarse, {key: 0x101 for key in coarse.tiles}, tiles, WIDE)
    nodes = {n.xy: n.flags for n in coarse.tiles[0, 0].tile.nodes5}
    assert nodes[W, H + 300] == 0x8500 and {n.flags for t in tiles.values() for n in t.tile.nodes6} == {0xA500}


# ------------------------------------------------------------------ nodes that fall on one grid point
# a street ends at a gate 0.4 steps beside the junction of a road on the other side of a wall
BESIDE = [([(100, 100), (200, 200.0)], MAIN), ([(200, 200), (300, 100)], MAIN), ([(200, 200), (210, 300)], MAIN), ([(200.4, 200), (400, 400)], MAIN),
          ([(200.4, 200), (100, 400)], MAIN)]


def test_two_nodes_on_one_grid_point_stay_two():
    graph, points = source(BESIDE, (0, 0))
    tiles = build_street_tiles(graph, WIDE, TABLE, PLACE)
    assert {(200, 200), (199, 200)} <= {n.xy for n in tiles[0, 0].tile.nodes5}
    ways_through(graph, legs_of(tiles, (W, H)))


def test_nodes_that_a_short_road_joins_become_one():
    """A road shorter than a grid step is no segment; what it joins must still meet."""
    graph, points = source(BESIDE + [([(200, 200), (200.4, 200)], MAIN)], (0, 0))
    ends = Ends(graph.roads, WIDE)
    assert ends.moved == {}
    tiles = build_street_tiles(graph, WIDE, TABLE, PLACE)
    assert len(tiles[0, 0].tile.segs) == 5 and [n.flags for n in tiles[0, 0].tile.nodes5 if n.xy == (200, 200)] == [0xD000]
    ways_through(graph, legs_of(tiles, (W, H)))


def test_a_node_moves_to_a_free_point_of_its_tile():
    graph, points = source([([(0, 300), (300, 300 + 10 * k)], MAIN) if not k else ([(0.1 * k, 300), (300, 300 + 10 * k)], MAIN) for k in range(4)], (W, H))
    found = [Ends(graph.roads, WIDE).point(node, r.points[0]) for r in graph.roads for node in [r.start]]
    assert len(set(found)) == 4 and found[0] == (W + 1, H + 300) and all(W < u < W + 3 and abs(v - H - 300) < 2 for u, v in found)
    assert one_road_per_edge_node(build_street_tiles(graph, WIDE, TABLE, PLACE)) == 0


def test_many_nodes_on_one_grid_point():
    """More than the eight points around it can take."""
    graph, _ = source([([(200 + 0.01 * k, 200), (300, 210 + 10 * k)], MAIN) for k in range(12)], (0, 0))
    assert len({n.xy for n in build_street_tiles(graph, WIDE, TABLE, PLACE)[0, 0].tile.nodes5}) == 24


def test_rules_follow_a_node_that_moved():
    graph, points = source(BESIDE, (0, 0))
    node = points[200.4, 200]
    ways = {r.way: i for i, r in enumerate(graph.roads)}
    tiles = build_street_tiles(graph, WIDE, TABLE, PLACE)
    position = graph.roads[ways[4]].points[0]
    placed = place_rules(tiles, WIDE, graph.roads, [Ban(ways[1], points[200, 200], ways[2])], {node: position})
    assert placed.left_out == ()
    turns = [(s.turns, s.a.xy, s.b.xy) for s in tiles[0, 0].tile.segs if s.turns]
    assert len(turns) == 3 and sum(t[0][0][2] & PHYSICAL == PHYSICAL for t in turns) == 2
    assert all((199, 200) in t[1:] for t in turns if t[0][0][2] & PHYSICAL)

    tiles = build_street_tiles(graph, WIDE, TABLE, PLACE)                     # a ban whose two roads meet there
    assert place_rules(tiles, WIDE, graph.roads, [Ban(ways[4], node, ways[5])], {}).left_out == ()
    (owner,) = [s for s in tiles[0, 0].tile.segs if s.turns]
    target = tiles[0, 0].tile.segs[owner.turns[0][1]]
    assert (199, 200) in (owner.a.xy, owner.b.xy) and (199, 200) in (target.a.xy, target.b.xy)


def test_the_length_of_a_step_is_that_of_its_row():
    """On a tall map a step in x is shorter in the north, so one length for all tiles gave distances that were 2 % off and more."""
    tall = TileGrid(WIDE.x0, WIDE.y0, 1 << 23)
    rows = tall.side // tall.height
    (south, high), (north, same), middle = step_metres(tall, 0), step_metres(tall, rows - 1), step_metres(tall)
    assert south > 1.015 * middle[0] > 1.03 * north and high == same == middle[1]
    node = (0, (rows - 1) * tall.steps[1])                                    # of the coarse level, on the south-west corner of the tile
    w, h = tall.steps
    assert level._away((0, rows - 1), {(0, rows - 1): [node]}, tall) == round(math.hypot(w * north, h * high))
