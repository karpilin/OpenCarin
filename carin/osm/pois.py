"""Points of interest (POIs) from OpenStreetMap: which objects count, what they are called, and at which street they lie.

    table = read_poi_table()                       # poi_categories.toml beside this file, or a user's copy of it
    found = find_pois(objects, roads, ways, at, main_doors, places, table, plane)
    found.pois                                     # carin.serializer.poi.Poi, sorted by category and name
    found.left_out, found.notes                    # what is missing and why; what was changed

`carin.osm.extract.read_extract(elements, table)` calls it with everything out of one Overpass answer.

The rules, with the counts of CD 21462 where they come from it:

  category   by the tags alone, as the table says; an object can be in several.
  position   2 m beside the street, on the side of the object, or of its largest part where the middle is far from all of them. The CD has every one of its POIs so, even hospitals and parks: the
             software leads to the street and tells the side.
  street     of a small object: the one its address names, when that is hardly farther away than the nearest one; else, when it stands
             on a drive or in a car park, the street on which that comes out; else the nearest one. A private street, a road without a
             name and a trunk road behind the house are only taken when no other is about as near. A house number is stored only with
             the street it belongs to.
             Of large grounds: the street from which a road or drive goes in, at the main entrance if one is tagged so, else over the
             shortest drive. The street of the address counts more than a drive to another one. Without a way in: the street nearest
             to the outline.
  name       `name`, else `brand`. Where the table has a default name, else `operator`, else that name and the street. Letters that no
             name on the CD has are left out ("marks spencer"), and a name ends at a word before LONGEST letters.
  twice      an object that is mapped as a node and as an area, or as a building on its grounds, is one POI: the larger object, with the
             tags that it lacks from the smaller one. Objects apart need one name for that, and never two brands; for an object inside
             the other one it is enough that its name is a part of the other name or the other way round.
  centres    category 48, a ring on the map: `town_centres`.

Data from OpenStreetMap is (c) OpenStreetMap contributors, ODbL 1.0, https://www.openstreetmap.org/copyright.
"""
from __future__ import annotations

import heapq
import math
import re
import unicodedata
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import AbstractSet, Callable, Collection, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple, Union

from carin.parser.iso import to_carin, to_wgs84
from carin.serializer.poi import Poi

from .graph import LonLat, Plane, Points, Road, Tags
from .numbers import XY, nearest_on, spelling
from .places import ROUNDING, Outline, PlacePoint, join_rings, signed_area
from .streets import MAIN_CLASS, OFF_MAIN, attributes, disc_text

TABLE = Path(__file__).with_name("poi_categories.toml")
SPEED_CAMERAS = 28                     # a code that the CDs do not have

REACH = 300.0                          # metres from an object to its street
LARGE = 2000.0                         # m2: from this size on the way in counts, not the middle
OUTLINE_REACH = 150.0                  # metres from the outline of large grounds without a way in
ON_A_DRIVE, LONGEST_DRIVE = 60.0, 400.0   # metres: from an object to its drive, and along drives to the street
DETOUR = 100.0                         # metres that this street may be farther away than the nearest one
ADDRESS_DETOUR = 75.0                  # the same for the street of an address; at 50 some places lose the street of their entrance
BESIDE = 2.0                           # metres from the middle of the street
OFF_PRIVATE, OFF_TRUNK, OFF_NAMELESS = 100.0, 80.0, 15.0    # metres that such a road counts as farther away
SAME_PLACE = 60.0                      # metres between two objects of one name that are the same thing
SAME_LETTERS = 5                       # a name from this length on can be part of the other one
LONGEST = 40                           # letters of a name; 99.9 % on CD 21462 have at most 41
LONGEST_HOUSE = 10
CENTRE_REACH = 1500.0                  # metres from the middle of a place to a street listed under it

MOTORWAYS = ("motorway", "motorway_link")
MOTORWAY_SERVICES = ("services", "rest_area")                         # `highway` of what is entered from a motorway
TRUNKS = ("trunk", "trunk_link")
GROUNDS = ("multipolygon", "boundary", "site")                        # `type` of the relations that can be a POI
CLOSED_DOWN = ("disused", "abandoned", "demolished", "closed")        # with the value "yes"
ROAD_WORDS = "(?:road|street|lane|avenue|drive|close|way|hill)"       # behind a word of a name: it is a road and no make of car


# ------------------------------------------------------------------ the table of categories
@dataclass(frozen=True)
class TagRule:
    key: str
    values: AbstractSet[str] = frozenset("*")
    named: bool = True
    with_: Optional[Mapping[str, AbstractSet[str]]] = None                    # at least one of them fits
    unless: Optional[Mapping[str, AbstractSet[str]]] = None                   # none of them fits
    min_area: float = 0

    def fits(self, tags: Tags) -> bool:
        """By the tags; names and `min_area` are the caller's."""
        return (_has(tags, self.key, self.values) and not any(_has(tags, k, v) for k, v in (self.unless or {}).items())
                and (not self.with_ or any(_has(tags, k, v) for k, v in self.with_.items())))


@dataclass(frozen=True)
class Category:
    code: int
    name: str
    on: bool
    tags: Tuple[TagRule, ...]
    default_name: str = ""
    branded: bool = False
    makes: Tuple[str, ...] = ()                                       # brands to look for in names, too
    only_brand: str = ""                                              # in lower case
    one_per_ground: bool = False
    national: Union[bool, Tuple[TagRule, ...]] = False

    def is_national(self, tags: Tags) -> bool:
        return self.national if isinstance(self.national, bool) else any(rule.fits(tags) for rule in self.national)

    def title(self, tags: Tags) -> str:
        """What the object is called; "" when only the default name is left."""
        return tags.get("name") or tags.get("brand") or (self.default_name and tags.get("operator")) or ""

    def brand(self, tags: Tags) -> str:
        """The brand that is stored: of several the first one of `makes`, else the first one of the tag. Without the tag one of `makes`
        that is in the name, unless it is that of a road there, as in "Ford Road Garage". Accents do not count. A place of that name without such a
        word, as in "Old Ford Motors", is taken for the make."""
        if self.only_brand or not self.branded:
            return self.only_brand
        given = [b.strip() for b in tags.get("brand", "").split(";") if b.strip()]
        texts = [f" {_bare(text)} " for text in given] or [re.sub(rf"\S+ (?={ROAD_WORDS}\b)", "", f" {_bare(tags.get('name', ''))} ")]
        return next((make for make in self.makes if any(f" {_bare(make)} " in text for text in texts)), given[0] if given else "")

    def wants(self, tags: Tags) -> List[TagRule]:
        """The rules that an object fits by its tags."""
        return [rule for rule in self.tags if rule.fits(tags) and (self.title(tags) or not rule.named)]


@dataclass(frozen=True)
class TownCentres:
    code: int
    name: str
    on: bool
    places: Tuple[str, ...]
    counted: AbstractSet[int]
    least: int
    within: float
    apart: float


@dataclass(frozen=True)
class PoiTable:
    categories: Tuple[Category, ...]
    centres: TownCentres
    dialling_code: str = ""

    @property
    def names(self) -> Dict[int, str]:
        """code -> what the software calls the category."""
        return {**{c.code: c.name for c in self.categories}, self.centres.code: self.centres.name}

    @cached_property
    def by_tag(self) -> Dict[str, Dict[str, Set[int]]]:
        """key -> value -> indexes of the categories with a rule for that tag, "*" for a rule that takes any value: most objects have no such tag."""
        out: Dict[str, Dict[str, Set[int]]] = defaultdict(lambda: defaultdict(set))
        for i, c in enumerate(self.categories):
            for rule in c.tags:
                for value in rule.values:
                    out[rule.key][value].add(i)
        return {key: dict(values) for key, values in out.items()}

    def refuse_unknown(self, donor_codes: Collection[int]) -> None:
        """ValueError for a category that the disc cannot have: the donor's list lacks it. Speed cameras are the exception."""
        for code, name in sorted(self.names.items()):
            if code not in donor_codes and code != SPEED_CAMERAS:
                raise ValueError(f"table of points of interest: the donor disc has no category {code} ({name}); it has "
                                 f"{', '.join(map(str, sorted(donor_codes)))}")


def _has(tags: Tags, key: str, values: AbstractSet[str]) -> bool:
    value = tags.get(key)
    return value in values or ("*" in values and value not in (None, "no"))


_NUMBER, _WORDS = (int, float), "a list of texts"
_KEYS = {                                                             # part of the table -> key -> (type, must be there)
    "table": {"dialling_code": (str, False), "town_centres": (dict, True), "category": (list, True)},
    "town_centres": {"code": (int, True), "name": (str, True), "on": (bool, True), "places": (_WORDS, True), "counted": (list, True),
                     "least": (int, True), "within": (_NUMBER, True), "apart": (_NUMBER, True)},
    "category": {"code": (int, True), "name": (str, True), "on": (bool, True), "tags": (list, True), "default_name": (str, False),
                 "branded": (bool, False), "makes": (_WORDS, False), "only_brand": (str, False), "one_per_ground": (bool, False), "national": ((bool, list), False)},
    "rule": {"key": (str, True), "values": (_WORDS, False), "named": (bool, False), "with": (dict, False), "unless": (dict, False),
             "min_area": (_NUMBER, False)}}


def _checked(part: str, where: str, given: object) -> dict:
    """`given` when it has the keys and types of _KEYS[part]; else ValueError."""
    if not isinstance(given, dict):
        raise ValueError(f"{where}: this is not a table")
    known = _KEYS[part]
    for key, value in given.items():
        if key not in known:
            raise ValueError(f"{where}: unknown key {key!r}; there are {', '.join(known)}")
        wanted = known[key][0]
        if wanted == _WORDS:
            _words(f"{where}, {key}", value)
        elif not isinstance(value, wanted) or (isinstance(value, bool) and wanted in (int, _NUMBER)):
            kinds = wanted if isinstance(wanted, tuple) else (wanted,)
            words = {bool: "true or false", int: "a whole number", float: "a number", str: "a text", list: "a list", dict: "a table"}
            raise ValueError(f"{where}: {key} must be {' or '.join(words[k] for k in kinds)}")
    missing = [key for key, (_, needed) in known.items() if needed and key not in given]
    if missing:
        raise ValueError(f"{where}: {missing[0]} is missing")
    return given


def _words(where: str, value: object) -> AbstractSet[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{where} must be {_WORDS}")
    return frozenset(value)


def _rule(where: str, given: object) -> TagRule:
    r = _checked("rule", where, given)
    further = {side: {key: _words(f"{where}, {side} {key}", values) for key, values in r.get(side, {}).items()} for side in ("with", "unless")}
    return TagRule(r["key"], frozenset(r.get("values", "*")), r.get("named", True), further["with"], further["unless"], r.get("min_area", 0))


def _category(source: str, given: object) -> Category:
    code = given.get("code", "without a code") if isinstance(given, dict) else "?"
    where = f"{source}, category {code}"
    c = _checked("category", where, given)
    tags = tuple(_rule(f"{where}, tags", rule) for rule in c["tags"])
    if not c.get("default_name") and any(not rule.named for rule in tags):
        raise ValueError(f"{where}: a rule with named = false needs a default_name for the category")
    national = c.get("national", False)
    if isinstance(national, list):
        national = tuple(_rule(f"{where}, national", rule) for rule in national)
    return Category(c["code"], c["name"], c["on"], tags, c.get("default_name", ""), c.get("branded", False), tuple(c.get("makes", ())),
                    c.get("only_brand", "").lower(), c.get("one_per_ground", False), national)


def read_poi_table(path: Union[str, Path] = TABLE) -> PoiTable:
    """The table of a TOML file; what the keys mean is written in poi_categories.toml. ValueError for anything not understood."""
    try:
        import tomllib                                                # new in Python 3.11, and nothing else here needs that
    except ModuleNotFoundError:
        raise ValueError("points of interest need Python 3.11 or newer, for reading their table; an older one can build --without pois")
    try:
        given = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as e:                                           # not TOML, or not UTF-8
        raise ValueError(f"{path}: {e}")
    given = _checked("table", str(path), given)
    centres = _checked("town_centres", f"{path}, town_centres", given["town_centres"])
    if not all(type(code) is int for code in centres["counted"]):
        raise ValueError(f"{path}, town_centres: counted must be a list of category codes")
    categories = tuple(_category(str(path), c) for c in given["category"])
    codes = Counter([centres["code"], *(c.code for c in categories)])
    twice = [code for code, n in codes.items() if n > 1]
    if twice:
        raise ValueError(f"{path}: category {twice[0]} is there twice")
    return PoiTable(categories, TownCentres(centres["code"], centres["name"], centres["on"], tuple(centres["places"]),
                                            frozenset(centres["counted"]), centres["least"], centres["within"], centres["apart"]),
                    given.get("dialling_code", ""))


# ------------------------------------------------------------------ texts
def poi_text(text: str, longest: int = LONGEST) -> str:
    """A name with the letters that the POIs of CD 21462 have: lower case, Latin-1 letters, digits, space ' , and . Anything else is a
    space. A longer one is cut before a word."""
    signs = "".join(" " if unicodedata.category(c) == "So" else c for c in text)          # (TM) and the like would come apart into letters
    plain = disc_text(re.sub("[`\u00b4\u02bb\u02bc]", "'", signs))
    plain = " ".join("".join(c if c.isalnum() or c in "',." else " " for c in plain).split())
    if len(plain) > longest:
        plain = plain[:longest + 1].rsplit(" ", 1)[0][:longest]
    return plain if any(map(str.isalnum, plain)) else ""


def _bare(text: str) -> str:
    """`poi_text` without accents, for comparing."""
    return "".join(c for c in unicodedata.normalize("NFKD", poi_text(text, 10 * LONGEST)) if not unicodedata.combining(c))


def house_number(text: str) -> str:
    """`12A` -> 12a; the first one of `39-41` or `17,19`, as the disc has no other; a house name when it is short enough."""
    first = re.match(r"(\d+)\s*([a-z]?)\b", text.strip().lower())
    if first:
        return (first[1] + first[2])[:LONGEST_HOUSE]
    name = poi_text(text, 2 * LONGEST)
    return name if len(name) <= LONGEST_HOUSE else ""


def phone_number(tags: Tags, dialling_code: str) -> str:
    """`+` and digits, the first of several numbers; "" when it is not a whole number."""
    raw = re.split("[;,/]", tags.get("phone") or tags.get("contact:phone") or "")[0].replace("(0)", "").strip()
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("00") and raw[0] != "+":
        digits = digits[2:]
    elif raw[:1] != "+":
        if not digits.startswith("0") or not dialling_code:
            return ""
        digits = dialling_code + digits[1:]
    return "+" + digits if 10 <= len(digits) <= 15 else ""


def postcode_sector(tags: Tags) -> str:
    """British: `BR7 5AB` -> br7 5, as on the disc; "" for any other."""
    m = re.fullmatch(r"([A-Z]{1,2}\d[A-Z\d]?) ?(\d)[A-Z]{2}", tags.get("addr:postcode", "").upper().strip())
    return f"{m[1]} {m[2]}".lower() if m else ""


# ------------------------------------------------------------------ objects
class PoiObject(NamedTuple):
    """An object with tags, as the extract has it."""
    osm: str                                                          # "n123", "w123", "r123"
    tags: Tags
    position: LonLat                                                  # the middle of an area
    outlines: Tuple[Tuple[Sequence[LonLat], Sequence[int]], ...] = ()    # points of its line or outer ways, and their nodes, if known


class _Shape:
    """An object in metres."""
    __slots__ = ("osm", "tags", "at", "lines", "rings", "_outlines", "box", "size")

    def __init__(self, o: PoiObject, plane: Plane):
        self.osm, self.tags, self.at = o.osm, o.tags, plane(o.position)
        self.lines: List[Tuple[Points, Sequence[int]]] = [(Points(map(plane, points)), nodes) for points, nodes in o.outlines]
        self.rings = [Points(ring) for ring in join_rings(points for points, _ in self.lines)[0]]
        self._outlines: Optional[List[Outline]] = None
        xs, ys = zip(*(p for points, _ in self.lines for p in points)) if self.lines else ((self.at[0],), (self.at[1],))
        self.box = min(xs), min(ys), max(xs), max(ys)
        if len(self.rings) > 1 and self.distance(self.at) > SAME_PLACE:       # a school in several places, say: none of them is in the middle
            xs, ys = zip(*max(self.rings, key=lambda ring: abs(signed_area(ring))))
            self.at = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        self.size = sum(abs(signed_area(r)) for r in self.rings) or (self.box[2] - self.box[0]) * (self.box[3] - self.box[1]) / 2

    def holds(self, p: XY) -> bool:
        x0, y0, x1, y1 = self.box
        if not (self.rings and x0 - ROUNDING <= p[0] <= x1 + ROUNDING and y0 <= p[1] <= y1):
            return False
        if self._outlines is None:
            self._outlines = [Outline([ring]) for ring in self.rings]
        return any(outline.holds(p) for outline in self._outlines)

    def distance(self, p: XY) -> float:
        if not self.lines:
            return math.dist(p, self.at)
        return 0.0 if self.holds(p) else min(nearest_on(p, points)[0] if len(points) > 1 else math.dist(p, points[0]) for points, _ in self.lines)


class _Squares:
    """Things by the squares of a grid that they touch."""
    SIDE = 100.0                                                      # metres
    WIDE = 1000                                                       # squares: what touches more, such as a national park, has a list of its own

    def __init__(self) -> None:
        self.at: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        self.wide: List[Tuple[int, int, int, int, int]] = []          # thing, and its first and last column and row

    def _of(self, x0: float, y0: float, x1: float, y1: float) -> Iterable[Tuple[int, int]]:
        return ((x, y) for x in range(int(x0 // self.SIDE), int(x1 // self.SIDE) + 1) for y in range(int(y0 // self.SIDE), int(y1 // self.SIDE) + 1))

    def add_box(self, thing: int, box: Tuple[float, float, float, float]) -> None:
        x0, y0, x1, y1 = (int(v // self.SIDE) for v in box)
        if (x1 - x0 + 1) * (y1 - y0 + 1) > self.WIDE:
            self.wide.append((thing, x0, y0, x1, y1))
            return
        for square in self._of(*box):
            there = self.at[square]
            if not there or there[-1] != thing:
                there.append(thing)

    def add_line(self, thing: int, points: Sequence[XY]) -> None:
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            self.add_box(thing, (min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)))

    def near(self, p: XY, reach: float) -> List[int]:
        """All things that are at most so far away, and some others."""
        return self.within((p[0] - reach, p[1] - reach, p[0] + reach, p[1] + reach))

    def within(self, box: Tuple[float, float, float, float]) -> List[int]:
        found = set().union(*(self.at.get(square, ()) for square in self._of(*box)))
        if self.wide:
            west, south, east, north = (int(v // self.SIDE) for v in box)
            found.update(thing for thing, x0, y0, x1, y1 in self.wide if x0 <= east and west <= x1 and y0 <= north and south <= y1)
        return sorted(found)


# ------------------------------------------------------------------ streets
class _Place(NamedTuple):
    """Where on the streets something lies."""
    road: int                                                         # index of the piece
    along: float                                                      # 0 at its start, 1 at its end
    left: bool
    away: float                                                       # metres


class _Streets:
    """The pieces of road on the map, and where all other roads (drives, the ways of a car park) come out on them. light.py has the same for a country, which
    it makes in another way: `__init__` there has to follow what is here."""

    def __init__(self, roads: Sequence[Road], ways: Mapping[int, Sequence[int]], at: Mapping[int, LonLat], plane: Plane):
        """`roads` in the order in which `graph.split_ways` makes them; `ways`: nodes of every way with a road, by way."""
        self.roads = roads
        self.lines = [[plane(p) for p in r.points] if r.on_map else [] for r in roads]
        self.squares, self.by_name = _Squares(), defaultdict(set)
        for i, r in enumerate(roads):
            if r.on_map:
                self.squares.add_line(i, self.lines[i])
                self.by_name[spelling(r.name or "")].add(i)
        self.by_name.pop("", None)
        self.boxes = [(min(xs), min(ys), max(xs), max(ys)) for line in self.lines for xs, ys in [tuple(zip(*line)) or ((0.0,), (0.0,))]]

        open_at: Dict[int, int] = {}                                  # node -> piece that anybody may use, the first one with a name if there is any
        self.drives: List[Sequence[int]] = []
        where = Counter()                                             # way -> how many of its nodes the pieces so far have used
        for i, r in enumerate(roads):
            nodes = _different(ways.get(r.way, (r.start, r.end)))
            nodes = nodes[where[r.way]:where[r.way] + len(r.points)]
            where[r.way] += len(r.points) - 1
            if r.highway in MOTORWAYS:
                continue
            if r.on_map and not r.restricted:
                for n in nodes:
                    if n not in open_at or (r.name and not roads[open_at[n]].name):
                        open_at[n] = i
            else:
                self.drives.append(nodes)
        cut = {r.way for r in roads}
        self.drives += [_different(nodes) for way, nodes in sorted(ways.items()) if way not in cut]
        self.drives = [array("q", [n for n in nodes if n in at]) for nodes in self.drives]
        self.drives = [nodes for nodes in self.drives if len(nodes) > 1]
        self.nodes: Dict[int, XY] = {n: plane(at[n]) for nodes in self.drives for n in nodes}
        self.drive_squares = _Squares()
        links: Dict[int, List[Tuple[int, float]]] = defaultdict(list)
        for i, nodes in enumerate(self.drives):
            self.drive_squares.add_line(i, [self.nodes[n] for n in nodes])
            for a, b in zip(nodes, nodes[1:]):
                metres = math.dist(self.nodes[a], self.nodes[b])
                links[a].append((b, metres))
                links[b].append((a, metres))

        self.out: Dict[int, Tuple[float, int]] = {}                   # node -> metres along drives, piece it comes out on
        queue, here = [], (0.0, -1)
        for n, i in open_at.items():
            if n in links:
                queue.append((0.0, n, i))
            elif n in at:                                             # no drive comes here
                here = here if here[1] == i else (0.0, i)
                self.out[n] = here
        del open_at
        heapq.heapify(queue)
        while queue:
            metres, n, i = heapq.heappop(queue)
            if n not in self.out:
                self.out[n] = metres, i
                for other, more in links.get(n, ()):
                    if other not in self.out:
                        heapq.heappush(queue, (metres + more, other, i))

    def on(self, road: int, p: XY) -> _Place:
        away, along, left = nearest_on(p, self.lines[road])
        return _Place(road, along, left, away)

    def nearest(self, p: XY, among: Optional[Collection[int]] = None, reach: float = REACH, motorways: bool = False) -> Optional[_Place]:
        """The nearest piece, or the nearest one of `among`, with the roads that are a last resort farther away than they are."""
        for first in (reach / 6, reach / 2):                          # with one found so near, those farther away need no look
            found = self._nearest(p, among, reach, motorways, first)
            if found and found[0] < first - ROUNDING:
                return found[1]
        found = self._nearest(p, among, reach, motorways, reach)
        return found and found[1]

    def _nearest(self, p: XY, among: Optional[Collection[int]], reach: float, motorways: bool, first: float) -> Optional[Tuple[float, _Place]]:
        """(metres that it counts as, the piece) as `nearest` takes it, of those that are at most `first` away and some others."""
        best, (x, y), near = None, p, []
        for i in self.squares.near(p, first):
            if among is not None and i not in among:
                continue
            x0, y0, x1, y1 = self.boxes[i]
            near.append((math.hypot(max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1)), i))
        near.sort()
        for least, i in near:                                         # no piece is nearer than the box around it
            if least > (reach if best is None else min(reach, best[0][0])) + ROUNDING:
                break
            road = self.roads[i]
            if road.highway in MOTORWAYS and not motorways:
                continue
            place = self.on(i, p)
            cost = (place.away + OFF_PRIVATE * road.restricted + OFF_NAMELESS * (not road.name)
                    + OFF_TRUNK * (among is None and road.highway in TRUNKS)), i
            if place.away <= reach and (best is None or cost < best[0]):
                best = cost, place
        return best and (best[0][0], best[1])

    def beside(self, place: _Place, metres: float = BESIDE) -> XY:
        """The point so far beside the road, on the side of `place`."""
        return _point_on(self.lines[place.road], place.along, metres if place.left else -metres)


def _point_on(line: Sequence[XY], along: float, left: float = 0.0) -> XY:
    """The point at a position from 0 to 1 on a line, or so many metres to the left of it."""
    rest = along * sum(map(math.dist, line, line[1:]))
    for (ax, ay), (bx, by) in zip(line, line[1:]):
        n = math.dist((ax, ay), (bx, by))
        if n and rest <= n + 1e-6:
            ux, uy = (bx - ax) / n, (by - ay) / n
            return ax + ux * rest - uy * left, ay + uy * rest + ux * left
        rest -= n
    return line[-1]


def _different(nodes: Sequence[int]) -> List[int]:
    """Without a node that follows itself, as `graph.split_ways` counts them."""
    return [n for i, n in enumerate(nodes) if i == 0 or n != nodes[i - 1]]


def _tie(o: _Shape, tags: Tags, streets: _Streets, main_doors: Collection[int]) -> Optional[_Place]:
    """The street of an object, by the rules at the top of this file; None without one within REACH. `tags` are its own and those of what
    is the same thing."""
    if tags.get("highway") in MOTORWAY_SERVICES:
        near = [streets.nearest(p, motorways=True) for p in [o.at, *(p for points, _ in o.lines for p in points)]]
        return min(filter(None, near), key=lambda place: place.away, default=None)
    named = streets.by_name.get(spelling(tags.get("addr:street", "")), frozenset())
    if o.size < LARGE:
        street, addressed = streets.nearest(o.at), streets.nearest(o.at, named) if named else None
        if addressed and addressed.away <= street.away + ADDRESS_DETOUR:     # else that street is a square of shops without cars, say
            return addressed
        return _over_a_drive(o, streets, street) or street

    def way_in(p: XY, n: int) -> Tuple[tuple, XY, int]:
        metres, road = streets.out[n]
        return (n not in main_doors, bool(named) and road not in named, metres + OFF_NAMELESS * (not streets.roads[road].name)), p, road

    ways_in = [way_in(p, n) for points, nodes in o.lines for p, n in zip(points, nodes) if n in streets.out]
    if not ways_in:                                                   # drives that begin inside, or cross the outline without a common node
        ways_in = [way_in(streets.nodes[n], n) for i in streets.drive_squares.within(o.box) for n in streets.drives[i]
                   if n in streets.out and o.holds(streets.nodes[n])]

    def at_the_outline(among: Optional[Collection[int]]) -> Optional[_Place]:
        near = [streets.nearest(p, among, OUTLINE_REACH) for points, _ in o.lines for p in points]
        return min(filter(None, near), key=lambda place: place.away, default=None)

    rank, p, road = min(ways_in, default=(None, None, None))
    addressed = at_the_outline(named) if named and not (rank and not rank[0]) and road not in named else None
    if addressed or not ways_in:
        return addressed or at_the_outline(None)
    return streets.on(road, p)


def _over_a_drive(o: _Shape, streets: _Streets, street: Optional[_Place]) -> Optional[_Place]:
    """The street on which the drive or car park comes out where a small object stands: much nearer to that than to `street`, the nearest one."""
    near = [(nearest_on(o.at, [streets.nodes[n] for n in streets.drives[i]])[0], i) for i in streets.drive_squares.near(o.at, ON_A_DRIVE)]
    if street is None or not near or min(near)[0] >= street.away / 2:
        return None
    ends = [(math.dist(o.at, streets.nodes[n]) + streets.out[n][0], *streets.out[n]) for n in streets.drives[min(near)[1]] if n in streets.out]
    if not ends or min(ends)[1] >= LONGEST_DRIVE:
        return None
    place = streets.on(min(ends)[2], o.at)
    return place if place.away <= street.away + DETOUR else None


# ------------------------------------------------------------------ all of it
class PoisFound(NamedTuple):
    pois: Tuple[Poi, ...] = ()
    left_out: Tuple[Tuple[int, str, str], ...] = ()                   # (category, OSM object, reason)
    notes: Mapping[str, int] = {}                                     # counts of what was changed
    twice: Tuple[Tuple[int, str, str], ...] = ()                      # (category, OSM object, the larger one that is the same thing)


def poi_categories(tags: Tags, table: PoiTable) -> Dict[int, float]:
    """category -> least size in m2, of an object with these tags; also categories that are switched off."""
    possible: Set[int] = set()
    for key in table.by_tag.keys() & tags.keys():
        possible.update(table.by_tag[key].get(tags[key], ()), table.by_tag[key].get("*", ()))
    if not possible or any(tags.get(key) == "yes" for key in CLOSED_DOWN) or tags.get("shop") == "vacant":
        return {}
    return {c.code: min(rule.min_area for rule in rules) for c in map(table.categories.__getitem__, sorted(possible))
            for rules in [c.wants(tags)] if rules}


def may_be_poi(table: PoiTable) -> Callable[[Tags], bool]:
    """A quick look at single tags: False only for objects that `poi_categories` gives no category."""
    asked: Dict[str, Set[str]] = defaultdict(set)
    for category in table.categories:
        for rule in category.tags:
            asked[rule.key].update(rule.values)
    asked = dict(asked)
    return lambda tags: any(key in tags and ("*" in values or tags[key] in values) for key, values in asked.items())


def _brands(tags: Tags) -> Set[str]:
    return {spelling(b) for b in tags.get("brand", "").split(";")} - {""}


def _same(o: _Shape, other: _Shape, tags: Tags, category: Category) -> bool:
    """Whether an object is the same thing as a larger one, which has these tags by now."""
    a, b = spelling(o.tags.get("name", "")), spelling(tags.get("name", ""))
    if not (a and b) and category.one_per_ground and other.holds(o.at):
        return True
    ours, theirs = _brands(o.tags), _brands(tags)
    if not (a and b) or (ours and theirs and not ours & theirs):
        return False
    if a == b:
        return other.distance(o.at) <= SAME_PLACE
    return min(len(a), len(b)) >= SAME_LETTERS and (a in b or b in a) and other.holds(o.at)


def _together(tags: Tags, more: Tags) -> Tags:
    """The tags of an object with those that it lacks from another one. An address stays whole: a house number goes with its street."""
    street, other = (spelling(t.get("addr:street", "")) for t in (tags, more))
    address = lambda t: {k: v for k, v in t.items() if k.startswith("addr:")}
    if other and not street:
        return {**more, **tags, **address(more)}
    if street and other and street != other:
        more = {k: v for k, v in more.items() if k not in address(more)}
    return {**more, **tags}


def _once(shapes: Iterable[_Shape], category: Category) -> Tuple[List[Tuple[_Shape, Tags]], List[Tuple[int, str, str]]]:
    """The objects of a category with their tags, each thing once, and those that are the same thing as another one."""
    kept: List[Tuple[_Shape, Tags]] = []
    twice: List[Tuple[int, str, str]] = []
    squares = _Squares()
    for o in sorted(shapes, key=lambda o: (-o.size, o.osm)):
        for k in squares.near(o.at, SAME_PLACE):
            other, tags = kept[k]
            if _same(o, other, tags, category):
                kept[k] = other, _together(tags, o.tags)
                twice.append((category.code, o.osm, other.osm))
                break
        else:
            squares.add_box(len(kept), o.box)
            kept.append((o, o.tags))
    return kept, twice


def _of_brand(tags: Tags, brand: str) -> bool:
    if tags.get("brand"):
        return brand in (b.strip().lower() for b in tags["brand"].split(";"))
    return brand in poi_text(tags.get("name", "")).split()


def find_pois(objects: Iterable[PoiObject], roads: Sequence[Road], ways: Mapping[int, Sequence[int]], at: Mapping[int, LonLat],
              main_doors: Collection[int], places: Iterable[PlacePoint], table: PoiTable, plane: Plane, streets: Optional[_Streets] = None,
              shelf: Callable[[], Iterable[_Shape]] = list) -> PoisFound:
    """The POIs among `objects`.

    `roads` are all pieces of the graph in its order, `ways` the nodes of every road of the extract, drives too, `at` the positions of
    the nodes, and `main_doors` the nodes tagged entrance=main. Who has made the `streets` of them already gives these, and `ways` and `at` are not looked at.
    The objects of a category wait on a `shelf`, something with `append`."""
    left_out: List[Tuple[int, str, str]] = []
    notes: Counter = Counter()
    shapes: Dict[int, Iterable[_Shape]] = defaultdict(shelf)
    category = {c.code: c for c in table.categories}
    for o in objects:
        if o.osm[0] == "r" and o.tags.get("type") not in GROUNDS:     # a route is no place: "Watling Street" is historic
            continue
        shape = None
        for code, least in poi_categories(o.tags, table).items():
            if not category[code].on:
                left_out.append((code, o.osm, "switched off in the table"))
                continue
            shape = shape or _Shape(o, plane)
            if not least or (shape.lines and shape.size >= least):
                shapes[code].append(shape)

    streets = streets or _Streets(roads, ways, at, plane)
    pois: List[Poi] = []
    twice: List[Tuple[int, str, str]] = []
    for code in sorted(shapes):
        c, found = category[code], list(shapes.pop(code))
        if c.only_brand:
            left_out += [(code, o.osm, f"not of the brand {c.only_brand}") for o in found if not _of_brand(o.tags, c.only_brand)]
            found = [o for o in found if _of_brand(o.tags, c.only_brand)]
        once, same = _once(found, c)
        twice += same
        for o, tags in once:
            place = _tie(o, tags, streets, main_doors)
            if place is None:
                left_out.append((code, o.osm, f"no street within {REACH:.0f} m"))
                continue
            road = roads[place.road]
            title = c.title(tags)
            if not title:
                title = f"{c.default_name} {tags.get('addr:street') or road.name or ''}"
                notes["without a name, called after the street"] += 1
            name = poi_text(title)
            if not name:
                left_out.append((code, o.osm, "no letter of its name can be stored"))
                continue
            position = streets.beside(place)
            addressed = spelling(tags.get("addr:street", "")) in ("", spelling(road.name or ""))       # else it is a number of another street
            pois.append(Poi(code, name, *to_carin(position[0] / plane.kx, position[1] / plane.ky), road.key, poi_text(c.brand(tags)),
                            house_number(tags.get("addr:housenumber", "")) if addressed else "", phone_number(tags, table.dialling_code), postcode_sector(tags),
                            c.is_national(tags), o.osm))
    if table.centres.on and pois:
        rings, without = town_centres(places, roads, pois, table.centres, plane)
        pois += rings
        left_out += without
    return PoisFound(tuple(sorted(pois)), tuple(left_out), dict(+notes), tuple(twice))


def town_centres(places: Iterable[PlacePoint], roads: Sequence[Road], pois: Sequence[Poi], rule: TownCentres, plane: Plane
                 ) -> Tuple[List[Poi], List[Tuple[int, str, str]]]:
    """(a POI on the road at the middle of each place that has enough of `pois` around it, the places left out with the reason).

    The road is chosen like the destination "town without a street" (`streets.centre_street`): a named one listed under the place, a
    main road rather than another one that is a little nearer, and a pedestrian street only where there is nothing else."""
    of_place: Dict[str, array] = defaultdict(lambda: array("q"))
    wanted = [p for p in places if p.kind in rule.places and poi_text(p.name)]
    names, called = {disc_text(p.name) for p in wanted} - {""}, {}
    for i, r in enumerate(roads):
        if r.on_map and r.filed:
            if r.filed not in called:
                called[r.filed] = names & {disc_text(r.filed.town), disc_text(r.filed.district)}
            for name in called[r.filed]:
                of_place[name].append(i)

    lively = _Squares()
    spots = [plane(to_wgs84(p.x, p.y)) for p in pois if p.category in rule.counted]
    for k, (x, y) in enumerate(spots):
        lively.add_box(k, (x, y, x, y))
    rings: List[Tuple[Poi, XY]] = []
    left_out = []
    for place in sorted(wanted, key=lambda p: (rule.places.index(p.kind), -p.population, p.osm)):
        middle, best = plane(place.position), None
        for i in of_place.get(disc_text(place.name), ()):
            r = roads[i]
            away, along, _ = nearest_on(middle, [plane(p) for p in r.points])
            rank = r.on_foot, not r.name, away + OFF_MAIN * (attributes(r).road_class > MAIN_CLASS), i, away, along
            best = min(best, rank) if best else rank
        if best is None or best[4] > CENTRE_REACH:                    # the places come from a larger area than the roads
            continue
        *_, nearest, _, along = best
        spot = _point_on([plane(p) for p in roads[nearest].points], along)
        if sum(math.dist(spot, spots[k]) < rule.within for k in lively.near(spot, rule.within + 1)) < rule.least:
            left_out.append((rule.code, place.osm, "fewer shops and the like around it than a town centre has"))
        elif any(math.dist(spot, p) < rule.apart for _, p in rings):
            left_out.append((rule.code, place.osm, "too near to the centre of a larger place"))
        else:
            x, y = to_carin(spot[0] / plane.kx, spot[1] / plane.ky)
            rings.append((Poi(rule.code, poi_text(place.name), x, y, roads[nearest].key, source=place.osm), spot))
    return [poi for poi, _ in rings], left_out
