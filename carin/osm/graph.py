"""Overpass JSON -> a graph of drivable road pieces, split at junctions.

Input: the answer of an Overpass query with `[out:json]` that returns ways with a `highway` tag and all their nodes, e.g.

    [out:json][timeout:120][bbox:S,W,N,E];
    way[highway]->.w;
    .w out body;
    node(w.w);
    out body;

`build_graph` uses `elements[]` with `type: node` (`id`, `lon`, `lat`) and `type: way` (`id`, `nodes`, `tags`) and ignores
everything else, tags of nodes included: for it a road goes on through a bollard or a locked gate. `extract.py` reads
a richer answer (barriers, turn restrictions, private streets, places, addresses, areas) and makes its graph with the
functions of this file. Ways come whole, so they can run past the edge of the queried box. A way that names a node
the file does not have is an error: the extract is incomplete.

Kept (`drivable`): highway = motorway, trunk, primary, secondary, tertiary (each also with _link), unclassified,
residential, living_street, road, service. Left out: areas (area=yes); service = driveway, parking_aisle, drive-through,
emergency_access; roads closed to cars by motorcar / motor_vehicle / vehicle = no | private, or by access = no | private
when none of those three opens them again. Tracks, paths, footways, cycleways and roads under construction are not roads
for a car navigation unit. Pedestrian streets (`walkway`) are none for `build_graph`; `extract.py` adds them (`walkways.py`).

A way is split where a kept way crosses or ends at one of its nodes, so junctions are always ends of pieces. A piece that
starts and ends at the same node is cut in the middle. Two pieces that meet at a node of degree 2 are not joined.
The coordinates stay in degrees (WGS84); `streets.py` puts them on the tile grid.

Data from OpenStreetMap is (c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright.
"""
from __future__ import annotations

import ctypes
import json
import math
import re
from array import array
from collections import Counter
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from typing import Collection, Dict, Hashable, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

LonLat = Tuple[float, float]
Tags = Mapping[str, str]

CLASSES = frozenset((
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
    "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "road", "service"))
LOCAL_KINDS = frozenset(("unclassified", "residential", "living_street", "road", "service"))
SKIPPED_SERVICE = frozenset(("driveway", "parking_aisle", "drive-through", "emergency_access"))
CLOSED = ("no", "private")
OPEN = ("yes", "designated", "permissive", "destination")
RINGS = ("roundabout", "circular")
# What cars may not enter and is a destination all the same, by highway value, with the subtype of road class 6 that it gets on the disc
# with a name and without one. Both discs have mostly 6 where a pedestrian street has a name (3.8 of 6.7 km in class 6 closed to cars on
# CD 21462) and 5 where it has none. Another row, such as "footway": (5, 5), brings that kind onto the map; the subtype 5 is also theirs.
WALKWAYS = {"pedestrian": (6, 5)}
ON, OFF, BETWEEN = 1, 2, 3            # a slip road onto a main road, off it, from one to another (Road.slip)
KM_PER_MILE = 1.609344
WALKING_KMH = 7                       # a living street, where the limit is given in words
METRES_PER_DEGREE = 111_320.0


class Filed(NamedTuple):
    """The place a road is listed under (`places.py`)."""
    town: str                         # never empty
    district: str                     # "" = the town itself
    region: str                       # second name of the town; "" = not known


class RoadRecord:
    """What follows from the fields of a piece of road, whatever record has them: `Road`, or the leaner one for a whole country (light.py)."""
    __slots__ = ()

    @property
    def local(self) -> bool:
        """A local street and no main road, whatever its speed limit is."""
        return self.minor or self.highway in LOCAL_KINDS

    @property
    def on_foot(self) -> bool:
        """No car may enter it, from neither end."""
        return self.highway in WALKWAYS

    @property
    def key(self) -> Tuple[int, int, int]:
        """What names this piece in a graph; it stays the same when the piece is copied or cut into tiles."""
        return self.way, self.start, self.end

    @property
    def on_map(self) -> bool:
        """Service roads without a name are left off the disc, except connectors."""
        return self.highway != "service" or bool(self.name) or self.connector

    def leaves(self, node: int) -> bool:
        """It can be driven away from this end."""
        return not self.on_foot and ((self.start == node and self.oneway >= 0) or (self.end == node and self.oneway <= 0))

    def arrives(self, node: int) -> bool:
        """It can be driven towards this end."""
        return not self.on_foot and ((self.end == node and self.oneway >= 0) or (self.start == node and self.oneway <= 0))


@dataclass(frozen=True)
class Road(RoadRecord):
    """One piece of an OSM way between two junctions or ends."""
    way: int                          # OSM way id
    start: int                        # OSM node ids
    end: int
    points: Sequence[LonLat]          # start node, shape points, end node
    highway: str
    name: Optional[str] = None
    ref: Optional[str] = None
    oneway: int = 0                   # 0 both directions, 1 only start -> end, -1 only end -> start
    limit_kmh: Optional[int] = None   # speed limit; None = no limit, or not known
    roundabout: bool = False
    bridge: bool = False
    restricted: bool = False          # a destination, but no way through (private and gated streets)
    connector: bool = False           # an unnamed service road that joins a street to the rest of the map
    filed: Optional[Filed] = None
    minor: bool = False               # a tertiary road that counts as a local street (`rules.mark_minor`)
    slip: int = 0                     # what a slip road is for: ON, OFF or BETWEEN; 0 = no slip road, or not looked at
    trunks: bool = False              # a slip road from trunk road to trunk road; both by `rules.mark_slips`


@dataclass(frozen=True)
class RoadGraph:
    roads: Tuple[Road, ...]

    def extent(self) -> Tuple[float, float, float, float]:
        """(west, south, east, north) of all points, in degrees."""
        points = [p for r in self.roads for p in r.points]
        if not points:
            raise ValueError("the graph has no roads")
        lon, lat = zip(*points)
        return min(lon), min(lat), max(lon), max(lat)


# ------------------------------------------------------------------ tools the readers share
class Points(Sequence):
    """The points of a line, (lon, lat), in 16 bytes each where a tuple of tuples has 120. It is equal to that tuple, and a part of it is one."""
    __slots__ = ("numbers",)

    def __init__(self, points: Iterable[LonLat]):
        self.numbers = array("d", chain.from_iterable(points))

    def __len__(self) -> int:
        return len(self.numbers) // 2

    def __iter__(self) -> Iterator[LonLat]:
        numbers = iter(self.numbers)
        return zip(numbers, numbers)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return tuple(self)[i]
        k = range(0, len(self.numbers), 2)[i]
        return self.numbers[k], self.numbers[k + 1]

    def __add__(self, other: Sequence[LonLat]) -> Tuple[LonLat, ...]:
        return tuple(self) + tuple(other)

    def __eq__(self, other: object) -> bool:
        return tuple(self) == tuple(other) if isinstance(other, (Points, tuple)) else NotImplemented

    def __hash__(self) -> int:
        return hash(tuple(self))

    def __repr__(self) -> str:
        return repr(tuple(self))


class Plane:
    """Degrees -> metres (east, north) around a latitude; good for a few tens of kilometres."""

    def __init__(self, lat: float):
        self.kx, self.ky = METRES_PER_DEGREE * math.cos(math.radians(lat)), METRES_PER_DEGREE

    def __call__(self, p: LonLat) -> Tuple[float, float]:
        return p[0] * self.kx, p[1] * self.ky

    def length(self, points: Sequence[LonLat]) -> float:
        """Metres along a line given in degrees."""
        flat = [self(p) for p in points]
        return sum(map(math.dist, flat, flat[1:]))


def give_back() -> None:
    """Hand memory that is free again back to the system, between two stages of the work. The C library of Linux keeps it otherwise, and a large
    map would take the sum of what its stages need. Elsewhere this does nothing."""
    try:
        ctypes.CDLL(None).malloc_trim(0)
    except (AttributeError, OSError, TypeError):
        pass


class Joined:
    """Which things hang together (union-find)."""

    def __init__(self) -> None:
        self.parent: Dict[Hashable, Hashable] = {}

    def top(self, a: Hashable) -> Hashable:
        """The same value for all things that hang together."""
        while self.parent.setdefault(a, a) != a:
            self.parent[a] = a = self.parent[self.parent[a]]
        return a

    def join(self, a: Hashable, b: Hashable) -> None:
        self.parent[self.top(a)] = self.top(b)


# ------------------------------------------------------------------ tags
def road_kind(tags: Tags) -> bool:
    """A kind of road that cars use, whoever may drive on it."""
    return (tags.get("highway") in CLASSES and tags.get("area") != "yes"
            and not (tags["highway"] == "service" and tags.get("service") in SKIPPED_SERVICE))


def drivable(tags: Tags) -> bool:
    """The highway filter described at the top of this file."""
    if not road_kind(tags):
        return False
    cars = tags.get("motorcar") or tags.get("motor_vehicle") or tags.get("vehicle")
    if cars in CLOSED:
        return False
    return tags.get("access") not in CLOSED or cars in OPEN


def walkway(tags: Tags) -> bool:
    """A street for people on foot that goes onto the map (WALKWAYS), whatever the tags say of cars. No squares, and none that is private."""
    foot = tags.get("foot")
    return (tags.get("highway") in WALKWAYS and tags.get("area") != "yes" and foot not in CLOSED
            and (tags.get("access") not in CLOSED or foot in OPEN))


def oneway(tags: Tags) -> int:
    """1, -1 or 0; motorways and roundabouts are one-way unless the tag says otherwise."""
    value = tags.get("oneway")
    if value in ("yes", "true", "1"):
        return 1
    if value in ("-1", "reverse"):
        return -1
    if value == "no":
        return 0
    return int(tags.get("highway") == "motorway" or tags.get("junction") in RINGS)


WALKING_PACE = re.compile(r"walk|[a-z]{2}:(walk|living_street)")
LIMIT = re.compile(r"(?:([a-z]{2}):\s*(?:zone\s*:?\s*)?)?([0-9]+)(?:\.[0-9]+)?\s*(mph|km/h|kmh)?")
LIMIT_KEYS = ("maxspeed", "zone:maxspeed", "maxspeed:type", "source:maxspeed")       # the first one that has a number counts


def limit_kmh(value: Optional[str]) -> Optional[int]:
    """A speed limit in km/h: `50`, `30 km/h`, `20 mph`, `walk`, `DE:zone30`, `FR:zone 30`, `FR:30`, `DE:living_street`. None for a word without
    a number, such as `national`, `signals` or `FR:urban`, for several limits, and for no tag. The zones of Britain are in mph."""
    value = (value or "").strip().lower()
    if WALKING_PACE.fullmatch(value):
        return WALKING_KMH
    found = LIMIT.fullmatch(value)
    if found is None:
        return None
    country, number, unit = found.groups()
    return round(int(number) * (KM_PER_MILE if unit == "mph" or (country == "gb" and unit is None) else 1))


def speed_limit(tags: Tags) -> Optional[int]:
    """The limit of a road in km/h: `maxspeed`, and where that has no number the tags that name a zone. `source:maxspeed` can also be the year
    or the name of a source, so it counts only with a country, such as `DE:zone30`."""
    values = ((key, tags.get(key, "").strip()) for key in LIMIT_KEYS)
    return next((limit for key, value in values if key != "source:maxspeed" or value[2:3] == ":" for limit in [limit_kmh(value)] if limit is not None), None)


# ------------------------------------------------------------------ the graph
def same_along(way: int, tags: Tags) -> dict:
    """The fields of `Road` that all pieces of a way have."""
    return dict(way=way, highway=tags["highway"], name=tags.get("name"), ref=tags.get("ref"), oneway=0 if tags["highway"] in WALKWAYS else oneway(tags),
                limit_kmh=speed_limit(tags), roundabout=tags.get("junction") in RINGS, bridge=tags.get("bridge", "no") != "no")


def split_ways(ways: Iterable[dict], nodes: Mapping[int, LonLat], also: Collection[int] = ()) -> List[Road]:
    """The road pieces of `ways`, in order of the way ids: split at their junctions and ends, and at the nodes `also`."""
    ways = sorted(ways, key=lambda w: w["id"])
    uses: Counter = Counter()
    ends = set(also)
    for w in ways:
        missing = [n for n in w["nodes"] if n not in nodes]
        if missing:
            raise ValueError(f"way {w['id']} names node {missing[0]}, which is not in the extract")
        uses.update(w["nodes"])
        ends.update((w["nodes"][0], w["nodes"][-1]))

    roads = []
    for w in ways:
        ids = [n for i, n in enumerate(w["nodes"]) if i == 0 or n != w["nodes"][i - 1]]
        cuts = [i for i, n in enumerate(ids) if i in (0, len(ids) - 1) or uses[n] > 1 or n in ends]
        same = same_along(w["id"], w["tags"])
        for i, j in zip(cuts, cuts[1:]):
            middle = [(i + j) // 2] if ids[i] == ids[j] else []
            for a, b in zip([i] + middle, middle + [j]):
                roads.append(Road(start=ids[a], end=ids[b], points=Points(nodes[n] for n in ids[a:b + 1]), **same))
    return roads


def build_graph(elements: Iterable[dict]) -> RoadGraph:
    """The road graph of the `elements` of an Overpass answer. The order of the elements does not matter."""
    nodes: Dict[int, LonLat] = {}
    ways: List[dict] = []
    for e in elements:
        if e["type"] == "node":
            nodes[e["id"]] = (e["lon"], e["lat"])
        elif e["type"] == "way" and drivable(e.get("tags", {})):
            ways.append(e)
    return RoadGraph(tuple(split_ways(ways, nodes)))


def overpass_elements(path: Union[str, Path]) -> List[dict]:
    """The `elements` of a file with an Overpass JSON answer."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "elements" not in data:
        raise ValueError(f"{path}: not an Overpass JSON answer (no 'elements')")
    return data["elements"]


PORTION = 1 << 20                     # characters read at a time
BEHIND = tuple(" \t\n\r,:]}")          # what can stand behind a JSON value


def stream_elements(path: Union[str, Path]) -> Iterator[dict]:
    """The elements of such a file one after the other. The file is never in memory as a whole, which takes ten times its size. What is wrong
    with it is told when the reading gets there, with a ValueError."""
    decode, blank = json.JSONDecoder().raw_decode, re.compile(r"[ \t\n\r]*").match
    with open(path, encoding="utf-8") as file:
        text, at = "", 0

        def sign() -> str:
            """The next character that is no blank, and nothing at the end of the file."""
            nonlocal text, at
            at = blank(text, at).end()
            while at == len(text):
                text, at = file.read(PORTION), 0
                if not text:
                    return ""
                at = blank(text).end()
            at += 1
            return text[at - 1]

        def value() -> object:
            """The JSON value that begins at the next character."""
            nonlocal text, at
            while True:
                fault = None
                at = blank(text, at).end()
                try:
                    found, end = decode(text, at)
                except ValueError as e:
                    fault, end = e, len(text)
                if text[end:end + 1] not in BEHIND:                   # it can go on in what is not read yet
                    more = file.read(max(PORTION, len(text) - at))
                    if more:
                        text, at = text[at:] + more, 0
                        continue
                    fault = fault or ValueError("it goes on strangely behind a value")
                if fault:
                    raise ValueError(f"{path}: not a whole JSON file: {fault}")
                at = end
                return found

        there, after = False, sign()
        if after == "{":
            after = sign()
            while after == '"':                                      # a key
                at -= 1
                key = value()
                if sign() != ":":
                    break
                if sign() == "[" and key == "elements" and not there:
                    there, after = True, sign()
                    at -= after != "]"
                    while after != "]":
                        yield value()
                        after = sign()
                        if after not in (",", "]"):
                            raise ValueError(f"{path}: not a whole JSON file, it breaks off or is damaged in its elements")
                else:
                    at -= 1
                    value()
                after = sign()
                more = after == ","
                if more:
                    after = sign()
                if more != (after == '"'):                            # a comma and no key, or a key without one
                    after = ""
        if not there:
            raise ValueError(f"{path}: not an Overpass JSON answer (no 'elements')")
        if after != "}" or sign():
            raise ValueError(f"{path}: not a whole JSON file, it breaks off or is damaged behind its elements")


def load_overpass(path: Union[str, Path]) -> RoadGraph:
    """Read a file with an Overpass JSON answer: its roads only."""
    return build_graph(overpass_elements(path))
