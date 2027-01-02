"""The packed tables of a whole map give what the plain ones of a map in one piece give (no disc, no OSM data)."""
import random

import pytest

numpy = pytest.importorskip("numpy")

from carin.osm import disc  # noqa: E402
from carin.osm.cells import RUNS  # noqa: E402
from carin.osm.disc import fit_streets, town_lists  # noqa: E402
from carin.osm.packed import PackedPois, StreetRuns, Texts, TiedRows, places_of  # noqa: E402
from carin.osm.streets import Label  # noqa: E402
from carin.serializer import search  # noqa: E402
from carin.serializer.numbers import NO_NUMBER  # noqa: E402
from carin.serializer.poi import Poi, PoiLists, fitting_pois, poi_tiles  # noqa: E402
from carin.serializer.search import Street, Town  # noqa: E402

KEYS = [(column, row) for column in range(4) for row in range(3)]
HOME = Town("home", "shire")
NONE = (NO_NUMBER,) * 4


def lists_of(runs, cells=1):
    """(the packed lists, what was cut off, the plain ones, what was cut off there); a run is (label, tile, offset, count, numbers). Cells have columns of tiles of their own."""
    packed = StreetRuns(Texts())
    for cell in reversed(range(cells)):
        own = [run for run in runs if run[1][0] % cells == cell]
        labels = sorted({run[0] for run in own}, reverse=True)
        packed.add(numpy.array([(*key, offset, count, labels.index(label), numbers) for label, key, offset, count, numbers in own], RUNS), labels)
    found, left_out = packed.lists(numpy.array(KEYS), HOME)
    plain, cut = {}, {}
    for town, streets in (town_lists((run[0], run[1:4]) for run in sorted(runs, key=lambda run: run[1:3])) or {HOME: {}}).items():
        plain[town], gone = fit_streets(streets)
        cut.update(((town, street), n) for street, n in gone.items())
    return found, left_out, plain, cut


def drawn(seed):
    """Few names, so that towns share districts, districts have the name of their town or of another one, and a street is in several parts."""
    lot = random.Random(seed)
    label = lambda: Label(town=lot.choice("abc"), region=lot.choice(("", "a")), name=lot.choice(("high street", "mill lane", "church road")), district=lot.choice(("", "", "a", "b", "d")))
    places = lot.sample([(key, 116 + 32 * k) for key in KEYS for k in range(9)], lot.randrange(60))
    return [(label(), key, offset, lot.randint(1, 5), lot.choice((NONE, (1, 9, 2, 8)))) for key, offset in places]


@pytest.mark.parametrize("seed", range(40))
def test_lists_of_streets(monkeypatch, seed):
    """The same towns, streets and runs, each in the same order where the order is on the disc."""
    if seed % 2:
        monkeypatch.setattr(search, "MAX_LINKS", 3)
        monkeypatch.setattr(disc, "MAX_LINKS", 3)
    runs = drawn(seed)
    found, left_out, plain, cut = lists_of(runs, 1 + seed % 3)
    assert {town: {street: [run[:3] for run in links] for street, links in found[town].items()} for town in found} == plain and dict(left_out) == cut
    assert len(found) == len(plain) and all(town in found for town in plain) and Town("z") not in found
    assert found.entries == sum(map(len, plain.values())) and found.links == sum(len(links) for streets in plain.values() for links in streets.values())
    numbers = {run[1:3]: run[4] for run in runs}
    assert all(found.numbers(run) == numbers[run[:2]] for town in found for links in found[town].values() for run in links)
    named = {(run[0].town, run[0].name): False for run in runs}
    for run in runs:
        named[run[0].town, run[0].name] |= run[4] != NONE
    assert found.streets() == (len(named), sum(named.values()))


def test_the_later_of_two_lists_of_one_district_stays():
    """Two towns of one name have the same district: its list has the street of the one whose first street comes later on the map."""
    label = lambda region: Label(town="a", region=region, name="mill lane", district="d")
    for first, last in (("x", "y"), ("y", "x")):
        found, _, plain, _ = lists_of([(label(first), (0, 0), 116, 1, NONE), (label(last), (1, 0), 148, 2, NONE)], 2)
        assert [run[:3] for run in found[Town("d", "a")][Street("mill lane")]] == [((1, 0), 148, 2)] == plain[Town("d", "a")][Street("mill lane")]


def test_a_table_about_a_tile_that_is_not_there():
    keys = numpy.array(KEYS)
    assert places_of(keys, numpy.array([3, 0]), numpy.array([2, 1])).tolist() == [11, 1]
    for column, row in ((0, 3), (3, 3), (-1, 0)):
        with pytest.raises(ValueError, match="a street tile that no cell has"):
            places_of(keys, numpy.array([column]), numpy.array([row]))


# ------------------------------------------------------------------ points of interest
def points(seed, number=70):
    lot = random.Random(seed)
    names = ("bp", "the bell", "old fort", "\xe9clair")
    found = [Poi(lot.choice((11, 12, 37)), lot.choice(names), 64 * lot.randrange(2000), 64 * lot.randrange(2000), (k, 1, 2), lot.choice(("", "bp", "fort")), lot.choice(("", "12")), lot.choice(("", "+4412")),
                lot.choice(("", "me1 1aa")), lot.random() < 0.2, f"n{k}", k + 1, lot.choice(KEYS), 116 + 32 * k, k % 2, lot.choice(("", "mill lane")), lot.choice(("", "wood")), lot.choice(("orp", "zeal")), "kent")
            for k in range(number)]
    return [poi._replace(number=i) for i, poi in enumerate(sorted(found), 1)]


def packed(pois):
    rows = TiedRows(Texts())
    rows.add([(poi, poi, 1.0) for poi in pois[::-1]])
    return rows.once(numpy.array(KEYS))


def test_points_of_interest_are_what_they_were():
    pois = points(1)
    found = packed(pois)
    assert isinstance(found, PackedPois) and list(found) == pois
    other, one, two = [i for i, poi in enumerate(pois) if poi.brand][:3]
    some = found.picked([two, one, other], bare=[one, two])
    assert list(some) == [found[two]._replace(brand=""), found[one]._replace(brand=""), found[other]] and len(some) == 3
    assert list(found) == pois                                                  # the table itself stays as it was


@pytest.mark.parametrize("seed, room", [(2, None), (3, None), (4, 700), (5, 700)])
def test_the_lists_of_points_are_the_same_from_both(monkeypatch, seed, room):
    from carin.serializer import poi as poi_module
    if room:
        monkeypatch.setattr(poi_module, "MAX_BLOCK", room)
        monkeypatch.setattr(search, "MAX_BLOCK", room)
    table = packed(points(seed, 400))
    root = 0, 0, 131_072
    (kept, gone), (plain, gone_plain) = fitting_pois(table, "united kingdom", root), fitting_pois(list(table), "united kingdom", root)
    assert list(kept) == list(plain) and gone == gone_plain and bool(gone) == bool(room)
    made = []
    for pois in (kept, plain):
        lists = PoiLists(pois, "united kingdom")
        lists.trees.ids, lists.ids = ([first + k << 8 | 9 for k in range(3000)] for first in (1000, 5000))
        made.append((lists.categories, {town: lists.of(town) for town in [*lists.towns, None]}, list(lists.detail_blocks()), poi_tiles(lists, root)))
    assert made[0] == made[1]
