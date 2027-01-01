"""An OpenStreetMap file in PBF, such as those of download.geofabrik.de -> what the query tools/build_osm_disc.overpassql gives for a box.

    data = read_extract(pbf_elements("kent.osm.pbf", (west, south, east, north), table), table)

The elements come as in an Overpass answer, but only those that a rule of the map reads, one at a time: ways, nodes, relations. Cut the file first
to little more than the box (`osmium extract --strategy smart --set-option types=multipolygon,boundary -b W,S,E,N`): the positions of all
its nodes are in memory while it is read, 16 bytes each.

An object is taken when one of its nodes is in the box, with all its nodes; a place up to PLACES_AROUND farther away too, so that the
nearest place of a street at the edge is there. Two things differ from the query. A way that crosses the box without a node in it is not
taken. A county is taken when a part of its boundary is in the box, and not when it lies around it: then name the --region.

Needs the package osmium, and numpy, which shapely needs too; the rest of carin.osm needs neither.
"""
from __future__ import annotations

from array import array
from bisect import bisect_left
from pathlib import Path
from typing import Dict, Iterator, Mapping, Optional, Sequence, Tuple, Union

from .extract import _Wanted, area_kind
from .graph import METRES_PER_DEGREE, Plane
from .places import REGION_LEVELS
from .pois import PoiTable, may_be_poi

PLACES_AROUND = 6000.0                 # metres
TOO_LARGE = ("country", "state", "region", "island", "continent")      # values of `place` of relations that are no towns
WITH_ALL_WAYS = ("multipolygon", "boundary", "site")                   # `type` of relations whose member ways come from outside the box too
WITH_NODES = ("highway", "leisure", "landuse", "natural", "waterway", "water", "railway")      # the query takes all ways with such a tag. Most, such
                                       # as footpaths, are not read, but what lies on them is: a house beyond the edge of the box can count
ADDRESS_KEYS = ("addr:housenumber", "addr:interpolation", "addr:city")


def _among(ids: Sequence[int], i: int) -> bool:
    k = bisect_left(ids, i)
    return k < len(ids) and ids[k] == i


def pbf_elements(path: Union[str, Path], box: Tuple[float, float, float, float], table: Optional[PoiTable] = None) -> Iterator[dict]:
    """The elements of the file for a map of `box` (west, south, east, north), with the points of interest of `table`. ValueError for a file
    that is none or that is not sorted, as the files that one can download are."""
    import numpy
    import osmium

    west, south, east, north = box
    dx, dy = PLACES_AROUND / Plane((south + north) / 2).kx, PLACES_AROUND / METRES_PER_DEGREE
    poi, wanted_at_all = may_be_poi(table) if table else lambda tags: False, _Wanted(table).at_all
    address = lambda tags: any(key in tags for key in ADDRESS_KEYS)

    def inside(at, far: bool = False) -> bool:
        x, y = (dx, dy) if far else (0, 0)
        return at.valid() and west - x <= at.lon <= east + x and south - y <= at.lat <= north + y

    def way(o, tags: Mapping[str, str]) -> dict:
        nodes = array("q", [n.ref for n in o.nodes])
        needed.extend(nodes)
        return {"type": "way", "id": o.id, "nodes": nodes, "tags": tags}

    at = osmium.index.create_map("flex_mem")                          # node -> position, outside of Python
    needed = array("q")                                               # nodes
    tags_of: Dict[int, Mapping[str, str]] = {}                        # of the nodes that a rule reads
    taken, here, roads = array("q"), array("q"), array("q")           # ways: those given, those in the box, and of these the roads
    relations = []
    missing: Dict[int, None] = {}                                     # ways of these relations
    last = (0, 0)
    try:
        for o in osmium.FileProcessor(str(path)).with_locations(at).with_filter(osmium.filter.EmptyTagFilter().enable_for(osmium.osm.NODE)):
            kind = o.type_str()
            if ("nwr".index(kind), o.id) <= last:
                raise ValueError(f"{path}: the file is not sorted by type and id; `osmium sort` does that")
            last = "nwr".index(kind), o.id
            tags = dict(o.tags)
            if kind == "n":
                if "barrier" in tags or wanted_at_all(tags):
                    tags_of[o.id] = tags                              # also outside the box: a way that is taken can have it
                    if inside(o.location, "place" in tags):
                        needed.append(o.id)
            elif kind == "w":
                in_box = any(inside(n.location) for n in o.nodes)
                if in_box:
                    here.append(o.id)
                    if "highway" in tags:
                        roads.append(o.id)
                if (in_box and wanted_at_all(tags)) or ("place" in tags and any(inside(n.location, True) for n in o.nodes)):
                    taken.append(o.id)
                    yield way(o, tags)
                elif in_box and any(key in tags for key in WITH_NODES):
                    needed.extend(n.ref for n in o.nodes if n.ref in tags_of)
            else:
                members = [(m.type, m.ref, m.role) for m in o.members]
                ways, form = [ref for of, ref, _ in members if of == "w"], tags.get("type", "")
                if form.startswith("restriction"):
                    wanted = any(_among(roads, i) for i in ways)
                elif form in ("associatedStreet", "street") and any(of == "n" for of, *_ in members):
                    wanted = True
                else:
                    wanted = (form in ("associatedStreet", "street") or (form == "multipolygon" and area_kind(tags) is not None) or address(tags)
                              or poi(tags) or tags.get("place", TOO_LARGE[0]) not in TOO_LARGE or tags.get("boundary") == "place"
                              or (tags.get("boundary") == "administrative" and tags.get("admin_level") in REGION_LEVELS)
                              ) and any(_among(here, i) for i in ways)
                if wanted:
                    relations.append((o.id, tags, members))
                    needed.extend(ref for of, ref, _ in members if of == "n" and ref in tags_of)
                    if form.startswith("restriction") or form in WITH_ALL_WAYS or address(tags) or "place" in tags:
                        missing.update(dict.fromkeys(i for i in ways if not _among(taken, i)))
        if missing:
            for o in osmium.FileProcessor(str(path), osmium.osm.WAY).with_filter(osmium.filter.IdFilter(missing)):
                yield way(o, dict(o.tags))
    except RuntimeError as e:                                         # what osmium says of a file that is none
        raise ValueError(f"{path}: {e}")

    found = numpy.unique(numpy.frombuffer(needed, "i8")) if needed else ()
    del needed
    for i in found:
        i = int(i)
        try:
            position = at.get(i)
        except KeyError:                                              # the file does not have it
            continue
        node = {"type": "node", "id": i, "lon": position.lon, "lat": position.lat}
        if i in tags_of:
            node["tags"] = tags_of.pop(i)
        yield node
    at.clear()
    names = {"n": "node", "w": "way", "r": "relation"}
    for i, tags, members in relations:
        yield {"type": "relation", "id": i, "tags": tags, "members": [{"type": names[of], "ref": ref, "role": role} for of, ref, role in members]}
