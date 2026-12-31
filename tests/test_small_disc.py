"""The small map disc: database and ISO 9660 writers, with a made-up network and made-up donor constants (no disc)."""
import struct
from dataclasses import replace

import pytest

from carin.osm.disc import ATTRIBUTION, build_database, build_image, default_cd_id
from carin.osm.graph import build_graph
from carin.parser.cf1.tile00 import TileError
from carin.parser.geometry import road_segments
from carin.parser.iso import CarinVolume, IsoImage, to_carin
from carin.parser.spatial import SpatialIndex
from carin.serializer.database import (FRONT_IDS, SECTOR, CountryRecord, Database, DonorConstants, bibliography_with_id,
                                       build_cell, read_constants)
from carin.serializer.iso9660 import build_iso
from carin.serializer.scale_layer import MAIN_ROAD, ROAD, Line, build_scale_layer, clip_line
from tests.osm_fixture import GRID, NODES, PLACE, TABLE, elements, lonlat

MAP_TYPES = (0x00, 0x16, 0x06, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x07, 0x12, 0x13)
MAP_AT, TABLE_AT = 0x21C, 0xA6
BIBLIOGRAPHY = b"CD-ID  12345\rDB-REL  34\rBSW-REL 1.0\r"


def made_up_constants() -> DonorConstants:
    superblock = bytearray(SECTOR)
    struct.pack_into(">IHBB", superblock, 0, 1, 0x12, 0, 0)
    struct.pack_into(">H", superblock, 0x1A, 34)
    struct.pack_into(">H", superblock, 0x22, 8)
    struct.pack_into(">HH", superblock, 0x28, TABLE_AT, len(TABLE))
    for i, item in enumerate(TABLE.items()):
        struct.pack_into(">HH", superblock, TABLE_AT + 4 * i, *item)
    struct.pack_into(">HH", superblock, 0x4C, MAP_AT, len(MAP_TYPES))
    for i, t in enumerate(MAP_TYPES):
        struct.pack_into(">HHIII", superblock, MAP_AT + 16 * i, t, 0, 0xAAAA01, 0xBBBB01, 0xCCCC01)
    params = tuple(struct.pack(">4H", i, i, i, i) for i in range(12))
    words = bytes(8) + struct.pack(">6I", 0, 11, 12, 13, 10, 0x00010000)
    country = struct.pack(">28x4H3H4x2s8x", 1, 2, 3, 4, 1, 0, 223, b"mu")            # drives on the left
    return DonorConstants(TABLE, bytes(superblock), bytes(range(12)), params, b"tail".ljust(0x100, b"\0"), words, BIBLIOGRAPHY,
                          countries={223: CountryRecord(2, country)})


@pytest.fixture(scope="module")
def constants():
    return made_up_constants()


@pytest.fixture(scope="module")
def built(constants):
    return build_database(build_graph(elements()), constants, PLACE, grid=GRID)


@pytest.fixture()
def disc(tmp_path, built, constants):
    path = tmp_path / "map.iso"
    path.write_bytes(build_image(built.data, constants, "Testham", 54321))
    image = IsoImage(str(path))
    yield image
    image.close()


def test_iso_fields(tmp_path):
    data = build_iso([("BIBLIOGR", b"b" * 10), ("COPYRIGH", b""), ("CARINDB", b"d" * 5000), ("ABSTRACT", b"a")], "NAV_DB_X")
    assert len(data) == 302 * 2048
    pvd = data[16 * 2048:17 * 2048]
    assert pvd[:8] == b"\1CD001\1\0" and pvd[40:72] == b"NAV_DB_X".ljust(32) and pvd[190:318] == b"CARIN".ljust(128)
    for at, value, size in ((80, 302, 4), (120, 1, 2), (124, 1, 2), (128, 2048, 2), (132, 10, 4)):
        assert pvd[at:at + size] == value.to_bytes(size, "little") and pvd[at + size:at + 2 * size] == value.to_bytes(size, "big")
    assert [pvd[at:at + 37].strip() for at in (702, 739, 776)] == [b"COPYRIGH", b"ABSTRACT", b"BIBLIOGR"]
    assert pvd[881] == 1 and data[17 * 2048:17 * 2048 + 7] == b"\xffCD001\1"
    root = struct.unpack_from("<I", pvd, 158)[0]
    little, big = (struct.unpack_from(f, pvd, at)[0] for f, at in (("<I", 140), (">I", 148)))
    assert struct.unpack_from("<BBIH", data, little * 2048) == struct.unpack_from(">BBIH", data, big * 2048) == (1, 0, root, 1)
    names, pos = [], root * 2048
    while data[pos]:
        r = data[pos:pos + data[pos]]
        assert len(r) % 2 == 0 and struct.unpack_from("<II", r, 2)[0] == struct.unpack_from(">I", r, 6)[0]
        assert struct.unpack_from("<I", r, 10)[0] == struct.unpack_from(">I", r, 14)[0]
        names.append(r[33:33 + r[32]])
        pos += data[pos]
    assert names == [b"\0", b"\1", b"ABSTRACT", b"BIBLIOGR", b"CARINDB", b"COPYRIGH"]
    path = tmp_path / "a.iso"
    path.write_bytes(data)
    image = IsoImage(str(path))
    assert image.read(image.files["/CARINDB"], 0, 9999) == b"d" * 5000
    image.close()


def test_iso_refuses_what_the_unit_or_the_standard_would_not_take():
    for files, volume in (([("A", b"")], "MY_DISC"), ([("lower", b"")], "NAV_DB"), ([("A", b""), ("A", b"")], "NAV_DB")):
        with pytest.raises(ValueError):
            build_iso(files, volume)
    big = build_iso([("A", bytes(400 * 2048))], "NAV_DB")
    assert len(big) == 421 * 2048 == struct.unpack_from("<I", big, 16 * 2048 + 80)[0] * 2048


def test_disc_reopens_with_the_parser(disc, built):
    assert disc.read(disc.files["/COPYRIGH"], 0, 999).decode() == ATTRIBUTION + "\r\n"
    assert disc.read(disc.files["/BIBLIOGR"], 0, 999) == BIBLIOGRAPHY.replace(b"12345", b"54321")
    vol = CarinVolume(disc)
    assert (vol.sector_size, vol.db_rel, vol.layout) == (2048, 34, TABLE)
    blocks = list(vol.walk())
    assert [b.type for b in blocks] == [0x12, 0x13, 0x07, 0x0B, 0x0A, 0x0D, 0x0C, 0x0F, 0x0E, 0, 0, 0,
                                        0x09, 0x08, 0x16, 0x16, 0x09, 0x08]
    assert sum(b.length for b in blocks) * 2048 == len(built.data) == disc.files["/CARINDB"].size
    assert all(b.usize == 0 for b in blocks)


def test_index_leads_to_the_tiles(disc, built):
    index = SpatialIndex(CarinVolume(disc))
    assert [l.index for l in index.grid_layers()] == [0, 7]
    for key, block_id in built.block_ids.items():
        x0, y0, x1, y1 = GRID.box(key)
        for x, y in ((x0, y0), (x1 - 1, y1 - 1), ((x0 + x1) // 2, (y0 + y1) // 2)):
            assert index.tile_at_xy(0, x, y) == block_id
    assert index.tile_at_xy(0, *(v + 1 for v in GRID.box((3, 7))[:2])) is None      # no tile there
    assert index.tile_at_xy(0, GRID.x0 - 1, GRID.y0) is None                        # outside the root
    found = {index.tile_at_xy(7, GRID.x0 + 5, y) for y in (GRID.y0 + 5, GRID.y0 + GRID.side - 5)}
    assert found == set(built.lines)
    # a street found by position, with its name
    vol = index.vol
    tile = vol.block(index.tile_at_xy(0, *to_carin(*lonlat(NODES[7]))) >> 8)
    assert "ring close" in {s["name"] for s in road_segments(tile.payload, vol.layout)}


def test_block_map_names_first_last_and_grid(built, constants):
    entries = {struct.unpack_from(">H", built.data, MAP_AT + 16 * i)[0]: struct.unpack_from(">3I", built.data, MAP_AT + 16 * i + 4)
               for i in range(len(MAP_TYPES))}
    ids = list(built.block_ids.values())
    assert entries[0x00][1:] == (ids[0], ids[-1]) and entries[0x16][1:] == (min(built.lines), max(built.lines))
    for t, layer in ((0x00, 0), (0x16, 7)):
        grid = struct.unpack_from(">I", built.data, 2 * 2048 + 0x14 + 28 * layer)[0]
        assert entries[t][0] == grid and built.data[(grid >> 8) * 2048 + 5] == 0x08
        assert built.data[2 * 2048 + 0x14 + 28 * layer + 20:][:8] == constants.layer_params[layer]
    assert entries[0x06] == (0, 0, 0) and entries[0x0D] == (0, 0x501, 0x501) and entries[0x0E] == (0, 0x801, 0x801)
    assert entries[0x07] == (0, 0x201, 0x201)
    changed = {i for i in range(SECTOR) if built.data[i] != constants.superblock[i]}
    assert built.data[0x0C:0x14] == built.data[0x44:0x4C] == struct.pack(">IHH", 0x301, 12, 1)         # one country
    assert changed and all(MAP_AT <= i < MAP_AT + 16 * len(MAP_TYPES) or i in range(0x0C, 0x14) or i in range(0x44, 0x4C)
                           for i in changed)


def test_constants_are_read_back(disc, constants):
    vol = CarinVolume(disc)
    got = read_constants(vol, *lonlat(NODES[1]))
    assert got.directory_head == constants.directory_head and got.street_words == constants.street_words
    assert got.directory_tail.rstrip(b"\0") == b"tail" and got.layer_params[7] == constants.layer_params[7]
    assert got.countries == constants.countries and len(got.taken) == 5 and "sector 9" in got.taken[2]


def test_blocks_can_be_placed_before_the_tiles(constants):
    db = Database(constants)
    early = db.reserve(0x0D, 5000)                                           # three sectors, right after the start blocks
    late = db.append(struct.pack(">IHBB", 0, 0x0C, 0, 0) + b"x")
    assert (early, late) == (0x503, 0x801)
    with pytest.raises(ValueError, match="not filled"):
        db.build()
    db.fill(early, struct.pack(">IHBBI", 0, 0x0D, 0, 0, late))
    db.fill(FRONT_IDS[0x0A], struct.pack(">IHBB", 0, 0x0A, 0, 0) + b"countries")
    data = db.build()
    assert len(data) == 9 * SECTOR and struct.unpack_from(">IHBBI", data, 5 * SECTOR) == (early, 0x0D, 0, 0, late)
    assert data[4 * SECTOR:][:17] == bytes.fromhex("00000401000a0000") + b"countries"
    entry = MAP_AT + 16 * MAP_TYPES.index(0x0D)
    assert struct.unpack_from(">3I", data, entry + 4) == (0, early, early)


def test_database_refuses_mistakes(constants):
    db = Database(constants)
    with pytest.raises(ValueError, match="reserved for type"):
        db.fill(db.reserve(0x0D, 1), struct.pack(">IHBB", 0, 0x0C, 0, 0))
    with pytest.raises(ValueError, match="room for"):
        db.fill(db.reserve(0x0D, 1), struct.pack(">IHBB", 0, 0x0D, 0, 0) + bytes(SECTOR))
    with pytest.raises(ValueError, match="1 to 255"):
        db.reserve(0x0D, 256 * SECTOR)
    db = Database(constants)
    db.append(struct.pack(">IHBB", 0, 0x33, 0, 0))
    with pytest.raises(ValueError, match="no entry for type 0x33"):
        db.build()
    with pytest.raises(ValueError, match="overlaps"):
        build_cell((0, 0, 128), {0x501: (0, 0, 64, 64), 0x601: (0, 0, 64, 64)})


def test_cd_id():
    assert bibliography_with_id(BIBLIOGRAPHY, 77).startswith(b"CD-ID  00077\rDB-REL")
    for bad in (12345, 0, 100_000):
        with pytest.raises(ValueError):
            bibliography_with_id(BIBLIOGRAPHY, bad)
    assert default_cd_id(b"a") != default_cd_id(b"b") and 90_000 <= default_cd_id(b"a") <= 99_999


def test_scale_layer_records():
    box = (1000 * 64, 2000 * 64, 1000 * 64 + 524_288, 2000 * 64 + 262_144)
    at = lambda u, v: (box[0] + 64 * u, box[1] + 64 * v)
    lines = [Line(ROAD, None, 12, (at(0, 0), at(5, 5))), Line(MAIN_ROAD, "a20", 4, (at(1, 1), at(1, 1001), at(9, 9)))]
    d = build_scale_layer(box, lines, 223)
    s0, n0, s1, n1, s2, n2, s3, n3, _, _, e5, n5 = struct.unpack_from(">12H", d, 8)
    assert (n0, n1, n2, n3, n5) == (3, 0, 2, 5, 1) and struct.unpack_from(">4iHH", d, 32) == (*box, 1, 6)
    assert [struct.unpack_from(">BBH", d, s0 + 4 * i) for i in range(4)] == [
        (3, 0, s1), (MAIN_ROAD, 1, s2), (ROAD, 1, s2 + 16), (0, 0, s2 + 32)]
    name, first, metres, _, form, _, country = struct.unpack_from(">HHIHHHH", d, s2)
    assert (d[name:name + 4], first, form, country) == (b"a20\0", s3, 4, 223)
    assert metres == pytest.approx(2 * 1000 * 64 / 5_555_555.6 * 111_320, rel=0.01)
    assert [struct.unpack_from(">HH", d, s3 + 4 * i) for i in range(5)] == [(1, 1), (1, 1001), (9, 9), (0, 0), (5, 5)]
    two = build_scale_layer(box, [Line(ROAD, label, 12, (at(0, 0), at(5, n))) for n, label in enumerate((None, "a1", None, "b2"))], 223)
    s2, _, _, _, _, _, e5 = struct.unpack_from(">7H", two, 16)
    records = [struct.unpack_from(">HHIHHHH", two, s2 + 16 * i) for i in range(5)]
    assert [r[5] - e5 for r in records] == [0, 0, 4, 4, 8]                                      # the lines with a number: 1 and 3
    assert [two[struct.unpack_from(">H", two, records[i][5])[0]:][:3] for i in (1, 3)] == [b"a1\0", b"b2\0"]
    with pytest.raises(ValueError, match="inside the box"):
        build_scale_layer(box, [Line(ROAD, None, 12, ((0, 0), at(5, 5)))], 223)
    with pytest.raises(ValueError, match="64 KiB"):
        build_scale_layer(box, [Line(ROAD, None, 12, (at(0, 0), at(5, 5)) * 9000)], 223)


def test_clip_line():
    box = (0, 0, 100, 100)
    assert clip_line([(10, 10), (50, 50), (90, 10)], box) == [((10, 10), (50, 50), (90, 10))]
    assert clip_line([(50, 50), (150, 50), (150, 60), (50, 60)], box) == [((50, 50), (100, 50)), ((100, 60), (50, 60))]
    assert clip_line([(200, 200), (300, 300)], box) == []


def test_map_without_main_roads_has_no_scale_layer(constants):
    g = build_graph(elements(ways=[(1, [1, 2], {"highway": "residential", "name": "Only Road"})]))
    m = build_database(g, constants, PLACE, grid=GRID)
    assert m.lines == {} and len(m.tiles) == 1
    with pytest.raises(ValueError, match="no roads"):
        build_database(g, constants, PLACE, box=(10.0, 10.0, 10.1, 10.1))
    with pytest.raises(TileError, match="layout"):
        build_database(g, replace(constants, table={**TABLE, 0x08: 30}), PLACE, grid=GRID)
