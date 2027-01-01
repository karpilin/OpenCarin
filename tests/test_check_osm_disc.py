"""tools/verify/check_osm_disc.py: it passes on small made-up discs, one of roads alone and one with every feature, and finds each
fault put into a copy or into the input of the builder (no disc, no OSM data)."""
import json
import random
import re
import struct
import sys
from dataclasses import replace
from math import pi, sin
from types import SimpleNamespace

import pytest

from carin.osm import coarse as osm_coarse
from carin.osm import disc as osm_disc
from carin.osm import streets as osm_streets
from carin.osm.disc import build_database, build_image, build_map
from carin.osm.extract import read_extract
from carin.osm.graph import RoadGraph, build_graph
from carin.osm.pois import PoisFound
from carin.osm.rules import Ban
from carin.parser.cf1.tile00 import Tile00
from carin.parser.iso import IsoImage, to_carin
from carin.serializer.database import AREA_LAYERS, FRONT_IDS, NO_LEVEL, SECTOR, CountryRecord, DonorConstants
from carin.serializer.scale_layer import BUILT_UP, GREEN, MAIN_ROAD, RAILWAY, ROAD, SHIFTS, SITE, Area, Line, build_scale_layer
from tests.osm_fixture import GRID, NODES, PLACE, TABLE, WAYS, elements, lonlat
from tests.poi_fixture import poi_on, with_poi_blocks
from tools.verify import check_osm_disc as checker
from tools.verify.check_osm_disc import (barrier_of, check_image, house_numbers, main, metres, point_categories, point_letters, range_of, read_graph, read_osm,
                                         read_roads, road_numbers, signed_limit, slow, spelling, who_may_pass)

TABLE_AT, MAP_AT = 0xA6, 0x21C
MAP_TYPES = (0x00, 0x16, 0x06, 0x07, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x12, 0x13, 0x04, 0x14, 0x15, 0x1C, 0x1D, 0x1E, 0x03)
BIBLIOGRAPHY = b"CD-ID  12345\rDB-REL  34\r"
MORE_WAYS = WAYS + [(19, [7, 11], {"highway": "residential", "name": "Birch Row"})]


@pytest.fixture(scope="module")
def constants():
    """Made-up donor constants whose pointers fit the start blocks of `Database`."""
    sb = bytearray(SECTOR)
    struct.pack_into(">IHBB", sb, 0, 1, 0x12, 0, 0)
    struct.pack_into(">IHHIHHIHH", sb, 0x0C, FRONT_IDS[0x0B], 0x0C, 1, FRONT_IDS[0x13], 1, 34, 12, 1, 8)
    struct.pack_into(">HHHH", sb, 0x28, TABLE_AT, len(TABLE), SECTOR, 1)
    struct.pack_into(">IHHHH", sb, 0x44, FRONT_IDS[0x0B], 0x0C, 1, MAP_AT, len(MAP_TYPES))
    struct.pack_into(">I", sb, 0x60, FRONT_IDS[0x07])
    for i, item in enumerate(TABLE.items()):
        struct.pack_into(">HH", sb, TABLE_AT + 4 * i, *item)
    for i, t in enumerate(MAP_TYPES):
        struct.pack_into(">H", sb, MAP_AT + 16 * i, t)
    head = struct.pack(">6H", 0x174, 0, 0x174, 0, 0x174, 0)
    params = tuple(struct.pack(">4H", i, 1, 40, 0) for i in range(12))
    return DonorConstants(TABLE, bytes(sb), head, params, bytes(0x100), struct.pack(">8I", 0, 0, 0, NO_LEVEL, NO_LEVEL, NO_LEVEL, 0, 0x00010000), BIBLIOGRAPHY,
                          countries={PLACE.country_id: CountryRecord(2, bytes(56))})


@pytest.fixture(scope="module")
def good(constants):
    """The bytes of a sound image."""
    graph = build_graph(elements(ways=MORE_WAYS))
    return build_image(build_database(graph, constants, PLACE, grid=GRID).data, constants, "Testham", 54321)


@pytest.fixture()
def osm(tmp_path):
    path = tmp_path / "osm.json"
    path.write_text(json.dumps({"elements": elements(ways=MORE_WAYS)}), encoding="utf-8")
    return path


class Copy:
    """A copy of an image to put a fault into."""

    def __init__(self, tmp_path, data):
        self.path = tmp_path / "copy.iso"
        self.path.write_bytes(data)
        self.data = bytearray(data)
        image = IsoImage(str(self.path))
        self.base = image.files["/CARINDB"].offset
        size = image.files["/CARINDB"].size
        image.close()
        self.blocks, at = {}, self.base                       # type -> offsets in the image
        while at < self.base + size:
            block_id, block_type = struct.unpack_from(">IH", self.data, at)
            self.blocks.setdefault(block_type, []).append(at)
            at += (block_id & 0xFF) * SECTOR

    def tile(self, i=0):
        at = self.blocks[0x00][i]
        return at, Tile00.parse(bytes(self.data[at:at + self.data[at + 3] * SECTOR]), TABLE, SECTOR)

    def put(self, at, tile):
        built = tile.build()
        assert len(built) == self.data[at + 3] * SECTOR
        self.data[at:at + len(built)] = built

    def add16(self, at, value):
        struct.pack_into(">H", self.data, at, struct.unpack_from(">H", self.data, at)[0] + value)

    def check(self, *args, **kwargs):
        self.path.write_bytes(self.data)
        return check_image(self.path, *args, **kwargs)


def test_passes_on_a_sound_disc(tmp_path, good, osm, capsys):
    path = tmp_path / "good.iso"
    path.write_bytes(good)
    assert main([str(path), "--osm", str(osm)]) == 0
    out = capsys.readouterr().out
    assert "SUMMARY PASS 0 faults" in out and "volume set CARIN" in out and "CD-ID 54321" in out
    assert "names: 5 in the input there, 5 on the disc" in out and " 0 without a vertex" in out


# ------------------------------------------------------------------ one fault each
def twin_offset(c):
    at, t = c.tile()
    c.add16(at + t.offsets()[2][id(t.nodes6[0])] + 12, 16)


def equal_bearings(c):
    at, t = c.tile()
    node = next(n for n in t.nodes5 if len(t.members(n)) > 2)
    (bearing, *_), (_, _, end, seg) = t.members(node)[:2]
    seg.raw[0x0E if end == "a" else 0x0F] = bearing
    t.rebuild_cycles()
    c.put(at, t)


def misaligned_section(c):
    at, t = c.tile()
    t.gaps[7] += b"\0\0"
    c.put(at, t)


def cell_entry(c):
    at = c.blocks[0x09][0]
    return at + struct.unpack_from(">H", c.data, at + 12)[0] + 2                      # low half of the first tile's BLOCK_ID


def wrong_id_in_cell(c):
    c.add16(cell_entry(c), 1)                                                         # one sector longer than the tile is


def other_tile_in_cell(c):
    c.add16(cell_entry(c), 0x100)                                                     # the next tile


def blank_volume_set(c):
    c.data[16 * SECTOR + 190:16 * SECTOR + 318] = b" " * 128


def split_street(c):
    at, t = c.tile()
    lo, hi = t.seg_slice(4)
    assert t.segs[lo].name != t.segs[hi - 1].name == t.segs[hi - 2].name
    t.segs.insert(lo, t.segs.pop(hi - 1))
    t.rebuild_cycles()
    c.put(at, t)


def street_without_place(c):
    at, t = c.tile()
    t.segs[0].name = 0
    c.put(at, t)


def names_out_of_order(c):
    at, t = c.tile()
    a, b = t.passive[2][2], t.passive[2][3]
    index = t.passive[14]
    a[0], b[0] = b[0], a[0]
    index[a[3][2]], index[b[3][2]] = index[b[3][2]], index[a[3][2]]
    c.put(at, t)


def no_closing_record(c):
    at, t = c.tile()
    del t.passive[2][-1]
    c.put(at, t)


def closing_record_of_no_range(c):
    at, t = c.tile()
    t.passive[2][-1][3] = ("S", 14, 2)
    c.put(at, t)


def short_image(c):
    del c.data[-SECTOR:]


def no_attribution(c):
    at = c.data.index(b"OpenStreetMap contributors")
    c.data[at:at + 13] = b"somebody else"


def wrong_block_map(c):
    c.add16(c.base + MAP_AT + 10, 1)


@pytest.mark.parametrize("damage, kind, message", [
    (twin_offset, "twins", "points at another node|is no edge node"),
    (equal_bearings, "bearings", "with the same bearing byte"),
    (misaligned_section, "alignment", "section 9 starts at .* not at a multiple of 4"),
    (wrong_id_in_cell, "block id", "0x09 .* tile 0 names .* no block of the image"),
    (other_tile_in_cell, "layers", "do not cover its box"),
    (blank_volume_set, "iso", "volume set id is '', not 'CARIN'"),
    (split_street, "runs", "street 'zebra road' of class 4 is in 2 runs"),
    (street_without_place, "place", "segment 0 .* has no place"),
    (names_out_of_order, "names", "section 2 is not sorted"),
    (no_closing_record, "names", "section 2 does not end with a closing record"),
    (closing_record_of_no_range, "names", "section 2 does not end with a closing record"),
    (short_image, "iso", "its volume size says 302 sectors"),
    (no_attribution, "files", "does not have 'OpenStreetMap contributors'"),
    (wrong_block_map, "block id", "BLOCK_MAP entry of type 0x00 names"),
])
def test_finds_the_fault(tmp_path, good, damage, kind, message, capsys):
    c = Copy(tmp_path, good)
    assert not c.check().faults
    damage(c)
    faults = c.check().faults
    assert any(f.kind == kind and re.search(message, f.text) for f in faults), faults
    assert main([str(c.path)]) == 1
    assert f"FAULT {kind}" in capsys.readouterr().out


# ------------------------------------------------------------------ input, donor, search
def test_finds_differences_from_the_input(tmp_path, good, osm):
    c = Copy(tmp_path, good)
    assert not c.check(read_roads(osm)).faults

    def check(ways=MORE_WAYS, nodes=NODES):
        osm.write_text(json.dumps({"elements": elements(nodes, ways)}), encoding="utf-8")
        return c.check(read_roads(osm)).faults
    faults = check(MORE_WAYS + [(30, [7, 5], {"highway": "residential", "name": "New Road"})])
    assert any(f.kind == "name set" and "'new road'" in f.text and "not on the disc" in f.text for f in faults)
    faults = check(MORE_WAYS[:-1])
    assert any(f.kind == "name set" and "'birch row'" in f.text and "not in the input" in f.text for f in faults)
    faults = check(nodes={**NODES, 6: (1000, 504)})                                   # four steps to the north
    assert {f.kind for f in faults} == {"geometry"}
    far = {**NODES, 40: (100, 7000), 41: (300, 7000)}                                 # in a tile the disc does not have
    ways = MORE_WAYS + [(31, [40, 41], {"highway": "residential", "name": "Far Road"})]
    assert "coverage" in {f.kind for f in check(ways, far)}
    assert not c.check(read_roads(osm), partial=True).faults


@pytest.mark.parametrize("nodes, ways", [
    ({1: (1500, 700), 2: (2047.55, 1023.55), 3: (2700, 300)}, [(1, [1, 2, 3], {"highway": "residential", "name": "Slant Road"})]),
    (NODES, [(1, [1, 2], {"highway": "residential", "name": "\u00b5 Road"}), (2, [2, 5], {"highway": "residential", "name": "\u00bd Road"}),
             (3, [5, 6], {"highway": "residential", "name": "\u00d8st Road"}), (4, [6, 7], {"highway": "residential", "name": "2 Road"}),
             (5, [7, 8], {"highway": "residential", "name": "St George\u2019s Road \u2013 A"}),
             (6, [8, 9], {"highway": "residential", "name": "\u2122 Road"}), (7, [9, 10], {"highway": "primary", "name": "High Street"})]),
], ids=["a node that rounds onto a tile corner", "unusual letters"])
def test_passes_on_awkward_input(tmp_path, constants, osm, nodes, ways):
    path = tmp_path / "map.iso"
    path.write_bytes(build_image(build_database(build_graph(elements(nodes, ways)), constants, PLACE, grid=GRID).data, constants, "Testham", 54321))
    osm.write_text(json.dumps({"elements": elements(nodes, ways)}), encoding="utf-8")
    assert check_image(path, read_osm(osm)).faults == []


def bent(points, start=100):
    """Nodes of a road that bends and has 20 points, a few steps apart, and the way over them; the junctions 1 and 2 are its ends."""
    ids = [1, *range(start, start + len(points) - 2), 2]
    return dict(zip(ids, points)), [(1, ids, {"highway": "residential", "name": "Bend Road", "oneway": "yes"}),
                                    (2, [1, 3], {"highway": "primary", "name": "Main Street"}), (3, [2, 4], {"highway": "primary", "name": "Main Street"})]


ENDS = {3: (100, 700), 4: (2400, 700)}
BENDS = [(1900 + 12 * i, 100 + (0, 1, 2, 1)[i % 4] + round(8 * sin(pi * i / 20))) for i in range(21)]     # 1 m to and fro on a bend of 10 m


@pytest.fixture()
def thinner(tmp_path, constants):
    """Builds the road for a tolerance and checks it against its input, or against another one."""
    def check(tolerance, points=BENDS, against=BENDS, change=None, **options):
        nodes, ways = bent(points)
        data = build_database(build_graph(elements({**nodes, **ENDS}, ways)), constants, PLACE, grid=GRID, road_tolerance=tolerance, coarse_level=True).data
        c = Copy(tmp_path, build_image(data, constants, "Testham", 54321))
        if change:
            change(c)
        options = {"road_tolerance": 2, **options}
        nodes, ways = bent(against)
        (tmp_path / "bend.json").write_text(json.dumps({"elements": elements({**nodes, **ENDS}, ways)}), encoding="utf-8")
        return c.check(read_osm(tmp_path / "bend.json"), **options)
    return check


def test_passes_with_fewer_points_within_the_tolerance(thinner):
    report = thinner(2)
    left_out = next(int(m[1]) for m in (re.match(r"shapes of the roads: (\d+) points", fact) for fact in report.facts) if m)
    assert not report.faults and left_out > 8
    assert not thinner(0).faults and not thinner(0, road_tolerance=0).faults and not thinner(8, road_tolerance=8).faults
    assert "geometry" in {f.kind for f in thinner(2, road_tolerance=0).faults}           # then every point has to be there


def test_finds_a_road_that_moved_by_more_than_the_tolerance(thinner):
    found = lambda report: {f.kind: f.text for f in report.faults}
    assert "m from its line" in found(thinner(8))["road shapes"]
    moved = [(x, y + 4 * (i == 10)) for i, (x, y) in enumerate(BENDS)]                    # 5 m
    assert "road shapes" in found(thinner(2, moved)) and "road shapes" in found(thinner(2, BENDS, moved))
    wide = [(x, y + 4 * (0 < i < 20)) for i, (x, y) in enumerate(BENDS)]                  # all of it, but not its ends
    assert "road shapes" in found(thinner(2, wide))


def bend_edited(change):
    def damage(c):
        at, t = c.tile()
        change(next(s for s in t.segs if s.raw[0x10] & 15 == 4))
        c.put(at, t)
    return damage


def test_finds_a_length_or_direction_of_the_thinned_line(thinner):
    found = lambda change: {f.kind: f.text for f in thinner(2, change=bend_edited(change)).faults}
    assert "the road of the input has" in found(lambda s: s.set16(0x0C, s.u16(0x0C) + 5))["segment length"]
    assert "its road with" in found(lambda s: s.raw.__setitem__(0x0E, (s.raw[0x0E] + 20) % 256))["bearings"]


def test_the_two_sides_of_a_road_that_parts_are_told_apart(tmp_path, constants):
    """Both are nearly straight, 1 m apart, and lead from one junction to the other: only what is left tells which is which."""
    nodes = {1: (100, 100), 2: (500, 100), 3: (300, 101), 4: (300, 99), 5: (50, 300), 6: (600, 300)}
    ways = [(1, [1, 3, 2], {"highway": "residential", "name": "Two Way", "oneway": "yes"}), (2, [2, 4, 1], {"highway": "residential", "name": "Two Way", "oneway": "yes"}),
            (3, [5, 1], {"highway": "residential", "name": "West"}), (4, [2, 6], {"highway": "residential", "name": "East"})]
    path, osm = tmp_path / "two.iso", tmp_path / "two.json"
    osm.write_text(json.dumps({"elements": elements(nodes, ways)}), encoding="utf-8")
    path.write_bytes(build_image(build_database(build_graph(elements(nodes, ways)), constants, PLACE, grid=GRID).data, constants, "Testham", 54321))
    assert check_image(path, read_osm(osm)).faults == [] and check_image(path, read_roads(osm)).faults == []


def test_reads_a_graph_file(tmp_path):
    graph = {"nodes": [{"id": i, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for i, p in NODES.items()],
             "segments": [{"from": 1, "to": 3, "shape": [lonlat(NODES[2])], "highway": "residential", "name": "Zebra Road"},
                          {"from": 6, "to": 11, "shape": [], "highway": "service", "name": None}]}
    path = tmp_path / "graph.json"
    path.write_text(json.dumps(graph), encoding="utf-8")
    way, = read_graph(path)
    assert way.name == "zebra road" and way.points[1] == (GRID.x0 + 1900 * 64, GRID.y0 + 110 * 64)
    assert spelling("Łódź  É 東") == "lódz é ?" and spelling("東") == ""


def test_finds_blocks_of_the_donor(tmp_path, good):
    donor = tmp_path / "donor.iso"
    donor.write_bytes(good.replace(b"CD-ID  54321", b"CD-ID  12345"))
    c = Copy(tmp_path, good)
    report = c.check(donor=donor)
    found = {f.text.split(" has the bytes")[0].split()[-1] for f in report.faults}
    assert found == {f"{t:#04x}" for t in c.blocks} - {"0x07", "0x0a", "0x0b", "0x12", "0x13"} and {f.kind for f in report.faults} == {"donor"}
    assert any("of type 0x12 has the bytes" in fact for fact in report.facts)         # a start-up block is no fault
    donor.write_bytes(good)
    assert any("the CD-ID 54321 is the donor's" in f.text for f in c.check(donor=donor).faults)


def test_search_chain(tmp_path, good):
    c = Copy(tmp_path, good)
    report = c.check()
    assert not report.faults and "search: list of 'testham, nowhere': 5 street records" in report.facts
    streets, place = c.blocks[0x0E][0], c.blocks[0x0C][0]
    s1, _, s2, links = struct.unpack_from(">4H", c.data, streets + 12)
    last = streets + s1 + 6 * 4                                                       # the record of the last street, zebra road
    count = c.data[last + 2]
    assert count > 1

    def faults(change):
        broken = Copy(tmp_path, good)
        change(broken)
        return {f.kind: f.text for f in broken.check().faults}
    found = faults(lambda b: struct.pack_into(">B", b.data, last + 2, count - 1))     # one link less than the street has runs
    assert set(found) == {"unlinked pieces"} and "segments of 'zebra road' have no link" in found["unlinked pieces"]
    found = faults(lambda b: b.add16(streets + s2 + 20, 64))                          # the first link, moved by two segments
    assert "leads to" in found["search links"] and "unlinked pieces" in found
    record = place + struct.unpack_from(">H", c.data, place + 12)[0]
    found = faults(lambda b: b.add16(record + 6, -1))                                 # one letter less in the town's tree
    assert "'zebra road' has no record" in found["search records"] and "are in no letter trie" in found["unreachable"]
    found = faults(lambda b: b.add16(streets + s2 + 24 * (links - 1) + 18, 1))    # the tile of the last link
    assert "names" in found["block id"]


# ------------------------------------------------------------------ a map with every feature
MORE_NODES = {
    **NODES, 21: (1950, 780), 22: (2000, 900), 23: (700, 700), 24: (1000, 60), 25: (100, 350), 27: (2060, 90), 28: (2150, 400),
    29: (1500, 1200), 30: (1000, 1300), 31: (500, 800), 32: (700, 1300), 50: (1000, 610), 51: (1950, 400), 52: (2300, 500)}
FULL_WAYS = [
    (10, [1, 2, 3], {"highway": "residential", "name": "Zebra Road"}),
    (11, [3, 4], {"highway": "residential", "name": "Zebra Road", "oneway": "yes"}),
    (12, [4, 5, 6], {"highway": "primary", "name": "Main Street", "ref": "A1"}),
    (13, [2, 5], {"highway": "tertiary", "name": "Apple Lane"}),
    (14, [6, 7, 8, 9, 6], {"highway": "residential", "name": "Ring Close"}),
    (15, [4, 10], {"highway": "primary", "ref": "A3;cycle route 4"}),                        # a number, but no name
    (16, [6, 1], {"highway": "residential", "name": "Zebra Road"}),
    (17, [6, 11], {"highway": "service"}),                                                   # joins Church Walk to the map
    (19, [7, 6], {"highway": "service"}),                                                    # joins nothing
    (30, [5, 21, 22], {"highway": "residential", "name": "Gated Lane"}),
    (31, [6, 23], {"highway": "residential", "name": "Manor Drive", "access": "private"}),
    (32, [1, 24, 2], {"highway": "residential", "name": "Mill Lane"}),
    (33, [11, 25, 1], {"highway": "residential", "name": "Church Walk"}),
    (34, [2, 27], {"highway": "residential", "name": "Short Link"}),                         # over the edge of the tile
    (35, [27, 28], {"highway": "residential", "name": "Far Side"}),
    (36, [10, 29], {"highway": "trunk", "name": "Fast Way", "ref": "A2", "maxspeed": "60 mph"}),
    (37, [23, 31], {"highway": "residential", "name": "Back Row"}),                          # behind a private street
    (38, [29, 30], {"highway": "tertiary", "name": "Apple Lane", "ref": "C12"}),
    (39, [30, 32], {"highway": "residential", "name": "Slow Row", "maxspeed": "20 mph"}),
]
BARRIERS = {21: {"barrier": "gate"}, 24: {"barrier": "gate"}, 25: {"barrier": "bollard"}, 9: {"barrier": "height_restrictor"}}
TURNS = [                                                                                    # id, tags, (role, way or node)
    (1, {"restriction": "no_right_turn"}, (("from", 13), ("via", "2"), ("to", 10))),
    (2, {"restriction": "only_straight_on"}, (("from", 11), ("via", "4"), ("to", 15))),
    (3, {"restriction": "no_left_turn"}, (("from", 13), ("via", 34), ("to", 35))),
    (4, {"restriction": "no_u_turn"}, (("from", 13), ("via", "5"), ("to", 13))),
    (5, {"restriction:conditional": "no_left_turn @ (Mo-Fr 07:00-09:00)"}, (("from", 13), ("via", "5"), ("to", 12))),
    (6, {"restriction": "no_right_turn", "except": "motorcar"}, (("from", 13), ("via", "2"), ("to", 10)))]
HOUSES = [                                                                                   # number, street, place, town
    ("1", "Zebra Road", (200, 115), "Testham"), ("3-5", "Zebra Road", (230, 115), "Testham"), ("7", "Zebra Road", (260, 115), "Testham"),
    ("2", "Zebra Road", (200, 92), "Testham"), ("6A", "Zebra Road", (270, 92), "Testham"),
    ("20", "Ring Close", (985, 700), "Testham"), ("23", "Ring Close", (985, 800), "Testham"),
    ("8", "Zebra Road", (2340, 500), "Eastham"), ("10", "Zebra Road", (2345, 600), "Eastham"), ("9", "Nowhere Street", (2300, 700), "Eastham")]


def full_elements(ways=FULL_WAYS):
    out = elements(MORE_NODES, ways)
    for e in out:
        if e["type"] == "node":
            e["tags"] = BARRIERS.get(e["id"], {})
    named = {50: {"place": "town", "name": "Testham"}, 51: {"place": "suburb", "name": "Orchard"}, 52: {"place": "town", "name": "Eastham"}}
    for e in out:
        e.get("tags", {}).update(named.get(e["id"], {}) if e["type"] == "node" else {})
    out += [{"type": "node", "id": 100 + i, "lon": lonlat(at)[0], "lat": lonlat(at)[1],
             "tags": {"addr:housenumber": n, "addr:street": street, "addr:city": city, "addr:postcode": city[0] + "A1 1AA"}}
            for i, (n, street, at, city) in enumerate(HOUSES)]
    out += [{"type": "relation", "id": i, "tags": {"type": "restriction", **tags},
             "members": [{"role": role, "type": "node" if isinstance(ref, str) else "way", "ref": int(ref)} for role, ref in members]}
            for i, tags, members in TURNS]
    corners = [(200, 200), (1500, 200), (1500, 900), (200, 900)]
    out += [{"type": "node", "id": 200 + i, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for i, p in enumerate(corners)]
    out.append({"type": "way", "id": 90, "nodes": [200, 201, 202, 203, 200], "tags": {"leisure": "park", "name": "Long Meadow"}})
    return out


def long_named(data, letters):
    """The map with Zebra Road under a longer name."""
    name = ("zebra " * 20)[:letters - 1] + "z"
    return replace(data, graph=replace(data.graph, roads=tuple(replace(r, name=name) if r.name == "Zebra Road" else r for r in data.graph.roads)))


def ground(park=((200, 200), (200, 900), (1500, 900), (1500, 200)), works=(), without_a3=False, meadow="long meadow"):
    """All six scale layers without shapely: a town with a park, the name of the town, a road and a railway; 0x1C has only
    the trunk road, those after it no lines. On the layers from 0x15 on the park and the town say that they are as large as an area there must be. `park` is what 0x16
    has, in grid steps; `works` are the layers on which the town is an industrial area too. One line is the A3 and Fast Way behind it."""
    x0, y0, side = GRID.x0, GRID.y0, GRID.side
    out = {}
    for block_type, index in AREA_LAYERS.items():
        boxes = [(x0, y0, x0 + side, y0 + side)]
        if block_type == 0x16:
            boxes = [(x0, y0, x0 + side, y0 + side // 2), (x0, y0 + side // 2, x0 + side, y0 + side)]
        out[index] = []
        for n, box in enumerate(boxes):
            step = 1 << SHIFTS[block_type]
            at = lambda u, v: (box[0] + u * 2048 // step * step, box[1] + v * 2048 // step * step)
            ring = lambda u, v, w, h: (at(u, v), at(u, v + h), at(u + w, v + h), at(u + w, v))
            size = lambda points: metres(points[:2]) * metres(points[1:3])
            areas, lines = [], []
            if n == 0:
                town, green = ring(2, 2, 100, 60), ring(6, 7, 40, 20)
                name = to_carin(*lonlat(MORE_NODES[50]))
                if block_type == 0x16:
                    green = tuple((x0 + 64 * u, y0 + 64 * v) for u, v in park)
                least = checker.SMALLEST.get(block_type, {})
                grown = max(size(town), least.get(BUILT_UP, 0))
                green_size = max(size(green), least.get(GREEN, 0))
                areas = [Area(BUILT_UP, None, grown, at(50, 30), town), Area(GREEN, meadow, green_size, at(20, 12), green),
                         Area(BUILT_UP, "testham", 8e6, name, (tuple((v - b) // step * step + b for v, b in zip(name, box)),))]
                if block_type in (0x16, 0x15, 0x1C):
                    road = lambda *nodes: tuple((x0 + 64 * u // step * step, y0 + 64 * v // step * step) for u, v in map(MORE_NODES.get, nodes))
                    lines = [Line(MAIN_ROAD, "a1", 12, road(4, 5, 6)), Line(RAILWAY, None, 0, (at(0, 3), at(80, 3))),
                             Line(MAIN_ROAD, None, 12, road(10, 29) if without_a3 or block_type == 0x1C else road(4, 10, 29))]
                    lines = lines[-1:] if block_type == 0x1C else lines
                areas += [Area(SITE, None, grown, at(50, 30), town)] if block_type in works else []
            out[index].append((box, build_scale_layer(block_type, box, areas, lines, PLACE.country_id)))
    return out


def image_of(data, constants, box=None, layers=None):
    built = build_database(data.graph, constants, PLACE, box=box, grid=GRID, centres=data.centres, rules=data.rules, closed=data.closed,
                           addresses=data.addresses, area_layers=layers or ground(), pois=data.pois.pois)
    return build_image(built.data, constants, "Testham", 54321)


@pytest.fixture(scope="module")
def full_data():
    return read_extract(full_elements())


@pytest.fixture(scope="module")
def full(full_data, constants):
    return image_of(full_data, constants)


@pytest.fixture(scope="module")
def full_osm(tmp_path_factory):
    path = tmp_path_factory.mktemp("osm") / "full.json"
    path.write_text(json.dumps({"elements": full_elements()}), encoding="utf-8")
    return path


def test_passes_on_a_map_with_every_feature(tmp_path, full, full_osm, capsys):
    path = tmp_path / "full.iso"
    path.write_bytes(full)
    code = main([str(path), "--osm", str(full_osm)])
    out = capsys.readouterr().out
    print(out)
    assert code == 0 and "SUMMARY PASS 0 faults" in out


# ------------------------------------------------------------------ faults in the blocks
def scale_part(c, block_type, section, record=0, size=0, i=0):
    """Offset in the image of a record of a scale layer block."""
    at = c.blocks[block_type][i]
    return at + struct.unpack_from(">H", c.data, at + 8 + 4 * section)[0] + record * size


def put(form, at, *values):
    return lambda c: struct.pack_into(form, c.data, at(c) if callable(at) else at, *values)


def closing_pointer(c):
    c.add16(scale_part(c, 0x1D, 0, 2, 4) + 2, -20)                                    # after two categories


def ring_turned(c):
    ring = scale_part(c, 0x1D, 3)                                                     # the park, the smallest category
    c.data[ring:ring + 16] = b"".join(bytes(c.data[ring + k:ring + k + 4]) for k in (12, 8, 4, 0))


def ring_closed(c):
    ring = scale_part(c, 0x1D, 3)
    c.data[ring + 12:ring + 16] = c.data[ring:ring + 4]


def sizes_swapped(c):
    first, second = (scale_part(c, 0x1D, 1, i, 20) + 4 for i in (1, 2))               # both built-up
    a, b = bytes(c.data[first:first + 4]), bytes(c.data[second:second + 4])
    c.data[first:first + 4], c.data[second:second + 4] = b, a


def parameters(index):
    return lambda c: c.blocks[0x07][0] + 0x14 + 28 * index + 20


def edited(which, change):
    """Take a street tile apart, change it, and put it back."""
    def damage(c):
        at, t = c.tile(which)
        change(t)
        c.put(at, t)
    return damage


def number_flag(t):
    next(e for e in t.passive[14] if e[2] == 0x11)[2] = 0x08


def region_in_the_index(t):
    t.passive[1][1][4] = ("S", 14, 1)


def district_lost(t):
    next(r for r in t.passive[2] if r[1])[4] = 4


def class_byte(t):
    next(s for s in t.segs if s.raw[0x10] == 0x36).raw[0x10] = 0x16


def unmarked(t):
    next(s for s in t.segs if s.raw[0x1D] & 1).raw[0x1D] &= 0xFE


def ban_at_the_other_end(t):
    next(e for s in t.segs for e in s.turns if e[2] < 2)[2] ^= 1


def ban_past_a_one_way(t):
    s = next(s for s in t.segs for e in s.turns if e[2] == 1)
    s.raw[0x0B] = s.raw[0x0B] & 0xCF | 0x20                                            # now only from its end to its start


def junction_type_lost(t):
    next(s for s in t.segs if s.raw[0x11] & 15 == 9).raw[0x11] = 0x20


def junction_type_without_a_ban(t):
    t.segs[0].raw[0x11] = 0x29


def passage_open_one_way(t):
    s = next(s for s in t.segs if any(e[2] > 1 for e in s.turns))
    s.turns = [e for e in s.turns if e[2] < 2]


def nine_bans(t):
    s = next(s for s in t.segs if s.turns)
    s.turns += [list(s.turns[0]) for _ in range(8)]


def row(c, i=0):
    """The first record with numbers of a 0x04 block."""
    at = c.blocks[0x04][i] + 16
    while c.data[at + 9] == 0:
        at += 10
    return at


def search_part(block_type, section, extra=0):
    def at(c):
        block = c.blocks[block_type][0]
        return block + struct.unpack_from(">H", c.data, block + 8 + 4 * section)[0] + extra
    return at


def link_with_numbers(c):
    at = search_part(0x0E, 2)(c)
    while c.data[at + 8:at + 16] == b"\x7f\xff" * 4:
        at += 24
    return at


def towns_swapped(c):
    at = search_part(0x0C, 0)(c)
    a, b = bytes(c.data[at + 8:at + 16]), bytes(c.data[at + 16:at + 24])               # orchard, eastham and orchard, testham
    c.data[at + 8:at + 16], c.data[at + 16:at + 24] = b, a


def centre_elsewhere(c):
    first = search_part(0x0C, 1)(c)
    c.data[first + 12:first + 18] = c.data[first + 72 + 12:first + 72 + 18]            # eastham gets that of testham


def coarse_edited(change):
    """Take the coarse tile apart, change it, and put it back."""
    def damage(c):
        at = c.blocks[0x03][0]
        t = Tile00.parse(bytes(c.data[at:at + c.data[at + 3] * SECTOR]), TABLE, SECTOR)
        change(t)
        c.put(at, t)
    return damage


def coarse_byte(at, value):
    def change(t):
        t.segs[0].raw[at] ^= value
    return coarse_edited(change)


def coarse_point_moved(t):
    s = next(s for s in t.segs if s.shape)
    u, v, _ = struct.unpack(">3H", s.shape[0])
    s.shape[0] = struct.pack(">3H", u + 9, v, 0)


def coarse_segment_lost(t):
    t.remove_seg(t.segs[0])
    t.normalize()


def coarse_ban_added(t):
    s = t.segs[0]
    s.turns.append([t.tile_id, s.nxt_b or s, 1])


def coarse_flags(t):
    t.nodes5[0].flags ^= 0x100


def chain(which, nodes, i, to):
    """Change what segment i of the longest chain names as the next one: `to(tile, segment, node)`."""
    def change(t):
        node = max(nodes(t), key=lambda n: len(t.members(n)))
        _, _, side, s = t.members(node)[i]
        setattr(s, "nxt_" + side, to(t, s, node))
    return which(change)


def ring_of_form(form):
    def change(t):
        t.segs[0].raw[0x0B] = t.segs[0].raw[0x0B] & 0xF0 | form
        t.segs[0].raw[0x11] = 0x26
    return change


def closing_record(block_type, size, value):
    def damage(c):
        at = c.blocks[block_type][0]
        first, count = struct.unpack_from(">2H", c.data, at + 8 + 4 * 4)
        struct.pack_into(">H", c.data, at + first + size * count, value)
    return damage


def edge_bit(t):
    t.nodes5[0].flags |= 0x2000


INNER, EDGE = (lambda t: t.nodes5), (lambda t: t.nodes6)


def street_mark_lost(t):
    next(n for n in t.nodes5 if n.flags >> 14 == 2).flags |= 0xC000


BLOCK_FAULTS = {
    "coarse length": (coarse_edited(lambda t: t.segs[0].set16(0x0C, t.segs[0].u16(0x0C) + 1)), "coarse level", " m, its streets have "),
    "coarse bearing": (coarse_byte(0x0F, 0x01), "coarse level", "or with another bearing"),
    "coarse speed": (coarse_byte(0x0A, 0x01), "coarse level", "speed .* is that of none of its streets"),
    "coarse direction": (coarse_byte(0x0B, 0x10), "coarse level", "form, direction, .* is not that of segment"),
    "coarse line": (coarse_edited(coarse_point_moved), "coarse level", "1 of its points are not on its streets"),
    "coarse segment lost": (coarse_edited(coarse_segment_lost), "coarse level", "is in 0 coarse segments, not in one"),
    "coarse ban added": (coarse_edited(coarse_ban_added), "coarse level", "is not on the streets"),
    "coarse node flags": (coarse_edited(coarse_flags), "coarse level", "has the flags .*, the street nodes there"),
    "chain of an edge node that comes back": (chain(lambda f: edited(0, f), EDGE, 0, lambda t, s, n: s), "node chains", "edge node at .* does not end with 0"),
    "chain of an inner node that ends": (chain(lambda f: edited(0, f), INNER, -1, lambda t, s, n: None), "node chains", "the node at .* not come back to its first"),
    "chain that leaves a segment out": (chain(lambda f: edited(0, f), INNER, 1, lambda t, s, n: n.first), "node chains", "has 2 of its . segments"),
    "chain that comes back to its second segment": (chain(lambda f: edited(0, f), INNER, -1, lambda t, s, n: t.members(n)[1][3]), "node chains",
                                                    "the node at .* not come back to its first"),
    "chain that leads elsewhere": (chain(lambda f: edited(0, f), INNER, 0, lambda t, s, n: next(x for x in t.segs if n not in (x.a, x.b))),
                                   "node chains", "leads to offset .*, a segment that does not end there"),
    "chain of a coarse node that ends": (chain(coarse_edited, INNER, -1, lambda t, s, n: None), "node chains", "the node at .* not come back to its first"),
    "closing record of a coarse tile": (closing_record(0x03, 26, 0), "closing record", "names 0x0 as a node, not 0x"),
    "closing record of a street tile": (closing_record(0x00, 32, 0x200), "closing record", "names 0x200 as a node, not 0x0"),
    "edge bit inside a coarse tile": (coarse_edited(edge_bit), "edge bit", "is inside a coarse tile and has the flags 0xb"),
    **{f"roundabout of form {form}": (edited(0, ring_of_form(form)), "roundabouts", f"has the form {form} of a motorway or a slip road") for form in (0, 1, 2, 3, 8, 9, 10)},
    "coarse roundabout of a slip road": (coarse_edited(ring_of_form(8)), "roundabouts", "has the form 8 of a motorway or a slip road"),
    "street node not marked": (edited(0, street_mark_lost), "coarse level", "it is on the coarse level"),
    "coarse cell": (put(">I", lambda c: scale_part(c, 0x03, 8), 0), "coarse level", "cell 0 names 0x0, the tile under it is"),
    "coarse cell side": (put(">I", lambda c: c.blocks[0x03][0] + 0x5C, 131_072), "coarse level", "not the shortest side of a tile below"),
    "coarse header": (put(">I", lambda c: c.blocks[0x03][0] + 0x68, 5), "coarse level", "its header has"),
    "tile above": (put(">I", lambda c: c.blocks[0x00][0] + 0x58, 0), "coarse level", "name this tile as the one above"),
    "distance to the coarse level": (put(">I", lambda c: c.blocks[0x00][0] + 0x68, 60_000), "coarse level", "is 60000 m from the level 0x03, by its nodes"),
    "distance to no level": (put(">I", lambda c: c.blocks[0x00][0] + 0x64, 2439), "coarse level", "is 2439 m from the level 0x02, which is not there"),
    "layer without parameters": (put(">2I", parameters(9), 0, 0), "layers", "record of layer 0x1c has no parameters"),
    "layer missing": (put(">I", lambda c: parameters(9)(c) - 20, 0), "layers", "no layer 0x1c, so its scales are empty"),
    "layer in the wrong record": (put(">I", lambda c: parameters(8)(c) - 20, 1), "block id", "0x07 layer 8 names 0x1"),
    "closing pointer": (closing_pointer, "scale layer", "not the closing record of the last section used"),
    "category": (put(">B", lambda c: scale_part(c, 0x1D, 0), 0x04),
                 "scale layer", "categories 0x04, 0x05 are unknown or not in their order"),
    "shift": (put(">H", lambda c: c.blocks[0x15][0] + 0x32, 6), "scale layer", "shift 6, not 1 and 7"),
    "vertex outside": (put(">H", lambda c: scale_part(c, 0x1D, 3), 0xFFF0), "scale layer", "1 vertices lie outside the box"),
    "vertices not shared out": (lambda c: c.add16(scale_part(c, 0x1D, 1, 1, 20) + 2, 2), "scale layer", "do not share out the 9 vertices"),
    "ring turned": (ring_turned, "scale layer", "'long meadow'.* is counter-clockwise"),
    "ring closed": (ring_closed, "scale layer", "'long meadow'.* repeats its first point"),
    "size of the part": (put(">I", lambda c: scale_part(c, 0x1D, 1) + 4, 1000), "scale layer", "says 1000 m2, its part here has"),
    "order of sizes": (sizes_swapped, "scale layer", "do not stand in the order of their size"),
    "place moved": (put(">I", lambda c: scale_part(c, 0x1D, 1, 2, 20) + 8, 1), "scale layer", "has its label away from its vertex"),
    "length of a line": (put(">I", lambda c: scale_part(c, 0x16, 2) + 4, 9), "scale layer", "says 9 m, its vertices make"),
    "road number without flag": (put(">H", lambda c: scale_part(c, 0x16, 5, 2, 4) + 2, 0x0200), "scale layer", "language 0 and flag 0x10"),
    "line beside the road": (put(">2H", lambda c: scale_part(c, 0x16, 3, 11, 4), 1300, 1400), "main road lines", "0x69 of layer 0x16 .* on no road of class 0 to 2"),
    "small area far out": (put(">I", lambda c: scale_part(c, 0x15, 1) + 4, 900_000), "areas", "0x03 and 900000 m2 .* too small for layer 0x15, 1660000"),
    "flag of a name": (edited(0, number_flag), "names", "has names with the flags 0x08, 0x08"),
    "town with a region": (edited(0, region_in_the_index), "names", "first road of the town, not to its centre"),
    "district": (edited(0, district_lost), "names", "names 4 for its district"),
    "class byte": (edited(0, class_byte), "class", "has the class byte 0x16"),
    "segment not marked": (edited(0, unmarked), "house numbers", "is not marked as numbered, its record has scheme"),
    "header word": (lambda c: c.add16(c.blocks[0x00][0] + 0x70, -0x100), "house numbers", r"\+0x70 is 0x00010000, but \+0x54 names block"),
    "number of records": (lambda c: c.add16(c.blocks[0x04][0] + 10, -1), "house numbers", "records for .* segments"),
    "block of another tile": (lambda c: c.add16(c.blocks[0x04][0] + 14, 1), "house numbers", "does not lead back to the tile"),
    "one end without number": (put(">H", row, 0x7FFF), "house numbers", r"has the numbers \(32767, "),
    "range of a link": (lambda c: c.add16(link_with_numbers(c) + 12, 2), "search numbers", "has the range .*, its segments"),
    "ban at the other end": (edited(0, ban_at_the_other_end), "rules", "which cannot be entered from there"),
    "ban past a one-way": (edited(0, ban_past_a_one_way), "rules", "where no car arrives"),
    "junction type lost": (edited(0, junction_type_lost), "rules", "also not over at most 6 roads"),
    "junction type without ban": (edited(0, junction_type_without_a_ban), "rules", "but no ban leads over it"),
    "passage open one way": (edited(0, passage_open_one_way), "rules", "is closed in one direction only"),
    "too many bans": (edited(0, nine_bans), "rules", "the software collects 8"),
    "order of towns": (towns_swapped, "search names", "'orchard, eastham' stands behind 'orchard, testham'"),
    "centre in another town": (centre_elsewhere, "search links", "place 'eastham, nowhere': its centre is .* in 'testham'"),
    "chain": (put(">I", lambda c: c.blocks[0x0E][0] + 0x28, 0x100), "search pointers", "in its chain, not 0x0 and 0x0"),
}


@pytest.mark.parametrize("name", BLOCK_FAULTS)
def test_finds_the_fault_in_a_full_map(tmp_path, full, name):
    damage, kind, message = BLOCK_FAULTS[name]
    c = Copy(tmp_path, full)
    damage(c)
    faults = c.check().faults
    assert any(f.kind == kind and re.search(message, f.text) for f in faults), faults


@pytest.mark.parametrize("name", ["chain of an edge node that comes back", "chain of an inner node that ends", "closing record of a coarse tile",
                                  "edge bit inside a coarse tile", "roundabout of form 0"])
def test_the_chains_alone(tmp_path, full, name, capsys):
    """--chains, which also goes over an official CD."""
    damage, kind, _ = BLOCK_FAULTS[name]
    c = Copy(tmp_path, full)
    assert main([str(c.path), "--chains"]) == 0 and "SUMMARY PASS 0 faults" in capsys.readouterr().out
    damage(c)
    c.path.write_bytes(c.data)
    assert main([str(c.path), "--chains"]) == 1 and f"FAULT {kind}: 1\n" in capsys.readouterr().out


@pytest.mark.parametrize("level", [0x01, 0x02])
def test_the_chains_of_the_levels_between(tmp_path, full, level, capsys):
    """Our discs have none; those of an official CD have the records of the level 0x03."""
    c = Copy(tmp_path, full)
    struct.pack_into(">H", c.data, c.blocks[0x03][0] + 4, level)
    c.path.write_bytes(c.data)
    assert main([str(c.path), "--chains"]) == 0 and f"{level:#04x}: 1 tiles" in capsys.readouterr().out
    tile = c.blocks[0x03][0]
    node = next(o for o, n in checker.RoadBytes(bytes(c.data[tile:])).nodes.items() if n.section == 5)
    struct.pack_into(">H", c.data, tile + node + 4, 0)                               # its first segment
    c.path.write_bytes(c.data)
    assert main([str(c.path), "--chains"]) == 1 and "FAULT node chains: 1\n" in capsys.readouterr().out


CROSSING = {1: (1848, 400), 2: (2248, 600), 3: (1848, 600), 4: (2248, 400), 5: (1700, 500), 6: (1900, 200), 7: (1900.4, 200), 8: (1900, 100), 9: (1700, 300)}
CROSSING_WAYS = [(1, [1, 2], {"highway": "primary", "name": "Low Road"}), (2, [3, 4], {"highway": "primary", "name": "High Road"}),      # no node in common
                 (3, [1, 5, 3], {"highway": "primary", "name": "West Road"}), (4, [1, 6, 8], {"highway": "primary", "name": "South Road"}),
                 (5, [6, 9], {"highway": "primary", "name": "Left Lane"}), (6, [7, 4], {"highway": "primary", "name": "Flyover"})]   # starts 0.4 steps beside node 6


def test_roads_that_only_cross_do_not_meet(tmp_path, constants, monkeypatch):
    def check(**options):
        path, osm = built_image(tmp_path, elements(CROSSING, CROSSING_WAYS), constants, **options)
        return check_image(path, read_osm(osm))
    assert check().faults == []

    shared = check(shared_cuts=True)                                                     # one edge point for both, as before
    assert set(shared.kinds()) == {"edge nodes", "false junctions"} and shared.kinds()["edge nodes"] == 2
    texts = [f.text for f in shared.faults]
    assert any("2 segments end at the edge node at (2048, 500)" in t for t in texts), texts
    assert any("way 1 (low road) and way 2 (high road) meet at" in t for t in texts)

    monkeypatch.setattr(osm_streets.Ends, "point", lambda self, node, position: osm_streets.snap(position, self.grid))
    rounded = check()                                                                    # two nodes of the input on one point
    assert rounded.kinds()["false junctions"] == 1, rounded.faults
    assert any("way 4 (south road)" in f.text and "way 6 (flyover)" in f.text for f in rounded.faults)


def test_the_junctions_alone(tmp_path, constants, capsys):
    """--junctions, for maps on which everything else takes long."""
    path, osm = built_image(tmp_path, elements(CROSSING, CROSSING_WAYS), constants)
    assert main([str(path), "--junctions", "--osm", str(osm)]) == 0 and main([str(path), "--junctions"]) == 0
    built_image(tmp_path, elements(CROSSING, CROSSING_WAYS), constants, shared_cuts=True)
    capsys.readouterr()
    assert main([str(path), "--junctions"]) == 1
    out = capsys.readouterr().out
    assert "FAULT edge nodes: 2\n" in out and "SUMMARY FAIL 2 faults" in out
    assert main([str(path), "--junctions", "--osm", str(osm)]) == 1 and "FAULT false junctions: " in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main([str(path), "--junctions", "--chains"])


PRIMARY = {"highway": "primary"}
LINK_RING = [(1, [1, 2, 3, 4, 1], {"highway": "", "junction": "roundabout"}), (2, [1, 5], PRIMARY), (3, [2, 6], PRIMARY), (4, [3, 7], PRIMARY), (5, [4, 8], PRIMARY)]
RING_NODES = {1: (520, 500), 2: (500, 515), 3: (480, 500), 4: (500, 485), 5: (800, 500), 6: (500, 800), 7: (200, 500), 8: (500, 200)}
SOUND = {
    **{f"a roundabout that is a {kind}": (RING_NODES, [(1, LINK_RING[0][1], {"highway": kind, "junction": shape}), *LINK_RING[1:]])
       for kind, shape in (("motorway_link", "roundabout"), ("trunk_link", "circular"))},
    "a named road shorter than a grid step": (
        {1: (200, 200), 2: (200.4, 200), 3: (100, 100), 4: (300, 100), 5: (400, 400), 6: (100, 400)},
        [(1, [1, 2], {**PRIMARY, "name": "Gate"}), *((k, [a, b], {**PRIMARY, "name": "Long Road"}) for k, (a, b) in enumerate([(1, 3), (1, 4), (2, 5), (2, 6)], 2))]),
    "five roads to a node beside a tile corner": (
        {1: (2046.3, 1023.9), 2: (2297, 1071), 3: (2317, 1073), 4: (2296, 1039), 5: (2059, 747), 6: (2323, 965)}, [(k, [1, k], PRIMARY) for k in range(2, 7)]),
    "six roads to a node beside a tile corner": (
        {1: (2047.3, 1022.4), 2: (1899, 1277), 3: (2136, 1210), 4: (2037, 755), 5: (1972, 1237), 6: (2142, 1215), 7: (2186, 1229)}, [(k, [1, k], PRIMARY) for k in range(2, 8)]),
    "a main road that turns back at a tile edge": ({1: (1800, 3000), 2: (2048.0, 3002.88), 3: (1800, 3014.48)}, [(1, [1, 2, 3], PRIMARY)]),
    "two roads under 1 m apart at a sharp fork": (
        {1: (1930, 441), 2: (2055.1, 434.6), 3: (1730, 471.2), 5: (2055.4, 435.4), 6: (2253, 384.5), 7: (2253, 464.5)},
        [(k, line, PRIMARY) for k, line in enumerate([[1, 2], [1, 5], [3, 1], [2, 6], [5, 7]], 1)]),
    "a point that rounding takes over a tile edge": (                                        # point 3, to x = 2049, and the road is cut before it
        {1: (1976.7, 240.1), 2: (2043.8, 227.4), 3: (2047.8, 225.1), 4: (2051.1, 219.8), 5: (1900, 500), 6: (2200, 500)},
        [(1, [1, 2], {**PRIMARY, "name": "West Court"}), (2, [5, 1], {**PRIMARY, "name": "West"}), (3, [4, 6], {**PRIMARY, "name": "East"}),
         (4, [2, 3, 4], {**PRIMARY, "name": "Long Court"})]),
    "the one-way arms of a street with two points in common": (                              # 6 and 8 are one point of the grid
        {1: (501.3, 456.6), 5: (496.3, 439), 6: (497.3, 436.1), 7: (498.9, 433.8), 8: (496.6, 436), 9: (493, 438), 12: (475.8, 443.8), 13: (543.4, 386)},
        [(k, line, {**PRIMARY, "name": name, "oneway": oneway}) for k, (line, name, oneway) in enumerate(
            (([1, 5, 6, 7], "Long Road", "yes"), ([7, 8, 9, 12], "Long Road", "yes"), ([7, 13], "Long Road", "no"), ([1, 12], "North", "no")), 1)]),
    "a service road that joins two streets and has a line shorter than a grid step": (
        {1: (100, 500), 2: (281.2, 484.7), 3: (283.6, 485.6), 4: (284.4, 485.7), 5: (289.7, 486.3), 6: (500, 486), 7: (500, 800), 8: (100, 800)},
        [(1, [1, 2], {**PRIMARY, "name": "Car Park"}), (2, [2, 3, 4, 5], {"highway": "service"}), (3, [5, 6], {**PRIMARY, "name": "East"}),
         (4, [6, 7], {**PRIMARY, "name": "East"}), (5, [1, 8], {**PRIMARY, "name": "Car Park"})]),
    "a service road that starts with a line shorter than a grid step at the end of another": (
        {1: (100, 500), 2: (300, 500), 3: (400, 500), 4: (400.3, 500.1), 5: (500, 500), 6: (700, 500)},
        [(1, [1, 2], {**PRIMARY, "name": "West"}), (2, [2, 3], {"highway": "service"}), (3, [3, 4, 5], {"highway": "service"}), (4, [5, 6], {**PRIMARY, "name": "East"})]),
    "two ways over the same two nodes": ({1: (1830, 483), 2: (2508, 723.2), 3: (1630, 432.2), 4: (2598, 725.1)},
                                         [(k, line, PRIMARY) for k, line in enumerate([[1, 2], [1, 2], [3, 1], [2, 4]], 1)]),
}


def test_a_winding_street_with_many_points_gets_longer_on_the_grid(tmp_path, constants):
    """1.8 km with a point every 3 m: 18 m more, and nothing is wrong."""
    nodes = {i: (200 + 2.6 * i, 300 + 30 * sin(i / 9)) for i in range(1, 501)}
    path, osm = built_image(tmp_path, elements(nodes, [(1, list(nodes), {"highway": "residential", "name": "Long Road"})]), constants)
    faults = lambda: [f.text for f in check_image(path, read_osm(osm)).faults if "'long road'" in f.text]
    assert faults() == []
    osm.write_text(json.dumps({"elements": elements(nodes, [(1, list(nodes)[:470], {"highway": "residential", "name": "Long Road"})])}), encoding="utf-8")
    assert any("m on the disc" in text for text in faults())                              # 100 m more than in the input


@pytest.mark.parametrize("name", SOUND)
def test_no_false_alarm(tmp_path, constants, name):
    """Discs that are right and that the checker once found wrong. (The `length` of so small a map can be off by more than 0.5 %.)"""
    path, osm = built_image(tmp_path, elements(*SOUND[name]), constants, coarse_level=True)
    faults = check_image(path, read_osm(osm)).faults
    assert [f for f in faults if f.kind != "length"] == []


def test_the_distance_to_the_coarse_level_on_a_tall_map(tmp_path, constants):
    """A street far to the east of the main road, both in the north of a root at 65 degrees, where a step to the east is 3 % shorter than in its middle."""
    north = 9 << 23
    grid = replace(GRID, y0=GRID.y0 + north, side=1 << 23)
    nodes = {n: (x, y + north // 64) for n, (x, y) in {1: (100, 125_000), 2: (1500, 125_200), 3: (90_000, 125_100), 4: (90_400, 125_300)}.items()}
    ways = [(1, [1, 2], {**PRIMARY, "name": "Main Street"}), (2, [3, 4], {"highway": "residential", "name": "East Lane"})]
    path = tmp_path / "map.iso"
    path.write_bytes(build_image(build_map(read_extract(elements(nodes, ways)), constants, PLACE, grid=grid, coarse_level=True).data, constants, "Testham", 54321))
    assert check_image(path).faults == []


def test_what_is_unusual_is_counted(tmp_path, constants):
    star = {0: (1000, 500), **{i: (1000 + 300 * (i % 3 - 1), 500 + 200 * (i // 3 - 1)) for i in (1, 2, 3, 5, 6, 7, 8)}, 4: (700, 250), 9: (1001, 500), 10: (1500, 80)}
    ways = [(i, [0, i], {"highway": "residential", "oneway": "yes" if i == 9 else "no"}) for i in range(1, 10)] + [
        (20, [9, 10], {"highway": "residential", "oneway": "-1"})]
    facts = "\n".join(check_image(built_image(tmp_path, elements(star, ways), constants)[0]).facts)
    assert "0 street tiles of more than 16384 bytes, 1 nodes that can only" in facts
    assert "1 segments of 1 m between inner nodes, 1 nodes with more than 7 segments, 0 dead ends" in facts


# ------------------------------------------------------------------ a map that does not follow its input
def with_roads(data, way, **changes):
    return replace(data, graph=RoadGraph(tuple(replace(r, **changes) if r.way == way else r for r in data.graph.roads)))


def road(data, way, i=0):
    return [k for k, r in enumerate(data.graph.roads) if r.way == way][i]


def closed(data, *nodes):
    return replace(data, closed={n: lonlat(MORE_NODES[n]) for n in nodes})


def without_ban(data, relation):
    assert any(b.relation == relation for b in data.rules)
    return replace(data, rules=tuple(b for b in data.rules if b.relation != relation))


def renumbered(data, old, new):
    return replace(data, addresses=tuple(a._replace(number=new) if a.number == old else a for a in data.addresses))


INPUT_FAULTS = {
    "street behind a private one": (lambda d: with_roads(d, 37, restricted=False), "class", "only over class 6: 'back row'"),
    "private street open": (lambda d: with_roads(d, 31, restricted=False),
                            "private streets", "manor drive.* has class 4, but .* only a destination"),
    "street private": (lambda d: with_roads(d, 35, restricted=True),
                       "private streets", "far side.* has class 6, but .* open to through traffic"),
    "slow street lost": (lambda d: with_roads(d, 39, limit_kmh=None), "slow streets", "slow row.* has class 4 and not 5, .* the limit 20 mph"),
    "slow street too many": (lambda d: with_roads(d, 35, limit_kmh=32), "slow streets", "far side.* has class 5 and not 4, .* the limit not known"),
    "main road lost": (lambda d: with_roads(d, 38, minor=True), "road classes", "way 38 .* has class 4 and not 3, but the way is a tertiary"),
    "main road too many": (lambda d: with_roads(d, 35, highway="tertiary"), "road classes", "far side.* has class 3 and not 4, .* a residential"),
    "trunk road": (lambda d: with_roads(d, 36, highway="primary"), "road classes", "fast way.* has class 2 and not 1, .* a trunk"),
    "one-way lost": (lambda d: with_roads(d, 11, oneway=0), "one-way", "way 11 .* has the direction 0, the way is one-way"),
    "one-way turned": (lambda d: with_roads(d, 11, oneway=-1), "one-way", "way 11 .* the way is one-way"),
    "road number": (lambda d: with_roads(d, 12, ref="A7"), "road numbers", r"way 12 .*'a7'.*, the way \('a1',"),
    "connector lost": (lambda d: with_roads(d, 17, connector=False), "service roads", "church walk is cut off, but service roads of"),
    "connector too many": (lambda d: with_roads(d, 19, connector=True),
                           "service roads", "way 19 .* joins no street that is not joined without it"),
    "ban lost": (lambda d: without_ban(d, 1), "turn restrictions", "relation 1 .*there is no ban from .*'apple lane'.* to .*'zebra road'"),
    "ban over a road lost": (lambda d: without_ban(d, 3),
                             "turn restrictions", "relation 3 .*there is no ban from .*'apple lane'.* to .*'far side'"),
    "ban on itself lost": (lambda d: without_ban(d, 4), "turn restrictions", "relation 4 .*there is no ban"),
    "ban too many": (lambda d: replace(d, rules=(*d.rules, Ban(road(d, 31), 6, road(d, 16)))), "turn restrictions",
                     "'manor drive'.* the ban on .*'zebra road'.* is in no relation"),
    "bollard open": (lambda d: closed(d, 24), "barriers", "node 25 .*bollard.* lets no car pass, but the road goes on"),
    "gate open": (lambda d: closed(d, 25), "barriers", "node 24 .*gate.* goes on at both sides, but is open"),
    "way in closed": (lambda d: closed(d, 21, 24, 25), "barriers", "node 21 .*gate.* is closed on the disc, but it is a way in"),
    "closed without a barrier": (lambda d: closed(d, 5, 24, 25), "barriers", "is closed without a barrier"),
    "ring without its line": (lambda d: with_roads(d, 14, highway="trunk", roundabout=True), "main road lines",
                              "'ring close'.* is a roundabout of class 1 without a line of layer 0x16"),
    "house lost": (lambda d: replace(d, addresses=tuple(a for a in d.addresses if a.number != 23)),
                   "addresses", "23 Ring Close, .* is not in its numbers"),
    "wrong number": (lambda d: renumbered(d, 7, 9), "addresses", "no house of the input has the number 9"),
    "town": (lambda d: with_roads(d, 14, filed=replace_town(d, 14, "Elsewhere")), "towns", "'elsewhere' is no place"),
    "centre": (lambda d: replace(d, centres={**d.centres, "Testham": [lonlat((100, 100))]}),
               "towns", "the centre of 'testham' is .* nearer streets are there"),
    "geometry": (lambda d: with_roads(d, 35, points=(lonlat(MORE_NODES[27]), lonlat((2150, 380)))),
                 "geometry", "no segments lead along way 35"),
}


def replace_town(data, way, town):
    return data.graph.roads[road(data, way)].filed._replace(town=town)


@pytest.mark.parametrize("name", INPUT_FAULTS)
def test_finds_the_difference_from_the_input(tmp_path, full_data, full_osm, constants, name):
    change, kind, message = INPUT_FAULTS[name]
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(change(full_data), constants))
    faults = check_image(path, read_osm(full_osm)).faults
    assert any(f.kind == kind and re.search(message, f.text) for f in faults), faults


def test_an_estate_that_is_a_town_as_well(tmp_path, full_data, constants):
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(full_data, constants, layers=ground(works=(0x15,))))
    faults = check_image(path).faults
    assert [f.kind for f in faults] == ["areas"] and "is a built-up area of the same shape as well on layer 0x15" in faults[0].text


def water(i, side, at=(1700, 1300)):
    """A pond, `side` by `side` metres, in the elements of an extract."""
    u, v = round(side / 0.8), round(side / 1.3)
    corners = [at, (at[0] + u, at[1]), (at[0] + u, at[1] + v), (at[0], at[1] + v)]
    out = [{"type": "node", "id": i + k, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for k, p in enumerate(corners, 1)]
    return [*out, {"type": "way", "id": i, "nodes": [i + 1, i + 2, i + 3, i + 4, i + 1], "tags": {"natural": "water"}}]


def test_areas_that_are_not_on_the_disc_or_not_in_the_input(tmp_path, full_data, constants):
    path, osm = tmp_path / "map.iso", tmp_path / "map.json"

    def faults(park=None, extract=(), **options):
        path.write_bytes(image_of(full_data, constants, layers=ground(park) if park else ground()))
        osm.write_text(json.dumps({"elements": [*full_elements(), *extract]}), encoding="utf-8")
        return [f.text for f in check_image(path, read_osm(osm), **options).faults if f.kind == "areas of the input"]

    assert faults() == []
    small = ((200, 200), (200, 900), (600, 800), (600, 300))                                      # its corners in the east are inside the park
    lost, away = faults(small)
    assert re.match(r"the wood or park way 90 \(Long Meadow\) .* m2, but 26 % of it is drawn", lost)
    assert re.match("2 of 4 corners of the green areas lie more than 25 m from every outline", away)
    assert faults(((200, 200), (200, 892), (1500, 900), (1500, 200))) == []
    inside = ((200, 200), (228, 880), (1500, 900), (1500, 200))                                   # one corner is 23 m from the outline
    (text,), (corner, line) = faults(inside), faults(inside, area_tolerance=5)
    assert re.match(r"\d+ of \d+ points along the outlines of the green areas in the input lie 12 to 25 m from what is drawn", text) and "1 of 4 corners" in corner and "lie 7 to 15 m from" in line
    assert faults(((200, 200), (212, 898), (1500, 900), (1500, 200))) == []                       # 10 m
    assert re.match("the water way 400 .* 0 % of it is drawn", *faults(extract=water(400, 20)))
    assert faults(extract=water(400, 15)) == [] == faults(extract=water(400, 20), pond=600)
    meadow = water(400, 110)
    meadow[-1]["tags"] = {"landuse": "meadow"}
    assert re.match(r"the meadow way 400 \(no name\) .* 0 % of it is drawn", faults(extract=meadow)[0]) and faults(extract=meadow, meadows=False) == []


@pytest.mark.parametrize("letters, faults", [(75, 0), (76, 1)])
def test_a_name_on_the_map_that_the_software_does_not_stand(tmp_path, full_data, constants, letters, faults):
    path, layers = tmp_path / "map.iso", ground(meadow="m" * letters)
    path.write_bytes(image_of(full_data, constants, layers=layers))
    found = [f for f in check_image(path).faults if "letters" in f.text]
    assert bool(found) == bool(faults) and all(f.kind == "scale layer" and "has a name of 76 letters: the software restarts" in f.text for f in found)


@pytest.mark.parametrize("letters, faults", [(84, 0), (85, 1)])
def test_a_street_name_that_the_software_does_not_stand(tmp_path, full_data, constants, letters, faults):
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(long_named(full_data, letters), constants))
    found = [f for f in check_image(path).faults if "letters" in f.text]
    assert bool(found) == bool(faults) and all(f.kind == "names" and "has 85 letters" in f.text for f in found)


def test_names_on_the_map_are_cut_as_in_the_builder():
    from carin.osm.ground import map_text
    words = "Cuckoo Wood & the Long Dingle Local Nature Reserve/ SSSI/ Old Country Geosite"
    for name in (words, words[:64], words[:65], words[:63] + " " + words, "x" * 70, "y" * 64 + " z", "x" * 70 + " y", "Green"):
        assert checker.map_spelling(name) == map_text(name) and len(map_text(name)) <= 64


def test_a_river_in_pieces_that_is_not_on_the_far_layers(tmp_path, full_data, constants):
    """Three pieces of 0.1 km2, side by side: together they have to be at 2 km. Apart each is too small for it."""
    path, osm = tmp_path / "map.iso", tmp_path / "map.json"
    path.write_bytes(image_of(full_data, constants))

    def faults(gap):
        across = round(320 / 0.8)
        pieces = [e for i in range(3) for e in water(400 + 10 * i, 320, (100 + i * (across + gap), 1300))]
        if not gap:                                                                               # neighbours share two nodes
            for i in (1, 2):
                pieces[5 * i + 4]["nodes"][0] = pieces[5 * i + 4]["nodes"][4] = 400 + 10 * (i - 1) + 2
                pieces[5 * i + 4]["nodes"][3] = 400 + 10 * (i - 1) + 3
        osm.write_text(json.dumps({"elements": [*full_elements(), *pieces]}), encoding="utf-8")
        return [f.text for f in check_image(path, read_osm(osm)).faults if f.kind == "areas of the input" and "layer" in f.text]
    (text,) = faults(0)
    assert re.match("the water way 400 and 2 more that touch it at .* has 30.... m2, but is not drawn on layer 0x15", text) and faults(20) == []


METRES = {0x15: 100.0, 0x1C: 375.0, 0x14: 500.0, 0x1D: 1200.0}                                    # by which the lines of the far layers may move


def test_a_main_road_with_a_gap_at_2_km(tmp_path, full_data, full_osm, constants):
    """Main Street is there in all layers but one, where a piece without a number was left out."""
    path, layers, cut = tmp_path / "map.iso", ground(), ground(without_a3=True)
    layers[AREA_LAYERS[0x15]] = cut[AREA_LAYERS[0x15]]
    path.write_bytes(image_of(full_data, constants, layers=layers))
    faults = check_image(path, read_osm(full_osm), far_lines=METRES).faults
    assert {f.kind for f in faults} == {"main road lines"} and any(
        re.search(r"\('a3'\) is a road of class 0 to 2 without a line of layer 0x15 at .* none is within 1\d\d m", f.text) for f in faults)
    faults = check_image(path, read_osm(full_osm), far_lines={}).faults                            # as the lines were compared before
    assert {f.kind for f in faults} == {"main road lines"} and all(
        re.search(r"\('a3'\) is a road of class 2 without a line of layer 0x15 at", f.text) for f in faults)


def test_a_narrow_arm_of_a_water_may_go_with_the_tolerance(tmp_path, constants):
    """Its outline moves by less than the tolerance, and that is more than the arm is wide. Without the larger water it is drawn."""
    pytest.importorskip("shapely")
    points = [(400, 700), (600, 700), (600, 836), (600, 839), (600, 850), (400, 850), (747, 833.8), (747, 835.3)]
    nodes = [{"type": "node", "id": 100 + k, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for k, p in enumerate(points)]
    arm = [{"type": "way", "id": 91, "nodes": [102, 106, 107, 103, 102], "tags": {"natural": "water"}}]
    pool = [{"type": "way", "id": 90, "nodes": [100, 101, 102, 103, 104, 105, 100], "tags": {"natural": "water"}}]
    extract = elements({1: (100, 500), 2: (1100, 500)}, [(1, [1, 2], {"highway": "residential", "name": "Long Road"})]) + nodes
    path, osm = built_image(tmp_path, extract + pool + arm, constants)
    report = check_image(path, read_osm(osm))
    assert not report.faults and "narrow arms of larger areas of the input that are not drawn: 1" in report.facts
    path, osm = built_image(tmp_path, extract + arm, constants)
    report = check_image(path, read_osm(osm))
    assert not report.faults and not any("narrow arms" in fact for fact in report.facts)


@pytest.mark.parametrize("corners, drawn", [(((600.8, 703.8), (617, 705.9), (620.7, 719.3), (596.6, 719)), False),
                                            (((600.8, 703.8), (617, 705.9), (620.7, 720.3), (596.6, 720)), True)], ids=["299 m2", "319 m2"])
def test_a_pond_of_nearly_the_least_size(tmp_path, constants, corners, drawn):
    """In rows of 2.6 m the first has 320 m2, and the builder draws none under 300."""
    pytest.importorskip("shapely")
    extract = elements({1: (100, 500), 2: (1100, 500)}, [(1, [1, 2], {"highway": "residential", "name": "Long Road"})])
    for i, line, tags in ((100, corners, {"natural": "water"}), (200, ((200, 200), (900, 200), (900, 400), (200, 400)), {"leisure": "park"})):
        extract += [{"type": "node", "id": i + k, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for k, p in enumerate(line)]
        extract.append({"type": "way", "id": i, "nodes": [i, i + 1, i + 2, i + 3, i], "tags": tags})
    path, osm = built_image(tmp_path, extract, constants)
    report = check_image(path, read_osm(osm))
    assert not report.faults and any(f"on the map: 1 wood or park{', 1 water' if drawn else ''}" == fact[-len(f"on the map: 1 wood or park{', 1 water' if drawn else ''}"):]
                                     for fact in report.facts), report.facts


@pytest.mark.parametrize("over, faults", [(0, 0), (20, 0), (200, 1)])
def test_the_line_of_a_main_road_where_the_road_leaves_the_tiles(over, faults):
    """The road goes out of the tile at its upper edge, its line on the map runs on a little lower, and for `over` steps on the tile."""
    step = lambda x, y: (64 * x, 64 * y)
    road = SimpleNamespace(points=(step(10, 900), step(1000, 1023)), road_class=1, junction=0)
    disc = SimpleNamespace(tiles={1: SimpleNamespace(segments=[road])}, index=checker.TileIndex({1: SimpleNamespace(box=(*step(0, 0), *step(2048, 1024)))}),
                           road_lines={checker.CLOSE: [], checker.NEXT: [(0x69, [step(10, 900), step(1000 + over, 1020)])]}, of_type=lambda layer: [], r=checker.Report(),
                           far_tolerance={}, minor_rings=True)
    checker.Disc._main_road_lines(disc)
    assert len(disc.r.faults) == faults


@pytest.mark.parametrize("behind, message", [
    ([(1020, 1020), (1500, 1400)], None),                     # no road of the tiles there, but the tiles end 4 steps higher
    ([(1020, 1000), (1500, 1400)], "has a point at"),
    ([(1000, 1023), (1020, 1022)], None),
    ([(1000, 1023), (1006, 1019)], "ends at"),
])
def test_a_line_with_fewer_points_where_the_road_leaves_the_tiles(behind, message):
    """The same at 2 km, where the map goes on above the tiles and only the points of a line are looked at."""
    step = lambda x, y: (64 * x, 64 * y)
    box = (*step(0, 0), *step(2048, 2048))
    road = SimpleNamespace(points=(step(10, 900), step(1000, 1023)), road_class=1, junction=0)
    line = [step(*p) for p in [(10, 900), *behind]]
    disc = SimpleNamespace(tiles={1: SimpleNamespace(segments=[road])}, index=checker.TileIndex({1: SimpleNamespace(box=(*step(0, 0), *step(2048, 1024)))}),
                           lines_in={checker.CLOSE: [], checker.NEXT: [(0x69, line, box)]}, of_type=lambda layer: [2] if layer == checker.NEXT else [],
                           data={2: bytes(checker.SCALE_BOX) + struct.pack(">4i", *box)}, r=checker.Report(), road_tolerance=2, far_tolerance=METRES, minor_rings=True)
    checker.Disc._far_lines(disc)
    assert [message in f.text for f in disc.r.faults] == ([True] if message else [])


BENT = [(200, 200), (600, 320), (1000, 200), (1400, 260), (1800, 200)]                           # bends of 156 m and 78 m, in the middle a road leaves


@pytest.mark.parametrize("main, side, message", [
    ([0, 1, 2, 4], [(1000, 200), (1000, 800)], None),
    ([0, 1, 2, 3, 4], [(1000, 200), (1000, 800)], None),
    ([0, (600, 290), 2, 4], [(1000, 200), (1000, 800)], "has a point at .* that is on no road of class 0 to 2"),                  # moved by 39 m
    ([0, 2, 4], [(1000, 200), (1000, 800)], "'bent road'.* is a road of class 0 to 2 without a line of layer 0x15 at .* none is within 10. m"),
    ([0, 1, 4], [(1000, 200), (1000, 800)], "3 roads meet at .*, but the lines of layer 0x15 have 1 ways there"),                  # the junction is no point of the line
    ([0, 1, 2, 4], [(1000, 224), (1000, 800)], "a line 0x6a of layer 0x15 ends at .*, where it meets no other, but the road goes on"),      # 31 m short of it
])
def test_lines_with_fewer_points_at_2_km(tmp_path, constants, main, side, message):
    path = tmp_path / "map.iso"
    nodes = {**{i: p for i, p in enumerate(BENT, 1)}, 6: (1000, 800)}
    data = read_extract(elements(nodes, [(10, [1, 2, 3, 4, 5], {"highway": "primary", "name": "Bent Road", "ref": "A1"}), (11, [3, 6], {"highway": "primary", "ref": "A2"})]))
    at = lambda points: tuple((GRID.x0 + 64 * u, GRID.y0 + 64 * v) for u, v in points)
    box = (GRID.x0, GRID.y0, GRID.x0 + GRID.side, GRID.y0 + GRID.side)
    lines = {0x16: [Line(ROAD, "a1", 12, at(BENT)), Line(ROAD, "a2", 12, at([BENT[2], (1000, 800)]))],
             0x15: [Line(ROAD, "a1", 12, at(p if isinstance(p, tuple) else BENT[p] for p in main)), Line(ROAD, "a2", 12, at(side))]}
    path.write_bytes(image_of(data, constants, layers={index: [(box, build_scale_layer(t, box, [], lines.get(t, []), PLACE.country_id))] for t, index in AREA_LAYERS.items()}))
    faults = check_image(path, far_lines=METRES).faults
    assert faults == [] if message is None else {f.kind for f in faults} == {"main road lines"} and any(re.search(message, f.text) for f in faults), faults


ACROSS = [((200, 500), (1000, 500)), ((1000, 500), (1800, 500)), ((1000, 1500), (1000, 502))]
IN_BITS = [((200, 500), (1000, 500)), ((1000, 500), (1003, 503)), ((1003, 503), (1006, 506))]


@pytest.mark.parametrize("roads, lines, faults", [(ACROSS, ACROSS, 0), (ACROSS, [ACROSS[0], ((1001, 499), (1800, 500)), ACROSS[2]], 3),
                                                  (IN_BITS, [((200, 500), (1006, 506))], 0), (IN_BITS, [((200, 500), (990, 500))], 1)])
def test_where_lines_with_fewer_points_end(roads, lines, faults):
    """Roads in pieces. One ends two steps from a point where two pieces of another meet: nearer than the points of the lines are to those of the streets;
    then the same with the other line broken there. And a road whose last pieces are shorter than that, with its whole line and with one that stops too early."""
    step = lambda *points: [(64 * x, 64 * y) for x, y in points]
    box = (*step((0, 0))[0], *step((2048, 2048))[0])
    roads = [SimpleNamespace(points=step(*points), road_class=1, junction=0) for points in roads]
    lines = [(0x69, step(*points), box) for points in lines]
    tile = SimpleNamespace(segments=roads, box=box)
    disc = SimpleNamespace(tiles={1: tile}, index=checker.TileIndex({1: tile}), lines_in={checker.CLOSE: [], checker.NEXT: lines},
                           of_type=lambda layer: [2] if layer == checker.NEXT else [], data={2: bytes(checker.SCALE_BOX) + struct.pack(">4i", *box)}, r=checker.Report(),
                           road_tolerance=2, far_tolerance=METRES, minor_rings=True)
    checker.Disc._far_lines(disc)
    assert ["where it meets no other, but the road goes on" in f.text for f in disc.r.faults] == [True] * faults


@pytest.mark.parametrize("end, goes_on, cut", [(1001, False, False), (1800, True, False), (1800, False, True)])
def test_a_line_with_fewer_points_up_to_the_edge_of_its_tile(end, goes_on, cut):
    """A road that ends just behind the edge of a tile of the map, on which the end of its line falls; one that goes on behind it, with its line and without."""
    step = lambda x, y: (64 * x, 64 * y)
    left, right, both = (*step(0, 0), *step(1000, 2048)), (*step(1000, 0), *step(2048, 2048)), (*step(0, 0), *step(2048, 2048))
    lines = [(0x69, [step(200, 500), step(1000, 500)], left)] + [(0x69, [step(1000, 500), step(end, 500)], right)] * goes_on
    tile = SimpleNamespace(segments=[SimpleNamespace(points=[step(200, 500), step(end, 500)], road_class=1, junction=0)], box=both)
    disc = SimpleNamespace(tiles={1: tile}, index=checker.TileIndex({1: tile}), lines_in={checker.CLOSE: [], checker.NEXT: lines}, _called=str,
                           of_type=lambda layer: [2, 3] if layer == checker.NEXT else [], data={i: bytes(checker.SCALE_BOX) + struct.pack(">4i", *b) for i, b in ((2, left), (3, right))},
                           r=checker.Report(), road_tolerance=2, far_tolerance=METRES, minor_rings=True)
    checker.Disc._far_lines(disc)
    assert any("does not go on in the next one" in f.text for f in disc.r.faults) == bool(disc.r.faults) == cut


def test_rows():
    def square(x, y, n):
        corners = [(x, y), (x + n, y), (x + n, y + n), (x, y + n)]
        return list(zip(corners, corners[1:] + corners[:1]))

    rows_of, joined_rows, share_in = checker.rows_of, checker.joined_rows, checker.share_in
    area = lambda rows: sum(b - a for found in rows.values() for a, b in found) * checker.ROW
    ring = rows_of(square(0, 0, 12_800) + square(3200, 3200, 6400))                               # a hole, whichever way it turns
    assert area(ring) == 12_800 ** 2 - 6400 ** 2
    both = joined_rows([rows_of(square(0, 0, 6400)), rows_of(square(3200, 0, 6400)), rows_of(square(12_800, 0, 640))])
    assert area(both) == 9600 * 6400 + 640 ** 2
    assert share_in(rows_of(square(6400, 0, 6400)), both) == 0.5 and share_in(ring, {}) == 0.0 == share_in({}, both)


def test_the_tiles_at_a_place_and_the_nearest_node():
    """Against going through all of them; tiles of two sizes, one far too large, as with a damaged box."""
    rand = random.Random(4)
    boxes = {i: (x, y, x + w, y + 64) for i, (x, y, w) in enumerate((1024 * rand.randrange(9), 64 * rand.randrange(40), rand.choice((512, 1024))) for _ in range(60))}
    boxes[99] = (0, 0, 1 << 32, 1 << 32)
    index = checker.TileIndex({i: SimpleNamespace(box=b) for i, b in boxes.items()})
    assert index.large == [99]
    for _ in range(300):
        x, y, w, h = rand.randrange(-100, 11_000), rand.randrange(-100, 2_700), rand.randrange(900), rand.randrange(200)
        assert index.at(x, y) == [i for i, b in boxes.items() if b[0] <= x < b[2] and b[1] <= y < b[3]]
        assert index.touched(x, y, x + w, y + h) == [i for i, b in boxes.items() if b[0] <= x + w and x <= b[2] and b[1] <= y + h and y <= b[3]]
    point = lambda spread: (GRID.x0 + rand.randrange(spread), GRID.y0 + rand.randrange(spread))
    for spread, count in ((1 << 18, 40), (1 << 22, 6), (1 << 22, 300)):
        points = [point(spread) for _ in range(count)]
        nearest = checker.Nearest(points)
        for p in [point(1 << 22) for _ in range(60)]:
            assert nearest.metres(p) == min(metres((p, q)) for q in points)
    assert checker.Nearest([]).metres((0, 0)) == float("inf")


def built_image(tmp_path, extract, constants, **options):
    """The image of made-up elements with everything the map has, and their file."""
    path, osm = tmp_path / "map.iso", tmp_path / "map.json"
    path.write_bytes(build_image(build_map(read_extract(extract), constants, PLACE, grid=GRID, **options).data, constants, "Testham", 54321))
    osm.write_text(json.dumps({"elements": extract}), encoding="utf-8")
    return path, osm


def test_passes_on_an_area_with_holes_that_a_layer_fills(tmp_path, constants):
    pytest.importorskip("shapely")
    rings = [[(150, 150), (1500, 150), (1500, 1000), (150, 1000)], [(300, 300), (650, 300), (650, 650), (300, 650)],
             [(800, 300), (1150, 300), (1150, 650), (800, 650)]]
    extract = [e for e in full_elements() if e["id"] != 90]
    for i, ring in enumerate(rings):
        ids = [300 + 10 * i + k for k in range(4)]
        extract += [{"type": "node", "id": n, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for n, p in zip(ids, ring)]
        extract.append({"type": "way", "id": 91 + i, "nodes": ids + ids[:1], "tags": {}})
    extract.append({"type": "relation", "id": 95, "tags": {"type": "multipolygon", "leisure": "park", "name": "Holey Park"},
                    "members": [{"type": "way", "ref": 91 + i, "role": "inner" if i else "outer"} for i in range(3)]})
    path, osm = built_image(tmp_path, extract, constants)
    assert not check_image(path, read_osm(osm)).faults


def test_passes_on_a_street_behind_a_private_service_road(tmp_path, constants):
    pytest.importorskip("shapely")
    extract = [dict(e, tags={**e["tags"], "access": "private"}) if (e["type"], e["id"]) == ("way", 17) else e for e in full_elements()]
    extract = [dict(e, tags={}) if (e["type"], e["id"]) == ("node", 25) else e for e in extract]       # no bollard at the other end,
    extract = [dict(e, nodes=[11, 25]) if (e["type"], e["id"]) == ("way", 33) else e for e in extract]  # and no road
    data = read_extract(extract)
    assert {r.way for r in data.graph.roads if r.connector} == {17} and all(r.restricted for r in data.graph.roads if r.way in (17, 33))
    path, osm = built_image(tmp_path, extract, constants)
    assert not check_image(path, read_osm(osm)).faults


def test_a_full_street_record_is_no_fault(tmp_path, full_data, constants, monkeypatch):
    from carin.serializer import search
    monkeypatch.setattr(search, "MAX_LINKS", 1)
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(full_data, constants))
    assert {f.kind for f in check_image(path).faults} == {"unlinked pieces"}      # the record has room
    monkeypatch.setattr(checker.Disc, "_full", lambda *a: True)
    report = check_image(path)
    assert not report.faults and any("have no link, its record is full" in fact for fact in report.facts)


def numbered_node(i, number, at, street=None):
    tags = {"addr:housenumber": str(number), **({"addr:street": street} if street else {})}
    return {"type": "node", "id": i, "lon": lonlat(at)[0], "lat": lonlat(at)[1], "tags": tags}


def test_numbers_between_two_houses_whose_street_only_a_relation_tells(tmp_path, constants):
    extract = elements({1: (100, 500), 2: (1100, 500)}, [(1, [1, 2], {"highway": "residential", "name": "Long Road"})])
    extract += [numbered_node(3, 1, (110, 510)), numbered_node(4, 51, (1090, 510)), {"type": "way", "id": 5, "nodes": [3, 4], "tags": {"addr:interpolation": "odd"}},
                {"type": "relation", "id": 6, "tags": {"type": "associatedStreet", "name": "Long Road"},
                 "members": [{"type": "node", "ref": i, "role": "house"} for i in (3, 4)]}]
    path, osm = built_image(tmp_path, extract, constants)
    report = check_image(path, read_osm(osm))
    assert not report.faults and any("house numbers: 1 blocks 0x04, 8 segments" in fact or "house numbers: 1 blocks 0x04, 9 segments" in fact for fact in report.facts), report.facts


@pytest.mark.parametrize("third, stray", [(149.8, True), (150.3, True), (152.0, False)])
def test_a_neighbour_at_the_very_end_of_the_reach(third, stray):
    """Builder and checker measure at two latitudes, so one can see a third neighbour where the other sees only two."""
    extract = checker.Extract.__new__(checker.Extract)
    houses = [(SimpleNamespace(numbers=(n,)), (x, 0.0)) for n, x in ((10, 0.0), (114, 90.0), (118, 110.0), (126, third))]
    assert extract._stray(10, (0.0, 0.0), houses) == stray


def test_houses_that_do_not_say_which_way_the_numbers_run(tmp_path, constants):
    """Around the end of a street the numbers say on which side a house is, and its place does not. And where most numbers of a row were counted out
    between two houses, the few others say nothing."""
    close = elements({1: (100, 400), 2: (700, 400), 3: (700, 405), 4: (676, 403)},
                     [(1, [1, 2], {"highway": "residential", "name": "Long Road"}), (2, [2, 3, 4], {"highway": "residential", "name": "Short Close"})])
    close += [numbered_node(50 + k, 26 + k, at, "Short Close") for k, at in enumerate(((679, 397), (664, 401), (671, 401), (709, 405), (661, 411)))]
    row = elements({1: (100, 500), 2: (300, 500), 3: (500, 500), 4: (700, 500), 5: (300, 700), 6: (500, 700)},
                   [(1, [1, 2, 3, 4], {"highway": "residential", "name": "Long Road"}), (2, [2, 5], {"highway": "residential", "name": "Side Road"}),
                    (3, [3, 6], {"highway": "residential", "name": "Side Road"})])
    row += [numbered_node(50 + k, n, at, "Long Road") for k, (n, at) in enumerate(((2, (110, 490)), (32, (690, 490)), (18, (444, 474)), (14, (459, 485))))]
    row.append({"type": "way", "id": 60, "nodes": [50, 51], "tags": {"addr:interpolation": "even"}})
    for extract in (close, row):
        path, osm = built_image(tmp_path, extract, constants)
        assert check_image(path, read_osm(osm)).faults == []


def test_an_open_gate_beside_a_bollard_that_is_the_same_point_of_the_disc(tmp_path, constants):
    nodes = {1: (100, 500), 2: (300, 500), 3: (300.4, 500.2), 4: (500, 500), 5: (300, 900)}
    extract = elements(nodes, [(1, [1, 2, 3, 4], {"highway": "residential", "name": "Long Road"}), (2, [1, 5, 4], {"highway": "residential", "name": "Other"})])

    def faults(gate, post):
        for e in extract:
            if e["type"] == "node":
                e["tags"] = {2: gate, 3: post}.get(e["id"], {})
        path, osm = built_image(tmp_path, extract, constants)
        return path, osm, [f.kind for f in check_image(path, read_osm(osm)).faults]

    path, osm, found = faults({"barrier": "lift_gate", "access": "yes"}, {"barrier": "bollard"})
    assert found == []
    osm.write_text(osm.read_text(encoding="utf-8").replace('"bollard"', '"kerb"'), encoding="utf-8")      # without the bollard it is a fault
    assert {f.kind for f in check_image(path, read_osm(osm)).faults} == {"barriers"}


def test_a_cash_machine_that_says_so_twice():
    assert point_categories({"amenity": "atm", "atm": "yes"}) == {30} and point_categories({"shop": "books", "atm": "yes"}) == set()


def test_finds_numbers_that_run_the_wrong_way(tmp_path, full, full_osm):
    c = Copy(tmp_path, full)
    at = c.blocks[0x04][0] + 16
    while struct.unpack_from(">H", c.data, at) != (3,):                               # 3, 5 and 7 on the left of Zebra Road
        at += 10
    c.data[at:at + 8] = c.data[at + 4:at + 8] + c.data[at:at + 4]
    faults = c.check(read_osm(full_osm)).faults
    assert [f.kind for f in faults] == ["addresses"] and "run against those of the houses" in faults[0].text


@pytest.mark.parametrize("name, speed", [("slow row", 0x8B), ("mill lane", 0x85)])
def test_finds_a_speed_of_the_other_kind_of_street(tmp_path, full, full_osm, name, speed):
    c = Copy(tmp_path, full)

    def change(t):
        for s in t.segs:
            if t.passive[2][s.name][0] and t.text(t.passive[2][s.name][0][1]) == name:
                s.raw[0x0A] = speed
    for i in range(len(c.blocks[0x00])):
        edited(i, change)(c)
    faults = c.check(read_osm(full_osm)).faults
    assert {f.kind for f in faults} == {"slow streets"} and f"has the speed value {speed & 31}, the limit is" in faults[0].text


@pytest.mark.parametrize("way, limit, message", [
    (13, None, "has the speed value 11, the limit is 20 mph"), (13, 32, None), (38, 32, "has the speed value 5, the limit is not known")])
def test_a_slow_tertiary_road_has_the_slow_speed(tmp_path, full_data, full_osm, constants, way, limit, message):
    """In the input Apple Lane has 20 mph on one way and no limit on the other. Both are class 3."""
    path, osm = tmp_path / "map.iso", read_osm(full_osm)
    next(r for r in osm.roads if r.id == 13).tags["maxspeed"] = "20 mph"
    data = with_roads(full_data, 13, limit_kmh=32) if way != 13 else full_data
    path.write_bytes(image_of(with_roads(data, way, limit_kmh=limit), constants))
    faults = [(f.kind, f.text) for f in check_image(path, osm).faults]
    assert faults == [] if message is None else [kind for kind, _ in faults] == ["slow streets"] and f"way {way} " in faults[0][1] and message in faults[0][1]


def test_a_slow_main_road_is_no_slow_street(tmp_path, full_data, full_osm, constants, monkeypatch):
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(with_roads(full_data, 13, highway="residential", limit_kmh=32), constants))
    osm = read_osm(full_osm)
    next(r for r in osm.roads if r.id == 13).tags["maxspeed"] = "20 mph"             # Apple Lane, tertiary
    found = lambda rule: [f for f in check_image(path, osm, tertiary=rule).faults if "way 13 " in f.text]
    assert any(f.kind == "road classes" and "5 and not 3, but the way is a tertiary with the limit 20 mph" in f.text for f in found("all"))
    assert not found("numbered")                                                      # it has no number


@pytest.mark.parametrize("built, minor", [("all", set()), ("numbered", {13, 40, 41})])
def test_a_tertiary_way_is_a_main_road_by_its_own_number(tmp_path, constants, built, minor):
    """Two ways of Apple Lane, 38 with a number and 13 without; two more tertiary ways without one, 40 with an empty tag and 41 slow."""
    pytest.importorskip("shapely")
    extract = full_elements([*FULL_WAYS, (40, [8, 25], {"highway": "tertiary", "name": "Empty Row", "ref": ""}),
                             (41, [9, 24], {"highway": "tertiary", "name": "Quiet Row", "maxspeed": "20 mph"})])
    data = read_extract(extract, tertiary=built)
    assert {r.way for r in data.graph.roads if r.minor} == minor
    path, osm = tmp_path / "map.iso", tmp_path / "map.json"
    path.write_bytes(image_of(data, constants))
    osm.write_text(json.dumps({"elements": extract}), encoding="utf-8")
    for rule, other in (("all", set()), ("numbered", {13, 40, 41})):
        faults = check_image(path, read_osm(osm), tertiary=rule).faults
        assert {f.kind for f in faults} == ({"road classes"} if minor != other else set())
        assert len(faults) == len(minor ^ other)
    assert main([str(path), "--osm", str(osm), "--tertiary", built]) == 0
    assert (main([str(path), "--osm", str(osm)]) == 0) == (built == "all")          # the default


SLIPS = [                                                                                    # a motorway, a trunk road and the slip roads between them
    (40, [40, 41, 42], {"highway": "motorway", "ref": "M9"}), (41, [43, 44, 45], {"highway": "trunk", "ref": "A9", "oneway": "yes"}),
    (42, [41, 46, 44], {"highway": "motorway_link", "oneway": "yes"}), (43, [45, 42], {"highway": "motorway_link", "oneway": "yes"}),
    (44, [44, 7], {"highway": "trunk_link", "oneway": "yes"}), (45, [7, 43], {"highway": "trunk_link", "oneway": "yes"}),
    (46, [36, 44], {"highway": "trunk_link", "oneway": "yes"}), (47, [36, 43], {"highway": "trunk", "ref": "A9"}),
    (48, [5, 45], {"highway": "trunk_link"})]                                                                         # open both ways
SLIP_NODES = {40: (1100, 300), 41: (1300, 300), 42: (1800, 300), 43: (1200, 600), 44: (1500, 600), 45: (1700, 500), 46: (1400, 450), 36: (1200, 800)}


def test_slip_roads(tmp_path, constants):
    pytest.importorskip("shapely")
    extract = full_elements() + elements(SLIP_NODES, SLIPS)
    data, osm = read_extract(extract), tmp_path / "map.json"
    osm.write_text(json.dumps({"elements": extract}), encoding="utf-8")
    assert {r.way: (r.slip, r.trunks) for r in data.graph.roads if r.slip} == {
        42: (2, False), 43: (1, False), 44: (2, False), 45: (1, False), 46: (3, True), 48: (2, False)}

    def faults(changed):
        path = tmp_path / "map.iso"
        path.write_bytes(image_of(changed, constants))
        return [(f.kind, f.text) for f in check_image(path, read_osm(osm)).faults if f.kind != "main road lines"]      # `ground` has none for these

    assert faults(data) == []
    for way, change, message in ((42, {"slip": 1}, "class 0 and form 1, not 0 and 2, but the way is a motorway_link"), (46, {"trunks": False}, "class 2 and form 10, not 1 and 10"),
                                 (44, {"trunks": True}, "class 1 and form 9, not 2 and 9"), (45, {"slip": 3}, "class 2 and form 10, not 2 and 8"), (48, {"slip": 3}, "class 2 and form 10, not 2 and 9"),
                                 (48, {"slip": 1}, "class 2 and form 8, not 2 and 9")):
        (kind, text), = faults(with_roads(data, way, **change))
        assert kind == "slip roads" and f"way {way} " in text and message in text
    assert {"road classes", "slip roads"} == {kind for kind, _ in faults(with_roads(data, 43, highway="trunk_link"))}


WALKS = [(60, [7, 62], {"highway": "pedestrian", "name": "Market Row"}), (61, [62, 32, 5], {"highway": "pedestrian"}),       # from street to street
         (62, [60, 61], {"highway": "pedestrian", "name": "Pier Walk"}), (63, [8, 60, 61, 8], {"highway": "pedestrian", "area": "yes"}),      # an island, a square
         (64, [62, 65], {"highway": "residential", "name": "Lost Lane"})]                           # behind Market Row, no other street leads there
WALK_NODES = {60: (1500, 1400), 61: (1600, 1400), 62: (1200, 1500), 65: (1300, 1600)}


def test_pedestrian_streets(tmp_path, constants):
    extract = full_elements() + elements(WALK_NODES, WALKS)
    path, osm = tmp_path / "map.iso", tmp_path / "map.json"
    osm.write_text(json.dumps({"elements": extract}), encoding="utf-8")
    data, bare = read_extract(extract), read_extract(extract, pedestrian=False)

    def faults(changed, **options):
        path.write_bytes(image_of(changed, constants))
        return {(f.kind, f.text) for f in check_image(path, read_osm(osm), **options).faults}

    assert faults(data) == set() == faults(bare, pedestrian=False)
    assert main([str(path), "--osm", str(osm)]) == 1 and main([str(path), "--osm", str(osm), "--without", "pedestrian"]) == 0
    assert {"pedestrian streets"} <= {kind for kind, _ in faults(bare)} and "name set" in {kind for kind, _ in faults(data, pedestrian=False)}
    assert any(text.startswith("way 60 (market row) is not on the disc") for _, text in faults(with_roads(data, 60, name=None)))
    apart = with_roads(data, 64, points=(lonlat((1201, 1501)), lonlat(WALK_NODES[65])))                 # it begins beside the end of Market Row
    assert any(kind == "pedestrian streets" and "node 62 " in text and "do not meet on the disc" in text for kind, text in faults(apart))


@pytest.mark.parametrize("at, value, kind, message", [
    (0x0B, 12, "pedestrian streets", r"way 60: .*'market row'.* has class byte, direction, speed and form \(102, 0, 2, 12\), not \(102, 3, 2, 12\)"),
    (0x0B, 12, "class", "has the class byte 0x66 and the direction 0"), (0x10, 0x56, "pedestrian streets", r"way 60: .* \(86, 3, 2, 12\), not"),
    (0x0B, 12, "car network", "is joined to streets that it does not meet in the input"), (0x0A, 0x85, "pedestrian streets", r"\(102, 3, 5, 12\), not")])
def test_finds_a_pedestrian_street_with_other_bits(tmp_path, constants, at, value, kind, message):
    extract = full_elements() + elements(WALK_NODES, WALKS)
    osm = tmp_path / "map.json"
    osm.write_text(json.dumps({"elements": extract}), encoding="utf-8")
    c = Copy(tmp_path, image_of(read_extract(extract), constants))

    def change(t):
        for s in t.segs:
            if t.passive[2][s.name][0] and t.text(t.passive[2][s.name][0][1]) == "market row":
                s.raw[at] = value
    for i in range(len(c.blocks[0x00])):
        edited(i, change)(c)
    assert any(f.kind == kind and re.search(message, f.text) for f in c.check(read_osm(osm)).faults)


def test_a_street_for_cars_that_is_closed_is_no_pedestrian_street(tmp_path, full, full_osm):
    c = Copy(tmp_path, full)

    def change(t):
        for s in t.segs:
            if t.passive[2][s.name][0] and t.text(t.passive[2][s.name][0][1]) == "mill lane":
                s.raw[0x0B], s.raw[0x10] = 0x3C, 0x66
    for i in range(len(c.blocks[0x00])):
        edited(i, change)(c)
    found = {(f.kind, f.text) for f in c.check(read_osm(full_osm)).faults}
    assert any(kind == "pedestrian streets" and "'mill lane'" in text and "is no pedestrian street of the input" in text for kind, text in found)
    assert "one-way" in {kind for kind, _ in found}


def test_finds_a_name_that_is_not_in_the_input(tmp_path, full, full_osm):
    c = Copy(tmp_path, full.replace(b"long meadow\0", b"wide meadow\0"))
    faults = c.check(read_osm(full_osm)).faults
    assert {f.kind for f in faults} == {"map names"} and "no area 'wide meadow'" in faults[0].text


@pytest.mark.parametrize("left_out, message", [
    (("testham", "mill lane", "orchard"), "list of 'testham, nowhere'.*mill lane"),
    (("orchard", None, None), "'orchard', 'eastham' is in no list of towns"),
])
def test_finds_a_missing_entry(tmp_path, full_data, constants, monkeypatch, left_out, message):
    town, street, part = left_out
    whole = osm_disc.town_lists

    def lists(runs):
        found = whole(runs)
        if street is None:
            return {t: streets for t, streets in found.items() if t[0] != town}
        return {t: {s: links for s, links in streets.items() if (t[0], *s) != left_out} for t, streets in found.items()}
    monkeypatch.setattr(osm_disc, "town_lists", lists)
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(full_data, constants))
    faults = check_image(path).faults
    assert {f.kind for f in faults} == {"search records"} and re.search(message, faults[0].text)


def test_the_coarse_level_of_the_map(tmp_path, full, constants, full_data, monkeypatch):
    assert any(re.match("coarse level: 1 tiles 0x03, .* 100 % in one part", fact) for fact in Copy(tmp_path, full).check().facts)
    # bans that the builder does not repeat, and loose pieces that it does not leave out
    main_road_ban = replace(full_data, rules=(*full_data.rules, Ban(road(full_data, 12), 4, road(full_data, 15))))
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(main_road_ban, constants))
    assert not check_image(path).faults
    find = osm_coarse._bans
    for wrong, message in ((lambda *a: [], "the coarse level runs through its ban at end ."),
                           (lambda *a: [b._replace(kind=2) for b in find(*a)], "the ban from end . of coarse segment .* is missing")):
        monkeypatch.setattr(osm_coarse, "_bans", wrong)
        path.write_bytes(image_of(main_road_ban, constants))
        faults = check_image(path).faults
        assert {f.kind for f in faults} == {"coarse level"} and any(re.search(message, f.text) for f in faults), faults
    monkeypatch.undo()
    loose = with_roads(full_data, 35, highway="primary")
    path.write_bytes(image_of(loose, constants))
    assert "coarse level: none" in check_image(path).facts
    monkeypatch.setattr(osm_coarse, "JOINED", 0)
    path.write_bytes(image_of(loose, constants))
    assert [re.sub(r"\d+", "N", f.text) for f in check_image(path).faults if f.kind != "main road lines"] == [               # `ground` has none for it
        "only N % of its streets hang together: the software refuses long routes over loose pieces"]


def test_roads_alone_need_their_own_option(tmp_path, constants, full_osm):
    path = tmp_path / "roads.iso"
    graph = build_graph(full_elements())
    path.write_bytes(build_image(build_database(graph, constants, PLACE, grid=GRID).data, constants, "Testham", 54321))
    assert main([str(path), "--osm", str(full_osm), "--roads-only"]) == 0
    kinds = {f.kind for f in check_image(path, read_osm(full_osm)).faults}
    assert {"private streets", "turn restrictions", "barriers", "addresses", "service roads"} <= kinds
    c = Copy(tmp_path, path.read_bytes())
    put(">I", parameters(5), 1)(c)
    assert [f.text for f in c.check().faults] == ["the record of layer 0x14 has parameters, but the disc has no such layer: its scales are empty"]


def test_passes_with_the_ground_of_the_builder(tmp_path, full_data, full_osm, constants):
    pytest.importorskip("shapely")
    path = tmp_path / "map.iso"
    path.write_bytes(build_image(build_map(full_data, constants, PLACE, grid=GRID).data, constants, "Testham", 54321))
    report = check_image(path, read_osm(full_osm))
    assert not report.faults and any("names of areas" in fact and " 0 names of areas" not in fact for fact in report.facts)


def test_a_part_of_the_input(tmp_path, full_data, full_osm, constants):
    path = tmp_path / "map.iso"
    path.write_bytes(image_of(full_data, constants, (*lonlat((2200, 100)), *lonlat((2300, 600)))))          # the tile in the south-east
    report = check_image(path, read_osm(full_osm), partial=True)
    assert not report.faults and any("whose street is not" in fact and "2 found" in fact for fact in report.facts), report.facts
    assert {"coverage"} <= {f.kind for f in check_image(path, read_osm(full_osm)).faults}


# ------------------------------------------------------------------ points of interest
SIGHTS = [                                                                                   # way, category, name, place in steps, tags, more
    (12, 12, "bp", (1450, 603), {"amenity": "fuel", "brand": "BP"}, {"brand": "bp"}),
    (12, 12, "shell", (2200, 836), {"amenity": "fuel", "name": "Shell"}, {"brand": "shell"}),            # in the next tile
    (12, 12, "garage", (2200, 830), {"amenity": "fuel", "name": "Garage"}, {}),
    (32, 14, "car park mill lane", (500, 84), {"amenity": "parking", "access": "yes"}, {}),
    (13, 37, "ye olde fort", (1903, 400), {"historic": "fort", "name": "Ye Olde Fort"}, {"national": True}),
    (12, 48, "testham", (1000, 500), None, {}),
    (10, 57, "the bell, inn", (1000, 108), {"amenity": "pub", "name": "The Bell, Inn"}, {}),
    (36, 57, "the bell, inn", (2000, 1140), {"amenity": "pub", "name": "The Bell, Inn", "brand": "Inns"}, {"brand": "inns"}),
    (38, 57, "zum krug", (1300, 1243), {"amenity": "pub", "name": "Zum Krug", "brand": "Zack"}, {"brand": "zack"})]


@pytest.fixture(scope="module")
def sights_osm(tmp_path_factory):
    path = tmp_path_factory.mktemp("osm") / "sights.json"
    nodes = [{"type": "node", "id": 400 + i, "lon": lonlat(at)[0], "lat": lonlat(at)[1], "tags": tags}
             for i, (_, _, _, at, tags, _) in enumerate(SIGHTS) if tags]
    path.write_text(json.dumps({"elements": full_elements() + nodes}), encoding="utf-8")
    return path


def image_with(data, constants, sights=SIGHTS):
    pois = tuple(poi_on(data, way, category, name, *at, **more) for way, category, name, at, _, more in sights)
    return image_of(replace(data, pois=PoisFound(pois)), with_poi_blocks(constants))


@pytest.fixture(scope="module")
def with_sights(full_data, constants):
    return image_with(full_data, constants)


def test_passes_with_points_of_interest(tmp_path, with_sights, sights_osm, capsys):
    path = tmp_path / "sights.iso"
    path.write_bytes(with_sights)
    code = main([str(path), "--osm", str(sights_osm)])
    out = capsys.readouterr().out
    print(out)
    assert code == 0 and "points of interest: 9 in 5 categories" in out and "1 in the list of the country" in out and " 9 symbols" in out
    assert "12: 3 of 3, 14: 1 of 1, 37: 1 of 1, 48: 1, 57: 3 of 3" in out


def test_a_point_at_the_far_end_of_a_long_drive(tmp_path, full_data, constants):
    """A car park 800 m from its street, where the drive to it begins. Without that drive, or with one to another street, it is a fault."""
    path, osm = tmp_path / "map.iso", tmp_path / "map.json"
    path.write_bytes(image_with(full_data, constants, [(32, 14, "deep wood", (500, 84), {}, {})]))
    places = {300: (400, -540), 301: (420, -540), 302: (420, -520), 303: (400, -520)}

    def kinds(drive):
        nodes = [{"type": "node", "id": i, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for i, p in places.items()]
        ways = [{"type": "way", "id": 300, "nodes": [300, 301, 302, 303, 300], "tags": {"amenity": "parking", "name": "Deep Wood"}}]
        ways += [{"type": "way", "id": 301, "nodes": drive, "tags": {"highway": "service", "service": "driveway"}}] if drive else []
        osm.write_text(json.dumps({"elements": full_elements() + nodes + ways}), encoding="utf-8")
        report = check_image(path, read_osm(osm), partial=True)
        return {f.kind for f in report.faults}, any("more than 750 m from their object, where its drive meets the street: 1" in fact for fact in report.facts)

    assert kinds([303, 24]) == (set(), True)                                             # 24 is on Mill Lane
    assert kinds(None) == kinds([303, 31]) == ({"points of the input"}, False)


def test_roads_far_away_may_be_missing_when_a_historic_route_brought_them(tmp_path, full, full_osm):
    """The disc has none of them. Without that relation, or with one of another kind, their absence is a fault."""
    path = tmp_path / "map.iso"
    path.write_bytes(full)
    far = [{"type": "node", "id": 500 + i, "lon": lonlat(xy)[0], "lat": lonlat(xy)[1]} for i, xy in enumerate(((90000, 90000), (95000, 90000)))]
    far.append({"type": "way", "id": 600, "nodes": [500, 501], "tags": {"highway": "primary", "name": "Old Street"}})

    def report(**tags):
        relation = {"type": "relation", "id": 601, "members": [{"type": "way", "ref": 600, "role": ""}], "tags": tags}
        more = tmp_path / "more.json"
        more.write_text(json.dumps({"elements": json.loads(full_osm.read_text(encoding="utf-8"))["elements"] + far + [relation]}), encoding="utf-8")
        return check_image(path, read_osm(more))

    for tags in ({"type": "route", "historic": "roman_road"}, {"type": "multipolygon", "leisure": "park", "name": "Green"}):
        found = report(**tags)
        assert not found.faults and any("not on the disc: 1" in fact for fact in found.facts)
    assert {f.kind for f in report(type="boundary", boundary="administrative").faults} == {"coverage"}


def test_a_map_without_points_of_interest_says_so(tmp_path, full):
    assert "points of interest: none" in Copy(tmp_path, full).check().facts


def details(section, record=0, size=0, extra=0):
    return lambda c: scale_part(c, 0x10, section, record, size) + extra


def symbol(record, extra):
    return lambda c: c.blocks[0x06][0] + 32 + 28 * record + extra


def closing_lost(c):
    block = c.blocks[0x0C][0]
    at, n = struct.unpack_from(">HH", c.data, block + 20)
    c.add16(block + at + 12 * n + 10, -12)


def side_turned(c):
    for i in range(struct.unpack_from(">H", c.data, c.blocks[0x10][0] + 26)[0]):
        at = scale_part(c, 0x10, 4, i, 8) + 6
        c.data[at + 1] ^= c.data[at + 1] < 2


def same_in_all(field, form, change):
    """Change a value of the first point in all of its records."""
    def damage(c):
        block, n = c.blocks[0x10][0], struct.unpack_from(">H", c.data, c.blocks[0x10][0] + 10)[0]
        records = [scale_part(c, 0x10, 1, i, 40) for i in range(n)]
        number = c.data[records[0] + 28:records[0] + 32]
        for at in records:
            if c.data[at + 28:at + 32] == number:
                link = block + struct.unpack_from(">H", c.data, at + 8)[0]
                where = link + 4 if field == "link" else at + field
                struct.pack_into(form, c.data, where, change(struct.unpack_from(form, c.data, where)[0]))
    return damage


POINT_FAULTS = {
    "categories offered": (lambda c: c.add16(c.blocks[0x07][0] + 10, -1), "0x07 offers the categories .12, 14, 37, 48., the lists of the towns"),
    "category of a list": (lambda c: c.add16(scale_part(c, 0x0C, 3) + 8, 100), "the categories of .* are not in order"),
    "closing record": (closing_lost, "section 3 of block .* has no closing record"),
    "number of lists": (lambda c: c.add16(scale_part(c, 0x0C, 1) + 10, -1), "its towns or countries name"),
    "number in one list": (lambda c: c.add16(details(1, 3, 40, 30)(c), 1), "its records differ|it is in the lists of"),
    "town of a record": (lambda c: c.add16(details(1, 2, 40, 16)(c), 1), "is filed in"),
    "side": (side_turned, "it says side ., but is on the"),
    "segment": (same_in_all("link", ">H", lambda v: v + 32), "its street is|m from its segment"),
    "no segment": (same_in_all("link", ">H", lambda v: v + 2), "is no segment"),
    "place": (same_in_all(0, ">i", lambda v: v + 64 * 40), "m from its segment"),
    "symbol moved": (lambda c: c.add16(symbol(0, 6)(c), 1), "its place or brand is not that of"),
    "symbol without its brand": (put(">H", lambda c: next(symbol(i, 12)(c) for i in range(9) if c.data[symbol(i, 13)(c)]), 0), "its place or brand"),
    "symbol of another record": (lambda c: c.add16(symbol(0, 4)(c), 8), "does not name the record of that point"),
    "symbol of another category": (lambda c: c.add16(symbol(0, 10)(c), 1), "does not name the record of that point"),
    "flag": (lambda c: c.data.__setitem__(symbol(0, 15)(c), c.data[symbol(0, 15)(c)] ^ 1), "its flag is "),
    "symbol lost": (lambda c: c.add16(c.blocks[0x06][0] + 10, -1), "1 points of interest are not on the map just once"),
    "chain": (put(">I", lambda c: c.blocks[0x10][0] + 0x28, 0x100), "wrong neighbours in its chain"),
}


@pytest.mark.parametrize("name", POINT_FAULTS)
def test_finds_the_fault_in_the_points_of_interest(tmp_path, with_sights, name):
    damage, message = POINT_FAULTS[name]
    c = Copy(tmp_path, with_sights)
    damage(c)
    faults = c.check().faults
    assert any(f.kind == "points" and re.search(message, f.text) for f in faults), faults


def test_finds_a_brand_list_or_name_out_of_order(tmp_path, with_sights):
    c = Copy(tmp_path, with_sights.replace(b"zum krug\0", b"aum krug\0"))
    assert any("the names are not in order" in f.text or "leads to" in f.text for f in c.check().faults)
    c = Copy(tmp_path, with_sights.replace(b"ye olde fort\0", b"ye.olde-fort\0"))
    assert any("has letters that no name on the donor has" in f.text for f in c.check().faults)
    c = Copy(tmp_path, with_sights)
    brands = scale_part(c, 0x0C, 5)
    a, b = bytes(c.data[brands:brands + 8]), bytes(c.data[brands + 12:brands + 20])
    c.data[brands:brands + 8], c.data[brands + 12:brands + 20] = b, a                         # the lists of two brands change places
    assert any("these are not the points of that brand" in f.text for f in c.check().faults)


@pytest.mark.parametrize("change, message", [
    (lambda s: [(*s[0][:2], "esso", *s[0][3:]), *s[1:]], "'esso' of category 12 at .* no such object"),
    (lambda s: [(12, 48, "eastham", *s[5][3:]), *s[:5], *s[6:]], "'eastham' of category 48 .* no such object"),
    (lambda s: [(13, 11, *s[4][2:]), *s[:4], *s[5:]], "'ye olde fort' of category 11"),
])
def test_finds_a_point_that_is_not_in_the_input(tmp_path, full_data, sights_osm, constants, monkeypatch, change, message):
    path = tmp_path / "map.iso"
    monkeypatch.setattr(checker.Extract, "RING_REACH", 700.0)
    path.write_bytes(image_with(full_data, constants, change(SIGHTS)))
    faults = check_image(path, read_osm(sights_osm)).faults
    assert {f.kind for f in faults} == {"points of the input"} and re.search(message, faults[0].text), faults


def test_finds_a_category_that_lost_its_points(tmp_path, full_data, sights_osm, constants, monkeypatch):
    path = tmp_path / "map.iso"
    path.write_bytes(image_with(full_data, constants, SIGHTS[:3] + SIGHTS[8:]))
    report = check_image(path, read_osm(sights_osm))
    assert not report.faults and any("does not have: 14: 1, 37: 1" in fact for fact in report.facts)     # may be the wish of the user
    monkeypatch.setattr(checker.Extract, "FEW", 3)
    assert [f.text for f in check_image(path, read_osm(sights_osm)).faults] == ["category 57 has 1 points, the input has 3"]
    path.write_bytes(image_with(full_data, constants, SIGHTS[:6]))
    assert [f.text for f in check_image(path, read_osm(sights_osm)).faults] == ["category 57 is not on the disc, the input has 3 objects of it"]


def test_finds_brands_that_are_lost_or_wrong(tmp_path, full_data, sights_osm, constants, monkeypatch):
    path = tmp_path / "map.iso"

    def faults(*brands):
        sights = [(*s[:5], {"brand": brand} if brand else {}) for s, brand in zip(SIGHTS, brands)]
        path.write_bytes(image_with(full_data, constants, sights + SIGHTS[len(sights):]))
        return [f.text for f in check_image(path, read_osm(sights_osm)).faults]
    assert faults("bp", "") == []                                                     # "Shell" has no brand in its tags
    assert re.match("'bp' of category 12 at .* has the brand 'shell', the input 'BP'", *faults("shell"))
    monkeypatch.setattr(checker.Extract, "FEW", 1)
    assert "1 of 1 points of category 12 whose object has a brand are on the disc without one" in faults("")


# ------------------------------------------------------------------ the reading of the tags
def test_reading_of_the_tags_of_points_of_interest():
    kinds = lambda text, **more: sorted(point_categories({**dict(part.split("=") for part in text.split()), **more}))
    assert kinds("amenity=fuel") == [12] and kinds("amenity=pub") == [] and kinds("amenity=pub name=Bell") == [57]
    assert kinds("amenity=bank atm=yes name=B") == [23, 30] and kinds("amenity=pharmacy healthcare=pharmacy brand=B") == [46]
    assert [kinds("amenity=parking " + t) for t in ("", "name=P", "name=P access=private", "fee=yes parking=lane", "park_ride=yes")] == [[], [14], [], [], [15]]
    assert kinds("tourism=information information=board name=I") == [] and kinds("tourism=information information=office name=I") == [31]
    assert kinds("historic=memorial name=M") == [] and kinds("historic=memorial name=M wikidata=Q1") == [37]
    assert kinds("amenity=fuel disused=yes") == [] and kinds("shop=vacant amenity=fuel") == []
    assert kinds("shop=car name=S") == kinds("shop=car_repair brand=S") == [11] and kinds("shop=motorcycle_repair name=S") == [59]
    assert point_letters("Jinshi \u9526\u98df") == point_letters("jinshi") == "jinshi" and point_letters("\u0110\u1ea5t C\u1ea3ng") == "dat cang"
    assert point_letters("\u6771\u4eac") == "" and point_letters("\u00d8st") == "\u00f8st"
    assert point_letters("Burger\u2122 Bar") == "burger bar" and point_letters("\u02bbOhana") == "ohana"
    assert point_letters("Queen Mary\u2019s  Caf\u00e9-Bar") == point_letters("queen mary's caf\u00e9 bar") == "queen marys cafe bar"


def test_reading_of_tags():
    assert [who_may_pass(t) for t in ({}, {"access": "private"}, {"access": "no", "motor_vehicle": "destination"},
                                      {"access": "agricultural;private"},
                                      {"motorcar": "yes", "access": "no"}, {"vehicle": "no"})] == [
        None, "some", "destination", "some", "all", "none"]
    tags = lambda text: dict(part.split("=") for part in text.split())
    assert [barrier_of(tags(t)) for t in (
        "barrier=bollard", "barrier=bollard maxwidth=2", "barrier=bollard bollard=rising", "barrier=gate", "barrier=gate motor_vehicle=no",
        "barrier=gate access=yes", "barrier=bollard locked=yes", "barrier=lift_gate access=private", "barrier=height_restrictor", "barrier=kerb")
            ] == ["closed", "open", "gate", "gate", "closed", "open", "gate", "gate", "open", "open"]
    limited = lambda limit, highway="residential": slow({"highway": highway, "maxspeed": limit})
    assert all(map(limited, ("20 mph", "20mph", "5 mph", "30", "32", "30 km/h", "walk", "DE:zone30", "FR:30", "BE:living_street", "GB:zone:20")))
    assert not any(map(limited, ("21 mph", "30 mph", "33", "signals", "20 mph;30 mph", "", "GB:zone30", "FR:urban", "zone", "living_street")))
    assert not slow({"highway": "residential"}) and slow({"highway": "living_street"}) and not limited("50", "living_street") and limited("none", "living_street")
    assert signed_limit({"maxspeed": "signals", "source:maxspeed": "DE:zone:30"}) == 30 and signed_limit({"maxspeed": "50", "zone:maxspeed": "DE:30"}) == 50
    assert limited("FR:zone 30") and limited("GB:30 km/h") and not limited("\u0663\u0660") and not limited("3 0")
    assert signed_limit({"source:maxspeed": "2019"}) is None and signed_limit({"source:maxspeed": "30"}) is None
    assert road_numbers("A1(M);a20; B 2173 ;NCN 4") == ("a1 m", "a20") and road_numbers("E15") == ()
    assert [house_numbers(t) for t in ("12A", "12-16", "3;5", "Flat 2", "0")] == [{12}, {12, 16}, {3, 5}, set(), set()]


def test_range_of_a_run():
    none = 0x7FFF
    assert range_of([(1, 2, 9, 8, 2), (none, 20, none, 14, 2)]) == (2, 20, 1, 9)
    assert range_of([(3, none, 8, none, 1)]) == (4, 8, 3, 7) and range_of([(none,) * 4 + (0,)]) == (none,) * 4


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="processes are not shared out here")
def test_several_processes_give_the_same_report(tmp_path, good, osm):
    c = Copy(tmp_path, good)
    osm.write_text(json.dumps({"elements": elements({**NODES, 6: (1000, 504)}, MORE_WAYS + [(30, [7, 5], {"highway": "residential", "name": "New Road"})])}))
    for damage in (lambda c: None, split_street, equal_bearings):
        damage(c)
        alone = c.check(read_osm(osm))
        assert alone.faults and [c.check(read_osm(osm), jobs=n).text(50) for n in (2, 5)] == [alone.text(50)] * 2


def test_tasks_shared_out_keep_their_order():
    tasks = [lambda i=i: i * i for i in range(9)]
    assert checker.all_of(tasks, 1) == [i * i for i in range(9)] and checker.in_pieces([], 3) == []
    assert [x for piece in checker.in_pieces(range(50), 3) for x in piece] == list(range(50))
    if sys.platform.startswith("linux"):
        assert checker.all_of(tasks, 4, first=(8, 2)) == [i * i for i in range(9)]
        with pytest.raises(ZeroDivisionError):
            checker.all_of([*tasks, lambda: 1 // 0], 2)


def test_the_quick_ways_of_the_checker_find_what_looking_at_everything_finds():
    r = random.Random(5)
    for _ in range(60):
        cell = checker.LeastSteps.CELL
        lines = [tuple((r.randrange(-20, 21) * cell / 2, r.randrange(-20, 21) * cell / 2) for _ in range(2)) for _ in range(r.choice((3, 40)))]
        index = checker.LeastSteps(lines)
        for p in [(r.randrange(-90, 91) * cell / 8, r.randrange(-90, 91) * cell / 8) for _ in range(20)]:
            assert index.of(p) == min(checker.steps_to_line(p, a, b) for a, b in lines)

    def joined(lines, a, b):
        seen, todo = {a}, [a]
        while todo:
            here = todo.pop()
            more = {q for ends in lines for p, q in (ends, ends[::-1]) if p == here} - seen
            seen |= more
            todo += more
        return b in seen

    for _ in range(300):
        lines = {i: (r.randrange(8), r.randrange(8)) for i in range(r.randrange(1, 14))}
        assert checker.only_ways(lines) == {i for i, (a, b) in lines.items() if a != b and not joined([ends for k, ends in lines.items() if k != i], a, b)}


def test_the_facts_about_the_classes_are_told(tmp_path, full, full_osm):
    path = tmp_path / "map.iso"
    path.write_bytes(full)
    assert any(fact.startswith("tertiary roads of the input by the rule 'all'") for fact in check_image(path, read_osm(full_osm)).facts)
