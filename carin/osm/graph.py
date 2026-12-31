"""Overpass JSON -> a graph of drivable road pieces, split at junctions.

Input: the answer of an Overpass query with `[out:json]` that returns ways with a `highway` tag and all their nodes, e.g.

    [out:json][timeout:120][bbox:S,W,N,E];
    way[highway]->.w;
    .w out body;
    node(w.w);
    out body;

Used are `elements[]` with `type: node` (`id`, `lon`, `lat`) and `type: way` (`id`, `nodes`, `tags`); everything else,
turn restriction relations included, is ignored. Ways come whole, so they can run past the edge of the queried box. A way
that names a node the file does not have is an error: the extract is incomplete.

Kept (`drivable`): highway = motorway, trunk, primary, secondary, tertiary (each also with _link), unclassified,
residential, living_street, road, service. Left out: areas (area=yes); service = driveway, parking_aisle, drive-through,
emergency_access; roads closed to cars by motorcar / motor_vehicle / vehicle = no | private, or by access = no | private
when none of those three opens them again. Tracks, paths, footways, cycleways and roads under construction are not roads
for a car navigation unit.

Tags of nodes are not read: a road goes on through a bollard or a locked gate that is mapped as a node on it.

A way is split where a kept way crosses or ends at one of its nodes, so junctions are always ends of pieces. A piece that
starts and ends at the same node is cut in the middle. Two pieces that meet at a node of degree 2 are not joined.
The coordinates stay in degrees (WGS84); `streets.py` puts them on the tile grid.

Data from OpenStreetMap is (c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright.
"""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple, Union

LonLat = Tuple[float, float]

CLASSES = frozenset((
    "motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
    "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "road", "service"))
SKIPPED_SERVICE = frozenset(("driveway", "parking_aisle", "drive-through", "emergency_access"))
CLOSED = ("no", "private")
OPEN = ("yes", "designated", "permissive", "destination")
RINGS = ("roundabout", "circular")
KM_PER_MILE = 1.609344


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


def drivable(tags: Mapping[str, str]) -> bool:
    """The highway filter described at the top of this file."""
    highway = tags.get("highway")
    if highway not in CLASSES or tags.get("area") == "yes":
        return False
    if highway == "service" and tags.get("service") in SKIPPED_SERVICE:
        return False
    cars = tags.get("motorcar") or tags.get("motor_vehicle") or tags.get("vehicle")
    if cars in CLOSED:
        return False
    return tags.get("access") not in CLOSED or cars in OPEN


def oneway(tags: Mapping[str, str]) -> int:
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


def build_graph(elements: Iterable[dict]) -> RoadGraph:
    """The road graph of the `elements` of an Overpass answer. The order of the elements does not matter."""
    nodes: Dict[int, LonLat] = {}
    ways: List[dict] = []
    for e in elements:
        if e["type"] == "node":
            nodes[e["id"]] = (e["lon"], e["lat"])
        elif e["type"] == "way" and drivable(e.get("tags", {})):
            ways.append(e)
    ways.sort(key=lambda w: w["id"])
    uses: Counter = Counter()
    ends = set()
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
    return RoadGraph(tuple(roads))


def load_overpass(path: Union[str, Path]) -> RoadGraph:
    """Read a file with an Overpass JSON answer."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "elements" not in data:
        raise ValueError(f"{path}: not an Overpass JSON answer (no 'elements')")
    return build_graph(data["elements"])
