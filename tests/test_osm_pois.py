"""Points of interest from OpenStreetMap, on made-up streets and objects (no disc, no OSM data). One step of x or y is 1 m."""
import math
import random
import re
from dataclasses import replace
from pathlib import Path

import pytest

from carin.osm.extract import read_extract
from carin.osm.graph import Filed, Plane, Road
from carin.osm.numbers import nearest_on
from carin.osm.pois import (REACH, SPEED_CAMERAS, TABLE, TagRule, TownCentres, _Place, _Streets, house_number, phone_number, poi_categories, poi_text,
                            postcode_sector, read_poi_table, town_centres)
from carin.osm.places import PlacePoint
from carin.parser.iso import to_carin, to_wgs84
from carin.serializer.poi import TOWN_CENTRE, Poi

pytest.importorskip("tomllib")

QUERY = Path(__file__).parents[1] / "tools" / "build_osm_disc.overpassql"
LAT = 51.4
PLANE = Plane(LAT)
CD_CODES = {*range(11, 17), *range(20, 27), *range(29, 34), *range(35, 60), 61}        # of the list in 0x07 of CD 21462


def lonlat(x, y):
    return x / PLANE.kx, LAT + y / PLANE.ky


def tagged(tags):
    """`addr__street="A"` stands for the tag addr:street."""
    return {k.replace("__", ":"): v for k, v in tags.items()}


def node(i, x, y, **tags):
    lon, lat = lonlat(x, y)
    return {"type": "node", "id": i, "lon": lon, "lat": lat, "tags": tagged(tags)}


def way(i, ids, **tags):
    return {"type": "way", "id": i, "nodes": ids, "tags": tagged(tags)}


def ground(i, corners, **tags):
    """A closed way with new nodes, numbered from 100 * i."""
    ids = [100 * i + k for k in range(len(corners))]
    return [node(n, *p) for n, p in zip(ids, corners)] + [way(i, [*ids, ids[0]], **tags)]


def box(x, y, width, height):
    return [(x, y), (x + width, y), (x + width, y + height), (x, y + height)]


# South Street and North Street run east, 300 m apart; a drive leaves South Street at x = 100
STREETS = [node(1, 0, 0), node(2, 400, 0), node(3, 0, 300), node(4, 400, 300), node(5, 100, 0), node(6, 100, 120), node(7, 100, 200),
           way(10, [1, 5, 2], highway="residential", name="South Street"), way(11, [3, 4], highway="residential", name="North Street"),
           way(12, [5, 6, 7], highway="service", service="driveway")]


@pytest.fixture(scope="module")
def table():
    return read_poi_table()


def read(table, *more, streets=STREETS):
    """The POIs by (OSM object, category), with the name of the street each lies at and its side."""
    data = read_extract([*streets, *more], table)
    roads = {r.key: r for r in data.graph.roads}
    found = {}
    for p in data.pois.pois:
        line = [PLANE(q) for q in roads[p.road].points]
        away, _, left = nearest_on(PLANE(to_wgs84(p.x, p.y)), line)
        found[p.source, p.category] = p, roads[p.road].name, "left" if left else "right"
        assert away == pytest.approx(2, abs=.1) or p.category == TOWN_CENTRE
    return found, data.pois


# ------------------------------------------------------------------ the table
def test_the_table_has_the_categories_of_the_cds_and_no_cameras(table):
    assert set(table.names) == CD_CODES | {SPEED_CAMERAS} and table.centres.code == TOWN_CENTRE
    assert [c.code for c in table.categories if not c.on] == [SPEED_CAMERAS]
    table.refuse_unknown(CD_CODES)
    with pytest.raises(ValueError, match="no category 61 .BUSINESS ADDRESSES"):
        table.refuse_unknown(CD_CODES - {61})


FITS = [({"amenity": "fuel"}, 12), ({"amenity": "car_rental"}, 13), ({"amenity": "parking", "fee": "yes"}, 14),
        ({"amenity": "parking"}, 14), ({"amenity": "parking", "park_ride": "bus"}, 15), ({"highway": "services"}, 16),
        ({"tourism": "zoo"}, 20), ({"tourism": "hotel"}, 21), ({"amenity": "cafe"}, 22), ({"amenity": "bank"}, 23),
        ({"amenity": "community_centre"}, 24), ({"amenity": "library"}, 25), ({"amenity": "courthouse"}, 26), ({"highway": "speed_camera"}, 28),
        ({"office": "diplomatic"}, 29), ({"amenity": "atm"}, 30), ({"tourism": "information", "information": "office"}, 31),
        ({"tourism": "museum"}, 32), ({"building": "theatre"}, 33), ({"club": "sport"}, 35), ({"amenity": "place_of_worship"}, 36),
        ({"historic": "castle"}, 37), ({"historic": "memorial", "wikidata": "Q1"}, 37), ({"landuse": "cemetery"}, 37),
        ({"leisure": "water_park"}, 38), ({"leisure": "park"}, 39), ({"amenity": "events_venue"}, 40), ({"healthcare": "hospital"}, 41),
        ({"amenity": "police"}, 42), ({"amenity": "townhall"}, 43), ({"amenity": "post_office"}, 44), ({"healthcare": "dentist"}, 45),
        ({"shop": "chemist"}, 46), ({"shop": "supermarket"}, 47), ({"amenity": "cinema"}, 49), ({"leisure": "golf_course"}, 50),
        ({"railway": "halt"}, 51), ({"aeroway": "terminal"}, 52), ({"amenity": "ferry_terminal"}, 53), ({"amenity": "bus_station"}, 54),
        ({"leisure": "marina"}, 55), ({"amenity": "school"}, 56), ({"amenity": "pub"}, 57), ({"barrier": "border_control"}, 58),
        ({"shop": "motorcycle"}, 59), ({"shop": "motorcycle_repair"}, 59), ({"shop": "car"}, 11), ({"shop": "car_repair"}, 11),
        ({"craft": "car_repair"}, 11), ({"landuse": "industrial"}, 61)]


def test_every_category_has_its_tags(table):
    assert [list(poi_categories({**tags, "name": "Thing"}, table)) for tags, _ in FITS] == [[code] for _, code in FITS]
    assert {code for _, code in FITS} == set(table.names) - {TOWN_CENTRE}


@pytest.mark.parametrize("tags, codes", [
    ({"amenity": "cafe"}, []), ({"amenity": "cafe", "operator": "Someone"}, []), ({"amenity": "cafe", "brand": "Beans"}, [22]),
    ({"amenity": "fuel"}, [12]), ({"amenity": "fuel", "disused": "yes"}, []), ({"shop": "vacant", "atm": "yes", "name": "Old"}, []),
    ({"amenity": "bank", "atm": "yes", "name": "Money"}, [23, 30]),
    ({"amenity": "parking"}, []), ({"amenity": "parking", "access": "yes"}, [14]), ({"amenity": "parking", "name": "P", "access": "private"}, []),
    ({"amenity": "parking", "name": "P", "parking": "street_side"}, []), ({"amenity": "parking", "name": "P", "park_ride": "no"}, [14]),
    ({"historic": "memorial", "name": "Cross"}, []), ({"tourism": "information", "information": "board", "name": "Map"}, []),
    ({"natural": "wood", "name": "Wood"}, [39]), ({"natural": "wood", "name": "Wood", "access": "private"}, [])])
def test_names_and_further_tags_decide(table, tags, codes):
    assert list(poi_categories(tags, table)) == codes


def changed(tmp_path, old, new, count=1):
    text = TABLE.read_text(encoding="utf-8")
    assert old in text
    path = tmp_path / "mine.toml"
    path.write_text(text.replace(old, new, count), encoding="utf-8")
    return path


@pytest.mark.parametrize("old, new, message", [
    ("branded = true", "brandet = true", "category 11: unknown key 'brandet'"),
    ("least = 5 ", "leest = 5 ", "town_centres: unknown key 'leest'"),
    ('dialling_code = "44"', 'dial = "44"', "unknown key 'dial'"),
    ('values = ["fuel"], named', 'values = "fuel", named', "category 12, tags, values must be a list of texts"),
    ('makes = ["BMW"', 'makes = [1', "category 11, makes must be a list of texts"),
    ('values = ["fuel"], named', 'value = ["fuel"], named', "unknown key 'value'"),
    ("fee = [", "fee = [1, ", "with fee must be a list of texts"),
    ("code = 12", 'code = "12"', "code must be a whole number"), ("code = 12", "code = 13", "category 13 is there twice"),
    ("code = 12\n", "", "category without a code: code is missing"), ('default_name = "petrol station"\n', "", "category 12: .*needs a default_name"),
    ("on = true", "on = 1", "on must be true or false"), ("[town_centres]", "[town_centres", "mine.toml: ")])
def test_a_table_with_a_mistake_is_refused(tmp_path, old, new, message):
    with pytest.raises(ValueError, match=message):
        read_poi_table(changed(tmp_path, old, new))


def test_cameras_can_be_switched_on(table, tmp_path):
    camera = node(30, 200, 5, highway="speed_camera")
    found, more = read(table, camera)
    assert not found and more.left_out == ((28, "n30", "switched off in the table"),)
    mine = read_poi_table(changed(tmp_path, "on = false", "on = true"))
    mine.refuse_unknown(CD_CODES)
    found, _ = read(mine, camera, node(31, 210, 5, highway="speed_camera"))
    assert [p.name for p, _, _ in found.values()] == ["speed camera south street"] * 2          # each one is a thing of its own


def test_the_query_asks_for_every_tag_of_the_table(table):
    query = [line.strip() for line in QUERY.read_text(encoding="utf-8").splitlines()]
    asked = [(kind, key, value) for line in query for kind, key, value in re.findall(r"^(nwr|way|rel\[type=multipolygon\])\[(\w+)([^\]]*)\]", line)]

    def there(kind, key, value):
        return any(k == kind and has == key and (not values or value in re.findall(r"\w+", values)) for k, has, values in asked)

    rules = {(rule.key, value) for c in table.categories for rule in c.tags for value in rule.values}
    assert len(rules) > 100 and [r for r in sorted(rules) if not (there("nwr", *r) or there("way", *r) and there("rel[type=multipolygon]", *r))] == []


# ------------------------------------------------------------------ texts
def test_names_have_the_letters_and_the_length_of_the_disc():
    assert poi_text("Burger\u2122 \u00ae\u2120 Bar") == "burger bar" and poi_text("\u02bbOhana Hawai\u02bbi") == "'ohana hawai'i"
    assert poi_text("Fish & Chips \u2019N\u2019 More") == "fish chips 'n' more" and poi_text("St. John`s (Main) A/E") == "st. john's main a e"
    assert poi_text("Caf\u00e9 \u0141\u00f3d\u017a \u2013 24h") == "caf\u00e9 l\u00f3dz 24h" and poi_text("\u6771\u4eac") == poi_text("...") == ""
    long = poi_text("The Very Long Name of a House that Goes on and on")
    assert long == "the very long name of a house that goes" and len(poi_text("x" * 60)) == 40


def test_house_numbers():
    given = {"12A": "12a", "39-41": "39", "17,19": "17", "7 B": "7b", "1 Street House": "1", "Unit 5": "unit 5", "Norman Park House": "", "": ""}
    assert {text: house_number(text) for text in given} == given


@pytest.mark.parametrize("written, stored", [
    ("+44 (0)20 7946 0000", "+442079460000"), ("020 7946 0000; 1", "+442079460000"), ("0044 20 7946 0000", "+442079460000"),
    ("7946 0000", ""), ("0123", ""), ("", "")])
def test_phone_numbers(written, stored):
    assert phone_number({"contact:phone": written}, "44") == stored
    assert phone_number({"phone": "020 7946 0000"}, "") == ""


def test_postcodes():
    assert [postcode_sector({"addr:postcode": code}) for code in ("ZZ7 5AB", "zz17 5ab", "ZZ7", "75001")] == ["zz7 5", "zz17 5", "", ""]


# ------------------------------------------------------------------ the street
def test_the_address_counts_more_than_the_nearest_street(table):
    found, _ = read(table, node(30, 300, 180, amenity="restaurant", name="Long Table", addr__street="South Street", addr__housenumber="12A",
                                addr__postcode="ZZ7 5AB", phone="020 7946 0000"),
                    node(31, 300, 180, amenity="restaurant", name="Short Table"),
                    node(32, 300, 180, amenity="restaurant", name="Round Table", addr__street="Vanished Parade"),
                    node(33, 300, 250, amenity="restaurant", name="Far Table", addr__street="South Street", addr__housenumber="14"))       # 200 m of detour
    poi, street, side = found["n30", 22]
    assert (street, side, poi.house, poi.postcode, poi.phone) == ("South Street", "left", "12a", "zz7 5", "+442079460000")
    assert to_wgs84(poi.x, poi.y) == pytest.approx(lonlat(300, 2), abs=1e-6)                # 2 m beside the street, not on the building
    assert found["n33", 22][0].house == ""                                                  # it is a number of South Street
    assert found["n31", 22][1:] == found["n32", 22][1:] == found["n33", 22][1:] == ("North Street", "right")


def test_sides_and_both_ends_of_a_street(table):
    found, _ = read(table, node(30, 200, -10, amenity="pub", name="Below"), node(31, 200, 10, amenity="pub", name="Above"),
                    node(32, 430, 3, amenity="pub", name="Behind the End"))
    assert [found[f"n{i}", 57][1:] for i in (30, 31, 32)] == [("South Street", "right"), ("South Street", "left"), ("South Street", "left")]


def test_what_stands_on_a_drive_belongs_to_the_street_where_that_comes_out(table):
    found, _ = read(table, node(30, 95, 190, amenity="cafe", name="On the Drive"), node(31, 200, 190, amenity="cafe", name="Beside It"))
    assert found["n30", 22][1:] == ("South Street", "left") and found["n31", 22][1] == "North Street"


def test_a_drive_is_followed_only_so_far(table):
    """A cafe at the end of a drive from South Street, about as near to North Street."""
    def street(y, *corners):
        ids = range(20, 20 + len(corners))
        drive = [node(i, *p) for i, p in zip(ids, corners)] + [way(10, [1, 5, 20, 2], highway="residential", name="South Street")]
        drive += [way(50 + i, [i, i + 1], highway="service", service="driveway") for i in ids[:-1]]
        return read(table, node(40, 250, y, amenity="cafe", name="Beans"), streets=[e for e in STREETS if e["id"] != 10] + drive)[0]["n40", 22][1]

    assert street(170, (250, 0), (250, 170)) == "South Street"
    assert street(170, (250, 0), (250, -100), (500, -100), (500, 170), (250, 170)) == "North Street"        # 870 m to drive
    assert street(250, (250, 0), (250, 250)) == "North Street"                                              # 200 m farther away than that


def test_a_private_or_trunk_road_only_when_no_other_is_near(table):
    more = [node(40, 0, 60), node(41, 400, 60), node(42, 0, 700), node(43, 400, 700), node(44, 200, 760), node(45, 400, 760),
            way(40, [40, 41], highway="residential", name="Private Row", access="private"), way(41, [42, 43], highway="trunk", name="Bypass"),
            way(42, [44, 45], highway="residential", name="Quiet Road")]
    found, _ = read(table, *more, node(30, 300, 50, amenity="pub", name="A"), node(31, 300, 720, railway="station", name="B"),
                    node(32, 0, 690, amenity="pub", name="C"), node(33, 300, 720, amenity="pub", name="D", addr__street="Bypass"))
    assert [found[k][1] for k in (("n30", 57), ("n31", 51), ("n32", 57), ("n33", 57))] == ["South Street", "Quiet Road", "Bypass", "Bypass"]


def test_large_grounds_lie_at_their_way_in(table):
    # nearer to North Street, but the drive from South Street ends on the outline
    outline = [(20, 120), (100, 120), (180, 120), (180, 290), (20, 290)]
    grounds = ground(50, outline, amenity="hospital", name="Mercy")
    grounds[-1]["nodes"][1] = 6
    assert read(table, *grounds)[0]["w50", 41][1:] == ("South Street", "left")
    # the drive ends inside, without a node of the outline
    assert read(table, *ground(50, box(20, 150, 160, 140), amenity="hospital", name="Mercy"))[0]["w50", 41][1] == "South Street"
    # no way in: the street nearest to the outline
    assert read(table, *ground(50, box(200, 100, 150, 190), amenity="hospital", name="Mercy"))[0]["w50", 41][1:] == ("North Street", "right")
    # and nothing when that is too far away
    for y, there in ((-300, True), (-400, False)):
        assert bool(read(table, *ground(50, box(200, y, 150, 190), amenity="hospital", name="Mercy"))[0]) == there


def test_the_way_in_from_a_street_without_a_name_is_the_second_choice(table):
    lane = [node(20, 0, -100), node(21, 400, -100), way(20, [20, 21], highway="residential")]
    drives = [node(22, 100, -92), node(23, 100, -100), node(24, 300, -20), way(20, [20, 23, 21], highway="residential"),
              node(25, 300, 0), way(10, [1, 5, 25, 2], highway="residential", name="South Street"),
              way(21, [23, 22], highway="service", service="driveway"), way(22, [25, 24], highway="service", service="driveway")]
    grounds = ground(50, [(100, -92), (300, -92), (300, -20), (100, -20)], amenity="hospital", name="Mercy")
    grounds[-1]["nodes"][0], grounds[-1]["nodes"][-1], grounds[-1]["nodes"][2] = 22, 22, 24              # 8 m to the lane, 20 m to South Street
    streets = [e for e in STREETS if e["id"] != 10] + lane[:2] + drives
    assert read(table, *grounds, streets=streets)[0]["w50", 41][1] == "South Street"


def test_the_main_entrance_and_the_address_of_large_grounds(table):
    gate = [node(20, 100, 290), node(21, 350, 300), way(22, [20, 21], highway="service"), way(11, [3, 21, 4], highway="residential", name="North Street")]
    streets = [e for e in STREETS if e["id"] != 11] + gate
    grounds = ground(50, [(20, 120), (100, 120), (180, 120), (180, 290), (100, 290), (20, 290)], amenity="school", name="Hill School")
    grounds[-1]["nodes"][1], grounds[-1]["nodes"][4] = 6, 20

    def street(main=None, entrance="main", **tags):
        elements = [dict(e, tags={"entrance": entrance}) if e["id"] == main else e for e in streets]
        school = [*grounds[:-1], dict(grounds[-1], tags={**grounds[-1]["tags"], **tagged(tags)})]
        return read(table, *school, streets=elements)[0]["w50", 56][1]

    assert street() == "South Street" and street(main=20) == "North Street" and street(main=20, entrance="yes") == "South Street"
    assert street(addr__street="North Street") == "North Street"
    # its drive leads to South Street, but the address is a street along the outline
    lane = [node(25, 190, 100), node(26, 190, 290), way(25, [25, 26], highway="residential", name="School Lane")]
    streets += lane
    assert street(addr__street="School Lane") == "School Lane" and street(main=6, addr__street="School Lane") == "South Street"


def test_motorway_services_lie_at_the_motorway_and_nothing_else_does(table):
    motorway = [node(40, 0, 100), node(41, 400, 100), way(40, [40, 41], highway="motorway", ref="M1")]
    found, _ = read(table, *motorway, node(30, 300, 90, highway="services", name="Halfway"), node(31, 300, 90, amenity="cafe", name="Halfway"))
    assert found["n30", 16][1] is None and found["n31", 22][1] == "South Street"


def test_a_way_in_pieces_keeps_its_drives(table):
    """A street that is cut at every junction, one of them a loop: the drive comes out on the right piece."""
    ring = [node(20, 500, 0), node(21, 600, 0), node(22, 600, 100), node(23, 500, 100), node(24, 700, 100),
            way(20, [2, 20, 21, 22, 23, 20], highway="residential", name="Loop"), way(21, [22, 24], highway="service")]
    data = read_extract(STREETS + ring, table)
    streets = _Streets(data.graph.roads, {w["id"]: w["nodes"] for w in STREETS + ring if w["type"] == "way"},
                       {e["id"]: (e["lon"], e["lat"]) for e in STREETS + ring if e["type"] == "node"}, PLANE)
    metres, i = streets.out[24]
    assert metres == pytest.approx(100, abs=.1) and streets.roads[i].name == "Loop"
    assert math.dist(PLANE(lonlat(600, 100)), min(streets.lines[i], key=lambda p: math.dist(p, PLANE(lonlat(600, 100))))) < .01
    assert streets.beside(_Place(i, 0, True, 0)) != streets.beside(_Place(i, 0, False, 0))


# ------------------------------------------------------------------ names, brands, twice
def test_default_names_and_brands(table):
    found, more = read(table, *ground(50, box(300, 5, 20, 20), amenity="parking", access="yes"), node(30, 350, 290, amenity="fuel", brand="Oil Co; Other"),
                       node(31, 200, 5, amenity="atm", operator="Bank of Sand"), node(32, 250, 5, amenity="pub", name="\u6771\u4eac"),
                       node(33, 9000, 9000, amenity="pub", name="Far"), node(34, 20, 5, amenity="pub", name="Anchor", brand="Beer"))
    assert {k: (p.name, p.brand) for k, (p, _, _) in found.items()} == {
        ("w50", 14): ("car park south street", ""), ("n30", 12): ("oil co other", "oil co"), ("n31", 30): ("bank of sand", ""),
        ("n34", 57): ("anchor", "")}
    assert set(more.left_out) == {(57, "n32", "no letter of its name can be stored"), (57, "n33", "no street within 300 m")}
    assert more.notes == {"without a name, called after the street": 1}


def test_dealers_and_garages_of_all_makes_under_their_brand(table):
    found, more = read(table, node(30, 10, 5, shop="car", name="Smith", brand="Mini;BMW"), node(31, 50, 5, shop="car", name="BMW Jones"),
                       node(32, 90, 5, shop="car", name="Miller", brand="Lada;Moskvitch"), node(33, 130, 5, shop="car", name="BMW Used", brand="Lada"),
                       node(34, 170, 5, shop="motorcycle", name="Wheels", brand="BMW"), node(35, 210, 5, shop="car_repair", name="Old Forge Garage"),
                       node(36, 250, 5, shop="car_repair", name="Land Rover & Mercedes-Benz Repairs"), node(37, 290, 5, shop="car", name="Kiana Cars"),
                       node(38, 330, 5, shop="motorcycle_repair", name="Triumph Bikes"), node(39, 370, 5, shop="car", name="\u0160koda Centre"))
    assert {k: p.brand for k, (p, _, _) in found.items()} == {
        ("n30", 11): "bmw", ("n31", 11): "bmw", ("n32", 11): "lada", ("n33", 11): "lada", ("n34", 59): "bmw", ("n35", 11): "",
        ("n36", 11): "land rover", ("n37", 11): "", ("n38", 59): "triumph", ("n39", 11): "skoda"}
    assert not more.left_out


def test_a_make_in_a_name(table):
    garages = next(c for c in table.categories if c.code == 11)
    brand = lambda **tags: garages.brand(tags)
    assert brand(name="Citroen Sidcup") == brand(name="CITRO\u00cbN Sidcup") == brand(brand="Citroen") == "Citro\u00ebn"
    assert brand(name="Ford Road Garage") == "" == brand(name="Ford Hill Garage") and brand(name="Ford Road Ford") == brand(name="Ford Sidcup") == "Ford"
    assert brand(name="Ford", brand="Lada") == "Lada" and brand(name="Old Ford Motors") == "Ford"           # a place: it can not be told


def test_only_dealers_of_one_brand(tmp_path):
    text = TABLE.read_text(encoding="utf-8")
    path = tmp_path / "mine.toml"
    path.write_text(re.sub(r'(?s)branded = true\nmakes = \["BMW".*?\]\n', 'only_brand = "BMW"\n', text), encoding="utf-8")
    table = read_poi_table(path)
    assert [c.code for c in table.categories if c.only_brand] == [11, 59]
    found, more = read(table, node(30, 10, 5, shop="car", name="Smith", brand="BMW;Mini"), node(31, 50, 5, shop="car", name="BMW Jones"),
                       node(32, 90, 5, shop="car", name="Miller", brand="Lada"), node(33, 130, 5, shop="car", name="BMW Used", brand="Lada"),
                       node(34, 170, 5, shop="motorcycle", name="Wheels", brand="BMW"))
    assert {k: p.brand for k, (p, _, _) in found.items()} == {("n30", 11): "bmw", ("n31", 11): "bmw", ("n34", 59): "bmw"}
    assert more.left_out == ((11, "n32", "not of the brand bmw"), (11, "n33", "not of the brand bmw"))


def test_what_is_mapped_twice_is_there_once(table):
    grounds = ground(50, box(200, 10, 100, 100), amenity="hospital", name="St Test Hospital")
    found, more = read(table, *grounds, node(30, 250, 50, amenity="hospital", name="St. Test", phone="020 7946 0000"),
                       node(31, 250, 50, amenity="hospital", name="Other House"),
                       *ground(51, box(320, 10, 30, 30), amenity="fuel"), node(32, 330, 20, amenity="fuel", brand="Oil Co"),
                       node(33, 20, 5, amenity="cafe", name="Beans"), node(34, 150, 5, amenity="cafe", name="Beans"))
    assert set(found) == {("w50", 41), ("n31", 41), ("w51", 12), ("n33", 22), ("n34", 22)} and not more.notes
    assert more.twice == ((12, "n32", "w51"), (41, "n30", "w50"))
    assert found["w50", 41][0].phone == "+442079460000" and found["w51", 12][0].name == "oil co"


def test_neighbours_with_similar_names_are_two_things(table):
    found, more = read(table, node(30, 10, 5, shop="chemist", name="Boots", brand="Boots"), node(31, 60, 5, healthcare="pharmacy", name="Boots Opticians"),
                       node(32, 200, 5, amenity="cafe", name="Beans", brand="Beans"), node(33, 210, 5, amenity="cafe", name="Beans", brand="Other"),
                       node(34, 220, 5, amenity="cafe", name="Beans"),
                       *ground(50, box(250, 5, 40, 40), shop="supermarket", name="Big Shop", brand="Big"),
                       node(35, 260, 10, shop="convenience", name="Big Shop Corner", brand="Corner"), node(36, 270, 10, shop="convenience", name="Big Shop Till"))
    assert set(found) == {("n30", 46), ("n31", 46), ("n32", 22), ("n33", 22), ("w50", 47), ("n35", 47)}
    assert more.twice == ((22, "n34", "n32"), (47, "n36", "w50"))


def test_a_dealer_is_not_lost_to_a_neighbour_of_another_make(table):
    found, more = read(table, *ground(50, box(10, 5, 30, 30), shop="car", name="Smith Motors", brand="Lada"), node(30, 20, 10, shop="car", name="Smith Motors"),
                       node(31, 25, 10, shop="car", name="Smith Motors BMW", brand="BMW"))
    assert {k: p.brand for k, (p, _, _) in found.items()} == {("w50", 11): "lada", ("n31", 11): "bmw"}
    assert [(osm, larger) for _, osm, larger in more.twice] == [("n30", "w50")]


def test_the_larger_object_keeps_its_tags_and_an_address_stays_whole(table):
    def inn(own, more):
        found, _ = read(table, *ground(50, box(200, 170, 20, 20), amenity="restaurant", name="Merged Inn", **own),
                        node(30, 210, 180, amenity="restaurant", name="Merged Inn", **more))
        (poi, street, _), = found.values()
        return street, poi.house, poi.phone[-1:]

    south, north = {"addr__street": "South Street", "addr__housenumber": "77"}, {"addr__street": "North Street"}
    assert inn({"phone": "+442079460001"}, {"phone": "+442079460002"}) == ("North Street", "", "1")
    assert inn({}, {}) == ("North Street", "", "") and inn({}, south) == ("South Street", "77", "")
    assert inn({"phone": "+442079460001", "addr__housenumber": "5"}, {**south, "phone": "+442079460002"}) == ("South Street", "77", "1")
    assert inn(north, south) == ("North Street", "", "") and inn(north, {**south, **north}) == ("North Street", "77", "")


def test_national_importance(table):
    found, _ = read(table, node(30, 10, 5, tourism="museum", name="A", wikidata="Q1"), node(31, 20, 5, tourism="museum", name="B"),
                    node(32, 30, 5, aeroway="aerodrome", name="C"), node(33, 40, 5, leisure="stadium", name="D", wikipedia="en:D"),
                    node(34, 50, 5, leisure="sports_centre", name="E", wikidata="Q2"), node(35, 60, 5, historic="memorial", name="F", wikidata="Q3"))
    assert {k[0] for k, (p, _, _) in found.items() if p.national} == {"n30", "n32", "n33"} and len(found) == 6


def test_a_school_in_several_places_lies_at_the_largest_of_them(table):
    """Not in the middle between them, which is at North Street."""
    sites = [*ground(50, box(20, 10, 30, 30)), *ground(51, box(300, 570, 20, 20))]
    school = {"type": "relation", "id": 60, "members": [{"type": "way", "ref": i, "role": "outer"} for i in (50, 51)],
              "tags": {"type": "multipolygon", "amenity": "school", "name": "Two Sites"}}
    found = read(table, *sites, school)[0]
    (poi, street, _), = found.values()
    assert street == "South Street" and PLANE(to_wgs84(poi.x, poi.y))[0] == pytest.approx(35, abs=2)


def test_a_wood_must_be_large_and_a_relation_a_ground(table):
    big, small = box(20, 20, 300, 200), box(20, 20, 30, 30)
    assert ("w50", 39) in read(table, *ground(50, big, natural="wood", name="Wood"))[0]
    assert not read(table, *ground(50, small, natural="wood", name="Wood"), node(30, 5, 5, natural="wood", name="Tree"))[0]
    outline = ground(50, big)
    relation = {"type": "relation", "id": 60, "members": [{"type": "way", "ref": 50, "role": "outer"}],
                "tags": {"type": "multipolygon", "leisure": "park", "name": "Green"}}
    assert set(read(table, *outline, relation)[0]) == {("r60", 39)}
    hole = ground(51, box(150, 100, 60, 60))                                                           # is no part of the size: 48,400 m2
    wood = {**relation, "members": [*relation["members"], {"type": "way", "ref": 51, "role": "inner"}],
            "tags": {"type": "multipolygon", "natural": "wood", "name": "Green"}}
    assert not read(table, *ground(50, box(20, 20, 220, 220)), *hole, wood)[0]
    assert not read(table, *outline, dict(relation, tags={**relation["tags"], "type": "route"}))[0]


# ------------------------------------------------------------------ town centres
def road(i, x, y, name, highway, town, district=""):
    return Road(i, 2 * i, 2 * i + 1, (lonlat(x - 100, y), lonlat(x + 100, y)), highway, name, filed=Filed(town, district, ""))


def shop(x, y, category=47):
    return Poi(category, "shop", *to_carin(*lonlat(x, y)), (1, 2, 3))


def test_town_centres():
    rule = TownCentres(48, "CITY CENTRE", True, ("town", "suburb"), frozenset((22, 47)), 3, 400, 1200)
    roads = [road(1, 0, 0, "Back Lane", "residential", "Alpha"), road(2, 0, 200, "High Street", "primary", "Alpha"),
             road(3, 1000, 0, "Mill Road", "primary", "Alpha", "Beta"), road(4, 3000, 0, "Hill Road", "residential", "Alpha", "Gamma"),
             road(5, 6000, 0, "Far Road", "primary", "Delta"), road(6, 9000, 0, "Lost Road", "primary", "Epsilon")]       # too far away
    places = [PlacePoint("n1", "suburb", "Beta", lonlat(1000, 10)), PlacePoint("n2", "town", "Alpha", lonlat(0, 10)),
              PlacePoint("n3", "suburb", "Gamma", lonlat(3000, 10)), PlacePoint("n4", "town", "Delta", lonlat(6000, 10)),
              PlacePoint("n5", "town", "Nowhere", lonlat(0, 0)), PlacePoint("n6", "hamlet", "Alpha", lonlat(0, 0)),
              PlacePoint("n7", "town", "Epsilon", lonlat(10700, 0))]
    shops = [shop(x + k, 5) for x in (0, 1000, 3000, 9050) for k in (0, 50, 100)] + [shop(6000, 5), shop(6000, 9, 25), shop(6000, 9, 25)]
    rings, left_out = town_centres(places, roads, shops, rule, PLANE)
    assert [(p.source, p.name, p.road[0], p.category) for p in rings] == [("n2", "alpha", 2, 48), ("n3", "gamma", 4, 48)]
    assert to_wgs84(rings[0].x, rings[0].y) == pytest.approx(lonlat(0, 200), abs=1e-6)                 # on the main road, not the nearer lane
    assert [(osm, reason.split()[0]) for _, osm, reason in left_out] == [("n4", "fewer"), ("n1", "too")]


def test_the_ring_of_a_town_stands_on_a_pedestrian_street_only_where_there_is_no_other():
    rule = TownCentres(48, "CITY CENTRE", True, ("town",), frozenset((47,)), 1, 400, 1200)
    walk, lane = road(1, 0, 0, "High Street", "pedestrian", "Alpha"), road(2, 0, 200, None, "residential", "Alpha")
    place, shops = PlacePoint("n1", "town", "Alpha", lonlat(0, 10)), [shop(0, 100)]
    assert [town_centres([place], roads, shops, rule, PLANE)[0][0].road[0] for roads in ([walk, lane], [walk])] == [2, 1]


def test_a_town_gets_its_ring_from_the_extract(table):
    shops = [node(30 + i, 150 + 20 * i, 5, shop="supermarket", name=f"Shop {chr(65 + i)}") for i in range(5)]
    town = node(40, 200, 20, place="town", name="Testham")
    assert ("n40", 48) in read(table, town, *shops)[0] and ("n40", 48) not in read(table, town, *shops[1:])[0]


def test_the_nearest_street_is_that_of_a_look_at_all_of_them():
    """A private or nameless road counts as farther away than it is, so the first one that is found need not be the nearest."""
    r = random.Random(11)
    where, seen = (lambda: (r.randrange(-8, 9) * 50.0, r.randrange(-8, 9) * 50.0)), set()
    for _ in range(150):
        ends = [(where(), where()) for _ in range(12)]
        roads = [Road(i, 2 * i, 2 * i + 1, tuple(lonlat(*p) for p in line), r.choice(("residential", "residential", "trunk", "motorway")), r.choice((None, "High Street")),
                      restricted=r.random() < 0.3) for i, line in enumerate(ends) if line[0] != line[1]]
        streets = _Streets(roads, {}, {}, PLANE)
        for p in [PLANE(lonlat(*where())) for _ in range(15)]:
            for among in (None, set(range(0, 12, 2))):
                found, plain = streets.nearest(p, among), streets._nearest(p, among, REACH, False, 2 * REACH)
                assert found == (plain and plain[1])
                seen.add(found is None or roads[found.road].restricted)
    assert seen == {True, False}


def test_a_rule_for_any_value_of_a_key(table):
    """The table that comes with the tool has none, but an edited one can."""
    first, *others = table.categories
    mine = replace(table, categories=(replace(first, tags=(*first.tags, TagRule("craft"))), *others))
    tags = {"craft": "something new", "name": "A"}
    assert list(poi_categories(tags, mine)) == [first.code] and not poi_categories(tags, table) and not poi_categories({**tags, "craft": "no"}, mine)
