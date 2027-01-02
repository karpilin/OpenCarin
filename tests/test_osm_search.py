"""Destination entry of the OpenStreetMap map disc: letter trees and records, read back as the unit's lists are (no disc)."""
import random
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
from carin.serializer.poi import Poi, PoiLists
from carin.serializer.search import (MAX_BLOCK, NO_NUMBERS, Item, Link, PointList, SearchChain, Street, Town, TreeBlocks, TreeEntry, build_country,
                                     build_streets, build_towns, fitting, letter_tree, sort_key, spread)
from tests.osm_fixture import GRID, NODES, PLACE, elements, lonlat
from tests.test_small_disc import made_up_constants

BELOW = {0x0B: 0x0A, 0x0D: 0x0C, 0x0F: 0x0E}
TESTHAM = Town("testham", "nowhere")


def tree_of(*blocks):
    """The letter tree over one list, given as its names are spread over blocks."""
    return letter_tree([Item(name, b, i) for b, names in enumerate(blocks) for i, name in enumerate(names)])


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
    """{country: {town: (centre, {street: links})}} by way of the superblock, with the rules of the lists checked."""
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
            entry = Town(town, text(raw, region))
            assert entry not in out[country]
            fields = struct.unpack_from(">IHHHHIH", raw, record)
            streets = {}
            for _, street, street_block, street_at in reach(data, *fields[:3]) if fields[0] else []:
                raw_e = block(data, street_block)
                locality, record = struct.unpack_from(">HH", raw_e, street_at + 4)
                link_at, count, numbers = struct.unpack_from(">HBB", raw_e, record)
                links = [struct.unpack_from(">ii4HIHH", raw_e, link_at + 24 * i) for i in range(count)]
                assert link_at % 4 == 0 and count and Street(street, text(raw_e, locality)) not in streets
                assert numbers == any(l[2:6] != NO_NUMBERS for l in links)
                streets[Street(street, text(raw_e, locality))] = [Link(l[0], l[1], *l[6:], l[2:6]) for l in links]
            out[country][entry] = (fields[5:7], streets)
    return out


def reach(data, root, offset, count):
    """names_under, once per record, with the check that the name is found by its letters."""
    seen, reached = {}, set()
    for typed, name, holder, at in names_under(data, root, offset, count):
        plain = sort_key(name)[0] + "@"
        assert plain.startswith(sort_key(typed)[0]), (typed, name)
        if name.ljust(len(typed), "@").startswith(typed):
            reached.add((holder, at))                           # also under the letters it is written with
        seen[holder, at] = (typed, name, holder, at)
    assert reached == set(seen)
    names = [name for _, name, _, _ in seen.values()]
    assert names == sorted(names, key=sort_key)
    return list(seen.values())


def check_links(data, table, streets, tile_ids):
    """Every link names a run of segments of its street, and all links together are all named segments of the map."""
    tiles = {i: Tile00.parse(block(data, i), table, sector=SECTOR) for i in tile_ids}
    linked = defaultdict(set)
    for street, links in streets.items():
        for x, y, tile_id, offset, count, numbers in links:
            tile = tiles[tile_id]
            x0, y0, x1, y1 = struct.unpack_from(">4i", block(data, tile_id), 0x44)
            assert (x, y) == ((x0 + x1) // 2, (y0 + y1) // 2) and numbers == NO_NUMBERS
            at = {o: i for i, o in enumerate(tile.offsets()[0][id(s)] for s in tile.segs)}
            for i in range(at[offset], at[offset] + count):
                record = tile.passive[2][tile.segs[i].name]
                assert record[0] and tile.text(record[0][1]) == street.name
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
    assert list(chain) == ["madeupland"] and list(chain["madeupland"]) == [TESTHAM]
    centre, streets = chain["madeupland"][TESTHAM]
    assert {s.name for s in streets} == {disc_text(r.name) for r in graph.roads if r.name and on_disc(r)} == set(built.links)
    assert not any(s.locality for s in streets) and len({l.tile for l in streets[Street("zebra road")]}) == 2      # in two tiles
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
    centre, streets = read_chain(built.data)["madeupland"][TESTHAM]
    assert streets == {} and centre[0] == built.block_ids[0, 0]


def test_country_must_be_on_the_donor():
    with pytest.raises(ValueError, match="country table has no Elsewhere"):
        build_database(build_graph(elements()), made_up_constants(), PLACE._replace(country="Elsewhere", country_id=7), grid=GRID)


def test_blocks_that_are_filled_without_keeping_the_records_have_the_same_ones():
    """Names count once in each block, so a name that the last one has costs again in the next."""
    lot = random.Random(7)
    groups = [[lot.choice("abcdefgh") * lot.randint(1, 50) for _ in range(lot.randint(1, 9))] for _ in range(60)]
    size = lambda names: search._size(search.NAME * len(names), names)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(search, "MAX_BLOCK", 900)
        whole, found = spread(groups, size), search.Spread()
        for group in groups:
            block, first = found.add(len(group), search.NAME * len(group), group)
            assert whole[block][first:first + len(group)] == group
        assert list(found.counts) == list(map(len, whole)) and list(found.sizes) == list(map(size, whole)) and len(whole) > 5
        with pytest.raises(ValueError, match="do not fit into a block of 900 bytes"):
            found.add(200, search.NAME * 200, ["a"])


def test_letter_tree_splits_only_what_is_spread():
    assert tree_of(["ash", "ash lane", "elm"]) == [[TreeEntry("a", True, 0, 0, 2), TreeEntry("e", True, 0, 2, 1)]]
    root, b = tree_of(["ash", "ash lane", "bath road"], ["beech way", "birch way"], ["elm row", "élan", "öland"])
    assert root == [TreeEntry("a", True, 0, 0, 2), TreeEntry("b", False, 1, 0, 3), TreeEntry("e", True, 2, 0, 2),
                    TreeEntry("é", True, 2, 0, 2), TreeEntry("ö", True, 2, 2, 1)]
    assert b == [TreeEntry("a", True, 0, 2, 1), TreeEntry("e", True, 1, 0, 1), TreeEntry("i", True, 1, 1, 1)]
    lists = tree_of(["ash"], ["ash lane", "asher close"])                                      # a name that ends in the split
    assert [[e.letter for e in entries] for entries in lists] == [["a"], ["s"], ["h"], ["@", " ", "e"]]
    with pytest.raises(ValueError, match="'ash' are in two blocks"):
        tree_of(["ash"], ["ash"])


def test_order_ignores_accents():
    names = ["zoo", "éa", "eb", "ea", "o", "ö", "p", "st. x", "st x", "a1", "a b"]
    assert sorted(names, key=sort_key) == ["a b", "a1", "ea", "éa", "eb", "o", "ö", "p", "st x", "st. x", "zoo"]


def test_every_latin_1_letter_can_be_a_street():
    letters = sorted({disc_text(chr(i)) for i in range(1, 256)} - {""}, key=sort_key)
    assert len(letters) == 255 - 26 - 30 - 12                                       # A to Z, the accented capitals, all kinds of blanks
    lists = tree_of([c + " road" for c in letters])
    db = Database(made_up_constants())
    trees = TreeBlocks(0x0F, [lists])
    trees.reserve(db)
    trees.fill(db, [0x601])
    data = db.build()
    raw = block(data, trees.ids[0])
    assert set(raw[12 + 4:12 + 12 * len(lists[0]):12]) == {ord(c) for c in letters} | {ord(" ")}      # plain letter of a lone accent


def test_trees_go_over_several_blocks_but_a_list_does_not(monkeypatch):
    monkeypatch.setattr(search, "MAX_BLOCK", 12 + 3 * 12 + 5)                                  # room for three entries
    trees = TreeBlocks(0x0F, [tree_of(["ab"], ["ac", "b"]), tree_of(["c", "d"]), tree_of(["e"])])
    assert trees.counts.tolist() == [2, 2, 3]                                                   # a and b; b and c below a; c, d and e of two trees
    trees.ids = [0x501, 0x601, 0x701]
    assert (trees.at(0), trees.at(0, 1), trees.at(2)) == ((0x501, 12, 2), (0x601, 12, 2), (0x701, 36, 1))


def test_a_list_is_cut_to_what_its_records_hold():
    links = {Street("high street"): [1] * 300, Street("low road"): [1, 2, 3], Street("mews", "west"): [1]}
    links[Street("high street")][7] = links[Street("high street")][290] = 5
    out = fitting(links, lambda n: n)
    assert out == {Street("high street"): [1] * 7 + [5] + [1] * 246 + [5], Street("low road"): [1, 2, 3], Street("mews", "west"): [1]}
    parts = {Street("high street", f"part {i}"): [1] * 140 for i in range(5)}                  # more than a block for one name
    out = fitting({**parts, Street("high street"): [1] * 200}, lambda n: n)
    assert set(out) == set(parts) and len({len(found) for found in out.values()}) == 1 and 130 < len(out[Street("high street", "part 0")]) < 140
    streets = {street: len(found) for street, found in out.items()}
    SearchChain(Database(made_up_constants()), {Town("testham"): streets})                     # fits, and with one link more each it does not
    with pytest.raises(ValueError, match="do not fit"):
        SearchChain(Database(made_up_constants()), {Town("testham"): {street: n + 1 for street, n in streets.items()}})


def test_street_records():
    d = build_streets([(Street("ash lane"), [Link(1, 2, 0x501, 116, 3)]),
                       (Street("elm row", "wood"), [Link(4, 5, 0x601, 148, 1), Link(4, 5, 0x601, 212, 1, (2, 84, 1, 87))]),
                       (Street("wood"), [Link(4, 5, 0x601, 180, 1)])], after=7, before=8)
    s0, names, s1, records, s2, links = struct.unpack_from(">6H", d, 8)
    assert (names, records, links) == (3, 3, 4) and s2 % 4 == 0 and struct.unpack_from(">II", d, 0x28) == (7, 8)
    text_at, flags, locality, record = struct.unpack_from(">4H", d, s0 + 8)
    assert (text(d, text_at), flags, text(d, locality), record) == ("elm row", 0x0002, "wood", s1 + 6)   # 2: a name as people write it
    assert struct.unpack_from(">4H", d, s0 + 16)[0] == locality and d.count(b"wood\0") == 1             # a text is written once
    assert struct.unpack_from(">HBBHHBB", d, s1) == (s2, 1, 0, 0, s2 + 24, 2, 1)                        # +3: a link has numbers
    assert struct.unpack_from(">ii4HIHH", d, s2 + 24) == (4, 5, 0x7FFF, 0x7FFF, 0x7FFF, 0x7FFF, 0x601, 148, 1)
    assert struct.unpack_from(">ii4HIHH", d, s2 + 48) == (4, 5, 2, 84, 1, 87, 0x601, 212, 1)


def test_town_records():
    d = build_towns([(Town("wood", "bro"), (0x501, 12, 3), (0x901, 0x74)), (Town("wood", "orp"), (0, 0, 0), (0x902, 0x94))], 7, 8)
    assert struct.unpack_from(">4H", d, 8) == (48, 2, 64, 2) and struct.unpack_from(">II", d, 0x28) == (7, 8)
    name, flags, region, record = struct.unpack_from(">4H", d, 56)
    assert (text(d, name), flags, text(d, region), record) == ("wood", 0x0002, "orp", 88)
    assert struct.unpack_from(">IHHHHIH6x", d, 64) == (0x501, 12, 3, 0, 0, 0x901, 0x74)
    assert struct.unpack_from(">IHHHHIH6x", d, 88) == (0, 0, 0, 0, 0, 0x902, 0x94)


def test_town_records_with_points_of_interest():
    """Sections 3 and 5, and the record behind section 3 that is not counted: it closes the brands of the last category."""
    entries = [(Town("orp", "kent"), (0x501, 12, 3), (0x901, 0x74)), (Town("sea", "kent"), (0, 0, 0), (0x902, 0x94)),
               (Town("wood", "orp"), (0, 0, 0), (0x903, 0x94))]
    points = [[PointList(12, (0x1101, 12, 2), [("bp", (0x1101, 60, 1)), ("esso", (0x1101, 72, 1))]), PointList(41, (0x1101, 36, 1))], [],
              [PointList(12, (0x1101, 48, 1), [("bp", (0x1101, 84, 1)), ("jet", (0x1101, 96, 4))])]]
    d = build_towns(entries, 7, 8, points)
    third, fifth, words = 48 + 3 * 8 + 3 * 24, 48 + 3 * 8 + 3 * 24 + 4 * 12, 48 + 3 * 8 + 3 * 24 + 8 * 12
    text_at = lambda name: words + sum(len(t) + 1 for t in all_texts[:all_texts.index(name)])
    all_texts = ["orp", "kent", "bp", "esso", "sea", "wood", "jet"]
    assert d == b"".join((
        struct.pack(">IHBB12H8xII", 0, 0x0C, 0, 0, 48, 3, 72, 3, 0, 0, third, 3, 0, 0, fifth, 4, 7, 8),
        struct.pack(">12H", text_at("orp"), 2, text_at("kent"), 72, text_at("sea"), 2, text_at("kent"), 96, text_at("wood"), 2, text_at("orp"), 120),
        struct.pack(">IHHHHIH6x", 0x501, 12, 3, third, 2, 0x901, 0x74), struct.pack(">IHHHHIH6x", 0, 0, 0, 0, 0, 0x902, 0x94),
        struct.pack(">IHHHHIH6x", 0, 0, 0, third + 24, 1, 0x903, 0x94),
        struct.pack(">IHHHH", 0x1101, 12, 2, 12, fifth), struct.pack(">IHHHH", 0x1101, 36, 1, 41, fifth + 24),
        struct.pack(">IHHHH", 0x1101, 48, 1, 12, fifth + 24), struct.pack(">IHHHH", 0, 0, 0, 0, fifth + 48),
        struct.pack(">IHHHH", 0x1101, 60, 1, text_at("bp"), 0), struct.pack(">IHHHH", 0x1101, 72, 1, text_at("esso"), 0),
        struct.pack(">IHHHH", 0x1101, 84, 1, text_at("bp"), 0), struct.pack(">IHHHH", 0x1101, 96, 4, text_at("jet"), 0),
        b"".join(t.encode() + b"\0" for t in all_texts)))
    assert len(d) == search._towns_size([e[0] for e in entries], points)
    without = build_towns(entries, 7, 8)
    assert len(without) == search._towns_size([e[0] for e in entries]) and struct.unpack_from(">4H", without, 8 + 12) == (0, 0, 0, 0)
    assert build_towns(entries, 7, 8, [[], [], []])[8 + 12:8 + 24] == struct.pack(">6H", third, 0, 0, 0, third + 12, 0)


def test_country_record_with_points_of_interest():
    record = made_up_constants().countries[223]
    plain = build_country("uk", record, (0x501, 12, 3))
    d = build_country("uk", record, (0x501, 12, 3), [PointList(20, (0x1101, 12, 2)), PointList(37, (0x1101, 36, 1))])
    third, end = 48 + 8 + 56, 48 + 8 + 56 + 3 * 12
    assert plain[8:48] == struct.pack(">4H", 48, 1, 56, 1).ljust(40, b"\0") and plain[third:] == b"uk\0"
    assert d[8:48] == struct.pack(">8H", 48, 1, 56, 1, 0, 0, third, 2).ljust(40, b"\0")
    assert struct.unpack_from(">HHI", d, 48) == (end, 2, 56)
    assert d[56:third] == plain[56:56 + 0x18] + struct.pack(">HH", third, 2) + plain[56 + 0x1C:third]
    assert d[third:] == struct.pack(">IHHHH", 0x1101, 12, 2, 20, end) + struct.pack(">IHHHH", 0x1101, 36, 1, 37, end) + struct.pack(">10xH", end) + b"uk\0"


def test_points_need_the_towns_and_streets_of_the_lists():
    poi = Poi(12, "bp", 0, 0, (1, 2, 3), number=1, tile="tile", street="high street", town="testham", region="nowhere")
    streets = {TESTHAM: {Street("high street", "wood"): 1}}
    chain = lambda poi, streets=streets: SearchChain(Database(made_up_constants()), streets, PoiLists([poi], "madeupland"))
    chain(poi), chain(poi._replace(street=""))
    with pytest.raises(ValueError, match="in 'elsewhere, nowhere', which is in no list"):
        chain(poi._replace(town="elsewhere"))
    with pytest.raises(ValueError, match="'wood, testham', which is in no list"):
        chain(poi._replace(district="wood"))
    with pytest.raises(ValueError, match="'bp'.* is in 'low road', which is not in the list of 'testham'"):
        chain(poi._replace(street="low road"))
    with pytest.raises(ValueError, match="need the BLOCK_IDs"):
        chain(poi).fill(Database(made_up_constants()), "madeupland", made_up_constants().countries[223], {}, {})


def chain_of(lists):
    """(chain, the disc read back) of {town: {street: links}}."""
    db = Database(made_up_constants())
    chain = SearchChain(db, {town: {street: len(links) for street, links in streets.items()} for town, streets in lists.items()})
    centres = {town: (0x9999_01, 116 + 32 * i) for i, town in enumerate(lists)}
    chain.fill(db, "madeupland", made_up_constants().countries[223], centres, lists)
    data = db.build()
    towns = read_chain(data)["madeupland"]
    assert towns == {town: (centres[town], streets) for town, streets in lists.items()}
    return chain, data


def test_several_towns_with_districts():
    link = lambda i: [Link(i, i, 0x9999_01, 116 + 32 * i, 1)]
    high = Street("high street")
    chain, data = chain_of({
        Town("orp", "kent"): {high: link(1) + link(2), Street("high street", "orp"): link(1), Street("high street", "wood"): link(2),
                              Street("elm road", "wood"): link(3)},
        Town("wood", "orp"): {high: link(2), Street("elm road"): link(3)},
        Town("wood", "bro"): {high: link(4)},                                                 # the same name, another town
        Town("empty", "kent"): {}})
    assert [t for towns in chain.towns for t in towns] == [("empty", "kent"), ("orp", "kent"), ("wood", "bro"), ("wood", "orp")]
    assert [tuple(s) for t, s in next(chain.street_blocks()) if t.name == "orp"] == [
        ("elm road", "wood"), ("high street", ""), ("high street", "orp"), ("high street", "wood")]
    # read by the letters: both towns named wood are behind one letter
    raw = block(data, chain.town_ids[0])
    assert raw.count(b"wood\0") == 1 and raw.count(b"kent\0") == 1


def test_many_streets_over_several_blocks():
    """3,000 streets in one town and a few in towns around it: links, trees of several levels and the chain of the street blocks."""
    counts = {f"{a}{b}{c} {kind}": 1 + (ord(b) + ord(c)) % 4 for a in "abmsz" for b in "aeiouhtr" for c in "bdlnrsty '-é1aä"
              for kind in ("road", "lane", "close", "court", "way")}
    many = {Street(name): [Link(j, i, 0x9999_01, 116 + 32 * j, 1) for j in range(n)] for i, (name, n) in enumerate(counts.items())}
    few = dict(list(many.items())[:40])
    chain, data = chain_of({Town("testham"): many, Town("aston", "x"): few, Town("zeal", "x"): few})
    ids = chain.street_ids
    assert len(many) == 3000 and len(ids) > 5 and len(chain.street_trees.counts) == 1 < chain.street_trees.counts[0] - 2 * 27       # the tree of testham has more than its root
    assert all((i & 0xFF) * SECTOR <= MAX_BLOCK for i in ids)
    assert [struct.unpack_from(">II", block(data, i), 0x28) for i in ids] == list(zip(ids[1:] + [0], [0] + ids[:-1]))
    assert {t.name for t, _ in next(chain.street_blocks())} == {"aston", "testham"}             # a block can hold several towns


def test_many_towns_over_several_blocks(monkeypatch):
    monkeypatch.setattr(search, "MAX_BLOCK", 1000)
    link = [Link(1, 2, 0x9999_01, 116, 1)]
    chain, data = chain_of({Town(f"{a}{b}ham", region): {Street("high street"): link} for a in "abcdef" for b in "aeiou1234"
                            for region in ("east", "west")})
    ids = chain.town_ids
    assert len(ids) > 2 and len(chain.town_tree.counts) == 1 and chain.town_tree.counts[0] > len("abcdef")        # a second level
    assert [struct.unpack_from(">II", block(data, i), 0x28) for i in ids] == list(zip(ids[1:] + [0], [0] + ids[:-1]))


def test_what_does_not_fit_is_refused():
    with pytest.raises(ValueError, match="256 runs"):
        SearchChain(Database(made_up_constants()), {TESTHAM: {Street("long road"): 256}})
    with pytest.raises(ValueError, match="do not fit"):                                       # no letter can tell them apart
        SearchChain(Database(made_up_constants()), {TESTHAM: {Street("é" * i + "e" * (4 - i)): 200 for i in range(5)}})
    with pytest.raises(ValueError, match="needs a town"):
        SearchChain(Database(made_up_constants()), {})
    size = lambda entries: MAX_BLOCK // 4 * len(entries)
    assert [len(b) for b in spread([["a"] * 3, ["b"] * 2, ["c"]], size)] == [3, 3]             # a group stays together


def test_country_records_lose_their_links():
    record = bytes(range(1, 57))
    raw = struct.pack(">IHBB4H", 0x401, 0x0A, 0, 0, 48, 1, 56, 1).ljust(48, b"\0")
    raw += struct.pack(">HHI", 112, 2, 56) + record + b"x\0"
    (country_id, got), = read_countries(raw).items()
    assert country_id == struct.unpack_from(">H", record, 0x28)[0] and got.language == 2
    assert got.record == bytes(8) + record[8:0x18] + bytes(4) + record[0x1C:]
