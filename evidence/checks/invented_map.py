"""Made-up maps for evidence/checks/osm_disc.py: the input of tools/build_osm_disc.py, without a line of OpenStreetMap in it.

    elements(FULL)                      the `elements` of an Overpass answer, for carin.osm.extract.read_extract
    elements(FULL, leave=("railway",))  the same without one of the things in LEAVE

The maps lie around CENTRE in the North Sea, where the donor has no street tile. All positions below are metres east and north of it.

FULL has one place for every rule. Quarry Highway runs east from the car; streets go north from it to Harbour Road, 1.2 km away,
and Mill Street, 400 m west of the car, joins the two roads as well. In each of these streets something is in the way close to
Quarry Highway, and a short dead end behind it is the destination. So the way there is short when the software does not know the
rule, and leads over Mill Street and Harbour Road, some 3 km longer, when it obeys it:

    east of the car   street                              in the way                                                     destination
    300 m             Otter Lane                          no turn into it, from either side                               Ferret Close
    700 m             Zebra Road                          a bollard                                                      Badger Row
    1100 m            Lemur Lane                          one-way, towards Quarry Highway                                Pigeon Row
    1350 m            Magpie Street, then Raven Street    no turn from Quarry Highway over Magpie Street into Raven Street Newt Close
    1900 m            Walrus Way, then Heron Way          Walrus Way is private                                          Cactus Close

A tile edge crosses Magpie Street, so the turn into Raven Street is forbidden across it.

Plover Road has houses with the numbers 1 to 150. There are two towns, Testham and Walrusby, with a High Street each, and a part of
Testham, Gullwick. The ground is a built-up area of 9 x 9 km, a park, a railway and a name on the map (Foxhole).

LINE is one main road of 36 km, 18 km to either side of the car, with a short street every kilometre. Badger Row is 10 km west of the car.

POINTS is FULL with points of interest (POIs) and a slow road. A POI stands 20 m beside its road, which says to which side it belongs.
Distances are along the road, from the car:

    petrol stations    Dunlin 350 m east, Avocet 650 m west, Curlew 1500 m east (Testham); Godwit in Gullwick; Bittern in Walrusby
    a town centre      six shops and the like around the car, so Testham gets its ring on the map there
    one town only      Walrus Hospital in Walrusby, the station Gullwick Halt in Gullwick, a part of Testham
    of the country     Kraken Cave, an attraction with a Wikidata tag; Sand Castle is one without it
    besides            Gannet Park, which FULL has too

Puffin Road, 1.2 km from Quarry Highway to the south, has a limit of 20 mph. Eider Close lies at its end, and at the end of Guillemot Road,
which begins 650 m farther east and makes the way 1.3 km longer.

CAMERAS is POINTS with two speed cameras on Quarry Highway, 300 m west and 300 m east of the car.

CLASSES is for what the class of a road does to the map. The test road, 18 km long, passes 150 m north of the car from west to east; a
roundabout of 80 m radius, the ring, lies to the south-east. Neither has a name or a number, so no label covers it. `classes` makes the map
with any class for either, or without them. The street of the car joins them, and a short street at either end keeps the size of the map
the same without the road.

DENSE is a main road of the same length in the middle of a grid of streets without names, one every 100 m, 1.5 km to either side.
Badger Row and Walrus Way are short streets at its north edge, 18 and 36 km from the west end.

EDGE has two roads that cross each other on a bridge, so they do not meet, and the bridge stands on the edge between two street tiles: both roads
are cut at the same point of it (EDGE_GRID, BRIDGE). A motorway runs east under the bridge, for 44 km and one way; a primary road leads over it
to Testham in the north. The car at the west end has one way to Badger Row in Testham: to the east end, north and back west, WAY_ROUND, 89 km.
Who turns off at the bridge, where no road joins the other, has SHORT_CUT, 45 km.
"""
from __future__ import annotations

import math
from typing import Dict, Iterator, List, NamedTuple, Optional, Sequence, Tuple

from carin.osm.streets import STEP as GRID_STEP, TileGrid
from carin.parser.iso import to_carin, to_wgs84

CENTRE = (54.0, 2.0)                             # lat, lon: open sea
Point = Tuple[float, float]


def lonlat(point: Point) -> Tuple[float, float]:
    return CENTRE[1] + point[0] / (111320 * math.cos(math.radians(CENTRE[0]))), CENTRE[0] + point[1] / 111200


class Invented(NamedTuple):
    ways: Tuple[Tuple[str, Tuple[Point, ...], dict], ...]            # key, points, tags; ways meet where they have the same point
    nodes: Tuple[Tuple[Point, dict], ...] = ()                       # tags of points
    bans: Tuple[Tuple[str, str, object, str], ...] = ()              # restriction, from, via (a point or a way), to


# ---------------------------------------------------------------- the map with everything
MAIN, HARBOUR = {"highway": "primary", "name": "Quarry Highway", "ref": "A999"}, {"highway": "tertiary", "name": "Harbour Road"}
CROSSINGS = (-2600, -2300, -800, -400, 200, 300, 700, 1100, 1350, 1900, 2600)        # Quarry Highway is a way from each to the next


def street(name: str, **tags) -> dict:
    return {"highway": "residential", "name": name, **tags}


def _main_road() -> Iterator[Tuple[str, Tuple[Point, ...], dict]]:
    for a, b in zip(CROSSINGS, CROSSINGS[1:]):
        yield f"main{a}", ((a, 0), (0, 0), (b, 0)) if a < 0 < b else ((a, 0), (b, 0)), MAIN


def _houses() -> Iterator[Tuple[Point, dict]]:
    """Plover Road from Quarry Highway to the south: odd numbers on its east side, even ones on its west side."""
    for n in range(1, 151):
        yield (-785 if n % 2 else -815, -20 - 10 * n), {"addr:housenumber": str(n), "addr:street": "Plover Road"}


def _rectangle(west: float, south: float, east: float, north: float) -> Tuple[Point, ...]:
    return (west, south), (east, south), (east, north), (west, north), (west, south)


PARK = _rectangle(-240, -200, -50, -50)
RAILWAY = ((-3800, -650), (0, -600), (3800, -650))
FOXHOLE = (900, -1100)
FULL = Invented(
    ways=(*_main_road(),
          ("harbour", ((-1000, 1200), (-400, 1200), (300, 1200), (700, 1200), (1100, 1200), (1450, 1200), (1900, 1200)), HARBOUR),
          ("mill", ((-400, 0), (-400, 1200)), {"highway": "secondary", "name": "Mill Street", "ref": "B999"}),
          ("otter", ((300, 0), (300, 250), (300, 1200)), street("Otter Lane")),
          ("ferret", ((300, 250), (420, 250)), street("Ferret Close")),
          ("zebra", ((700, 0), (700, 100), (700, 250), (700, 1200)), street("Zebra Road")),
          ("badger", ((700, 250), (820, 250)), street("Badger Row")),
          ("lemur", ((1100, 1200), (1100, 250), (1100, 0)), street("Lemur Lane", oneway="yes")),
          ("pigeon", ((1100, 250), (1220, 250)), street("Pigeon Row")),
          ("walrus", ((1900, 0), (1900, 250)), street("Walrus Way", access="private")),
          ("heron", ((1900, 250), (1900, 1200)), street("Heron Way")),
          ("cactus", ((1900, 250), (2020, 250)), street("Cactus Close")),
          ("magpie", ((1350, 0), (1450, 80)), street("Magpie Street")),
          ("raven", ((1450, 80), (1450, 250), (1450, 1200)), street("Raven Street")),
          ("newt", ((1450, 250), (1570, 250)), street("Newt Close")),
          ("plover", ((-800, 0), (-800, -1600)), street("Plover Road")),
          ("high", ((200, 0), (200, -300)), street("High Street")),
          ("high2", ((-2300, 0), (-2300, -400)), street("High Street")),
          ("gull", ((-1000, 1200), (-1000, 1700)), street("Gull Lane")),
          ("town area", _rectangle(-4500, -4500, 4500, 4500), {"landuse": "residential"}),
          ("park", PARK, {"leisure": "park", "name": "Gannet Park"}),
          ("railway", RAILWAY, {"railway": "rail"})),
    nodes=((((700, 100)), {"barrier": "bollard"}),
           ((0, 300), {"place": "town", "name": "Testham", "population": "20000"}),
           ((-2400, -300), {"place": "town", "name": "Walrusby", "population": "10000"}),
           ((-1100, 1900), {"place": "suburb", "name": "Gullwick"}),
           (FOXHOLE, {"place": "quarter", "name": "Foxhole"}),
           *_houses()),
    bans=(("no_left_turn", "main200", (300, 0), "otter"), ("no_right_turn", "main300", (300, 0), "otter"),
          ("no_left_turn", "main1100", "magpie", "raven"), ("no_right_turn", "main1350", "magpie", "raven")))

# ---------------------------------------------------------------- with points of interest, and a slow road
def _poi(x: float, y: float, name: str, key: str, value: str, **tags) -> Tuple[Point, dict]:
    return (x, y), {key: value, "name": name, **tags}


POINTS = FULL._replace(
    ways=(*FULL.ways,
          ("puffin", ((700, 0), (700, -1200)), street("Puffin Road", maxspeed="20 mph")),
          ("guillemot", ((1350, 0), (1350, -1200), (700, -1200)), {"highway": "tertiary", "name": "Guillemot Road"}),
          ("eider", ((700, -1200), (600, -1300)), street("Eider Close"))),
    nodes=(*FULL.nodes,
           _poi(350, 20, "Dunlin", "amenity", "fuel", brand="Petrel"), _poi(-650, -20, "Avocet", "amenity", "fuel", brand="Petrel"),
           _poi(1500, 20, "Curlew", "amenity", "fuel"), _poi(-980, 1450, "Godwit", "amenity", "fuel"), _poi(-2000, 20, "Bittern", "amenity", "fuel"),
           _poi(-200, -20, "Testham Mail", "amenity", "post_office"), _poi(-150, 20, "Seal Inn", "amenity", "pub"),
           _poi(-100, -20, "Heron Chemist", "amenity", "pharmacy"), _poi(-60, 20, "Plaice Bank", "amenity", "bank"),
           _poi(100, -20, "Gannet Grocer", "shop", "supermarket"), _poi(260, -20, "Kipper Kitchen", "amenity", "restaurant"),
           _poi(-2320, -200, "Walrus Hospital", "amenity", "hospital"), _poi(-1020, 1600, "Gullwick Halt", "railway", "station"),
           _poi(550, 1220, "Kraken Cave", "tourism", "attraction", wikidata="yes"), _poi(220, -200, "Sand Castle", "tourism", "attraction")))
CAMERAS = POINTS._replace(nodes=(*POINTS.nodes, ((-300, 8), {"highway": "speed_camera"}), ((300, 8), {"highway": "speed_camera"})))

# ---------------------------------------------------------------- one road and one ring, of any class
ROAD_NORTH, ROAD_HALF = 150, 9000                # metres from the car to the test road, and from its middle to either end
RING, RING_RADIUS = (180, -150), 80


CLASS_TAGS: Tuple[Dict[str, str], ...] = (        # what the builder writes as class 0, 1 ... 6, and last a slip road of class 0
    {"highway": "motorway"}, {"highway": "trunk"}, {"highway": "primary"}, {"highway": "tertiary"}, {"highway": "residential"},
    {"highway": "residential", "maxspeed": "20 mph"}, {"highway": "residential", "access": "private"}, {"highway": "motorway_link"})
SLIP = 7
RING_POINTS = tuple((round(RING[0] - RING_RADIUS * math.cos(math.radians(a)), 1), round(RING[1] + RING_RADIUS * math.sin(math.radians(a)), 1))
                    for a in range(0, 360, 15))


def classes(road: Optional[int], ring: Optional[int]) -> Invented:
    """CLASSES with a test road and a ring of these road classes (or SLIP), or without them (None)."""
    ways = [("own", ((0, -600), (0, RING[1]), (0, 0), (0, ROAD_NORTH)), street("Curlew Lane")),
            ("to ring", ((0, RING[1]), RING_POINTS[0]), street("Plover Lane")),
            *((name, ((x, ROAD_NORTH - 50), (x, ROAD_NORTH + 50)), street(name)) for name, x in (("Gull Lane", -ROAD_HALF - 100), ("Heron Lane", ROAD_HALF + 100))),
            ("land", _rectangle(-15000, -15000, 15000, 15000), {"landuse": "residential"})]
    if road is not None:
        ways.append(("road", ((-ROAD_HALF, ROAD_NORTH), (0, ROAD_NORTH), (ROAD_HALF, ROAD_NORTH)), CLASS_TAGS[road]))
    if ring is not None:
        ways.append(("ring", (*RING_POINTS, RING_POINTS[0]), {**CLASS_TAGS[ring], "junction": "roundabout"}))
    return Invented(ways=tuple(ways))


CLASSES = classes(2, 1)

# ---------------------------------------------------------------- the long maps
HALF, ROWS, STEP = 18_000, 15, 100               # metres to either end; streets on either side of the main road; metres between them
_BENDS = [(x, 150 * (x // 1000 % 2)) for x in range(-HALF, HALF + 1, 1000)]


def _side_streets() -> Iterator[Tuple[str, Tuple[Point, ...], dict]]:
    for i, (x, y) in enumerate(_BENDS[:-1]):
        name = {-10_000: "Badger Row", HALF - 1000: "Walrus Way"}.get(x) or f"Lane {chr(97 + i // 6)}{chr(97 + i % 6)}"
        yield name, ((x, y), (x + 100, y + 500)), street(name)


def _grid() -> Iterator[Tuple[str, Tuple[Point, ...], dict]]:
    xs, ys = range(-HALF, HALF + 1, STEP), range(-ROWS * STEP, ROWS * STEP + 1, STEP)
    yield from ((f"row {y}", tuple((x, y) for x in xs), {"highway": "residential"} if y else MAIN) for y in ys)
    yield from ((f"column {x}", tuple((x, y) for y in ys), {"highway": "residential"}) for x in xs)
    for name, x in (("Badger Row", 0), ("Walrus Way", HALF)):
        yield name, ((x, ys[-1]), (x + 90, ys[-1] + 90)), street(name)


LINE = Invented(ways=(("main", tuple(_BENDS), MAIN), *_side_streets()))
DENSE = Invented(ways=tuple(_grid()))

# ---------------------------------------------------------------- two roads at one point of a tile edge
_SIDE, _LATTICE = 1 << 22, 1 << 19               # CARIN units: of the whole map, and what its corner is a multiple of
EDGE_GRID = TileGrid(*(round((c - _SIDE / 2) / _LATTICE) * _LATTICE for c in to_carin(*CENTRE[::-1])), _SIDE)


def _bridge() -> Point:
    """A point of the edge between two columns of street tiles, half-way up a row, 5 km west of CENTRE: the way east is the longer one. No coarse
    tile ends there, they are four columns wide."""
    x, y = to_carin(*CENTRE[::-1])
    column = (x - EDGE_GRID.x0) // EDGE_GRID.width // 4 * 4 - 3
    row = (y - EDGE_GRID.y0) // EDGE_GRID.height
    lon, lat = to_wgs84(EDGE_GRID.x0 + column * EDGE_GRID.width, EDGE_GRID.y0 + row * EDGE_GRID.height + EDGE_GRID.height // GRID_STEP // 2 * GRID_STEP)
    return (lon - CENTRE[1]) * (111320 * math.cos(math.radians(CENTRE[0]))), (lat - CENTRE[0]) * 111200


BRIDGE = _bridge()


def _from_bridge(*points: Point) -> Tuple[Point, ...]:
    return tuple((BRIDGE[0] + x, BRIDGE[1] + y) for x, y in points)


EDGE_CAR, _EAST, _TESTHAM = _from_bridge((-18_900, -190), (25_000, 1200), (4500, 25_600))
_BELOW, _ABOVE = (EDGE_CAR, *_from_bridge((-750, -260), (750, 260)), _EAST), (*_from_bridge((-750, -900), (750, 900)), _TESTHAM)
_BACK = (_EAST, *_from_bridge((25_300, 25_600)), _TESTHAM)
EDGE = Invented(ways=(
    ("below", _BELOW, {"highway": "motorway", "ref": "M999", "oneway": "yes"}), ("above", _ABOVE, {"highway": "primary", "ref": "A998", "bridge": "yes"}),
    ("back", _BACK, {"highway": "primary", "ref": "A997"}), ("start", (EDGE_CAR, (EDGE_CAR[0] - 60, EDGE_CAR[1])), street("Walrus Way")),
    ("goal", (_TESTHAM, (_TESTHAM[0] + 110, _TESTHAM[1] + 80)), street("Badger Row"))))


def metres(*lines: Sequence[Point]) -> float:
    return sum(math.dist(a, b) for line in lines for a, b in zip(line, line[1:]))


WAY_ROUND = metres(_BELOW, _BACK)
SHORT_CUT = metres((*_BELOW[:2], BRIDGE, *_ABOVE[1:]))

MAPS = {"full": FULL, "points": POINTS, "cameras": CAMERAS, "classes": CLASSES, "line": LINE, "dense": DENSE, "edge": EDGE}

# ---------------------------------------------------------------- as an Overpass answer
LEAVE = {                                        # what can be missing: does this way, tags and point stay?
    "oneway": lambda key, tags: {k: v for k, v in tags.items() if k != "oneway"},
    "road-numbers": lambda key, tags: {k: v for k, v in tags.items() if k != "ref"},
    "town-area": lambda key, tags: None if key == "town area" else tags,
    "park": lambda key, tags: None if key == "park" else tags,
    "railway": lambda key, tags: None if key == "railway" else tags,
    "map-name": lambda key, tags: None if tags.get("name") == "Foxhole" else tags,
    "slow": lambda key, tags: {k: v for k, v in tags.items() if k != "maxspeed"},
}


def elements(invented: Invented, leave: Sequence[str] = ()) -> List[dict]:
    """The map as the `elements` of an Overpass answer, without the things named in `leave` (keys of LEAVE)."""
    def left(key: str, tags: dict):
        for name in leave:
            tags = LEAVE[name](key, tags) if tags is not None else None
        return tags

    ways = [(key, points, left(key, tags)) for key, points, tags in invented.ways]
    tagged = {point: left("", tags) or {} for point, tags in invented.nodes}
    points = list(dict.fromkeys([p for _, line, tags in ways if tags is not None for p in line] + [p for p, tags in tagged.items() if tags]))
    node: Dict[Point, int] = {p: i for i, p in enumerate(points, 1)}
    way = {key: 1001 + i for i, (key, _, _) in enumerate(invented.ways)}
    out = [{"type": "node", "id": i, "lon": lonlat(p)[0], "lat": lonlat(p)[1], "tags": tagged.get(p, {})} for p, i in node.items()]
    out += [{"type": "way", "id": way[key], "nodes": [node[p] for p in line], "tags": tags} for key, line, tags in ways if tags is not None]
    for i, (word, came, via, to) in enumerate(invented.bans, 5001):
        middle = {"type": "way", "ref": way[via]} if isinstance(via, str) else {"type": "node", "ref": node[via]}
        out.append({"type": "relation", "id": i, "tags": {"type": "restriction", "restriction": word},
                    "members": [{"type": "way", "ref": way[came], "role": "from"}, {**middle, "role": "via"}, {"type": "way", "ref": way[to], "role": "to"}]})
    return out
