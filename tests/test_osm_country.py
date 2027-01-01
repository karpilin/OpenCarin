"""A map in cells against the same map in one piece (no disc, no OSM data). The map has four cells of 2 x 4 street tiles, and everything on it lies where they meet.

Positions are in grid steps from the south-west corner; the cells meet at x = 4096 and y = 4096. A step is about 0.8 m x 1.3 m, so the margin of 2,000 m
reaches into the next cell and not through it."""
import json
import os
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import replace
from itertools import chain
from math import cos, radians
from pathlib import Path

import pytest

pytest.importorskip("osmium")
pytest.importorskip("numpy")
pytest.importorskip("tomllib")

from carin.osm import cells as cell_files, country, streets  # noqa: E402
from carin.osm.cells import counts_of, load_table, load_tables  # noqa: E402
from carin.osm import pbf  # noqa: E402
from carin.osm.coarse import build_coarse  # noqa: E402
from carin.osm.country import Job, Source, cell_folder, load_job, load_shared, program, run_cell, start  # noqa: E402
from carin.osm.disc import CellTiles, TownShare, cell_tiles, join_tiles, town_centre, town_lists  # noqa: E402
from carin.osm.extract import read_extract  # noqa: E402
from carin.osm.pbf import pbf_elements  # noqa: E402
from carin.osm.pois import TABLE, read_poi_table  # noqa: E402
from carin.osm.rules import Ban, place_rules  # noqa: E402
from carin.osm.streets import STEP, CentreRoad, StreetTile, TileGrid, TileTooLarge, cut_off_streets  # noqa: E402
from carin.parser.cf1.tile00 import Tile00  # noqa: E402
from carin.parser.iso import to_wgs84  # noqa: E402
from tests.osm_fixture import GRID, PLACE, elements, lonlat  # noqa: E402
from tests.poi_fixture import with_poi_blocks  # noqa: E402
from tests.test_build_osm_disc import CD_CATEGORIES  # noqa: E402
from tests.test_osm_pbf import written  # noqa: E402
from tests.test_small_disc import made_up_constants  # noqa: E402
from tools import build_osm_country as tool  # noqa: E402

CELL = GRID.side // 2
WEST_SOUTH, EAST_NORTH = to_wgs84(GRID.x0 + STEP, GRID.y0 + STEP), to_wgs84(GRID.x0 + GRID.side - STEP, GRID.y0 + GRID.side - STEP)
BOX = (*WEST_SOUTH, *EAST_NORTH)
NAMES = ["0_0", "0_1", "1_0", "1_1"]
HOME = {"highway": "residential"}

NODES = {
    # houses and a point of interest beyond the border: of Edge Street, which ends before it
    1: (2900, 700), 2: (4080, 700),
    # a ban over a road across the border, from way 3 over way 4 into way 5
    3: (3900, 1200), 4: (4085, 1200), 5: (4110, 1200), 6: (4300, 1150), 7: (4110, 1400),
    # a gate at the border: whether it closes depends on the ways around it, far on both sides
    8: (3900, 2000), 9: (4090, 2000), 10: (4300, 2000), 11: (900, 2000), 12: (900, 3900), 13: (7300, 3900), 14: (7300, 2000),
    # a street in two cells
    15: (2700, 2500), 16: (5300, 2500),
    # three roads that cross the border at one point and do not meet
    17: (3896, 3000), 18: (4296, 3000), 19: (3896, 3200), 20: (4296, 2800), 21: (3896, 2800), 22: (4296, 3200),
    # a road through the corner of the cells
    23: (3796, 3796), 24: (4396, 4396),
    # a main road along the border, and one that it meets
    25: (4092, 4800), 26: (4099, 5400), 27: (4093, 6000), 28: (4096, 6600), 29: (4096, 7100), 30: (1500, 6000), 31: (7000, 6000),
    # two streets beside the two parts of a university
    32: (1900, 3400), 33: (2400, 3400), 34: (5900, 3410), 35: (6500, 3410),
    # a pedestrian street across the border
    36: (4000, 700), 37: (4200, 900),
    # a road that leaves the map, and one beyond its edge that the whole map has not
    38: (-1500, 700), 39: (-500, 700), 40: (300, 500)}
WAYS = [
    (1, [1, 36, 2], {**HOME, "name": "Edge Street"}), (2, [2, 4], {**HOME, "name": "Edge Street"}),
    (3, [3, 4], {**HOME, "name": "Ban Street"}), (4, [4, 5], {**HOME, "name": "Between"}), (5, [5, 6], {**HOME, "name": "Ban Street"}), (6, [5, 7], {**HOME, "name": "Way Out"}),
    (7, [8, 9, 10], {**HOME, "name": "Gate Street"}), (8, [8, 11, 12, 13, 14, 10], {"highway": "secondary", "name": "Ring Road", "ref": "B22"}),
    (9, [15, 16], {**HOME, "name": "Long Street"}), (10, [3, 8, 15], {"highway": "service"}), (11, [16, 10, 6], {"highway": "tertiary", "name": "East Lane", "maxspeed": "20 mph"}),
    (12, [17, 18], {**HOME, "name": "First Bridge"}), (13, [19, 20], {**HOME, "name": "Second Bridge"}), (14, [21, 22], {**HOME, "name": "Third Bridge"}),
    (15, [23, 24], {"highway": "unclassified", "name": "Corner Road"}),
    (16, [25, 26, 27, 28, 29], {"highway": "primary", "name": "Border Road", "ref": "A1"}), (17, [30, 27, 31], {"highway": "trunk", "name": "Cross Road", "ref": "A2"}),
    (18, [32, 33], {**HOME, "name": "Old Site Road"}), (19, [34, 35], {**HOME, "name": "New Site Road"}),
    (20, [36, 37], {"highway": "pedestrian", "name": "Short Walk"}), (21, [38, 39], {**HOME, "name": "Not Here"}), (22, [39, 40], {**HOME, "name": "Way In"})]


def node(i, x, y, **tags):
    lon, lat = lonlat((x, y))
    return {"type": "node", "id": i, "lon": lon, "lat": lat, "tags": {k.replace("__", ":"): v for k, v in tags.items()}}


def ring(first, way, x, y, side, **tags):
    corners = [(x, y), (x + side, y), (x + side, y + side), (x, y + side)]
    ids = [first + k for k in range(4)]
    return [*(node(i, *at) for i, at in zip(ids, corners)), {"type": "way", "id": way, "nodes": [*ids, first], "tags": tags}]


def relation(i, members, **tags):
    return {"type": "relation", "id": i, "tags": tags, "members": [{"type": kind, "ref": ref, "role": role} for kind, ref, role in members]}


def invented():
    found = [{"tags": {}, **e} for e in elements({i: at for i, at in NODES.items() if i != 9}, WAYS)] + [node(9, *NODES[9], barrier="gate")]
    found += [node(100 + k, 3990 + 30 * k, 708, addr__street="Edge Street", addr__housenumber=str(2 * k + 1), addr__city="Testham") for k in range(5)]
    found += [node(110 + k, 3000 + 400 * k, 2510, addr__street="Long Street", addr__housenumber=str(2 * k + 2), addr__city="Lostham") for k in range(6)]
    found += [node(120, 4106, 690, amenity="pub", name="The Edge"), node(121, 4700, 2490, amenity="pharmacy", name="Chemist"),
              node(125, 1000, 1000, addr__housenumber="5"),                                                 # of no street: a note
              node(122, 3500, 680, place="town", name="Testham"), node(123, 7000, 5900, place="village", name="Testham"), node(124, 6200, 3300, place="village", name="Siteham")]
    found += [node(130 + k, 4500 + 20 * k, 2490, shop="supermarket", name=f"Shop {k}") for k in range(6)]
    found += ring(140, 40, 2100, 3420, 80) + ring(150, 41, 6100, 3420, 120)
    found += [relation(1, [("way", 40, "outer"), ("way", 41, "outer")], type="multipolygon", amenity="university", name="Two Sites"),
              relation(2, [("way", 3, "from"), ("way", 4, "via"), ("way", 5, "to")], type="restriction", restriction="no_right_turn"),
              relation(3, [("way", 7, "from"), ("node", 10, "via"), ("way", 11, "to")], type="restriction", restriction="no_left_turn"),
              relation(4, [("way", 3, "from"), ("way", 5, "to")], type="restriction", restriction="no_left_turn")]
    return found


def constants():
    return with_poi_blocks(made_up_constants(), CD_CATEGORIES)


def job_for(path, **more):
    return Job(**{**dict(source=Source.of(path), box=BOX, grid=GRID, place=PLACE, cell_side=CELL), **more})


def in_one_piece(job, table=None):
    """(the street tiles, what the reader gave) of the map in one piece."""
    table = table or read_poi_table()
    data = read_extract(pbf_elements(job.source.file, job.box, table), table)
    return cell_tiles(data.graph, job.grid, constants(), job.place, box=job.box, rules=data.rules, closed=data.closed, addresses=data.addresses, pois=data.pois.pois), data


def state(street):
    """Everything about a tile that a file of a cell has."""
    return repr(street.tile.__getstate__()), street.neighbour, street.labels, street.numbers


def same_tiles(work, job, whole):
    """The cells have the tiles of the whole map, each in the cell that owns it."""
    parts = {name: load_table(cell_folder(work, name), "tiles") for name in job.cells()}
    assert {name: list(tiles) for name, tiles in parts.items()} == {name: [key for key in whole.tiles if job.cell_of(key) == name] for name in parts}
    for tiles in parts.values():
        for key, street in tiles.items():
            assert state(street) == state(whole.tiles[key]), key
    return parts


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """(work folder, job, tiles in one piece, the input of that, the files of every cell)"""
    folder = tmp_path_factory.mktemp("country")
    work = folder / "work"
    job, new = start(work, job_for(written(folder / "map.osm.pbf", invented())), constants(), TABLE)
    assert new and load_job(work) == job and job.cells() == NAMES
    for name in NAMES:
        assert run_cell(work, name) is not None
    whole, data = in_one_piece(job)
    return work, job, whole, data, {name: load_tables(cell_folder(work, name)) for name in NAMES}


# ------------------------------------------------------------------ the same as in one piece
def test_the_tiles_of_the_cells_are_those_of_the_map_in_one_piece(made):
    work, job, whole, data, parts = made
    assert set(chain(*same_tiles(work, job, whole).values())) == set(whole.tiles) and all(len(part.tiles) > 2 for part in parts.values())
    # what this map is for is there: see the names of NODES
    roads = {name: {label.name for street in part.tiles.values() for label in street.labels} for name, part in parts.items()}
    assert {name for name, found in roads.items() if "border road" in found} == {"0_1", "1_1"} and sum("corner road" in found for found in roads.values()) == 3
    assert {"first bridge", "second bridge", "third bridge", "long street", "short walk"} <= roads["0_0"] & roads["1_0"]
    at = sorted(row["v"] for row in parts["0_0"].edges if row["row"] == 2 and row["u"] == 2048 and 2999 - 2048 <= row["v"] <= 3001 - 2048)
    assert at == [951, 952, 953]                                              # the three roads have a node each
    assert data.closed and sum(part.counts["closed_entries"] for part in parts.values()) == whole.placed.closed > 0
    assert parts["0_0"].counts["ban_entries"] + parts["1_0"].counts["ban_entries"] == whole.placed.bans == 2


def test_edge_nodes_and_bans_across_the_border_find_each_other(made):
    _, job, whole, _, parts = made
    w, h = job.grid.steps
    edges = {(name, *row[:6]): row[6] for name, part in parts.items() for row in part.edges.tolist()}
    assert len(edges) > 20
    for (name, column, row, u, v, x, y), offset in edges.items():
        other = job.cell_of((x, y))
        assert other != name == job.cell_of((column, row)) and (other, x, y, u - (x - column) * w, v - (y - row) * h, column, row) in edges
        assert offset == whole.tiles[column, row].tile.offsets()[2][id(next(n for n in whole.tiles[column, row].tile.nodes6 if n.xy == (u, v)))]
    turns = [(name, row) for name, part in parts.items() for row in part.turns.tolist()]
    targets = {tuple(row[:3]): row for part in parts.values() for row in part.targets.tolist()}
    assert [(name, row[7]) for name, row in turns] == [("0_0", 5)] and len(targets) == 1       # from way 3 into way 5
    (_, (*_, x, y, index, way, first, last)), = turns
    column, row, i, offset, *road = targets[x, y, index]
    assert road == [way, first, last] and offset == list(whole.tiles[x, y].tile.offsets()[0].values())[index] and whole.tiles[x, y].roads[index].key == tuple(road)


def test_the_tables_of_all_cells_say_what_the_whole_map_says(made):
    """What the next step asks for, worked out from the files and from the tiles in one piece."""
    work, job, whole, data, parts = made
    grid, each, national = job.grid, list(parts.values()), load_shared(work, job)[0]
    sizes = {tuple(row[:2]): row[2:] for part in each for row in part.sizes.tolist()}
    joined = join_tiles(whole, constants(), job.place, centres=data.centres, coarse_level=True, pois=data.pois.pois)
    assert {key: (row[0], row[2]) for key, row in sizes.items()} == {key: (street.size(), len(street.roads)) for key, street in whole.tiles.items()}
    assert {key for key, row in sizes.items() if row[1]} == set(joined.number_blocks)

    rows = sorted((tuple(row[:2]), row[2], row[3], part.labels[row[4]], tuple(row[5])) for part in each for row in part.runs.tolist())
    lists = town_lists((label, (key, offset, count)) for key, offset, count, label, _ in rows)
    key_of, numbers = {block_id: key for key, block_id in joined.block_ids.items()}, {row[:2]: row[4] for row in rows}
    assert {town: {street: [(key_of[link.tile], link.offset, link.count) for link in links] for street, links in found.items()} for town, found in joined.lists.items()} == lists
    assert all(numbers[key_of[link.tile], link.offset] == tuple(link.numbers) for found in joined.lists.values() for links in found.values() for link in links)
    assert {"testham", "lostham"} <= {town.name for town in lists}

    shares = defaultdict(list)
    for part in each:
        for town, share in part.towns.items():
            shares[town].append(share)
    assert {town: town_centre(shares[town], grid) for town in lists} == joined.centres
    spread = {town.name: len(found) for town, found in shares.items() if len(found) > 1}
    assert {"testham", "lostham"} <= set(spread) and len(job.places(national)["testham"]) == 2 and "lostham" not in job.places(national)

    tied = [there._replace(number=i) for i, (_, there, _) in enumerate(sorted(chain(*(part.pois.tied for part in each)), key=lambda entry: entry[0]), 1)]
    assert (tied, []) == (joined.pois, joined.pois_left_out) and tied and not any(part.pois.left_out for part in each)

    slim = {key: StreetTile(key, Tile00()) for key in whole.tiles}
    for part in each:
        slim.update(part.main)
    coarse = build_coarse(slim, grid, constants().table)
    assert coarse.nodes == joined.coarse.nodes and {key: t.below for key, t in coarse.tiles.items()} == {key: t.below for key, t in joined.coarse.tiles.items()}
    assert [repr(t.tile.__getstate__()) for t in coarse.tiles.values()] == [repr(t.tile.__getstate__()) for t in build_coarse(whole.tiles, grid, constants().table).tiles.values()]


def test_counts_add_up_and_streets_that_nothing_joins_are_found(made):
    work, job, whole, data, parts = made
    counts, national = counts_of(whole, data.graph, data.rules), load_shared(work, job)[0]
    for what, value in counts.items():
        found = [part.counts[what] for part in parts.values()]
        if isinstance(value, int):
            assert sum(found) == value, what
        elif isinstance(value, dict):
            assert sum(map(Counter, found), Counter()) == value, what
        else:
            assert {json.dumps(entry) for entries in found for entry in entries} == {json.dumps(entry) for entry in value}, what
    assert counts["segments"] == sum(len(street.roads) for street in whole.tiles.values()) and counts["walkway_names"] == ["short walk"] and counts["numbered"] > 3
    assert national.notes == {what: n for what, n in data.notes.items() if n} != {}
    assert counts["rules"] == sorted(national.rules) == [2, 3] and national.rules_left_out == data.rules_left_out == ((4, "a member is missing"),)

    above = {}

    def top(thing):
        while above.setdefault(thing, thing) != thing:
            thing = above[thing]
        return thing
    nets = {(name, i): net for name, part in parts.items() for i, net in enumerate(part.nets)}
    for at, net in nets.items():
        for point in net.rim:
            above[top(point)] = top(at)
    size = Counter()
    for at, net in nets.items():
        size[top(at)] += net.segments
    main, joined = size.most_common(1)[0][0], defaultdict(set)
    for at, net in nets.items():
        for name in net.names:
            joined[name].add(top(at) == main)
    cut_off = cut_off_streets(whole.tiles, job.grid)
    assert {name: True not in found for name, found in sorted(joined.items()) if False in found} == cut_off and {"corner road", "first bridge"} <= set(cut_off)
    assert len(size) < len(nets)                                              # some hang together over the border only


def test_a_restriction_that_names_a_road_of_no_tile_of_the_cell(made):
    """Here the cell lacks its margin: way 5 is not in 0_0."""
    _, job, whole, data, _ = made
    found = counts_of(CellTiles(whole.grid, {key: street for key, street in whole.tiles.items() if job.cell_of(key) == "0_0"}, whole.placed), data.graph, data.rules)
    assert found["rules_elsewhere"] == [2, 3] and found["rules"] == []


def test_entries_that_are_left_out_are_counted_where_their_junction_is(made):
    """Ten roads meet at a gate, more than a road has entries for; and a ban leads into a pedestrian street."""
    _, job, whole, data, _ = made
    graph, at = data.graph, lonlat((4300, 2000))
    walk = next(i for i, road in enumerate(graph.roads) if road.way == 20)
    east = next(i for i, road in enumerate(graph.roads) if road.way == 7 and 10 in (road.start, road.end))
    for counted, n in (("1_0", 1), ("0_0", 0)):
        again, _ = in_one_piece(job)
        placed = place_rules(again.tiles, GRID, graph.roads, [Ban(east, 10, walk, (), "no_left_turn", 77)], {}, lambda key: job.cell_of(key) == counted)
        assert [name for name, _ in placed.left_out] == ["r77"] * n
    star = [node(1, *NODES[10])] + [node(10 + k, NODES[10][0] + 20 * (k - 5), NODES[10][1] + 300) for k in range(10)]
    star += [{"type": "way", "id": k, "nodes": [1, 10 + k], "tags": {**HOME, "name": f"Ray {k}"}} for k in range(10)]
    for counted, some in (("1_0", True), ("0_0", False)):
        tiles = cell_tiles(read_extract(star).graph, GRID, constants(), PLACE)
        placed = place_rules(tiles.tiles, GRID, read_extract(star).graph.roads, [], {1: at}, lambda key: job.cell_of(key) == counted)
        assert bool(placed.left_out) == some and {name for name, _ in placed.left_out} <= {"n1"}


def test_the_centre_of_a_town_from_shares():
    """Of two places the more important one counts when it is at most 300 m farther from the streets; without a place it is the middle one of the segments."""
    at = lambda share: town_centre(share, GRID)
    best = lambda row: (((False, False, 1.0, (row, 0), 0), 10 * row), ((False, False, 2.0, (row, 1), 0), 10 * row + 1))
    shares = [TownShare((900.0, 50.0), best(1)), TownShare((340.0, 400.0), best(2))]
    assert at(shares) == ((1, 0), 10) and at([shares[0]._replace(nearest=(900.0, 20.0)), shares[1]]) == ((1, 1), 11)
    roads = [((GRID.x0 + 64 * x, GRID.y0), CentreRoad(False, False, True, (0, 0), i, ((x, 0),)), i) for i, x in enumerate((100, 200, 1500, 1600))]
    assert at([TownShare((), (), tuple(roads[:1])), TownShare((), (), tuple(roads[1:]))]) == ((0, 0), 2)


def test_houses_and_points_of_interest_beyond_the_border(made):
    """They belong to Edge Street, and so to the cell that has it, not to the one in which they stand."""
    _, job, _, _, parts = made
    numbers = {n for street in parts["0_0"].tiles.values() for label, found in zip(street.labels, street.numbers) if label.name == "edge street" for n in found[:4]}
    assert 9 in numbers and not any(label.name == "edge street" and found.scheme for street in parts["1_0"].tiles.values() for label, found in zip(street.labels, street.numbers))
    tied = {name: {there.name: (before, there) for before, there, _ in part.pois.tied} for name, part in parts.items()}
    before, there = tied["0_0"]["the edge"]
    assert there.street == "edge street" and job.cell_of(there.tile) == "0_0" and "the edge" not in tied["1_0"] and there._replace(number=0) == there and before.tile is None
    assert [name for name in tied if "two sites" in tied[name]] == ["1_0"]                    # the nearest street to any of its parts is there


# ------------------------------------------------------------------ cells of other kinds
def test_a_cell_without_roads_has_files_with_nothing_in_them(tmp_path):
    sea = [e for e in invented() if e["type"] == "node" and e["id"] in (1, 36, 2, 122) or e["type"] == "way" and e["id"] == 1]
    sea = [{**e, "lon": e["lon"] - 2500 * STEP / 2097152 * 0.3775} if e["type"] == "node" else e for e in sea]
    job, _ = start(tmp_path / "work", job_for(written(tmp_path / "map.osm.pbf", sea)), constants(), TABLE)
    for name in NAMES:
        assert run_cell(tmp_path / "work", name) is not None and run_cell(tmp_path / "work", name) is None
    parts = same_tiles(tmp_path / "work", job, in_one_piece(job)[0])
    assert [name for name, tiles in parts.items() if tiles] == ["0_0"]
    empty = load_tables(cell_folder(tmp_path / "work", "1_1"))
    assert empty.tiles == empty.towns == empty.main == {} and not empty.pois.tied and not empty.nets and empty.counts["segments"] == empty.counts["tiles"] == 0
    full = load_tables(cell_folder(tmp_path / "work", "0_0"))
    for name in ("sizes", "edges", "turns", "targets", "runs"):
        assert len(getattr(empty, name)) == 0 and getattr(empty, name).dtype == getattr(full, name).dtype


def test_a_tile_that_is_too_large_is_an_error_with_its_key(tmp_path, monkeypatch):
    """The map in one piece gets smaller tiles by itself. In cells only those cells would, that have such a tile."""
    path = written(tmp_path / "map.osm.pbf", invented())
    job, _ = start(tmp_path / "work", job_for(path), constants(), TABLE)
    largest = max(in_one_piece(job)[0].tiles.values(), key=StreetTile.size)
    monkeypatch.setattr(streets, "MAX_TILE", largest.size() - 1)
    with pytest.raises(TileTooLarge) as error:
        run_cell(tmp_path / "work", job.cell_of(largest.key))
    assert f"cell {job.cell_of(largest.key)}: tile {largest.key} with" in str(error.value) and "131072 x 65536" in str(error.value)
    assert not (cell_folder(tmp_path / "work", job.cell_of(largest.key)) / "done.json").exists()
    smaller, new = start(tmp_path / "work", job_for(path, grid=replace(GRID, width=65_536)), constants(), TABLE)
    assert not new and smaller.cells() == NAMES                               # the table of the whole map knows nothing of tiles
    for name in NAMES:
        run_cell(tmp_path / "work", name)
    whole, _ = in_one_piece(smaller)
    assert whole.grid == smaller.grid
    same_tiles(tmp_path / "work", smaller, whole)


@pytest.mark.parametrize("without, more", [(("towns", "numbers", "pois"), {}), (("barriers", "pedestrian", "restrictions"), {"road_tolerance": 0.0, "centre": lonlat((5000, 6000))})])
def test_options_reach_every_cell(tmp_path, without, more):
    from carin.osm.extract import leave_out
    pois = "pois" not in without
    job, _ = start(tmp_path / "work", job_for(written(tmp_path / "map.osm.pbf", invented()), without=without, **more), constants(), TABLE if pois else None)
    for name in NAMES:
        run_cell(tmp_path / "work", name)
    table = read_poi_table() if pois else None
    data = leave_out(read_extract(pbf_elements(job.source.file, BOX, table), table, pedestrian=job.pedestrian), without)
    whole = cell_tiles(data.graph, GRID, constants(), PLACE, box=BOX, rules=data.rules, closed=data.closed, addresses=data.addresses, pois=data.pois.pois,
                       road_tolerance=job.road_tolerance)
    same_tiles(tmp_path / "work", job, whole)
    assert job.places(load_shared(tmp_path / "work", job)[0])["testham"] == ([((BOX[0] + BOX[2]) / 2, (BOX[1] + BOX[3]) / 2)] if "towns" in without else [job.centre])


def test_a_cell_with_a_file_of_its_own_gives_the_same_files(made, tmp_path):
    """The files lack what the cell does not need."""
    work, job, _, _, _ = made
    near = {"0_0": lambda x, y: x < 6800 and y < 5800, "1_0": lambda x, y: x > 1400 and y < 5800}
    all_of_it = invented()
    at = {e["id"]: e for e in all_of_it if e["type"] == "node"}
    corner = lonlat((0, 0))
    step = [(a - b) / 1000 for a, b in zip(lonlat((1000, 1000)), corner)]
    (tmp_path / "cuts").mkdir()
    reads = lambda name, by=0.0: [v + d for v, d in zip(job.read_box(name), (-by, -by, by, by))]
    for name, inside in near.items():
        kept = {i for i, e in at.items() if inside((e["lon"] - corner[0]) / step[0], (e["lat"] - corner[1]) / step[1])}
        ways = {e["id"]: e for e in all_of_it if e["type"] == "way" and (kept.intersection(e["nodes"]) or e["id"] in (40, 41))}
        kept |= {i for e in ways.values() for i in e["nodes"]}
        found = [e for e in all_of_it if e["type"] == "relation" or e["id"] in (kept if e["type"] == "node" else ways)]
        assert len(found) < len(all_of_it)
        written(tmp_path / "cuts" / f"{name}.osm.pbf", found, box=reads(name, 0.01))
    other, new = start(tmp_path / "work", job_for(job.source.file, cuts=str(tmp_path / "cuts")), constants(), TABLE)
    assert new
    for name in near:
        run_cell(tmp_path / "work", name)
        for file in cell_folder(work, name).iterdir():
            assert file.name == "done.json" or file.read_bytes() == (cell_folder(tmp_path / "work", name) / file.name).read_bytes(), (name, file.name)
    with pytest.raises(FileNotFoundError, match="1_1.osm.pbf"):
        run_cell(tmp_path / "work", "1_1")
    everything = lambda box: written(tmp_path / "cuts" / "1_1.osm.pbf", all_of_it, box=box)
    for box, what in ((None, "does not say which box"), (reads("1_1", -0.001), "1_1.osm.pbf was cut with the box .*, and cell 1_1 reads")):
        everything(box)
        with pytest.raises(ValueError, match=what):
            run_cell(tmp_path / "work", "1_1")
    everything((*reads("1_1")[:2], *BOX[2:]))                                 # the map ends before the margin does
    assert run_cell(tmp_path / "work", "1_1") is not None


def test_a_cell_reads_no_more_than_its_square_and_margin(small, monkeypatch):
    """The tiles would be the same, with the memory of the whole map in every cell."""
    work, job, _ = small
    asked, real = [], pbf.pbf_elements
    monkeypatch.setattr(pbf, "pbf_elements", lambda *args, **more: asked.append(more.get("part")) or real(*args, **more))
    start(work, replace(job, road_tolerance=1.0), constants(), TABLE)
    assert run_cell(work, "0_0") is not None and asked == [job.read_box("0_0")]


# ------------------------------------------------------------------ what is made again
@pytest.fixture()
def small(tmp_path):
    """A finished map of one street, with one cell that has it."""
    found = [e for e in invented() if e["type"] == "node" and e["id"] in (1, 36, 2, 122) or e["type"] == "way" and e["id"] == 1]
    job = job_for(written(tmp_path / "map.osm.pbf", found))
    start(tmp_path / "work", job, constants(), TABLE)
    assert run_cell(tmp_path / "work", "0_0") is not None and run_cell(tmp_path / "work", "0_0") is None
    return tmp_path / "work", job, found


def test_a_cell_is_made_again_when_something_it_is_made_from_has_changed(small, monkeypatch):
    work, job, found = small
    again = lambda: run_cell(work, "0_0") is not None and run_cell(work, "0_0") is None
    assert start(work, job, constants(), TABLE)[1] is False and not again()                                            # the same job once more
    start(work, replace(job, ground={"pond": 5.0}), constants(), TABLE)
    assert not again()                                                                                                 # no cell reads that
    for change in (dict(road_tolerance=1.0), dict(centre=(1.0, 2.0)), dict(margin=2500.0)):
        assert start(work, replace(job, **change), constants(), TABLE)[1] is False and again()
    assert start(work, replace(job, tertiary="numbered"), constants(), TABLE)[1] is True and again()
    other = work.parent / "table.toml"
    other.write_bytes(TABLE.read_bytes() + b"\n")
    assert start(work, job, constants(), other)[1] is True and again()
    start(work, job, replace(constants(), street_words=bytes(32)), other)
    assert again()
    made = json.loads((work / "national" / "made.json").read_text())
    (work / "national" / "more.npy").write_bytes(b"1")                                                                 # as if the table had become another one
    made["files"]["more.npy"] = [1, country.sha256_of(work / "national" / "more.npy")]
    (work / "national" / "made.json").write_text(json.dumps(made))
    assert again()
    (cell_folder(work, "0_0") / "runs.npy").write_bytes(b"cut")
    assert again()
    monkeypatch.setattr(country, "FORMAT", 99)
    assert again()


def test_a_work_folder_that_does_not_belong_together_is_an_error(small, monkeypatch):
    work, job, found = small
    with pytest.raises(ValueError, match="no cell 7_7; it has 0_0, 0_1"):
        run_cell(work, "7_7")
    (work / "poi_categories.toml").write_bytes(b"# another")
    with pytest.raises(ValueError, match="poi_categories.toml is not that of the job"):
        run_cell(work, "0_0")
    (work / "donor.pickle").write_bytes(b"another")
    with pytest.raises(ValueError, match="donor.pickle is not that of the job"):
        run_cell(work, "0_0")
    start(work, job, constants(), TABLE)
    path = Path(job.source.file)
    os.utime(path, ns=(1, 1))
    assert run_cell(work, "0_0") is None                                      # the same bytes at another time
    path.unlink()
    written(path, found + [node(900, 100, 100, place="town", name="New")])
    with pytest.raises(ValueError, match="has changed since the job was made"):
        run_cell(work, "0_0")
    data, size = path.read_bytes(), job.source.size
    path.write_bytes((data + bytes(size))[:size])                             # as long as the first one, at another time
    with pytest.raises(ValueError, match="has changed since the job was made"):
        run_cell(work, "0_0")
    path.write_bytes(data)
    start(work, job_for(path), constants(), TABLE)
    monkeypatch.setattr(country, "program", lambda modules: "another version")
    with pytest.raises(ValueError, match="another version of the program"):
        run_cell(work, "0_0")
    with pytest.raises(ValueError, match="make the job first"):
        run_cell(work.parent, "0_0")


@pytest.mark.parametrize("file", ["tiles.pickle", "counts.json", "done.json"])
def test_a_run_that_was_broken_off_leaves_no_done_and_is_made_again(small, monkeypatch, file):
    """Over the files of an older run, which say that they are done."""
    work, job, _ = small
    whole = {path.name: path.read_bytes() for path in cell_folder(work, "0_0").iterdir()}
    start(work, replace(job, road_tolerance=0.5), constants(), TABLE)
    real = os.replace

    def stop(part, name):
        if Path(name).name == file:
            raise KeyboardInterrupt
        real(part, name)
    with monkeypatch.context() as m:
        m.setattr(cell_files.os, "replace", stop)
        with pytest.raises(KeyboardInterrupt):
            run_cell(work, "0_0")
    assert not (cell_folder(work, "0_0") / "done.json").exists()
    start(work, job, constants(), TABLE)
    assert run_cell(work, "0_0") is not None
    assert {path.name: path.read_bytes() for path in cell_folder(work, "0_0").iterdir()} == whole


def test_a_table_that_was_broken_off_is_made_again(small, monkeypatch):
    work, job, _ = small
    def stop(*args, **options):
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(country, "make_national", stop)
        with pytest.raises(KeyboardInterrupt):
            start(work, replace(job, tertiary="numbered"), constants(), TABLE)
    with pytest.raises(ValueError, match="make the job first"):
        run_cell(work, "0_0")
    assert start(work, job, constants(), TABLE)[1] is True


# ------------------------------------------------------------------ the job
def test_the_program_is_all_that_a_cell_run_loads_of_this_package():
    """Else a change in one of these modules would leave old cells as they are."""
    said = subprocess.run([sys.executable, "-c", "import sys, carin.osm.country, carin.osm.pbf; print(*(m for m in sys.modules if m.split('.')[0] == 'carin'))"],
                          capture_output=True, text=True, check=True, cwd=Path(country.__file__).parents[2]).stdout.split()
    assert {"carin.osm.streets", "carin.parser.cf1.tile00", "carin.osm.cells"} <= set(said)
    assert program(said) == program(country.MAKERS) != program(country.READERS)
    assert "carin.osm.ground" not in said and program([*country.MAKERS, "carin.osm.ground"]) != program(country.MAKERS)


@pytest.mark.parametrize("library, uses", [("numpy", "RCJD"), ("osmium", "RCD"), ("shapely", "D"), ("python", "RCJD")])
def test_another_version_of_a_library_is_another_program(monkeypatch, library, uses):
    """For the steps that use it."""
    from carin.osm.join import DRAWERS, JOINERS
    groups = {"R": country.READERS, "C": country.MAKERS, "J": JOINERS, "D": DRAWERS}
    before, real = {name: program(modules) for name, modules in groups.items()}, country.version
    if library == "python":
        monkeypatch.setattr(country, "python_version", lambda: "9.9.9")
    else:
        monkeypatch.setattr(country, "version", lambda name: "9.9.9" if name == library else real(name))
    assert {name for name, modules in groups.items() if program(modules) != before[name]} == set(uses)


def test_cells_and_their_squares():
    job = Job(Source("x", 0, 0, ""), BOX, GRID, PLACE, cell_side=CELL)
    assert job.cell_box("1_0") == (GRID.x0 + CELL, GRID.y0, GRID.x0 + 2 * CELL, GRID.y0 + CELL) and {job.cell_of(key) for key in ((1, 3), (0, 0))} == {"0_0"}
    assert (job.cell_of((2, 0)), job.cell_of((1, 4)), job.cell_of((3, 7))) == ("1_0", "0_1", "1_1")
    half = (*BOX[:2], *to_wgs84(GRID.x0 + CELL, GRID.y0 + CELL))
    assert replace(job, box=half).cells() == ["0_0"] and replace(job, cell_side=4 * CELL).cells() == ["0_0"]
    west, south, east, north = job.read_box("0_0")
    assert 1990 < (to_wgs84(GRID.x0, GRID.y0)[0] - west) * 111_320 * cos(radians(BOX[1])) < 2010 and 1990 < (BOX[1] - south) * 111_320 < 2010 and east > half[2] and north > half[3]
    wide = (*BOX[:2], BOX[2] + 1, BOX[3] + 1)
    assert replace(job, box=wide).cells() == NAMES                            # nothing beyond the grid
    for wrong, what in ((dict(cell_side=CELL + 64), "whole tiles"), (dict(margin=1000.0), "less than a street tile"),
                        (dict(grid=replace(GRID, width=65_536, height=131_072), cell_side=3 * 65_536), "whole tiles"),
                        (dict(grid=replace(GRID, side=256 * GRID.height), cell_side=256 * GRID.height), "the index of the disc cannot hold a square of 16777216 units"),
                        (dict(box=(10.0, 10.0, 11.0, 11.0), margin=3000.0), "outside the grid")):
        with pytest.raises(ValueError, match=what):
            replace(job, **wrong)


def test_the_tool(tmp_path, monkeypatch, capsys):
    class Donor:
        def close(self):
            pass
    path, work = written(tmp_path / "map.osm.pbf", invented()), str(tmp_path / "work")
    monkeypatch.setattr(tool, "open_image", lambda path: Donor())
    monkeypatch.setattr(tool, "CarinVolume", lambda image: image)
    monkeypatch.setattr(tool, "read_constants", lambda volume, lon, lat: constants())
    options = ["--donor", "d.img", "--box=" + ",".join(map(repr, BOX)), "--grid", f"{GRID.x0},{GRID.y0},{GRID.side}", "--cell-side", str(CELL), "--place", "Testham",
               "--far-line-tolerance", "15:40", "--centre", "51.5,0.5"]
    assert tool.main(["job", work, str(path), *options]) == 0
    said = capsys.readouterr().out
    assert "table of the whole map: made" in said and "cells: 4, 0_0 0_1 1_0 1_1" in said
    job = load_job(work)
    assert job.grid == GRID and job.ground["far_lines"][0x15] == 40 and job.centre == (0.5, 51.5) and job.place.name == "Testham"
    assert tool.main(["list", work]) == 0 and capsys.readouterr().out.split() == NAMES
    assert tool.main(["cell", work, "0_0", "--timing"]) == 0 and "cell 0_0: " in (said := capsys.readouterr().out) and " s in all" in said
    assert tool.main(["cell", work, "0_0"]) == 0 and capsys.readouterr().out == "cell 0_0: there already\n"
    assert tool.main(["cell", work, "5_5"]) == 1 and "no cell 5_5" in capsys.readouterr().err
    every = {"--tile": "65536,65536", "--margin": "2500", "--tertiary": "numbered", "--road-tolerance": "1.5", "--without": "numbers", "--cuts": str(tmp_path), "--pond": "77",
             "--region": "Nowhere", "--country": "Madeupland", "--country-code": "ie"}
    assert tool.main(["job", work, str(path), *options, *chain(*every.items()), "--without", "coarse"]) == 0
    job = load_job(work)
    assert (job.grid, job.cell_side, job.margin, job.tertiary, job.road_tolerance) == (TileGrid(GRID.x0, GRID.y0, GRID.side, 65536, 65536), CELL, 2500, "numbered", 1.5)
    assert (job.without, job.cuts, job.ground["pond"], job.place) == (("coarse", "numbers"), str(tmp_path), 77, ("Testham", "Nowhere", "Madeupland", tool.COUNTRY_ID_OF["ie"]))
    assert (job.box, job.centre) == (pytest.approx(BOX), (0.5, 51.5)) and capsys.readouterr()
    monkeypatch.setattr(tool, "donor_categories", lambda constants: ())
    assert tool.main(["job", work, str(path), *options]) == 1 and capsys.readouterr().err.startswith("error: ")
    for wrong in (["job", work, str(path), "--donor", "d.img"], ["job", work, "map.json", *options], ["job", work, str(path), *options, "--tile", "1"], ["nothing"]):
        with pytest.raises(SystemExit):
            tool.main(wrong)
