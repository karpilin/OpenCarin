"""What a part of a map cannot know: the table of the whole map, that is given to whoever reads a part of it.

    table = make_national(elements of the whole map, read_poi_table())       # of a country: light.national_of_file, the same table without the map in memory
    table.save(folder)                                     and later, in another process:  table = load_national(folder)
    data = read_extract(elements of a part, read_poi_table(), national=table)

A country does not fit into one process, so its map is made in parts. The reader takes every road of a part whole, and still judges some of them
otherwise than the whole map does: which lane joins a street to the largest net, what is no way through, whether a gate closes, what a slip road
is for, where a road far beyond the edge of the part has its next junction, which town most addresses of a postcode district name, and at which road a
point of interest lies. With the table it takes these answers from the whole map instead. What follows from the tags of a way alone (`rules.mark_minor`) and what names pieces of
the graph by their index (`rules.read_bans`) is still worked out for the part.

There is one set of rules: the table is made by the functions that read any other extract (`extract._read_net`), and a map in one piece that is
given its own table is the map without one.

The pieces of a way are in the table in their order along the way. So a piece needs no key, which two pieces of one way could share, and a way that
was cut otherwise is noticed: that is an error, and so is a road that the table does not have.

A point of interest is at the nearest road, or at the one where the drive of its grounds comes out, and that road can be anywhere along large
grounds, or beside another of their sites. A part that lacks it would take another road, which then keeps points of its line beside the object
(`thin.py`): its street tile would not be that of the whole map. So the points of interest of a part are not searched, but are those of the table on
its roads. Each is in every part that has its road.

Three arrays hold what grows with the map: 29 bytes for a piece of road, 8 for a junction, some 150 for a point of interest. They are .npy files,
which are mapped into memory, so that processes side by side share them. The rest, a few objects, is a pickle. All give back every number and text as
it was.
Load only what this program wrote: a pickle can run code.
"""
from __future__ import annotations

import os
import pickle
from dataclasses import dataclass, fields, replace
from itertools import chain
from pathlib import Path
from typing import Collection, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, Union

import numpy

from carin.serializer.poi import Poi

from .extract import _file_net, _read_net, _read_pois, _with_filed
from .graph import Filed, LonLat, Road, split_ways
from .places import PlacePoint
from .pois import PoisFound, PoiTable
from .rules import ALL, Barrier
from .timing import stage
from .walkways import cut_at

PIECE = numpy.dtype([("way", "<i8"), ("start", "<i8"), ("end", "<i8"), ("filed", "<u4"), ("marks", "u1")])
CONNECTOR, RESTRICTED, TRUNKS, SLIP = 1, 2, 4, 3                      # bits of `marks`; from bit SLIP on the role of a slip road
TEXTS = ("name", "brand", "house", "phone", "postcode", "source")     # of a Poi
ARRAYS = ("pieces", "junctions", "pois")
REST = "rest.pickle"


@dataclass(frozen=True, eq=False)
class National:
    pieces: numpy.ndarray              # of PIECE: every piece of road of the finished graph, by way, and along it; `filed` is an index into the next
    junctions: numpy.ndarray           # ids of the nodes where the roads for cars end or meet, before pedestrian streets cut them; sorted
    filed: Tuple[Optional[Filed], ...]
    cuts: Mapping[LonLat, int]         # where pedestrian streets cut roads for cars: position -> node
    strays: frozenset                  # ways that are left out (`extract._strays`)
    barriers: Tuple[Barrier, ...]      # all of them, with what was done
    rules: Mapping[int, str]           # what is said of the map as one: relation -> its word, of the turn restrictions that are understood;
    rules_left_out: Tuple[Tuple[int, str], ...]      # the others with the reason, and `notes` as in MapInput, but those about the ground
    notes: Mapping[str, int]
    places: Tuple[PlacePoint, ...]
    pois: numpy.ndarray                # of `_packed`: every point of interest, by the way of its road
    about_pois: PoisFound              # what there is to say about them, without the points themselves
    latitude: float
    tertiary: str                      # these three are how the whole map was read
    pedestrian: bool
    with_pois: bool

    # -------------------------------------------------------------- files
    def save(self, folder: Union[str, Path]) -> None:
        """One file for each array and one for the rest. Each gets its name when it is complete. That of the rest goes first and comes last, so that
        a table that was broken off, perhaps over an older one, cannot be loaded: the arrays of one mean nothing with the rest of another."""
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / REST).unlink(missing_ok=True)

        def write(name: str, put) -> None:
            part = folder / (name + ".part")
            with open(part, "wb") as file:
                put(file)
            os.replace(part, folder / name)
        for name in ARRAYS:
            write(name + ".npy", lambda file: numpy.save(file, getattr(self, name), allow_pickle=False))
        write(REST, lambda file: pickle.dump({f.name: getattr(self, f.name) for f in fields(self) if f.name not in ARRAYS}, file, 5))

    # -------------------------------------------------------------- what a part asks
    def refuse_other(self, tertiary: str, pedestrian: bool, with_pois: bool) -> None:
        """ValueError when the whole map was read with other options than a part of it."""
        for what, whole, part in (("tertiary", self.tertiary, tertiary), ("pedestrian", self.pedestrian, pedestrian), ("points of interest", self.with_pois, with_pois)):
            if whole != part:
                raise ValueError(f"the table of the whole map was made with {what}: {whole}, and this part is read with {part}")

    def known(self, ways: Collection[int]) -> Set[int]:
        """Those of these ways that the whole map has on it or beside it: that have pieces in its graph."""
        ids = numpy.fromiter(ways, "i8", len(ways))
        first, last = _rows(self.pieces, ids)
        return set(ids[first < last].tolist())

    def roads(self, cars: Sequence[dict], walkways: Sequence[dict], at: Mapping[int, LonLat]) -> Tuple[List[Road], Tuple[Barrier, ...]]:
        """(the pieces of these ways in the graph of the whole map, with their marks and places, in its order; the barriers on those for cars).
        The ways are in the form of `graph.split_ways`. `minor` is not set."""
        ids = numpy.fromiter((w["id"] for w in (*cars, *walkways)), "i8", len(cars) + len(walkways))
        rows: Dict[int, List[tuple]] = {way: self.pieces[a:b][::-1].tolist() for way, a, b in zip(ids.tolist(), *(k.tolist() for k in _rows(self.pieces, ids)))}

        def placed(road: Road) -> Road:
            """With the place of the next row of its way, which has to be about the same piece."""
            row = rows[road.way].pop() if rows[road.way] else None
            if row is None or row[:3] != road.key:
                raise ValueError(f"way {road.way} has a piece from node {road.start} to {road.end} that the table of the whole map does not have there: "
                                 "the table was made from other roads")
            return replace(road, filed=self.filed[row[3]]) if row[3] else road

        nodes = numpy.unique(numpy.fromiter(chain.from_iterable(w["nodes"] for w in cars), "i8"))
        out = []
        for road in split_ways(cars, at, nodes[_found(nodes, self.junctions)].tolist()):
            marks = rows[road.way][-1][4] if rows[road.way] else 0
            if marks:
                road = replace(road, connector=bool(marks & CONNECTOR), restricted=bool(marks & RESTRICTED), trunks=bool(marks & TRUNKS), slip=marks >> SLIP)
            out += map(placed, cut_at([road], self.cuts))
        ends = {n for w in walkways for row in rows[w["id"]] for n in row[1:3]}
        out += map(placed, split_ways(walkways, at, ends))
        left = next((way for way, more in rows.items() if more), None)
        if left is not None:
            raise ValueError(f"way {left} has more pieces in the table of the whole map: the table was made from other roads")
        on_cars = _found(numpy.fromiter((b.node for b in self.barriers), "i8", len(self.barriers)), nodes)
        return out, tuple(b for b, here in zip(self.barriers, on_cars.tolist()) if here)

    def pois_on(self, roads: Iterable[Road]) -> PoisFound:
        """The points of interest on these roads, and what there is to say about those of the whole map."""
        ways = {r.way for r in roads}
        rows = (row for a, b in zip(*(k.tolist() for k in _rows(self.pois, numpy.fromiter(ways, "i8", len(ways))))) for row in self.pois[a:b])
        return self.about_pois._replace(pois=tuple(sorted(map(_unpacked, rows))))


def _rows(array: numpy.ndarray, ways: numpy.ndarray) -> Tuple[numpy.ndarray, numpy.ndarray]:
    """The rows of each of these ways in an array that is sorted by way, from and to."""
    column = array["way"]
    return numpy.searchsorted(column, ways, "left"), numpy.searchsorted(column, ways, "right")


def _packed(pois: Iterable[Poi]) -> numpy.ndarray:
    """An array of these points, sorted by way. Every text has as many bytes as the longest of its kind."""
    pois = sorted(pois, key=lambda p: p.road)
    columns = {name: numpy.array([p.road[i] for p in pois], "i8") for i, name in enumerate(("way", "start", "end"))}
    columns.update((name, numpy.array([getattr(p, name) for p in pois], kind)) for name, kind in (("category", "i8"), ("x", "i8"), ("y", "i8"), ("national", "?")))
    columns.update((name, numpy.array([getattr(p, name).encode() for p in pois], "S")) for name in TEXTS)
    out = numpy.empty(len(pois), [(name, column.dtype) for name, column in columns.items()])
    for name, column in columns.items():
        out[name] = column
    return out


def _unpacked(row: numpy.void) -> Poi:
    values = dict(zip(row.dtype.names, row.item()))
    road = tuple(values.pop(name) for name in ("way", "start", "end"))
    return Poi(road=road, **{name: value.decode() if name in TEXTS else value for name, value in values.items()})


def _found(wanted: numpy.ndarray, there: numpy.ndarray) -> numpy.ndarray:
    """For each number whether it is in the sorted array `there`, which is not empty."""
    k = numpy.searchsorted(there, wanted)
    return there[numpy.minimum(k, len(there) - 1)] == wanted


def load_national(folder: Union[str, Path]) -> National:
    """The table that `National.save` wrote there. Its arrays stay in their files."""
    folder = Path(folder)
    with open(folder / REST, "rb") as file:
        rest = pickle.load(file)
    return National(**{name: numpy.load(folder / (name + ".npy"), mmap_mode="r", allow_pickle=False) for name in ARRAYS}, **rest)


def make_national(elements: Iterable[dict], poi_table: Optional[PoiTable] = None, tertiary: str = ALL, pedestrian: bool = True,
                  latitude: Optional[float] = None) -> National:
    """The table of the map with these elements. The options are those of `extract.read_extract`, and its parts have to be read with the same ones.
    Everything is in memory at once, as when the map is read in one piece, but for the ground."""
    net = _read_net(elements, poi_table, tertiary, pedestrian, latitude)
    junctions = numpy.unique(numpy.array([n for r in net.before_walkways for n in (r.start, r.end)], "i8"))
    stage("towns of the roads")
    graph = _with_filed(net, _file_net(net))
    net = net._replace(graph=graph, before_walkways=())
    stage("points of interest")
    net.data.forget(net.wanted.for_pois)
    pois = _read_pois(net.data, graph.roads, net.places, poi_table, net.plane, net.strays) if poi_table else PoisFound()
    stage("table of the whole map")
    number: Dict[Optional[Filed], int] = {None: 0}
    rows = sorted(((r.way, r.start, r.end, number.setdefault(r.filed, len(number)),
                    CONNECTOR * r.connector | RESTRICTED * r.restricted | TRUNKS * r.trunks | r.slip << SLIP) for r in graph.roads), key=lambda row: row[0])
    return National(pieces=numpy.array(rows, PIECE), junctions=junctions, filed=tuple(number), cuts=net.cuts, strays=frozenset(net.strays),
                    barriers=net.about_roads["barriers"], rules={ban.relation: ban.word for ban in net.about_roads["rules"]},
                    rules_left_out=net.about_roads["rules_left_out"], notes=dict(+net.notes), places=tuple(net.places), pois=_packed(pois.pois), about_pois=pois._replace(pois=()),
                    latitude=net.latitude, tertiary=tertiary, pedestrian=pedestrian, with_pois=poi_table is not None)
