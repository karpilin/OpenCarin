"""The small map disc: database and ISO 9660 writers, with a made-up network and made-up donor constants (no disc)."""
import pickle
import struct
from dataclasses import replace

import pytest

from carin.osm.disc import (ATTRIBUTION, SCALE_HEIGHT, SCALE_WIDTH, build_database, build_image, build_map, cell_tiles, default_cd_id,
                            join_tiles, link_tiles, town_lists)
from carin.osm.extract import MapInput
from carin.osm.graph import Filed, RoadGraph, build_graph
from carin.osm.numbers import Address
from carin.osm.pois import PoisFound
from carin.osm.rules import Ban
from carin.osm.streets import Label
from carin.parser.cf1.tile00 import TileError
from carin.parser.geometry import road_segments
from carin.parser.iso import CarinVolume, IsoImage, to_carin
from carin.parser.spatial import SpatialIndex
from carin.serializer.database import (AREA_LAYERS, FRONT_IDS, SECTOR, NO_LEVEL, CountryRecord, Database, DonorConstants, InARow, Placed,
                                       bibliography_with_id, build_cell, read_constants)
from carin.serializer.iso9660 import build_iso, layout_of
from carin.serializer.numbers import NO_NUMBER
from carin.serializer.search import NO_NUMBERS, Street, Town
from carin.serializer.scale_layer import BUILT_UP, RAILWAY, Area, Line, build_scale_layer
from tests.osm_fixture import GRID, NODES, PLACE, TABLE, elements, lonlat
from tests.poi_fixture import CATEGORIES, poi_on, with_poi_blocks

MAP_TYPES = (0x00, 0x03, 0x16, 0x06, 0x0A, 0x0B, 0x0C, 0x0D, 0x0E, 0x0F, 0x07, 0x12, 0x13, 0x04, 0x14, 0x15, 0x1C, 0x1D, 0x1E)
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
    words = bytes(8) + struct.pack(">6I", 0, NO_LEVEL, NO_LEVEL, NO_LEVEL, 10, 0x00010000)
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
    layout = layout_of([("BIBLIOGR", 10), ("COPYRIGH", 0), ("CARINDB", 5000), ("ABSTRACT", 1)], "NAV_DB_X")
    first, *_ = starts = [at // 2048 for at in layout.starts]
    assert layout.head == data[:first * 2048] and layout.size == len(data) and starts == [first, first + 1, first + 1, first + 4] and data[layout.starts[2]:][:5000] == b"d" * 5000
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


def test_a_map_of_roads_only_has_the_parameters_of_its_own_layers(built, constants):
    """The software draws a 0x16 layer that stands alone at every scale only as long as the other parameters are zero."""
    records = [built.data[2 * SECTOR + 0x14 + 28 * i:][:28] for i in range(12)]
    assert [i for i, r in enumerate(records) if any(r)] == [0, 7]
    assert all(records[i][20:] == constants.layer_params[i] for i in (0, 7))


def area_layers(root):
    """Two tiles of 0x16 of unequal size, and one tile of each coarser type, with an area and a railway."""
    x0, y0, side = root
    half, quarter = side // 2, side // 4
    boxes = [(x0, y0, x0 + side, y0 + half), (x0, y0 + half, x0 + half, y0 + side), (x0 + half, y0 + half, x0 + side, y0 + side)]
    out = {}
    for block_type, index in AREA_LAYERS.items():
        tiles = boxes if block_type == 0x16 else [(x0, y0, x0 + side, y0 + side)]
        out[index] = []
        for box in tiles:
            at = lambda u, v: (box[0] + u * quarter // 8, box[1] + v * quarter // 8)
            town = Area(BUILT_UP, "testham", 5e6, at(2, 2), (at(1, 1), at(1, 5), at(5, 5), at(5, 1)))
            rails = [Line(RAILWAY, None, 0, (at(0, 3), at(8, 3)))] if block_type == 0x16 else []
            out[index].append((box, build_scale_layer(block_type, box, [town], rails, 223)))
    return out


def test_a_map_with_all_area_layers(constants, tmp_path):
    root = (GRID.x0, GRID.y0, GRID.side)
    layers = area_layers(root)
    m = build_database(build_graph(elements()), constants, PLACE, grid=GRID, area_layers=layers)
    path = tmp_path / "map.iso"
    path.write_bytes(build_image(m.data, constants, "Testham", 54321))
    image = IsoImage(str(path))
    index = SpatialIndex(CarinVolume(image))
    assert [l.index for l in index.grid_layers()] == [0, 4, 5, 6, 7, 9, 10, 11]
    assert [struct.pack(">4H", *l.params) for l in index.layers] == list(constants.layer_params)             # all twelve
    assert [l.grid for l in index.layers if l.index in (1, 2, 3, 8)] == [0] * 4
    first = {}
    for block_type, i in AREA_LAYERS.items():
        ids = [index.tile_at_xy(i, (b[0] + b[2]) // 2, (b[1] + b[3]) // 2) for b, _ in layers[i]]
        assert [m.data[(n >> 8) * SECTOR + 4:][:len(d) - 4] for n, (_, d) in zip(ids, layers[i])] == [d[4:] for _, d in layers[i]]
        first[block_type] = min(ids), max(ids), index.layers[i].grid
    image.close()
    for k, block_type in enumerate(MAP_TYPES):
        if block_type in first:
            low, high, grid = first[block_type]
            assert struct.unpack_from(">HHIII", m.data, MAP_AT + 16 * k) == (block_type, 0, grid, low, high)
    assert list(m.lines.values()) == [1, 1, 1] and len({b for i in AREA_LAYERS.values() for b in layers[i]}) == 8
    with pytest.raises(ValueError, match="belong to layer 6"):
        Database(constants).append_layer(7, root, layers[6])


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


def test_distances_to_the_coarse_levels_of_the_donor_are_not_taken(tmp_path, constants):
    words = constants.street_words[:12] + struct.pack(">3I", 10227, 2439, 939) + constants.street_words[24:]
    donor = build_database(build_graph(elements()), replace(constants, street_words=words), PLACE, grid=GRID)
    path = tmp_path / "donor.iso"
    path.write_bytes(build_image(donor.data, constants, "Testham", 54321))
    image = IsoImage(str(path))
    assert read_constants(CarinVolume(image), *lonlat(NODES[1])).street_words == constants.street_words
    image.close()


def test_the_coarse_road_level(constants):
    """By default it comes with the area layers; a map of roads alone has none unless it is asked for."""
    graph, layers = build_graph(elements()), area_layers((GRID.x0, GRID.y0, GRID.side))
    count = lambda m: {t: list(blocks(m.data).values()).count(t) for t in (0x00, 0x03)}
    plain, coarse = (build_database(graph, constants, PLACE, grid=GRID, coarse_level=asked) for asked in (None, True))
    assert count(plain)[0x03] == 0 and not plain.coarse.tiles and plain.coarse.left_out
    assert count(coarse) == {0x00: len(coarse.tiles), 0x03: 1}
    assert count(build_database(graph, constants, PLACE, grid=GRID, area_layers=layers))[0x03] == 1
    assert count(build_database(graph, constants, PLACE, grid=GRID, area_layers=layers, coarse_level=False))[0x03] == 0
    (block_id, _), = [item for item in blocks(coarse.data).items() if item[1] == 0x03]
    for m, parent in ((plain, 0), (coarse, block_id)):
        for tile_id in m.block_ids.values():
            _, above, _, *away = struct.unpack_from(">6I", m.data, (tile_id >> 8) * SECTOR + 0x54)
            assert above == parent and away[:2] == [NO_LEVEL] * 2 and (away[2] == NO_LEVEL) == (not parent)
    record = coarse.data[2 * SECTOR + 0x14 + 28 * 4:][:28]
    assert record[20:] == constants.layer_params[4] and struct.unpack_from(">4i", record, 4) == (
        GRID.x0, GRID.y0, GRID.x0 + GRID.side, GRID.y0 + GRID.side)


def blocks(data):
    """BLOCK_ID -> type"""
    out, at = {}, 0
    while at < len(data):
        block_id, block_type = struct.unpack_from(">IH", data, at)
        out[block_id] = block_type
        at += (block_id & 0xFF) * SECTOR
    return out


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


def test_a_sink_in_memory_and_one_in_a_file(constants, tmp_path):
    """The blocks are put where they belong, wherever in a file /carindb begins; `InARow` has the same ones in the order in which they were filled."""
    def fill(sink=None):
        db = Database(constants, sink=sink)
        late, early = db.reserve(0x0D, 5000), db.append(struct.pack(">IHBB", 0, 0x0C, 0, 0) + b"x")
        assert [filled for block_id, _, filled in db.blocks() if block_id in (late, early)] == [False, True]
        db.fill(late, struct.pack(">IHBB", 0, 0x0D, 0, 0) + b"y" * 4000)
        return db
    whole = fill().build()
    with open(tmp_path / "placed", "w+b") as file:
        db = fill(Placed(file, 3 * SECTOR))
        db.finish()
        assert all(filled for _, _, filled in db.blocks())
    assert (tmp_path / "placed").read_bytes() == bytes(3 * SECTOR) + whole
    with open(tmp_path / "row", "wb") as file:
        sink = InARow(file)
        fill(sink).finish()
    row, at = (tmp_path / "row").read_bytes(), 0
    assert dict(zip(sink.ids, sink.types)) == blocks(whole) and len(sink.ids) == len(set(sink.ids)) and sink.ids[0] > sink.ids[1]
    for block_id in sink.ids:
        size = (block_id & 0xFF) * SECTOR
        assert row[at:at + size] == whole[(block_id >> 8) * SECTOR:][:size]
        at += size
    assert at == len(row) == len(whole)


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
    assert default_cd_id(iter([b"some", b"", b" bytes"])) == default_cd_id(b"some bytes")


def test_map_without_main_roads_has_no_scale_layer(constants):
    g = build_graph(elements(ways=[(1, [1, 2], {"highway": "residential", "name": "Only Road"})]))
    m = build_database(g, constants, PLACE, grid=GRID)
    assert m.lines == {} and len(m.tiles) == 1
    with pytest.raises(ValueError, match="no roads"):
        build_database(g, constants, PLACE, box=(10.0, 10.0, 10.1, 10.1))
    with pytest.raises(TileError, match="layout"):
        build_database(g, replace(constants, table={**TABLE, 0x08: 30}), PLACE, grid=GRID)


# ------------------------------------------------------------------ the full map
def test_town_lists():
    label = lambda name, town, district="": Label(name, town, "shire", district)
    runs = [(label("high street", "a"), 1), (label("high street", "a", "x"), 2), (label("low road", "a", "x"), 3), (label("mill lane", "a"), 4),
            (label("high street", "b"), 5), (label("high street", "a"), 6)]
    a, b, x = Town("a", "shire"), Town("b", "shire"), Town("x", "a")
    assert town_lists(runs) == {
        a: {Street("high street"): [1, 6, 2], Street("high street", "a"): [1, 6], Street("high street", "x"): [2],
            Street("low road", "x"): [3], Street("mill lane"): [4]},
        b: {Street("high street"): [5]}, x: {Street("high street"): [2], Street("low road"): [3]}}
    many = [(label("high street", "a", d), i) for d in "xy" for i in range(200)]                       # no entry for more than 255
    assert set(town_lists(many)[a]) == {Street("high street", "x"), Street("high street", "y")}


@pytest.fixture(scope="module")
def full_data():
    """The made-up network: Main Street and what lies east of it in another town, Apple Lane in a district; two houses in Zebra Road,
    a ban from there into Apple Lane, and a bollard where Main Street meets the unnamed road."""
    g = build_graph(elements())
    filed = {12: Filed("Eastham", "", "Shire"), 15: Filed("Eastham", "", "Shire"), 13: Filed("Testham", "Orchard", "Nowhere")}
    roads = tuple(replace(r, filed=filed.get(r.way, Filed("Testham", "", "Nowhere"))) for r in g.roads)
    zebra, apple = (next(i for i, r in enumerate(roads) if r.way == way) for way in (10, 13))
    houses = tuple(Address("Zebra Road", n, *lonlat(xy)) for n, xy in ((3, (1030, 115)), (8, (1030, 95))))
    return MapInput(RoadGraph(roads), rules=(Ban(zebra, 2, apple),), closed={4: lonlat(NODES[4])}, addresses=houses,
                    centres={"Testham": [lonlat(NODES[7])], "Orchard": [lonlat(NODES[5])]})


@pytest.fixture(scope="module")
def full(full_data, constants):
    return build_map(full_data, constants, PLACE, grid=GRID)


def test_towns_with_their_streets_and_centres(full):
    testham, eastham, orchard = Town("testham", "nowhere"), Town("eastham", "shire"), Town("orchard", "testham")
    assert {town: set(streets) for town, streets in full.lists.items()} == {
        testham: {Street("zebra road"), Street("ring close"), Street("apple lane", "orchard")}, eastham: {Street("main street")},
        orchard: {Street("apple lane")}}
    names = {}
    for town, (key, offset) in full.centres.items():
        t = full.tiles[key]
        names[town.name] = t.labels[list(t.tile.offsets()[0].values()).index(offset)].name
    assert names == {"testham": "ring close", "eastham": "main street", "orchard": "apple lane"}
    with pytest.raises(ValueError, match="3 towns"):
        full.centre


def test_two_districts_of_one_name_have_their_own_centres(constants):
    row = lambda x: {10 * x + i: (x * 100 + 200 * i, 500) for i in range(1, 6)}
    nodes, ways, filed = {}, [], {}
    for x, town in ((1, "Ayton"), (50, "Beeton")):
        nodes.update(row(x))
        for i in range(1, 5):
            ways.append((10 * x + i, [10 * x + i, 10 * x + i + 1], {"highway": "residential", "name": f"{town} Row {i}"}))
            filed[10 * x + i] = Filed(town, "Newtown", "")
    g = build_graph(elements(nodes, ways))
    middle = lambda x: lonlat((x * 100 + 700, 520))
    m = build_database(RoadGraph(tuple(replace(r, filed=filed[r.way]) for r in g.roads)), constants, PLACE, grid=GRID,
                       centres={"Newtown": [middle(1), middle(50)]})
    names = {}
    for town, (key, offset) in m.centres.items():
        t = m.tiles[key]
        names[town] = t.labels[list(t.tile.offsets()[0].values()).index(offset)].name
    assert names[Town("newtown", "ayton")] == "ayton row 2" and names[Town("newtown", "beeton")] == "beeton row 2"      # not row 1, at the edge


def test_dense_streets_get_smaller_tiles(constants):
    nodes = {2 * i + k: (10 + 40 * (i % 50) + 20 * k, 10 + 30 * (i // 50)) for i in range(1500) for k in (0, 1)}
    g = build_graph(elements(nodes, [(i, [2 * i, 2 * i + 1], {"highway": "primary"}) for i in range(1500)]))
    m = build_database(g, constants, PLACE, grid=GRID)
    assert (m.grid.width, m.grid.height, m.grid.side) == (65_536, 65_536, GRID.side)
    assert sum(len(t.tile.segs) for t in m.tiles.values()) >= 1500 and max(t.size() for t in m.tiles.values()) <= 0xFFFF
    assert set(m.block_ids) == set(m.tiles) and len(m.tiles) > 1


def test_entries_for_turns_can_make_a_tile_too_large(constants, monkeypatch):
    from carin.osm import disc, streets
    g = build_graph(elements())
    size = max(t.size() for t in build_database(g, constants, PLACE, grid=GRID).tiles.values())
    monkeypatch.setattr(streets, "MAX_TILE", size)                           # it is full without them
    m = build_database(g, constants, PLACE, grid=GRID, closed={n: lonlat(NODES[n]) for n in (2, 5, 6)})
    assert m.grid.width < GRID.width and m.placed.closed


def test_a_street_with_too_many_pieces_loses_the_smallest(constants, monkeypatch):
    from carin.serializer import search
    monkeypatch.setattr(search, "MAX_LINKS", 1)
    m = build_database(build_graph(elements()), constants, PLACE, grid=GRID)
    assert m.links_left_out == {(Town("testham", "nowhere"), Street("zebra road")): 1, (Town("testham", "nowhere"), Street("main street")): 1}
    assert [link.count for link in m.links["zebra road"]] == [3]


def test_house_numbers_on_the_disc(full):
    assert set(full.number_blocks) == {(0, 0)}                                                          # the only tile with a house
    block_id, tile_id = full.number_blocks[0, 0], full.block_ids[0, 0]
    assert block_id > max(full.block_ids.values())
    tile, numbers = (full.data[(i >> 8) * SECTOR:][:(i & 0xFF) * SECTOR] for i in (tile_id, block_id))
    assert struct.unpack_from(">I", tile, 0x54)[0] == block_id and struct.unpack_from(">I", tile, 0x70)[0] == 0x01010000
    segments = full.tiles[0, 0].tile.segs
    assert struct.unpack_from(">IHBBHHI", numbers) == (block_id, 4, 0, 0, 16, len(segments), tile_id)
    rows = [struct.unpack_from(">5H", numbers, 16 + 10 * i) for i in range(len(segments))]
    assert [r for r in rows if r[4]] == [(3, 8, 3, 8, 2)] and [bool(r[4]) for r in rows] == [bool(s.raw[0x1D] & 1) for s in segments]
    links = [link.numbers for streets in full.lists.values() for found in streets.values() for link in found]
    assert sorted(set(links)) == [(8, 8, 3, 3), NO_NUMBERS] and NO_NUMBERS == (NO_NUMBER,) * 4
    other = full.data[(full.block_ids[1, 0] >> 8) * SECTOR:]
    assert struct.unpack_from(">I", other, 0x54)[0] == 0 and struct.unpack_from(">I", other, 0x70)[0] == 0x00010000


def test_rules_on_the_disc(full):
    assert (full.placed.bans, full.placed.closed, full.placed.left_out) == (1, 6, ())
    entries = [(road.way, flag) for t in full.tiles.values() for s, road in zip(t.tile.segs, t.roads) for _, _, flag in s.turns]
    assert sorted(way for way, flag in entries if flag < 2) == [10] and sorted(way for way, flag in entries if flag > 1) == [11, 11, 12, 12, 15, 15]


def test_a_map_of_roads_only_is_the_same_from_both_builders(built, constants):
    data = MapInput(build_graph(elements()))
    assert build_map(data, constants, PLACE, grid=GRID).data == built.data


def test_points_of_interest_on_the_disc(full_data, full, constants, tmp_path):
    constants = with_poi_blocks(constants)
    pois = (poi_on(full_data, 13, 12, "bp", 1903, 400, brand="bp"), poi_on(full_data, 10, 57, "the bell", 1000, 108, house="8"),
            poi_on(full_data, 15, 57, "lone inn", 2322, 1000), poi_on(full_data, 12, 48, "testham", 1000, 500))
    roads = tuple(replace(r, filed=Filed("Westham", "", "Shire")) if r.way == 15 else r for r in full_data.graph.roads)
    data = replace(full_data, graph=RoadGraph(roads))
    m = build_map(replace(data, pois=PoisFound(pois)), constants, PLACE, grid=GRID)
    assert [(p.name, p.street, p.district, p.town, p.region, p.number) for p in m.pois] == [
        ("bp", "apple lane", "orchard", "testham", "nowhere", 1), ("the bell", "zebra road", "", "testham", "nowhere", 2),
        ("testham", "main street", "", "eastham", "shire", 4)]
    assert [(p.name, reason) for p, reason in m.pois_left_out] == [("lone inn", "its town has no street with a name")]
    for p in m.pois:                                                         # the segment is one of the street of the point
        tile = m.tiles[p.tile]
        assert tile.labels[list(tile.tile.offsets()[0].values()).index(p.segment)].name == p.street
    points = [block_type for block_type in blocks(m.data).values() if block_type in (0x06, 0x10, 0x11)]
    assert points == [0x11, 0x10, 0x06]

    path = tmp_path / "map.iso"
    path.write_bytes(build_image(m.data, constants, "Testham", 54321))
    image = IsoImage(str(path))
    index = SpatialIndex(CarinVolume(image))
    symbols = index.vol.block(index.tile_at_xy(1, m.pois[0].x, m.pois[0].y) >> 8).payload
    image.close()
    assert symbols.count(struct.pack(">H", 12) + struct.pack(">H", 0x20 + 3 * 28)) == 1                # its category, and its brand behind the records
    assert struct.unpack_from(">HHHHHHH", m.data, 2 * SECTOR + 8)[1] == 3                              # categories 12, 48 and 57 are offered

    without = build_map(data, constants, PLACE, grid=GRID)
    assert without.pois == without.pois_left_out == [] and not {0x06, 0x10, 0x11} & set(blocks(without.data).values())
    assert struct.unpack_from(">HH", without.data, 2 * SECTOR + 8)[1] == len(CATEGORIES)               # those of the donor


def test_a_point_of_interest_in_a_district_without_a_named_street_is_left_out(full_data, constants):
    roads = tuple(replace(r, filed=Filed("Testham", "Hamlet", "Nowhere")) if r.way == 15 else r for r in full_data.graph.roads)
    pois = PoisFound((poi_on(full_data, 15, 57, "lone inn", 2322, 1000), poi_on(full_data, 10, 57, "the bell", 1000, 108)))
    m = build_map(replace(full_data, graph=RoadGraph(roads), pois=pois), with_poi_blocks(constants), PLACE, grid=GRID)
    assert [p.name for p in m.pois] == ["the bell"] and [(p.name, reason) for p, reason in m.pois_left_out] == [("lone inn", "its town has no street with a name")]


def test_points_of_interest_outside_the_box_are_left_out(constants):
    data = MapInput(build_graph(elements()))
    pois = tuple(poi_on(data, 10, 57, name, *place) for name, place in (("the bell", (1000, 108)), ("the swan", (2200, 123))))
    west, south = lonlat((0, 0))
    m = build_map(replace(data, pois=PoisFound(pois)), with_poi_blocks(constants), PLACE, grid=GRID, box=(west, south, *lonlat((1000, 1000))))
    assert [p.name for p in m.pois] == ["the bell"] and [(p.name, reason) for p, reason in m.pois_left_out] == [("the swan", "its road is cut off before it")]


def test_the_three_steps_of_a_database_take_what_was_written_away(constants):
    """Pickle stands between them, and the last step gets the tiles as the first one left them: what the second one finds is in its answer.
    The map has three tiles, a ban over a tile edge, a closed barrier, house numbers, points of interest and a coarse level."""
    nodes = {**NODES, 2: (1990, 110), 3: (2100, 130)}
    g = build_graph(elements(nodes))
    index = {(r.way, r.start, r.end): i for i, r in enumerate(g.roads)}
    data = MapInput(g)
    given = dict(rules=(Ban(index[13, 2, 5], 2, index[11, 3, 4], (index[10, 2, 3],)), Ban(index[10, 1, 2], 2, index[13, 2, 5])), closed={4: lonlat(NODES[4])},
                 addresses=tuple(Address("Zebra Road", n, *lonlat(xy)) for n, xy in ((3, (1030, 115)), (8, (1030, 95)), (11, (2060, 130)))))
    pois = (poi_on(data, 13, 12, "bp", 1949, 400, brand="bp"), poi_on(data, 11, 57, "the bell", 2191, 400), poi_on(data, 10, 48, "testham", 1000, 105))
    box = (GRID.x0, GRID.y0, GRID.x0 + SCALE_WIDTH, GRID.y0 + SCALE_HEIGHT)
    layers = {AREA_LAYERS[0x16]: [(box, build_scale_layer(0x16, box, [], [], 223))]}
    constants, centres = with_poi_blocks(constants), {"Testham": [lonlat(NODES[7])]}
    whole = build_database(g, constants, PLACE, grid=GRID, pois=pois, centres=centres, area_layers=layers, **given)

    again = lambda thing: pickle.loads(pickle.dumps(thing))
    cells = pickle.dumps(cell_tiles(again(g), GRID, constants, PLACE, pois=pois, **given))
    read_only = pickle.loads(cells)
    before = pickle.dumps(read_only)
    joined = again(join_tiles(read_only, again(constants), PLACE, centres=centres, coarse_level=True, pois=pois))
    assert pickle.dumps(read_only) == before
    m = link_tiles(pickle.loads(cells), joined, layers)
    assert m.data == whole.data and m.placed == whole.placed == (2, 6, ()) and m.pois == whole.pois and len(m.pois) == 3
    assert (m.lists, m.centres, m.block_ids, m.number_blocks) == (whole.lists, whole.centres, whole.block_ids, whole.number_blocks)
    assert len(m.tiles) == 3 and len(m.number_blocks) == 2 and m.coarse.tiles
    own = {block_id: turn[0] for key, block_id in m.block_ids.items() for s in m.tiles[key].tile.segs for turn in s.turns if turn[0] != block_id}
    assert own == {m.block_ids[0, 0]: m.block_ids[1, 0]}


def test_the_options_of_the_street_tiles_reach_them(constants):
    """A road with a bend of about 1 m, and two roads that cross the edge of the tile at one point."""
    nodes = {1: (100, 300), 2: (500, 302), 3: (900, 302), 4: (1948, 400), 5: (2148, 600), 6: (1948, 600), 7: (2148, 400)}
    g = build_graph(elements(nodes, [(1, [1, 2, 3], {"highway": "residential", "name": "Bent Road"}), (2, [4, 5], {"highway": "residential", "name": "Up"}),
                                     (3, [6, 7], {"highway": "residential", "name": "Down"})]))
    house = Address("Bent Road", 1, *lonlat((300, 310)))

    def shape(**options):
        m = build_database(g, with_poi_blocks(constants), PLACE, grid=GRID, **options)
        segs = m.tiles[0, 0].tile.segs
        return len(segs), sum(len(s.shape) for s in segs), len(m.tiles[0, 0].neighbour)
    usual = shape()
    beside = poi_on(MapInput(g), 1, 57, "the bell", 400, 301)                              # between the road and the line without its bend
    assert usual == (3, 0, 2) and shape(pois=(beside,)) == shape(road_tolerance=0) == (3, 1, 2)
    assert shape(shared_cuts=True) == (3, 0, 1)
    assert shape(addresses=(house,))[0] > shape(addresses=(house,), longest_numbered=1000.0)[0] == 3


def test_the_centre_that_is_given_counts_before_the_place_of_that_name(constants):
    def street(**options):
        m = build_database(build_graph(elements()), constants, PLACE, grid=GRID, centres={"Testham": [lonlat((100, 100))]}, **options)
        (key, offset), = m.centres.values()
        return m.tiles[key].labels[list(m.tiles[key].tile.offsets()[0].values()).index(offset)].name
    assert street() == "zebra road" and street(centre=lonlat((1900, 700))) == "main street"


def test_without_a_place_the_centre_of_the_town_is_in_the_middle_of_the_map(constants):
    """The middle of its segments would be at the western end, where most of them are."""
    nodes = {1: (100, 100), 2: (200, 100), 3: (300, 100), 4: (400, 100), 5: (1000, 100), 6: (1800, 100)}
    g = build_graph(elements(nodes, [(i, [i, i + 1], {"highway": "residential", "name": f"Street {i}"}) for i in range(1, 6)]))
    m = build_database(g, constants, PLACE, grid=GRID)
    (key, offset), = m.centres.values()
    tile = m.tiles[key].tile
    assert next(s for s in tile.segs if tile.offsets()[0][id(s)] == offset).a.xy == (400, 100)


def test_ground_becomes_the_area_layers(constants):
    pytest.importorskip("shapely")
    from carin.osm.extract import Area as GroundArea, Ground
    corners = tuple(lonlat(p) for p in ((200, 200), (1500, 200), (1500, 900), (200, 900)))
    park = GroundArea("w1", "park", "Long Meadow", corners, (), 9e5, {"leisure": "park", "name": "Long Meadow"})
    m = build_map(MapInput(build_graph(elements()), ground=Ground((park,))), constants, PLACE, grid=GRID)
    records = [m.data[2 * SECTOR + 0x14 + 28 * i:][:4] for i in range(12)]
    assert {i for i, r in enumerate(records) if any(r)} == {0, 4, *AREA_LAYERS.values()} and b"long meadow" in m.data
