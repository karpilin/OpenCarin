"""Fewer shape points on roads: what goes, what stays, and that nothing but the shape points of the tiles changes (no disc, no OSM data)."""
import hashlib
import math
import random
import struct

import pytest

from carin.osm.coarse import build_coarse
from carin.osm.disc import build_database
from carin.osm.graph import build_graph
from carin.osm.numbers import Address, nearest_on
from carin.osm.streets import STEP, build_street_tiles, step_metres
from carin.osm.thin import _farthest, thinned_net, RING_TOLERANCE, ROAD_TOLERANCE, Whole, simpler, thinned
from tests.osm_fixture import GRID, PLACE, TABLE, elements, lonlat
from tests.poi_fixture import poi_on, with_poi_blocks
from tests.test_small_disc import made_up_constants

ONE = (1.0, 1.0)                                       # a step is a metre
BEND = [(0, 0), (40, 2), (80, 3), (120, 2), (160, 0)]  # at most 3 m off the straight line


def thin(*lines, tolerance=5.0, **more):
    return thinned([Whole(line, tolerance, **more) for line in lines], ONE)


# ------------------------------------------------------------------ lines
def test_a_straight_road_needs_no_points():
    assert thin([(i, 0) for i in range(0, 200, 10)]) == [[(0, 0), (190, 0)]]
    assert thin(BEND) == [[(0, 0), (160, 0)]] and thin(BEND, tolerance=2.0) == [[(0, 0), (80, 3), (160, 0)]]
    assert thin(BEND, tolerance=0) == [BEND]


@pytest.mark.parametrize("tolerance", [1.0, 2.0, 5.0])
def test_no_point_is_farther_from_the_line_than_the_tolerance(tolerance):
    road = [(4 * i, round(25 * math.sin(i / 6) + 3 * math.sin(i))) for i in range(100)]
    left, = thin(road, tolerance=tolerance)
    assert left[0] == road[0] and left[-1] == road[-1] and len(left) < len(road) and left == [p for p in road if p in left]
    assert max(nearest_on(p, left)[0] for p in road) <= tolerance
    assert simpler(road, (2.0, 2.0), tolerance) != left                    # metres count, not steps


def test_a_road_does_not_cross_a_neighbour():
    """The second road ends 1 m inside the bend of the first one, which would be drawn beyond that end."""
    neighbour = [(80, 2), (80, -60)]
    left, other = thin(BEND, neighbour)
    assert (80, 3) in left and other == neighbour
    assert thin(BEND, [(80, -2), (80, -60)])[0] == [(0, 0), (160, 0)]      # one that ends before the new line does not matter


def test_two_roads_between_the_same_junctions_stay_two():
    up, down = BEND, [(x, -y) for x, y in BEND]
    assert thin(up, down[::-1], tolerance=2.0)[0] != thin(down)[0]
    left = thin(up, down[::-1])
    assert set(left[0]) != set(left[1])


def test_a_road_does_not_meet_itself():
    hook = [(0, 0), (100, 0), (100, 30), (50, 30), (50, 3), (48, 3), (48, 28)]
    left, = thin(hook, tolerance=3.5)
    legs = list(zip(left, left[1:]))
    assert (100, 0) in left and all(b[1] >= 3 for a, b in legs[2:])


def test_a_line_that_would_cross_itself_keeps_its_points():
    knot = [(16, 5), (2, 7), (20, 1), (24, 2), (16, 6), (10, 7)]
    assert simpler(knot, ONE, 3.0) == [(16, 5), (2, 7), (24, 2), (10, 7)]                   # the last leg runs over the first one
    assert thin(knot, tolerance=3.0) == [knot]


def test_under_the_least_tolerance_every_point_stays():
    """The third point has to stay for the point of interest beside it: that takes a tolerance under 0.35 m, and then the second one, 0.1 m off
    the line, stays too."""
    step, road = (0.1, 0.1), [(0, 0), (200, 1), (400, 4), (600, 0)]
    assert thinned([Whole(road, 5.0)], step) == [[(0, 0), (600, 0)]] and simpler(road, step, 5.0 / 16) == [(0, 0), (400, 4), (600, 0)]
    assert thinned([Whole(road, 5.0, beside=[(400, 2)])], step) == [road]


def test_the_roads_at_a_junction_keep_their_order():
    """The first road leaves above the second one and bends down to run below its direction; the straight lines have the other order."""
    first, second, third = [(0, 0), (20, 4), (100, -3)], [(0, 0), (30, 1)], [(0, 0), (-50, 0)]
    assert thin(first, third)[0] == [(0, 0), (100, -3)]
    assert thin(first, second, third)[0] == first


def test_a_point_of_interest_stays_on_its_side():
    assert thin(BEND, beside=[(80, 5)]) == [[(0, 0), (160, 0)]]
    left, = thin(BEND, beside=[(80, 1)])                                   # right of the road, left of the straight line
    assert (80, 3) in left
    assert thin(BEND[::-1], beside=[(80, 3)])[0] == thin(BEND, beside=[(80, 3)])[0][::-1] != [(160, 0), (0, 0)]        # on the road


# ------------------------------------------------------------------ tiles
def winding(a, b, wide=14, waves=2, n=60):
    """Points from a to b, a few steps apart."""
    (ax, ay), (bx, by) = a, b
    far = math.hypot(bx - ax, by - ay)
    return [(ax + (bx - ax) * i / n - (by - ay) / far * wide * math.sin(2 * math.pi * waves * i / n),
             ay + (by - ay) * i / n + (bx - ax) / far * wide * math.sin(2 * math.pi * waves * i / n)) for i in range(n + 1)]


def network():
    """Winding streets with an edge of the tiles in them, a main road and a roundabout."""
    nodes, ways = {}, []

    def line(way, start, end, points, **tags):
        ids = [start, *(1000 * way + i for i in range(1, len(points) - 1)), end]
        nodes.update((i, p) for i, p in zip(ids, points))
        ways.append((way, ids, tags))
    corners = {1: (100.0, 100.0), 2: (1000.0, 300.0), 3: (2500.0, 250.0), 4: (900.0, 900.0), 5: (2600.0, 900.0)}
    line(10, 1, 2, winding(corners[1], corners[2]), highway="residential", name="Bend Road")
    line(11, 2, 3, winding(corners[2], corners[3], waves=5, n=150), highway="primary", name="Main Street", ref="A1")
    line(12, 2, 4, winding(corners[2], corners[4]), highway="residential", name="Side Road", oneway="yes")
    line(13, 4, 5, winding(corners[4], corners[5], waves=4), highway="primary", name="High Street")
    line(14, 3, 5, winding(corners[3], corners[5]), highway="primary", name="High Street")
    ring = [(900 + 40 * math.sin(2 * math.pi * i / 24), 940 - 25 * math.cos(2 * math.pi * i / 24)) for i in range(24)]
    ids = [4 if i == 0 else 2000 + i for i in range(24)]
    nodes.update(zip(ids, [corners[4], *ring[1:]]))
    ways.append((15, [*ids, 4], {"highway": "residential", "junction": "roundabout", "name": "Ring"}))
    return elements(nodes, ways)


HOUSES = [Address("Bend Road", 2 * n + 1, *lonlat((100 + 30 * n, 130 + 7 * n))) for n in range(28)]


def tiles_of(tolerance, **more):
    return build_street_tiles(build_graph(network()), GRID, TABLE, PLACE, addresses=HOUSES, road_tolerance=tolerance, **more)


def points_of(tiles):
    return sum(len(s.shape) for t in tiles.values() for s in t.tile.segs)


def test_only_shape_points_change():
    full, thinner = tiles_of(0), tiles_of(ROAD_TOLERANCE)
    assert full.keys() == thinner.keys() and points_of(thinner) < points_of(full) / 3
    for key, t in thinner.items():
        was = full[key]
        assert (t.labels, t.roads, t.numbers, t.lines) == (was.labels, was.roads, was.numbers, was.lines)
        assert [(n.xy, n.flags) for n in t.tile.nodes5 + t.tile.nodes6] == [(n.xy, n.flags) for n in was.tile.nodes5 + was.tile.nodes6]
        for s, w, line in zip(t.tile.segs, was.tile.segs, t.lines):
            assert (bytes(s.raw), s.a.xy, s.b.xy) == (bytes(w.raw), w.a.xy, w.b.xy)            # length and bearings are among the bytes
            shape = [struct.unpack_from(">HH", p) for p in s.shape]
            assert shape == [p for p in line if p in shape] and tuple(line) == (w.a.xy, *(struct.unpack_from(">HH", p) for p in w.shape), w.b.xy)
    assert any(n.scheme for t in thinner.values() for n in t.numbers)


def test_a_roundabout_stays_round():
    east, north = step_metres(GRID)
    metres = lambda line: [(u * east, v * north) for u, v in line]
    off = {}
    for street in tiles_of(8.0).values():
        for s, road, line in zip(street.tile.segs, street.roads, street.lines):
            drawn = metres([s.a.xy, *(struct.unpack_from(">HH", p) for p in s.shape), s.b.xy])
            off[road.roundabout] = max(off.get(road.roundabout, 0), *(nearest_on(p, drawn)[0] for p in metres(line)))
    assert 0 < off[True] <= RING_TOLERANCE < 4 < off[False] <= 8


def test_the_coarse_level_has_the_points_of_the_full_roads():
    def level(tolerance):
        return [t.block() for t in build_coarse(tiles_of(tolerance), GRID, TABLE).tiles.values()]
    assert level(8.0) == level(0) != []


def test_points_of_interest_keep_their_place_and_side():
    """They lie 3 steps beside a road that moves by up to 8 m elsewhere."""
    class Data:
        graph = build_graph(network())
    pois = [poi_on(Data, 10, 57, f"inn {i}", round(u), round(v) + side, source=f"n{i}")
            for i, (u, v) in enumerate(winding((100.0, 100.0), (1000.0, 300.0))[4:56:4]) for side in ((-3, 3)[i % 2],)]
    constants = with_poi_blocks(made_up_constants())
    full, thinner = (build_database(Data.graph, constants, PLACE, grid=GRID, pois=pois, road_tolerance=m) for m in (0, 8.0))
    assert full.pois == thinner.pois and {p.side for p in full.pois} == {0, 1}
    metres = tuple(v / STEP for v in step_metres(GRID))
    assert len(full.pois) == 13
    for p in thinner.pois:
        street = thinner.tiles[p.tile]
        s = street.tile.segs[list(street.tile.offsets()[0].values()).index(p.segment)]
        x0, y0 = GRID.box(p.tile)[:2]
        line = [((x0 + STEP * u - GRID.x0) * metres[0], (y0 + STEP * v - GRID.y0) * metres[1])
                for u, v in (s.a.xy, *(struct.unpack_from(">HH", q) for q in s.shape), s.b.xy)]
        assert nearest_on(((p.x - GRID.x0) * metres[0], (p.y - GRID.y0) * metres[1]), line)[2] == (p.side == 0)


def digest(tolerance):
    built = build_database(build_graph(network()), made_up_constants(), PLACE, grid=GRID, addresses=HOUSES, coarse_level=True, road_tolerance=tolerance)
    return hashlib.sha256(built.data).hexdigest()[:16]


def test_without_a_tolerance_the_bytes_are_those_of_the_first_maps():
    """The digest was taken from the code that kept every point (commit 489aaf8), 7929ff8f1055bace. It changed twice since: by
    the word of the closing segment record of the coarse tiles (`Tile00.build`), and by 1 or 2 m in the distance to the coarse level at +0x68 of two street
    tiles, which is measured at the latitude of the tile now (`step_metres`)."""
    assert digest(0) == "717b5c7177960d39" != digest(ROAD_TOLERANCE)


# ------------------------------------------------------------------ the far scales
def far(*lines, tolerance=100.0, step=(1.0, 1.0)):
    return thinned_net([[(int(x), int(y)) for x, y in line] for line in lines], step, tolerance)


def test_far_lines_keep_ends_and_junctions():
    wavy = [(x, 40 * (x // 100 % 2)) for x in range(0, 2001, 100)]
    assert far(wavy) == [[wavy[0], wavy[-1]]]
    side, crossing = [(500, 40), (500, 900)], [(1100, -500), (1100, 40), (1100, 700)]
    assert far(wavy, side, crossing) == [[(0, 0), (500, 40), (1100, 40), (2000, 0)], side, crossing]
    assert far(wavy[:10], wavy[9:]) == [[(0, 0), (900, 40)], [(900, 40), (2000, 0)]]              # two lines end to end


@pytest.mark.parametrize("tolerance", (20, 60, 150))
def test_no_point_of_a_far_line_is_farther_away_than_the_tolerance(tolerance):
    rng, step = random.Random(5), (0.5, 0.8)
    line, at = [], [0, 0]
    for _ in range(300):
        at = [at[0] + rng.randint(5, 90), at[1] + rng.randint(-90, 90)]
        line.append(tuple(at))
    side = [line[100], (line[100][0], 5000)]
    fewer, _ = far(line, side, tolerance=tolerance, step=step)
    assert set(fewer) < set(line) and line[100] in fewer and fewer[0] == line[0] and fewer[-1] == line[-1] and len(fewer) < 200
    for a, b in zip(fewer, fewer[1:]):
        part = line[line.index(a):line.index(b) + 1]
        assert _farthest(part, step)[0] <= tolerance


def circle(n=24, r=30):
    at = [(1000 + round(r * math.cos(math.tau * i / n)), 1000 + round(r * math.sin(math.tau * i / n))) for i in range(n)]
    return [*at, at[0]]


def test_a_roundabout_stays_a_ring():
    """Of 60 m across, where 100 m would be left out: alone, with one road, with two and with three."""
    ring = circle()
    size = lambda line: abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(line, line[1:]))) / 2
    roads = [[ring[0], (2000, 1000)], [ring[12], (0, 1000)], [ring[18], (1000, 0)]]
    for n in range(4):
        fewer, *others = far(ring, *roads[:n])
        assert fewer[0] == fewer[-1] and len(set(fewer)) == len(fewer) - 1 >= 3 and size(fewer) > 800, n
        assert others == roads[:n] and {r[0] for r in others} <= set(fewer)
    halves = far(ring[:13], ring[12:], *roads[:2])                                                # the same as two lines
    assert size(halves[0] + halves[1][1:]) > 800 and len(halves[0]) + len(halves[1]) == 5
