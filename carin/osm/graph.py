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
for a car navigation unit.

A way is split where a kept way crosses or ends at one of its nodes, so junctions are always ends of pieces. A piece that
starts and ends at the same node is cut in the middle. Two pieces that meet at a node of degree 2 are not joined.
The coordinates stay in degrees (WGS84); `streets.py` puts them on the tile grid.

Data from OpenStreetMap is (c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Collection, Dict, Hashable, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple, Union

LonLat = Tuple[float, float]
Tags = Mapping[str, str]

CLASSES = frozenset((
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
    "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "road", "service"))
SKIPPED_SERVICE = frozenset(("driveway", "parking_aisle", "drive-through", "emergency_access"))
CLOSED = ("no", "private")
OPEN = ("yes", "designated", "permissive", "destination")
RINGS = ("roundabout", "circular")
KM_PER_MILE = 1.609344
METRES_PER_DEGREE = 111_320.0


class Filed(NamedTuple):
    """The place a road is listed under (`places.py`)."""
    town: str                         # never empty
    district: str                     # "" = the town itself
    region: str                       # second name of the town; "" = not known


@dataclass(frozen=True)
class Road:
    """One piece of an OSM way between two junctions or ends."""
    way: int                          # OSM way id
    start: int                        # OSM node ids
    end: int
    points: Tuple[LonLat, ...]        # start node, shape points, end node
    highway: str
    name: Optional[str] = None
    ref: Optional[str] = None
    oneway: int = 0                   # 0 both directions, 1 only start -> end, -1 only end -> start
    maxspeed_mph: Optional[int] = None
    roundabout: bool = False
    bridge: bool = False
    restricted: bool = False          # a destination, but no way through (private and gated streets)
    connector: bool = False           # an unnamed service road that joins a street to the rest of the map
    filed: Optional[Filed] = None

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
        return (self.start == node and self.oneway >= 0) or (self.end == node and self.oneway <= 0)

    def arrives(self, node: int) -> bool:
        """It can be driven towards this end."""
        return (self.end == node and self.oneway >= 0) or (self.start == node and self.oneway <= 0)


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


def maxspeed_mph(value: Optional[str]) -> Optional[int]:
    """`30 mph` or `50` (km/h) as miles per hour; None for no limit, a word such as `national`, or no tag."""
    try:
        if value is None:
            return None
        if value.endswith("mph"):
            return int(float(value[:-3]))
        return round(int(float(value)) / KM_PER_MILE)
    except (ValueError, OverflowError):
        return None


# ------------------------------------------------------------------ the graph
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
        tags = w["tags"]
        for i, j in zip(cuts, cuts[1:]):
            middle = [(i + j) // 2] if ids[i] == ids[j] else []
            for a, b in zip([i] + middle, middle + [j]):
                roads.append(Road(
                    way=w["id"], start=ids[a], end=ids[b], points=tuple(nodes[n] for n in ids[a:b + 1]),
                    highway=tags["highway"], name=tags.get("name"), ref=tags.get("ref"), oneway=oneway(tags),
                    maxspeed_mph=maxspeed_mph(tags.get("maxspeed")), roundabout=tags.get("junction") in RINGS,
                    bridge=tags.get("bridge", "no") != "no"))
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


def load_overpass(path: Union[str, Path]) -> RoadGraph:
    """Read a file with an Overpass JSON answer: its roads only."""
    return build_graph(overpass_elements(path))
