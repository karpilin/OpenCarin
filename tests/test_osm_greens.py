"""Which green areas the 1 km layer gets, on made-up shapes in metres (no disc, no OSM data)."""
import pytest

pytest.importorskip("shapely")

from shapely.geometry import Polygon, box  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from carin.osm.greens import ALWAYS, LIMITS, OWN_NAME, WHOLE, Around, Patch, choose_greens, join_nameless, width  # noqa: E402
from carin.osm.shapes import closed, plain, simpler  # noqa: E402

WOOD, PARK, MEADOW, GRASS, GARDEN = ({"natural": "wood"}, {"leisure": "park"}, {"landuse": "meadow"}, {"landuse": "grass"}, {"leisure": "garden"})
NOTHING = Polygon()
FIELDS = Around((), NOTHING, (), (), NOTHING)
TOWN = FIELDS._replace(town=box(-5000, -5000, 5000, 5000))


def patch(shape, tags=WOOD, name=None, label=None):
    return Patch({**tags, "name": name} if name else tags, label, shape)


def square(m2, x=0.0, y=0.0):
    side = m2 ** 0.5
    return box(x, y, x + side, y + side)


def sizes(greens, around=TOWN, limits="usual", meadows=True):
    return [round(g.shape.area, -1) for g in choose_greens(greens, around, LIMITS[limits], meadows)[0]]


def why(greens, around=TOWN, limits="usual", meadows=True):
    return dict(choose_greens(greens, around, LIMITS[limits], meadows)[1])


# ------------------------------------------------------------------ size
def test_a_small_wood_is_kept_in_town_but_not_in_fields():
    wood = [patch(square(1500))]
    assert sizes(wood) == [1500] and sizes(wood, FIELDS) == [] and sizes([patch(square(2600))], FIELDS) == [2600]
    assert sizes([patch(square(900))]) == [] and why([patch(square(900))]) == {"too small": 1}


def test_what_the_word_small_parks_changes():
    small = [patch(square(m2, 1000 * i), tags) for i, (m2, tags) in enumerate(((400, PARK), (600, WOOD), (1500, WOOD), (2600, WOOD)))]
    assert sizes(small) == [2600, 1500, 400] and sizes(small, limits="few") == [2600] and sizes(small, limits="all") == [2600, 1500, 600, 400]


def test_public_greens_may_be_small():
    assert sizes([patch(square(400), PARK)], FIELDS) == [400] and sizes([patch(square(250), PARK)]) == []
    assert sizes([patch(square(400), {**PARK, "access": "private"})]) == []
    assert sizes([patch(square(400), {"landuse": "village_green"})]) == [400] == sizes([patch(square(400), GARDEN, "Rose Garden")])


def test_grass_and_gardens_need_a_name():
    assert sizes([patch(square(5000), GRASS)]) == [] == sizes([patch(square(5000), GARDEN)])
    assert sizes([patch(square(1500), GRASS, "Nut Green")]) == [1500] and sizes([patch(square(900), GRASS, "Nut Green")]) == []


def test_a_common_or_a_meadow_that_is_grass_or_a_garden_as_well_needs_no_name():
    for tags in ({**GRASS, "leisure": "common"}, {**GARDEN, **MEADOW}, {**GRASS, **WOOD}):
        assert sizes([patch(square(12_000), tags)]) == [12_000] == sizes([patch(square(12_000), tags)], TOWN._replace(schools=(box(0, 0, 150, 150),)))


def test_named_grass_on_a_traffic_island_or_a_school_is_no_green():
    green = [patch(square(1500, 10, 10), GRASS, "Nut Green")]
    assert why(green, TOWN._replace(islands=(box(0, 0, 80, 80),))) == {"a traffic island": 1}
    assert sizes(green, TOWN._replace(islands=(box(0, 0, 300, 300),))) == [1500]                 # a large ring holds a green
    assert why(green, TOWN._replace(schools=(box(0, 0, 80, 80),))) == {"on the land of a school": 1}
    assert sizes([patch(square(1500, 10, 10))], TOWN._replace(schools=(box(0, 0, 80, 80),))) == [1500]          # a wood stays


def test_meadows_without_a_name():
    fields = [patch(square(20_000), MEADOW), patch(square(20_000, 1000), MEADOW, "Cow Meadow")]
    assert sizes(fields) == [20_000, 20_000] and sizes(fields, meadows=False) == [20_000]
    assert why(fields, meadows=False) == {"a meadow without a name": 1}


# ------------------------------------------------------------------ what is near
def test_a_small_area_stands_alone():
    large, small = patch(square(20_000)), lambda away: patch(square(1500, 20_000 ** 0.5 + away))
    assert why([large, small(20)]) == {"small and beside a larger one": 1} and sizes([large, small(60)]) == [20_000, 1500]
    park = patch(square(1500, 20_000 ** 0.5 + 20), PARK)
    assert sizes([large, park]) == [20_000, 1500]                                                 # a public one may be near
    assert sizes([large, small(20)], limits="all") == [20_000, 1500]


def test_woods_on_a_golf_course():
    golf = TOWN._replace(sites=(box(-500, -500, 500, 500),))
    assert why([patch(square(3000))], golf) == {"small and inside a golf course or another ground": 1}
    assert sizes([patch(square(6000)), patch(square(6500, 100))], golf) == [6500, 6000]           # 22 m apart: that does not count there


def test_woods_and_meadows_along_a_motorway():
    road = TOWN._replace(motorways=box(-100, -100, 100, 100))
    assert why([patch(square(8000)), patch(square(3000, -80, -80), MEADOW)], road) == {"a wood or meadow beside a motorway": 2}
    assert sizes([patch(square(12_000, -90, -90)), patch(square(3000, 200)), patch(square(400, 60, 60), PARK)], road) == [12_000, 3000, 400]
    assert sizes([patch(square(8000))], road, "all") == [8000] == sizes([patch(square(8000), WOOD, "Nut Wood")], road)


# ------------------------------------------------------------------ joining, and names
def test_neighbours_without_a_name_are_one_area():
    two = [patch(box(0, 0, 50, 30)), patch(box(55, 0, 105, 30))]
    (whole, members), = join_nameless(two)
    assert len(members) == 2 and whole.shape.area == pytest.approx(105 * 30, rel=1e-3)
    assert sizes(two, FIELDS) == [3150] and len(join_nameless([two[0], patch(box(65, 0, 105, 30))])) == 2


def test_what_has_no_name_joins_a_larger_area_that_has_one_and_never_the_reverse():
    named, beside = patch(box(0, 0, 200, 200), WOOD, "Nut Wood", "nut wood"), patch(box(205, 0, 260, 60))
    (whole, _), = join_nameless([beside, named])
    assert whole.label == "nut wood" and whole.shape.area > 200 * 200 + 55 * 60
    larger = patch(box(205, 0, 505, 300))
    assert sorted((g.label or "", len(members)) for g, members in join_nameless([named, larger])) == [("", 1), ("nut wood", 1)]
    far = patch(box(265, 0, 300, 60))                                                             # reached through its neighbour
    assert len(join_nameless([named, beside, far])) == 1


def test_a_named_area_inside_a_larger_one_keeps_its_name_only_when_it_is_large():
    park = patch(box(0, 0, 1000, 1000), PARK, "Great Park", "great park")
    small, large = (patch(square(m2, 100, 100), WOOD, "Nut Wood", "nut wood") for m2 in (OWN_NAME - 1000, OWN_NAME + 1000))
    labels = lambda *greens: [g.label for g in choose_greens(greens, TOWN)[0]]
    assert labels(park, small) == ["great park"] and labels(park, large) == ["great park", "nut wood"]


def test_from_which_size_on_a_wood_in_a_park_keeps_its_name():
    park = patch(box(0, 0, 1000, 1000), PARK, "Great Park", "great park")
    for m2, labels in ((40_000, ["great park"]), (60_000, ["great park", "nut wood"])):
        assert [g.label for g in choose_greens([park, patch(square(m2, 100, 100), WOOD, "Nut Wood", "nut wood")], TOWN)[0]] == labels


def test_a_name_that_does_not_count_joins_like_none():
    """The caller gives a label only from ground.NAMED_FROM on; the name in the tags alone does not keep areas apart."""
    assert len(join_nameless([patch(box(0, 0, 50, 50), WOOD, "Nut Wood"), patch(box(55, 0, 105, 50), WOOD, "Oak Wood")])) == 1
    assert len(join_nameless([patch(box(0, 0, 50, 50), WOOD, "Nut Wood", "nut wood"), patch(box(55, 0, 105, 50), WOOD, "Oak Wood", "oak wood")])) == 2


# ------------------------------------------------------------------ large areas
FINGERS = unary_union([box(0, 0, 60, 60), *(box(60, 8 * i, 60 + 440, 8 * i + 4) for i in range(7))])       # 3,600 m2 and seven strips of 1,760


def test_an_area_over_the_limit_never_goes_with_its_strips():
    assert FINGERS.area > ALWAYS and plain(FINGERS, 15, 0, 0).area == pytest.approx(FINGERS.area)          # more than half would go
    neck = unary_union([box(0, 0, 80, 80), box(80, 40, 200, 50), box(200, 0, 260, 60)])                    # two woods and a path between
    assert neck.area > ALWAYS
    beside = patch(box(0, -330, 260, -30))                                                                  # 30 m from both
    assert sizes([patch(neck), beside]) == [78_000, 6400, 3600]
    alone = [patch(box(0, 0, 80, 80)), patch(box(200, 0, 260, 60)), beside]                                 # the same two as woods of their own
    assert sizes(alone) == [78_000]


def test_a_large_wood_that_would_lose_much_keeps_its_strips():
    """A wood of 15,040 m2 and nine paths of trees, 46 % of it: without them less than 60 % of it would be drawn."""
    comb = unary_union([box(0, 0, 90, 90), *(box(90, 10 * i, 250, 10 * i + 4.9) for i in range(9))])
    cut = plain(comb, 15, 15, 5000).area
    assert comb.area > 10_000 and 0.5 * comb.area < cut < 0.6 * comb.area
    assert sizes([patch(comb)])[0] >= 0.99 * comb.area


def test_a_wood_that_only_touches_the_land_of_a_motorway_stays():
    road = TOWN._replace(motorways=box(-100, -100, 40, 100))
    assert sizes([patch(box(0, 0, 100, 50))], road) == [5000] and sizes([patch(box(0, 0, 60, 50))], road) == []


@pytest.mark.parametrize("limits", LIMITS)
def test_most_of_every_large_area_is_drawn(limits):
    crumbs = unary_union([square(700, 60 * i, 60 * j) for i in range(5) for j in range(5)])                 # 17,500 m2 in 25 pieces
    strip = box(0, 1000, 900, 1012)
    areas = [crumbs, FINGERS, strip, unary_union([square(9000, 3000), square(1100, 3300)])]
    found = unary_union([g.shape for g in choose_greens([patch(a) for a in areas] + [patch(box(-300, -300, 400, -20))], TOWN, LIMITS[limits])[0]])
    assert WHOLE == 0.6 and all(a.area >= ALWAYS and found.intersection(a).area > WHOLE * a.area - 1 for a in areas)


# ------------------------------------------------------------------ outlines
def test_plain_outlines():
    spike = unary_union([box(0, 0, 200, 200), box(200, 50, 260, 60)])
    assert plain(spike, 15, 15, 0).area == pytest.approx(40_000) and plain(spike, 0, 0, 0).area == pytest.approx(40_600)
    strip = box(0, 0, 430, 14)
    assert plain(strip, 15, 15, 0).area == pytest.approx(strip.area) and sizes([patch(strip)]) == [6020]
    bay = box(0, 0, 200, 200).difference(box(190, 50, 200, 60))
    assert plain(bay, 0, 15, 0).area == pytest.approx(40_000)
    holes = box(0, 0, 200, 200).difference(unary_union([box(10, 10, 60, 60), box(80, 80, 190, 190)]))
    assert plain(holes, 0, 0, 5000).area == pytest.approx(40_000 - 110 ** 2)
    assert closed(unary_union([box(0, 0, 50, 50), box(58, 0, 100, 50)]), 10).geom_type == "Polygon"


def test_an_outline_moves_by_the_tolerance_at_most_and_less_on_a_small_area():
    jagged = Polygon([(0, 0), *((10 * i, 8 * (i % 2)) for i in range(1, 60)), (600, 0), (600, 400), (0, 400)])
    line = simpler(jagged, 10)
    assert len(line.exterior.coords) < 12 and line.exterior.hausdorff_distance(jagged.exterior) <= 10
    pond = Polygon([(0, 0), (9, -4), (18, 0), (22, 9), (18, 18), (9, 22), (0, 18), (-4, 9)])                 # 540 m2, eight corners
    assert simpler(pond, 10).area > 0.7 * pond.area and simpler(pond, 10).is_valid


def test_width():
    assert width(square(400)) == pytest.approx(20) and width(box(0, 0, 1000, 5)) == pytest.approx(10, rel=0.01)
    assert why([patch(box(0, 0, 300, 5))]) == {"too narrow": 1}


def test_the_order_of_the_input_does_not_matter():
    greens = [patch(square(700 + 300 * i, 37 * i, 11 * i), PARK if i % 3 else WOOD) for i in range(30)]
    result = lambda found: [(g.tags, g.shape.wkt) for g in choose_greens(found, TOWN)[0]]
    assert result(greens) == result(greens) and sizes(greens) == sizes(greens[::-1])
