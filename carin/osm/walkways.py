"""Pedestrian streets beside the road graph of the cars.

The official discs have the streets of a town centre that cars may not enter: 74 % of the 29.4 km of `highway=pedestrian` lines in nine
places are on CD 21462, 80 % on DVD 21729, most often in class 6 and closed in both directions. That way a shop there has a street,
its house number can be entered, and no route for a car leads through (`streets.py`, `WALKWAYS` in `graph.py`).

`find_walkways` and `cut_at` put them onto a finished graph, so nothing that is decided about cars (which roads are main roads, what is private, which
barriers close) depends on them. The roads of the cars are only cut where a walkway joins them: the pieces have all marks of the whole
road and lead to the same places. A walkway that hangs on no road of the map is left out, since no route could end there.

Squares (`area=yes`) are not taken: a disc has no record for one, and an outline as a street would run around the square.
"""
from __future__ import annotations

from dataclasses import replace
from typing import Dict, Iterable, List, Mapping, Sequence, Tuple

from .graph import Joined, LonLat, Points, Road, split_ways


def find_walkways(roads: Sequence[Road], ways: Sequence[dict], of_cars: Iterable[dict], at: Mapping[int, LonLat]) -> Tuple[List[Road], Dict[LonLat, int]]:
    """(the pieces of the walkways that hang on a road of the map, where they cut the roads: position -> node).

    `ways` are those that `graph.walkway` takes, `of_cars` the ways that `roads` were made from, in the same form as in `split_ways`."""
    in_roads = {n for w in of_cars for n in w["nodes"]}
    pieces = split_ways(ways, at, in_roads)
    net, on_road = Joined(), "a road"
    ends = {n for r in roads if r.on_map for n in (r.start, r.end)}
    inner = {p for r in roads if r.on_map for p in r.points[1:-1]}
    for r in pieces:
        net.join(r.start, r.end)
        for n in (r.start, r.end):
            if n in ends or (n in in_roads and at[n] in inner):
                net.join(n, on_road)
    joined = [r for r in pieces if net.top(r.start) == net.top(on_road)]
    return joined, {at[n]: n for r in joined for n in (r.start, r.end) if n in in_roads}


def cut_at(roads: Sequence[Road], cuts: Mapping[LonLat, int]) -> List[Road]:
    """The roads, those on the map in pieces that end at the positions of `cuts`."""
    return [part for r in roads for part in (_cut(r, cuts) if r.on_map else [r])]


def _cut(road: Road, cuts: Mapping[LonLat, int]) -> List[Road]:
    """`road` in pieces that end at the positions of `cuts`, which name the nodes there."""
    points = road.points
    at = [0, *(i for i in range(1, len(points) - 1) if points[i] in cuts), len(points) - 1]
    nodes = [road.start, *(cuts[points[i]] for i in at[1:-1]), road.end]
    return [replace(road, start=nodes[k], end=nodes[k + 1], points=Points(points[a:b + 1])) for k, (a, b) in enumerate(zip(at, at[1:]))]
