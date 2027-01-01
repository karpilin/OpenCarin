"""evidence/checks/far_lines.py on made-up streets and layer tiles: each thing it requires holds, and fails when the lines are changed."""
import struct
import sys
from math import cos, hypot, radians
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "evidence" / "checks")]

import far_lines  # noqa: E402
from carin.parser.iso import K, to_carin, to_wgs84  # noqa: E402

STEP = 128
BOX = (0, 0, 64000, 64000)
TILE = (-640000, -640000, 640000, 640000)
NORTH = 111320 / K
A, B, C, D, E = (6400, 6400), (19200, 7680), (32000, 6400), (44800, 6400), (32000, 19200)


@pytest.fixture(autouse=True)
def no_fails():
    far_lines.fails.clear()
    yield
    far_lines.fails.clear()


def street(points, a, b, road_class=1, kind="road"):
    return road_class, kind, points, a, b


STREETS = [street([A, B, C], "a", "c"), street([C, D], "c", "d"), street([C, E], "c", "e"), street([D, (44800, 64000 + 6400)], "d", None), street([E, (6400, 19200), A], "e", "a")]
LINES = [(1, [A, C, D]), (1, [C, E]), (1, [D, (44800, 64000 + 6400)]), (1, [E, (6400, 19200), A])]


def look(lines=LINES, streets=STREETS, most=400.0, tiles=None):
    return far_lines.look_at(BOX, streets, tiles or [(TILE, STEP, lines)], (0, 1), most)


def test_all_holds_on_a_thinned_net():
    seen, found, metres = look()
    assert (seen["inner"], seen["ends"], seen["inner", "off"], seen["ends", "off"]) == (2, 7, 0, 0)
    assert seen["legs"] == 6 and seen["legs", "off"] == 0
    assert (seen["junctions"], seen["junctions", "off"], seen["all ends"], seen["all ends", "off"]) == (1, 0, 7, 0)
    assert max(found) == pytest.approx(1280 * NORTH, rel=1e-6)                        # B is the only vertex left out
    assert metres["road"][0] == pytest.approx(metres["road"][1]) and metres["road"][0] > 0
    assert seen["metres"] < metres["road"][0]


def test_only_what_lies_in_the_box_counts():
    """The road to the north leaves the box at y = 64000."""
    beyond = [(70000, 6400), (80000, 6400)]
    seen, found, metres = look([*LINES, (1, beyond)], [*STREETS, street(beyond, "x", "y")])
    lengths = [2 * hypot(12800, 1280), 12800, 12800, 64000 - 6400, 25600, 12800]
    assert metres["road"] == pytest.approx([sum(lengths) * NORTH] * 2, rel=1e-6)
    assert seen["metres"] == pytest.approx((sum(lengths) - lengths[0] + 25600) * NORTH, rel=1e-6)
    assert (seen["legs"], len(found)) == (6, 6)


def test_metres_from_west_to_east_at_51_north():
    """0.02 degrees of longitude at 51.4 N are 0.02 x 111,320 x cos 51.4 = 1,389 m; at the equator it would be 2,226."""
    (x0, y0), (x1, y1) = to_carin(0.10, 51.39), to_carin(0.14, 51.41)
    a, b = to_carin(0.11, 51.40), to_carin(0.13, 51.40)
    tile = (x0 - 64000, y0 - 64000, x1 + 64000, y1 + 64000)
    seen, _, metres = far_lines.look_at((x0, y0, x1, y1), [street([a, b], "a", "b")], [(tile, STEP, [(1, [a, b])])], (1,), 100.0)
    assert metres["road"] == pytest.approx([1389, 1389], abs=2) and seen["metres"] == pytest.approx(1389, abs=2)


def test_a_way_that_goes_back_behind_the_end_of_its_leg():
    """All of it lies on the line through both ends, and its far point 3,200 units before the first."""
    behind = (3200, 6400)
    _, found, _ = look([(1, [A, C])], [street([A, behind, C], "a", "c")])
    assert found == pytest.approx([3200 * NORTH])


@pytest.mark.parametrize("up, off", [(15000, 0), (25000, 1)])
def test_a_way_that_is_a_long_detour_does_not_count(up, off):
    """A leg of 130 m has a limit of 3 x 130 + 500 m, some 43,000 units; the ways here are 36,000 and 56,000 long."""
    end = (A[0] + 6400, A[1])
    seen, found, _ = look([(1, [A, end])], [street([A, (A[0], A[1] + up), (end[0], end[1] + up), end], "a", "b")], most=5000.0)
    assert (seen["legs"], seen["legs", "off"], len(found)) == (1, off, 1 - off)


@pytest.mark.parametrize("by, off", [(64 + 64, 0), (64 + 64 + 1, 1)])
def test_a_vertex_beside_the_street_is_found_out(by, off):
    moved = (6400 + by, 19200)
    seen, _, _ = look([*LINES[:3], (1, [E, moved, A])])
    assert seen["inner", "off"] == off and seen["legs", "off"] == 2 * off


def test_a_vertex_of_another_class_does_not_count():
    seen, _, _ = look(streets=[*STREETS[:4], street(STREETS[4][2], "e", "a", road_class=0)])
    assert seen["inner", "off"] == 1


def test_a_junction_without_a_vertex():
    seen, _, _ = look([(1, [A, D]), *LINES[2:]])
    assert (seen["junctions"], seen["junctions", "off"]) == (1, 1)


def test_a_line_end_that_meets_nothing():
    seen, _, _ = look([(1, [A, C, D]), (1, [(32000, 19200 - 640), E]), *LINES[2:]])
    assert seen["all ends", "off"] == 1
    alone = look([(1, [A, C]), (1, [(32000, 6400 + 64), (32000, 6400 + 64)])])[0]
    assert alone["all ends", "off"] == 4                                              # a line of one place does not meet itself


def test_both_arcs_between_the_same_two_places_are_followed():
    """Two sides of a roundabout give the same leg twice. With only one of them drawn, the longer side is not followed."""
    short, long = [A, B, C], [A, (19200, 0), C]
    streets = [street(short, "a", "c", kind="roundabout"), street(long, "c", "a", kind="roundabout")]
    both, one = ([(1, [A, C])] * n for n in (2, 1))
    _, found, metres = look(both, streets)
    assert metres["roundabout"][0] == pytest.approx(metres["roundabout"][1])
    assert sorted(found) == pytest.approx([1280 * NORTH, 6400 * NORTH], rel=1e-6)
    _, found, metres = look(one, streets)
    assert metres["roundabout"][1] < 0.5 * metres["roundabout"][0] and len(found) == 1
    _, found, metres = look(both, streets, most=5000 * NORTH)                          # the other side is farther than allowed: not taken for the second leg
    assert metres["roundabout"][1] < 0.5 * metres["roundabout"][0] and max(found) < 5000 * NORTH


def test_a_leg_cut_at_a_tile_edge_is_one_leg():
    west, east = (TILE[0], TILE[1], 25600, TILE[3]), (25600, TILE[1], TILE[2], TILE[3])
    cut = (25600, 6400)
    tiles = [(west, STEP, [(1, [A, cut])]), (east, STEP, [(1, [cut, C, D])])]
    seen, found, _ = look(tiles=tiles)
    assert (seen["cut"], seen["legs"], seen["legs", "off"], seen["left open"]) == (2, 2, 0, 0)
    assert seen["cut", "off"] == 2 and not seen["ends", "off"] and len(found) == 2
    seen, _, _ = look(tiles=[tiles[0], (east, STEP, [(1, [C, D])])])
    assert (seen["legs"], seen["left open"]) == (1, 1)


def test_street_segments_reads_a_tile():
    d = bytearray(400)
    nodes, edges, segments, shape = 120, 136, 152, 152 + 2 * 32
    for section, (at, count) in {4: (segments, 1), 5: (nodes, 2), 6: (edges, 1)}.items():
        struct.pack_into(">HH", d, 8 + 4 * section, at, count)
    struct.pack_into(">4i", d, 0x44, 1000, 2000, 66536, 67536)
    struct.pack_into(">HH", d, nodes + 8, 3, 4)
    struct.pack_into(">HH", d, edges, 0, 7)
    struct.pack_into(">3H", d, segments, nodes + 8, edges, shape)
    struct.pack_into(">HH", d, shape, 2, 5)
    struct.pack_into(">H", d, segments + 32 + 4, shape + 6)
    d[segments + 0x0B], d[segments + 0x10], d[segments + 0x11] = 0x11, 0x21, 0x23
    points = [(1000 + 3 * 64, 2000 + 4 * 64), (1000 + 2 * 64, 2000 + 5 * 64), (1000, 2000 + 7 * 64)]
    assert far_lines.street_segments(d, 99) == [(1, "slip road", points, (99, nodes + 8), None)]
    d[segments + 0x11] = 0x26
    assert far_lines.street_segments(d, 99)[0][1] == "roundabout"


def test_part_in():
    assert far_lines.part_in((-10, 5), (30, 5), (0, 0, 10, 10)) == pytest.approx(0.25)
    assert far_lines.part_in((-10, 15), (30, 15), (0, 0, 10, 10)) == 0


def judged(capsys, **options):
    seen, found, metres = look()
    far = round(far_lines.ceil(10 * max(found)) / 10, 1)
    far_lines.judge(0x1C, seen, found, metres, options.pop("distance", 0) + far, **options)
    return capsys.readouterr().out, list(far_lines.fails)


def test_judge(capsys, monkeypatch):
    monkeypatch.setitem(far_lines.CLASSES, 0x1C, (1,))
    out, fails = judged(capsys, followed=[100.0, None, None], missing=0, alone=0)
    assert not fails and out.count("PASS") == 8


@pytest.mark.parametrize("options, word", [({"distance": 0.1}, "ways are up to"), ({"distance": -0.1}, "ways are up to"), ({"followed": [99.9, None, None]}, "followed"),
                                           ({"missing": 1}, "junctions"), ({"alone": 1}, "no other line"), ({"length": 1.0}, "km long")])
def test_judge_wants_the_figures_as_they_are(capsys, monkeypatch, options, word):
    monkeypatch.setitem(far_lines.CLASSES, 0x1C, (1,))
    _, fails = judged(capsys, **options)
    assert len(fails) == 1 and word in fails[0]


@pytest.mark.parametrize("what, word", [("inner", "1 of 2 inner vertices"), ("ends", "6 of 7 ends"), ("legs", "5 of 6 legs")])
def test_judge_minds_a_single_one_that_is_not_on_a_street(capsys, monkeypatch, what, word):
    monkeypatch.setitem(far_lines.CLASSES, 0x1C, (1,))
    seen, found, metres = look()
    seen[what, "off"] += 1
    far_lines.judge(0x1C, seen, found, metres, far_lines.ceil(10 * max(found)) / 10)
    assert len(far_lines.fails) == 1 and word in far_lines.fails[0]


def test_judge_rounds_shares_down(capsys, monkeypatch):
    monkeypatch.setitem(far_lines.CLASSES, 0x1C, (1,))
    seen, found, metres = look()
    metres["road"] = [1000.0, 999.9]
    far_lines.judge(0x1C, seen, found, metres, far_lines.ceil(10 * max(found)) / 10, followed=[99.9, None, None])
    assert not far_lines.fails and "99.9 % of" in capsys.readouterr().out


def test_judge_wants_all_classes_of_the_layer(capsys):
    _, fails = judged(capsys)
    assert len(fails) == 1 and "classes (1,)" in fails[0]


def test_metres_are_those_of_the_place():
    streets = far_lines.Streets([], (0,), (NORTH * cos(radians(to_wgs84(0, 32000)[1])), NORTH), 128)
    assert streets.metres((0, 0), (0, 64)) == pytest.approx(64 * NORTH)
    assert streets.off((5, 5), (0, 0), (0, 0)) == pytest.approx(streets.metres((0, 0), (5, 5)))
