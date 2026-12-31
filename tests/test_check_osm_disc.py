"""tools/verify/check_osm_disc.py: it passes on a small made-up disc, and finds each fault put into a copy (no disc, no OSM data)."""
import json
import re
import struct

import pytest

from carin.osm.disc import build_database, build_image
from carin.osm.graph import build_graph
from carin.parser.cf1.tile00 import Tile00
from carin.parser.iso import IsoImage
from carin.serializer.database import FRONT_IDS, SECTOR, CountryRecord, DonorConstants
from tests.osm_fixture import GRID, NODES, PLACE, TABLE, WAYS, elements, lonlat
from tools.verify.check_osm_disc import check_image, main, read_graph, read_osm, spelling

TABLE_AT, MAP_AT = 0xA6, 0x21C
MAP_TYPES = (0x00, 0x16, 0x06, 0x07, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x12, 0x13)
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
    return DonorConstants(TABLE, bytes(sb), head, (bytes(8),) * 12, bytes(0x100), bytes(28) + b"\0\1\0\0", BIBLIOGRAPHY,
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
    a[0], a[3], b[0], b[3] = b[0], b[3], a[0], a[3]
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
    assert not c.check(read_osm(osm)).faults

    def check(ways=MORE_WAYS, nodes=NODES):
        osm.write_text(json.dumps({"elements": elements(nodes, ways)}), encoding="utf-8")
        return c.check(read_osm(osm)).faults
    faults = check(MORE_WAYS + [(30, [7, 5], {"highway": "residential", "name": "New Road"})])
    assert any(f.kind == "name set" and "'new road'" in f.text and "not on the disc" in f.text for f in faults)
    faults = check(MORE_WAYS[:-1])
    assert any(f.kind == "name set" and "'birch row'" in f.text and "not in the input" in f.text for f in faults)
    faults = check(nodes={**NODES, 6: (1000, 504)})                                   # four steps to the north
    assert {f.kind for f in faults} == {"geometry"}
    far = {**NODES, 40: (100, 7000), 41: (300, 7000)}                                 # in a tile the disc does not have
    ways = MORE_WAYS + [(31, [40, 41], {"highway": "residential", "name": "Far Road"})]
    assert "coverage" in {f.kind for f in check(ways, far)}
    assert not c.check(read_osm(osm), partial=True).faults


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


def test_reads_a_graph_file(tmp_path):
    graph = {"nodes": [{"id": i, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for i, p in NODES.items()],
             "segments": [{"from": 1, "to": 3, "shape": [lonlat(NODES[2])], "highway": "residential", "name": "Zebra Road"},
                          {"from": 6, "to": 11, "shape": [], "highway": "service", "name": None}]}
    path = tmp_path / "graph.json"
    path.write_text(json.dumps(graph), encoding="utf-8")
    way, = read_graph(path)
    assert way.name == "zebra road" and way.points[1] == (GRID.x0 + 1900 * 64, GRID.y0 + 110 * 64)
    assert spelling("Łódź É") == "?ódz é"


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
    assert not report.faults and "search: list of 'testham': 5 street records" in report.facts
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
