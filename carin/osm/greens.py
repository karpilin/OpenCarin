"""Which parks, woods and meadows the 1 km layer (0x16) gets, and with what outline.

    chosen, left_out = choose_greens(greens, around, LIMITS["usual"])

OpenStreetMap has every clump of trees as an area of its own. The CDs have few small green areas, and those stand alone; the ones
of OpenStreetMap are mostly crumbs of a larger wood beside them. Which small ones the CDs have cannot be told from the tags, so
these rules give about as many as they have, not the same ones. In this order:

  kinds        wood, forest, park, nature reserve, common, village green, meadow and heath. Gardens and grass, when no other tag makes them green, only with a name and
               not on the land of a school. Meadow and heath without a name can be switched off (`meadows`)
  verges       woods and meadows without a name along a motorway and inside its junctions are left out below ALWAYS
  names        a name counts from NAMED_FROM (`carin.osm.ground`) on, for the text on the map and for what follows. A named area that
               lies in a larger named one is a part of it below OWN_NAME
  joining      areas without a counting name that are at most GAP apart are one area; near one with a name that is larger they are a
               part of that
  outline      strips, bays and holes narrower or smaller than STRIP, BAY and HOLE go, see `shapes.plain`
  size         of what is there then, by `Limits`: smaller, narrow or beside a larger one is left out

An area of ALWAYS or more in OpenStreetMap is measured before its strips are cut, and most of it is on the map whatever it is
beside of: its pieces from the limit for woods on, and as many smaller ones as WHOLE of it takes. If the cuts take more than that
from it, it keeps its strips.

All shapes are in metres. Needs shapely.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Dict, List, NamedTuple, Optional, Sequence, Set, Tuple

from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.strtree import STRtree

from .graph import Joined, Tags
from .shapes import Large, closed, parts, plain

PUBLIC = (("leisure", "park"), ("leisure", "common"), ("landuse", "village_green"))
WITH_A_NAME = (("leisure", "garden"), ("landuse", "grass"))           # green only with a name, and then public
MEADOWS = (("landuse", "meadow"), ("natural", "heath"))
OTHERS = (("natural", "wood"), ("landuse", "forest"), ("leisure", "nature_reserve"), ("boundary", "national_park"))
SCHOOLS = (("amenity", "school"), ("amenity", "college"), ("amenity", "kindergarten"), ("landuse", "education"))

# square metres
ALWAYS = 10_000                        # an area of this size is on the map
OWN_NAME = 50_000                      # of a named area inside a larger named one
HOLE = 5_000
ISLAND = 20_000                        # land inside a roundabout or between one-way main roads; named grass on a smaller one is a traffic island
# metres
GAP, STRIP, BAY = 10, 15, 15
EDGE_OF_TOWN = 40                      # an area is in town when more than half of the land this near to it is built-up
WHOLE = 0.6                            # least share of an area of ALWAYS that is drawn


class Limits(NamedTuple):
    """Smallest areas, in m2, and what else a small area must hold."""
    public: float = 300                # parks, commons, village greens, gardens with a name
    grass: float = 1_000               # with a name
    wood_in_town: float = 1_000
    wood: float = 2_500
    in_site: float = 5_000             # inside a golf course, a sports ground and the like
    apart: float = 40                  # metres to every larger green area; public ones only may not touch it, those in a site may
    width: float = 12                  # metres, see `width`
    verges: bool = False               # planting along motorways too


LIMITS = {"few": Limits(2_500, 2_500, 2_500, 2_500), "usual": Limits(), "all": Limits(300, 500, 500, 500, 0, 0, 0, True)}


class Patch(NamedTuple):
    """One area of OpenStreetMap, or several that are one on the map."""
    tags: Tags
    label: Optional[str]               # its name on the map
    shape: BaseGeometry


class Around(NamedTuple):
    """The land that the rules look at."""
    sites: Sequence[BaseGeometry]      # the areas of an own use on the map
    town: BaseGeometry                 # the built-up area
    islands: Sequence[BaseGeometry]    # inside roundabouts and between one-way main roads
    schools: Sequence[BaseGeometry]
    motorways: BaseGeometry            # the land beside motorways and inside their junctions


def is_a(tags: Tags, kinds: Sequence[Tuple[str, str]]) -> bool:
    return any(tags.get(key) == value for key, value in kinds)


def _is_grass(tags: Tags) -> bool:
    """Grass or a garden, and by no other tag a green area as well: a common is one without a name too, whatever grows there."""
    return is_a(tags, WITH_A_NAME) and not is_a(tags, (*PUBLIC, *MEADOWS, *OTHERS))


def _covered(shape: BaseGeometry, by: Sequence[BaseGeometry], tree: STRtree) -> bool:
    """More than half of it lies in one of these."""
    return any(by[i].intersection(shape).area > shape.area / 2 for i in tree.query(shape))


def width(shape: BaseGeometry) -> float:
    """The side of a square; about twice the width of a long strip."""
    return 4 * shape.area / shape.length


def _groups(greens: Sequence[Patch], tree: STRtree, gap: float) -> List[List[int]]:
    """Which areas are one: the first of each group is the largest, and the only one with a name. `greens` go down by size."""
    near = [sorted(int(j) for j in tree.query(g.shape, predicate="dwithin", distance=gap) if j != i) for i, g in enumerate(greens)]
    head: List[Optional[int]] = [i if g.label else None for i, g in enumerate(greens)]
    more = True
    while more:                                                       # from neighbour to neighbour, to the largest one with a name
        more = False
        for i in range(len(greens)):
            if head[i] is None:
                named = [head[j] for j in near[i] if head[j] is not None and head[j] < i]
                if named:
                    head[i], more = min(named), True
    rest = Joined()
    for i in range(len(greens)):
        for j in near[i]:
            if head[i] is None and head[j] is None:
                rest.join(i, j)
    groups: Dict[object, List[int]] = defaultdict(list)
    for i in range(len(greens)):
        groups[head[i] if head[i] is not None else ("rest", rest.top(i))].append(i)
    return [sorted(members, key=lambda i: (greens[i].label is None, i)) for members in groups.values()]


def join_nameless(greens: Sequence[Patch], gap: float = GAP) -> List[Tuple[Patch, List[Patch]]]:
    """Areas that are one on the map, with what each is made of: neighbours without a name, and those beside a larger one with a name.
    The gaps between them are closed."""
    greens = sorted(greens, key=lambda g: -g.shape.area)
    out = []
    for ids in _groups(greens, STRtree([g.shape for g in greens]), gap):
        members = [greens[i] for i in ids]
        whole = members[0].shape if len(ids) == 1 else closed(unary_union([g.shape for g in members]), gap + 0.02)
        out.append((members[0]._replace(shape=whole), members))
    return out


def _candidates(greens: Sequence[Patch], around: Around, limits: Limits, meadows: bool, left_out: Counter) -> List[Patch]:
    schools, motorways = STRtree(around.schools), Large(around.motorways)
    out = []
    for g in greens:
        named = bool(g.tags.get("name"))
        if g.shape.is_empty:
            continue
        if is_a(g.tags, MEADOWS) and not named and not meadows:
            reason = "a meadow without a name"
        elif _is_grass(g.tags) and not named:
            reason = "grass or a garden without a name"
        elif _is_grass(g.tags) and _covered(g.shape, around.schools, schools):
            reason = "on the land of a school"
        elif not (limits.verges or named or is_a(g.tags, PUBLIC) or g.shape.area >= ALWAYS) and (
                motorways.has_most(g.shape)):
            reason = "a wood or meadow beside a motorway"
        else:
            out.append(g)
            continue
        left_out[reason] += 1
    out.sort(key=lambda g: -g.shape.area)
    tree = STRtree([g.shape for g in out])
    for i, g in enumerate(out):                                       # a part of a larger one with a name: `out` goes down by size
        if g.label and g.shape.area < OWN_NAME and any(
                j < i and out[j].label and out[j].shape.intersection(g.shape).area >= WHOLE * g.shape.area for j in tree.query(g.shape)):
            out[i] = g._replace(label=None)
    return out


def _public(g: Patch) -> bool:
    return (is_a(g.tags, PUBLIC) or is_a(g.tags, WITH_A_NAME)) and g.tags.get("access") not in ("private", "no")


def _must_stay(pieces: Sequence[Patch], large: Sequence[BaseGeometry], limits: Limits) -> Set[int]:
    """The pieces that make up most of every large area."""
    out: Set[int] = set()
    tree = STRtree([p.shape for p in pieces])
    for area in large:
        found = sorted(((pieces[i].shape.intersection(area).area, int(i)) for i in tree.query(area)), reverse=True)
        drawn = 0.0
        for share, i in found:
            if drawn < WHOLE * area.area or (share > pieces[i].shape.area / 2 and pieces[i].shape.area >= limits.wood):
                out.add(i)
            drawn += share
    return out


def choose_greens(greens: Sequence[Patch], around: Around, limits: Limits = LIMITS["usual"], meadows: bool = True) -> Tuple[List[Patch], Counter]:
    """The green areas of the map, the largest first, and how many were left out, by reason."""
    left_out: Counter = Counter()
    pieces, large = [], []
    for g, members in join_nameless(_candidates(greens, around, limits, meadows, left_out)):
        shape = plain(g.shape, STRIP, BAY, HOLE)
        own = [m.shape for m in members if m.shape.area >= ALWAYS]
        cut = [s for s in own if shape.intersection(s).area < WHOLE * s.area]
        if cut:
            shape = plain(unary_union([shape, *cut]), 0, BAY, HOLE)
        large += own
        pieces += [g._replace(shape=shape)] if g.label else [g._replace(shape=p) for p in parts(shape)]
    pieces.sort(key=lambda g: -g.shape.area)
    stay = _must_stay(pieces, large, limits)
    tree, sites = STRtree([g.shape for g in pieces]), STRtree(around.sites)
    small = [i for i in around.islands if i.area < ISLAND]
    islands, town = STRtree(small), Large(around.town)
    kept: Set[int] = set()
    for i, g in enumerate(pieces):
        size, public, reason = g.shape.area, _public(g), None
        if _is_grass(g.tags) and _covered(g.shape, small, islands):
            reason = "a traffic island"
        elif size < ALWAYS and i not in stay:
            in_site = _covered(g.shape, around.sites, sites)
            ring = g.shape.buffer(EDGE_OF_TOWN).difference(g.shape)
            in_town = town.has_most(ring)
            least = limits.grass if is_a(g.tags, WITH_A_NAME[1:]) else limits.public if public else limits.wood_in_town if in_town else limits.wood
            apart = 0 if in_site else min(0.1, limits.apart) if public else limits.apart
            if size < least:
                reason = "too small"
            elif width(g.shape) < limits.width:
                reason = "too narrow"
            elif in_site and size < limits.in_site:
                reason = "small and inside a golf course or another ground"
            elif apart and any(int(j) in kept for j in tree.query(g.shape, predicate="dwithin", distance=apart)):
                reason = "small and beside a larger one"
        if reason:
            left_out[reason] += 1
        else:
            kept.add(i)
    return [pieces[i] for i in sorted(kept)], left_out
