"""Points of interest: ties to the street tiles, lists, and the blocks 0x06, 0x07, 0x10, 0x11 against bytes written by hand (no disc)."""
import struct

import pytest

from carin.serializer import poi as poi_module
from carin.serializer import search
from carin.serializer.database import DIR_TAIL, FRONT_IDS, SECTOR, Database, donor_categories
from carin.serializer.poi import (DETAILS, LEFT, ON_ROAD, POI_LAYER, POINT_LETTERS, RIGHT, SMALLEST_TILE, STEP, TOWN_CENTRE, Entry, Poi, PoiLists,
                                  Stretch, build_details, build_poi_tile, fitting_pois, poi_tiles, tie_pois)
from carin.serializer.search import HEADER, Town
from tests.poi_fixture import CATEGORIES, METRES, ROOT, at, with_poi_blocks
from tests.test_osm_search import block, text
from tests.test_small_disc import made_up_constants

ORP, WOOD = Town("orp", "kent"), Town("wood", "orp")
ROAD, OTHER = (1, 10, 11), (2, 11, 12)
GRID_STEPS = ROOT[2] // STEP


@pytest.fixture(scope="module")
def constants():
    return with_poi_blocks(made_up_constants())


def tied(number, name, category=12, uv=(100, 100), **more):
    """A point of interest as `tie_pois` leaves it, in the post town orp."""
    x, y = at(*uv)
    return Poi(category, name, x, y, ROAD, number=number, tile="tile", segment=116, side=LEFT,
               **{"street": "high street", "town": "orp", "region": "kent", **more})


def written(constants, pois):
    """(lists, database bytes) with the blocks of the points alone."""
    lists, db = PoiLists(pois, "madeupland"), Database(constants)
    lists.reserve(db)
    lists.fill(db, {"tile": 0x9901})
    db.append_layer(POI_LAYER, ROOT, poi_tiles(lists, ROOT))
    return lists, db.build()


def names_of(data, root):
    """[(name, block, offset, POI_ID)] of a list, read through its letters."""
    block_id, offset, count = root
    raw, out = block(data, block_id), []
    assert struct.unpack_from(">H", raw, 4)[0] == POINT_LETTERS
    for i in range(count):
        target, _, leaf, first, n, _ = struct.unpack_from(">IBBHHH", raw, offset + 12 * i)
        if not leaf:
            out += names_of(data, (target, first, n))
            continue
        d = block(data, target)
        assert struct.unpack_from(">H", d, 4)[0] == DETAILS
        for start in range(first, first + 8 * n, 8):
            name, _, _, record = struct.unpack_from(">4H", d, start)
            out.append((text(d, name), target, start, struct.unpack_from(">I", d, record + 28)[0]))
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ to the finished tiles
def stretch(road, segment, *steps, tile=(0, 0), town="orp"):
    return Stretch(road, tile, segment, [at(*p) for p in steps], "high street", "wood", town, "kent")


def tie(poi, *segments):
    return tie_pois([poi], segments, ROOT, METRES)


@pytest.mark.parametrize("line, side", [(((100, 100), (300, 100)), LEFT), (((300, 100), (100, 100)), RIGHT)], ids=["as given", "stored backwards"])
def test_side_is_that_of_the_segment_as_stored(line, side):
    x, y = at(200, 102)
    (p,), left_out = tie(Poi(12, "bp", x + 5, y + 63, ROAD), stretch(ROAD, 116, *line))
    assert not left_out and p.side == side and (p.x, p.y) == (x, y)                    # on the steps of the map
    assert (p.number, p.tile, p.segment, p.street, p.district, p.town, p.region) == (1, (0, 0), 116, "high street", "wood", "orp", "kent")


def test_a_road_that_is_cut_gives_the_nearest_segment():
    parts = stretch(ROAD, 116, (1900, 100), (2048, 100)), stretch(ROAD, 148, (2048, 100), (2300, 100), tile=(1, 0)), stretch(OTHER, 180, (2100, 103), (2200, 103))
    found = [tie(Poi(12, "bp", *at(u, 102), ROAD), *parts)[0][0] for u in (2000, 2040, 2060, 2250)]
    assert [(p.tile, p.segment) for p in found] == [((0, 0), 116), ((0, 0), 116), ((1, 0), 148), ((1, 0), 148)]
    ring, = tie(Poi(TOWN_CENTRE, "orp", *at(2000, 100), ROAD), *parts)[0]
    assert ring.side == ON_ROAD


def test_points_without_a_place_are_left_out():
    segment = stretch(ROAD, 116, (100, 100), (300, 100))
    pois = [Poi(12, "far", *at(200, 110), ROAD), Poi(12, "no road", *at(200, 102), (9, 9, 9)), Poi(12, "beyond", *at(-3, 102), ROAD),
            Poi(12, "good", *at(200, 98), ROAD)]
    found, left_out = tie_pois(pois, [segment], ROOT, METRES)
    assert [(p.name, p.number) for p in found] == [("good", 1)]
    assert [(p.name, why) for p, why in left_out] == [("far", "its road is cut off before it"), ("no road", "its road is not on the map"),
                                                      ("beyond", "outside the map")]


# ------------------------------------------------------------------ blocks by hand
def test_details_block():
    p = tied(7, "bp", uv=(100, 102), brand="bp", house="12a", phone="+441234", postcode="aa1 1", district="wood")
    q = tied(8, "elm")._replace(segment=148, side=RIGHT, street="", x=5, y=-6)
    d = build_details([Entry(p, "wood", ORP, "uk"), Entry(q, "", WOOD, "uk")], {"tile": 0x2703203}, 0x501, 0x401)
    x, y = at(100, 102)
    texts = 48 + 2 * 56
    where = {name: texts + sum(len(t) + 1 for t in "bp|wood|high street|orp|kent|uk|12a|+441234|aa1 1|elm".split("|")[:i])
             for i, name in enumerate("bp|wood|high street|orp|kent|uk|12a|+441234|aa1 1|elm".split("|"))}
    assert d == b"".join((
        struct.pack(">IHBB12H8xII", 0, 0x10, 0, 0, 48, 2, 64, 2, 0, 0, 0, 0, 144, 2, 0, 0, 0x501, 0x401),
        struct.pack(">4H", where["bp"], 2, where["wood"], 64), struct.pack(">4H", where["elm"], 2, 0, 104),
        struct.pack(">ii7HI", x, y, 144, 1, where["bp"], where["high street"], where["orp"], where["kent"], where["uk"], 0),
        struct.pack(">HIHHI", where["12a"], 7, where["+441234"], where["aa1 1"], 0),
        struct.pack(">ii7HI", 5, -6, 152, 1, 0, 0, where["wood"], where["orp"], where["uk"], 0), struct.pack(">HIHHI", 0, 8, 0, 0, 0),
        struct.pack(">IHHIHH", 0x2703203, 116, 0, 0x2703203, 148, 1),
        b"bp\0wood\0high street\0orp\0kent\0uk\x0012a\0+441234\0aa1 1\0elm\0"))


def test_symbol_tile():
    box = (*at(0, 0), *at(2048, 2048))
    pois = [tied(3, "c", 57, (9, 5)), tied(1, "a", 12, (4, 7), brand="bp"), tied(2, "b", 12, (4, 6), brand="bp", national=True)]
    d = build_poi_tile(box, pois, [(0x301, 48), (0x101, 56), (0x201, 64)])
    assert d == b"".join((
        struct.pack(">IHBBHHI4i", 0, 0x06, 0, 0, 32, 3, 0, *box),
        struct.pack(">I6HI8x", 0x201, 64, 4, 6, 12, 116, 1, 2), struct.pack(">I6HI8x", 0x101, 56, 4, 7, 12, 116, 0, 1),
        struct.pack(">I6HI8x", 0x301, 48, 9, 5, 57, 0, 0, 3), b"bp\0"))
    with pytest.raises(ValueError, match="'b'.* outside the box"):
        build_poi_tile((*at(0, 0), *at(2048, 6)), pois[2:], [(1, 48)])


def test_letters_block(constants):
    lists, data = written(constants, [tied(1, "bp"), tied(2, "élan"), tied(3, "esso")])
    raw = block(data, lists.trees.ids[0])
    ten, = lists.ids
    assert raw[4:].rstrip(b"\0") == b"".join((
        struct.pack(">HBBHH", 0x11, 0, 0, 12, 3), struct.pack(">IBBHHH", ten, ord("b"), 1, 48, 1, 0),
        struct.pack(">IBBHHH", ten, ord("e"), 1, 56, 2, 0), struct.pack(">IBBHHH", ten, 0xE9, 1, 56, 2, 0))).rstrip(b"\0")


# ------------------------------------------------------------------ lists
def test_lists_of_towns_districts_brands_and_the_country(constants):
    pois = [tied(1, "bp", brand="bp", district="wood"), tied(2, "shell", brand="shell"), tied(3, "bp", brand="bp"), tied(4, "garage"),
            tied(5, "old fort", 37, national=True, district="wood", brand="fort"), tied(6, "the bell", 57, town="zeal", region="kent")]
    lists, data = written(constants, pois)
    assert lists.categories == [12, 37, 57] and lists.towns == [ORP, WOOD, Town("zeal", "kent")] and lists.of(Town("else")) == []
    shape = lambda town: [(p.category, [n[3] for n in names_of(data, p.root)], [(b, [n[3] for n in names_of(data, r)]) for b, r in p.brands])
                          for p in lists.of(town)]
    # equal names go by the second one, the district, so 3 stands before 1
    assert shape(ORP) == [(12, [3, 1, 4, 2], [("bp", [3, 1]), ("shell", [2])]), (37, [5], [("fort", [5])])]
    assert shape(WOOD) == [(12, [1], [("bp", [1])]), (37, [5], [("fort", [5])])] and shape(None) == [(37, [5], [])]      # no brands for the country
    # country, towns, then brands; the district takes the place of the town
    order = [(e.poi.number, e.second, e.town) for e in lists.blocks[0]]
    assert order[:7] == [(5, "wood", ORP), (3, "", ORP), (1, "wood", ORP), (4, "", ORP), (2, "", ORP), (5, "wood", ORP), (1, "", WOOD)]
    assert [n for n, _, _ in order[7:]] == [5, 6, 3, 1, 2, 5, 1, 5]
    # the symbol names the record in the category list of the post town
    assert lists.record(pois[4]) == (lists.ids[0], HEADER + 8 * 5) and lists.record(pois[0]) == (lists.ids[0], HEADER + 8 * 2)
    symbols = block(data, next(i for i in range(0x501, len(data) // SECTOR << 8, 0x100) if data[(i >> 8) * SECTOR + 5] == 0x06))
    assert {struct.unpack_from(">I", symbols, 32 + 28 * i + 16)[0]: struct.unpack_from(">H", symbols, 32 + 28 * i + 14)[0]
            for i in range(6)} == {1: 0, 2: 0, 3: 0, 4: 0, 5: 1, 6: 0}


def test_a_list_over_several_blocks(constants):
    pois = [tied(i, f"{a}{b} {i % 7}", brand="x" if i % 2 else "", uv=(i, i)) for i, (a, b) in enumerate(
        ((a, b) for a in "abcdefgh" for b in "abcdefghijklmnopqrstuvwxyz" for _ in range(3)), 1)]
    lists, data = written(constants, pois)
    points, = lists.of(ORP)
    assert len(lists.ids) > 2 and all((i & 0xFF) * SECTOR <= search.MAX_BLOCK for i in lists.ids)
    names = names_of(data, points.root)
    assert len(names) == len(pois) and [n[0] for n in names] == sorted(p.name for p in pois)
    assert len({n[1] for n in names}) > 1 and {n[3] for n in names_of(data, points.brands[0][1])} == {p.number for p in pois if p.brand}
    chain = [struct.unpack_from(">II", block(data, i), 0x28) for i in lists.ids]
    assert chain == list(zip(lists.ids[1:] + [0], [0] + lists.ids[:-1]))


@pytest.mark.parametrize("poi, message", [
    (tied(1, "Bp"), "'Bp' has letters"), (tied(1, "a-b"), "'a-b' has letters"), (tied(1, "bp", brand="b/p"), "'b/p' has letters"),
    (tied(1, "\u0142"), "has letters"), (tied(1, "a" * 60), "longer than 59"), (tied(1, " "), "has no name"), (tied(0, "bp"), "a number of its own"),
    (tied(1, "bp", house="1" * 11), "house number .* longer than 10"), (tied(1, "bp")._replace(tile=None), "not tied to a street")])
def test_what_the_disc_cannot_hold_is_refused(poi, message):
    with pytest.raises(ValueError, match=message):
        PoiLists([poi], "madeupland")


def test_no_points_and_equal_numbers_are_refused():
    for pois in ([], [tied(1, "a"), tied(1, "b")]):
        with pytest.raises(ValueError):
            PoiLists(pois, "madeupland")


# ------------------------------------------------------------------ the map
def boxes(constants, pois):
    lists, _ = written(constants, pois)
    return [(box, struct.unpack_from(">H", data, 10)[0]) for box, data in poi_tiles(lists, ROOT)]


def test_symbol_tiles_are_halved_until_they_are_small(constants, monkeypatch):
    monkeypatch.setattr(poi_module, "MOST_SYMBOLS", 2)
    half = GRID_STEPS // 2
    edge = [tied(1, "a", uv=(half - 1, 5)), tied(2, "b", uv=(half, 5)), tied(3, "c", uv=(5, half - 1))]
    lower = [(*at(0, 0), *at(half, half)), (*at(half, 0), *at(2 * half, half))]
    assert boxes(constants, edge) == [(lower[0], 2), (lower[1], 1)]                       # on an edge: in one tile; none for the upper half
    assert boxes(constants, edge[:2]) == [((*at(0, 0), *at(2 * half, 2 * half)), 2)]
    same = [tied(i, "a", uv=(5, 5)) for i in range(1, 9)]                                  # nothing takes these apart
    (box, count), = boxes(constants, same)
    assert count == 8 and box[3] - box[1] == SMALLEST_TILE


def test_symbols_outside_the_map_or_too_many_are_refused(constants):
    lists = PoiLists([tied(1, "a", uv=(GRID_STEPS, 5))], "madeupland")
    with pytest.raises(ValueError, match="1 points of interest lie outside the map"):
        poi_tiles(lists, ROOT)
    with pytest.raises(ValueError, match="do not fit into a tile"):
        build_poi_tile((*at(0, 0), *at(9, 9)), [tied(i, "a", uv=(5, 5)) for i in range(1, 600)], [(1, 48)] * 599)


def test_symbol_tiles_are_halved_until_their_brands_fit(constants):
    pois = [tied(i, f"shop {i}", brand=f"the brand with number {i}", uv=(4 * i, 5)) for i in range(1, 401)]
    found = boxes(constants, pois)
    assert len(found) > 1 and sum(count for _, count in found) == 400


# ------------------------------------------------------------------ more than there is room for
def test_what_fits_is_left_alone(constants):
    pois = [tied(i, "bp", brand="bp", uv=(i, 5)) for i in range(1, 200)]
    assert fitting_pois(pois, "madeupland", ROOT) == (pois, []) and fitting_pois([], "madeupland", ROOT) == ([], [])


def test_too_many_of_one_name_in_a_town(constants):
    pois = [tied(i, "bp", brand="bp", house=str(i), uv=(2 * i, 5), district="wood" if i > 390 else "") for i in range(1, 401)] + [tied(500, "bp", 57), tied(501, "esso")]
    kept, left_out = fitting_pois(pois, "madeupland", ROOT)
    assert {why for _, why in left_out} == {"there are too many called 'bp' in orp, kent"} and 200 < len(kept) < 400 == len(kept) + len(left_out) - 2
    assert kept[-2:] == pois[-2:]
    lists, _ = written(constants, kept)
    assert max(i & 0xFF for i in lists.ids) == search.MAX_BLOCK // SECTOR                   # as many as fit


def test_too_many_brands_in_a_town(constants):
    pois = [tied(i, f"shop {i}", brand=f"brand no {(i + 1) // 2 if i <= 1000 else i}", uv=(20 * (i % 50), 20 * (i // 50)), district="wood" if i % 9 == 0 else "")
            for i in range(1, 1200)]
    with pytest.raises(ValueError, match="do not fit into a block"):
        written_with_towns(constants, pois)
    kept, left_out = fitting_pois(pois, "madeupland", ROOT)
    assert not left_out and [p._replace(brand="") for p in kept] == [p._replace(brand="") for p in pois]
    assert min(p.number for p in kept if not p.brand) > 1000                                # the brands with one point go first
    written_with_towns(constants, kept)


def written_with_towns(constants, pois):
    lists, db = PoiLists(pois, "madeupland"), Database(constants)
    search.SearchChain(db, {ORP: {search.Street("high street"): 1}, WOOD: {}}, pois=lists)
    return lists


def test_too_many_at_one_place(constants):
    pois = [tied(i, f"shop {i}", 12 if i <= 700 else 57, uv=(5, 5)) for i in range(1, 721)]
    kept, left_out = fitting_pois(pois, "madeupland", ROOT)
    assert {why for _, why in left_out} == {"there are too many at one place in orp"} and len(kept) == (search.MAX_BLOCK - 32) // 28
    assert sum(p.category == 57 for p in kept) == 20                                       # no category goes as a whole
    written(constants, kept)


# ------------------------------------------------------------------ the categories in 0x07
def directory(constants, *args):
    db = Database(constants, *args)
    return block(db.build(), FRONT_IDS[0x07])


def test_list_of_categories(constants):
    donors = donor_categories(constants)
    assert tuple(donors) == CATEGORIES
    whole, some = directory(constants), directory(constants, [48, 12, 48])
    assert whole[DIR_TAIL:DIR_TAIL + 0x100] == constants.directory_tail                  # without points as the donor has it
    assert struct.unpack_from(">HH", some, 8) == (0x174, 2)
    assert some[0x174:0x174 + 6 * len(CATEGORIES)] == struct.pack(">6H", 12, donors[12], 0, 48, donors[48], 0).ljust(6 * len(CATEGORIES), b"\0")
    assert some[:10] == whole[:10] and some[12:0x174] == whole[12:0x174] and some[0x174 + 6 * len(CATEGORIES):] == whole[0x174 + 6 * len(CATEGORIES):]
    assert struct.unpack_from(">6H", directory(constants, [57, 28]), 0x174) == (28, donors[11], 0, 57, donors[57], 0)
    with pytest.raises(ValueError, match="lists no category 13"):
        Database(constants, [12, 13])
    with pytest.raises(ValueError, match="room for 7, not 8"):
        Database(constants, [*CATEGORIES, 28])
