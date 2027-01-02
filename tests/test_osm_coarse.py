"""carin/osm/coarse.py: street tiles -> the coarse road level 0x03, with made-up networks (no disc)."""
import pickle
import struct

import pytest

from carin.osm import coarse as level
from carin.osm.coarse import TOLERANCE, build_coarse, link_below, link_coarse_tiles
from carin.osm.graph import build_graph
from carin.osm.rules import INSIDE_JUNCTION, Ban, place_rules
from carin.osm.streets import TileGrid, build_street_tiles, link_street_tiles, step_metres
from carin.osm.thin import simpler
from carin.parser.cf1.tile00 import Tile00
from carin.serializer.database import NO_LEVEL
from tests.osm_fixture import GRID, PLACE, TABLE, elements

WIDE = TileGrid(GRID.x0, GRID.y0, 2 * GRID.side)                          # 2 x 2 coarse tiles; the edge between them is x = 8192, y = 8192
# steps from the corner; street tiles are 2048 x 1024 of them
NODES = {1: (100, 100), 2: (900, 200), 3: (1900, 150), 4: (3000, 160), 5: (900, 700), 6: (3000, 900), 7: (3900, 160), 8: (1900, 700)}
MAIN = {"highway": "primary", "name": "Main Street"}
SIDE = {"highway": "residential", "name": "Side Road"}


def network(ways, nodes=NODES, bans=(), closed=None, grid=WIDE):
    """(street tiles, coarse level, roads) of (way id, nodes, tags); a ban is (source way, node, target way, ways in between)."""
    graph = build_graph(elements({k: v for k, v in nodes.items() if any(k in w[1] for w in ways)}, ways))
    tiles = build_street_tiles(graph, grid, TABLE, PLACE)
    road = {r.way: i for i, r in enumerate(graph.roads)}
    placed = place_rules(tiles, grid, graph.roads, [Ban(road[a], n, road[b], tuple(road[w] for w in via)) for a, n, b, via in bans], closed or {})
    assert not placed.left_out
    return tiles, build_coarse(tiles, grid, TABLE), graph.roads


def linked(tiles, coarse, grid=WIDE):
    ids = {key: (100 + i) << 8 | 2 for i, key in enumerate(tiles)}
    coarse_ids = {key: (50 + i) << 8 | 1 for i, key in enumerate(coarse.tiles)}
    link_coarse_tiles(coarse, coarse_ids, ids, grid)
    link_below(coarse, coarse_ids, tiles, grid)
    link_street_tiles(tiles, ids, grid)
    return ids, coarse_ids


def ends(coarse, grid=WIDE):
    """(start, end) of every coarse segment in steps from the corner of the grid, in order."""
    side = coarse.side // 64
    return sorted(tuple((k[0] * side + n.u, k[1] * side + n.v) for n in (s.a, s.b)) for k, t in coarse.tiles.items() for s in t.tile.segs)


def only(coarse):
    (t,), = [t.tile.segs for t in coarse.tiles.values()]
    return t


def streets(tiles):
    return [s for t in tiles.values() for s in t.tile.segs]


def test_a_chain_of_streets_is_one_segment():
    """It passes the crossing with a side road and the edge of a street tile (x = 2048)."""
    tiles, coarse, _ = network([(1, [1, 2, 3, 4], MAIN), (2, [2, 5], SIDE)])
    s, main = only(coarse), sorted((s for s in streets(tiles) if s.raw[0x10] == 2), key=lambda s: s.u16(0x0E))
    assert len(main) == 3 and ends(coarse) == [(NODES[1], NODES[4])]
    assert s.u16(0x0C) == sum(m.u16(0x0C) for m in main)
    first = next(m for m in main if m.a.xy == NODES[1])
    last = next(m for m in main if m.b.xy == (3000 - 2048, 160))
    assert (s.raw[0x0E], s.raw[0x0F]) == (first.raw[0x0E], last.raw[0x0F])
    assert bytes(s.raw[0x0A:0x0C]) == bytes(first.raw[0x0A:0x0C]) and (s.raw[0x10], s.raw[0x11]) == (2, 0x20)
    assert {struct.unpack(">3H", p)[:2] for p in s.shape} <= {NODES[2], NODES[3], (2048, 152)} and len(s.raw) == 26


ONE_WAY = {**MAIN, "oneway": "yes", "highway": "primary_link"}


@pytest.mark.parametrize("ways, stops", [
    ([(1, [1, 2], MAIN), (2, [2, 3], {**MAIN, "highway": "trunk"})], [2]),                                       # class
    ([(1, [1, 2], {"highway": "motorway_link"}), (2, [2, 3], {"highway": "trunk"})], [2]),                       # built-up bit, form, slip role
    ([(1, [1, 2], {**MAIN, "highway": "primary_link"}), (2, [2, 3], ONE_WAY)], [2]),                             # direction
    ([(1, [1, 2], ONE_WAY), (2, [3, 2], ONE_WAY)], [2]),                                                         # two that meet head on
    ([(1, [1, 2], ONE_WAY), (2, [2, 3], ONE_WAY)], []),
    ([(1, [1, 2], MAIN), (2, [2, 3], {**MAIN, "name": "High Street"})], []),                                     # the name does not count
    ([(1, [1, 2], {"highway": "trunk"}), (2, [2, 3], {"highway": "trunk", "maxspeed": "60 mph"})], []),          # nor the speed
    ([(1, [1, 2, 3], MAIN), (2, [2, 5], {**MAIN, "name": "Third Street"})], [2]),                                # three roads
])
def test_where_a_chain_ends(ways, stops):
    _, coarse, _ = network(ways)
    found = {p for pair in ends(coarse) for p in pair}
    assert found - {NODES[1], NODES[3], NODES[5]} == {NODES[i] for i in stops}


def test_direction_is_seen_from_the_start_of_the_coarse_segment():
    """The ends of a segment are ordered by place: a street stored the other way round in the chain turns its one-way bits."""
    nodes = {1: (100, 100), 2: (900, 100), 3: (700, 600)}                                     # back to the west: 3 is before 2
    for way, bits in (([1, 2, 3], 0x10), ([3, 2, 1], 0x20)):
        tiles, coarse, _ = network([(1, way[:2], ONE_WAY), (2, way[1:], ONE_WAY)], nodes)
        assert {s.raw[0x0B] & 0x30 for s in streets(tiles)} == {0x10, 0x20}
        assert ends(coarse) == [(nodes[1], nodes[3])] and only(coarse).raw[0x0B] & 0x30 == bits


def test_a_chain_never_ends_where_it_starts():
    corners = {1: (100, 100), 2: (900, 100), 3: (900, 700), 4: (100, 700), 5: (100, 900)}
    ring = [(i, [i, i % 4 + 1], MAIN) for i in (1, 2, 3, 4)]
    for ways in (ring, ring + [(5, [4, 5], MAIN)]):                                           # without a node, and with one
        _, coarse, _ = network(ways, corners)
        assert all(a != b for a, b in ends(coarse)) and len(ends(coarse)) == len(ways) - 2
    assert len(coarse.nodes) == 3


def test_a_long_chain_is_cut(monkeypatch):
    monkeypatch.setattr(level, "MAX_LENGTH", 1000)
    _, coarse, _ = network([(1, [1, 2, 3, 4], MAIN), (2, [2, 5], SIDE), (3, [3, 8], SIDE)])
    lengths = [s.u16(0x0C) for t in coarse.tiles.values() for s in t.tile.segs]
    assert len(lengths) > 1 and max(lengths) <= 1000


def test_the_edge_of_a_coarse_tile_ends_a_chain():
    nodes = {1: (8000, 100), 2: (8400, 120)}
    tiles, coarse, _ = network([(1, [1, 2], MAIN)], nodes)
    assert set(coarse.tiles) == {(0, 0), (1, 0)} and [a[0] for a, _ in ends(coarse)] == [8000, 8192]
    _, coarse_ids = linked(tiles, coarse)
    west, east = coarse.tiles[0, 0].tile, coarse.tiles[1, 0].tile
    (a,), (b,) = west.nodes6, east.nodes6
    assert a.ext[:2] == (coarse_ids[1, 0], east.offsets()[2][id(b)]) and b.ext[:2] == (coarse_ids[0, 0], west.offsets()[2][id(a)])
    assert west.raw_sections[9] == [struct.pack(">IHH", coarse_ids[1, 0], 8192, 4096)]
    assert east.raw_sections[9] == [struct.pack(">IHH", coarse_ids[0, 0], 0, 4096)]


def test_node_flags_name_the_level():
    tiles, coarse, _ = network([(1, [1, 2, 3, 4], MAIN), (2, [2, 5], SIDE)])
    linked(tiles, coarse)
    street = {(k[0] * 2048 + n.u, k[1] * 1024 + n.v): n.flags for k, t in tiles.items() for n in t.tile.nodes5 + t.tile.nodes6}
    assert {p: f >> 14 for p, f in street.items()} == {NODES[1]: 2, NODES[4]: 2, NODES[2]: 3, NODES[5]: 3, (2048, 151): 3}
    assert {n.xy: n.flags for n in coarse.tiles[0, 0].tile.nodes5} == {p: street[p] for p in (NODES[1], NODES[4])}


def test_a_node_at_the_edge_of_a_street_tile_is_as_in_the_tile_that_comes_last():
    tiles, _, _ = network([(1, [1, 2], MAIN)], {1: (8000, 100), 2: (8400, 120)})
    for key, bit in (((3, 0), 0x100), ((4, 0), 0x200)):
        (node,) = [n for n in tiles[key].tile.nodes6 if n.u in (0, 2048) and key[0] * 2048 + n.u == 8192]
        node.flags = node.flags & ~0x300 | bit
    found = [n.flags & 0x300 for t in build_coarse(tiles, WIDE, TABLE).tiles.values() for n in t.tile.nodes6]
    assert found == [0x200, 0x200]


def test_links_between_the_levels():
    tiles, coarse, _ = network([(1, [1, 2, 3, 4], MAIN), (2, [4, 6], SIDE), (3, [6, 7], {**SIDE, "name": "Other Road"})])
    ids, coarse_ids = linked(tiles, coarse)
    cells = [struct.unpack(">I", r)[0] for r in coarse.tiles[0, 0].tile.raw_sections[8]]
    assert len(cells) == 64 and cells[0] == cells[8] == ids[0, 0] and cells[16] == cells[24] == ids[1, 0]      # 4 columns of 2 cells, 8 rows
    assert set(cells) == {0, ids[0, 0], ids[1, 0]} and [i for i, c in enumerate(cells) if c] == [0, 8, 16, 24]
    word = lambda t, at: struct.unpack_from(">I", t.block(), at)[0]
    for t in tiles.values():
        assert word(t, 0x58) == coarse_ids[0, 0] and [word(t, at) for at in (0x60, 0x64)] == [0, 0]            # those come from the constants
    east, north = step_metres(WIDE)
    assert abs(word(tiles[0, 0], 0x68) - ((2048 - 100) ** 2 * east ** 2 + (1024 - 100) ** 2 * north ** 2) ** 0.5) < 700
    top = coarse.tiles[0, 0]
    assert [word(top, at) for at in range(0x54, 0x74, 4)] == [0, 0, 65_536, NO_LEVEL, NO_LEVEL, NO_LEVEL, 0, 0x00010000]
    assert struct.unpack_from(">IHBB", top.block()) == (coarse_ids[0, 0], 3, 0, 0)


def test_what_is_built_reads_back():
    tiles, coarse, _ = network([(1, [1, 2, 3, 4], MAIN), (2, [2, 5], MAIN)])
    linked(tiles, coarse)
    data = coarse.tiles[0, 0].block()
    again = Tile00.parse(data, TABLE, 2048)
    assert again.coarse and again.build() == data and again.check() == [] and len(again.segs) == 3
    assert struct.unpack_from(">HH", data, 8 + 4 * 14) == (0, 0) and [len(again.passive[s]) for s in (0, 1, 2, 14)] == [2, 2, 2, 0]


# ------------------------------------------------------------------ bans
CROSS = [(1, [1, 2], MAIN), (2, [2, 3], {**MAIN, "name": "East Street"}), (3, [2, 5], {**MAIN, "name": "North Street"})]


def entries(coarse):
    """(owner's ends, end, target's ends, kind)"""
    at = lambda s: (s.a.xy, s.b.xy)
    return [(at(s), f & 1, at(coarse.tiles[there].tile.segs[i]), f & 2) for t in coarse.tiles.values() for s in t.tile.segs for there, i, f in s.turns]


def test_a_ban_is_repeated():
    _, coarse, _ = network(CROSS, bans=[(1, 2, 3, ())])
    assert entries(coarse) == [((NODES[1], NODES[2]), 1, (NODES[2], NODES[5]), 0)]


def test_a_ban_ends_a_chain_and_one_on_a_small_road_does_not():
    ways = [(1, [1, 2], MAIN), (2, [2, 3], MAIN), (3, [2, 5], SIDE)]
    _, coarse, _ = network(ways, bans=[(1, 2, 3, ())])
    assert entries(coarse) == [] and len(ends(coarse)) == 1
    lonlat = {e["id"]: (e["lon"], e["lat"]) for e in elements(NODES, []) if e["type"] == "node"}
    _, coarse, _ = network(ways, closed={2: lonlat[2]})                                       # a closed passage, both ways
    assert len(ends(coarse)) == 2 and sorted(e[1:2] + e[3:] for e in entries(coarse)) == [(0, 2), (1, 2)]


def test_a_ban_over_a_road_in_between():
    nodes = {1: (100, 100), 2: (900, 100), 3: (900, 130), 4: (100, 130), 5: (1500, 100), 6: (1500, 130)}
    ways = [(1, [1, 2], MAIN), (2, [2, 3], {**MAIN, "name": "Gap"}), (3, [3, 4], {**MAIN, "name": "Back Street"}),
            (4, [2, 5], MAIN), (5, [3, 6], {**MAIN, "name": "Back Street"})]
    _, coarse, _ = network(ways, nodes, bans=[(1, 2, 3, (2,))])
    assert entries(coarse) == [((nodes[1], nodes[2]), 1, (nodes[4], nodes[3]), 0)]
    assert [s.raw[0x11] for s in coarse.tiles[0, 0].tile.segs if s.a.xy == nodes[2] and s.b.xy == nodes[3]] == [INSIDE_JUNCTION]


def test_every_banned_target_gets_one_entry():
    """Two streets that are one segment of the level, each banned on its own way there, and a third one."""
    nodes = {1: (100, 100), 2: (900, 100), 3: (1000, 100), 4: (950, 130), 5: (900, 400)}
    ways = [(1, [1, 2], MAIN), (2, [2, 4], {**MAIN, "name": "First Part"}), (3, [4, 3], {**MAIN, "name": "Second Part"}), (4, [2, 3], {**MAIN, "name": "Gap"}),
            (5, [2, 5], {**MAIN, "name": "North Street"})]
    tiles, coarse, _ = network(ways, nodes, bans=[(1, 2, 2, ()), (1, 2, 3, (4,)), (1, 2, 5, ())])
    assert sum(len(s.turns) for s in streets(tiles)) == 3
    assert sorted(entries(coarse)) == [((nodes[1], nodes[2]), 1, (nodes[2], nodes[5]), 0), ((nodes[1], nodes[2]), 1, (nodes[2], nodes[3]), 0)]


def test_a_ban_into_the_next_coarse_tile():
    """The junction is right beside the edge, and the ban is on a road beyond the piece that leads over it."""
    nodes = {1: (8000, 100), 2: (8190, 100), 3: (8230, 100), 4: (8230, 400), 5: (8500, 100), 6: (8190, 400)}
    ways = [(1, [1, 2], MAIN), (2, [2, 3], {**MAIN, "name": "Gap"}),
            (3, [3, 4], {**MAIN, "name": "North Street"}), (4, [3, 5], MAIN), (5, [2, 6], MAIN)]
    tiles, coarse, _ = network(ways, nodes, bans=[(1, 2, 3, (2,))])
    _, coarse_ids = linked(tiles, coarse)
    (tile_id, offset, flag), = [x for s in coarse.tiles[0, 0].tile.segs for x in s.turns]
    east = coarse.tiles[1, 0].tile
    target = next(s for s in east.segs if east.offsets()[0][id(s)] == offset)
    assert (tile_id, flag) == (coarse_ids[1, 0], 1) and target.b.xy == (8230 - 8192, 400)


def test_tiles_that_travel_get_the_same_links():
    """Street tiles and level go through pickle, apart from each other, and the street tiles are finished one by one."""
    nodes = {1: (8000, 100), 2: (8190, 100), 3: (8230, 100), 4: (8230, 400), 5: (8500, 100), 6: (8190, 400)}
    ways = [(1, [1, 2], MAIN), (2, [2, 3], {**MAIN, "name": "Gap"}),
            (3, [3, 4], {**MAIN, "name": "North Street"}), (4, [3, 5], MAIN), (5, [2, 6], MAIN)]
    tiles, coarse, _ = network(ways, nodes, bans=[(1, 2, 3, (2,)), (1, 2, 5, ())])
    again = lambda thing: pickle.loads(pickle.dumps(thing))
    apart, level_apart = {key: again(t) for key, t in tiles.items()}, again(build_coarse(again(tiles), WIDE, TABLE))
    entries = [entry for t in coarse.tiles.values() for s in t.tile.segs for entry in s.turns]
    assert [there for there, _, _ in entries] == [(1, 0), (0, 0)] and entries[0][1] == entries[1][1]          # one index, in two tiles
    ids, coarse_ids = linked(tiles, coarse)
    link_coarse_tiles(level_apart, coarse_ids, ids, WIDE)
    level_apart = again(level_apart)
    for key, t in apart.items():
        link_below(level_apart, coarse_ids, {key: t}, WIDE)
    link_street_tiles(apart, ids, WIDE)
    assert len(tiles) > 1 and [t.block() for t in apart.values()] == [t.block() for t in tiles.values()]
    assert len(coarse.tiles) > 1 and [t.block() for t in level_apart.tiles.values()] == [t.block() for t in coarse.tiles.values()]


def test_the_tiles_come_in_any_order():
    """The cells of a map hand in their main roads one by one, and not in the order of the tiles of the whole map."""
    tiles, _, _ = network([(1, [1, 2], MAIN)], {1: (8000, 100), 2: (8400, 120)})
    for key, bit in (((3, 0), 0x100), ((4, 0), 0x200)):                                       # the same node, and the later tile has the word
        (node,) = [n for n in tiles[key].tile.nodes6 if n.u in (0, 2048) and key[0] * 2048 + n.u == 8192]
        node.flags = node.flags & ~0x300 | bit
    blocks = []
    for keys in (sorted(tiles), sorted(tiles, reverse=True)):
        main = level.MainStreets(WIDE)
        for key in keys:
            main.add({key: tiles[key]})
        blocks.append([t.block() for t in level.coarse_over(main, tiles, TABLE).tiles.values()])
    assert len(blocks[0]) == 2 and blocks[0] == blocks[1] == [t.block() for t in build_coarse(tiles, WIDE, TABLE).tiles.values()]


def test_a_street_tile_alone_gets_the_distance_to_a_level_that_is_in_others():
    """What `link_below` writes does not depend on which tiles it is given: the nearest node of the level is not in the last one."""
    ways = [(1, [1, 2, 3], MAIN), (2, [3, 4], SIDE), (3, [4, 7], SIDE)]
    (tiles, coarse, _), (alone, level_alone, _) = network(ways), network(ways)
    _, coarse_ids = linked(tiles, coarse)
    for key, tile in alone.items():
        link_below(level_alone, coarse_ids, {key: tile}, WIDE)
    away = lambda found: {key: struct.unpack_from(">I", t.tile.prolog, level.COARSE_AWAY) for key, t in found.items()}
    assert len(tiles) > 1 and not any(u // 2048 == 1 for u, _ in coarse.nodes) and away(alone) == away(tiles)


# ------------------------------------------------------------------ when there is none, and how large
def test_no_level_without_main_roads_or_in_pieces():
    tiles, coarse, _ = network([(1, [1, 2], SIDE)])
    assert not coarse.tiles and "classes 0 to 2" in coarse.left_out
    far = {**NODES, 11: (5000, 5000), 12: (6000, 5000)}
    tiles, coarse, _ = network([(1, [1, 2], MAIN), (2, [11, 12], MAIN), (3, [2, 11], SIDE)], far)
    assert not coarse.tiles and "only 50 %" in coarse.left_out
    before = [t.block() for t in tiles.values()]
    link_coarse_tiles(coarse, {}, {}, WIDE)
    link_below(coarse, {}, tiles, WIDE)
    assert [t.block() for t in tiles.values()] == before
    assert {n.flags >> 14 for t in tiles.values() for n in t.tile.nodes5 + t.tile.nodes6} == {3}


def test_large_tiles_are_made_smaller():
    nodes = {i: (300 + 900 * i, 150 + 40 * (i % 2)) for i in range(9)}
    tiles, coarse, _ = network([(1, list(nodes), MAIN)], nodes)
    whole = coarse.tiles[0, 0].size()
    coarse = build_coarse(tiles, WIDE, TABLE, limit=whole - 1)
    assert coarse.side == 262_144 and set(coarse.tiles) == {(0, 0), (1, 0)} and all(t.size() < whole for t in coarse.tiles.values())
    linked(tiles, coarse)
    assert [len(t.tile.raw_sections[8]) for t in coarse.tiles.values()] == [16, 16]
    tiles, coarse, _ = network([(1, list(nodes), MAIN)], nodes)
    assert build_coarse(tiles, WIDE, TABLE, limit=100).side == WIDE.width                    # not smaller than a street tile


def test_over_small_street_tiles_a_coarse_tile_has_no_more_cells():
    grid = TileGrid(WIDE.x0, WIDE.y0, WIDE.side, 16_384, 16_384)
    _, coarse, _ = network([(1, [1, 2], MAIN)], grid=grid)
    assert coarse.side == 16 * 16_384 and all(len(t.tile.raw_sections[8]) == 256 for t in coarse.tiles.values())


def test_points_that_say_little_are_dropped():
    line = [(0, 0), (100, 3), (200, 0), (300, 40), (400, 0)]
    assert simpler(line, (1.0, 1.0), TOLERANCE) == [(0, 0), (200, 0), (300, 40), (400, 0)]
