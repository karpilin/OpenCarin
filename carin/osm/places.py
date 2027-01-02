"""Which place a road is listed under, from OpenStreetMap: a post town, a district and a region for every road.

The BMW CDs file a street under its post town and, where the town has districts, under the district too. OSM has no such
tag on a road, so (`file_roads`):

  town      what the addresses near the middle of the road say: `addr:city`, made uniform by postcode district (the first
            half of a British postcode, else the whole code: the city most of its addresses name). The five nearest
            addresses count, those of the same street first. Without one within ADDRESS_REACH: the nearest city or town;
            in an extract without places, the town of the nearest road that has one.
  district  the smallest area with a `place` tag around the road, else the nearest place node; "" when that is the town.
  region    the administrative area of level 6, else 5, around most roads of the town; "" when the extract has none.

Then what the rule leaves in crumbs is tidied: a stretch of a street shorter than SHORT goes with the rest of the connected
street, and a district is dropped where it is a post town of its own, or where most of it lies in another town.
Compared with CD 21462 around Chislehurst the town is the same for 95 to 98 % of the streets matched, depending on the extract.
Two post towns of one name are one for this module, with the region of most of their roads: an address does not tell them apart.
"""
from __future__ import annotations

import heapq
import math
import re
from array import array
from collections import Counter, defaultdict
from dataclasses import replace
from typing import Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from .graph import Filed, Joined, LonLat, Plane, Road, Tags

TOWN_KINDS = ("city", "town")
KINDS = TOWN_KINDS + ("village", "suburb")                            # what a road can be listed under, the largest first
MAP_KINDS = KINDS + ("quarter", "neighbourhood", "hamlet", "locality")  # what can be written on the map
REGION_LEVELS = ("6", "5")                                            # admin_level, the first one that is there
ADDRESS_REACH = 1000.0                 # metres
VOTERS = 100                           # roads of a town that say in which region it lies; its boundary can have many points
NEAREST = 5                            # addresses that vote
SHORT_TOWN, SHORT_DISTRICT = 60.0, 150.0   # metres of one street in one town, in one district
FEW = 0.2                              # a district is kept in a town that has at least this share of its roads
CELL = 0.002                           # degrees, of the address index
RINGS_OF_CELLS = (1, 3, 8)             # how far around a cell addresses are looked for, one after the other


class PlacePoint(NamedTuple):
    osm: str                           # "n123", "w123", "r123"
    kind: str                          # value of `place`
    name: str
    position: LonLat
    population: int = 0


class Boundary(NamedTuple):
    kind: str                          # value of `place`, or an admin_level
    name: str
    rings: Tuple[Tuple[LonLat, ...], ...]    # outer rings, the first point not repeated


class CityAddress(NamedTuple):
    """An address that names its post town."""
    position: LonLat
    city: str
    postcode: str = ""
    street: str = ""


# ------------------------------------------------------------------ rings
def join_rings(lines: Iterable[Sequence]) -> Tuple[List[list], int]:
    """Closed rings (the first point not repeated) out of lines in any order and direction; and how many lines were left over."""
    rings: List[list] = []
    loose: List[list] = []
    for line in lines:
        (rings if len(line) > 3 and line[0] == line[-1] else loose).append(list(line))
    rings = [r[:-1] for r in rings]
    left = 0
    ending: Dict[object, List[int]] = defaultdict(list)               # point -> the lines that end there, the last one first
    for k in reversed(range(len(loose))):
        for end in {loose[k][0], loose[k][-1]}:
            ending[end].append(k)
    done = [False] * len(loose)
    for first in range(len(loose)):
        if done[first]:
            continue
        chain, used = loose[first], 1
        done[first] = True
        while chain[0] != chain[-1]:
            there = ending[chain[-1]]
            while there and done[there[-1]]:
                there.pop()
            if not there:
                break
            k = there.pop()
            line, done[k] = loose[k], True
            chain += line[1:] if line[0] == chain[-1] else line[-2::-1]
            used += 1
        if chain[0] == chain[-1] and len(chain) > 3:
            rings.append(chain[:-1])
        else:
            left += used
    return rings, left


def signed_area(ring: Sequence[Tuple[float, float]]) -> float:
    """Positive when counter-clockwise; in the square of the unit of the points."""
    x0, y0 = ring[0]                                                  # near the ring, or small differences of large numbers get lost
    return sum((a[0] - x0) * (b[1] - y0) - (b[0] - x0) * (a[1] - y0) for a, b in zip(ring, [*ring[1:], ring[0]])) / 2


ROUNDING = 1e-7                        # far more than what rounding does to a coordinate, in degrees or metres


class Outline:
    """Rings made ready for many questions: `holds` says whether a point is in an odd number of them, and looks only at the sides at its height."""

    def __init__(self, rings: Iterable[Sequence[LonLat]]):
        sides = [(a[0], a[1], b[0], b[1]) for ring in rings for a, b in zip(ring, [*ring[1:], ring[0]]) if a[1] != b[1]]
        self.box = (min((min(s[0], s[2]) for s in sides), default=0.0) - ROUNDING, min((min(s[1], s[3]) for s in sides), default=0.0),
                    max((max(s[0], s[2]) for s in sides), default=0.0) + ROUNDING, max((max(s[1], s[3]) for s in sides), default=0.0))
        height = self.box[3] - self.box[1]
        up = sum(abs(s[3] - s[1]) for s in sides)
        last = min(len(sides) // 4, int(len(sides) * height / up)) if up else 0      # so the bands have about twice as many sides as there are
        self.scale = last / height if last else 0.0
        self.bands: List[List[Tuple[float, float, float, float]]] = [[] for _ in range(last + 1)]
        for s in sides:
            low, high = self._band(s[1]), self._band(s[3])
            for k in range(min(low, high), max(low, high) + 1):
                self.bands[k].append(s)

    def _band(self, y: float) -> int:
        """It never goes down when y goes up, so a point and every side at its height share a band."""
        return min(int((y - self.box[1]) * self.scale), len(self.bands) - 1)

    def holds(self, p: LonLat) -> bool:
        x, y = p
        box = self.box
        if not (box[0] <= x <= box[2] and box[1] <= y <= box[3]):
            return False
        hit = False
        for x0, y0, x1, y1 in self.bands[self._band(y)]:
            if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
                hit = not hit
        return hit


class _Boundaries:
    """Boundaries in their order, by the squares of a grid that they touch."""
    SIDE = 0.02                        # degrees

    def __init__(self, boundaries: Sequence[Boundary]):
        self.boundaries = boundaries
        self.outlines: Dict[int, Outline] = {}
        self.at: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        for i, b in enumerate(boundaries):
            xs, ys = zip(*(p for ring in b.rings for p in ring))
            x0, y0, x1, y1 = (int(v // self.SIDE) for v in (min(xs) - ROUNDING, min(ys), max(xs) + ROUNDING, max(ys)))
            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    self.at[x, y].append(i)

    def name_at(self, p: LonLat) -> Optional[str]:
        """The name of the first one that holds the point."""
        for i in self.at.get((int(p[0] // self.SIDE), int(p[1] // self.SIDE)), ()):
            if i not in self.outlines:
                self.outlines[i] = Outline(self.boundaries[i].rings)
            if self.outlines[i].holds(p):
                return self.boundaries[i].name
        return None


class _Nearest:
    """Names at points in metres, by the squares of a grid."""
    SIDE = 2000.0

    def __init__(self, points: Sequence[Tuple[Tuple[float, float], str]]):
        self.points = points
        self.at: Dict[Tuple[int, int], List[Tuple[Tuple[float, float], str]]] = defaultdict(list)
        for q, name in points:
            self.at[int(q[0] // self.SIDE), int(q[1] // self.SIDE)].append((q, name))

    def name(self, p: Tuple[float, float]) -> Optional[str]:
        """That of the nearest point, of several at one distance the first in the alphabet."""
        i, j = int(p[0] // self.SIDE), int(p[1] // self.SIDE)
        best = (math.inf, "")
        for r in range(12):                                           # the squares around, ring after ring
            for x in range(i - r, i + r + 1):
                for y in range(j - r, j + r + 1) if abs(x - i) == r else {j - r, j + r}:
                    for q, name in self.at.get((x, y), ()):
                        best = min(best, (math.dist(p, q), name))
            if best[0] < r * self.SIDE - 1:                           # what is farther out is farther away than that
                return best[1]
        return min(((math.dist(p, q), name) for q, name in self.points), default=(0, None))[1]


# ------------------------------------------------------------------ the gazetteer
def postcode_district(code: str) -> str:
    """The first half of a British postcode, whole or alone (`BR7 5AB`, `BR7` -> `BR7`); any other code as it is."""
    code = " ".join(code.upper().split())
    m = re.fullmatch(r"([A-Z]{1,2}\d[A-Z\d]?)( ?\d[A-Z]{2})?", code)
    return m[1] if m else code


class Gazetteer:
    """Answers what lies at a position. Of the places only nodes are looked at for `nearest`: an area has its boundary."""

    def __init__(self, places: Sequence[PlacePoint], boundaries: Sequence[Boundary], addresses: Iterable[CityAddress], plane: Plane):
        """`addresses` are gone through twice, one at a time, and not kept: a country has millions."""
        self.plane = plane
        self.nodes = [(plane(p.position), p) for p in places if p.kind in KINDS and p.osm[0] == "n"]
        self.areas = sorted((b for b in boundaries if b.kind in KINDS), key=lambda b: sum(abs(signed_area(r)) for r in b.rings))
        self.regions = sorted((b for b in boundaries if b.kind in REGION_LEVELS), key=lambda b: REGION_LEVELS.index(b.kind))
        self._areas, self._regions = _Boundaries(self.areas), _Boundaries(self.regions)
        self._nearest: Dict[Tuple[str, ...], _Nearest] = {}
        votes: Dict[str, Counter] = defaultdict(Counter)
        for a in addresses:
            votes[postcode_district(a.postcode)][a.city] += 1
        city_of = {code: count.most_common(1)[0][0] for code, count in votes.items() if code}
        towns = set(city_of.values())
        self.cells: Dict[Tuple[int, int], array] = defaultdict(lambda: array("I"))         # the addresses there, by their place in the next four
        self._x, self._y, self._city, self._street = array("d"), array("d"), [], []
        share = {}.setdefault
        for a in addresses:
            city = city_of.get(postcode_district(a.postcode), a.city)
            if city in towns or not towns:                            # a city that no postcode backs is a district, not a post town
                self.cells[self._cell(a.position)].append(len(self._city))
                x, y = plane(a.position)
                street = a.street.lower()
                self._x.append(x)
                self._y.append(y)
                self._city.append(share(city, city))
                self._street.append(share(street, street))

    def __bool__(self) -> bool:
        return bool(self.nodes or self.cells)

    @staticmethod
    def _cell(p: LonLat) -> Tuple[int, int]:
        return int(p[0] // CELL), int(p[1] // CELL)

    def post_town(self, position: LonLat, street: Optional[str] = None) -> Optional[str]:
        """What the nearest addresses say; None when there is none within ADDRESS_REACH."""
        p, (i, j) = self.plane(position), self._cell(position)
        near: List[Tuple[float, str, str]] = []
        xs, ys, cities, names = self._x, self._y, self._city, self._street
        for r in RINGS_OF_CELLS:
            near = [(d, cities[k], names[k]) for x in range(i - r, i + r + 1) for y in range(j - r, j + r + 1)
                    for k in self.cells.get((x, y), ()) for d in [math.dist(p, (xs[k], ys[k]))] if d <= ADDRESS_REACH]
            if near:
                break
        street = street and street.lower()
        own = [a for a in near if street and a[2] == street]
        count = Counter(city for _, city, _ in heapq.nsmallest(NEAREST, own or near))
        return count.most_common(1)[0][0] if count else None

    def nearest(self, position: LonLat, kinds: Sequence[str] = KINDS) -> Optional[str]:
        kinds = tuple(kinds)
        if kinds not in self._nearest:
            self._nearest[kinds] = _Nearest([(q, n.name) for q, n in self.nodes if n.kind in kinds])
        return self._nearest[kinds].name(self.plane(position))

    def town(self, position: LonLat, street: Optional[str] = None) -> Optional[str]:
        return self.post_town(position, street) or self.nearest(position, TOWN_KINDS) or self.nearest(position)

    def district(self, position: LonLat) -> Optional[str]:
        return self._areas.name_at(position) or self.nearest(position)

    def region(self, position: LonLat) -> str:
        return self._regions.name_at(position) or ""


def population_of(tags: Tags) -> int:
    """The digits of the tag; 0 without one."""
    return int(re.sub(r"\D", "", tags.get("population", "")) or 0)


def without_areas_of_nodes(places: Sequence[PlacePoint]) -> List[PlacePoint]:
    """Not a place and its area: an area goes when a node has its name and kind."""
    nodes = {(p.name, p.kind) for p in places if p.osm[0] == "n"}
    return [p for p in places if p.osm[0] == "n" or (p.name, p.kind) not in nodes]


def centres(places: Iterable[PlacePoint]) -> Dict[str, Tuple[LonLat, ...]]:
    """Where the middle of a town or district can be, by name: all places of that name, nodes before areas, then the largest kind
    first. Which of them is meant depends on where its streets are."""
    found: Dict[str, Tuple[LonLat, ...]] = {}
    for p in sorted((p for p in places if p.kind in KINDS), key=lambda p: (p.osm[0] != "n", KINDS.index(p.kind))):
        found[p.name] = found.get(p.name, ()) + (p.position,)
    return found


# ------------------------------------------------------------------ filing
def halfway(points: Sequence[LonLat], plane: Plane) -> LonLat:
    """The point in the middle of a line."""
    left = plane.length(points) / 2
    for a, b in zip(points, points[1:]):
        n = plane.length((a, b))
        if n and left <= n:
            return a[0] + (b[0] - a[0]) * left / n, a[1] + (b[1] - a[1]) * left / n
        left -= n
    return points[-1]


def _connected_streets(roads: Sequence[Road]) -> List[List[int]]:
    """The roads (by index) of every street, each connected part for itself."""
    net = Joined()
    for r in roads:
        if r.name:
            net.join((r.name, r.start), (r.name, r.end))
    parts: Dict[object, List[int]] = defaultdict(list)
    for i, r in enumerate(roads):
        if r.name:
            parts[net.top((r.name, r.start))].append(i)
    return list(parts.values())


def file_roads(roads: Sequence[Road], gazetteer: Gazetteer) -> List[Optional[Filed]]:
    """Town, district and region of every road, in the order given; None where the gazetteer knows no place at all."""
    if not gazetteer:
        return [None] * len(roads)
    plane = gazetteer.plane
    return find_places(roads, [halfway(r.points, plane) for r in roads], [plane.length(r.points) for r in roads], gazetteer)


def with_places(roads: Sequence[Road], found: Mapping[int, Optional[Filed]]) -> List[Road]:
    """The roads, filed under the places of `found` by index, the others under none."""
    return [replace(r, filed=found.get(i)) for i, r in enumerate(roads)]


def find_places(roads: Sequence[Road], middles: Sequence[LonLat], metres: Sequence[float], gazetteer: Gazetteer) -> List[Optional[Filed]]:
    """`file_roads` with the point in the middle of every road and its length given: of a road only the name and the two ends are looked at."""
    plane = gazetteer.plane
    at: List[Tuple[Optional[str], str]] = []
    share = {}.setdefault                                             # many roads have one place: a country has millions of them
    for r, p in zip(roads, middles):
        town, district = gazetteer.town(p, r.name), gazetteer.district(p)
        place = town, "" if district in (None, town) else district
        at.append(share(place, place))
    lost = sum(not town for town, _ in at)
    if 0 < lost < len(at):                                            # addresses, but no place anywhere
        known = [(plane(p), town) for p, (town, _) in zip(middles, at) if town]
        at = [(town or min((math.dist(plane(p), q), near) for q, near in known)[1], district) for p, (town, district) in zip(middles, at)]

    for part in _connected_streets(roads):
        for level, short in ((1, SHORT_TOWN), (2, SHORT_DISTRICT)):   # the town first, then the district within it
            metres_in: Counter = Counter()
            for i in part:
                metres_in[at[i][:level]] += metres[i]
            most = metres_in.most_common(1)[0][0]
            for i in part:
                if at[i][:level] != most and metres_in[at[i][:level]] < short:
                    at[i] = most + at[i][level:]

    towns = {town for town, _ in at}
    here: Counter = Counter()
    whole: Counter = Counter()
    for (town, district), m in zip(at, metres):
        here[town, district] += m
        whole[district] += m
    in_town: Dict[Optional[str], List[LonLat]] = defaultdict(list)
    for (town, _), p in zip(at, middles):
        in_town[town].append(p)
    region = {town: Counter(gazetteer.region(p) for p in found[::len(found) // VOTERS + 1]).most_common(1)[0][0]
              for town, found in in_town.items()}

    def filed(town: Optional[str], district: str) -> Optional[Filed]:
        keep = district and district not in towns and here[town, district] >= FEW * whole[district]
        return Filed(town, district if keep else "", region[town]) if town else None

    of_place: Dict[Tuple[Optional[str], str], Optional[Filed]] = {key: filed(*key) for key in dict.fromkeys(at)}
    return [of_place[key] for key in at]
