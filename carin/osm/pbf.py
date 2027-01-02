"""An OpenStreetMap file in PBF, such as those of download.geofabrik.de -> what the query tools/build_osm_disc.overpassql gives for a box.

    data = read_extract(pbf_elements("kent.osm.pbf", (west, south, east, north), table), table)

The elements come as in an Overpass answer, but only those that a rule of the map reads, one at a time: ways, nodes, relations. Cut a large file
first, since the positions of all its nodes are in memory while it is read, 16 bytes each:

    osmium extract --strategy smart --option types=multipolygon,boundary,site --set-bounds -b W,S,E,N country.osm.pbf -o cut.osm.pbf

with a box here that is some 7 km larger on every side than that of the map, for the places around it (PLACES_AROUND). Without the margin, or
without `site` among the types, objects at the edge are not whole, and the map depends on how the file was cut.

An object is taken when a part of its lines is in the box, or a node that is a member of it, with all its nodes; a place up to PLACES_AROUND
farther away too, so that the nearest place of a street at the edge is there. A node that is only a member of a relation, such as the label of a
county, does not come with it, as in an answer. A county that lies around the whole box is taken when the file has
all of its boundary. A cut file has not, unless the boundary comes near: then name the --region.

Which tags decide is written here a second time, beside the query: what a new rule needs has to be in WITH_NODES, ADDRESS_KEYS or the
conditions of `Asked` too, and its keys in `extract.TAGS_READ`. light.py takes the same objects of a file, for the table of a whole country.

Needs the package osmium, and numpy, which shapely needs too; the rest of carin.osm needs neither.
"""
from __future__ import annotations

from array import array
from bisect import bisect_left
from pathlib import Path
from typing import Dict, Iterator, Mapping, Optional, Sequence, Tuple, Union

from .extract import _Wanted, area_kind
from .graph import METRES_PER_DEGREE, Plane
from .places import REGION_LEVELS, Outline, join_rings
from .pois import PoiTable, may_be_poi

PLACES_AROUND = 6000.0                 # metres
TOO_LARGE = ("country", "state", "region", "island", "continent")      # values of `place` of relations that are no towns
WITH_ALL_WAYS = ("multipolygon", "boundary", "site")                   # `type` of relations whose member ways come from outside the box too
WITH_NODES = ("highway", "leisure", "landuse", "natural", "waterway", "water", "railway")      # the query takes all ways with such a tag. Most, such
                                       # as footpaths, are not read, but what lies on them is: a house beyond the edge of the box can count
ADDRESS_KEYS = ("addr:housenumber", "addr:interpolation", "addr:city")
UNITS = 10_000_000                     # of a position in the file, in a degree
NOWHERE = 2 ** 31 - 1                  # the position of a node that the file does not have, in such units

Bounds = Tuple[int, int, int, int]     # west, south, east, north, in units


ON_A_ROAD, UP_TO_FAR, IN_THE_BOX = "road", "far", "near"               # what of a relation has to be there


class Asked:
    """Which objects are taken, as far as their tags decide it."""

    def __init__(self, table: Optional[PoiTable]):
        self.poi, self.at_all = may_be_poi(table) if table else lambda tags: False, _Wanted(table).at_all

    def node(self, tags: Mapping[str, str]) -> bool:
        return "barrier" in tags or self.at_all(tags)

    @staticmethod
    def address(tags: Mapping[str, str]) -> bool:
        return any(key in tags for key in ADDRESS_KEYS)

    @staticmethod
    def county(tags: Mapping[str, str]) -> bool:
        return tags.get("boundary") == "administrative" and tags.get("admin_level") in REGION_LEVELS

    def relation(self, tags: Mapping[str, str]) -> Optional[str]:
        """Where a relation must have a member to be taken: a road in the box, anything up to PLACES_AROUND from it, or in it. None: it is not taken."""
        form = tags.get("type", "")
        if form.startswith("restriction"):
            return ON_A_ROAD
        if tags.get("place", TOO_LARGE[0]) not in TOO_LARGE or tags.get("boundary") == "place":
            return UP_TO_FAR
        return IN_THE_BOX if (form in ("associatedStreet", "street") or (form == "multipolygon" and area_kind(tags) is not None) or self.address(tags)
                              or self.poi(tags) or self.county(tags)) else None

    def with_all_ways(self, tags: Mapping[str, str]) -> bool:
        """Its member ways come from outside the box too."""
        form = tags.get("type", "")
        return form.startswith("restriction") or form in WITH_ALL_WAYS or self.address(tags) or "place" in tags


def boxes_around(box: Tuple[float, float, float, float]) -> Tuple[Bounds, Bounds]:
    """(the box, the one up to PLACES_AROUND from it), in units."""
    west, south, east, north = near = tuple(round(v * UNITS) for v in box)
    dx, dy = (round(PLACES_AROUND / k * UNITS) for k in (Plane((box[1] + box[3]) / 2).kx, METRES_PER_DEGREE))
    return near, (west - dx, south - dy, east + dx, north + dy)


def whole_around(outer: Sequence[Sequence[Optional[Tuple[int, int]]]], box: Bounds) -> bool:
    """Whether these outer lines of a county are all there, None for a position that is not, and hold the middle of the box. None of them is in the box: so that says enough."""
    if not outer or any(None in line for line in outer):
        return False
    rings, loose = join_rings(outer)
    return not loose and Outline(rings).holds(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2))


def _among(ids: Sequence[int], i: int) -> bool:
    k = bisect_left(ids, i)
    return k < len(ids) and ids[k] == i


def _meets(xs: Sequence[int], ys: Sequence[int], box: Bounds) -> bool:
    """Whether the line through these points has a part in the box, perhaps without a point there. Most lines are far away, so that is asked first."""
    west, south, east, north = box
    if min(xs) > east or min(ys) > north or max(xs) < west or max(ys) < south:
        return False
    before = None
    for x, y in zip(xs, ys):
        if x == NOWHERE:
            before = None
            continue
        if west <= x <= east and south <= y <= north:
            return True
        if before:
            x0, y0 = before
            if min(x, x0) <= east and west <= max(x, x0) and min(y, y0) <= north and south <= max(y, y0):
                sides = [(x - x0) * (v - y0) - (y - y0) * (u - x0) for u in (west, east) for v in (south, north)]
                if min(sides) <= 0 <= max(sides):                     # not all corners of the box are on one side of the line
                    return True
        before = x, y
    return False


def box_of(path: Union[str, Path]) -> Optional[Tuple[float, float, float, float]]:
    """The box that the file says it was cut with (west, south, east, north), None when it says nothing."""
    import osmium
    try:
        with osmium.io.Reader(osmium.io.File(str(path), "pbf"), osmium.osm.osm_entity_bits.NOTHING) as file:
            box = file.header().box()
    except RuntimeError as e:
        raise ValueError(f"{path}: {e}")
    return (box.bottom_left.lon, box.bottom_left.lat, box.top_right.lon, box.top_right.lat) if box.valid() else None


def osmium_for(path: Union[str, Path]):
    """The package osmium; ValueError when it is missing, or numpy."""
    try:
        import numpy
        import osmium
        return osmium
    except ImportError as e:
        raise ValueError(f"{path}: a file in PBF needs the package osmium ({e}); install it, or give an Overpass answer. On a small Debian or Ubuntu "
                         "it needs the system package libexpat1 too") from None


def positions(osmium):
    """An empty index of osmium for node -> position, outside of Python: 16 bytes for each node of a file. This kind grows in its place. "flex_mem", the only one where there is
    no Linux, copies itself each time the number of nodes passes a power of two, and is there twice while it does."""
    return osmium.index.create_map("sparse_mmap_array" if "sparse_mmap_array" in osmium.index.map_types() else "flex_mem")


def unsorted(path: Union[str, Path]) -> ValueError:
    return ValueError(f"{path}: the file is not sorted by type and id; `osmium sort` does that")


def pbf_elements(path: Union[str, Path], box: Tuple[float, float, float, float], table: Optional[PoiTable] = None,
                 part: Optional[Tuple[float, float, float, float]] = None) -> Iterator[dict]:
    """The elements of the file for a map of `box` (west, south, east, north), with the points of interest of `table`. ValueError for a file
    that is none or that is not sorted, as the files that one can download are.

    With `part`, another box, only those of them that have something in it: a line, or a node that is a member. They are whole too. At the edge of the
    map that is not what a smaller `box` would give: a road that lies in the part and beyond the edge comes only when the map has it."""
    osmium = osmium_for(path)
    import numpy
    near, far = boxes_around(box)
    within = tuple(round(v * UNITS) for v in part) if part else None
    asked = Asked(table)

    def inside(at, bounds: Bounds) -> bool:
        return bounds[0] <= at.x <= bounds[2] and bounds[1] <= at.y <= bounds[3]

    def node_inside(i: int, bounds: Bounds) -> bool:
        try:
            return inside(at.get(i), bounds)
        except KeyError:                                              # the file does not have it
            return False

    def way(o, tags: Mapping[str, str]) -> dict:
        nodes = array("q", [n.ref for n in o.nodes])
        needed.extend(nodes)
        return {"type": "way", "id": o.id, "nodes": nodes, "tags": tags}

    file = osmium.io.File(str(path), "pbf")                           # whatever its name ends in
    at = positions(osmium)
    needed = array("q")                                               # nodes
    tags_of: Dict[int, Mapping[str, str]] = {}                        # of the nodes that a rule reads
    taken, here, around, roads, ours = (array("q") for _ in range(5))       # ways: those given, those in the box, those up to PLACES_AROUND from it, roads in
                                                                      # the box; all those in the part
    relations = []
    missing: Dict[int, None] = {}                                     # ways of these relations
    counties = []                                                     # relations whose boundary is not in the box
    last = (0, 0)
    try:
        for o in osmium.FileProcessor(file).with_locations(at).with_filter(osmium.filter.EmptyTagFilter().enable_for(osmium.osm.NODE)):
            kind = o.type_str()
            if ("nwr".index(kind), o.id) <= last:
                raise unsorted(path)
            last = "nwr".index(kind), o.id
            tags = dict(o.tags)
            if kind == "n":
                if asked.node(tags):
                    tags_of[o.id] = tags                              # also outside the box: a way that is taken can have it
                    if inside(o.location, far if "place" in tags else near) and (not within or inside(o.location, within)):
                        needed.append(o.id)
            elif kind == "w":
                xs, ys = [n.x for n in o.nodes], [n.y for n in o.nodes]
                if not xs:
                    continue
                wanted = not within or _meets(xs, ys, within)
                if within and wanted:
                    ours.append(o.id)
                if not _meets(xs, ys, far):
                    continue
                around.append(o.id)
                in_box = _meets(xs, ys, near)
                if in_box:
                    here.append(o.id)
                    if "highway" in tags:
                        roads.append(o.id)
                if not wanted:
                    continue
                if (in_box and asked.at_all(tags)) or "place" in tags:
                    taken.append(o.id)
                    yield way(o, tags)
                elif in_box and any(key in tags for key in WITH_NODES):
                    needed.extend(n.ref for n in o.nodes if n.ref in tags_of)
            else:
                members = [(m.type, m.ref, m.role) for m in o.members]
                ways = [ref for of, ref, _ in members if of == "w"]
                touches = lambda ids, bounds: any(_among(ids, i) for i in ways) or any(of == "n" and node_inside(ref, bounds) for of, ref, _ in members)
                where = asked.relation(tags)
                wanted = any(_among(roads, i) for i in ways) if where == ON_A_ROAD else touches(around, far) if where == UP_TO_FAR else bool(where) and touches(here, near)
                if within and not touches(ours, within):
                    continue
                if wanted:
                    relations.append((o.id, tags, members))
                    if asked.with_all_ways(tags):
                        missing.update(dict.fromkeys(i for i in ways if not _among(taken, i)))
                elif asked.county(tags):
                    counties.append((o.id, tags, members))
        rim = {ref for *_, members in counties for of, ref, _ in members if of == "w"}
        lines: Dict[int, dict] = {}                                   # the ways of `rim`
        if missing or rim:
            for o in osmium.FileProcessor(file, osmium.osm.WAY).with_filter(osmium.filter.IdFilter([*missing, *rim])):
                if o.id in missing:
                    yield way(o, dict(o.tags))
                if o.id in rim:
                    lines[o.id] = {"type": "way", "id": o.id, "nodes": array("q", [n.ref for n in o.nodes]), "tags": dict(o.tags)}
    except RuntimeError as e:                                         # what osmium says of a file that is none
        raise ValueError(f"{path}: {e}")

    def position(i: int) -> Optional[Tuple[int, int]]:
        try:
            return at.get(i).x, at.get(i).y
        except KeyError:
            return None

    def around_the_box(members: Sequence[Tuple[str, int, str]]) -> bool:
        return whole_around([[position(i) for i in lines[ref]["nodes"]] if ref in lines else [None] for of, ref, role in members if of == "w" and role != "inner"], near)

    for county in counties:
        if around_the_box(county[2]):
            relations.append(county)
            for of, ref, _ in county[2]:
                if ref in lines and of == "w" and ref not in missing and not _among(taken, ref):
                    needed.extend(lines[ref]["nodes"])
                    missing[ref] = None                               # given now
                    yield lines[ref]
    relations.sort(key=lambda r: r[0])

    found = numpy.unique(numpy.frombuffer(needed, "i8")) if needed else ()
    del needed
    for i in found:
        i = int(i)
        try:
            place = at.get(i)
        except KeyError:
            continue
        node = {"type": "node", "id": i, "lon": place.lon, "lat": place.lat}
        if i in tags_of:
            node["tags"] = tags_of.pop(i)
        yield node
    at.clear()
    names = {"n": "node", "w": "way", "r": "relation"}
    for i, tags, members in relations:
        yield {"type": "relation", "id": i, "tags": tags, "members": [{"type": names[of], "ref": ref, "role": role} for of, ref, role in members]}
