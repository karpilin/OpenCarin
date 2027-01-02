"""The tables of a whole map that have a row for every street or point of interest, packed in arrays: what the join of a country (join.py) works with.

    texts = Texts()
    runs = StreetRuns(texts)
    runs.add(rows, labels)                       the table `runs` of a cell (cells.py) with its labels, for every cell
    lists, left_out = runs.lists(keys, home)     the lists of the destination entry, `StreetLists`
    lists[town]                                  {Street: [run, ...]}, made when it is asked for

    pois = TiedRows(texts)
    pois.add(entries)                            `TiedPois.tied` of a cell, for every cell
    pois.once(keys)                              all of them in order, numbered, each once, as a sequence of `Poi`

A street takes some 40 bytes here and a point of interest 90, and a text is there once. As objects of Python they take ten times as much. The rules are those of a map in one piece: each town
is given by itself to `disc.town_lists` and `disc.fit_streets`, and the points as a sequence to `carin.serializer.poi`.
"""
from __future__ import annotations

from array import array
from operator import attrgetter
from typing import Collection, Dict, Iterator, List, Mapping, NamedTuple, Sequence, Tuple

import numpy

from carin.serializer.numbers import NO_NUMBER, Range
from carin.serializer.poi import Poi
from carin.serializer.search import Street, Town

from .disc import LinksLeftOut, fit_streets, town_lists
from .streets import Key, Label

LABEL = ("town", "region", "name", "district")                            # the texts by which a street is filed, in the order of the columns
RUN = numpy.dtype([("label", "<u4"), ("tile", "<u4"), ("offset", "<u2"), ("count", "<u4"), ("numbers", "<u2", (4,))])        # tile: its place among all keys
POI_TEXTS = ("name", "brand", "house", "phone", "postcode", "source", "street", "district", "town", "region")
POI = numpy.dtype([("category", "<i4"), ("x", "<i4"), ("y", "<i4"), ("way", "<i8"), ("start", "<i8"), ("end", "<i8"), ("national", "?"), ("number", "<u4"), ("tile", "<u4"),
                   ("segment", "<u4"), ("side", "u1"), *((text, "<u4") for text in POI_TEXTS)])
AT_A_TIME = 4096                                                          # rows that are objects at one time when all are looked at


class Texts:
    """Texts by number, each once."""

    def __init__(self):
        self._numbers: Dict[str, int] = {}
        self._texts: List[str] = []

    def number(self, text: str) -> int:
        """That of the text; a new one gets the next."""
        found = self._numbers.setdefault(text, len(self._texts))
        if found == len(self._texts):
            self._texts.append(text)
        return found

    def __getitem__(self, number: int) -> str:
        return self._texts[number]

    def order(self, column: numpy.ndarray) -> numpy.ndarray:
        """For each of these numbers the place of its text in the order of all texts in the column."""
        found, where = numpy.unique(column, return_inverse=True)
        places = numpy.empty(len(found), "u4")
        places[sorted(range(len(found)), key=[self._texts[i] for i in found.tolist()].__getitem__)] = numpy.arange(len(found), dtype="u4")
        return places[where]


def places_of(keys: numpy.ndarray, columns: numpy.ndarray, rows: numpy.ndarray) -> numpy.ndarray:
    """The place of each of these tiles among `keys`, a sorted array of (column, row). All have to be there."""
    packed = lambda column, row: (column.astype("i8") << 32) + row
    there, wanted = packed(keys[:, 0], keys[:, 1]), packed(columns, rows)
    found = numpy.searchsorted(there, wanted)
    if len(wanted) and (found.max() >= len(there) or (there[found] != wanted).any()):
        raise ValueError("a table names a street tile that no cell has")
    return found


# ------------------------------------------------------------------ streets
class PackedRun(NamedTuple):
    """A `disc.Run`, and where it stands in the table."""
    tile: Key
    offset: int
    count: int
    row: int


class StreetRuns:
    """The runs of named streets of all cells."""

    def __init__(self, texts: Texts):
        self._texts = texts
        self._rows: List[Tuple[numpy.ndarray, numpy.ndarray, numpy.ndarray]] = []          # of each cell: RUN without the tile, columns and rows of the tiles
        self._labels: List[numpy.ndarray] = []
        self._count = 0

    def add(self, runs: numpy.ndarray, labels: Sequence[Label]) -> None:
        number, texts_of = self._texts.number, attrgetter(*LABEL)
        found = numpy.array([tuple(map(number, texts_of(label))) for label in labels], "u4").reshape(-1, len(LABEL))
        rows = numpy.empty(len(runs), RUN)
        rows["label"], rows["tile"] = runs["label"] + self._count, 0
        for column in ("offset", "count", "numbers"):
            rows[column] = runs[column]
        self._rows.append((rows, runs["column"].copy(), runs["row"].copy()))
        self._labels.append(found)
        self._count += len(labels)

    def lists(self, keys: numpy.ndarray, home: Town) -> Tuple["StreetLists", LinksLeftOut]:
        """All lists of the map, as `town_lists` makes them of all runs and `fit_streets` leaves them. `keys` are those of all street tiles in order, `home` the town
        that has a list when no street has a name. The runs of the cells are given away for it."""
        labels, same = numpy.unique(numpy.concatenate(self._labels or [numpy.empty((0, len(LABEL)), "u4")]), axis=0, return_inverse=True)
        runs = numpy.concatenate([rows for rows, *_ in self._rows] or [numpy.empty(0, RUN)])
        runs["tile"] = places_of(keys, *(numpy.concatenate([entry[i] for entry in self._rows] or [numpy.empty(0, "i4")]) for i in (1, 2)))
        runs["label"] = same.reshape(-1)[runs["label"]]
        self._rows, self._labels = [], []
        return _filed(self._texts, labels, runs[numpy.lexsort((runs["offset"], runs["tile"]))], keys, home)


def _filed(texts: Texts, labels: numpy.ndarray, runs: numpy.ndarray, keys: numpy.ndarray, home: Town) -> Tuple["StreetLists", LinksLeftOut]:
    """`labels` are rows of LABEL, each once and in order; `runs` are in the order of the map, every label has one.

    A list follows from the labels that are filed in its town, and from those whose district it is. Several towns can have a district of its name; then the order in
    which the map has their streets counts, as it does when all lists are made at once."""
    order = numpy.argsort(runs["label"], kind="stable")                                   # the runs by label
    ends = numpy.cumsum(numpy.bincount(runs["label"], minlength=len(labels)))
    starts = ends - numpy.diff(ends, prepend=0)
    first = order[starts] if len(labels) else order                                       # of each label
    street = numpy.flatnonzero(numpy.append(True, (labels[1:, :3] != labels[:-1, :3]).any(axis=1))) if len(labels) else numpy.empty(0, "i8")
    seen = numpy.repeat(numpy.minimum.reduceat(first, street), numpy.diff(numpy.append(street, len(labels)))) if len(labels) else first    # of each town and name

    town, region, _, district = (labels[:, i].astype("u8") for i in range(4))
    own, other = town << numpy.uint64(32) | region, district << numpy.uint64(32) | town
    also = numpy.flatnonzero((district != texts.number("")) & (own != other))
    codes, where = numpy.unique(numpy.concatenate((own, other[also])), return_inverse=True)
    of_town = numpy.concatenate((numpy.arange(len(labels)), also))
    of_town = of_town[numpy.argsort(where.reshape(-1), kind="stable")]                     # the labels by town
    last = numpy.cumsum(numpy.bincount(where.reshape(-1), minlength=len(codes))).tolist()

    out, left_out, at = StreetLists(texts, labels, runs, keys), {}, 0
    for code, end in zip(codes.tolist(), last):
        name = Town(texts[code >> 32], texts[code & 0xFFFFFFFF])
        found = []
        for i, place in zip(of_town[at:end].tolist(), seen[of_town[at:end]].tolist()):
            label = Label(**{column: texts[text] for column, text in zip(LABEL, labels[i].tolist())})
            found += [(place, row, label) for row in order[starts[i]:ends[i]].tolist()]
        at = end
        found.sort(key=lambda entry: entry[:2])
        counts = runs["count"][[row for _, row, _ in found]].tolist()
        streets = town_lists((label, (None, None, count, row)) for (_, row, label), count in zip(found, counts)).get(name)
        if streets is not None:
            kept, cut = fit_streets(streets)
            out._add(name, kept)
            left_out.update(((name, street), n) for street, n in cut.items())
    if not len(out):
        out._add(home, {})
    return out, left_out


class StreetLists(Mapping[Town, "Mapping[Street, Sequence[PackedRun]]"]):
    """The lists of the destination entry. They are in arrays; that of a town is made when it is asked for."""

    def __init__(self, texts: Texts, labels: numpy.ndarray, runs: numpy.ndarray, keys: numpy.ndarray):
        self._texts, self._labels, self._runs, self._keys = texts, labels, runs, keys
        self._towns: Dict[Town, Tuple[int, int]] = {}                     # its first entry and the one behind its last
        self._streets = array("I")                                        # of each entry: name, locality, end of its runs in `_picked`
        self._picked = array("I", [])                                     # rows of `_runs`

    def _add(self, town: Town, streets: Mapping[Street, Sequence[tuple]]) -> None:
        before = self.entries
        for street, found in streets.items():
            self._picked.extend(run[3] for run in found)
            self._streets.extend((self._texts.number(street.name), self._texts.number(street.locality), len(self._picked)))
        self._towns[town] = before, self.entries

    def __getitem__(self, town: Town) -> Dict[Street, List[PackedRun]]:
        out, (first, last) = {}, self._towns[town]
        at = start = self._streets[3 * first - 1] if first else 0
        rows = self._picked[start:self._streets[3 * last - 1] if last else 0]
        found = self._runs[numpy.frombuffer(rows, "u4")] if rows else self._runs[:0]
        runs = [PackedRun(tuple(key), offset, count, row) for key, offset, count, row in
                zip(self._keys[found["tile"]].tolist(), found["offset"].tolist(), found["count"].tolist(), rows)]
        for i in range(first, last):
            name, locality, end = self._streets[3 * i:3 * i + 3]
            out[Street(self._texts[name], self._texts[locality])] = runs[at - start:end - start]
            at = end
        return out

    def __contains__(self, town: object) -> bool:
        return town in self._towns

    def __iter__(self) -> Iterator[Town]:
        return iter(self._towns)

    def __len__(self) -> int:
        return len(self._towns)

    @property
    def entries(self) -> int:
        """Of all lists together."""
        return len(self._streets) // 3

    @property
    def links(self) -> int:
        return len(self._picked)

    def numbers(self, run: PackedRun) -> Range:
        """Its house numbers."""
        return tuple(self._runs["numbers"][run.row].tolist())

    def streets(self) -> Tuple[int, int]:
        """How many streets there are, by town and name, and how many of them have a house number."""
        found, where = numpy.unique(self._labels[:, [LABEL.index("town"), LABEL.index("name")]], axis=0, return_inverse=True)
        numbered = (self._runs["numbers"] != NO_NUMBER).any(axis=1)
        return len(found), len(numpy.unique(where.reshape(-1)[self._runs["label"][numbered]]))


# ------------------------------------------------------------------ points of interest
class PackedPois(Sequence[Poi]):
    """Points of interest in an array; each is made when it is asked for."""

    def __init__(self, texts: Texts, rows: numpy.ndarray, keys: Sequence[Key]):
        """`rows` are POI; `keys` are those of all street tiles in order."""
        self._texts, self._rows, self._keys = texts, rows, keys

    def _poi(self, row: tuple) -> Poi:
        category, x, y, way, start, end, national, number, tile, segment, side, *texts = row
        name, brand, house, phone, postcode, source, street, district, town, region = map(self._texts.__getitem__, texts)
        return Poi(category, name, x, y, (way, start, end), brand, house, phone, postcode, national, source, number, self._keys[tile], segment, side, street, district, town, region)

    def __getitem__(self, place: int) -> Poi:
        return self._poi(self._rows[place].item())

    def __iter__(self) -> Iterator[Poi]:
        for at in range(0, len(self._rows), AT_A_TIME):
            yield from map(self._poi, self._rows[at:at + AT_A_TIME].tolist())

    def __len__(self) -> int:
        return len(self._rows)

    def picked(self, places: Sequence[int], bare: Collection[int] = ()) -> "PackedPois":
        """As `carin.serializer.poi.picked`."""
        rows = self._rows
        if bare:
            rows = rows.copy()
            rows["brand"][list(bare)] = self._texts.number("")
        return PackedPois(self._texts, rows[numpy.fromiter(places, "i8", len(places))], self._keys)


class TiedRows:
    """The points of interest of all cells, each tied to its segment."""
    _OWN = numpy.dtype([("x", "<i4"), ("y", "<i4"), ("metres", "<f8")])   # the place that the whole map has for it, and how far its segment is from that

    def __init__(self, texts: Texts):
        self._texts = texts
        self._rows: List[numpy.ndarray] = []
        self._own: List[numpy.ndarray] = []
        self._tiles: List[numpy.ndarray] = []

    def add(self, entries: Sequence[Tuple[Poi, Poi, float]]) -> None:
        """Entries as in `cells.TiedPois.tied`."""
        number, texts_of = self._texts.number, attrgetter(*POI_TEXTS)
        self._rows.append(numpy.array([(there.category, there.x, there.y, *poi.road, there.national, 0, 0, there.segment, there.side, *map(number, texts_of(there)))
                                       for poi, there, _ in entries], POI))
        self._own.append(numpy.array([(poi.x, poi.y, metres) for poi, _, metres in entries], self._OWN))
        self._tiles.append(numpy.array([there.tile for _, there, _ in entries], "i4").reshape(-1, 2))

    def once(self, keys: numpy.ndarray) -> PackedPois:
        """Every object of OpenStreetMap once in each category, in the order of the whole map, which gives its number. Of several, the one that is nearest to its road stays; of equally
        near ones that on the road with the lower key. Cells that take their points from one table of the whole map (national.py) do not give an object twice; if they
        ever differ, a menu would list it twice."""
        rows, own, tiles = (numpy.concatenate(parts) if parts else numpy.empty(shape, kind) for parts, shape, kind in
                            ((self._rows, 0, POI), (self._own, 0, self._OWN), (self._tiles, (0, 2), "i4")))
        self._rows, self._own, self._tiles = [], [], []
        rows["tile"] = places_of(keys, tiles[:, 0], tiles[:, 1])
        best = numpy.lexsort((rows["end"], rows["start"], rows["way"], own["metres"], rows["category"], rows["source"]))
        again = numpy.zeros(len(rows), "?")
        again[1:] = (rows["source"][best[1:]] == rows["source"][best[:-1]]) & (rows["category"][best[1:]] == rows["category"][best[:-1]])
        kept = best[~again]
        rows, own = rows[kept], own[kept]
        by_text = {text: self._texts.order(rows[text]) for text in ("name", "brand", "house", "phone", "postcode", "source")}
        order = numpy.lexsort((by_text["source"], rows["national"], by_text["postcode"], by_text["phone"], by_text["house"], by_text["brand"],          # the last one counts most
                               rows["end"], rows["start"], rows["way"], own["y"], own["x"], by_text["name"], rows["category"]))
        rows = rows[order]
        rows["number"] = numpy.arange(1, len(rows) + 1)
        return PackedPois(self._texts, rows, [tuple(key) for key in keys.tolist()])
