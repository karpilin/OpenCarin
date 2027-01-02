"""The table of a whole country, made without the map in memory, against the table that `make_national` makes of the same file (no disc, no OSM data). One step of x or y is
10 m. Both are written away and compared byte by byte, for maps with one thing on them that is easily lost and for maps drawn by lot."""
import random
from collections import Counter
from dataclasses import fields

import pytest

numpy = pytest.importorskip("numpy")
osmium = pytest.importorskip("osmium")
pytest.importorskip("tomllib")

from carin.osm import light, pois  # noqa: E402
from carin.osm.extract import NoRoads  # noqa: E402
from carin.osm.graph import split_ways  # noqa: E402
from carin.osm.light import SQUARE, national_of_file, squares_with_roads  # noqa: E402
from carin.osm.national import ARRAYS, make_national  # noqa: E402
from carin.osm.pbf import UNITS, pbf_elements, positions  # noqa: E402
from carin.osm.pois import read_poi_table  # noqa: E402
from tests.test_osm_extract import CROSS, lonlat, node, rel, square, way  # noqa: E402
from tests.test_osm_pbf import BOX, INSIDE, OUTSIDE, PATH, written  # noqa: E402

TABLE = read_poi_table()
HOME = {"highway": "residential"}


def both(folder, elements, box=BOX, table=TABLE, **options):
    """The table that both make of these elements; or what both raise."""
    path, found = written(folder / "map.osm.pbf", elements), []
    for name, make in (("plain", lambda: make_national(pbf_elements(path, box, table), table, **options)),
                       ("light", lambda: national_of_file(path, box, table, scratch=folder / "scratch", **options)[0])):
        try:
            made = make()
            made.save(folder / name)
            found.append((made, {file.name: file.read_bytes() for file in sorted((folder / name).iterdir())}))
        except ValueError as e:
            found.append((None, (type(e), str(e))))
    (plain, files), (made, others) = found
    if plain and made:
        for f in fields(plain):
            a, b = getattr(plain, f.name), getattr(made, f.name)
            assert numpy.array_equal(a, b) if f.name in ARRAYS else a == b, f.name
    assert others == files
    return plain


# ------------------------------------------------------------------ one thing after the other
def test_the_map_of_the_reader(tmp_path):
    made = both(tmp_path, INSIDE + OUTSIDE + [PATH])
    assert len(made.pieces) > 3 and made.barriers and made.rules and len(made.pois) == 2 and len(made.places) == 2
    assert not both(tmp_path, INSIDE, table=None).with_pois and not both(tmp_path, INSIDE, pedestrian=False, tertiary="numbered").pedestrian
    assert both(tmp_path, INSIDE, latitude=60.0).latitude == 60.0


def test_the_largest_thing_in_memory_is_no_list_of_elements(tmp_path, monkeypatch):
    """Nothing here makes dicts of the whole map, and no `Road` of each piece."""
    made = Counter()
    real = light.Pieces.road
    monkeypatch.setattr(light.Pieces, "road", lambda self, i: made.update(["road"]) or real(self, i))
    monkeypatch.setattr("carin.osm.extract._Elements.__init__", None)
    roads = [way(1000 + i, [100 + i, 101 + i], **HOME) for i in range(40)] + [node(100 + i, i % 7, i, barrier="no") for i in range(41)]
    both_ways = written(tmp_path / "map.osm.pbf", CROSS + roads)
    assert len(national_of_file(both_ways, BOX)[0].pieces) == 44 and not made


PLACES = [node(200, 12, 12, place="town", name="Town"), node(201, 20, 20, place="village", name="Village")]
MAPS = {
    "a lane that joins a street, and another that is private": CROSS + [
        node(20, 10, 30), node(21, 10, 40), node(22, 20, 40), node(30, 0, 20), way(20, [4, 20], highway="service", access="private"), way(21, [20, 21], **HOME, name="Far Road"),
        way(22, [21, 22], highway="tertiary", name="Farther Road"), way(23, [4, 30], highway="service"), way(24, [30, 20], highway="service")],
    "gates, bollards and a lock": CROSS + [
        node(6, 30, 10, barrier="gate"), node(7, 40, 10, barrier="bollard"), node(8, 50, 10, barrier="gate", locked="yes"), node(9, 30, 20, barrier="lift_gate", access="private"),
        node(13, 40, 20, barrier="stile"), way(13, [2, 6, 7, 8], **HOME, name="Gated Mews"), way(14, [6, 9, 7], **HOME), way(15, [1, 13, 8], highway="tertiary")],
    "slip roads, and a loop that is a way of its own": CROSS + [
        node(30, 30, 10), node(31, 40, 10), node(32, 40, 20), node(33, 30, 20), way(30, [1, 2], highway="motorway"), way(31, [2, 30], highway="motorway_link", oneway="yes"),
        way(32, [30, 31, 32, 33, 30], highway="trunk", junction="roundabout"), way(33, [33, 4], highway="trunk_link"), way(34, [32, 31], highway="trunk", oneway="-1")],
    "a node that follows itself, and one that a way has twice": CROSS + [
        node(30, 30, 10), node(31, 40, 10), node(32, 40, 20), way(30, [2, 30, 30, 31], **HOME), way(31, [2, 2], **HOME), way(32, [31, 31, 32, 31, 30, 32], highway="service"),
        way(33, [32, 32, 4, 4], highway="pedestrian"), way(34, [3, 31, 31, 1], highway="pedestrian")],
    "pedestrian streets, one in the air, one with a node of its own at the place of another": CROSS + [
        node(30, 30, 10), node(31, 30, 30), node(32, 40, 30), node(33, 5, 10), node(34, 5, 20), node(35, 2, 20), node(36, 5, 10), way(30, [2, 30], highway="pedestrian", name="Walk"),
        way(31, [31, 32], highway="pedestrian"), way(32, [1, 33, 5], **HOME), way(33, [36, 34], highway="pedestrian"), way(34, [34, 35, 33], highway="footway"), way(36, [36, 35], **HOME),
        way(35, [1, 2, 3, 1], highway="pedestrian", area="yes"), way(37, [3, 4], highway="pedestrian", foot="private")],
    "turns, by a node, by a way, and some that say nothing": CROSS + [
        node(30, 20, 20), way(30, [2, 30], **HOME), way(31, [30, 4], **HOME), rel(3, [("w10", "from"), ("n5", "via"), ("w12", "to")], type="restriction", restriction="only_left_turn"),
        rel(4, [("w11", "from"), ("w30", "via"), ("w31", "to")], type="restriction", restriction="no_u_turn"), rel(5, [("w10", "from"), ("n5", "via")], type="restriction", restriction="no_exit"),
        rel(6, [("w10", "from"), ("n5", "via"), ("w11", "to")], type="restriction", restriction="sometimes"), rel(7, [("w10", "from"), ("n5", "via"), ("w11", "to")], type="restriction:bus")],
    "towns by addresses, of nodes, houses and a relation that gives the street": CROSS + PLACES + [
        node(40, 5, 11, addr__housenumber="7", addr__street="West Road", addr__city="Post Town ", addr__postcode="BR7 5AB"), node(41, 6, 11, addr__housenumber="8", addr__city="Other"),
        node(42, 7, 11, addr__housenumber="none"), node(43, 7, 12, addr__housenumber="none", addr__place="Here"), node(44, 7, 13, addr__city="Third", addr__postcode="BR7"), node(45, 9, 9, addr__housenumber="12"), *square(50, 14, 11, 1),
        way(50, [50, 51, 52, 53, 50], building="yes", addr__housenumber="1"), way(51, [50, 51, 52], building="yes", addr__city="Third", addr__postcode="BR7 1AA"),
        rel(9, [("w50", "house"), ("n41", "address"), ("w10", "street")], type="associatedStreet", name="East Road"), rel(8, [("n42", "house")], type="street", name="Far Road")],
    "places that are areas, with a label, and districts": CROSS + PLACES + [
        *square(60, 0, 0, 30), *square(70, 2, 2, 9), *square(80, 40, 40, 3), node(90, 4, 4), node(91, 41, 41), node(92, 300, 300, place="city", name="Far"), way(60, [60, 61, 62], boundary="administrative"),
        way(61, [62, 63, 60]), way(70, [70, 71, 72, 73, 70], place="suburb", name="Inner"), way(80, [80, 81, 82, 83, 80], place="village", name="Village"), way(90, [90, 1], natural="tree_row"),
        rel(10, [("w60", "outer"), ("w61", "outer"), ("n90", "label")], type="boundary", boundary="administrative", admin_level="6", name="Shire", place="county"),
        rel(11, [("w80", "outer"), ("n91", "label")], type="multipolygon", place="hamlet", name="No Label"), rel(12, [("w80", "outer"), ("n90", "admin_centre")], type="boundary", place="hamlet", name="Label"),
        rel(13, [("w80", "outer"), ("n92", "label")], type="boundary", place="locality", name="Label Beyond")],
    "a county around the whole box, and one that is not whole": CROSS + PLACES + [
        *square(60, -900, -900, 1800), *square(70, -800, -800, 1600), way(60, [60, 61, 62]), way(61, [62, 63, 60], highway="residential", name="Along The Border"), way(70, [70, 71, 72, 73]),
        rel(10, [("w60", "outer"), ("w61", "outer")], type="boundary", boundary="administrative", admin_level="6", name="Shire"),
        rel(11, [("w70", "outer"), ("w71", "outer")], type="boundary", boundary="administrative", admin_level="6", name="Broken")],
    "counties that share a part of their border, and one without the line of its hole": CROSS + PLACES + [
        *square(60, -900, -900, 1800), node(64, -950, 0), node(65, -960, 900), way(60, [60, 61, 62]), way(61, [62, 63], **HOME, name="Along The Border"), way(62, [63, 60]), way(63, [63, 65, 64, 60]),
        rel(10, [("w60", "outer"), ("w61", "outer"), ("w62", "outer"), ("w71", "inner")], type="boundary", boundary="administrative", admin_level="6", name="Shire"),
        rel(11, [("w60", "outer"), ("w61", "outer"), ("w63", "outer")], type="boundary", boundary="administrative", admin_level="5", name="Land")],
    "a house and a shop that name two towns for one district": CROSS + [
        *square(50, 14, 11, 1), node(40, 5, 11, addr__city="Yonder", addr__postcode="BR7 5AB"), way(6, [50, 51, 52, 53, 50], building="yes", addr__city="Nearby", addr__postcode="BR7 1AA"),
        node(41, 30, 30, addr__postcode="BR7 2AA", addr__city="Third")],
    "parks, schools on two sites, drives and doors": CROSS + PLACES + [
        *square(40, 12, 12, 7), *square(50, 30, 0, 9), *square(60, 33, 3, 2), node(70, 15, 12, entrance="main"), node(71, 15, 15), node(72, 30, 5), node(73, 45, 5), node(74, 47, 5, amenity="pub", name="The Edge"),
        way(40, [40, 70, 41, 42, 43, 40], leisure="park", name="Park"), way(41, [2, 70, 71], highway="service", service="driveway"), way(50, [50, 51, 52, 53, 72, 50]),
        way(51, [72, 5], highway="service", access="no"), way(60, [60, 61, 62, 63, 60], building="school"), way(52, [72, 73], highway="service", service="parking_aisle"), way(53, [2, 73], highway="motorway"),
        rel(10, [("w40", "outer"), ("w50", "outer"), ("w60", "inner")], type="multipolygon", amenity="school", name="Two Sites"), node(75, 6, 9, shop="supermarket", brand="Shop"),
        node(76, 46, 8, amenity="fuel", operator="Oil", phone="020 7946 0000"), node(77, 2, 9, amenity="atm"), node(78, 49, 49, amenity="pub", shop="supermarket", name="Far Away"), rel(11, [("w40", "outer")], type="site", historic="castle", name="Castle")],
    "roads far away that came with a historic route": CROSS + [
        node(30, 500, 500), node(31, 510, 500), node(32, 15, 15), node(33, 600, 600), way(30, [30, 31], **HOME, name="Old Street"), way(31, [5, 32], **HOME), way(32, [31, 33], highway="service"),
        rel(10, [("w30", ""), ("w31", ""), ("w32", "")], type="multipolygon", leisure="park", name="Old Way")],
    "things that are not whole": CROSS + [
        node(30, 15, 15), node(31, 16, 15), way(30, [30, 31, 999], building="yes", addr__housenumber="5", addr__city="Town"), way(31, [30, 999, 31], landuse="forest"), way(32, [31, 999], highway="service", access="no"),
        way(33, [30, 31, 998], leisure="park", name="Half"), way(34, [2, 30, 997, 31, 996], highway="service", service="driveway"), node(40, 16, 16, amenity="cafe", name="Cup"),
        way(35, [5, 30, 995], highway="pedestrian"), way(36, [31, 994], highway="service", access="private"), rel(9, [("w30", "outer"), ("w888", "outer")], type="multipolygon", amenity="school", name="School")],
    "a place whose label is not in the file, though a way has it": CROSS + PLACES + [
        *square(80, 40, 40, 3), way(80, [80, 81, 82, 83, 80], landuse="forest"), way(90, [80, 995, 81], leisure="park", name="Half"),
        rel(11, [("w80", "outer"), ("n995", "label")], type="multipolygon", place="hamlet", name="No Label")],
    "something switched off in the table that is something else too": CROSS + [node(40, 49, 49, highway="speed_camera", shop="supermarket", name="Shop")],
    "town centres": CROSS + PLACES + [node(40 + i, 9 + i, 11, shop="supermarket", name=f"Shop {i}") for i in range(8)] + [way(40, [1, 3], highway="pedestrian", name="Broad Walk")],
}


@pytest.mark.parametrize("what", MAPS)
def test_one_thing_after_the_other(tmp_path, what):
    assert len(both(tmp_path, MAPS[what]).pieces) >= 3
    both(tmp_path, MAPS[what], box=(*lonlat(-50, -50), *lonlat(12, 12)))      # with things that hang over the edge


def test_what_the_maps_are_for_is_on_them(tmp_path):
    made = {what: both(tmp_path, elements) for what, elements in MAPS.items()}
    of = lambda start: next(table for what, table in made.items() if what.startswith(start))
    assert {20, 21} <= set(of("a lane").pieces["way"].tolist()) or {23, 24} <= set(of("a lane").pieces["way"].tolist())
    assert {b.outcome for b in of("gates").barriers} == {"blocked", "way in"} and len(set((of("slip").pieces["marks"] >> 3).tolist())) == 2
    assert of("pedestrian").cuts and of("turns").rules and len(of("turns").rules_left_out) >= 2 and of("roads far").strays == {30, 32}
    assert {f.town for f in of("towns").filed if f} == {"Third"} and {"addresses without a street", "addresses without a number in the text"} <= set(of("towns").notes)
    assert {p.name for p in of("places").places} == {"Town", "Village", "Inner", "Label", "No Label", "Label Beyond", "Far"} and {f.region for f in of("a county").filed if f} == {"Shire"}
    assert {"Two Sites".lower(), "the edge", "park", "castle"} <= {n.decode() for n in of("parks").pois["name"].tolist()} and of("things").notes["ways without all nodes"] == 7
    assert 48 in of("town centres").pois["category"].tolist()


def test_faults_are_told_as_before(tmp_path):
    assert both(tmp_path, CROSS + [way(20, [1, 77], **HOME)]) is None                                # a road whose node is missing
    assert both(tmp_path, [node(1, 0, 0, place="town", name="Town")]) is None and both(tmp_path, [node(1, 0, 0), node(2, 1, 0), way(1, [1, 2], highway="footway")]) is None
    with pytest.raises(NoRoads):
        national_of_file(tmp_path / "map.osm.pbf", BOX)
    with pytest.raises(ValueError, match="none.pbf"):
        national_of_file(tmp_path / "none.pbf", BOX)
    with osmium.SimpleWriter(str(tmp_path / "mixed.pbf")) as out:
        for i in (2, 1):
            out.add_node(osmium.osm.mutable.Node(id=i, location=lonlat(i, i), tags={"place": "town"}))
    with pytest.raises(ValueError, match="not sorted"):
        national_of_file(tmp_path / "mixed.pbf", BOX)
    with osmium.SimpleWriter(str(tmp_path / "late.pbf")) as out:
        for i in (2, 1):
            out.add_relation(osmium.osm.mutable.Relation(id=i, members=[("w", 1, "")], tags={"type": "restriction"}))
    with pytest.raises(ValueError, match="not sorted"):
        national_of_file(tmp_path / "late.pbf", BOX)


def test_the_positions_of_the_nodes_are_not_there_twice(monkeypatch):
    """The kind that copies itself when it grows is for systems that have no other."""
    asked = []
    for kinds in (["flex_mem", "sparse_mmap_array"], ["flex_mem"]):
        monkeypatch.setattr(osmium.index, "map_types", lambda: kinds)
        monkeypatch.setattr(osmium.index, "create_map", asked.append)
        positions(osmium)
    assert asked == ["sparse_mmap_array", "flex_mem"]


# ------------------------------------------------------------------ by lot
ROAD_TAGS = [{"highway": kind} for kind in ("residential", "service", "service", "tertiary", "primary", "trunk", "trunk_link", "motorway", "motorway_link", "pedestrian", "footway", "unclassified")]
MORE_TAGS = [{}, {}, {"name": "High Street"}, {"name": "Low Street"}, {"access": "private"}, {"access": "no"}, {"oneway": "yes"}, {"ref": "A1"}, {"service": "driveway"}, {"junction": "roundabout"},
             {"maxspeed": "20 mph"}, {"bridge": "yes"}, {"area": "yes"}, {"motor_vehicle": "destination"}, {"addr:city": "Ash"}]
AREA_TAGS = [{"leisure": "park", "name": "Green"}, {"amenity": "school", "name": "School"}, {"building": "yes"}, {"building": "yes", "addr:housenumber": "3", "addr:street": "High Street", "addr:city": "Ash"},
             {"landuse": "forest"}, {"place": "suburb", "name": "Inner"}, {"boundary": "administrative", "admin_level": "6", "name": "Shire"}, {"amenity": "parking", "name": "Cars"},
             {"landuse": "industrial", "name": "Works"}, {}, {"natural": "wood", "name": "Wood"}]
NODE_TAGS = [{"barrier": "gate"}, {"barrier": "bollard"}, {"barrier": "gate", "access": "private"}, {"place": "town", "name": "Ash"}, {"place": "village", "name": "Elm"}, {"shop": "supermarket", "name": "Shop"},
             {"amenity": "pub", "name": "Green"}, {"entrance": "main"}, {"addr:housenumber": "5", "addr:street": "Low Street", "addr:city": "Oak", "addr:postcode": "AB1 2CD"}, {"addr:housenumber": "x"},
             {"amenity": "fuel"}, {"amenity": "atm"}, {"addr:city": "Elm"}]


def by_lot(r):
    """Nodes on a lattice, some of them at one place, and ways that cross them anyhow."""
    bare = lambda element, tags: {**element, "tags": dict(tags)}
    spots = [(r.randrange(25) * 4, r.randrange(25) * 4) for _ in range(150)]
    nodes = [bare(node(i + 1, *at), r.choice(NODE_TAGS) if r.random() < 0.35 else {}) for i, at in enumerate(spots)]
    some = lambda n: [r.randrange(1, 152 if r.random() < 0.02 else 151) for _ in range(n)]
    near = lambda n: [min(150, max(1, k + d)) for k in some(1) for d in range(n)]
    ways = [bare(way(i + 1, r.choice((some, near))(r.randrange(2, 7))), {**r.choice(ROAD_TAGS), **r.choice(MORE_TAGS), **r.choice(MORE_TAGS)}) for i in range(70)]
    ways += [bare(way(i + 100, [*ids, ids[0]] if r.random() < 0.8 else ids), r.choice(AREA_TAGS)) for i in range(40) for ids in [some(r.randrange(3, 6))]]
    member = lambda: ("w" + str(r.choice((r.randrange(1, 71), r.randrange(100, 141)))), r.choice(("outer", "outer", "inner", "")))
    kinds = [{"type": "multipolygon"}, {"type": "boundary"}, {"type": "site"}, {"type": "site", "historic": "roman_road"}]
    relations = [bare(rel(i + 1, [member() for _ in range(r.randrange(1, 4))] + [("n" + str(some(1)[0]), r.choice(("label", "house", "")))]), {**r.choice(kinds), **r.choice(AREA_TAGS)}) for i in range(25)]
    ends = [(f"w{w['id']}", n) for w in ways[:70] for n in (w["nodes"][0], w["nodes"][-1])]
    for i in range(20):
        start, at = r.choice(ends)
        relations.append(bare(rel(i + 50, [(start, "from"), (f"n{at}", "via"), (r.choice([w for w, n in ends if n == at]), "to")]), {"type": "restriction", "restriction": "no_left_turn"}))
    relations += [bare(rel(i + 80, [(f"w{r.randrange(100, 141)}", "house"), (f"n{r.randrange(1, 151)}", "house")]), {"type": "associatedStreet", "name": r.choice(("High Street", "Low Street"))}) for i in range(8)]
    nodes += [node(200 + i, 400 + i * 9, 400) for i in range(4)]
    ways += [bare(way(90 + i, [200 + i, 201 + i]), r.choice(ROAD_TAGS)) for i in range(3)]
    return nodes + ways + relations + [rel(99, [(f"w{r.choice((*range(1, 71), 90, 91, 92))}", "") for _ in range(6)], type="multipolygon", leisure="park", name="Far Park")]


def test_maps_by_lot(tmp_path, monkeypatch):
    r, seen = random.Random(5), Counter()
    for _ in range(120):
        elements, side = by_lot(r), r.choice((100, 60, 30))
        monkeypatch.setattr(light, "PORTION", r.choice((40, 1 << 20)))                               # a country has more than one portion of everything
        monkeypatch.setattr(light, "RELATIONS_AT_A_TIME", r.choice((1, 3, 10_000)))
        table = both(tmp_path, elements, box=(*lonlat(-1, -1), *lonlat(side, side)), tertiary=r.choice(("all", "numbered")), pedestrian=r.random() < 0.8)
        if table is None:
            seen["fault"] += 1
            continue
        for what, there in dict(barriers=table.barriers, cuts=table.cuts, rules=table.rules, filed=len(table.filed) > 2, pois=len(table.pois), strays=table.strays, connectors=(table.pieces["marks"] & 1).any(),
                                restricted=(table.pieces["marks"] & 2).any(), slips=(table.pieces["marks"] >> 3).any(), twice=table.about_pois.twice).items():
            seen[what] += bool(there)
    assert min(seen[what] for what in ("barriers", "cuts", "rules", "filed", "pois", "connectors", "restricted", "slips", "twice", "strays")) > 5 and seen["fault"] < 50, seen


# ------------------------------------------------------------------ parts
def test_squares_with_roads(monkeypatch):
    monkeypatch.setattr(light, "PORTION", 20)
    r = random.Random(3)
    lines = [[(r.randrange(-500_000, 500_000), r.randrange(-500_000, 500_000)) for _ in range(3)] for _ in range(30)]
    points = [p for line in lines for p in line]
    x, y = (numpy.array([p[k] for p in points], "i4") for k in (0, 1))
    ways = light.Ways(numpy.arange(30), numpy.full(30, 3, "i4"), numpy.zeros(30, "u1"), numpy.zeros(30, "i4"), [()], numpy.arange(90), x, y)
    found = {tuple(s) for s in squares_with_roads(ways).tolist()}
    wanted = {(i, j) for line in lines for (x0, y0), (x1, y1) in zip(line, line[1:]) for i in range(min(x0, x1) // SQUARE, max(x0, x1) // SQUARE + 1)
              for j in range(min(y0, y1) // SQUARE, max(y0, y1) // SQUARE + 1)}
    assert found == wanted and SQUARE < UNITS


def test_ways_in_any_order_are_split_as_by_split_ways():
    r = random.Random(4)
    for _ in range(40):
        nodes = {i: (i / 1000, i % 7 / 1000) for i in range(1, 30)}
        lines = {i: [r.randrange(1, 30) for _ in range(r.randrange(1, 8))] for i in r.sample(range(100), 12)}
        refs = [n for line in lines.values() for n in line]
        ways = light.Ways(numpy.array(list(lines)), numpy.array([len(line) for line in lines.values()], "i4"), numpy.full(12, light.WHOLE, "u1"), numpy.zeros(12, "i4"), [("road", None, None, 0, 0, False, False)],
                          numpy.array(refs), *(numpy.array([round(nodes[n][k] * UNITS) for n in refs], "i4") for k in (0, 1)))
        chosen, also = {i for i in lines if r.random() < 0.7}, set(r.sample(range(1, 40), 3))
        plain = split_ways([{"id": i, "nodes": line, "tags": {"highway": "road"}} for i, line in lines.items() if i in chosen], nodes, also)
        pieces = ways.pieces(numpy.isin(ways.ids, list(chosen)), also)
        assert [(ways.id[row], start, end) for row, start, end in zip(pieces.row, pieces.start, pieces.end)] == [road.key for road in plain]
        assert [pieces.points(i) for i in range(len(pieces))] == [list(road.points) for road in plain]


def test_squares_answer_the_same_for_wide_things(monkeypatch):
    """Those of `pois` with and without a list for wide things, and those in arrays."""
    r = random.Random(6)
    boxes = [(x, y, x + w, y + h) for _ in range(300) for x, y in [(r.uniform(-4000, 4000), r.uniform(-4000, 4000))] for w, h in [r.choice(((0, 0), (90, 250), (5000, 30), (3000, 4000)))]]
    wide, plain = pois._Squares(), pois._Squares()
    for k, box in enumerate(boxes):
        wide.add_box(k, box)
    monkeypatch.setattr(pois._Squares, "WIDE", 10 ** 9)
    for k, box in enumerate(boxes):
        plain.add_box(k, box)
    parts = [(numpy.arange(k, min(k + 70, 300)), *numpy.array(boxes[k:k + 70]).T) for k in range(0, 300, 70)]
    arrays = light._SquaresOfArrays(iter(parts))
    assert wide.wide and len(wide.at) < len(plain.at) and not plain.wide
    for _ in range(400):
        p, reach = (r.uniform(-5000, 8000), r.uniform(-5000, 8000)), r.choice((1, 60, 900))
        assert wide.near(p, reach) == plain.near(p, reach) == arrays.near(p, reach)
