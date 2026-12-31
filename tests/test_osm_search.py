"""Destination entry of the OpenStreetMap map disc: letter trees and records, read back as the unit's lists are (no disc)."""
import struct
from collections import defaultdict

import pytest

from carin.osm.disc import build_database, build_image
from carin.osm.graph import build_graph
from carin.osm.streets import MAIN_CLASS, disc_text, on_disc
from carin.parser.cf1.tile00 import Tile00
from carin.parser.countries import parse_country_block
from carin.parser.iso import CarinVolume, IsoImage, to_carin
from carin.serializer import search
from carin.serializer.database import SECTOR, Database, read_countries
from carin.serializer.search import (MAX_BLOCK, Link, SearchChain, TreeEntry, build_letter_tree, build_streets, letter_tree,
                                     sort_key, spread_streets)
from tests.osm_fixture import GRID, NODES, PLACE, elements, lonlat
from tests.test_small_disc import made_up_constants

BELOW = {0x0B: 0x0A, 0x0D: 0x0C, 0x0F: 0x0E}


# ------------------------------------------------------------------ reading the chain
def block(data, block_id):
    raw = data[(block_id >> 8) * SECTOR:][:(block_id & 0xFF) * SECTOR]
    assert struct.unpack_from(">I", raw)[0] == block_id
    return raw


def text(raw, at):
    return raw[at:raw.index(0, at)].decode("latin-1") if at else ""


def names_under(data, root, offset, count, prefix=""):
    """[(letters typed, name, block with the name, offset of the name record)] of a letter tree."""
    raw, out = block(data, root), []
    kind = struct.unpack_from(">H", raw, 4)[0]
    letters = [chr(raw[offset + 12 * i + 4]) for i in range(count)]
    assert letters == sorted(set(letters), key=sort_key)
    for i in range(count):
        target, letter, leaf, first, n, zero = struct.unpack_from(">IBBHHH", raw, offset + 12 * i)
        assert n and zero == 0 and leaf in (0, 1)
        typed = prefix + chr(letter)
        if not leaf:
            out += names_under(data, target, first, n, typed)
            continue
        names = block(data, target)
        assert struct.unpack_from(">H", names, 4)[0] == BELOW[kind]
        start, total = struct.unpack_from(">HH", names, 8)
        assert (first - start) % 8 == 0 and start <= first and first + 8 * n <= start + 8 * total
        out += [(typed, text(names, struct.unpack_from(">H", names, first + 8 * j)[0]), target, first + 8 * j) for j in range(n)]
    return out


def read_chain(data):
    """{country: {town: (region, centre, {street: links})}} by way of the superblock, with the rules of the lists checked."""
    letters = struct.unpack_from(">IHH", data, 0x0C)
    assert letters == struct.unpack_from(">IHH", data, 0x44)
    out = {}
    for typed, country, holder, at in reach(data, *letters):
        raw = block(data, holder)
        root = struct.unpack_from(">IHH", raw, struct.unpack_from(">I", raw, at + 4)[0])
        out[country] = {}
        for _, town, town_block, town_at in reach(data, *root):
            raw = block(data, town_block)
            region, record = struct.unpack_from(">HH", raw, town_at + 4)
            fields = struct.unpack_from(">IHHHHIH", raw, record)
            streets = {}
            for _, street, street_block, street_at in reach(data, *fields[:3]) if fields[0] else []:
                raw_e = block(data, street_block)
                link_at, count, numbers = struct.unpack_from(">HBB", raw_e, struct.unpack_from(">H", raw_e, street_at + 6)[0])
                assert link_at % 4 == 0 and count and not numbers
                streets[street] = [struct.unpack_from(">ii4HIHH", raw_e, link_at + 24 * i) for i in range(count)]
            out[country][town] = (text(raw, region), fields[5:7], streets)
    return out


def reach(data, root, offset, count):
    """names_under, once per name, with the check that the name is found by its letters."""
    seen, reached = {}, set()
    for typed, name, holder, at in names_under(data, root, offset, count):
        plain = sort_key(name)[0] + "@"
        assert plain.startswith(sort_key(typed)[0]), (typed, name)
        if name.ljust(len(typed), "@").startswith(typed):
            reached.add(name)                                   # also under the letters it is written with
        seen[name] = (typed, name, holder, at)
    assert reached == set(seen)
    assert list(seen) == sorted(seen, key=sort_key)
    return list(seen.values())


def check_links(data, table, streets, tile_ids):
    """Every link names a run of segments of its street, and all links together are all named segments of the map."""
    tiles = {i: Tile00.parse(block(data, i), table, sector=SECTOR) for i in tile_ids}
    linked = defaultdict(set)
    for street, links in streets.items():
        for x, y, *numbers, tile_id, offset, count in links:
            tile = tiles[tile_id]
            x0, y0, x1, y1 = struct.unpack_from(">4i", block(data, tile_id), 0x44)
            assert (x, y) == ((x0 + x1) // 2, (y0 + y1) // 2) and numbers == [0x7FFF] * 4
            at = {o: i for i, o in enumerate(tile.offsets()[0][id(s)] for s in tile.segs)}
            for i in range(at[offset], at[offset] + count):
                record = tile.passive[2][tile.segs[i].name]
                assert record[0] and tile.text(record[0][1]) == street
                assert i not in linked[tile_id]
                linked[tile_id].add(i)
    for tile_id, tile in tiles.items():
        assert linked[tile_id] == {i for i, s in enumerate(tile.segs) if tile.passive[2][s.name][0]}
    return tiles


# ------------------------------------------------------------------ tests
def test_whole_chain(tmp_path):
    graph, constants = build_graph(elements()), made_up_constants()
    built = build_database(graph, constants, PLACE, grid=GRID)
    chain = read_chain(built.data)
    assert list(chain) == ["madeupland"] and list(chain["madeupland"]) == ["testham"]
    region, centre, streets = chain["madeupland"]["testham"]
    assert region == "nowhere"
    assert set(streets) == {disc_text(r.name) for r in graph.roads if r.name and on_disc(r)} == set(built.links)
    assert "zebra road" in streets and len({l[6] for l in streets["zebra road"]}) == 2       # in two tiles
    tiles = check_links(built.data, constants.table, streets, built.block_ids.values())
    # the centre is on the main road
    tile = tiles[centre[0]]
    segment = next(s for s in tile.segs if tile.offsets()[0][id(s)] == centre[1])
    assert tile.text(tile.passive[2][segment.name][0][1]) == "main street" and segment.raw[0x10] <= MAIN_CLASS

    path = tmp_path / "map.iso"
    path.write_bytes(build_image(built.data, constants, "Testham", 54321))
    image = IsoImage(str(path))
    vol = CarinVolume(image)
    assert [b.type for b in vol.walk()][:10] == [0x12, 0x13, 0x07, 0x0B, 0x0A, 0x0D, 0x0C, 0x0F, 0x0E, 0x00]
    assert built.data[6 * SECTOR + 0x1A:][:2] == bytes(2)                                     # no points of interest
    country, = parse_country_block(vol.block(4).payload)
    image.close()
    assert (country.name, country.language, country.country_id) == ("madeupland", 2, 223)
    assert (country.iso, country.left_hand) == ("mu", True)


def test_centre_can_be_chosen():
    at = lambda **more: build_database(build_graph(elements(**more)), made_up_constants(), PLACE, grid=GRID,
                                       centre=lonlat(NODES[11]))
    assert at().centre[0] == (0, 0)                                                           # Main Street, its nearer part
    only_small = at(ways=[(1, [1, 2], {"highway": "residential", "name": "Far Road"}), (2, [6, 11], {"highway": "tertiary"})])
    tile = only_small.tiles[only_small.centre[0]].tile
    segment = next(s for s in tile.segs if tile.offsets()[0][id(s)] == only_small.centre[1])
    assert tile.text(tile.passive[2][segment.name][0][1]) == "far road"                       # a name goes before nearness


def test_map_without_street_names():
    graph = build_graph(elements(ways=[(1, [1, 2], {"highway": "residential"})]))
    built = build_database(graph, made_up_constants(), PLACE, grid=GRID)
    region, centre, streets = read_chain(built.data)["madeupland"]["testham"]
    assert streets == {} and centre[0] == built.block_ids[0, 0]


def test_country_must_be_on_the_donor():
    with pytest.raises(ValueError, match="country table has no Elsewhere"):
        build_database(build_graph(elements()), made_up_constants(), PLACE._replace(country="Elsewhere", country_id=7), grid=GRID)


def test_letter_tree_splits_only_what_is_spread():
    blocks = [["ash", "ash lane", "bath road"], ["beech way", "birch way"], ["elm row", "élan", "öland"]]
    assert letter_tree([["ash", "ash lane", "elm"]]) == [[TreeEntry("a", True, 0, 0, 2), TreeEntry("e", True, 0, 2, 1)]]
    root, b = letter_tree(blocks)
    assert root == [TreeEntry("a", True, 0, 0, 2), TreeEntry("b", False, 1, 0, 3), TreeEntry("e", True, 2, 0, 2),
                    TreeEntry("é", True, 2, 0, 2), TreeEntry("ö", True, 2, 2, 1)]
    assert b == [TreeEntry("a", True, 0, 2, 1), TreeEntry("e", True, 1, 0, 1), TreeEntry("i", True, 1, 1, 1)]
    lists = letter_tree([["ash"], ["ash lane", "asher close"]])                                # a name that ends in the split
    assert [[e.letter for e in entries] for entries in lists] == [["a"], ["s"], ["h"], ["@", " ", "e"]]


def test_order_ignores_accents():
    names = ["zoo", "éa", "eb", "ea", "o", "ö", "p", "st. x", "st x", "a1", "a b"]
    assert sorted(names, key=sort_key) == ["a b", "a1", "ea", "éa", "eb", "o", "ö", "p", "st x", "st. x", "zoo"]


def test_every_latin_1_letter_can_be_a_street():
    letters = sorted({disc_text(chr(i)) for i in range(1, 256)}, key=sort_key)
    assert len(letters) == 255 - 26 - 30                                                       # A to Z, and the accented capitals
    lists = letter_tree([[c + " road" for c in letters]])
    raw = build_letter_tree(0x0F, lists, 0x501, [0x601])
    assert set(raw[12 + 4:12 + 12 * len(lists[0]):12]) == {ord(c) for c in letters}


def test_street_record():
    d = build_streets(["ash lane", "elm row"], {"ash lane": [Link(1, 2, 0x501, 116, 3)], "elm row": [Link(4, 5, 0x601, 148, 1)] * 2})
    s0, names, s1, records, s2, links = struct.unpack_from(">6H", d, 8)
    assert (names, records, links) == (2, 2, 3)
    text_at, flags, zero, record = struct.unpack_from(">4H", d, s0 + 8)
    assert (text(d, text_at), flags, zero, record) == ("elm row", 0x0002, 0, s1 + 6)           # 2: a name as people write it
    assert struct.unpack_from(">HBB", d, record) == (s2 + 24, 2, 0)


def test_many_streets_over_several_blocks():
    """3,000 streets: links, trees of several levels and the chain of the street blocks."""
    counts = {f"{a}{b}{c} {kind}": 1 + (ord(b) + ord(c)) % 4 for a in "abmsz" for b in "aeiouhtr" for c in "bdlnrsty '-é1aä"
              for kind in ("road", "lane", "close", "court", "way")}
    db = Database(made_up_constants())
    chain = SearchChain(db, "testham", "", counts)
    links = {name: [Link(j, i, 0x9999_01, 116 + 32 * j, 1) for j in range(n)] for i, (name, n) in enumerate(counts.items())}
    chain.fill(db, "madeupland", made_up_constants().countries[223], (0x9999_01, 116), links)
    data = db.build()
    region, _, streets = read_chain(data)["madeupland"]["testham"]
    assert region == "" and len(streets) == len(counts) == 3000
    assert all([tuple(l[:2]) + tuple(l[6:]) for l in streets[name]] == [tuple(l) for l in links[name]] for name in counts)
    assert len(chain.streets) > 5 and len(chain.street_tree) > 3
    ids = chain.street_ids
    assert all((i & 0xFF) * SECTOR <= MAX_BLOCK for i in ids)
    assert [struct.unpack_from(">II", block(data, i), 0x28) for i in ids] == list(zip(ids[1:] + [0], [0] + ids[:-1]))


def test_what_does_not_fit_is_refused(monkeypatch):
    with pytest.raises(ValueError, match="256 runs"):
        spread_streets({"long road": 256})
    with pytest.raises(ValueError, match="do not fit"):
        spread_streets({"é" * i + "e" * (4 - i): 200 for i in range(5)})                     # no letter can tell them apart
    monkeypatch.setattr(search, "MAX_BLOCK", 100)
    monkeypatch.setattr(search, "spread_streets", lambda links: [sorted(links)])
    with pytest.raises(ValueError, match="letter tree"):
        SearchChain(Database(made_up_constants()), "t", "", {f"{c} road": 1 for c in "abcdefghij"})


def test_country_records_lose_their_links():
    record = bytes(range(1, 57))
    raw = struct.pack(">IHBB4H", 0x401, 0x0A, 0, 0, 48, 1, 56, 1).ljust(48, b"\0")
    raw += struct.pack(">HHI", 112, 2, 56) + record + b"x\0"
    (country_id, got), = read_countries(raw).items()
    assert country_id == struct.unpack_from(">H", record, 0x28)[0] and got.language == 2
    assert got.record == bytes(8) + record[8:0x18] + bytes(4) + record[0x1C:]
