"""An OpenStreetMap extract -> everything the full map is made of: roads, bans, barriers, addresses, places, areas, railways, water.

    data = read_extract(stream_elements("chislehurst.json"))      or the elements of a PBF, `pbf.pbf_elements`
    data.graph.roads[i]        pieces of road as `graph.build_graph` makes them, and private streets; split at gates and closed
                               barriers too, with `restricted`, `connector` (rules.py) and `filed` (places.py); behind them the
                               pedestrian streets (walkways.py)
    data.tertiary              the rule by which tertiary roads are main roads or local streets (`rules.mark_minor`)
    data.rules                 forbidden turns, by index into graph.roads
    data.closed                the closed barriers: node -> position
    data.addresses, data.places, data.centres, data.ground
    data.pois                  points of interest, when a table of categories is given: read_extract(elements, read_poi_table())

Input are the `elements` of an answer with `out body` (or a richer form), in any order: nodes with their tags, ways with
`nodes`, relations with `members`. The member ways of a relation have to be there with all their nodes; members with a
`geometry` (`out geom`) and objects with a `center` do too. Only a road with a missing node is an error, an area or line
with one is left out and counted in `notes`. An extract of roads alone gives a graph without the extras: the same roads
as `build_graph` when it has no barriers, no private and pedestrian streets and no unnamed service road that a street hangs on.

Only the tags of TAGS_READ and of the table are kept, so a new rule has to name its tag there.

With `national`, the table of a whole map (national.py), the roads of a part of it get the junctions, marks, places and points of interest that they
have in the whole.

Nothing is cut to tiles here, and all positions are (lon, lat) in degrees.

Data from OpenStreetMap is (c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright.
"""
from __future__ import annotations

import re
from array import array
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import islice
from operator import lt
from typing import TYPE_CHECKING, Callable, Collection, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from .graph import CLASSES, LIMIT_KEYS, WALKWAYS, Filed, LonLat, Plane, Points, Road, RoadGraph, Tags, give_back, split_ways, walkway
from .jobs import Aside, can_share
from .numbers import Address, interpolated, numbered
from .places import (KINDS, MAP_KINDS, REGION_LEVELS, Boundary, CityAddress, Gazetteer, Outline, PlacePoint, centres, file_roads,
                     join_rings, signed_area, with_places)
from .pois import CLOSED_DOWN, PoiObject, PoisFound, PoiTable, find_pois, may_be_poi, poi_categories
from .rules import (ALL, BLOCKED, CAR_KEYS, HOURS, OPEN, RESTRICTION_KEYS, Ban, Barrier, for_cars, judge_barriers, mark_connectors, mark_minor, mark_restricted,
                    mark_slips, private_lane, read_bans, verdict)
from .timing import stage
from .walkways import cut_at, find_walkways

if TYPE_CHECKING:                                      # it needs numpy
    from .national import National

# ------------------------------------------------------------------ what the ground is made of
AREA_KINDS = {
    ("natural", "water"): "water", ("landuse", "reservoir"): "water", ("landuse", "basin"): "water",
    ("waterway", "riverbank"): "water", ("waterway", "dock"): "water",
    ("landuse", "cemetery"): "cemetery", ("amenity", "grave_yard"): "cemetery",
    ("leisure", "golf_course"): "golf",
    ("leisure", "park"): "park", ("leisure", "nature_reserve"): "park", ("leisure", "common"): "park", ("leisure", "dog_park"): "park",
    ("landuse", "recreation_ground"): "park", ("landuse", "village_green"): "park", ("boundary", "national_park"): "park",
    ("leisure", "garden"): "garden",
    ("leisure", "pitch"): "sport", ("leisure", "track"): "sport", ("leisure", "sports_centre"): "sport",
    ("leisure", "stadium"): "sport", ("leisure", "playground"): "sport", ("landuse", "playing_fields"): "sport",
    ("natural", "wood"): "wood", ("landuse", "forest"): "wood",
    ("natural", "scrub"): "scrub", ("natural", "heath"): "scrub",
    ("landuse", "grass"): "grass", ("landuse", "meadow"): "grass", ("natural", "grassland"): "grass",
    ("landuse", "allotments"): "allotments",
    ("landuse", "farmland"): "farm", ("landuse", "farmyard"): "farm", ("landuse", "orchard"): "farm",
    ("landuse", "residential"): "residential", ("landuse", "retail"): "commercial", ("landuse", "commercial"): "commercial",
    ("landuse", "industrial"): "industrial", ("landuse", "railway"): "industrial",
    ("aeroway", "aerodrome"): "airport", ("amenity", "hospital"): "hospital",
    ("amenity", "school"): "education", ("amenity", "college"): "education", ("amenity", "university"): "education",
    ("landuse", "education"): "education",
    ("amenity", "parking"): "parking",
    **{("landuse", v): "built" for v in ("religious", "garages", "construction", "depot", "brownfield")},
}
AREA_KEYS = ("natural", "waterway", "landuse", "leisure", "boundary", "amenity", "aeroway")
BEFORE_OTHERS = ("water", "cemetery", "golf", "park")                 # a park tagged natural=wood too stays a park
RAILWAYS = ("rail", "light_rail", "subway", "tram")
ROADS = CLASSES.union(WALKWAYS)                                       # values of `highway`
PLACED = ("place", "admin_level", "addr:housenumber", "addr:city", "addr:interpolation")     # what has one of these says where something is
WATERWAYS = {"river": "river", "canal": "river", "stream": "stream"}


class Area(NamedTuple):
    """One outer ring with its holes. A multipolygon with several outer rings gives several areas with the same `osm`."""
    osm: str                           # "w123" or "r123"
    kind: str                          # a value of AREA_KINDS
    name: Optional[str]
    outer: Sequence[LonLat]            # counter-clockwise, the first point not repeated
    holes: Tuple[Sequence[LonLat], ...]      # clockwise
    size: float                        # square metres, without the holes
    tags: Tags                         # those of TAGS_READ, for a finer choice than `kind`


class MapLine(NamedTuple):
    kind: str                          # rail, light_rail, subway, tram, river, stream
    name: Optional[str]
    tunnel: bool
    points: Sequence[LonLat]


class Ground(NamedTuple):
    areas: Tuple[Area, ...] = ()
    lines: Tuple[MapLine, ...] = ()
    faults: Tuple[Tuple[int, str], ...] = ()   # (relation id, what is wrong with it)

    def __bool__(self) -> bool:
        return bool(self.areas or self.lines)


@dataclass(frozen=True)
class MapInput:
    graph: RoadGraph
    tertiary: str = ALL                                  # one of rules.TERTIARY_RULES, by which `Road.minor` is set
    rules: Tuple[Ban, ...] = ()
    rules_left_out: Tuple[Tuple[int, str], ...] = ()         # (relation id, reason)
    closed: Mapping[int, LonLat] = field(default_factory=dict)       # nodes no car passes; ends of all roads that have them
    barriers: Tuple[Barrier, ...] = ()                       # all of them, with what was done
    addresses: Tuple[Address, ...] = ()
    places: Tuple[PlacePoint, ...] = ()                      # for names on the map
    centres: Mapping[str, Tuple[LonLat, ...]] = field(default_factory=dict)    # middles of the places of a name in Road.filed
    ground: Ground = Ground()
    pois: PoisFound = PoisFound()
    notes: Mapping[str, int] = field(default_factory=dict)   # counts of what was not understood


# ------------------------------------------------------------------ elements
# The tags that a rule reads, here and in the modules that get them from here; with those of the table of points of interest, all of an address,
# and restrictions for certain hours. The others are dropped on reading. tests/test_osm_extract.py looks for keys that are missing.
TAGS_READ = frozenset((
    *AREA_KEYS, *CAR_KEYS, *HOURS, *LIMIT_KEYS, *RESTRICTION_KEYS, *CLOSED_DOWN, "admin_level", "area", "barrier", "basin", "bollard", "brand", "bridge",
    "contact:phone", "entrance", "except", "foot", "highway", "historic", "junction", "location", "locked", "maxwidth", "maxwidth:physical", "name",
    "oneway", "operator", "phone", "place", "population", "railway", "ref", "service", "shop", "tunnel", "type"))


def _read_of(table: Optional[PoiTable]) -> Callable[[str], bool]:
    """Whether a rule reads the tag with this key."""
    rules = [rule for c in table.categories for rule in (*c.tags, *(() if isinstance(c.national, bool) else c.national))] if table else []
    keys = TAGS_READ.union(*({rule.key, *(rule.with_ or ()), *(rule.unless or ())} for rule in rules))
    return lambda key: key in keys or key.startswith("addr:") or key.endswith(":conditional")


class _Positions(Mapping[int, LonLat]):
    """node -> (lon, lat), in 24 bytes a node where a dict has 180. First `add` all nodes, then `close`."""

    def __init__(self) -> None:
        self.ids, self.lon, self.lat = array("q"), array("d"), array("d")

    def add(self, node: int, lon: float, lat: float) -> None:
        self.ids.append(node)
        self.lon.append(lon)
        self.lat.append(lat)

    def close(self) -> None:
        """In the order of the ids; of a node that came twice the first one stays."""
        ids = self.ids
        if not all(map(lt, ids, islice(ids, 1, None))):
            order = sorted(range(len(ids)), key=ids.__getitem__)
            order = [k for before, k in zip([None, *order], order) if before is None or ids[before] != ids[k]]
            self.ids, self.lon, self.lat = (array(a.typecode, map(a.__getitem__, order)) for a in (ids, self.lon, self.lat))

    def _index(self, node: int) -> int:
        """-1 for a node that is not there."""
        k = bisect_left(self.ids, node)
        return k if k < len(self.ids) and self.ids[k] == node else -1

    def __contains__(self, node: object) -> bool:
        return self._index(node) >= 0

    def __getitem__(self, node: int) -> LonLat:
        k = self._index(node)
        if k < 0:
            raise KeyError(node)
        return self.lon[k], self.lat[k]

    def __iter__(self) -> Iterator[int]:
        return iter(self.ids)

    def __len__(self) -> int:
        return len(self.ids)

    def line(self, nodes: Iterable[int]) -> Optional[List[LonLat]]:
        """The positions of these nodes; None when one is missing. The nodes of a line often have ids that follow each other."""
        ids, lon, lat, size, k, points = self.ids, self.lon, self.lat, len(self.ids), -1, []
        for node in nodes:
            k += 1
            if k >= size or ids[k] != node:
                k = bisect_left(ids, node)
                if k == size or ids[k] != node:
                    return None
            points.append((lon[k], lat[k]))
        return points


class _Kept(dict):
    """key -> whether it is kept, asked once for each."""

    def __init__(self, read: Callable[[str], bool]):
        self.read = read

    def __missing__(self, key: str) -> bool:
        self[key] = self.read(key)
        return self[key]


class _Elements:
    """The elements by id. Where an object is in the answer twice, the two are put together. Of a node without tags only the position is kept."""

    def __init__(self, elements: Iterable[dict], read: Callable[[str], bool]):
        """`read` says which tags are kept, by the key."""
        self.by_type: Dict[str, Dict[int, dict]] = {"node": {}, "way": {}, "relation": {}}
        self.at = _Positions()
        share, kept = {}.setdefault, _Kept(read)
        for e in elements:
            if e["type"] == "node":
                self.at.add(e["id"], e["lon"], e["lat"])
                if "tags" not in e:
                    continue
            known = self.by_type.get(e["type"])
            if known is not None:
                e = self._lean(e, share, kept)
                known[e["id"]] = {**e, **known[e["id"]]} if e["id"] in known else e
        self.ways, self.relations = self.by_type["way"], self.by_type["relation"]
        self.at.close()
        self._tagged: Optional[List[dict]] = None
        give_back()

    @staticmethod
    def _lean(e: dict, share: Callable[[str, str], str], kept: Mapping[str, bool]) -> dict:
        """What the rules read of an element, in a third of the memory: a text that many of them have is there once, and the nodes of a way
        are an array."""
        e = {key: e[key] for key in ("type", "id", "nodes", "tags", "members", "geometry", "center") if key in e}
        e["type"] = share(e["type"], e["type"])
        if e.get("nodes"):
            e["nodes"] = array("q", e["nodes"])
        if e.get("tags"):
            e["tags"] = {share(key, key): share(value, value) for key, value in e["tags"].items() if kept[key]}
        return e

    def __iter__(self):
        """Nodes, ways, relations that have tags, each in the order of the ids. Most nodes have none."""
        if self._tagged is None:
            self._tagged = [e for of_kind in (self.tagged_nodes, self.ways.values(), self.relations.values())
                            for e in sorted((e for e in of_kind if e.get("tags")), key=lambda e: e["id"])]
        return iter(self._tagged)

    @cached_property
    def tagged_nodes(self) -> List[dict]:
        """The nodes that have tags, one in fifty, in the order of the answer."""
        return [e for e in self.by_type["node"].values() if e.get("tags")]

    def forget(self, wanted: Callable[[Tags], bool], kinds: Sequence[str] = ("node", "way")) -> None:
        """Drop the nodes and ways that nobody asks for any more: all but those with `wanted` tags and the member ways of relations. The
        positions stay."""
        members = {m["ref"] for r in self.relations.values() for m in r.get("members", ()) if m["type"] == "way"}
        for kind in kinds:
            self.by_type[kind] = {i: e for i, e in self.by_type[kind].items() if (kind == "way" and i in members) or wanted(_tags(e))}
        self.ways = self.by_type["way"]
        self._tagged = None
        self.__dict__.pop("tagged_nodes", None)

    def line(self, way: Optional[dict]) -> Optional[List[LonLat]]:
        """The points of a way or of a member with `geometry`; None when one is missing."""
        if way is None:
            return None
        if way.get("nodes"):
            return self.at.line(way["nodes"])
        points = [p and (p["lon"], p["lat"]) for p in way.get("geometry", ())]
        return points if points and None not in points else None

    def member_lines(self, relation: dict, inner: bool = False) -> List[Optional[List[LonLat]]]:
        """The lines of its outer (or inner) member ways; None for one that is not all there."""
        return [self.line(self.ways.get(m["ref"])) or self.line(m) for m in relation.get("members", ())
                if m["type"] == "way" and (m.get("role") == "inner") == inner]

    def position(self, e: dict) -> Optional[LonLat]:
        """A node; the label of a relation; else the middle of the box around an object, as `out center` gives it."""
        if e["type"] == "node":
            return self.at[e["id"]]
        label = next((m["ref"] for m in e.get("members", ()) if m["type"] == "node" and m.get("role") in ("label", "admin_centre")), None)
        if label is not None and label in self.at:
            return self.at[label]
        if "center" in e:
            return e["center"]["lon"], e["center"]["lat"]
        points = self.line(e) or [] if e["type"] == "way" else [p for line in self.member_lines(e) for p in line or ()]
        if not points:
            return None
        lon, lat = zip(*points)
        return (min(lon) + max(lon)) / 2, (min(lat) + max(lat)) / 2


class _Wanted:
    """Who asks for an object, by its tags. Members of relations are wanted whatever their tags are."""

    def __init__(self, table: Optional[PoiTable]):
        poi = may_be_poi(table) if table else lambda tags: False
        self.for_pois = lambda tags: tags.get("highway") in ROADS or "entrance" in tags or poi(tags)        # footpaths are most of the highways
        self.for_ground = lambda tags: (self.for_pois(tags) or tags.get("railway") in RAILWAYS or tags.get("waterway") in WATERWAYS
                                        or area_kind(tags) is not None)
        self.at_all = lambda tags: self.for_ground(tags) or any(key in tags for key in PLACED)


def _tags(e: dict) -> Tags:
    return e.get("tags") or {}


def _osm(e: dict) -> str:
    return e["type"][0] + str(e["id"])


# ------------------------------------------------------------------ roads
ROADS_OF_RELATIONS = ("restriction", "street", "associatedStreet")    # `type` of relations whose member ways are wanted as roads
ISLANDS = "pedestrian streets left out, that join no road of the map"


def _strays(data: _Elements, table: PoiTable) -> Set[int]:
    """The ways that lie away from all other roads and are members of a point of interest or of something historic. A park or a historic
    route comes with all its member ways, and some of those can be roads far beyond the area asked for: once 1,550 ways of the old
    Watling Street. Members of other relations, such as road routes and boundaries, are roads like any other."""
    members = {m["ref"] for r in data.relations.values() if not _tags(r).get("type", "").startswith(ROADS_OF_RELATIONS)
               and ("historic" in _tags(r) or poi_categories(_tags(r), table)) for m in r.get("members", ()) if m["type"] == "way"}
    lines = {i: line for i, w in data.ways.items() if for_cars(_tags(w)) for line in [data.line(w)] if line}
    members &= set(lines)
    others = [p for i, line in lines.items() if i not in members for p in line]
    if not members or not others:
        return set()
    (west, south), (east, north) = (tuple(map(f, zip(*others))) for f in (min, max))
    return {i for i in members if not any(west <= x <= east and south <= y <= north for x, y in lines[i])}


class NoRoads(ValueError):
    """There are no roads in the extract. For a part of a map, such as a piece of the sea, that need not be an error."""

    def __init__(self) -> None:
        super().__init__("there are no roads in the extract")


class _Roads(NamedTuple):
    graph: RoadGraph                   # not filed yet
    about: dict                        # the other fields of MapInput about roads
    before_walkways: Sequence[Road]    # the roads for cars before pedestrian streets cut them, and where that is: position -> node. With the
    cuts: Mapping[LonLat, int]         # table of the whole map both are empty


def _ways_for_cars(data: _Elements, strays: Collection[int]) -> Tuple[List[dict], Dict[int, dict]]:
    """(the ways for cars that the map gets, those of `strays` left out; the private lanes by id, of which it gets those that alone join a street to
    the rest)."""
    return ([w for w in data.ways.values() if for_cars(_tags(w)) and w["id"] not in strays],
            {i: w for i, w in data.ways.items() if private_lane(_tags(w)) and data.line(w)})


def _read_roads(data: _Elements, strays: Collection[int], tertiary: str, pedestrian: bool, notes: Counter, latitude: Optional[float]) -> _Roads:
    """The roads without the ways of `strays`."""
    ways, lanes = _ways_for_cars(data, strays)
    if not ways:
        raise NoRoads()
    if lanes:
        used = {r.way for r in _split_roads(data, ways + list(lanes.values()), lanes, latitude)[0] if r.connector}
        ways += [w for i, w in lanes.items() if i in used]
    return _marked_roads(data, ways, lanes, tertiary, latitude, _walkways(data, pedestrian, notes), notes)


def _walkways(data: _Elements, pedestrian: bool, notes: Counter) -> List[dict]:
    """The ways of the pedestrian streets that go onto the map when they hang on a road."""
    on_foot = [w for w in data.ways.values() if _tags(w).get("highway") in WALKWAYS] if pedestrian else []
    squares = sum(_tags(w).get("area") == "yes" for w in on_foot)
    walkways = [w for w in on_foot if walkway(_tags(w))]
    notes["pedestrian squares left out"] += squares
    notes["private pedestrian streets left out"] += len(on_foot) - squares - len(walkways)
    return [w for w in walkways if len(set(w.get("nodes", ()))) > 1 and data.line(w)]


def _roads_of_a_part(data: _Elements, national: National, tertiary: str, pedestrian: bool, notes: Counter) -> _Roads:
    """The roads of a part of a map as the whole has them: which ways, in which pieces, with which marks and places, and what becomes of the
    barriers. Only the tertiary rule and the turn bans are left to do."""
    ways, lanes = _ways_for_cars(data, national.strays)
    ways += [lanes[i] for i in national.known(lanes)]
    if not ways:
        raise NoRoads()
    on_foot = _walkways(data, pedestrian, notes)
    joined = national.known([w["id"] for w in on_foot])
    notes[ISLANDS] += len(on_foot) - len(joined)
    roads, barriers = national.roads(ways, [w for w in on_foot if w["id"] in joined], data.at)
    return _with_bans(data, mark_minor(roads, tertiary), tertiary, barriers, Plane(national.latitude))


def _plane(roads: Sequence[Road], latitude: Optional[float]) -> Plane:
    """For distances on this map."""
    return Plane(_latitude(roads, latitude))


def _latitude(roads: Sequence[Road], latitude: Optional[float]) -> float:
    """The one given, by default that of the first road."""
    return roads[0].points[0][1] if latitude is None else latitude


def _split_roads(data: _Elements, ways: Sequence[dict], private: Collection[int], latitude: Optional[float]
                 ) -> Tuple[List[Road], dict, Dict[int, str], Plane]:
    """(the pieces of these ways with the connectors marked, the barriers on them, those that are not OPEN, the plane);
    the lanes of `private` become connectors only where no other lane joins a street."""
    of_node: Dict[int, List[int]] = defaultdict(list)
    for w in ways:
        for n in set(w.get("nodes", ())):
            of_node[n].append(w["id"])
    barriers = {n: (data.at[n], tags, of_node[n]) for e in data.tagged_nodes for n, tags in [(e["id"], _tags(e))] if "barrier" in tags and n in of_node}
    shut = {n: v for n, (_, tags, _) in barriers.items() for v in [verdict(tags)] if v != OPEN}
    vias = {m["ref"] for r in _restrictions(data) for m in r.get("members", ()) if m["type"] == "node" and m.get("role") == "via"}

    roads = split_ways(ways, data.at, set(shut) | vias & set(of_node))
    plane = _plane(roads, latitude)
    blocked = {n for n, v in shut.items() if v == BLOCKED}
    roads = mark_connectors(roads, blocked, plane, avoid=private)
    if any(w["id"] in private for w in ways):
        roads = mark_connectors(roads, blocked, plane)
    return roads, barriers, shut, plane


def _restrictions(data: _Elements) -> List[dict]:
    return [r for r in data.relations.values() if _tags(r).get("type", "").startswith("restriction")]


def _marked_roads(data: _Elements, ways: Sequence[dict], private: Collection[int], tertiary: str, latitude: Optional[float], walkways: Sequence[dict] = (),
                  notes: Optional[Counter] = None) -> _Roads:
    """The roads of these ways and `walkways`."""
    roads, barriers, shut, plane = _split_roads(data, ways, private, latitude)
    tags_of_way = {w["id"]: _tags(w) for w in ways}
    roads = mark_slips(mark_minor(roads, tertiary))
    roads = mark_restricted(roads, tags_of_way, shut)
    judged = judge_barriers(roads, barriers)
    before, cuts = roads, {}
    if walkways:                                                      # last, so that nothing above depends on them; bans name the pieces
        joined, cuts = find_walkways(roads, walkways, ways, data.at)
        roads = cut_at(roads, cuts) + joined
        notes[ISLANDS] += len({w["id"] for w in walkways} - {r.way for r in joined})
    return _with_bans(data, roads, tertiary, judged, plane)._replace(before_walkways=before, cuts=cuts)


def _with_bans(data: _Elements, roads: Sequence[Road], tertiary: str, judged: Sequence[Barrier], plane: Plane) -> _Roads:
    """These roads, which are final, with their turn bans and barriers."""
    bans, left_out = read_bans(_restrictions(data), roads, plane)
    return _Roads(RoadGraph(tuple(roads)), dict(tertiary=tertiary, rules=tuple(bans), rules_left_out=tuple(left_out), barriers=tuple(judged),
                                                closed={b.node: b.position for b in judged if b.closed}), (), {})


# ------------------------------------------------------------------ ground
def area_kind(tags: Tags) -> Optional[str]:
    """What an area is on the map; None for what is not drawn."""
    if tags.get("location") == "underground":
        return None
    found = [AREA_KINDS[k, tags[k]] for k in AREA_KEYS if (k, tags.get(k)) in AREA_KINDS]
    return next((k for k in found if k in BEFORE_OTHERS), found[0] if found else None)


def _read_areas(data: _Elements, plane: Plane, notes: Counter) -> Tuple[List[Area], List[Tuple[int, str]]]:
    areas: List[Area] = []
    faults: List[Tuple[int, str]] = []
    in_relation = set()

    def size(ring: Sequence[LonLat]) -> float:
        return signed_area([plane(p) for p in ring])

    def add(e: dict, kind: str, outer: Sequence[LonLat], holes: Sequence[Sequence[LonLat]]) -> None:
        sizes = {id(ring): size(ring) for ring in (outer, *holes)}

        def turned(ring, sign):
            return Points(ring if sizes[id(ring)] * sign > 0 else ring[::-1])
        total = abs(sizes[id(outer)]) - sum(abs(sizes[id(h)]) for h in holes)
        if total <= 0:                                                # a ring that crosses itself, or has holes larger than itself
            notes["areas left out, whose outline has no size"] += 1
        else:
            areas.append(Area(_osm(e), kind, _tags(e).get("name"), turned(outer, 1), tuple(turned(h, -1) for h in holes), total,
                              _tags(e)))

    for rel in sorted(data.relations.values(), key=lambda r: r["id"]):
        kind = area_kind(_tags(rel))
        if _tags(rel).get("type") != "multipolygon" or kind is None:
            continue
        rings = {}
        for inner in (False, True):
            lines = data.member_lines(rel, inner)
            rings[inner], loose = join_rings(line for line in lines if line)
            if None in lines:
                faults.append((rel["id"], f"{lines.count(None)} ways are not in the extract"))
            if loose:
                faults.append((rel["id"], f"{loose} ways do not close a ring"))
        # an outer way that has the tag of the relation too is the same area
        in_relation |= {m["ref"] for m in rel.get("members", ()) if m["type"] == "way" and m.get("role") != "inner"
                        and area_kind(_tags(data.ways.get(m["ref"], {}))) == kind}
        holes: Dict[int, List[List[LonLat]]] = defaultdict(list)
        outlines = [Outline([outer]) for outer in rings[False]] if rings[True] else []
        for ring in rings[True]:
            # a hole can touch the outer ring: most of its corners and of the middles of its sides count
            points = [*ring, *(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2) for a, b in zip(ring, [*ring[1:], ring[0]]))]
            xs, ys = zip(*ring)
            west, south, east, north = min(xs), min(ys), max(xs), max(ys)
            near = [(i, o) for i, o in enumerate(outlines) if o.box[0] <= east and west <= o.box[2] and o.box[1] <= north and south <= o.box[3]]
            around = [i for i, o in near if 2 * sum(map(o.holds, points)) >= len(points)]
            if around:
                holes[min(around, key=lambda i: abs(size(rings[False][i])))].append(ring)
            else:
                faults.append((rel["id"], "a hole lies in no outer ring"))
        for i, outer in enumerate(rings[False]):
            add(rel, kind, outer, holes[i])
    for way in sorted(data.ways.values(), key=lambda w: w["id"]):
        kind = area_kind(_tags(way))
        if kind is None or way["id"] in in_relation or _tags(way).get("area") == "no":
            continue
        line = data.line(way)
        if line and len(line) > 3 and line[0] == line[-1]:
            add(way, kind, line[:-1], ())
    return areas, faults


def _read_lines(data: _Elements) -> List[MapLine]:
    """Railways without sidings, yards and crossovers; rivers, canals and streams. Ways that follow each other are one line;
    parallel tracks are not put together."""
    groups: Dict[Tuple[str, Optional[str], bool], List[List[LonLat]]] = defaultdict(list)
    for way in sorted(data.ways.values(), key=lambda w: w["id"]):
        tags = _tags(way)
        if tags.get("railway") in RAILWAYS and "service" not in tags:
            kind = tags["railway"]
        else:
            kind = WATERWAYS.get(tags.get("waterway", ""))
        line = data.line(way) if kind else None
        if line and len(line) > 1:
            groups[kind, tags.get("name"), tags.get("tunnel", "no") != "no"].append(line)
    out = []
    for (kind, name, tunnel), lines in groups.items():
        meet = Counter(p for line in lines for p in (line[0], line[-1]))
        follows = {line[0]: k for k, line in enumerate(lines) if meet[line[0]] == 2}
        previous = {follows[line[-1]] for k, line in enumerate(lines) if follows.get(line[-1], k) != k}
        done = set()
        for first in [k for k in range(len(lines)) if k not in previous] + list(range(len(lines))):   # then closed rings
            if first in done:
                continue
            done.add(first)
            points = list(lines[first])
            while follows.get(points[-1], first) not in done:
                k = follows[points[-1]]
                done.add(k)
                points += lines[k][1:]
            out.append(MapLine(kind, name, tunnel, Points(points)))
    return out


# ------------------------------------------------------------------ places and addresses
def _read_places(data: _Elements) -> Tuple[List[PlacePoint], List[Boundary]]:
    places, boundaries = [], []
    for e in data:
        tags = _tags(e)
        kind, name = tags.get("place"), tags.get("name")
        if not name:
            continue
        if kind in MAP_KINDS:
            position = data.position(e)
            if position:
                population = re.sub(r"\D", "", tags.get("population", ""))
                places.append(PlacePoint(_osm(e), kind, name, position, int(population or 0)))
        level = tags.get("admin_level") if tags.get("boundary") == "administrative" else None
        if e["type"] != "node" and (kind in KINDS or level in REGION_LEVELS):
            lines = [data.line(e)] if e["type"] == "way" else data.member_lines(e)
            rings, loose = join_rings(line for line in lines if line)
            if rings and not loose and None not in lines:
                boundaries.append(Boundary(kind if kind in KINDS else level, name, tuple(map(tuple, rings))))
    nodes = {(p.name, p.kind) for p in places if p.osm[0] == "n"}
    return [p for p in places if p.osm[0] == "n" or (p.name, p.kind) not in nodes], boundaries   # not a place and its area


def _read_addresses(data: _Elements, plane: Plane, notes: Counter) -> Tuple[List[Address], List[CityAddress]]:
    street_of = {(m["type"], m["ref"]): _tags(r)["name"] for r in data.relations.values()
                 if _tags(r).get("type") in ("associatedStreet", "street") and "name" in _tags(r)
                 for m in r.get("members", ()) if m.get("role") in ("house", "address")}
    addresses: List[Address] = []
    cities: List[CityAddress] = []
    for e in data:
        tags = _tags(e)
        text, city = tags.get("addr:housenumber"), tags.get("addr:city", "").strip()
        position = data.position(e) if text or city else None
        if position is None:
            continue
        street = tags.get("addr:street") or street_of.get((e["type"], e["id"])) or tags.get("addr:place") or ""
        if city:
            cities.append(CityAddress(position, city, tags.get("addr:postcode", ""), street))
        if text and not street:
            notes["addresses without a street"] += 1
        elif text:
            found = numbered(_osm(e), street, text, position)
            notes["addresses without a number in the text"] += not found
            addresses += found
    at_node = {a.osm: a for a in addresses if a.osm[0] == "n"}
    for way in data.ways.values():
        rule, line = _tags(way).get("addr:interpolation"), data.line(way)
        if rule and line and way.get("nodes"):
            first, last = (at_node.get(f"n{way['nodes'][k]}") for k in (0, -1))
            if first and last:
                addresses += interpolated(_osm(way), rule, first, last, line, plane)
    return sorted(set(addresses)), cities


# ------------------------------------------------------------------ points of interest
def _read_pois(data: _Elements, roads: Sequence[Road], places: Sequence[PlacePoint], table: PoiTable, plane: Plane,
               strays: Collection[int]) -> PoisFound:
    def objects() -> Iterator[PoiObject]:                             # one at a time: `find_pois` keeps what it needs of them
        for e in data:
            position = data.position(e) if poi_categories(_tags(e), table) else None
            if position is None:
                continue
            ways = [e] if e["type"] == "way" else [data.ways.get(m["ref"], m) for m in e.get("members", ())
                                                   if m["type"] == "way" and m.get("role") != "inner"]
            lines = [(line, way.get("nodes", ())) for way in ways for line in [data.line(way)] if line]
            yield PoiObject(_osm(e), _tags(e), position, tuple(lines))

    ways = {i: w["nodes"] for i, w in data.ways.items() if w.get("nodes") and i not in strays
            and _tags(w).get("highway") in CLASSES and _tags(w).get("area") != "yes"}
    ways.update((r.way, data.ways[r.way]["nodes"]) for r in roads if r.on_foot)
    doors = {e["id"] for e in data.tagged_nodes if _tags(e).get("entrance") == "main"}
    return find_pois(objects(), roads, ways, data.at, doors, places, table, plane)


# ------------------------------------------------------------------ all of it
class _Net(NamedTuple):
    """The first half of the work: everything about roads but the places they are filed under, and what the second half needs."""
    data: _Elements
    wanted: _Wanted
    notes: Counter
    strays: Collection[int]
    graph: RoadGraph                   # this and the next three as in _Roads
    about_roads: dict
    before_walkways: Sequence[Road]
    cuts: Mapping[LonLat, int]
    latitude: float
    plane: Plane
    places: List[PlacePoint]
    boundaries: List[Boundary]
    addresses: List[Address]
    cities: List[CityAddress]


def _read_net(elements: Iterable[dict], poi_table: Optional[PoiTable], tertiary: str, pedestrian: bool, latitude: Optional[float],
              national: Optional[National] = None) -> _Net:
    """The options are those of `read_extract`."""
    stage("elements by id")
    data = _Elements(elements, _read_of(poi_table))
    notes: Counter = Counter()
    notes["ways without all nodes"] = sum(data.line(w) is None for w in data.ways.values())
    wanted = _Wanted(poi_table)
    data.forget(wanted.at_all, ("way",))
    if national:
        strays = national.strays.intersection(data.ways)
    else:
        strays = _strays(data, poi_table) if poi_table else set()
    notes["roads far from all others left out, that only came as parts of a point of interest or a historic route"] = len(strays)
    stage("roads, barriers, turn restrictions")
    if national:
        latitude = national.latitude
        roads = _roads_of_a_part(data, national, tertiary, pedestrian, notes)
    else:
        roads = _read_roads(data, strays, tertiary, pedestrian, notes, latitude)
    plane = _plane(roads.graph.roads, latitude)
    stage("places and addresses")
    places, boundaries = _read_places(data)
    addresses, cities = _read_addresses(data, plane, notes)
    data.forget(wanted.for_ground)
    return _Net(data, wanted, notes, strays, *roads, _latitude(roads.graph.roads, latitude), plane, places, boundaries, addresses, cities)


def _file_net(net: _Net) -> Dict[int, Optional[Filed]]:
    """The places of the roads on the map, by index."""
    mapped = [i for i, r in enumerate(net.graph.roads) if r.on_map]
    return dict(zip(mapped, file_roads([net.graph.roads[i] for i in mapped], Gazetteer(net.places, net.boundaries, net.cities, net.plane))))


def _with_filed(net: _Net, filed: Mapping[int, Optional[Filed]]) -> RoadGraph:
    return RoadGraph(tuple(with_places(net.graph.roads, filed))) if any(filed.values()) else net.graph


def read_extract(elements: Iterable[dict], poi_table: Optional[PoiTable] = None, tertiary: str = ALL, pedestrian: bool = True,
                 jobs: int = 1, latitude: Optional[float] = None, national: Optional[National] = None, ground: bool = True) -> MapInput:
    """The `elements` of an Overpass answer, in any order, as the input of the map. It has points of interest only when `poi_table`
    says which; then roads far away that only came with one of these are left out, and counted in `notes`. `tertiary` is the rule
    for the tertiary roads, one of `rules.TERTIARY_RULES`. Without `pedestrian` the map has no pedestrian streets. With `jobs` above 1 the towns
    of the roads are searched in a process of its own.

    Distances are measured by the length of a degree at `latitude`. It is that of the first road when none is given; whoever reads a map in parts
    gives the same one for all of them.

    `national` is the table of a map that these elements are a part of, made with the same options (`national.make_national`): the roads then are
    those of that map, with its marks and places, and so are `barriers` and `closed` at them, its points of interest on these roads, all its `places`
    and `centres`, and the latitude, so none can be given. What `pois` says besides, which were left out and why, is about the whole map. ValueError
    when the part has a road that the whole has not, or has otherwise, and NoRoads when it has none.

    Without `ground` the areas, railways and rivers are not looked at, for whoever wants the streets only."""
    if national:
        if latitude is not None:
            raise ValueError("a part of a map is measured by the latitude in the table of the whole map: none can be given")
        national.refuse_other(tertiary, pedestrian, poi_table is not None)
    net = _read_net(elements, poi_table, tertiary, pedestrian, latitude, national)
    data, notes, plane, graph, places = net.data, net.notes, net.plane, net.graph, net.places
    stage("towns of the roads")
    filing = Aside(lambda: _file_net(net)) if jobs > 1 and can_share() and not national else None
    try:
        filed = None if filing or national else _file_net(net)
        stage("areas")
        areas, faults = _read_areas(data, plane, notes) if ground else ((), ())
        lines = _read_lines(data) if ground else ()
        if not national:
            graph = _with_filed(net, filing.result() if filing else filed)
    finally:
        if filing:
            filing.stop()
    net = net._replace(graph=graph, before_walkways=())               # the roads that are not filed are not needed any more
    stage("points of interest")
    if national:
        places, pois = national.places, national.pois_on(graph.roads)
    else:
        data.forget(net.wanted.for_pois)
        pois = _read_pois(data, graph.roads, places, poi_table, plane, net.strays) if poi_table else PoisFound()
    return MapInput(graph=graph, **net.about_roads, addresses=tuple(net.addresses), places=tuple(places), centres=centres(places),
                    ground=Ground(tuple(areas), tuple(lines), tuple(faults)), pois=pois,
                    notes=dict(+notes))


def leave_out(data: MapInput, features: Collection[str]) -> MapInput:
    """The input without these features of a map: "towns", "numbers", "restrictions", "barriers", "ground", "pois". "coarse" is no part of it, and "pedestrian" is for
    `read_extract`. The roads and their order stay, since the turn restrictions count on it."""
    def roads(**changes) -> RoadGraph:
        return RoadGraph(tuple(replace(r, **changes) for r in data.graph.roads))

    if "towns" in features:
        data = replace(data, graph=roads(filed=None), centres={})
    if "numbers" in features:
        data = replace(data, addresses=())
    if "restrictions" in features:
        data = replace(data, rules=(), rules_left_out=())
    if "barriers" in features:
        data = replace(data, graph=roads(restricted=False), closed={}, barriers=())
    if "ground" in features:
        data = replace(data, ground=Ground())
    if "pois" in features:
        data = replace(data, pois=PoisFound())
    return data
