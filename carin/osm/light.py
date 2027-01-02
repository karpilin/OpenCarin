"""The table of a whole country (national.py), made of a file in PBF without the map in memory.

    national_of_file("country.osm.pbf", (west, south, east, north), read_poi_table(), scratch="work/national").save("work/national")

It is the table that `make_national(pbf_elements(...), ...)` makes, the same in every byte of its files, and takes far less memory: `make_national` has every
object of the map as a dict, and every piece of road as a `Road`. Here

- the file is read in passes, and of every object only what the table needs is kept: of a road its nodes and what `graph.same_along` says, of an address where it is
  and which town it names, of a park nothing. What grows with the map goes into arrays, those while the file is read into a folder for it;
- a piece of road is two places in the line of its way, and becomes a `Piece`, which has the tags and no points, or a `Road` only when somebody asks for it.

The rules are not here. What is a road, which lane is a connector, what closes, which town a road is in and at which street a shop lies is decided by the functions
that read any other map (rules.py, places.py, pois.py, walkways.py), and which objects are taken by `pbf.Asked`. What is written here a second time is how they are put
together, and it has to follow: `_File` what `pbf.pbf_elements` and the first half of `extract._read_net` do, `Ways.pieces` `graph.split_ways`, `_marked`
`extract._read_roads` and `_marked_roads`, `_StreetsOfArrays` the beginning of `pois._Streets`. tests/test_osm_light.py compares the two tables on invented maps.

Needs the packages osmium and numpy. Data from OpenStreetMap is (c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright.
"""
from __future__ import annotations

import heapq
import math
import pickle
import tempfile
from array import array
from bisect import bisect_left
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable, Collection, Dict, Iterable, Iterator, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

import numpy

from .extract import (AREA_KEYS, ISLANDS, PLACED, ROADS_OF_RELATIONS, NoRoads, _Kept, _read_of)
from .graph import CLASSES, WALKWAYS, Filed, LonLat, Plane, Points, Road, RoadRecord, Tags, give_back, same_along, walkway
from .national import CONNECTOR, PIECE, RESTRICTED, SLIP, TRUNKS, National, _packed
from .numbers import XY, numbered, spelling
from .pbf import NOWHERE, ON_A_ROAD, UNITS, UP_TO_FAR, WITH_NODES, Asked, _meets, boxes_around, osmium_for, positions, unsorted, whole_around
from .places import KINDS, MAP_KINDS, REGION_LEVELS, Boundary, CityAddress, Gazetteer, PlacePoint, find_places, halfway, join_rings, population_of, without_areas_of_nodes
from .pois import MOTORWAYS, PoiObject, PoisFound, PoiTable, _Shape, _Streets, find_pois, poi_categories
from .rules import (ALL, BLOCKED, CAR_KEYS, OPEN, find_connectors, find_minor, find_restricted, find_slips, for_cars, judge_barriers, private_lane, read_bans,
                    restricted_way, verdict)
from .timing import stage
from .walkways import find_walkways

PORTION = 1 << 20                      # numbers, or bytes, that wait in memory until they are written away
CARS, LANE, FOOT, WALK, ROAD, PERMIT, WHOLE = (1 << k for k in range(7))      # of a way: for_cars, private_lane, for people on foot, that is a `walkway`, has a
                                       # road that a point of interest can lie at, restricted_way, all its nodes are in the file
BARRIER_KEYS = (*CAR_KEYS, "barrier", "locked", "bollard", "maxwidth", "maxwidth:physical")          # what `rules.verdict` reads
RELATIONS_AT_A_TIME = 10_000           # turn restrictions
SQUARE = 100_000                       # units of pbf.UNITS, 0.01 degrees: the squares of `squares_with_roads`
TYPES = ("node", "way", "relation")


def _array(numbers: numpy.ndarray, kind: str) -> array:
    """For one number at a time an array of Python's own is several times as fast."""
    out = array(kind)
    out.frombytes(numbers.astype(kind, copy=False).tobytes())
    return out


class _Column:
    """Numbers that are written one after the other and read back all at once."""

    def __init__(self, folder: Path, kind: str):
        self.part, self.file = array(kind), tempfile.TemporaryFile(dir=folder)

    def add(self, *values) -> None:
        self.extend(values)

    def extend(self, values: Iterable) -> None:
        self.part.extend(values)
        if len(self.part) >= PORTION:
            self._away()

    def _away(self) -> None:
        self.part.tofile(self.file)
        del self.part[:]

    def take(self) -> numpy.ndarray:
        """All of them, once: the file is gone then."""
        self._away()
        self.file.seek(0)
        with self.file:
            return numpy.fromfile(self.file, self.part.typecode)


class _Objects:
    """The same for objects of any kind, which come back one at a time."""

    def __init__(self, folder: Path):
        self.file, self.keys = tempfile.TemporaryFile(dir=folder), array("q")

    def add(self, key: Tuple[int, int], thing: object) -> None:
        self.keys.extend((*key, self.file.tell()))
        pickle.dump(thing, self.file, 5)

    def __iter__(self) -> Iterator[object]:
        """In the order of the keys."""
        kind, i, at = numpy.frombuffer(self.keys, "i8").reshape(-1, 3).T
        with self.file:
            for at in at[numpy.lexsort((i, kind))].tolist():
                self.file.seek(at)
                yield pickle.load(self.file)


# ------------------------------------------------------------------ the file
class Cities(Iterable):
    """The addresses that name a town, in arrays."""

    def __init__(self, x: numpy.ndarray, y: numpy.ndarray, city: numpy.ndarray, postcode: numpy.ndarray, street: numpy.ndarray, texts: Sequence[str]):
        self.columns, self.texts = (x, y, city, postcode, street), texts

    def __len__(self) -> int:
        return len(self.columns[0])

    def __iter__(self) -> Iterator[CityAddress]:
        texts = self.texts
        for first in range(0, len(self), PORTION):
            for x, y, city, postcode, street in zip(*(column[first:first + PORTION].tolist() for column in self.columns)):
                yield CityAddress((x, y), texts[city], texts[postcode], texts[street])


class _File:
    """What the table needs of a file. Objects come in the order of their passes, so everything is kept with its type and id, by which it is sorted at the end."""

    def __init__(self, path: Union[str, Path], box: Tuple[float, float, float, float], table: Optional[PoiTable], pedestrian: bool, folder: Path):
        self.path, self.table, self.pedestrian = path, table, pedestrian
        self.near, self.far = boxes_around(box)
        self.asked, self.kept, self.share = Asked(table), _Kept(_read_of(table)), {}.setdefault
        column = lambda kind: _Column(folder, kind)
        self.way, self.size, self.kind, self.same = column("q"), column("i"), column("B"), column("i")
        self.refs, self.x, self.y = column("q"), column("i"), column("i")
        self.alike: Dict[tuple, int] = {}                              # what `same_along` says of a way, without the way itself -> its number in `same`
        self.barrier, self.barrier_x, self.barrier_y, self.barrier_tags = column("q"), column("i"), column("i"), column("i")
        self.barrier_kinds: Dict[tuple, int] = {}
        self.city_of, self.city_x, self.city_y, self.city, self.postcode, self.street = column("q"), column("d"), column("d"), column("i"), column("i"), column("i")
        self.texts: Dict[str, int] = {}
        self.objects = _Objects(folder)                                # those that can be a point of interest
        self.doors: Set[int] = set()
        self.places: List[Tuple[Tuple[int, int], PlacePoint]] = []
        self.boundaries: List[Tuple[Tuple[int, int], Boundary]] = []
        self.late: List[Tuple[Tuple[int, int], Tags, LonLat]] = []     # addresses without a street, until the relations are known
        self.houses: Set[Tuple[int, int]] = set()                      # members of relations that name a street, by type and id
        self.notes: Counter = Counter()
        self.streetless, self.numberless = [0, None], [0, None]        # how many addresses, and the first
        self.restrictions: List[dict] = []
        self.historic: List[dict] = []                                 # relations that are a point of interest or historic, whose ways can be strays
        self._read()

    # -------------------------------------------------------------- passes
    def _read(self) -> None:
        osmium = osmium_for(self.path)
        NODE, WAY, RELATION = osmium.osm.NODE, osmium.osm.WAY, osmium.osm.RELATION
        file = osmium.io.File(str(self.path), "pbf")
        at = positions(osmium)                                         # the largest thing here
        placed = osmium.NodeLocationsForWays(at)
        placed.ignore_errors()
        try:
            stage("relations of the file")
            relations = self._relations(osmium.FileProcessor(file, RELATION))
            stage("nodes and ways of the file")
            self._nodes_and_ways(osmium, osmium.FileProcessor(file, NODE | WAY).with_locations(at), relations)
            stage("members of relations")
            members = {ref for _, _, found in relations for of, ref, _ in found if of == "w"}
            seen = self._seen(osmium.FileProcessor(file, WAY).with_filter(osmium.filter.IdFilter(members)).with_filter(placed)) if members else {}
            self._taken_relations(osmium, at, relations, seen, lambda ids: osmium.FileProcessor(file, WAY).with_filter(osmium.filter.IdFilter(ids)).with_filter(placed))
        except RuntimeError as e:                                      # what osmium says of a file that is none
            raise ValueError(f"{self.path}: {e}")
        finally:
            at.clear()
        self.share = None                                              # the texts of all tags
        self.houses.clear()
        self.late.clear()

    def _lean(self, tags: Mapping[str, str]) -> Tags:
        share = self.share
        return {share(key, key): share(value, value) for key, value in tags.items() if self.kept[key]}

    def _relations(self, found) -> List[Tuple[int, Tags, List[Tuple[str, int, str]]]]:
        """The relations that are taken when they have a member in the right place."""
        out, share = [], self.share
        last = 0
        for o in found:
            if o.id <= last:
                raise unsorted(self.path)
            last, tags = o.id, dict(o.tags)
            if self.asked.relation(tags) is None:
                continue
            members = [(share(m.type, m.type), m.ref, share(m.role, m.role)) for m in o.members]
            out.append((o.id, self._lean(tags), members))
            if tags.get("type") in ("associatedStreet", "street") and "name" in tags:
                self.houses.update(("nwr".index(of), ref) for of, ref, role in members if role in ("house", "address"))
        return out

    def _nodes_and_ways(self, osmium, found, relations) -> None:
        """The first look at them: nodes in the box, and ways by their own tags."""
        asked, near, far = self.asked, self.near, self.far
        rules = [rule for c in self.table.categories for rule in c.tags] if self.table else []
        always = {"highway", "entrance", "railway", "waterway", "barrier", *AREA_KEYS, *PLACED, *WITH_NODES, *(rule.key for rule in rules if "*" in rule.values)}
        rare: Dict[str, Set[str]] = defaultdict(set)                   # a key such as `building`, that most have with a value nobody asks for
        for rule in rules:
            if rule.key not in always:
                rare[rule.key] |= rule.values
        labels = {ref for _, _, members in relations for of, ref, role in members if of == "n" and role in ("label", "admin_centre")}
        self.labels: Dict[int, LonLat] = {}                            # those that are there: the node comes with a tag of its own or with a way
        self.outside: Dict[int, Tuple[int, int, Tags]] = {}            # nodes beyond the box that are taken when a way has them
        self.waiting = labels                                          # nodes for which every way is looked through
        last, with_nodes = (0, 0), frozenset(WITH_NODES)
        for o in found.with_filter(osmium.filter.KeyFilter(*always, *rare)):
            is_way = o.is_way()
            if (is_way, o.id) <= last:
                raise unsorted(self.path)
            last = is_way, o.id
            tags = dict(o.tags)
            if always.isdisjoint(tags) and not any(tags[key] in rare[key] for key in rare.keys() & tags.keys()):
                continue
            if not is_way:
                if asked.node(tags):
                    x, y = o.location.x, o.location.y
                    box = far if "place" in tags else near
                    if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                        self._node(o.id, x, y, self._lean(tags))
                    else:
                        self.outside[o.id] = x, y, self._lean(tags)
                        self.waiting.add(o.id)
            elif self._on_the_table(tags):
                refs, xs, ys = self._line(o)
                if xs and _meets(xs, ys, far):
                    in_box = _meets(xs, ys, near)
                    if (in_box and asked.at_all(tags)) or "place" in tags:
                        self._way(o.id, tags, refs, xs, ys)
                    elif in_box and not with_nodes.isdisjoint(tags):
                        self._on_it(refs, xs, ys, False)
            else:                                                      # of the ground: nothing but what lies on it, and whether it is whole
                if self.waiting and not self.waiting.isdisjoint([n.ref for n in o.nodes]):
                    refs, xs, ys = self._line(o)
                    given = asked.at_all(tags)
                    if (given or not with_nodes.isdisjoint(tags)) and _meets(xs, ys, near):
                        self._on_it(refs, xs, ys, given)
                try:
                    osmium.geom.haversine_distance(o.nodes)
                except osmium.InvalidLocationError:
                    refs, xs, ys = self._line(o)
                    self.notes["ways without all nodes"] += asked.at_all(tags) and _meets(xs, ys, near)

    def _on_the_table(self, tags: Tags) -> bool:
        """Whether the table needs anything of a way with these tags but for its nodes."""
        return ("highway" in tags or "place" in tags or tags.get("boundary") == "administrative" or self.asked.address(tags)
                or bool(self.table and poi_categories(tags, self.table)))

    @staticmethod
    def _line(o) -> Tuple[List[int], List[int], List[int]]:
        nodes = list(o.nodes)
        return [n.ref for n in nodes], [n.x for n in nodes], [n.y for n in nodes]

    def _seen(self, found) -> Dict[int, int]:
        """Of the member ways of relations: 1 up to PLACES_AROUND from the box, 2 in the box, 4 a road in it, 8 taken for its own tags."""
        out = {}
        for o in found:
            _, xs, ys = self._line(o)
            if xs and _meets(xs, ys, self.far):
                tags, in_box = dict(o.tags), _meets(xs, ys, self.near)
                out[o.id] = 1 | 2 * in_box | 4 * (in_box and "highway" in tags) | 8 * ((in_box and self.asked.at_all(tags)) or "place" in tags)
        return out

    def _taken_relations(self, osmium, at, relations, seen: Mapping[int, int], ways_with: Callable) -> None:
        """Which relations are taken, and with them the ways that are only there for one."""
        asked = self.asked

        def touches(members, of_way: int, box) -> bool:
            if any(of == "w" and seen.get(ref, 0) & of_way for of, ref, _ in members):
                return True
            return box is not None and any(of == "n" and inside(ref, box) for of, ref, _ in members)

        def inside(node: int, box) -> bool:
            try:
                place = at.get(node)
            except KeyError:
                return False
            return box[0] <= place.x <= box[2] and box[1] <= place.y <= box[3]

        taken, counties, missing = [], [], set()
        for one in relations:
            _, tags, members = one
            where = asked.relation(tags)
            if touches(members, 4, None) if where == ON_A_ROAD else touches(members, 1, self.far) if where == UP_TO_FAR else touches(members, 2, self.near):
                taken.append(one)
                if asked.with_all_ways(tags):
                    missing.update(ref for of, ref, _ in members if of == "w" and not seen.get(ref, 0) & 8)
            elif asked.county(tags):
                counties.append(one)
        rim = {ref for _, _, members in counties for of, ref, _ in members if of == "w"}
        drawn = {ref for _, tags, members in taken if self._with_lines(tags) for of, ref, role in members if of == "w" and role != "inner"}
        lines: Dict[int, tuple] = {}
        wanted = missing | rim | drawn
        for o in ways_with(wanted) if wanted else ():
            refs, xs, ys = self._line(o)
            if o.id in missing:
                self._way(o.id, dict(o.tags), refs, xs, ys)
            if o.id in rim or (o.id in drawn and (o.id in missing or seen.get(o.id, 0) & 8)):
                lines[o.id] = array("q", refs), array("i", xs), array("i", ys), dict(o.tags) if o.id in rim else None
        given = missing | {ref for ref, bits in seen.items() if bits & 8}
        for county in counties:
            outer = [ref for of, ref, role in county[2] if of == "w" and role != "inner"]
            if whole_around([[None if x == NOWHERE else (x, y) for x, y in zip(*lines[ref][1:3])] if ref in lines else [None] for ref in outer], self.near):
                taken.append(county)
                for of, ref, _ in county[2]:
                    if of == "w" and ref in lines and ref not in given:
                        given.add(ref)
                        refs, xs, ys, tags = lines[ref]
                        self._way(ref, tags, refs.tolist(), xs.tolist(), ys.tolist())
        street_of = {("nwr".index(of), ref): tags["name"] for _, tags, members in taken if tags.get("type") in ("associatedStreet", "street") and "name" in tags
                     for of, ref, role in members if role in ("house", "address")}
        for i, tags, members in taken:
            self._relation(i, tags, members, {ref: lines[ref] for of, ref, _ in members if of == "w" and ref in given and ref in lines})
        for key, tags, position in self.late:
            self._address(key, tags, position, street_of.get(key))

    def _with_lines(self, tags: Tags) -> bool:
        """Whether it matters where a relation lies."""
        return "place" in tags or self.asked.county(tags) or self.asked.address(tags) or bool(self.table and poi_categories(tags, self.table))

    # -------------------------------------------------------------- objects that are taken
    def _node(self, i: int, x: int, y: int, tags: Tags) -> None:
        position = x / UNITS, y / UNITS
        if i in self.waiting:
            self.waiting.discard(i)
            self.labels[i] = position
        if "barrier" in tags:
            kind = tuple((key, tags[key]) for key in BARRIER_KEYS if key in tags)
            self.barrier.add(i)
            self.barrier_x.add(x)
            self.barrier_y.add(y)
            self.barrier_tags.add(self.barrier_kinds.setdefault(kind, len(self.barrier_kinds)))
        if tags.get("entrance") == "main":
            self.doors.add(i)
        self._anything((0, i), tags, lambda: position, ())

    def _on_it(self, refs: List[int], xs: List[int], ys: List[int], given: bool) -> None:
        """What lies on a way: nodes with tags beyond the box; when the way is `given` itself, the labels of relations too."""
        for i in self.waiting.intersection(refs):
            k = refs.index(i)
            if i in self.outside:
                self._node(i, *self.outside.pop(i))
            elif given and xs[k] != NOWHERE:
                self.labels[i] = xs[k] / UNITS, ys[k] / UNITS
                self.waiting.discard(i)

    def _way(self, i: int, tags: Mapping[str, str], refs: List[int], xs: List[int], ys: List[int]) -> None:
        self._on_it(refs, xs, ys, True)
        whole = NOWHERE not in xs
        self.notes["ways without all nodes"] += not whole
        if not xs:
            return
        tags = self._lean(tags)
        cars, lane, foot, road = for_cars(tags), private_lane(tags), tags.get("highway") in WALKWAYS, tags.get("highway") in CLASSES and tags.get("area") != "yes"
        if foot and self.pedestrian:
            square = tags.get("area") == "yes"
            self.notes["pedestrian squares left out"] += square
            self.notes["private pedestrian streets left out"] += not square and not walkway(tags)
        if cars or lane or foot or road:
            same = tuple(same_along(i, tags).values())[1:]
            self.way.add(i)
            self.size.add(len(refs))
            self.kind.add(CARS * cars | LANE * lane | FOOT * foot | WALK * (foot and walkway(tags)) | ROAD * road | PERMIT * restricted_way(tags) | WHOLE * whole)
            self.same.add(self.alike.setdefault(same, len(self.alike)))
            self.refs.extend(refs)
            self.x.extend(xs)
            self.y.extend(ys)
        middle = lambda: ((min(xs) / UNITS + max(xs) / UNITS) / 2, (min(ys) / UNITS + max(ys) / UNITS) / 2) if whole else None
        self._anything((1, i), tags, middle, [(refs, xs, ys)])

    def _relation(self, i: int, tags: Tags, members: List[Tuple[str, int, str]], lines: Mapping[int, tuple]) -> None:
        if tags.get("type", "").startswith("restriction"):
            names = dict(zip("nwr", TYPES))
            self.restrictions.append({"id": i, "tags": tags, "members": [{"type": names[of], "ref": ref, "role": role} for of, ref, role in members]})
        outer = [lines.get(ref) for of, ref, role in members if of == "w" and role != "inner"]
        if not tags.get("type", "").startswith(ROADS_OF_RELATIONS) and ("historic" in tags or (self.table and poi_categories(tags, self.table))):
            self.historic.append([ref for of, ref, _ in members if of == "w"])
        label = next((ref for of, ref, role in members if of == "n" and role in ("label", "admin_centre")), None)

        def position() -> Optional[LonLat]:
            if label in self.labels:
                lon, lat = self.labels[label]
                return lon, lat                                        # of its own for every relation: a pickle tells one tuple from two
            whole = [line for line in outer if line and NOWHERE not in line[1]]
            if not whole:
                return None
            return tuple((min(min(line[k]) for line in whole) / UNITS + max(max(line[k]) for line in whole) / UNITS) / 2 for k in (1, 2))
        self._anything((2, i), tags, position, outer)

    def _anything(self, key: Tuple[int, int], tags: Tags, position: Callable[[], Optional[LonLat]], outer: Sequence[Optional[tuple]]) -> None:
        """What an object can be that is no road: a place, a boundary, an address, a point of interest. `outer` are its nodes with their positions, by line."""
        kind, name, osm = tags.get("place"), tags.get("name"), "nwr"[key[0]] + str(key[1])
        level = tags.get("admin_level") if tags.get("boundary") == "administrative" else None
        lines = lambda: [Points(zip((x / UNITS for x in line[1]), (y / UNITS for y in line[2]))) if line and NOWHERE not in line[1] else None for line in outer]
        if name and kind in MAP_KINDS:
            middle = position()
            if middle:
                self.places.append((key, PlacePoint(osm, kind, name, middle, population_of(tags))))
        if name and key[0] and (kind in KINDS or level in REGION_LEVELS):
            found = lines()
            rings, loose = join_rings(line for line in found if line)
            if rings and not loose and None not in found:
                self.boundaries.append((key, Boundary(kind if kind in KINDS else level, name, tuple(map(Points, rings)))))
        if "addr:housenumber" in tags or "addr:city" in tags:
            middle = position()
            if middle and (tags.get("addr:street") or key not in self.houses):
                self._address(key, tags, middle, None)
            elif middle:
                self.late.append((key, tags, middle))
        if self.table and poi_categories(tags, self.table):
            middle = position()
            if middle:
                self.objects.add(key, PoiObject(osm, tags, middle, tuple((line, array("q", nodes[0])) for line, nodes in zip(lines(), outer) if line)))

    def _address(self, key: Tuple[int, int], tags: Tags, position: LonLat, member_of: Optional[str]) -> None:
        """As `extract._read_addresses`: for the town of a road only who names one matters, the others are counted."""
        text, city = tags.get("addr:housenumber"), tags.get("addr:city", "").strip()
        street = tags.get("addr:street") or member_of or tags.get("addr:place") or ""
        if city:
            number = lambda text: self.texts.setdefault(text, len(self.texts))
            self.city_of.add(key[0] << 60 | key[1])
            self.city_x.add(position[0])
            self.city_y.add(position[1])
            self.city.add(number(city))
            self.postcode.add(number(tags.get("addr:postcode", "")))
            self.street.add(number(street))
        if text:
            about = self.numberless if street else self.streetless
            about[0] += not street or not numbered("", street, text, position)
            about[1] = min(about[1] or key, key)

    # -------------------------------------------------------------- what comes of it
    def add_notes(self, notes: Counter) -> None:
        """What is said about addresses, in the order in which a reader of the elements would come upon it."""
        for first, n, what in sorted((first, n, what) for (n, first), what in ((self.streetless, "addresses without a street"), (self.numberless, "addresses without a number in the text")) if first):
            notes[what] += n

    def cities(self) -> Cities:
        order = numpy.argsort(self.city_of.take())
        return Cities(*(column.take()[order] for column in (self.city_x, self.city_y, self.city, self.postcode, self.street)), list(self.texts))

    def place_points(self) -> List[PlacePoint]:
        return without_areas_of_nodes([p for _, p in sorted(self.places, key=lambda entry: entry[0])])

    def ways(self) -> "Ways":
        return Ways(self.way.take(), self.size.take(), self.kind.take(), self.same.take(), list(self.alike), self.refs.take, self.x.take, self.y.take)

    def barriers_on(self, ways: "Ways") -> Dict[int, Tuple[LonLat, Tags]]:
        """Position and tags of the barriers that a road has, by node."""
        ids, kinds = self.barrier.take(), [dict(kind) for kind in self.barrier_kinds]
        here = numpy.flatnonzero(ways.nodes[numpy.minimum(numpy.searchsorted(ways.nodes, ids), len(ways.nodes) - 1)] == ids)
        here = here[numpy.argsort(ids[here])]
        columns = (ids[here], self.barrier_x.take()[here], self.barrier_y.take()[here], self.barrier_tags.take()[here])
        return {i: ((x / UNITS, y / UNITS), kinds[kind]) for i, x, y, kind in zip(*(c.tolist() for c in columns))}


# ------------------------------------------------------------------ roads in arrays
Column = Union[numpy.ndarray, Callable[[], numpy.ndarray]]


def _distinct(numbers: numpy.ndarray) -> numpy.ndarray:
    """Each once, sorted: `numpy.unique` takes more memory."""
    numbers = numpy.sort(numbers)
    first = numpy.ones(len(numbers), "?")
    first[1:] = numbers[1:] != numbers[:-1]
    return numbers[first]


def _places(among: numpy.ndarray, numbers: numpy.ndarray) -> numpy.ndarray:
    """Of every number where it stands in the sorted ones."""
    found = numpy.empty(len(numbers), "i4")
    for first in range(0, len(numbers), PORTION):
        found[first:first + PORTION] = numpy.searchsorted(among, numbers[first:first + PORTION])
    return found


class Piece(RoadRecord):
    """A piece of road with what the rules ask for: a `Road` without points, that is made when it is looked at."""
    __slots__ = ("index", "way", "start", "end", "highway", "name", "ref", "oneway", "limit_kmh", "roundabout", "bridge", "connector", "restricted", "minor")

    def __init__(self, index: int, way: int, start: int, end: int, same: tuple, connector: int, restricted: int, minor: int):
        self.index, self.way, self.start, self.end, self.connector, self.restricted, self.minor = index, way, start, end, connector, restricted, minor
        self.highway, self.name, self.ref, self.oneway, self.limit_kmh, self.roundabout, self.bridge = same


class Ways:
    """The roads of the map as lines, by way. A node that follows itself is there once; `again` says where it was."""

    def __init__(self, ids: numpy.ndarray, sizes: numpy.ndarray, kinds: numpy.ndarray, same: numpy.ndarray, alike: Sequence[tuple], refs: Column, x: Column, y: Column):
        """The last three, a number for every point, can be functions that give them: then they are not in memory together."""
        order, place = numpy.argsort(ids), None
        if len(ids) and (order[1:] < order[:-1]).any():                # the ways that came with relations stand behind the others
            begins = numpy.cumsum(sizes, dtype="i8") - sizes
            ids, sizes, kinds, same = ids[order], sizes[order], kinds[order], same[order]
            place = numpy.repeat((begins[order] - (numpy.cumsum(sizes, dtype="i8") - sizes)), sizes)
            place += numpy.arange(len(place))

        def column(given: Column) -> numpy.ndarray:
            given = given() if callable(given) else given
            return given if place is None else given[place]
        rows, refs = numpy.repeat(numpy.arange(len(ids), dtype="i4"), sizes), column(refs)
        stays = numpy.ones(len(refs), "?")
        stays[1:] = (refs[1:] != refs[:-1]) | (rows[1:] != rows[:-1])
        again = refs[~stays], rows[~stays]
        refs, self.row = refs[stays], rows[stays]
        del rows
        self.nodes = _distinct(refs)                                   # ids of all nodes of roads
        self.node = _places(self.nodes, refs)                          # of every point of a line its place there
        del refs
        self.again = numpy.searchsorted(self.nodes, again[0]), again[1]
        self.x = column(x)[stays]
        self.y = column(y)[stays]
        del place
        sizes = numpy.bincount(self.row, minlength=len(ids))
        self.first = numpy.cumsum(sizes) - sizes                       # of every way its first point, and its last one
        self.last = self.first + sizes - 1
        self.ids, self.kinds, self.same = ids, kinds, _array(same, "i")
        self.alike = alike
        self.id = _array(ids, "q")

    def has(self, kind: int) -> numpy.ndarray:
        """Of every way whether it is of all these kinds."""
        return self.kinds & kind == kind

    def points(self, a: int, b: int) -> List[LonLat]:
        """The points from one place to another, that one too."""
        return [(x / UNITS, y / UNITS) for x, y in zip(self.x[a:b + 1].tolist(), self.y[a:b + 1].tolist())]

    def refuse_missing(self, chosen: numpy.ndarray) -> None:
        """As `graph.split_ways`: a road that is not whole is an error."""
        row = next(iter(numpy.flatnonzero(chosen & ~self.has(WHOLE)).tolist()), None)
        if row is not None:
            k = self.first[row] + numpy.flatnonzero(self.x[self.first[row]:self.last[row] + 1] == NOWHERE)[0]
            raise ValueError(f"way {self.ids[row]} names node {self.nodes[self.node[k]]}, which is not in the extract")

    def pieces(self, chosen: numpy.ndarray, also: Iterable[int] = ()) -> "Pieces":
        """What `graph.split_ways` makes of the chosen ways: pieces between their junctions, their ends and the nodes `also`."""
        here = chosen[self.row]
        ends = numpy.zeros(len(self.nodes), "?")
        ends[self.node[self.first[chosen]]] = ends[self.node[self.last[chosen]]] = True
        also = numpy.fromiter(also, "i8")
        ends[numpy.searchsorted(self.nodes, also[numpy.isin(also, self.nodes)])] = True
        uses = numpy.bincount(self.node[here], minlength=len(self.nodes))
        again, rows = self.again
        numpy.add.at(uses, again[chosen[rows]], 1)
        cuts = numpy.flatnonzero(here & (ends | (uses > 1))[self.node])
        del uses, ends, here
        a, b = cuts[:-1], cuts[1:]
        joined = self.row[a] == self.row[b]
        a, b = a[joined], b[joined]
        loops = self.node[a] == self.node[b]                           # cut in the middle
        where = numpy.flatnonzero(loops)
        middle = (a[where] + b[where]) // 2
        a, b = numpy.repeat(a, 1 + loops), numpy.repeat(b, 1 + loops)
        second = where + numpy.arange(len(where)) + 1                  # the place of the second half of each
        a[second], b[second - 1] = middle, middle
        return Pieces(self, self.row[a], a, b, self.nodes[self.node[a]], self.nodes[self.node[b]])


class Pieces(Sequence):
    """Pieces of these ways, in the order of `graph.split_ways`, with the marks of `Road` in a byte each."""

    def __init__(self, ways: Ways, row: numpy.ndarray, a: numpy.ndarray, b: numpy.ndarray, start: numpy.ndarray, end: numpy.ndarray):
        self.ways, self.row, self.a, self.b = ways, _array(row, "i"), _array(a, "q"), _array(b, "q")
        self.start, self.end = _array(start, "q"), _array(end, "q")
        self.connector, self.restricted, self.minor, self.slip, self.trunks = (bytearray(len(row)) for _ in range(5))
        self.filed: Optional[array] = None                             # index into the next
        self.places: Sequence[Optional[Filed]] = (None,)

    def __len__(self) -> int:
        return len(self.row)

    def __getitem__(self, i: int) -> Piece:
        ways, row = self.ways, self.row[i]
        return Piece(i, ways.id[row], self.start[i], self.end[i], ways.alike[ways.same[row]], self.connector[i], self.restricted[i], self.minor[i])

    def __iter__(self) -> Iterator[Piece]:
        ids, same, alike = self.ways.id, self.ways.same, self.ways.alike
        for i, (row, start, end, connector, restricted, minor) in enumerate(zip(self.row, self.start, self.end, self.connector, self.restricted, self.minor)):
            yield Piece(i, ids[row], start, end, alike[same[row]], connector, restricted, minor)

    def points(self, i: int) -> List[LonLat]:
        return self.ways.points(self.a[i], self.b[i])

    def road(self, i: int) -> Road:
        """The whole record."""
        p = self[i]
        return Road(p.way, p.start, p.end, Points(self.points(i)), p.highway, p.name, p.ref, p.oneway, p.limit_kmh, p.roundabout, p.bridge, bool(p.restricted), bool(p.connector),
                    self.places[self.filed[i]] if self.filed else None, bool(p.minor), self.slip[i], bool(self.trunks[i]))

    def on_map(self) -> numpy.ndarray:
        return numpy.fromiter((p.on_map for p in self), "?", len(self))

    def of_rows(self, rows: numpy.ndarray) -> numpy.ndarray:
        """The pieces of these ways, by index."""
        return numpy.flatnonzero(numpy.isin(numpy.frombuffer(self.row, "i4"), rows))

    def with_others(self, parts: Mapping[int, Sequence[Tuple[int, int, int, int]]], others: "Pieces", kept: Sequence[int]) -> "Pieces":
        """These, some of them cut in `parts` (a, b, start, end) that have the marks of the whole, and behind them those of `others` that are `kept`."""
        times = numpy.ones(len(self), "i8")
        for i, cut in parts.items():
            times[i] = len(cut)
        of = numpy.repeat(numpy.arange(len(self)), times)
        here = numpy.cumsum(times) - times
        columns = [numpy.frombuffer(getattr(self, name), kind)[of].copy() for name, kind in (("row", "i4"), ("a", "i8"), ("b", "i8"), ("start", "i8"), ("end", "i8"))]
        for i, cut in parts.items():
            for k, part in enumerate(cut):
                for column, value in zip(columns[1:], part):
                    column[here[i] + k] = value
        kept = numpy.array(kept, "i8")
        out = Pieces(self.ways, *(numpy.concatenate([column, numpy.frombuffer(getattr(others, name), column.dtype)[kept]])
                                  for column, name in zip(columns, ("row", "a", "b", "start", "end"))))
        for name in ("connector", "restricted", "minor", "slip", "trunks"):
            setattr(out, name, bytearray(numpy.frombuffer(getattr(self, name), "u1")[of].tobytes()) + bytearray(len(kept)))
        return out


class _Roads(Sequence):
    """Some of the pieces as `Road`, each made when it is looked at."""

    def __init__(self, pieces: Pieces):
        self.pieces = pieces

    def __len__(self) -> int:
        return len(self.pieces)

    def __getitem__(self, i: int) -> Road:
        return self.pieces.road(i)

    def __iter__(self) -> Iterator[Road]:
        return map(self.pieces.road, range(len(self.pieces)))


def _mark(marks: bytearray, found: Iterable[int]) -> None:
    for i in found:
        marks[i] = 1


class _PrivateTags:
    """way -> tags that say of it what `rules.restricted_way` asks."""

    def __init__(self, ways: Ways):
        self.private = set(ways.ids[ways.has(PERMIT)].tolist())

    def __getitem__(self, way: int) -> Tags:
        return {"access": "private"} if way in self.private else {}


# ------------------------------------------------------------------ marks
def _strays(ways: Ways, relations: Iterable[Sequence[int]]) -> Set[int]:
    """As `extract._strays`; the relations are those asked for there."""
    lines = ways.has(CARS | WHOLE)
    members = {ref for refs in relations for ref in refs} & set(ways.ids[lines].tolist())
    if not members:
        return set()
    of_members = numpy.isin(ways.ids, list(members))
    others = (lines & ~of_members)[ways.row]
    if not others.any():
        return set()
    (west, east), (south, north) = ((v[others].min(), v[others].max()) for v in (ways.x, ways.y))
    inside = (ways.x >= west) & (ways.x <= east) & (ways.y >= south) & (ways.y <= north)
    near = set(ways.ids[ways.row[inside & of_members[ways.row]]].tolist())
    return {i for i in members if i not in near}


class _Net(NamedTuple):
    pieces: Pieces
    barriers: Mapping[int, Tuple[LonLat, Tags, List[int]]]             # those on its ways
    shut: Mapping[int, str]
    plane: Plane


def _split_roads(ways: Ways, chosen: numpy.ndarray, private: Collection[int], barriers: Mapping[int, Tuple[LonLat, Tags]], vias: Collection[int],
                 latitude: Optional[float]) -> _Net:
    """As `extract._split_roads`."""
    at = numpy.fromiter(barriers, "i8", len(barriers))
    flagged = numpy.zeros(len(ways.nodes), "?")
    flagged[numpy.searchsorted(ways.nodes, at)] = True
    of_node: Dict[int, List[int]] = defaultdict(list)
    there = numpy.flatnonzero(flagged[ways.node] & chosen[ways.row])
    for n, way in dict.fromkeys(zip(ways.nodes[ways.node[there]].tolist(), ways.ids[ways.row[there]].tolist())):
        of_node[n].append(way)
    on_ways = {n: (position, tags, of_node[n]) for n, (position, tags) in barriers.items() if n in of_node}
    shut = {n: v for n, (_, tags, _) in on_ways.items() for v in [verdict(tags)] if v != OPEN}
    pieces = ways.pieces(chosen, {*shut, *vias})
    plane = Plane(pieces.points(0)[0][1] if latitude is None else latitude)
    blocked = {n for n, v in shut.items() if v == BLOCKED}
    metres: Dict[int, float] = {}

    def length(p: Piece) -> float:
        if p.index not in metres:
            metres[p.index] = plane.length(pieces.points(p.index))
        return metres[p.index]
    _mark(pieces.connector, find_connectors(pieces, blocked, length, avoid=private))
    if private and numpy.isin(ways.ids[chosen], list(private)).any():
        _mark(pieces.connector, find_connectors(pieces, blocked, length))
    return _Net(pieces, on_ways, shut, plane)


class _Marked(NamedTuple):
    pieces: Pieces                     # final, but for the places
    junctions: numpy.ndarray
    cuts: Mapping[LonLat, int]
    barriers: tuple
    plane: Plane


def _marked(ways: Ways, strays: Collection[int], barriers: Mapping[int, Tuple[LonLat, Tags]], vias: Collection[int], tertiary: str, pedestrian: bool, notes: Counter,
            latitude: Optional[float]) -> _Marked:
    """As `extract._read_roads` and `_marked_roads`, without the turn bans."""
    chosen = ways.has(CARS) & ~numpy.isin(ways.ids, list(strays))
    if not chosen.any():
        raise NoRoads()
    ways.refuse_missing(chosen)
    lanes = ways.has(LANE | WHOLE)
    private = frozenset(ways.ids[lanes].tolist())
    if private:
        stage("private lanes")
        pieces = _split_roads(ways, chosen | lanes, private, barriers, vias, latitude).pieces
        used = {ways.id[row] for row, connector in zip(pieces.row, pieces.connector) if connector}
        chosen |= lanes & numpy.isin(ways.ids, list(used))
        del pieces
        give_back()
        stage("roads, barriers, turn restrictions")
    pieces, on_ways, shut, plane = _split_roads(ways, chosen, private, barriers, vias, latitude)
    _mark(pieces.minor, find_minor(pieces, tertiary))
    for i, found in find_slips(pieces).items():
        pieces.slip[i], pieces.trunks[i] = found
    _mark(pieces.restricted, find_restricted(pieces, _PrivateTags(ways), shut))
    judged = tuple(judge_barriers(pieces, on_ways))
    junctions = numpy.unique(numpy.concatenate([numpy.frombuffer(ends, "i8") for ends in (pieces.start, pieces.end)]))
    on_foot = ways.has(WALK | WHOLE) & (ways.last > ways.first) if pedestrian else numpy.zeros(len(ways.ids), "?")
    cuts: Dict[LonLat, int] = {}
    if on_foot.any():
        pieces, cuts = _with_walkways(pieces, chosen, on_foot, notes)
    return _Marked(pieces, junctions, cuts, judged, plane)


def _with_walkways(pieces: Pieces, of_cars: numpy.ndarray, on_foot: numpy.ndarray, notes: Counter) -> Tuple[Pieces, Dict[LonLat, int]]:
    """The pieces with the pedestrian streets that hang on them: `walkways.find_walkways` and `cut_at`, which here see only the roads that share a position with one."""
    ways = pieces.ways
    place = ways.x.astype("i8") << 32 | (ways.y.astype("i8") & 0xFFFFFFFF)
    beside = numpy.flatnonzero(of_cars & (numpy.bincount(ways.row[numpy.isin(place, place[on_foot[ways.row]])], minlength=len(ways.ids)) > 0))
    near = pieces.of_rows(beside)
    again: Dict[int, List[int]] = defaultdict(list)                    # a node that follows itself counts as used twice
    for n, row in zip(ways.nodes[ways.again[0]].tolist(), ways.again[1].tolist()) if len(ways.again[0]) else ():
        again[row].append(n)

    def as_ways(rows: numpy.ndarray) -> List[dict]:
        return [{"id": ways.id[row], "nodes": [n for n in ways.nodes[ways.node[a:b + 1]].tolist() for _ in range(1 + again[row].count(n))],
                 "tags": {"highway": ways.alike[ways.same[row]][0]}} for row, a, b in zip(rows.tolist(), ways.first[rows].tolist(), ways.last[rows].tolist())]
    cars, walks = as_ways(beside), as_ways(numpy.flatnonzero(on_foot))
    at = {n: p for rows in (beside, numpy.flatnonzero(on_foot)) for a, b in zip(ways.first[rows].tolist(), ways.last[rows].tolist())
          for n, p in zip(ways.nodes[ways.node[a:b + 1]].tolist(), ways.points(a, b))}
    joined, cuts = find_walkways([pieces.road(i) for i in near.tolist()], walks, cars, at)
    notes[ISLANDS] += len({w["id"] for w in walks} - {r.way for r in joined})
    parts = {}
    for i in near.tolist() if cuts else ():
        points = pieces.points(i)
        inner = [k for k in range(1, len(points) - 1) if points[k] in cuts]
        if inner and pieces[i].on_map:
            places = [pieces.a[i], *(pieces.a[i] + k for k in inner), pieces.b[i]]
            ends = [pieces.start[i], *(cuts[points[k]] for k in inner), pieces.end[i]]
            parts[i] = list(zip(places, places[1:], ends, ends[1:]))
    others = ways.pieces(on_foot, {n for w in cars for n in w["nodes"]})
    there = {r.key for r in joined}
    return pieces.with_others(parts, others, [p.index for p in others if p.key in there]), cuts


def _bans(pieces: Pieces, restrictions: Sequence[dict], plane: Plane) -> Tuple[Dict[int, str], List[Tuple[int, str]]]:
    """What `rules.read_bans` says of these relations: the word of those that are understood, the reason for the others. It sees the roads that they name, and what
    meets these."""
    words: Dict[int, str] = {}
    left_out: List[Tuple[int, str]] = []
    row, start, end = numpy.frombuffer(pieces.row, "i4"), numpy.frombuffer(pieces.start, "i8"), numpy.frombuffer(pieces.end, "i8")
    for first in range(0, len(restrictions), RELATIONS_AT_A_TIME):
        some = restrictions[first:first + RELATIONS_AT_A_TIME]
        named = numpy.isin(pieces.ways.ids, [m["ref"] for r in some for m in r["members"] if m["type"] == "way"])[row]
        nodes = numpy.concatenate([start[named], end[named]])
        roads = [pieces.road(i) for i in numpy.flatnonzero(numpy.isin(start, nodes) | numpy.isin(end, nodes)).tolist()]
        found, others = read_bans(some, roads, plane)
        words.update((ban.relation, ban.word) for ban in found)
        left_out += others
    return words, left_out


# ------------------------------------------------------------------ places
class _Middles(Sequence):
    """Positions in an array: longitude and latitude in turn."""

    def __init__(self, numbers: array):
        self.numbers = numbers

    def __len__(self) -> int:
        return len(self.numbers) // 2

    def __getitem__(self, i: int) -> LonLat:
        return self.numbers[2 * i], self.numbers[2 * i + 1]


def _file_pieces(pieces: Pieces, gazetteer: Gazetteer) -> None:
    """The pieces on the map get their places, as in `extract._file_net`."""
    mapped = _array(numpy.flatnonzero(pieces.on_map()), "q")
    pieces.filed = array("i", bytes(4 * len(pieces)))
    if not gazetteer:
        return
    middles, metres, plane = array("d"), array("d"), gazetteer.plane
    for i in mapped:
        points = pieces.points(i)
        middles.extend(halfway(points, plane))
        metres.append(plane.length(points))

    class Mapped(Sequence):
        __len__, __getitem__ = (lambda self: len(mapped)), (lambda self, k: pieces[mapped[k]])
        __iter__ = lambda self: map(pieces.__getitem__, mapped)
    number: Dict[Optional[Filed], int] = {None: 0}
    for i, filed in zip(mapped, find_places(Mapped(), _Middles(middles), metres, gazetteer)):
        pieces.filed[i] = number.setdefault(filed, len(number))
    pieces.places = tuple(number)


# ------------------------------------------------------------------ points of interest
class _SquaresOfArrays:
    """What `pois._Squares` answers, from two arrays: squares, and a thing in each."""
    SIDE = 100.0

    def __init__(self, legs: Iterable[Tuple[numpy.ndarray, ...]]):
        """`legs`: some at a time, things and of each its west, south, east, north. A thing is in every square that one of its boxes touches."""
        squares, found = [], []
        for things, *boxes in legs:
            west, south, east, north = (numpy.floor_divide(v, self.SIDE).astype("i8") for v in boxes)
            wide, high = east - west + 1, north - south + 1
            times = wide * high
            of = numpy.repeat(numpy.arange(len(times)), times)
            k = numpy.arange(len(of)) - numpy.repeat(numpy.cumsum(times) - times, times)
            square, thing = (west[of] + k // high[of] << 32) + south[of] + k % high[of], things[of].astype("i4")
            order = numpy.lexsort((thing, square))
            square, thing = square[order], thing[order]
            new = numpy.ones(len(square), "?")
            new[1:] = (square[1:] != square[:-1]) | (thing[1:] != thing[:-1])
            squares.append(square[new])
            found.append(thing[new])
        square, thing = (numpy.concatenate(parts) if parts else numpy.zeros(0, kind) for parts, kind in ((squares, "i8"), (found, "i4")))
        del squares, found
        order = numpy.argsort(square, kind="stable")
        self.square, self.thing = memoryview(square[order]), memoryview(thing[order])

    def near(self, p: XY, reach: float) -> List[int]:
        return self.within((p[0] - reach, p[1] - reach, p[0] + reach, p[1] + reach))

    def within(self, box: Tuple[float, float, float, float]) -> List[int]:
        """A column of squares is one stretch of the array."""
        out: Set[int] = set()
        west, south, east, north = (int(v // self.SIDE) for v in box)
        for x in range(west, east + 1):
            out.update(self.thing[bisect_left(self.square, (x << 32) + south):bisect_left(self.square, (x << 32) + north + 1)])
        return sorted(out)


class _Row:
    """Something that is worked out when it is asked for, by a number."""

    def __init__(self, found: Callable, there: Callable[[int], bool] = lambda i: True):
        self.found, self.there = found, there

    def __getitem__(self, i: int):
        return self.found(i)

    def __contains__(self, i: int) -> bool:
        return self.there(i)


class _Some(Collection):
    """Numbers in a sorted array."""

    def __init__(self, numbers: array):
        self.numbers = numbers

    def __len__(self) -> int:
        return len(self.numbers)

    def __iter__(self) -> Iterator[int]:
        return iter(self.numbers)

    def __contains__(self, i: Optional[int]) -> bool:
        k = bisect_left(self.numbers, -1 if i is None else i)
        return k < len(self.numbers) and self.numbers[k] == i


class _StreetsOfArrays(_Streets):
    """The streets and drives of a country. What an object is tied to is found by `pois._Streets`; here is how its tables come about. A number for every node or
    every point is the largest thing in memory, so there are few of these at a time, and metres only of what is looked at."""

    def __init__(self, pieces: Pieces, strays: Collection[int], plane: Plane):
        ways = pieces.ways
        self.roads = _Roads(pieces)
        on_map = pieces.on_map()
        a, b, row = (numpy.frombuffer(column, kind) for column, kind in ((pieces.a, "i8"), (pieces.b, "i8"), (pieces.row, "i4")))
        metres = (lambda places: ways.x[places] / UNITS * plane.kx), (lambda places: ways.y[places] / UNITS * plane.ky)

        def legs(a: numpy.ndarray, b: numpy.ndarray, name: numpy.ndarray) -> Iterator[Tuple[numpy.ndarray, ...]]:
            """The straight parts of the lines from each a to its b, for `_SquaresOfArrays`."""
            for points, of in _all_points(a, b - 1, name):
                (x0, x1), (y0, y1) = ((along(points), along(points + 1)) for along in metres)
                yield of, numpy.minimum(x0, x1), numpy.minimum(y0, y1), numpy.maximum(x0, x1), numpy.maximum(y0, y1)
        self.lines = _Row(lambda i: [plane(p) for p in pieces.points(i)])
        self.squares = _SquaresOfArrays(legs(a[on_map], b[on_map], numpy.flatnonzero(on_map)))
        between = numpy.stack([a, b + 1], 1).ravel()                   # every second stretch is that from a to b
        west, south, east, north = (memoryview(least.reduceat(numpy.append(v, v[-1:]), between)[::2].copy()) for least in (numpy.minimum, numpy.maximum) for v in (ways.x, ways.y))
        self.boxes = _Row(lambda i: (west[i] / UNITS * plane.kx, south[i] / UNITS * plane.ky, east[i] / UNITS * plane.kx, north[i] / UNITS * plane.ky))
        del between
        by_name: Dict[str, array] = defaultdict(lambda: array("i"))
        spelled = [spelling(same[1] or "") for same in ways.alike]
        for i in numpy.flatnonzero(on_map).tolist():
            by_name[spelled[ways.same[pieces.row[i]]]].append(i)
        by_name.pop("", None)
        self.by_name = {name: _Some(numbers) for name, numbers in by_name.items()}
        del by_name, spelled

        # the piece at every node that anybody may use, the first one with a name if there is any; all other roads are drives
        kind = numpy.array([(same[0] in MOTORWAYS, bool(same[1])) for same in ways.alike], "?").reshape(-1, 2)[numpy.frombuffer(ways.same, "i4")[row]]
        motorway, named = kind[:, 0], kind[:, 1]
        public = on_map & (numpy.frombuffer(pieces.restricted, "u1") == 0)
        nobody = len(pieces)
        open_at = numpy.full(len(ways.nodes), nobody, "i4")
        for which in (public & ~motorway & named, public & ~motorway & ~named):
            first = numpy.full(len(ways.nodes), nobody, "i4")
            for points, of in _all_points(a[which], b[which], numpy.flatnonzero(which)):
                numpy.minimum.at(first, ways.node[points], of.astype("i4"))
            numpy.copyto(open_at, first, where=open_at == nobody)
            del first
        uncut = numpy.ones(len(ways.ids), "?")
        uncut[row] = False
        uncut &= ways.has(ROAD) & ~numpy.isin(ways.ids, list(strays))
        drives = ~public & ~motorway
        node, place, of = [], [], []                                   # of every point of a drive
        for points, drive in _all_points(numpy.concatenate([a[drives], ways.first[uncut]]), numpy.concatenate([b[drives], ways.last[uncut]])):
            there = ways.x[points] != NOWHERE                          # a drive goes on behind a node that the file does not have
            node.append(ways.node[points[there]])
            place.append(points[there].astype("i4"))
            of.append(drive[there].astype("i4"))
        node, place, of = (numpy.concatenate(parts) if parts else numpy.zeros(0, "i4") for parts in (node, place, of))
        several = (numpy.bincount(of) if len(of) else of)[of] > 1
        node, place, of = node[several], place[several], of[several]
        of = numpy.cumsum(numpy.append(numpy.zeros(min(len(of), 1), "i4"), of[1:] != of[:-1]), dtype="i4")                       # numbered without those of one point
        begins = memoryview(numpy.searchsorted(of, numpy.arange((int(of[-1]) if len(of) else -1) + 2)))
        nodes = _distinct(node)                                        # from here on a node is its place here: only the drives have a position and a way out
        mine, here, where = _places(nodes, node), ways.nodes[nodes], numpy.empty(len(nodes), "i4")
        where[mine] = place
        px, py = (memoryview(along(where)) for along in metres)
        del node, place, several, where
        opened = open_at[nodes]
        self.drives = _Row(lambda i: here[mine[begins[i]:begins[i + 1]]].tolist())
        legs_of_drives = numpy.flatnonzero(of[1:] == of[:-1])

        def boxes_of_drives() -> Iterator[Tuple[numpy.ndarray, ...]]:
            for k in range(0, len(legs_of_drives), PORTION):
                one = legs_of_drives[k:k + PORTION]
                (x0, x1), (y0, y1) = ((numpy.asarray(v)[mine[one]], numpy.asarray(v)[mine[one + 1]]) for v in (px, py))
                yield of[one], numpy.minimum(x0, x1), numpy.minimum(y0, y1), numpy.maximum(x0, x1), numpy.maximum(y0, y1)
        self.drive_squares = _SquaresOfArrays(boxes_of_drives())
        del of

        # where the drives come out
        sources = numpy.concatenate([mine[legs_of_drives], mine[legs_of_drives + 1]])
        order = numpy.argsort(sources, kind="stable")
        onward = memoryview(numpy.concatenate([mine[legs_of_drives + 1], mine[legs_of_drives]])[order])
        from_here = memoryview(numpy.concatenate([[0], numpy.cumsum(numpy.bincount(sources, minlength=len(nodes)))]))
        del sources, order, legs_of_drives
        far, out = array("d", bytes(8 * len(nodes))), array("i", b"\xff" * (4 * len(nodes)))
        begin = ((0.0, n, i) for first in range(0, len(nodes), PORTION) for k in [first + numpy.flatnonzero(opened[first:first + PORTION] < nobody)]
                 for n, i in zip(k.tolist(), opened[k].tolist()))      # in order, so they need not all be on the heap
        queue, one = [], next(begin, None)
        while queue or one:
            if one and not (queue and queue[0] < one):
                (metres_out, n, i), one = one, next(begin, None)
            else:
                metres_out, n, i = heapq.heappop(queue)
            if out[n] < 0:
                far[n], out[n] = metres_out, i
                spot = px[n], py[n]
                for k in range(from_here[n], from_here[n + 1]):
                    m = onward[k]
                    if out[m] < 0:
                        heapq.heappush(queue, (metres_out + math.dist(spot, (px[m], py[m])), m, i))
        del onward, from_here
        ids, others, other_piece = memoryview(here), memoryview(ways.nodes), memoryview(open_at)

        def among(ids: Sequence[int], n: int) -> int:
            k = bisect_left(ids, n)
            return k if k < len(ids) and ids[k] == n else -1

        def spot_of(n: int) -> XY:
            k = among(ids, n)
            return px[k], py[k]

        def way_out(n: int) -> Optional[Tuple[float, int]]:
            k = among(ids, n)
            if k >= 0:
                return (far[k], out[k]) if out[k] >= 0 else None
            k = among(others, n)                                       # a node of a street where no drive comes
            return (0.0, other_piece[k]) if k >= 0 and other_piece[k] < nobody else None
        self.nodes, self.out = _Row(spot_of), _Row(way_out, lambda n: way_out(n) is not None)


def _all_points(a: numpy.ndarray, b: numpy.ndarray, name: Optional[numpy.ndarray] = None) -> Iterator[Tuple[numpy.ndarray, numpy.ndarray]]:
    """(every place from each a to its b, which of them it is from: its number, or what `name` has for it), some at a time."""
    size = b - a + 1
    upto = numpy.cumsum(size)
    first = 0
    while first < len(a):
        last = max(first + 1, int(numpy.searchsorted(upto, (upto[first - 1] if first else 0) + PORTION, "right")))
        some = size[first:last]
        of = numpy.repeat(numpy.arange(first, last), some)
        points = numpy.arange(len(of)) - numpy.repeat(numpy.cumsum(some) - some, some) + numpy.repeat(a[first:last], some)
        yield points, of if name is None else name[of]
        first = last


class _Shelf:
    """Objects that are written away and read back in a row."""

    def __init__(self, folder: Optional[Path], share: Callable[[str, str], str]):
        self.file, self.share, self.n = tempfile.TemporaryFile(dir=folder), share, 0

    def append(self, shape: _Shape) -> None:
        self.share(shape.osm, shape.osm)                               # the text of the object itself, which is also in what is said of it
        pickle.dump(shape, self.file, 5)
        self.n += 1

    def __iter__(self) -> Iterator[_Shape]:
        self.file.seek(0)
        with self.file:
            for _ in range(self.n):
                shape = pickle.load(self.file)
                shape.osm = self.share(shape.osm, shape.osm)           # one text in all categories: a pickle tells one from two
                yield shape


# ------------------------------------------------------------------ all of it
def squares_with_roads(ways: Ways) -> numpy.ndarray:
    """(x, y) of the squares of 0.01 degrees that the box around a part of a road touches: whatever a cell reads of the streets lies in them."""
    found: Set[Tuple[int, int]] = set()
    for first in range(0, len(ways.row) - 1, PORTION):
        step = first + numpy.flatnonzero(ways.row[first + 1:first + PORTION + 1] == ways.row[first:min(first + PORTION, len(ways.row) - 1)])
        step = step[(ways.x[step] != NOWHERE) & (ways.x[step + 1] != NOWHERE)]
        x, y = (numpy.sort(numpy.stack([v[step] // SQUARE, v[step + 1] // SQUARE]), axis=0) for v in (ways.x, ways.y))
        for x0, x1, y0, y1 in numpy.unique(numpy.stack([*x, *y], 1), axis=0).tolist():
            found.update((i, j) for i in range(x0, x1 + 1) for j in range(y0, y1 + 1))
    return numpy.array(sorted(found), "i4").reshape(-1, 2)


def national_of_file(path: Union[str, Path], box: Tuple[float, float, float, float], poi_table: Optional[PoiTable] = None, tertiary: str = ALL, pedestrian: bool = True,
                     latitude: Optional[float] = None, scratch: Optional[Union[str, Path]] = None) -> Tuple[National, numpy.ndarray]:
    """(the table of the map that `pbf.pbf_elements` gives for this file, box and table, `squares_with_roads` of it). The other options are those of `make_national`. In the
    folder `scratch`, by default that of the system, are files without a name while the file is read, 20 bytes for a node of a road and more for points of interest."""
    if scratch is not None:
        Path(scratch).mkdir(parents=True, exist_ok=True)
    file = _File(path, box, poi_table, pedestrian, scratch)
    give_back()
    stage("roads as arrays")
    ways = file.ways()
    if not len(ways.ids):
        raise NoRoads()
    squares = squares_with_roads(ways)
    barriers = file.barriers_on(ways)
    notes: Counter = Counter()
    notes["ways without all nodes"] = file.notes["ways without all nodes"]
    strays = _strays(ways, file.historic) if poi_table else set()
    notes["roads far from all others left out, that only came as parts of a point of interest or a historic route"] = len(strays)
    for what in ("pedestrian squares left out", "private pedestrian streets left out"):
        notes[what] = file.notes[what]
    give_back()
    stage("roads, barriers, turn restrictions")
    vias = {m["ref"] for r in file.restrictions for m in r["members"] if m["type"] == "node" and m["role"] == "via"}
    pieces, junctions, cuts, judged, plane = _marked(ways, strays, barriers, vias, tertiary, pedestrian, notes, latitude)
    del barriers
    give_back()
    rules, rules_left_out = _bans(pieces, file.restrictions, plane)
    latitude = pieces.points(0)[0][1] if latitude is None else latitude
    plane = Plane(latitude)
    file.add_notes(notes)
    give_back()
    stage("towns of the roads")
    places = file.place_points()
    _file_pieces(pieces, Gazetteer(places, [b for _, b in sorted(file.boundaries, key=lambda entry: entry[0])], file.cities(), plane))
    file.boundaries.clear()
    give_back()
    stage("points of interest")
    pois = PoisFound()
    if poi_table:
        share = {}.setdefault
        pois = find_pois(file.objects, _Roads(pieces), {}, {}, file.doors, places, poi_table, plane, streets=_StreetsOfArrays(pieces, strays, plane),
                         shelf=lambda: _Shelf(scratch, share))
    give_back()
    stage("table of the whole map")
    marks = {name: numpy.frombuffer(getattr(pieces, name), "u1") for name in ("connector", "restricted", "trunks", "slip")}
    rows = numpy.empty(len(pieces), PIECE)
    rows["way"], rows["start"], rows["end"], rows["filed"] = ways.ids[numpy.frombuffer(pieces.row, "i4")], pieces.start, pieces.end, pieces.filed
    rows["marks"] = CONNECTOR * marks["connector"] | RESTRICTED * marks["restricted"] | TRUNKS * marks["trunks"] | marks["slip"] << SLIP
    return National(pieces=rows[numpy.argsort(rows["way"], kind="stable")], junctions=junctions, filed=pieces.places, cuts=cuts, strays=frozenset(strays), barriers=judged, rules=rules,
                    rules_left_out=tuple(rules_left_out), notes=dict(+notes), places=tuple(places), pois=_packed(pois.pois), about_pois=pois._replace(pois=()), latitude=latitude,
                    tertiary=tertiary, pedestrian=pedestrian, with_pois=poi_table is not None), squares
