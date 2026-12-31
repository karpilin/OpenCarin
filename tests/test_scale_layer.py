"""Scale layer blocks 0x14 to 0x16 and 0x1C to 0x1E, and the house number blocks 0x04, against bytes written out (no disc)."""
import struct

import pytest

from carin.parser.cf1.constants import T_PROLOG
from carin.serializer.numbers import (BY_SIDE, MIXED, NO_NUMBER, NOTHING, envelope, number_block, number_block_size, numbered_header)
from carin.serializer.scale_layer import (AREA_ORDER, BUILT_UP, GREEN, LINE_ORDER, MAIN_ROAD, RAILWAY, RIVER, ROAD, SHIFTS, SITE,
                                          WATER, Area, BlockTooLarge, Line, build_scale_layer, clip_line, line_count, size_field)
from tests.osm_fixture import TABLE

BOX = (1000 * 64, 2000 * 64, 1000 * 64 + 524_288, 2000 * 64 + 262_144)
SQUARE = ((0, 0), (0, 10), (10, 10), (10, 0))                              # clockwise


def at(u, v, shift=6):
    return BOX[0] + (u << shift), BOX[1] + (v << shift)


def ring(corners=SQUARE, dx=0, dy=0, shift=6):
    return tuple(at(u + dx, v + dy, shift) for u, v in corners)


def sections(d):
    s = struct.unpack_from(">12H", d, 8)
    return list(zip(s[::2], s[1::2]))


def categories(d):
    s0, n = sections(d)[0]
    return [struct.unpack_from(">BBH", d, s0 + 4 * i) for i in range(n + 1)]


def text(d, offset):
    return d[offset:d.index(b"\0", offset)].decode("latin-1") if offset else ""


def areas_of(d):
    """[(name, size, label point, vertices, entries of section 5)]"""
    _, (s1, n), _, (s3, _), _, _ = sections(d)
    r = [struct.unpack_from(">HHIiiHH", d, s1 + 20 * i) for i in range(n + 1)]
    return [(text(d, a[0]), a[2], a[3:5], [struct.unpack_from(">HH", d, p) for p in range(a[1], b[1], 4)],
             [struct.unpack_from(">HBB", d, p) for p in range(a[6], b[6], 4)]) for a, b in zip(r, r[1:])]


# ------------------------------------------------------------------ bytes
def test_one_area_and_one_road_in_bytes():
    d = build_scale_layer(0x16, BOX, [Area(GREEN, "wood", 234_547.4, at(5, 5), ring())],
                          [Line(ROAD, "b1", 12, (at(1, 2), at(3, 2)))], 223)
    x, y = at(5, 5)
    assert d == b"".join(bytes.fromhex(part) for part in (
        "00000000 0016 00 00",
        "0034 0002  0040 0001  0068 0001  0088 0006  0000 0000  00a0 0002",            # the six sections
        "%08x %08x %08x %08x 0001 0006" % BOX,
        "03 00 0040  6a 01 0068  00 00 0078",                                        # the end is the closing record of the lines
        "00a8 0088 00039433 %08x %08x 0000 00a0" % (x, y),
        "0000 0098 00000000 00000000 00000000 0000 00a4",
        "00ad 0098 00000003 00a0 000c 00a4 00df",
        "0000 00a0 00000000 00a0 0000 00a8 0000",
        "0000 0000  0000 000a  000a 000a  000a 0000  0001 0002  0003 0002",
        "00a8 02 00  00ad 00 10")) + b"wood\0b1\0"
    assert line_count(d) == 1


def test_a_tile_with_areas_and_no_lines_ends_its_categories_at_the_areas():
    """Section 0 closes with the closing record of the last section used. One byte more here made the software crash at the start."""
    d = build_scale_layer(0x16, BOX, [Area(SITE, None, 5000, at(1, 1), ring()), Area(GREEN, None, 500, at(1, 1), ring())], [], 223)
    (_, n), (s1, areas), lines, (s3, vertices), _, names = sections(d)
    assert (n, areas, lines, vertices, names) == (2, 2, (0, 0), 8, (0, 0))
    assert categories(d) == [(GREEN, 0, s1), (SITE, 0, s1 + 20), (0, 0, s1 + 40)]
    assert s3 == s1 + 60 and len(d) == s3 + 32                                 # the closing record is the last one of the areas
    assert struct.unpack_from(">HHI", d, s1 + 40) == (0, len(d), 0)


def test_a_tile_with_roads_only_has_no_area_section():
    lines = [Line(ROAD, None, 12, (at(0, 0), at(5, 5))), Line(MAIN_ROAD, "a20", 4, (at(1, 1), at(1, 1001), at(9, 9)))]
    d = build_scale_layer(0x16, BOX, [], lines, 223)
    (s0, n0), areas, (s2, n2), (s3, n3), _, (s5, n5) = sections(d)
    assert (n0, areas, n2, n3, n5) == (2, (0, 0), 2, 5, 1) and struct.unpack_from(">4iHH", d, 32) == (*BOX, 1, 6)
    assert s2 == s0 + 12 and categories(d) == [(MAIN_ROAD, 1, s2), (ROAD, 1, s2 + 16), (0, 0, s2 + 32)]
    name, first, metres, _, form, entry, country = struct.unpack_from(">HHIHHHH", d, s2)
    assert (text(d, name), first, form, country) == ("a20", s3, 4, 223)
    assert metres == pytest.approx(2 * 1000 * 64 / 5_555_555.6 * 111_320, rel=0.01)
    assert struct.unpack_from(">HBB", d, entry) == (name, 0, 0x10)             # a road number: no language, flag 0x10
    assert [struct.unpack_from(">HH", d, s3 + 4 * i) for i in range(5)] == [(1, 1), (1, 1001), (9, 9), (0, 0), (5, 5)]


def test_an_empty_tile_keeps_a_record_to_point_at():
    d = build_scale_layer(0x15, BOX, [], [], 223)
    s1 = 52 + 4
    assert categories(d) == [(0, 0, s1)] and len(d) == s1 + 20 and not any(d[s1:s1 + 2] + d[s1 + 4:s1 + 18])
    assert sections(d) == [(52, 0), (0, 0), (0, 0), (len(d), 0), (0, 0), (0, 0)]


@pytest.mark.parametrize("block_type, shift", [(0x16, 6), (0x15, 7), (0x1C, 8), (0x14, 9), (0x1D, 10), (0x1E, 11)])
def test_every_type_has_its_step(block_type, shift):
    d = build_scale_layer(block_type, BOX, [Area(WATER, None, 9e6, BOX[:2], ring(shift=shift))], [], 223)
    assert SHIFTS[block_type] == shift and struct.unpack_from(">H", d, 4)[0] == block_type
    assert struct.unpack_from(">HH", d, 48) == (1, shift) and areas_of(d)[0][3] == list(SQUARE)


# ------------------------------------------------------------------ areas, names
def test_the_name_of_a_place_is_an_area_with_one_vertex():
    d = build_scale_layer(0x16, BOX, [Area(BUILT_UP, "testham", 8e6, at(7, 9), (at(7, 9),)), Area(BUILT_UP, None, 4e6, at(1, 1), ring())], [], 223)
    town, place = areas_of(d)
    assert town[:2] == ("", 4_000_000) and town[4] == []
    assert place[:4] == ("testham", 8_000_000, at(7, 9), [(7, 9)]) and [e[1:] for e in place[4]] == [(2, 0)]
    with pytest.raises(ValueError, match="only the name of a place"):
        build_scale_layer(0x16, BOX, [Area(GREEN, "wood", 100, at(7, 9), (at(7, 9),))], [], 223)


def test_rings_are_clockwise_and_records_in_order():
    areas = [Area(category, f"n{i}", size, at(0, 0), ring(SQUARE[::-1]))
             for i, (category, size) in enumerate((c, s) for c in sorted(AREA_ORDER) for s in (900, 400))]
    lines = [Line(category, None, 0, (at(0, 0), at(0, n))) for category in sorted(LINE_ORDER) for n in (9, 4)]
    d = build_scale_layer(0x16, BOX, areas, lines, 223)
    assert [c for c, _, _ in categories(d)] == [3, 5, 6, 8, 1, 0x66, 0x65, 0x67, 0x68, 0x69, 0x6A, 0]
    assert [a[1] for a in areas_of(d)] == [400, 900] * 5
    assert all(set(a[3]) == set(SQUARE) for a in areas_of(d))
    doubled = [sum(p[0] * q[1] - q[0] * p[1] for p, q in zip(a[3], a[3][1:] + a[3][:1])) for a in areas_of(d)]
    assert doubled == [-200] * 10
    s2, n = sections(d)[2]
    country = [struct.unpack_from(">H", d, s2 + 16 * i + 14)[0] for i in range(n)]
    assert country == [0] * 6 + [223] * 6                                      # only roads have a country


def test_names_are_written_once_and_shared_out():
    lines = [Line(ROAD, label, 12, (at(0, 0), at(5, n))) for n, label in enumerate((None, "a1", None, "b2", "a1"))]
    d = build_scale_layer(0x16, BOX, [], [Line(RIVER, "cray", 0, (at(0, 0), at(5, 5)))] + lines, 223)
    (s2, n), (s5, names) = sections(d)[2], sections(d)[5]
    first = [struct.unpack_from(">H", d, s2 + 16 * i + 12)[0] - s5 for i in range(n + 1)]
    assert first == [0, 4, 4, 8, 8, 12, 16] and names == 4 and d.count(b"a1\0") == 1
    entries = [struct.unpack_from(">HBB", d, s5 + 4 * i) for i in range(names)]
    assert [(text(d, e[0]), *e[1:]) for e in entries] == [("cray", 2, 0), ("a1", 0, 16), ("b2", 0, 16), ("a1", 0, 16)]


@pytest.mark.parametrize("square_metres, field", [
    (0, 1), (0.4, 1), (234_547.4, 234_547), (2 ** 30 - 1, 2 ** 30 - 1), (2 ** 30, 2 ** 30), (2 ** 30 + 100, 2 ** 30 + 10),
    (1.455e9, 2 ** 30 + 19_525)])
def test_size_field(square_metres, field):
    assert size_field(square_metres) == field


def test_what_cannot_be_written_is_refused():
    road = Line(ROAD, None, 12, (at(0, 0), at(5, 5)))
    for areas, lines, message in (
            ([], [road._replace(points=((0, 0), at(5, 5)))], "inside the box"),
            ([Area(GREEN, None, 1, (0, 0), ring() + (at(9000, 0),))], [], "inside the box"),
            ([], [road._replace(points=(at(0, 0),))], "two points"),
            ([], [road._replace(category=GREEN)], "no category 0x03 of lines"),
            ([Area(RAILWAY, None, 1, at(0, 0), ring())], [], "no category 0x66 of areas"),
            ([Area(GREEN, None, 1, at(0, 0), ring() + ring()[:1])], [], "no closing one"),
            ([Area(GREEN, None, 1, at(0, 0), ring()[:2])], [], "three vertices"),
            ([], [road._replace(points=(at(0, 0), at(5, 5)) * 9000)], "smaller boxes")):
        with pytest.raises(ValueError, match=message):
            build_scale_layer(0x16, BOX, areas, lines, 223)
    with pytest.raises(ValueError, match="no scale layer"):
        build_scale_layer(0x17, BOX, [], [road], 223)
    with pytest.raises(ValueError, match="too large"):
        build_scale_layer(0x16, (0, 0, 1 << 23, 64), [], [], 223)
    size = len(build_scale_layer(0x16, BOX, [], [road], 223))
    assert build_scale_layer(0x16, BOX, [], [road], 223, limit=size)
    with pytest.raises(BlockTooLarge, match=f"need {size} bytes, more than {size - 1}"):
        build_scale_layer(0x16, BOX, [], [road], 223, limit=size - 1)


def test_clip_line():
    box = (0, 0, 100, 100)
    assert clip_line([(10, 10), (50, 50), (90, 10)], box) == [((10, 10), (50, 50), (90, 10))]
    assert clip_line([(50, 50), (150, 50), (150, 60), (50, 60)], box) == [((50, 50), (100, 50)), ((100, 60), (50, 60))]
    assert clip_line([(200, 200), (300, 300)], box) == []


# ------------------------------------------------------------------ house numbers
def test_number_block():
    rows = [(1, 2, 87, 84, BY_SIDE), NOTHING, (NO_NUMBER, 12, NO_NUMBER, 1, MIXED)]
    d = number_block(0x0270_1903, rows)
    assert d == bytes.fromhex("00000000 0004 00 00 0010 0003 02701903  0001 0002 0057 0054 0002  7fff 7fff 7fff 7fff 0000"
                              "7fff 000c 7fff 0001 0001")
    assert number_block_size(3) == len(d)


@pytest.mark.parametrize("row, message", [
    ((1, NO_NUMBER, NO_NUMBER, NO_NUMBER, BY_SIDE), "both ends"), ((1, 2, 3, 5, BY_SIDE), "only odd or only even"),
    ((1, 2, 3, 4, 0), "scheme 0"), ((*NOTHING[:4], BY_SIDE), "scheme 0"), ((0, 2, 3, 4, MIXED), "numbers go from 1"),
    ((1, 2, 3, 4, 3), "schemes from 0")])
def test_number_block_refuses(row, message):
    with pytest.raises(ValueError, match=message):
        number_block(0x501, [row])


def test_envelope():
    none = NO_NUMBER
    split = (9, 2, 1, 84, BY_SIDE)
    assert envelope([split]) == (2, 84, 1, 9)
    assert envelope([split, NOTHING, (none, 11, none, 33, BY_SIDE)]) == (2, 84, 1, 33)
    assert envelope([(none, 11, none, 33, BY_SIDE)]) == (none, none, 11, 33)
    assert envelope([(none, 11, none, 33, MIXED)]) == (12, 32, 11, 33)          # both parities of the interval
    assert envelope([(12, none, 1, none, MIXED)]) == (2, 12, 1, 11)
    assert envelope([(7, none, 7, none, MIXED)]) == (none, none, 7, 7)
    assert envelope([NOTHING]) == envelope([]) == (none,) * 4


def test_header_of_a_street_tile_with_numbers():
    before = bytes(range(TABLE[T_PROLOG]))
    after = numbered_header(before, 0x0002_F501)
    assert len(after) == len(before) and after[0x54:0x58] == bytes.fromhex("0002f501") and after[0x70:0x74] == bytes.fromhex("01010000")
    assert {i for i in range(len(before)) if after[i] != before[i]} <= {*range(0x54, 0x58), *range(0x70, 0x74)}
