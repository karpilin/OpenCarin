#!/usr/bin/env python3
"""Structure check of a map disc made by tools/build_osm_disc.py. Exit code 0 only when every rule holds.

    python tools/verify/check_osm_disc.py IMAGE [--osm OSM.json [--roads-only] [--tertiary RULE] | --graph GRAPH.json] [--partial]
                                                [--without pedestrian] [--road-tolerance M] [--area-tolerance M] [--pond M2] [--meadows named|all]
                                                [--far-line-tolerance LAYER:M,...] [--rings main|all]
                                                [--donor DONOR.img] [--max N] [--jobs N]
    python tools/verify/check_osm_disc.py IMAGE --chains

The image is read with carin.parser and the small parsers below; no code of the builder (carin/osm, carin/serializer) is used,
also not for the OpenStreetMap filter, the meaning of its tags and the spelling of names, which are written down here a second
time on purpose.

Always checked:
  ISO 9660   volume id, volume set id, both-endian fields, directory, path tables, length; CD-ID; OpenStreetMap attribution
  database   superblock, block chain, 0x07 with its parameters, grids 0x08 / 0x09, BLOCK_MAP; every BLOCK_ID named anywhere is a
             block of the image with that type and length; every tile is reached through the grid and lies where the grid says
  tiles      0x00: Tile00.check() (node order, level groups, cycles), twins of the edge nodes, bearings, alignment, size; names,
             road numbers, towns and districts with the name index and the closing records; one run per street and class
  junctions  0x00 to 0x03, from the bytes alone and without Tile00 (`RoadBytes`, `chain_faults`): the segments at a node are a chain that has each
             of them once; at an edge node (section 6) it ends with 0, however many there are, at any other node it comes back to its first. The
             closing record of section 4 names the first node of the last segment on the coarse levels, and nothing on the street level. An
             inner node of a coarse tile has no edge bit 0x2000. A roundabout has the form of way of no motorway and no slip road. All this holds on
             the whole GB CD GBR_IR_13_14. One rule is of our builder alone: an edge node has one segment on each side. The CD has 7,572
             with more; whether the roads meet there was not looked at. The builder never puts two there. --chains looks at all this alone, for any disc,
             --junctions for one of ours, and with --osm also for roads that meet on the disc only
  numbers    0x04 and the header fields that lead to it: one record per segment, ends and schemes, the mark on the segment
  rules      section 10: a ban starts where its road can be left and leads to a road that can be entered, directly or over roads
             of junction type 9; closed passages have an entry each way; no ordinary street lies behind class 6. Pedestrian streets, and
             only they, are closed in both directions
  coarse     the road level 0x03: every street segment of the classes 0 to 2 is in one coarse segment, which has the length, bearings,
             attributes and bans of its street segments; node flags, parents, cells, twins; the level hangs together. The distances to
             coarse levels in the street tiles say "none" for every level that is not there
  ground     the six scale layers: categories, shares of the vertices, rings, sizes, order, names and road numbers, 16 KB. Every road of
             class 0 to 2 is a line of 0x16 and 0x15, with a number or without, with --rings main a roundabout only in class 0 and 1, and no line of
             these layers lies on a street of class 3 or lower. From 0x15 on a line has fewer points: each of them lies on a street of its
             classes (`FAR_CLASSES`), no such street is farther than --far-line-tolerance from the lines, every junction has a point with as
             many lines as roads, and no line ends where the roads go on (`_far_lines`). The same for rivers, against those of 0x16. The
             far layers have only large areas (`SMALLEST`), and no built-up area is the same as a ground of an own use
  search     when there are blocks 0x0C to 0x0F: from the country letters down to every link of every street. A town lists the
             streets of its segments, and only them; links land on segments of their street and have the range of their numbers
  points     points of interest, when there are blocks 0x10: the lists of the towns, brands and the country (0x11), and the symbols of
             the map (0x06); order of categories, names and brands; the categories of 0x07 are those used. The records of one point
             agree, and are in the lists of the town and district of its segment; it lies beside that segment on the side it says
With --osm (Overpass JSON):
  roads      names, lengths and geometry (see `Roads`); one-way directions, road numbers, road classes, slip roads, private streets, slow
             streets, service roads that join a street to the rest, turn restrictions, barriers, house numbers, names of places and areas,
             points of interest by the categories that the builder has when nobody changed them (see `Extract`). Pedestrian streets are there,
             and the streets for cars hang together as they do without them. Roads that share no node in the input share none on the disc
  areas      woods, parks and meadows of 10,000 m2 and more and every pond from --pond on are on 0x16, waters that are large enough on 0x15 and
             0x1C, also when the input has them in pieces. The outlines of 0x16 follow those of the input within --area-tolerance, looked at from both
             sides: the corners that are drawn, and points all along the outlines of the input
  --roads-only: the image was built from the roads alone (`build_graph`), so only names, lengths and geometry are compared.
  --tertiary: the rule that the builder had for tertiary roads (default all, as there): all of them are main roads, or
             only those with a ref tag
  --without pedestrian: the image was built without pedestrian streets.
  --meadows: named when the image was built so; then no meadow is looked for.
With --graph (nodes / segments JSON): names, lengths and geometry.
  --road-tolerance: by how many metres the lines of roads could move for having fewer points (default 2, as in the builder). Each segment is
             followed along its road in the input: its points are points of that road, every other point is within the tolerance of its line, and
             its length and directions are those of the full road. Then it gets the points of the input back for all other checks (`FullLines`).
             With 0 every point of the input has to be on the disc, and nothing is given back
  --far-line-tolerance, --rings: as in the builder. With 0 for a layer its lines are only compared as those of 0x16 are, which says nothing about its
             junctions; then 0x1C, 0x14 and 0x1D are not compared at all.
  --partial: the image holds only a part of the input, so roads outside its tiles are no fault.
With --donor: blocks whose stored bytes from +8 on equal a donor block (zeros at the end aside; blocks of zeros are not
  counted). Start-up blocks may be equal, any other type is a fault. A donor block that was unpacked or edited is not found.

With --chains: only the lines "junctions" above without the rule of our builder, for every road tile of any disc with the record sizes of DB-REL 34.

Counted, and no fault. None of these was looked for in the emulator with a route of its own, so nobody knows what they do; the GB CD GBR_IR_13_14 has
  street tiles of more than 16,384 bytes                                          0 of 25,627
  nodes with two or more segments that can only be entered, or only be left       7
  pairs of segments between the same two nodes, bearings within 1 at both ends    0 in 4.27 million segments
  segments of 1 m between two inner nodes                                         0 of 3.4 million
  nodes with more than 7 segments                                                 0
  dead ends of a coarse level where the streets go on                             0

Not checked: whether a river or the bank of a lake crosses a street that it does not cross in the input; whether the coarse level was made from
the full lines of the roads or from those with fewer points; whether built-up land goes on over the parks that a far layer leaves out; small
parks, grounds and estates that 0x16 leaves out. An image built with --old-ground gets faults for all that the rules for the ground changed.

What the check cannot say: whether the unit takes the disc. That needs a run in the emulator (tools/unit_emulator).
"""
from __future__ import annotations

import argparse
import hashlib
import heapq
import gc
import json
import multiprocessing
import pickle
import re
import struct
import sys
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations, groupby, islice, permutations
from math import atan2, cos, degrees, hypot, radians
from pathlib import Path
from statistics import median
from typing import Callable, Collection, Dict, Hashable, Iterable, Iterator, List, NamedTuple, Optional, Sequence, Set, Tuple, Union

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from carin.parser.cf1.tile00 import Seg, Tile00, TileError  # noqa: E402
from carin.parser.iso import CarinVolume, IsoImage, K, open_image, to_carin, to_wgs84  # noqa: E402
from carin.parser.spatial import parse_cell, parse_grid_block, parse_layer_directory  # noqa: E402

UNIT, DB_REL, SUBREL = 2048, 34, 8            # of the 2013/14 BMW CDs, which the discs follow
STEP = 64                                     # CARIN units per grid step of a street tile
START_UP = (0x12, 0x13, 0x07, 0x0B, 0x0A)
STREETS, NUMBERS, COARSE = 0x00, 0x04, 0x03
STREET_INDEX, COARSE_INDEX = 0, 4             # records of the layer directory
LETTERS, COUNTRIES, PLACE_TRIE, PLACES, STREET_TRIE, STREET_LIST = 0x0B, 0x0A, 0x0D, 0x0C, 0x0F, 0x0E
SYMBOLS, DETAILS, POINT_TRIE = 0x06, 0x10, 0x11          # points of interest: on the map, their records, their letters
SYMBOL_INDEX = 1                              # record of the layer directory


class Scale(NamedTuple):
    index: int                                # record of the layer directory
    shift: int                                # a vertex step is 1 << shift CARIN units


ROAD_LINES = 0x16                             # the scale layer that a map of roads only has
SCALES = {0x14: Scale(5, 9), 0x15: Scale(6, 7), 0x16: Scale(7, 6), 0x1C: Scale(9, 8), 0x1D: Scale(10, 10), 0x1E: Scale(11, 11)}
STREET_BOX, SCALE_BOX, SYMBOL_BOX = 0x44, 0x20, 0x10     # 4 x i32
SECTIONS = {0x00: 15, 0x03: 15, 0x04: 1, 0x07: 3, 0x08: 1, 0x09: 2, 0x0A: 4, 0x0B: 1, 0x0C: 6, 0x0D: 1, 0x0E: 6, 0x0F: 1,
            0x06: 1, 0x10: 6, 0x11: 1,
            **dict.fromkeys(SCALES, 6)}       # descriptors at +8
BROKEN = (struct.error, ValueError, IndexError, KeyError, TileError)      # what reading a damaged block can raise

RESTRICTED = 6                                # road class of a destination that is no way through
FOOT_NAMED, FOOT_UNNAMED = 0x66, 0x56         # byte +0x10 of a pedestrian street: class 6, subtype 6 with a name, 5 without
ROAD_CLASSES = (0, 1, 2, 3, 4, 5, 0x36, FOOT_NAMED, FOOT_UNNAMED)       # byte +0x10: class, and subtype with class 6
SHUT = 3                                      # direction: closed to cars both ways
FOOT_SPEED, FOOT_FORM = 2, 12                 # speed value and form of way of a pedestrian street
LOCAL_STREET, SLOW_STREET = 4, 5              # road class of a local street, and of one of at most 20 mph
SLOW_SPEED, SLOW_KMH = 5, 32                  # the speed value of that limit; 20 mph
MAIN_CLASS = 3                                # classes up to this one are no local streets
BETWEEN, ROUNDABOUT = 9, 6                    # junction type of a road between the two of a ban, and of a roundabout
MOST_BANS, MOST_BETWEEN, LONGEST_BETWEEN = 8, 6, 150     # entries at one end of a road; roads and metres between the two of a ban
COARSE_CLASS = 2                              # classes up to this one are on the coarse level
ROAD_TILES = (0x00, 0x01, 0x02, 0x03)
SEGMENT, COARSE_SEGMENT, NODE, EDGE_NODE = 32, 26, 8, 16                 # bytes of a record of section 4, 5 and 6, DB-REL 34
AT_EDGE = 0x2000                              # node flag: an edge node
NO_RING_FORMS = (0, 1, 2, 3, 8, 9, 10)        # form of way of motorways and slip roads
RINGS, RING_FORM = ("roundabout", "circular"), 12        # the tag junction of a roundabout, and its form of way
USUAL_TILE, USUAL_ARMS = 16_384, 7            # bytes of a street tile and segments at a node, the most on the donor
AWAY, NO_LEVEL = (0x60, 0x64, 0x68), 0x0020C49B          # street tile header: metres to the levels 0x01, 0x02, 0x03; no such level
JOINED, MOST_CELLS = 0.9, 256                 # share of the coarse level in one part; cells of a coarse tile, the most on the donor
WITH_NUMBERS, WITHOUT_NUMBERS = 0x01010000, 0x00010000   # street tile +0x70
NO_NUMBER = 0x7FFF
CENTRE = 48                                   # category of the ring around the middle of a town, the only point that lies on its road
MOST_BESIDE = 6.0                             # metres between a point of interest and its segment, the most seen on the donor
SURE = 0.3                                    # metres from the segment from which on a point is on one side of it
NAME, SECOND_NAME, FIRST_NUMBER, NEXT_NUMBER = 0x08, 0x0A, 0x10, 0x11    # flags of the name index, section 14
ROAD_NUMBER = re.compile(r"[abm][0-9]{1,4}( m)?")
AREAS, LINES = (0x03, 0x05, 0x06, 0x08, 0x01), (0x66, 0x65, 0x67, 0x68, 0x69, 0x6A)      # categories of the scale layers in order
BUILT_UP, MAIN_ROADS = 0x05, (0x68, 0x69, 0x6A)
GREEN, SITE, WATER = 0x03, 0x06, 0x01
CLOSE, NEXT, FAR = 0x16, 0x15, 0x1C           # the scale layers up to 1 km, at 2 and 5 km, and at 10 km
FIRST_CLASSES = (0, 1)                        # the software draws them from the layer CLOSE at close scales too
LINE_CLASS = 2                                # roads up to this class are lines of CLOSE and NEXT
FAR_CLASSES = {0x15: 2, 0x1C: 1, 0x14: 0, 0x1D: 0}       # layer -> roads up to this class are its lines
FAR_LINES = {0x15: 100.0, 0x1C: 375.0, 0x14: 500.0, 0x1D: 1200.0}        # metres that a line can move there, as in the builder when nobody changed it
MINOR_RINGS = True                            # the same for the roundabouts of class 2: they are lines
RIVER = 0x65
SMALLEST = {                                  # m2 of the areas on the far layers, about the smallest on the CD of 2013/14 and the DVD of 2016
    0x15: {GREEN: 1.66e6, BUILT_UP: 230e3, SITE: 380e3, WATER: 170e3}, 0x1C: {GREEN: 2.3e6, BUILT_UP: 1.2e6, SITE: 1.9e6, WATER: 1.8e6},
    0x14: {GREEN: 500e6, BUILT_UP: 13e6, WATER: 10e6}, 0x1D: {GREEN: 500e6, BUILT_UP: 5e6, WATER: 10e6}, 0x1E: {BUILT_UP: 46e6, WATER: 470e6}}
SHRUNK = 0.8                                  # what an area can have left of its size when its outline is made simpler
BESIDE_LINE = 8 * STEP                        # CARIN units between a road and its line on a scale layer
SAME_BOX = 8 * STEP                           # by how much the boxes around two outlines of one area can differ
MOST_BYTES = 0x4000                           # of a scale layer or search block: the donor has no larger one
RING_STEPS = 6.0                              # by how many vertex steps the outline of an area can differ from the true one
PACKED_SIZE = 1 << 30                         # m2: larger areas are stored as this plus the root of the rest

MAX_STEPS = 1.5                               # half a step of rounding, one more next to a tile edge (only cuts lie on edges)
MAX_OFF = MAX_STEPS * 2 ** 0.5                # the same in x and in y, as a distance from a slanting road
CORNER_STEP = 1.0                             # a cut point is kept off the tile corners by one step more
AT_TIP = 2                                    # steps between a cut and the tip of a road that turns back there
TOTAL_TOLERANCE = 0.005                       # street length of the whole disc
MOST_DRAWN, MOST_ON_THE_MAP = 75, 64          # letters of a name on a scale layer: what the software stands, what the builder writes
MOST_OF_A_STREET = 84                         # letters of a street name that it stands; with 88 its process for the database ends in an exception
NAME_TOLERANCE, NAME_METRES = 0.01, 10.0      # street length per name: the larger of the two
RING_TOLERANCE = 1.0                          # metres: the most that the line of a roundabout moves, whatever --road-tolerance is
AS_WELL = 0.05                                # metres that an exact distance can come out larger here
TURNED = 4                                    # 1/256 turns: how far a direction byte is moved to differ from those of the other roads at a node
SHORT = 5.0                                   # metres: a shorter bit of a road at a tile edge may be lost in the rounding

Box = Tuple[int, int, int, int]
Point = Tuple[float, float]
Grid = Tuple[int, int]                        # a point in CARIN units that is on the grid of the street tiles
Key = Tuple[int, int]                         # a segment: BLOCK_ID of the tile, index in section 4


@dataclass(frozen=True)
class Fault:
    kind: str
    text: str


class Report:
    def __init__(self):
        self.faults: List[Fault] = []
        self.facts: List[str] = []

    def fault(self, kind: str, text: str) -> None:
        self.faults.append(Fault(kind, text))

    def fact(self, text: str) -> None:
        self.facts.append(text)

    def add(self, other: "Report") -> None:
        self.faults += other.faults
        self.facts += other.facts

    def kinds(self) -> Counter:
        return Counter(f.kind for f in self.faults)

    def text(self, most: int = 10) -> str:
        out = list(self.facts)
        for kind, count in self.kinds().items():
            found = [f.text for f in self.faults if f.kind == kind]
            out.append(f"FAULT {kind}: {count}")
            out += [f"  {t}" for t in found[:most]] + ([f"  ... and {count - most} more"] if count > most else [])
        return "\n".join(out + [f"SUMMARY {'FAIL' if self.faults else 'PASS'} {len(self.faults)} faults"])


# ------------------------------------------------------------------ several processes
class Aside:
    """A call that is done in a fork of this process, which sees all that was read and sends back only what it finds."""

    def __init__(self, work: Callable[[], object]):
        context = multiprocessing.get_context("fork")
        self.answer, there = context.Pipe(duplex=False)
        self.process = context.Process(target=self._run, args=(work, self.answer, there))
        self.process.start()
        there.close()

    @staticmethod
    def _run(work: Callable[[], object], mine, there) -> None:
        mine.close()                                          # else writing into it waits for ever when the program was killed
        gc.freeze()                                           # else the collector writes into all that was read, and the process gets a copy of it
        try:
            answer = True, work()
        except Exception as e:
            answer = False, e
        try:
            there.send_bytes(pickle.dumps(answer, pickle.HIGHEST_PROTOCOL))
        except OSError:
            pass                                              # nobody waits for it any more

    def result(self) -> object:
        try:
            fine, found = pickle.loads(self.answer.recv_bytes())
        except EOFError:
            self.process.join()
            raise MemoryError(f"a process ended without an answer, exit code {self.process.exitcode}; try fewer --jobs")
        self.process.join()
        if not fine:
            raise found
        return found


def all_of(tasks: Sequence[Callable[[], object]], jobs: int, first: Sequence[int] = ()) -> List[object]:
    """What the tasks return, in their order. With `jobs` above 1 so many processes do them, each the next one that is left, those of `first` before
    the others."""
    if jobs < 2 or len(tasks) < 2:
        return [task() for task in tasks]
    order = [*first, *(i for i in range(len(tasks)) if i not in first)]
    place = multiprocessing.get_context("fork").Value("i", 0)

    def some() -> Dict[int, Tuple[bool, object]]:
        done = {}
        while True:
            with place.get_lock():
                n, place.value = place.value, place.value + 1
            if n >= len(order):
                return done
            try:
                done[order[n]] = True, tasks[order[n]]()
            except Exception as e:
                done[order[n]] = False, e

    found: Dict[int, Tuple[bool, object]] = {}
    for process in [Aside(some) for _ in range(min(jobs, len(tasks)))]:
        found.update(process.result())
    for _, (fine, answer) in sorted(found.items()):
        if not fine:
            raise answer
    return [found[i][1] for i in range(len(tasks))]


def in_pieces(things: Sequence, jobs: int) -> List[Sequence]:
    """The things in their order, in some more pieces than there are processes, since not all are the same work."""
    size = -(-len(things) // (4 * jobs)) if jobs > 1 else len(things)
    return [things[i:i + size] for i in range(0, len(things), size or 1)]


class Groups:
    """Which things hang together."""

    def __init__(self) -> None:
        self.above: Dict[Hashable, Hashable] = {}

    def of(self, a: Hashable) -> Hashable:
        while self.above.setdefault(a, a) != a:
            self.above[a] = a = self.above[self.above[a]]
        return a

    def join(self, a: Hashable, b: Hashable) -> None:
        self.above[self.of(a)] = self.of(b)


def only_ways(lines: Dict[Hashable, Tuple[Hashable, Hashable]]) -> Set[Hashable]:
    """The lines (name -> its two ends) without which their ends do not hang together: the bridges of the net, found in one walk over it."""
    at: Dict[Hashable, List[Tuple[Hashable, Hashable]]] = defaultdict(list)
    for name, (a, b) in lines.items():
        if a != b:
            at[a].append((name, b))
            at[b].append((name, a))
    out: Set[Hashable] = set()
    number: Dict[Hashable, int] = {}                          # of each place, in the order of the walk
    back: Dict[Hashable, int] = {}                            # the lowest number that is reached from behind it
    for first in at:
        if first in number:
            continue
        number[first] = back[first] = len(number)
        walk = [(first, None, iter(at[first]))]
        while walk:
            here, came, more = walk[-1]
            for name, there in more:
                if name == came:
                    continue
                if there not in number:
                    number[there] = back[there] = len(number)
                    walk.append((there, name, iter(at[there])))
                    break
                back[here] = min(back[here], number[there])
            else:
                walk.pop()
                if walk:
                    before = walk[-1][0]
                    back[before] = min(back[before], back[here])
                    if back[here] > number[before]:
                        out.add(came)
    return out


# ------------------------------------------------------------------ names and lengths
STRAIGHT = {"\u2018": "'", "\u2019": "'", "\u201b": "'", "\u2032": "'", "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u2010": "-",
            "\u2011": "-", "\u2012": "-", "\u2013": "-", "\u2014": "-", "\u2015": "-", "\u2212": "-",
            "\u0142": "l", "\u0111": "d", "\u0127": "h", "\u0167": "t", "\u0131": "i"}


def spelling(name: str) -> str:
    """An OpenStreetMap name as the disc has it: lower case Latin-1, single blanks, plain quotes and dashes, other letters without
    accents or as '?'. Empty when no letter of it can be stored."""
    def letter(ch: str) -> str:
        ch = STRAIGHT.get(ch, ch)
        if ch < "\u0100":
            return ch
        plain = "".join(c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c))
        return "".join(c if c < "\u0100" else "?" for c in plain)
    text = " ".join("".join(map(letter, name.lower())).lower().split())
    return text if any(c.isalnum() for c in text) or not any(c.isalnum() for c in name) else ""


def fold(name: str) -> str:
    """For comparing a tile's name with a search list, and for the order of a list: without accents. A letter that is more
    than one Latin-1 letter without its accent, such as a fraction, stays."""
    def letter(ch: str) -> str:
        base = [c for c in unicodedata.normalize("NFKD", ch) if not unicodedata.combining(c)]
        return base[0] if len(base) == 1 and base[0] < "\u0100" else ch
    return "".join(map(letter, name.lower()))


def metres(points: Sequence[Point]) -> float:
    """Length of a polyline in CARIN units."""
    return sum(hypot((bx - ax) * cos(radians((ay + by) / 2 / K)), by - ay) for (ax, ay), (bx, by) in zip(points, points[1:])
               ) / K * 111_320.0


def clip(a: Point, b: Point, box: Box) -> Optional[Tuple[Point, Point]]:
    """The part of the line a -> b inside `box`, halving the parameter range by each side."""
    t0, t1 = 0.0, 1.0
    for k in (0, 1):
        d = b[k] - a[k]
        if d == 0:
            if not box[k] <= a[k] < box[k + 2]:
                return None
            continue
        lo, hi = sorted(((box[k] - a[k]) / d, (box[k + 2] - a[k]) / d))
        t0, t1 = max(t0, lo), min(t1, hi)
    if t0 >= t1:
        return None
    return tuple((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])) for t in (t0, t1))


def steps_to_line(p: Point, a: Point, b: Point) -> float:
    """Distance of a point from a line a -> b in grid steps."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = min(1.0, max(0.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n)) if n else 0.0
    return hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy) / STEP


class Legs:
    """Finds the lines that are near a point; all in CARIN units."""
    CELL = 1024

    def __init__(self, lines: Iterable[Sequence[Point]], cell: int = CELL):
        """`cell` should be about as large as the distances that are asked for."""
        self.CELL = cell
        self.at: Dict[Tuple[int, int], List[Tuple[Point, Point]]] = defaultdict(list)
        for line in lines:
            for a, b in zip(line, line[1:]):
                parts = 1 + int(max(abs(b[0] - a[0]), abs(b[1] - a[1])) // self.CELL)     # shorter than a cell each
                points = [(a[0] + (b[0] - a[0]) * i / parts, a[1] + (b[1] - a[1]) * i / parts) for i in range(parts + 1)]
                for p, q in zip(points, points[1:]):
                    for cell in {self._cell(p), self._cell(q)}:
                        self.at[cell].append((p, q))

    def _cell(self, p: Point) -> Tuple[int, int]:
        return int(p[0] // self.CELL), int(p[1] // self.CELL)

    def near(self, p: Point, reach: float, squeeze: float = 1.0) -> bool:
        """A line is within `reach` of a point; `squeeze` is what a unit to the east is worth of one to the north."""
        x, y = self._cell(p)
        n = 1 + int(reach / squeeze // self.CELL)
        flat = lambda q: ((q[0] - p[0]) * squeeze, q[1] - p[1])
        return any(steps_to_line((0.0, 0.0), flat(a), flat(b)) * STEP <= reach for i in range(-n, n + 1) for j in range(-n, n + 1)
                   for a, b in self.at.get((x + i, y + j), ()))


class TileIndex:
    """Finds the tiles at a place without going through all of them; they need not be of one size."""
    MOST_CELLS = 4096                         # of one tile: a larger one, such as one with a damaged box, is looked at every time

    def __init__(self, tiles: Dict[int, "StreetTile"]):
        self.boxes = {i: t.box for i, t in tiles.items()}
        self.order = {i: k for k, i in enumerate(self.boxes)}
        self.width, self.height = (max(1, median(b[k + 2] - b[k] for b in self.boxes.values())) if self.boxes else 1 for k in (0, 1))
        self.cells: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        self.large: List[int] = []
        for i, box in self.boxes.items():
            columns, rows = self._cells(box)
            if len(columns) * len(rows) > self.MOST_CELLS:
                self.large.append(i)
                continue
            for cell in ((x, y) for x in columns for y in rows):
                self.cells[cell].append(i)

    def _cells(self, box: Sequence[float]) -> Tuple[range, range]:
        return (range(int(box[0] // self.width), int(box[2] // self.width) + 1), range(int(box[1] // self.height), int(box[3] // self.height) + 1))

    def at(self, x: float, y: float) -> List[int]:
        """The tiles that hold a point, in the order of the disc; one, when the disc is sound."""
        found = [i for i in (*self.cells.get((int(x // self.width), int(y // self.height)), ()), *self.large)
                 for b in [self.boxes[i]] if b[0] <= x < b[2] and b[1] <= y < b[3]]
        return sorted(found, key=self.order.__getitem__) if len(found) > 1 else found

    def holds(self, p: Point, by: float) -> bool:
        """The point is on a tile, and so are the points `by` beside, above and below it. Nearer to the end of the tiles than that, a line of the
        map can still be on them where its road, from which it may lie apart, has just left them."""
        return all(self.at(p[0] + x, p[1] + y) for x in (0, -by, by) for y in (0, -by, by))

    def touched(self, x0: float, y0: float, x1: float, y1: float) -> List[int]:
        """The tiles that have a point in common with a box, in the order of the disc."""
        columns, rows = self._cells((x0, y0, x1, y1))
        found = {*(i for x in columns for y in rows for i in self.cells.get((x, y), ())), *self.large}
        return sorted((i for i in found for b in [self.boxes[i]] if b[0] <= x1 and x0 <= b[2] and b[1] <= y1 and y0 <= b[3]), key=self.order.__getitem__)


class Nearest:
    """The distance to the nearest of many points, in metres."""
    CELL = 1 << 16

    def __init__(self, points: Iterable[Grid]):
        self.cells: Dict[Tuple[int, int], List[Grid]] = defaultdict(list)
        for p in set(points):
            self.cells[p[0] // self.CELL, p[1] // self.CELL].append(p)
        self.far = [f(c[k] for c in self.cells) for k in (0, 1) for f in (min, max)] if self.cells else []

    def metres(self, p: Grid) -> float:
        """Goes outward over rings of cells until no point farther out can be nearer."""
        x, y = p[0] // self.CELL, p[1] // self.CELL
        best = float("inf")
        if not self.cells:
            return best
        cell = metres(((p[0], p[1]), (p[0] + self.CELL, p[1]))) * 0.9            # a step to the east, a little less for what lies farther from the equator
        for ring in range(max(abs(x - self.far[0]), abs(x - self.far[1]), abs(y - self.far[2]), abs(y - self.far[3])) + 1):
            if best <= (ring - 1) * cell:
                break
            sides = range(-ring, ring + 1)
            for c in ([(i, j) for i in sides for j in (-ring, ring)] + [(i, j) for i in (-ring, ring) for j in sides[1:-1]] if ring else [(0, 0)]):
                for q in self.cells.get((x + c[0], y + c[1]), ()):
                    best = min(best, metres((p, q)))
        return best


class LeastSteps:
    """The distance in grid steps from a point to the nearest of some lines. Where there are many, those far from it are not looked at."""
    CELL, MANY = 16 * STEP, 16

    def __init__(self, lines: Sequence[Tuple[Point, Point]]):
        self.lines = lines
        self.at: Dict[Tuple[int, int], Set[int]] = defaultdict(set)
        for n, line in enumerate(lines if len(lines) > self.MANY else ()):
            for p in along(line, self.CELL / 2):
                self.at[int(p[0] // self.CELL), int(p[1] // self.CELL)].add(n)

    def of(self, p: Point) -> float:
        if self.at:
            x, y = int(p[0] // self.CELL), int(p[1] // self.CELL)
            near = {n for i in (-1, 0, 1) for j in (-1, 0, 1) for n in self.at.get((x + i, y + j), ())}
            least = min((steps_to_line(p, *self.lines[n]) for n in near), default=float("inf"))
            if least * STEP <= self.CELL / 2:                 # every line that is so near has a point in these cells
                return least
        return min((steps_to_line(p, a, b) for a, b in self.lines), default=float("inf"))


def along(points: Sequence[Point], gap: float) -> Iterator[Point]:
    """The points of a line, and more between them, at most `gap` units apart."""
    for a, b in zip(points, points[1:]):
        n = 1 + int(max(abs(b[0] - a[0]), abs(b[1] - a[1])) // gap)
        yield from ((a[0] + (b[0] - a[0]) * i / n, a[1] + (b[1] - a[1]) * i / n) for i in range(n))
    yield from points[-1:]


# areas as rows of a grid: row number -> the stretches of it from west to east that are inside
Rows = Dict[int, List[Tuple[float, float]]]
ROW = 2 * STEP                                # CARIN units, 2.6 m


def rows_of(legs: Iterable[Tuple[Point, Point]]) -> Rows:
    """The land inside the outlines whose sides these are, holes left out, in whatever order they come."""
    crossed: Dict[int, List[float]] = defaultdict(list)
    for (ax, ay), (bx, by) in legs:
        if ay > by:
            ax, ay, bx, by = bx, by, ax, ay
        for row in range(int(-(-(ay - ROW / 2) // ROW)), int(-(-(by - ROW / 2) // ROW))):        # their middles lie in [ay, by)
            crossed[row].append(ax + (bx - ax) * ((row + 0.5) * ROW - ay) / (by - ay))
    return {row: list(zip(found[::2], found[1::2])) for row, x in crossed.items() for found in [sorted(x)]}


def joined_rows(all_rows: Iterable[Rows]) -> Rows:
    """The land that is in any of them."""
    found: Dict[int, List[Tuple[float, float]]] = defaultdict(list)
    for rows in all_rows:
        for row, stretches in rows.items():
            found[row] += stretches
    out: Rows = {}
    for row, stretches in found.items():
        merged: List[Tuple[float, float]] = []
        for low, high in sorted(stretches):
            if merged and low <= merged[-1][1]:
                merged[-1] = merged[-1][0], max(high, merged[-1][1])
            else:
                merged.append((low, high))
        out[row] = merged
    return out


def share_in(rows: Rows, others: Rows) -> float:
    """How much of the land of `rows` is in `others`, 0 to 1; the stretches of `others` are apart and in order (`joined_rows`)."""
    whole = sum(high - low for stretches in rows.values() for low, high in stretches)
    both = 0.0
    for row, stretches in rows.items():
        there = others.get(row, ())
        for low, high in stretches:
            for a, b in there[max(0, bisect_right(there, (low, low)) - 1):]:
                if a >= high:
                    break
                both += max(0.0, min(high, b) - max(low, a))
    return both / whole if whole else 0.0


# ------------------------------------------------------------------ the image
class Label(NamedTuple):
    """What a record of section 2 says about its segments."""
    name: Optional[str]                       # None: no name, or only a number
    place: Optional[str]
    region: str
    district: str
    numbers: Tuple[str, ...]


class Segment(NamedTuple):
    label: Label
    points: Tuple[Grid, ...]
    metres: int                               # as stored
    road_class: int
    direction: int                            # 0 both ways, 1 only from start to end, 2 only from end to start, 3 closed
    junction: int                             # type
    speed: int                                # category, without the bit for built-up area
    form: int                                 # of way

    @property
    def name(self) -> Optional[str]:
        return self.label.name

    @property
    def place(self) -> Optional[str]:
        return self.label.place

    def leaves(self, end: int) -> bool:
        """It can be driven away from its start (0) or its end (1)."""
        return self.direction in (0, 1 + end)

    def arrives(self, end: int) -> bool:
        return self.direction in (0, 2 - end)

    def called(self) -> str:
        return repr(self.name or "/".join(self.label.numbers) or "unnamed road")


class RoadNode(NamedTuple):
    section: int                              # 5, or 6 for an edge node
    xy: Tuple[int, int]
    first: int                                # offset of a segment
    flags: int


class RoadEnds(NamedTuple):
    """A segment as far as the chains go. Offsets in the tile."""
    nodes: Tuple[int, int]
    after: Tuple[int, int]                    # the next segment at each of them
    form: int
    junction: int


class RoadBytes:
    """Nodes and segments of a road tile 0x00 to 0x03, straight from the bytes of its block. `Tile00` is not used: it is the builder's tool as
    well, and it refuses 44 street tiles of the GB CD for reasons that have nothing to do with this."""

    def __init__(self, data: bytes):
        self.coarse = struct.unpack_from(">H", data, 4)[0] != STREETS
        size = COARSE_SEGMENT if self.coarse else SEGMENT
        sections = [struct.unpack_from(">HH", data, 8 + 4 * k) for k in range(7)]
        self.nodes: Dict[int, RoadNode] = {}
        for section, step in ((5, NODE), (6, EDGE_NODE)):
            at, count = sections[section]
            for o in range(at, at + step * count, step):
                u, v, first, flags = struct.unpack_from(">4H", data, o)
                self.nodes[o] = RoadNode(section, (u, v), first, flags)
        at, count = sections[4]
        self.segments: Dict[int, RoadEnds] = {}
        for o in range(at, at + size * count, size):
            a, b, _, next_a, next_b, _, form = struct.unpack_from(">5HBB", data, o)
            self.segments[o] = RoadEnds((a, b), (next_a, next_b), form & 15, data[o + 0x11] & 15)
        self.closing = struct.unpack_from(">H", data, at + size * count)[0]
        self.ends: Dict[int, List[int]] = defaultdict(list)                     # node -> its segments, in the order of section 4
        for o, s in self.segments.items():
            for node in s.nodes:
                self.ends[node].append(o)


def chain_faults(t: RoadBytes) -> Iterator[Tuple[str, str]]:
    """(kind, text) of what is wrong with the chains, the closing record and the edge bits of a road tile."""
    for o, n in t.nodes.items():
        chain, link, wrong = [], n.first, ""
        while link and link not in chain:
            s = t.segments.get(link)
            if s is None or o not in s.nodes:
                wrong = f"leads to offset {link:#x}, " + ("no segment" if s is None else "a segment that does not end there")
                break
            chain.append(link)
            link = s.after[s.nodes.index(o)]
        if not wrong and sorted(chain) != sorted(t.ends[o]):
            wrong = f"has {len(chain)} of its {len(t.ends[o])} segments"
        elif not wrong and n.section == 6 and link:
            wrong = "comes back and does not end with 0: no route crosses this edge"
        elif not wrong and n.section == 5 and chain and link != chain[0]:
            wrong = "does not come back to its first segment"
        if wrong:
            yield "node chains", f"the chain of the {'edge ' if n.section == 6 else ''}node at {n.xy} {wrong}"
        if t.coarse and n.section == 5 and n.flags & AT_EDGE:
            yield "edge bit", f"the node at {n.xy} is inside a coarse tile and has the flags {n.flags:#06x}, those of an edge node"
    last = t.segments[max(t.segments)].nodes[0] if t.coarse and t.segments else 0
    if t.closing != last:
        yield "closing record", f"that of section 4 names {t.closing:#x} as a node, not {last:#x}"
    for o, s in t.segments.items():
        if s.junction == ROUNDABOUT and s.form in NO_RING_FORMS:
            yield "roundabouts", f"the one from {t.nodes[s.nodes[0]].xy} to {t.nodes[s.nodes[1]].xy} has the form {s.form} of a motorway or a slip road"


class StreetTile:
    """A parsed 0x00 block with what the checks look up in it."""

    def __init__(self, tile: Tile00):
        self.tile = tile
        f = tile.frame
        self.box = (f.x0, f.y0, f.x0 + f.width, f.y0 + f.height)
        segs, _, edge = tile.offsets()
        self.segment_at = {segs[id(s)]: i for i, s in enumerate(tile.segs)}
        self.index_of = {id(s): i for i, s in enumerate(tile.segs)}
        self.edge_offset = {id(n): edge[id(n)] for n in tile.nodes6}
        self.edge_at = {edge[id(n)]: n for n in tile.nodes6}
        self.labels = [self._label(i) for i in range(len(tile.passive[2]))]
        self.segments = [self._segment(s) for s in tile.segs]
        self.numbers = [(NO_NUMBER,) * 4 + (0,)] * len(tile.segs)     # filled in from the 0x04 block

    def at(self, node) -> Grid:
        return self.box[0] + node.u * STEP, self.box[1] + node.v * STEP

    def _text(self, value) -> Optional[str]:
        return self.tile.text(value[1]) if isinstance(value, tuple) else None

    def entries(self, i: int) -> List[Tuple[str, int]]:
        """(text, flags) of the names that record i of section 2 has in the name index: up to those of the next record."""
        streets, index = self.tile.passive[2], self.tile.passive[14]
        first = streets[i][3]
        after = streets[i + 1][3] if i + 1 < len(streets) else ("S", 14, len(index))
        return [(self._text(text) or "", flags) for text, _, flags in index[first[2]:after[2]]] if first and after else []

    def _label(self, i: int) -> Label:
        record, places, entries = self.tile.passive[2][i], self.tile.passive[1], self.entries(i)
        place = places[record[2][2]] if record[2] and record[2][2] < len(places) else [0, 0]
        return Label(next((text for text, flags in entries if flags in (NAME, SECOND_NAME)), None), self._text(place[0]),
                     self._text(place[1]) or "", self._text(record[1]) or "",
                     tuple(text for text, flags in entries if flags in (FIRST_NUMBER, NEXT_NUMBER)))

    def _segment(self, s: Seg) -> Segment:
        label = self.labels[s.name] if s.name < len(self.labels) else Label(None, None, "", "", ())
        shape = (struct.unpack_from(">HH", e) for e in s.shape)
        points = (self.at(s.a), *((self.box[0] + u * STEP, self.box[1] + v * STEP) for u, v in shape), self.at(s.b))
        return Segment(label, points, s.u16(0x0C), s.raw[0x10] & 15, s.raw[0x0B] >> 4 & 3, s.raw[0x11] & 15, s.raw[0x0A] & 31,
                       s.raw[0x0B] & 15)


class PointRecord(NamedTuple):
    """A record of 0x10: a point of interest in one list."""
    name: str
    district: str                             # second name
    at: Grid
    brand: str
    street: str
    town: Tuple[str, str]                     # and its second name
    country: str
    house: str
    phone: str
    postcode: str
    number: int                               # the same in all lists
    link: Tuple[int, int, int]                # BLOCK_ID of the street tile, offset of the segment, side


class PointList(NamedTuple):
    """A record of section 3 or 5 of a town or country."""
    place: Optional[Tuple[str, str]]          # None for the country
    category: int
    brand: Optional[str]                      # None: the whole category

    @property
    def where(self) -> str:
        place = ", ".join(filter(None, self.place)) if self.place else "the country"
        return f"category {self.category} of {place!r}" + (f", brand {self.brand!r}" if self.brand is not None else "")


class MapLabel(NamedTuple):
    """A text of a scale layer."""
    kind: str                                 # road, area, place
    text: str
    at: Optional[Grid]                        # label point of an area
    block: int


class Shape(NamedTuple):
    """The part of an area that is in one tile of a scale layer."""
    layer: int                                # block type
    code: int                                 # category
    size: float                               # m2 of the whole area
    points: List[Grid]
    box: Box                                  # of the tile

    def bounds(self) -> Tuple[int, int, int, int]:
        x, y = zip(*self.points)
        return min(x), min(y), max(x), max(y)


class Disc:
    """The checks of one image. The blocks are kept in memory, so this is for small images only."""

    def __init__(self, path: Path, report: Report, road_tolerance: float = 0, far_lines: Optional[Dict[int, float]] = None, minor_rings: bool = MINOR_RINGS):
        self.path, self.r, self.road_tolerance = Path(path), report, road_tolerance
        self.far_tolerance, self.minor_rings = FAR_LINES if far_lines is None else far_lines, minor_rings
        self.over: List[Tuple[int, str, Tuple[Grid, ...], List[Key]]] = []         # coarse segments: tile, what it is called, points, streets
        self.types: Dict[int, int] = {}       # BLOCK_ID -> type
        self.data: Dict[int, bytes] = {}      # BLOCK_ID -> decoded bytes
        self.stored: Dict[int, bytes] = {}
        self.named: Set[int] = set()          # BLOCK_IDs a pointer leads to
        self.tiles: Dict[int, StreetTile] = {}
        self.coarse: Dict[int, StreetTile] = {}          # the tiles of the coarse level 0x03
        self.index = TileIndex({})            # of the street tiles
        self.labels: List[MapLabel] = []      # what the scale layers write on the map
        self.shapes: List[Shape] = []         # their areas, without the names of places
        self.road_lines: Dict[int, List[Tuple[int, List[Grid]]]] = defaultdict(list)     # block type -> category and points of its roads
        self.lines_in: Dict[int, List[Tuple[int, List[Grid], Box]]] = defaultdict(list)  # the same with the rivers, and with the box of the tile
        self.centres: Dict[Tuple[str, str], Key] = {}    # town or district with its second name -> segment
        self.owners: List[Tuple[Optional[Tuple[str, str]], int, int, int]] = []      # (town, block, offset, count) of its slice of
                                              # section 3, in the order of the lists; None for a country
        self.points: Dict[int, Tuple[PointRecord, int]] = {}  # number of a point of interest -> its record in its town, category
        self.cd_id: Optional[int] = None

    def run(self) -> None:
        self._run((self._superblock, self._directory, self._block_map, self._junctions, self._tiles, self._twins, self._unusual, self._numbers, self._rules,
                   self._coarse_level, self._through_traffic, self._scale_layers, self._main_road_lines, self._far_lines, self._area_sizes, self._alignment, self._search, self._points,
                   self._reached))

    def run_junctions(self) -> None:
        """Only what the junctions need, and the street tiles for the checks against the input."""
        self._run((self._junctions, self._read_streets))

    def _run(self, checks: Sequence[Callable[[], None]]) -> None:
        raw = self.path.read_bytes()
        self.r.fact(f"{self.path.name}: {len(raw)} bytes, sha256 {hashlib.sha256(raw).hexdigest()}")
        try:
            image = IsoImage(str(self.path))
        except BROKEN as e:
            return self.r.fault("iso", f"the image cannot be opened: {e}")
        try:
            self._step("iso", self._iso, raw)
            self._step("iso", self._files, image)
            if self._step("database", self._load, image):
                for check in checks:
                    self._step(check.__name__.strip("_").replace("_", " "), check)
        finally:
            image.close()

    def _step(self, kind: str, check, *args) -> bool:
        try:
            check(*args)
            return True
        except BROKEN as e:
            self.r.fault(kind, f"cannot be read further: {type(e).__name__}: {e}")
            return False

    def ref(self, where: str, block_id: int, *types: int) -> bool:
        """`block_id` is a block of the image with one of `types`."""
        found = self.types.get(block_id)
        if found in types:
            self.named.add(block_id)
            return True
        what = " or ".join(f"{t:#04x}" for t in types)
        self.r.fault("block id", f"{where} names {block_id:#x}, " + (
            f"a block of type {found:#04x}, not {what}" if found is not None else f"no block of the image (expected type {what})"))
        return False

    def of_type(self, block_type: int) -> List[int]:
        return [i for i, t in self.types.items() if t == block_type]

    # -------------------------------------------------------------- ISO 9660
    def _iso(self, raw: bytes) -> None:
        bad = lambda text: self.r.fault("iso", text)
        pvd = raw[16 * UNIT:17 * UNIT]

        def both(data: bytes, at: int, size: int, what: str) -> int:
            little, big = (int.from_bytes(data[at + k * size:at + (k + 1) * size], order) for k, order in enumerate(("little", "big")))
            if little != big:
                bad(f"{what}: {little} in little-endian, {big} in big-endian")
            return little

        volume_id, volume_set = (pvd[a:b].decode("latin-1").rstrip(" ") for a, b in ((40, 72), (190, 318)))
        if not volume_id.startswith("NAV_DB"):
            bad(f"volume id {volume_id!r} does not begin with NAV_DB")
        if volume_set != "CARIN":
            bad(f"volume set id is {volume_set!r}, not 'CARIN': the V32 software refuses the disc")
        if both(pvd, 128, 2, "sector size") != UNIT:
            bad("the sector size is not 2048")
        size = both(pvd, 80, 4, "volume size")
        if len(raw) < size * UNIT:
            bad(f"the image has {len(raw)} bytes, its volume size says {size} sectors = {size * UNIT}")
        sector, last = 17, False
        while not last and sector < 32:
            last, sector = raw[sector * UNIT:sector * UNIT + 6] == b"\xffCD001", sector + 1
        if not last:
            bad("there is no volume descriptor set terminator")

        root = (both(pvd, 158, 4, "root directory"), both(pvd, 166, 4, "root directory size"))
        directories, used = [root], []
        for lba, length in directories:                       # grows while it is read
            if not length or length % UNIT or (lba * UNIT + length) > len(raw):
                bad(f"the directory at sector {lba} has {length} bytes, or lies outside the image")
                continue
            used.append((lba, length, "a directory"))
            entries = list(self._entries(raw[lba * UNIT:lba * UNIT + length]))
            if [e[33:33 + e[32]] for e in entries[:2]] != [b"\0", b"\1"] or both(entries[0], 2, 4, "entry .") != lba or \
                    both(entries[0], 10, 4, "size of entry .") != length:
                bad(f"the directory at sector {lba} does not begin with the entries of itself and its parent")
            for e in entries[2:]:
                name = e[33:33 + e[32]].decode("latin-1")
                extent = both(e, 2, 4, name), both(e, 10, 4, f"size of {name}")
                if e[25] & 2:
                    directories.append(extent)
                else:
                    used.append((*extent, name))
        used.sort()
        for (lba, length, name), following in zip(used, used[1:] + [(size, 0, "the end of the volume")]):
            if lba + -(-length // UNIT) > following[0]:
                bad(f"{name} at sector {lba} with {length} bytes runs into {following[2]}")

        length = both(pvd, 132, 4, "path table size")
        tables = [self._path_table(raw[struct.unpack_from(o + "I", pvd, at)[0] * UNIT:][:length], o) for o, at in (("<", 140), (">", 148))]
        if tables[0] != tables[1] or sorted(tables[0] or ()) != sorted(d[0] for d in directories):
            bad(f"the path tables (size {length}) do not list the directories of the image")
        self.r.fact(f"iso: volume id {volume_id}, volume set {volume_set or 'blank'}, {size} sectors, {len(directories)} directory")

    @staticmethod
    def _entries(directory: bytes) -> Iterator[bytes]:
        at = 0
        while at < len(directory):
            if directory[at]:
                yield directory[at:at + directory[at]]
                at += directory[at]
            else:
                at = (at // UNIT + 1) * UNIT

    @staticmethod
    def _path_table(table: bytes, order: str) -> Optional[List[int]]:
        """Sectors of the directories, None when the table does not end with an entry."""
        out, at = [], 0
        while at + 8 <= len(table):
            out.append(struct.unpack_from(order + "I", table, at + 2)[0])
            at += 8 + table[at] + table[at] % 2
        return out if at == len(table) else None

    def _files(self, image: IsoImage) -> None:
        files = {p.upper().strip("/"): f for p, f in image.files.items()}
        read = lambda name: image.read(files[name], 0, files[name].size) if name in files else b""
        self.cd_id = cd_id_of(read("BIBLIOGR"))
        if self.cd_id is None:
            self.r.fault("files", "/BIBLIOGR is missing or does not begin with a CD-ID")
        notice = read("COPYRIGH").decode("latin-1")
        for part in ("OpenStreetMap contributors", "ODbL", "openstreetmap.org/copyright"):
            if part not in notice:
                self.r.fault("files", f"/COPYRIGH does not have {part!r}: {notice.strip()[:120]!r}")
        self.r.fact(f"files: {', '.join(sorted(files))}; CD-ID {self.cd_id}")

    # -------------------------------------------------------------- database
    def _load(self, image: IsoImage) -> None:
        vol = CarinVolume(image)
        self.table = vol.layout
        end = 0
        for head in vol.walk():
            if head.sector != end:
                self.r.fault("database", f"sectors {end} to {head.sector - 1} belong to no block")
            block = vol.block(head.sector)
            block_id = head.sector << 8 | head.length
            end = head.sector + head.length
            self.types[block_id], self.stored[block_id], self.data[block_id] = block.type, block.raw, block.payload
        if end * vol.sector_size != vol.parts[0].size:
            self.r.fault("database", f"the blocks end at sector {end}, /carindb has {vol.parts[0].size} bytes")
        if vol.sector_size != UNIT:
            self.r.fault("database", f"the blocks count {vol.sector_size}-byte units, not {UNIT}")
        kinds = Counter(self.types.values())
        self.r.fact(f"database: {end} sectors, blocks " + ", ".join(f"{n} x {t:#04x}" for t, n in sorted(kinds.items())))

    def _superblock(self) -> None:
        sb = self.data[next(iter(self.types))]
        u16, u32 = (lambda at: struct.unpack_from(">H", sb, at)[0]), (lambda at: struct.unpack_from(">I", sb, at)[0])
        if struct.unpack_from(">H", sb, 4)[0] != 0x12:
            self.r.fault("superblock", "the first block is not of type 0x12")
        for what, at, want in (("unit", 0x2C, UNIT), ("DB-REL", 0x1A, DB_REL), ("sub-revision", 0x22, SUBREL)):
            if u16(at) != want:
                self.r.fault("superblock", f"{what} at {at:#x} is {u16(at)}, not {want}")
        for at, block_type in ((0x0C, LETTERS), (0x44, LETTERS), (0x14, 0x13), (0x60, 0x07)):
            self.ref(f"superblock +{at:#x}", u32(at), block_type)

    def _directory(self) -> None:
        """0x07 -> 0x08 -> 0x09 -> tiles."""
        self.layers: Dict[int, int] = {}                      # 0x08 BLOCK_ID -> type of its tiles
        bad = lambda text: self.r.fault("layers", text)
        d = self.data[self.of_type(0x07)[0]]
        if struct.unpack_from(">I", d, 0x168)[0]:
            bad(f"0x07 +0x168 names {struct.unpack_from('>I', d, 0x168)[0]:#x}, a block these discs do not have")
        at, count = struct.unpack_from(">HH", d, 0x0C)
        for i in range(count):
            self.ref(f"0x07 TMC table {i}", struct.unpack_from(">I", d, at + 20 * i)[0], 0x18)
        directory = parse_layer_directory(d)
        for layer in directory:
            if layer.grid and self.ref(f"0x07 layer {layer.index}", layer.grid, 0x08):
                self._layer(layer.index, layer.grid, layer.root)
        present = set(self.layers.values())
        if STREETS not in present:
            bad("0x07 has no layer of street tiles")
        # the software takes every scale from its own layer when the records of the layers have parameters, and draws the main roads
        # of 0x16 at all scales when those of the other scale layers have none
        with_values = {t for t, scale in SCALES.items() if any(directory[scale.index].params)}
        if present & set(SCALES) - {ROAD_LINES}:
            for t in sorted(set(SCALES) - present):
                bad(f"there is ground, but no layer {t:#04x}, so its scales are empty")
            for t in sorted(set(SCALES) - with_values):
                bad(f"the record of layer {t:#04x} has no parameters: the software draws no areas then")
        elif ROAD_LINES in present:
            if ROAD_LINES not in with_values:
                bad(f"the record of layer {ROAD_LINES:#04x} has no parameters")
            for t in sorted(with_values - {ROAD_LINES}):
                bad(f"the record of layer {t:#04x} has parameters, but the disc has no such layer: its scales are empty")

    def _layer(self, index: int, grid: int, root: Box) -> None:
        bad = lambda text: self.r.fault("layers", f"layer {index}: {text}")
        side, cells = parse_grid_block(self.data[grid])
        width, height = root[2] - root[0], root[3] - root[1]
        if width <= 0 or width != height or side <= 0 or width % side or len(cells) != (width // side) ** 2:
            return bad(f"root {root} and {len(cells)} cells of {side} units do not fit together")
        n, found = width // side, {}
        for k, cell in enumerate(cells):
            if not cell or not self.ref(f"0x08 cell {k}", cell, 0x09):
                continue
            node = parse_cell(self.data[cell])
            q = side // node.item_side if node.item_side > 0 else 0
            if q * node.item_side != side or len(node.pointers) != q * q:
                bad(f"cell {cell:#x}: {len(node.pointers)} items of {node.item_side} units in a cell of {side}")
                continue
            if index not in (STREET_INDEX, COARSE_INDEX, SYMBOL_INDEX) and 0 in node.pointers:
                bad(f"cell {cell:#x}: {node.pointers.count(0)} items have no tile, so the ground has gaps")
            x0, y0 = root[0] + k // n * side, root[1] + k % n * side
            items = defaultdict(list)
            for j, pointer in enumerate(node.pointers):
                i, rest = divmod(pointer - node.s1, 4)
                if pointer and (rest or not 0 <= i < len(node.tiles)):
                    bad(f"cell {cell:#x}: item {j} points at {pointer:#x}, not at a tile")
                elif pointer:
                    items[i].append((x0 + j // q * node.item_side, y0 + j % q * node.item_side))
            for i, tile in enumerate(node.tiles):
                if self.ref(f"0x09 {cell:#x} tile {i}", tile, STREETS, COARSE, SYMBOLS, *SCALES):
                    found.setdefault(tile, []).extend((x, y, node.item_side) for x, y in items[i])
        kinds = {self.types[t] for t in found}
        if len(kinds) != 1:
            return bad(f"tiles of types {sorted(kinds)}")
        self.layers[grid] = kind = kinds.pop()
        if index != (SCALES[kind].index if kind in SCALES else {STREETS: STREET_INDEX, COARSE: COARSE_INDEX, SYMBOLS: SYMBOL_INDEX}[kind]):
            bad(f"it leads to tiles of type {kind:#04x}")
        for tile, items in found.items():
            box = struct.unpack_from(">4i", self.data[tile], SCALE_BOX if kind in SCALES else SYMBOL_BOX if kind == SYMBOLS else STREET_BOX)
            area = sum(s * s for _, _, s in items)
            if area != (box[2] - box[0]) * (box[3] - box[1]) or any(
                    not (box[0] <= x and x + s <= box[2] and box[1] <= y and y + s <= box[3]) for x, y, s in items):
                bad(f"the items of tile {tile:#x} do not cover its box {box}")

    def _block_map(self) -> None:
        sb = self.data[next(iter(self.types))]
        at, count = struct.unpack_from(">HH", sb, 0x4C)
        mapped = {}
        for i in range(count):
            block_type, _, grid, first, last = struct.unpack_from(">HHIII", sb, at + 16 * i)
            mapped[block_type] = first, last
            name = f"BLOCK_MAP entry of type {block_type:#04x}"
            if grid and self.ref(f"{name}, grid", grid, 0x08) and self.layers.get(grid) != block_type:
                self.r.fault("block map", f"{name}: the grid {grid:#x} leads to other tiles")
            if not grid and block_type in self.layers.values():
                self.r.fault("block map", f"{name} has no grid, but there is a layer of these tiles")
            for block_id in {first, last} - {0}:
                self.ref(name, block_id, block_type)
        for block_type in sorted(set(self.types.values()) - {0x08, 0x09}):
            ids = self.of_type(block_type)
            if mapped.get(block_type) != (min(ids), max(ids)):
                has = "is missing" if block_type not in mapped else "has first {:#x}, last {:#x}".format(*mapped[block_type])
                self.r.fault("block map", f"the entry of type {block_type:#04x} {has}; the blocks are {min(ids):#x} to {max(ids):#x}")

    def _alignment(self) -> None:
        for block_id, block_type in self.types.items():
            for i in range(SECTIONS.get(block_type, 0)):
                at = struct.unpack_from(">H", self.data[block_id], 8 + 4 * i)[0]
                if at % 4:
                    self.r.fault("alignment", f"block {block_id:#x} of type {block_type:#04x}: section {i} starts at {at}, "
                                              "not at a multiple of 4")

    def _reached(self) -> None:
        for block_id, block_type in self.types.items():
            if block_id not in self.named and block_type not in START_UP:
                self.r.fault("unreachable", f"no pointer leads to block {block_id:#x} of type {block_type:#04x}")

    # -------------------------------------------------------------- street tiles
    def _junctions(self) -> None:
        most = 0
        for block_id in (i for kind in ROAD_TILES for i in self.of_type(kind)):
            t = RoadBytes(self.data[block_id])
            for kind, text in chain_faults(t):
                self.r.fault(kind, f"tile {block_id:#x}: {text}")
            for o, n in t.nodes.items():
                if n.section == 6:
                    most = max(most, len(t.ends[o]))
                    if len(t.ends[o]) > 1:
                        self.r.fault("edge nodes", f"tile {block_id:#x}: {len(t.ends[o])} segments end at the edge node at {n.xy}, the builder puts one there")
        self.r.fact(f"edge nodes: at most {most} segments on a side")

    def _unusual(self) -> None:
        """What the GB CD never or hardly ever has. Counted only, see the top of this file."""
        arms: Dict[Grid, List[Tuple[Segment, int]]] = defaultdict(list)
        inner = {(i, t.at(n)) for i, t in (*self.tiles.items(), *self.coarse.items()) for n in t.tile.nodes5}
        twins, short = 0, 0
        for i, t in self.tiles.items():
            between: Dict[tuple, List[Tuple[int, int]]] = defaultdict(list)
            for s, raw in zip(t.segments, t.tile.segs):
                for end in (0, 1):
                    arms[s.points[-end]].append((s, end))
                between[raw.a.xy, raw.b.xy].append((raw.raw[0x0E], raw.raw[0x0F]))
                short += s.metres <= 1 and (i, s.points[0]) in inner and (i, s.points[-1]) in inner
            twins += sum(all(min((p - q) % 256, (q - p) % 256) <= 1 for p, q in zip(one, two)) for same in between.values() for one, two in combinations(same, 2))
        trapped = 0
        for here in arms.values():
            cars = [(s, end) for s, end in here if s.direction != SHUT]
            trapped += len(cars) > 1 and any(s.leaves(end) for s, end in cars) != any(s.arrives(end) for s, end in cars)
        level = Counter(p for t in self.coarse.values() for s in t.segments for p in (s.points[0], s.points[-1]))
        loose = sum(level[p] == 1 and len(arms.get(p, ())) > 1 for i, p in inner if i in self.coarse)
        self.r.fact(f"unusual, no fault: {sum(t.tile.used() > USUAL_TILE for t in self.tiles.values())} street tiles of more than {USUAL_TILE} bytes, {trapped} nodes that can only "
                    f"be entered or only be left, {twins} pairs of segments with the same ends and bearings, {short} segments of 1 m between inner nodes, "
                    f"{sum(len(here) > USUAL_ARMS for here in arms.values())} nodes with more than {USUAL_ARMS} segments, {loose} dead ends of the coarse level where streets go on")

    def _read(self, tiles: Dict[int, StreetTile], block_type: int) -> None:
        for block_id in self.of_type(block_type):
            try:
                tiles[block_id] = StreetTile(Tile00.parse(self.data[block_id], self.table, UNIT))
            except BROKEN as e:
                self.r.fault("tile", f"tile {block_id:#x} cannot be read: {type(e).__name__}: {e}")

    def _read_streets(self) -> None:
        self._read(self.tiles, STREETS)
        self.index = TileIndex(self.tiles)

    def _tiles(self) -> None:
        self._read_streets()
        self._read(self.coarse, COARSE)
        for block_id, t in self.tiles.items():
            self._tile(block_id, t)
        segments = [s for t in self.tiles.values() for s in t.segments]
        self.r.fact(f"street tiles: {len(self.tiles)}, {len(segments)} segments, {len({s.name for s in segments} - {None})} names, "
                    f"{sum(len(t.tile.nodes6) for t in self.tiles.values())} edge nodes, "
                    f"{sum(s.metres for s in segments) / 1000:.1f} km as stored, "
                    f"largest {max((t.tile.used() for t in self.tiles.values()), default=0)} bytes")

    def _tile(self, block_id: int, t: StreetTile) -> None:
        bad = lambda kind, text: self.r.fault(kind, f"tile {block_id:#x}: {text}")
        tile, w, h = t.tile, (t.box[2] - t.box[0]) // STEP, (t.box[3] - t.box[1]) // STEP
        for text in tile.check():
            if not text.startswith("S10 entry"):             # `_rules` looks at them, over the edges of the tiles too
                bad("tile rules", text)
        if tile.used() > 0x10000:
            bad("tile size", f"{tile.used()} bytes; offsets in a tile are u16")
        for at, block_type in ((0x54, 0x04), (0x58, 0x03)):
            other = struct.unpack_from(">I", self.data[block_id], at)[0]
            if other:
                self.ref(f"tile {block_id:#x} +{at:#x}", other, block_type)

        self._names(bad, t)
        runs, last = Counter(), None
        for i, (s, raw) in enumerate(zip(t.segments, tile.segs)):
            if not s.place:
                bad("place", f"segment {i} ({s.name or 'unnamed'}) has no place")
            drawn = metres(s.points)                          # shorter than the full road, whose length is stored; `FullLines` knows that
            if not -2 - 0.01 * s.metres <= s.metres - drawn <= 2 + 0.01 * s.metres + 2 * self.road_tolerance * (len(s.points) - 1):
                bad("segment length", f"segment {i} ({s.name or 'unnamed'}) says {s.metres} m, its points make {drawn:.0f} m")
            if any(not (0 <= u <= w and 0 <= v <= h) for u, v in [raw.a.xy, raw.b.xy] + [struct.unpack_from(">HH", e) for e in raw.shape]):
                bad("geometry", f"segment {i} ({s.name or 'unnamed'}) leaves the tile")
            if raw.raw[0x10] not in ROAD_CLASSES:
                bad("class", f"segment {i} ({s.name or 'unnamed'}) has the class byte {raw.raw[0x10]:#04x}")
            elif (raw.raw[0x10] in (FOOT_NAMED, FOOT_UNNAMED)) != (s.direction == SHUT):
                bad("class", f"segment {i} ({s.name or 'unnamed'}) has the class byte {raw.raw[0x10]:#04x} and the direction {s.direction}")
            key = (raw.raw[0x10] & 15, raw.name) if s.name else None
            runs[key] += key != last
            last = key
        for key, count in runs.items():
            if key and count > 1:
                bad("runs", f"street {t.labels[key[1]].name!r} of class {key[0]} is in {count} runs of section 4, not one")
        for node in tile.nodes5 + tile.nodes6:
            for bearing, n in Counter(m[0] for m in tile.members(node)).items():
                if n > 1:
                    bad("bearings", f"{n} segments leave the node at {node.xy} with the same bearing byte {bearing}")

    def _names(self, bad, t: StreetTile) -> None:
        """Sections 0, 1, 2 and the name index 14: the country, the towns, the names of the streets, the districts. A record owns
        the names from its own pointer to that of the next one, so sections 1 and 2 end with a closing record."""
        tile, text = t.tile, t._text
        countries, towns, streets, index = (tile.passive[s] for s in (0, 1, 2, 14))
        at = lambda value: value[2] if isinstance(value, tuple) else -1
        first_street, first_district = len(towns) - 1, len(index) - sum(bool(r[1]) for r in streets)
        *_, closing = [[0] * 5] + streets
        if any(closing[:2]) or at(closing[3]) != first_district or any(s.name == len(streets) - 1 for s in tile.segs):
            bad("names", "section 2 does not end with a closing record: no text, no segment, and the end of the names in section 14")
        for i, wanted in enumerate([text(countries[1][0]) if len(countries) > 1 else None] + [text(r[0]) for r in towns[1:-1]]):
            if i >= len(index) or not wanted or (text(index[i][0]), index[i][2]) != (wanted, 0):
                bad("names", f"entry {i} of section 14 is not the name of {'the country' if not i else f'town {i}'}, {wanted!r}")
        for i, r in enumerate(towns[1:], 1):
            if at(r[3]) != i:
                bad("names", f"record {i} of section 1 names entry {at(r[3])} of section 14, not {i}")
            if at(r[4]) != first_district:
                bad("names", f"record {i} of section 1 gives its town a region in section 14: without a street the unit would lead to "
                             "the first road of the town, not to its centre")
        if len(towns) < 3 or any(towns[-1][:2]):
            bad("names", "section 1 does not end with a closing record behind a town")

        name, district = first_street, first_district
        index_at = struct.unpack_from(">H", tile.prolog, 8 + 4 * 14)[0]
        for i, r in enumerate(streets[1:], 1):
            called = repr(text(r[0])) if r[0] else f"without a name, number {i}"
            entries = t.entries(i) if r is not closing else []
            if at(r[3]) != name:
                bad("names", f"the record {called} names entry {at(r[3])} of section 14, but those before it end at {name}")
                name = at(r[3])
            wanted = index_at + 4 * district
            if r[4] != wanted and (first_district < len(index) or r[4] != 4):      # 4 in a tile without districts
                bad("names", f"the record {called} names {r[4]} for its district, not {wanted}")
            if r[1] and (district >= len(index) or text(index[district][0]) != text(r[1])):
                bad("names", f"the record {called} has the district {text(r[1])!r}, which is not its entry in section 14")
            kinds = "".join({NAME: "n", SECOND_NAME: "s", FIRST_NUMBER: "N", NEXT_NUMBER: "m"}.get(flags, "?") for _, flags in entries)
            if r[0] and (not entries or entries[0][0] != text(r[0])):
                bad("names", f"the record of {text(r[0])!r} does not lead to its label in section 14")
            elif entries and (not r[0] or not re.fullmatch("nm{0,2}|Nm?s?", kinds)):
                bad("names", f"the record {called} has names with the flags {', '.join(f'{f:#04x}' for _, f in entries)}")
            for number in t.labels[i].numbers:
                if not ROAD_NUMBER.fullmatch(number):
                    bad("names", f"the record {called} has {number!r} as a road number")
            name += len(entries)
            district += bool(r[1])
        labels = t.labels[1:-1]
        for name in sorted({x.name for x in labels if x.name and len(x.name) > MOST_OF_A_STREET}):
            bad("names", f"street {name!r} has {len(name)} letters: the software does not stand more than {MOST_OF_A_STREET}")
        named = [x.name.encode("latin-1") for x in labels if x.name]
        wrong = next(((a, b) for a, b in zip(named, named[1:]) if a > b), None)
        if wrong:
            bad("names", f"section 2 is not sorted: {wrong[0].decode('latin-1')!r} stands before {wrong[1].decode('latin-1')!r}")
        for label, n in Counter((x, kind) for i, x in enumerate(labels, 1) for kind in [tuple(f for _, f in t.entries(i))]).items():
            if n > 1:
                bad("names", f"section 2 has {n} records for {label[0].name!r} in {label[0].place!r}")

    # -------------------------------------------------------------- house numbers
    def _numbers(self) -> None:
        """Block 0x04 of each street tile: left and right at the start, left and right at the end, scheme."""
        numbered = 0
        for tile_id, t in self.tiles.items():
            bad = lambda text: self.r.fault("house numbers", f"tile {tile_id:#x}: {text}")
            block_id, word = (struct.unpack_from(">I", self.data[tile_id], at)[0] for at in (0x54, 0x70))
            marked = [bool(s.raw[0x1D] & 1) for s in t.tile.segs]
            if word != (WITH_NUMBERS if block_id else WITHOUT_NUMBERS):
                bad(f"header +0x70 is {word:#010x}, but +0x54 names {f'block {block_id:#x}' if block_id else 'no block'}")
            if self.types.get(block_id) != NUMBERS:
                if any(marked):
                    bad(f"{sum(marked)} segments are marked as numbered, but there is no block of numbers")
                continue
            d = self.data[block_id]
            own, block_type, _, first, count, back = struct.unpack_from(">IHHHHI", d)
            if (own, block_type, first, back) != (block_id, NUMBERS, 16, tile_id):
                bad(f"block {block_id:#x} has the header {d[:16].hex(' ', 4)}, which does not lead back to the tile")
            if count != len(marked):
                bad(f"block {block_id:#x} has {count} records for {len(marked)} segments")
                continue
            rows = [struct.unpack_from(">5H", d, 16 + 10 * i) for i in range(count)]
            for i, (row, mark) in enumerate(zip(rows, marked)):
                sides, scheme = ((row[0], row[2]), (row[1], row[3])), row[4]
                used = [side for side in sides if side != (NO_NUMBER, NO_NUMBER)]
                if scheme > 2 or bool(used) != bool(scheme) or not all(0 < n < NO_NUMBER for side in used for n in side) or \
                        scheme == 2 and any((a - b) % 2 for a, b in used):
                    bad(f"segment {i} has the numbers {row}")
                if mark != bool(scheme):
                    bad(f"segment {i} is {'' if mark else 'not '}marked as numbered, its record has scheme {scheme}")
            t.numbers = rows
            numbered += sum(marked)
            if not any(marked):
                bad(f"block {block_id:#x} has no number")
        longest = max((s.metres for t in self.tiles.values() for s, row in zip(t.segments, t.numbers) if row[4]), default=0)
        self.r.fact(f"house numbers: {len(self.of_type(NUMBERS))} blocks 0x04, {numbered} segments, the longest {longest} m")

    # -------------------------------------------------------------- bans and closed passages
    def segment(self, key: Key) -> Segment:
        return self.tiles[key[0]].segments[key[1]]

    def _called(self, key: Key) -> str:
        return f"segment {key[1]} of tile {key[0]:#x} ({self.segment(key).called()})"

    def _rules(self) -> None:
        """Section 10. An entry belongs to the road that is left: its target, and flag 0 / 1 for a banned turn at the start / end
        of the owner, 2 / 3 for a passage that is closed there."""
        self.ends: Dict[Grid, List[Tuple[Key, int]]] = defaultdict(list)
        for tile_id, t in self.tiles.items():
            for i, s in enumerate(t.segments):
                self.ends[s.points[0]].append(((tile_id, i), 0))
                self.ends[s.points[-1]].append(((tile_id, i), 1))
        self.bans: Set[Tuple[Key, int, Key]] = set()          # (owner, end where it is left, target)
        self.closed: Set[Tuple[Key, int, Key]] = set()
        bad = lambda text: self.r.fault("rules", text)
        used: Set[Key] = set()
        for tile_id, t in self.tiles.items():
            for i, raw in enumerate(t.tile.segs):
                owner = tile_id, i
                for tid, to, flag in raw.turns:
                    there = self.tiles.get(tid)
                    j = t.index_of.get(id(to)) if isinstance(to, Seg) else there.segment_at.get(to) if there else None
                    if j is None or flag > 3:
                        bad(f"{self._called(owner)}: an entry with flag {flag} leads to "
                            f"{'its tile' if isinstance(to, Seg) else f'offset {to} of tile {tid:#x}'}, which is no segment or no known flag")
                        continue
                    entry = owner, flag & 1, (tid, j)
                    if entry in self.bans or entry in self.closed:
                        bad(f"{self._called(owner)}: two entries at end {flag & 1} lead to {self._called(entry[2])}")
                    (self.closed if flag & 2 else self.bans).add(entry)
                for end, n in Counter(flag & 1 for _, _, flag in raw.turns).items():
                    if n > MOST_BANS:
                        bad(f"{self._called(owner)} has {n} entries at end {end}, the software collects {MOST_BANS}")
        for owner, end, target in sorted(self.bans):
            here = self.segment(owner).points[-end]
            if not self.segment(owner).arrives(end):
                bad(f"{self._called(owner)}: a ban at end {end}, where no car arrives (one-way)")
            ways = list(self._ways_to(here, target, owner))
            if not ways:
                bad(f"{self._called(owner)}: a ban at end {end} on {self._called(target)}, which cannot be entered from there, "
                    f"also not over at most {MOST_BETWEEN} roads and {LONGEST_BETWEEN} m of junction type {BETWEEN}")
            used.update(key for way in ways for key in way)
        for owner, end, target in sorted(self.closed):
            here = self.segment(owner).points[-end]
            back = [e for key, e in self.ends[here] if key == target]
            if owner == target or not back:
                bad(f"{self._called(owner)}: a closed passage at end {end} to {self._called(target)}, which does not start there")
            elif (target, back[0], owner) not in self.closed:
                bad(f"{self._called(owner)}: the passage at end {end} to {self._called(target)} is closed in one direction only")
        for tile_id, t in self.tiles.items():
            for i, s in enumerate(t.segments):
                if s.junction == BETWEEN and (tile_id, i) not in used:
                    bad(f"{self._called((tile_id, i))} has junction type {BETWEEN}, but no ban leads over it")
        self.r.fact(f"rules: {len(self.bans)} banned turns, {sum(1 for way in used)} roads between the two of a ban, "
                    f"{len(self.closed)} entries for closed passages")

    def _ways_to(self, here: Grid, target: Key, owner: Key) -> Iterator[Tuple[Key, ...]]:
        """The roads of junction type 9 that lead from a node to one where the target can be entered."""
        todo: List[Tuple[Grid, Tuple[Key, ...], int]] = [(here, (), 0)]
        while todo:
            point, way, length = todo.pop()
            for key, end in self.ends[point]:
                s = self.segment(key)
                if key == target and s.leaves(end):
                    yield way
                elif s.junction == BETWEEN and key not in way and key != owner and s.leaves(end) and len(way) < MOST_BETWEEN and \
                        length + s.metres <= LONGEST_BETWEEN:
                    todo.append((s.points[end - 1], way + (key,), length + s.metres))

    def _through_traffic(self) -> None:
        """Run in the emulator, the software does not enter a street of an ordinary class that can be reached only over class 6. A pedestrian
        street leads nowhere: what lies behind it is as cut off as without it."""
        shut = {self.segment(owner).points[-end] for owner, end, _ in self.closed}
        streets = {(tile_id, i): s for tile_id, t in self.tiles.items() for i, s in enumerate(t.segments) if s.direction != SHUT}
        ends = {key: [(p, key if p in shut else None) for p in (s.points[0], s.points[-1])] for key, s in streets.items()}
        free = [key for key, s in streets.items() if s.road_class != RESTRICTED]
        self.r.fact(f"class 6: {len(streets) - len(free)} segments of private or gated streets")
        if len(free) in (0, len(streets)):
            return
        whole, ordinary = Groups(), Groups()
        for key, (a, b) in ends.items():
            whole.join(a, b)
            if streets[key].road_class != RESTRICTED:
                ordinary.join(a, b)
        group = {key: ordinary.of(ends[key][0]) for key in free}
        main = Counter(group.values()).most_common(1)[0][0]
        fine = {main} | {g for key, g in group.items() if streets[key].road_class <= MAIN_CLASS}
        centre = whole.of(main)
        behind = defaultdict(set)
        for key, g in group.items():
            if g not in fine and whole.of(ends[key][0]) == centre:
                behind[g].add(key)
        for keys in behind.values():
            names = sorted({streets[key].called() for key in keys})
            self.r.fault("class", f"{len(keys)} segments of an ordinary class can be reached only over class 6: {', '.join(names[:5])}")

    def _twins(self) -> None:
        """Edge nodes: the BLOCK_ID, the offset and the place of the twin, both ways; turn targets and neighbour lists."""
        self._twins_of(self.tiles, STREETS)
        self._twins_of(self.coarse, COARSE)

    def _twins_of(self, tiles: Dict[int, StreetTile], kind: int) -> None:
        index = self.index if tiles is self.tiles else TileIndex(tiles)
        for block_id, t in tiles.items():
            neighbours = [struct.unpack_from(">I", r)[0] for r in t.tile.raw_sections[9]]
            for other in neighbours:
                self.ref(f"tile {block_id:#x} section 9", other, kind)
            for other in {struct.unpack_from(">I", r)[0] for r in t.tile.raw_sections[8]} - {0}:
                self.ref(f"tile {block_id:#x} section 8", other, STREETS)
            for other in {x[0] for s in t.tile.segs for x in s.turns + s.tolls}:
                self.ref(f"tile {block_id:#x} section 10 or 13", other, kind)
            for node in t.tile.nodes6:
                other, offset = node.ext[:2]
                where = f"tile {block_id:#x}, edge node at {node.xy}"
                if not self.ref(where, other, kind) or other not in tiles:
                    continue
                bad = lambda text: self.r.fault("twins", f"{where}: {text}")
                if other not in neighbours:
                    bad(f"its neighbour {other:#x} is not in section 9")
                there, (x, y) = tiles[other], t.at(node)
                twin = there.edge_at.get(offset)
                if twin is None:
                    bad(f"offset {offset} in tile {other:#x} is no edge node")
                elif twin.ext[:2] != (block_id, t.edge_offset[id(node)]):
                    bad(f"its twin in tile {other:#x} at offset {offset} points at another node")
                elif there.at(twin) != (x, y):
                    bad(f"its twin in tile {other:#x} is at another position")
                elif not (x in (t.box[0], t.box[2]) or y in (t.box[1], t.box[3])):
                    bad("it does not lie on an edge of the tile")
            for node in t.tile.nodes5:
                x, y = t.at(node)
                beyond = [(x - (x == t.box[0]), y)] if x in (t.box[0], t.box[2]) else []
                beyond += [(x, y - (y == t.box[1]))] if y in (t.box[1], t.box[3]) else []
                for other in (i for p in beyond for i in index.at(*p) if i != block_id):
                    self.r.fault("twins", f"tile {block_id:#x}: the node at {node.xy} lies on the edge to tile {other:#x} without a twin")

    # -------------------------------------------------------------- the coarse road level
    def _coarse_level(self) -> None:
        bad = lambda text: self.r.fault("coarse level", text)
        there = {i: set() for i in self.coarse}               # coarse tile -> street tiles that name it as the one above
        nodes = Nearest(c.at(n) for c in self.coarse.values() for n in c.tile.nodes5 + c.tile.nodes6)
        for tile_id, t in self.tiles.items():
            above = struct.unpack_from(">I", self.data[tile_id], 0x58)[0]
            if above in there:
                there[above].add(tile_id)
            for level, at in enumerate(AWAY, 1):
                word = struct.unpack_from(">I", self.data[tile_id], at)[0]
                if level != COARSE or not self.coarse:
                    if word != NO_LEVEL:
                        bad(f"tile {tile_id:#x} is {word} m from the level {level:#04x}, which is not there: the software refuses long routes")
                else:
                    away = max(nodes.metres((x, y)) for x in t.box[::2] for y in t.box[1::2])        # from the corner that has the longest way
                    if abs(word - away) > 5 + 0.02 * word:
                        bad(f"tile {tile_id:#x} is {word} m from the level {level:#04x}, by its nodes {away:.0f} m")
        if not self.coarse:
            return self.r.fact("coarse level: none")
        for block_id, t in self.coarse.items():
            self._coarse_tile(block_id, t, there[block_id])
        self._coarse_nodes(bad)
        self._coarse_segments(bad)
        self.on_streets(self.over, self.road_tolerance)

    def _coarse_tile(self, block_id: int, t: StreetTile, below: Set[int]) -> None:
        bad = lambda text: self.r.fault("coarse level", f"tile {block_id:#x}: {text}")
        for text in t.tile.check():
            bad(text)
        if t.tile.used() > MOST_BYTES:
            bad(f"{t.tile.used()} bytes, the largest on the donor are below {MOST_BYTES}")
        words = struct.unpack_from(">8I", self.data[block_id], 0x54)
        if words[:2] + words[3:] != (0, 0) + (NO_LEVEL,) * 3 + (0, WITHOUT_NUMBERS):
            bad(f"its header has {' '.join(f'{w:#x}' for w in words)} at +0x54")
        cells = [struct.unpack_from(">I", r)[0] for r in t.tile.raw_sections[8]]
        if set(cells) - {0} != below:
            bad(f"section 8 names {len(set(cells) - {0})} street tiles, {len(below)} name this tile as the one above")
        side = words[2]
        if side != min((min(b[2] - b[0], b[3] - b[1]) for b in (self.tiles[i].box for i in below)), default=0):
            return bad(f"its cells have {side} units, not the shortest side of a tile below")
        x0, y0, x1, y1 = t.box
        columns, rows = (x1 - x0) // side, (y1 - y0) // side
        if len(cells) != columns * rows or len(cells) > MOST_CELLS:
            return bad(f"{len(cells)} cells, not {columns} x {rows}")
        for k, cell in enumerate(cells):
            x, y = x0 + k // rows * side + side // 2, y0 + k % rows * side + side // 2
            under = next(iter(self.index.at(x, y)), 0)
            if cell != under:
                bad(f"cell {k} names {cell:#x}, the tile under it is {under:#x}")

    def _coarse_nodes(self, bad) -> None:
        """Every coarse node is a street node with the same flags, and only those are marked there. The edge bit is that of the coarse tile."""
        self.coarse_points: Set[Grid] = set()
        flags = {}
        for t in self.coarse.values():
            for n in t.tile.nodes5 + t.tile.nodes6:
                self.coarse_points.add(t.at(n))
                flags[t.at(n)] = n.flags, 0xFFFF if n.sec == 6 else 0xFFFF & ~AT_EDGE
        found: Dict[Grid, Set[int]] = defaultdict(set)
        for t in self.tiles.values():
            for n in t.tile.nodes5 + t.tile.nodes6:
                found[t.at(n)].add(n.flags)
                if n.flags >> 14 != (2 if t.at(n) in flags else 3):
                    bad(f"the street node at {place_of(t.at(n))} has the flags {n.flags:#06x}, "
                        f"it is {'' if t.at(n) in flags else 'not '}on the coarse level")
        for p, (value, compared) in flags.items():
            if value not in {f & compared for f in found.get(p, ())}:
                bad(f"the node at {place_of(p)} has the flags {value:#06x}, the street nodes there {sorted(map(hex, found.get(p, ())))}")

    def _coarse_segments(self, bad) -> None:
        """Follow the street segments of every coarse one, then compare the bans."""
        main = {(i, k) for i, t in self.tiles.items() for k, s in enumerate(t.segments) if s.road_class <= COARSE_CLASS}
        raw = lambda key: self.tiles[key[0]].tile.segs[key[1]].raw
        outer: Dict[Tuple[Key, int], Tuple[Key, int]] = {}      # street segment and its end -> coarse segment and its end
        taken: Counter = Counter()
        groups, length, streets_of = Groups(), 0, Counter()        # number of streets by the start of their coarse segment
        for tile_id, t in self.coarse.items():
            for i, (s, r) in enumerate(zip(t.segments, t.tile.segs)):
                key, r = (tile_id, i), r.raw
                called = f"segment {i} of tile {tile_id:#x} at {place_of(s.points[0])}"
                length += s.metres
                starts = [(k, e) for k, e in self.ends.get(s.points[0], ()) if k in main and raw(k)[0x0E + e] == r[0x0E]
                          and raw(k)[0x10] == r[0x10]]
                if not starts:
                    bad(f"{called}: no street of its class leaves there with its bearing")
                    continue
                way = [starts[0]]
                while True:
                    k, entered = way[-1]
                    street = self.segment(k)
                    here = street.points[entered - 1]
                    if here in self.coarse_points or len(way) > len(main):
                        break
                    on = [(o, e) for o, e in self.ends[here] if o in main and o != k]
                    if len(on) != 1:
                        break
                    way += on
                taken.update(k for k, _ in way)
                last, entered = way[-1]
                if here != s.points[-1] or raw(last)[0x0F - entered] != r[0x0F]:
                    bad(f"{called}: its streets end at {place_of(here)}, or with another bearing")
                    continue
                if sum(self.segment(k).metres for k, _ in way) != s.metres:
                    bad(f"{called}: {s.metres} m, its streets have {sum(self.segment(k).metres for k, _ in way)} m")
                for k, e in way:
                    street, q = self.segment(k), raw(k)
                    turned = {0: 0, 1: 2, 2: 1, 3: 3}[street.direction] if e else street.direction
                    if (q[0x10], q[0x0B] & 0xCF, turned, q[0x0A] & 0x80, q[0x18]) != \
                            (r[0x10], r[0x0B] & 0xCF, s.direction, r[0x0A] & 0x80, r[0x18]):
                        bad(f"{called}: class, form, direction, built-up bit or slip role is not that of {self._called(k)}")
                if r[0x0A] not in {raw(k)[0x0A] for k, _ in way}:
                    bad(f"{called}: speed {r[0x0A]:#04x} is that of none of its streets")
                self.over.append((tile_id, called, s.points, [k for k, _ in way]))
                outer[way[0]] = key, 0
                outer[last, 1 - entered] = key, 1
                groups.join(s.points[0], s.points[-1])
                streets_of[s.points[0]] += len(way)
        for k in sorted(main):
            if taken[k] != 1:
                bad(f"{self._called(k)} is in {taken[k]} coarse segments, not in one")
        want, have = set(), set()
        for kind, entries in ((0, self.bans), (2, self.closed)):
            for owner, end, target in entries:
                entered = self._entered(owner, end, target, main) if {owner, target} <= main else None
                if entered is None:
                    continue
                if (owner, end) in outer and (target, entered) in outer:
                    want.add((outer[owner, end], outer[target, entered][0], kind))
                else:
                    bad(f"{self._called(owner)}: the coarse level runs through its {'closed passage' if kind else 'ban'} at end {end}")
        for tile_id, t in self.coarse.items():
            for i, segment in enumerate(t.tile.segs):
                for other, to, flag in segment.turns:
                    there = self.coarse.get(other)
                    j = t.index_of.get(id(to)) if isinstance(to, Seg) else there.segment_at.get(to) if there else None
                    have.add((((tile_id, i), flag & 1), None if j is None else (other, j), flag & 2))
        for text, entries in (("is missing", want - have), ("is not on the streets", have - want)):
            for (owner, end), target, kind in sorted(entries, key=repr):
                bad(f"the {'closed passage' if kind else 'ban'} from end {end} of coarse segment {owner[1]} of tile {owner[0]:#x} "
                    f"to {target} {text}")
        parts: Counter = Counter()
        for point, n in streets_of.items():
            parts[groups.of(point)] += n
        share = max(parts.values(), default=0) / max(1, sum(parts.values()))
        if share < JOINED:
            bad(f"only {100 * share:.0f} % of its streets hang together: the software refuses long routes over loose pieces")
        self.r.fact(f"coarse level: {len(self.coarse)} tiles 0x03, {sum(len(t.segments) for t in self.coarse.values())} segments of {len(main)} street "
                    f"segments, {len(self.coarse_points)} nodes, {length / 1000:.1f} km, {len(have)} bans and closed passages, "
                    f"{100 * share:.0f} % in one part, largest {max(t.tile.used() for t in self.coarse.values())} bytes")

    def on_streets(self, over: Iterable[Tuple[int, str, Tuple[Grid, ...], List[Key]]], tolerance: float) -> None:
        """The points of coarse segments are points of their streets, or no farther from them than the points that the streets do not have. Where a street
        turns back at a tile edge its tip can lie a step beyond its two cuts and be left out, so within AT_TIP steps of an end on an edge that is no fault."""
        for tile_id, called, points, keys in over:
            lines = [self.segment(k).points for k in keys]
            shrink = cos(radians(points[0][1] / K))
            flat = lambda p: (p[0] * shrink, p[1])
            off = set(points) - {p for line in lines for p in line}
            if tolerance:
                off = {p for p in off if min(steps_to_line(flat(p), flat(a), flat(b)) for line in lines for a, b in zip(line, line[1:]))
                       * STEP / K * 111_320.0 > tolerance + AS_WELL}
            cuts = [p for k, line in zip(keys, lines) for p in (line[0], line[-1]) if p[0] in self.tiles[k[0]].box[::2] or p[1] in self.tiles[k[0]].box[1::2]]
            off = {p for p in off if all(max(abs(p[0] - q[0]), abs(p[1] - q[1])) > AT_TIP * STEP for q in cuts)}
            if off:
                self.r.fault("coarse level", f"tile {tile_id:#x}: {called}: {len(off)} of its points are not on its streets")

    def _entered(self, owner: Key, end: int, target: Key, main: Set[Key]) -> Optional[int]:
        """The end at which the target of an entry is entered, when it is reached over streets of the coarse level only."""
        here, there = self.segment(owner).points[-end], self.segment(target).points
        for way in ([()] if here in (there[0], there[-1]) else self._ways_to(here, target, owner)):
            if set(way) <= main:
                for k in way:
                    a, b = self.segment(k).points[0], self.segment(k).points[-1]
                    here = b if here == a else a
                return int(here != there[0])
        return None

    # -------------------------------------------------------------- the ground: the scale layers
    def _scale_layers(self) -> None:
        countries = {t.tile.passive[0][1][1] for t in self.tiles.values() if len(t.tile.passive[0]) > 1}
        self.unsigned = self.unsorted = self.large = 0
        for block_type in sorted(SCALES):
            found = [self._scale_block(block_id, SCALES[block_type].shift, countries) for block_id in self.of_type(block_type)]
            if found:
                areas, lines, vertices = map(sum, zip(*found))
                self.r.fact(f"ground: {len(found)} blocks {block_type:#04x}, {areas} areas, {lines} lines, {vertices} vertices")
        for count, text in ((self.unsigned, "road numbers do not have language 0 and flag 0x10: the software draws no road signs"),
                            (self.unsorted, "areas and lines do not stand in the order of their size"),
                            (self.large, f"blocks have more than {MOST_BYTES} bytes, the most in a block of the donor")):
            if count and set(self.types.values()) & set(SCALES) - {ROAD_LINES}:
                self.r.fault("scale layer", f"{count} {text}")
            elif count:                                       # discs of roads alone were first made so; the software takes and draws them
                self.r.fact(f"note: {count} {text}")
        kinds = Counter(x.kind for x in self.labels)
        self.r.fact(f"on the map: {kinds['road']} road numbers, {kinds['area']} names of areas, {kinds['place']} names of places")

    def _scale_block(self, block_id: int, shift: int, countries: Set[int]) -> Tuple[int, int, int]:
        """The numbers of areas, lines and vertices."""
        d = self.data[block_id]
        bad = lambda text: self.r.fault("scale layer", f"block {block_id:#x}: {text}")
        (s0, n0), (s1, n1), (s2, n2), (s3, n3), _, (s5, n5) = (struct.unpack_from(">HH", d, 8 + 4 * i) for i in range(6))
        box, form = struct.unpack_from(">4i", d, SCALE_BOX), struct.unpack_from(">HH", d, SCALE_BOX + 16)
        if form != (1, shift):
            bad(f"vertices of form {form[0]} and shift {form[1]}, not 1 and {shift}")
        limits = [(high - low) >> shift for low, high in zip(box, box[2:])]
        if s0 != SCALE_BOX + 20 or max(limits) > 0xFFFF:
            bad(f"section 0 starts at {s0}, or the box {box} is too large")
        at_area = s1 or s0 + 4 * (n0 + 1)                     # a block with nothing in it has the closing record there
        records = [struct.unpack_from(">HHIiiHH", d, at_area + 20 * i) for i in range(n1 + (bool(n1) or not n2))]
        lines = [struct.unpack_from(">HHIHHHH", d, s2 + 16 * i) for i in range(n2 + bool(n2))]

        # section 0: every record belongs to one category
        groups = [struct.unpack_from(">BBH", d, s0 + 4 * i) for i in range(n0 + 1)]
        firsts = {0: [at_area + 20 * i for i in range(n1 + 1)], 1: [s2 + 16 * i for i in range(n2 + 1)]}
        order = [(flag, (LINES if flag else AREAS).index(code)) if flag < 2 and code in (LINES if flag else AREAS) else (9, 9)
                 for code, flag, _ in groups[:-1]]
        if order != sorted(set(order)) or (9, 9) in order:
            bad(f"the categories {', '.join(f'{code:#04x}' for code, *_ in groups[:-1])} are unknown or not in their order")
            return n1, n2, n3
        code_of: Dict[int, int] = {}
        for flag, section in firsts.items():
            own = [(code, at) for code, f, at in groups[:-1] if f == flag]
            starts = [at for _, at in own] + [section[-1]]
            if (own and starts[0] != section[0]) or starts != sorted(starts) or set(starts) - set(section) or (len(section) > 1 and not own):
                bad(f"the categories do not share out the {len(section) - 1} {'lines' if flag else 'areas'}")
                return n1, n2, n3
            code_of.update((at, code) for (code, low), high in zip(own, starts[1:]) for at in section if low <= at < high)
        last = firsts[1][-1] if n2 else firsts[0][-1]
        if groups[-1] != (0, 0, last):
            bad(f"the last record of section 0 names {groups[-1][2]:#x}, not the closing record of the last section used at {last:#x}: "
                "the software runs into exceptions")

        # sections 1 and 2 share out the vertices and the names
        both = [(at, r[0], r[1], r[-1]) for at, r in zip(firsts[0], records[:n1])]
        both += [(at, r[0], r[1], r[5]) for at, r in zip(firsts[1], lines[:n2])]
        end = (0, 0, lines[-1][1], lines[-1][5]) if n2 else (0, 0, records[-1][1], records[-1][-1])
        starts, names = [r[2] for r in both + [end]], [r[3] for r in both + [end]]
        if starts[0] != s3 or starts[-1] != s3 + 4 * n3 or any(b - a < 4 or (b - a) % 4 for a, b in zip(starts, starts[1:])):
            bad(f"the {n1} areas and {n2} lines do not share out the {n3} vertices")
            return n1, n2, n3
        if n1 and n2 and (records[-1][1], records[-1][-1]) != (starts[n1], names[n1]):
            bad("the closing record of the areas does not name the first vertex and name of the lines")
        if n5 and (names[0], names[-1]) != (s5, s5 + 4 * n5) or any(b < a or (b - a) % 4 for a, b in zip(names, names[1:])):
            bad(f"the {n1} areas and {n2} lines do not share out the {n5} names")
            return n1, n2, n3
        vertices = list(struct.iter_unpack(">HH", d[s3:s3 + 4 * n3]))
        outside = sum(not (u <= limits[0] and v <= limits[1]) for u, v in vertices)
        if outside:
            bad(f"{outside} vertices lie outside the box")

        points_of = lambda i: [(box[0] + (u << shift), box[1] + (v << shift))
                               for u, v in vertices[(starts[i] - s3) // 4:(starts[i + 1] - s3) // 4]]
        used, before = max(starts[-1], names[-1] if n5 else 0), {}
        for i, (at, text_at, _, name_at) in enumerate(both):
            code, points = code_of[at], points_of(i)
            text = self._string(block_id, text_at)
            what = f"{'line' if i >= n1 else 'area'} {i - n1 if i >= n1 else i} of category {code:#04x}" + (f" ({text!r})" if text else "")
            entries = [(self._string(block_id, t), language, flags) for t, language, flags in
                       struct.iter_unpack(">HBB", d[name_at:names[i + 1]])]
            used = max([used] + [t + len(self._string(block_id, t)) + 1 for t, *_ in struct.iter_unpack(">HBB", d[name_at:names[i + 1]])])
            if (entries[0][0] if entries else "") != text:
                bad(f"{what} has the name entry {entries[0][0] if entries else 'none'!r}")
            if i >= n1:
                self._line(bad, what, code, text, points, lines[i - n1], entries, countries)
            else:
                self._area(bad, what, code, points, records[i], entries, 1 << shift)
                if text:
                    self.labels.append(MapLabel("area" if len(points) > 1 else "place", text, records[i][3:5], block_id))
            if text and code in MAIN_ROADS:
                self.labels.append(MapLabel("road", text, None, block_id))
            if len(text) > MOST_DRAWN:
                bad(f"{what} has a name of {len(text)} letters: the software restarts when it draws more than {MOST_DRAWN}")
            size = lines[i - n1][2] if i >= n1 else records[i][2]
            if i >= n1 and code in MAIN_ROADS:
                self.road_lines[self.types[block_id]].append((code, points))
            if i >= n1 and code in (*MAIN_ROADS, RIVER):
                self.lines_in[self.types[block_id]].append((code, points, box))
            elif i < n1 and len(points) > 2:
                self.shapes.append(Shape(self.types[block_id], code, whole_size(size), points, box))
            self.unsorted += size < before.get(code, 0)
            before[code] = size
        if used > MOST_BYTES:
            self.large += 1
        return n1, n2, n3

    def _main_road_lines(self) -> None:
        """The roads of the street tiles against the lines of the scale layers. A road that ends the map can have lost a bit there."""
        bad = lambda text: self.r.fault("main road lines", text)
        streets = [s for t in self.tiles.values() for s in t.segments]
        main = Legs(s.points for s in streets if s.road_class <= LINE_CLASS)
        layers = [layer for layer in (CLOSE, NEXT) if not self.far_tolerance.get(layer)]
        minor_rings = self.minor_rings and bool(self.of_type(NEXT))             # the builder leaves them out of a map of roads alone
        for layer in layers:
            for code, points in self.road_lines[layer]:
                off = next((p for p in along(points, 16 * STEP) if not main.near(p, BESIDE_LINE) and self.index.holds(p, 2 * BESIDE_LINE)), None)
                if off:
                    bad(f"a road line {code:#04x} of layer {layer:#04x} at {place_of(off)} lies on no road of class 0 to {LINE_CLASS}")
        for layer in filter(self.of_type, layers):
            legs = {first: Legs(points for code, points in self.road_lines[layer] if not first or code in MAIN_ROADS[:2]) for first in (True, False)}
            for block_id, t in self.tiles.items():
                for i, s in enumerate(t.segments):
                    first = s.road_class in FIRST_CLASSES
                    if s.road_class > LINE_CLASS or not (first or minor_rings) and s.junction == ROUNDABOUT:
                        continue
                    off = next((p for p in along(s.points, 16 * STEP) if not legs[first].near(p, BESIDE_LINE)), None)
                    if off:
                        bad(f"{self._called((block_id, i))} is {'a roundabout' if s.junction == ROUNDABOUT else 'a road'} of class {s.road_class} "
                            f"without a line of layer {layer:#04x} at {place_of(off)}: the software does not draw it there")

    def _far_lines(self) -> None:
        """The lines of the far layers, which have fewer points than the streets. What holds them where they belong is that they keep points of the
        streets, so each point is looked at, and then how far the streets are from the lines; and that the junctions stay."""
        bad = lambda text: self.r.fault("main road lines", text)
        north = 111_320.0 / K                                 # metres of a unit
        drawn = lambda s, top: s.road_class <= top and (s.road_class in FIRST_CLASSES or self.minor_rings or s.junction != ROUNDABOUT)
        for layer, top in FAR_CLASSES.items():
            tolerance, blocks = self.far_tolerance.get(layer, 0), self.of_type(layer)
            if not tolerance or not blocks:
                continue
            step = 1 << SCALES[layer].shift
            boxes = [struct.unpack_from(">4i", self.data[b], SCALE_BOX) for b in blocks]
            edge = tuple(f(b[k] for b in boxes) for k, f in enumerate((min, min, max, max)))
            squeeze = cos(radians((edge[1] + edge[3]) / 2 / K))
            near = (self.road_tolerance * (1 + 1e-9)) / north + 3 * STEP + 0.75 * step        # a line can be so far from a street for other reasons
            reach = tolerance / north + near
            inside = lambda p, by=0: edge[0] + by / squeeze < p[0] < edge[2] - by / squeeze and edge[1] + by < p[1] < edge[3] - by
            at_side = lambda p, box: p[0] in box[::2] or p[1] in box[1::2]
            streets = [(b, i, s) for b, t in self.tiles.items() for i, s in enumerate(t.segments) if drawn(s, top)]
            metres_of = lambda units: f"{units * north:.0f} m"

            def compare(what: str, lines: List[Tuple[int, List[Grid], Box]], full: List[Tuple[Callable[[], str], Sequence[Grid]]], more: float,
                        there: Callable[[Grid], object]) -> None:
                """`full` are the same lines before they had fewer points."""
                exact, own = Legs(points for _, points in full), Legs((points for _, points, _ in lines), max(Legs.CELL, int(reach)))
                for code, points, box in lines:
                    for p in points:
                        if not at_side(p, box) and not exact.near(p, near + more, squeeze) and there(p):
                            bad(f"a line {code:#04x} of layer {layer:#04x} has a point at {place_of(p)} that is on no {what}")
                            break
                for called, points in full:
                    off = next((p for p in along(points, 16 * STEP) if not own.near(p, reach + more, squeeze) and inside(p, reach)), None)
                    if off:
                        bad(f"{called()} is a {what} without a line of layer {layer:#04x} at {place_of(off)}: none is within {metres_of(reach + more)}")

            roads = [line for line in self.lines_in[layer] if line[0] in MAIN_ROADS[:top + 1]]
            compare(f"road of class 0 to {top}" if top else "road of class 0", roads,
                    [(lambda b=b, i=i: self._called((b, i)), s.points) for b, i, s in streets], 0, lambda p: self.index.holds(p, near / squeeze))
            rivers = [[(code, points, box) for code, points, box in self.lines_in[t] if code == RIVER] for t in (layer, CLOSE)]
            if layer == NEXT and any(rivers):
                compare("river of layer 0x16", rivers[0], [(lambda p=points[0]: f"the river at {place_of(p)}", points) for _, points, _ in rivers[1]],
                        4 * STEP, lambda p: True)

            # junctions: how many ways lead off from the points of the lines, and from the ends of the streets. At a place where roads
            # end, as many lines can end, also when another road passes there or the edge of a tile
            place = 2 * STEP + step // 2                      # a junction and its point on the line are so near in x and in y
            ways: Counter = Counter()
            for _, points, _ in roads:
                for i, p in enumerate(points):
                    ways[p] += 2 if 0 < i < len(points) - 1 else 1
            arms, short = Counter(), lambda a, b: max(abs(a[0] - b[0]), abs(a[1] - b[1])) <= place
            for _, _, s in streets:
                a, b = s.points[0], s.points[-1]
                arms.update((a, b) if not short(a, b) or metres(s.points) > 4 * place * north else ())       # a piece that is one point on the line
            ends = Counter(p for _, _, s in streets for p in (s.points[0], s.points[-1]))

            def finder(found: Iterable[Grid]) -> Callable[[Grid], List[Grid]]:
                cells: Dict[Tuple[int, int], List[Grid]] = defaultdict(list)
                for p in found:
                    cells[p[0] // place, p[1] // place].append(p)
                return lambda p: [q for i in (-1, 0, 1) for j in (-1, 0, 1) for q in cells.get((p[0] // place + i, p[1] // place + j), ()) if short(p, q)]
            ways_at, arms_at, line_ends_at, road_ends_at = map(finder, (ways, arms, *([p for p, n in found.items() if n == 1] for found in (ways, ends))))
            junctions = 0
            for p, n in arms.items():
                if n > 2 and inside(p):
                    junctions += 1
                    have = sum(ways[q] for q in ways_at(p))
                    if have < n:
                        bad(f"{n} roads meet at {place_of(p)}, but the lines of layer {layer:#04x} have {have} ways there")
            for code, points, box in roads:
                for p in (points[0], points[-1]):
                    if ways[p] > 1 or not inside(p) or not self.index.at(*p) or len(line_ends_at(p)) <= len(road_ends_at(p)):
                        continue
                    beside = [arms[q] for q in arms_at(p)]
                    if at_side(p, box):
                        bad(f"a line {code:#04x} of layer {layer:#04x} is cut at {place_of(p)}, at the edge of its tile, and does not go on in the next one")
                    elif max(beside) > 1 if beside else self.index.holds(p, place):
                        bad(f"a line {code:#04x} of layer {layer:#04x} ends at {place_of(p)}, where it meets no other, but the road goes on")
            length = sum(metres(points) for _, points, _ in roads) / 1000
            self.r.fact(f"lines of layer {layer:#04x}: {length:.1f} km of roads with {sum(len(points) for _, points, _ in roads)} vertices, {junctions} junctions")

    def _area_sizes(self) -> None:
        bad = lambda text: self.r.fault("areas", text)
        for s in self.shapes:
            least = SMALLEST.get(s.layer, {}).get(s.code, 0)
            if s.size < SHRUNK * least:
                bad(f"an area of category {s.code:#04x} and {s.size:.0f} m2 at {place_of(s.points[0])} is too small for layer {s.layer:#04x}, "
                    f"{least:.0f} is the least")
        sites: Dict[Tuple[int, Box], List[Shape]] = defaultdict(list)
        for s in self.shapes:
            if s.code == SITE:
                sites[s.layer, s.box].append(s)
        for s in self.shapes:
            for other in sites[s.layer, s.box] if s.code == BUILT_UP else ():
                if abs(s.size - other.size) < 0.1 * other.size and max(abs(a - b) for a, b in zip(s.bounds(), other.bounds())) <= SAME_BOX:
                    bad(f"the ground at {place_of(s.points[0])} is a built-up area of the same shape as well on layer {s.layer:#04x}: "
                        "the software draws it as a town")

    def _line(self, bad, what: str, code: int, text: str, points: List[Grid], record: tuple, entries: List[tuple], countries: Set[int]) -> None:
        length, country = metres(points), record[6]
        if len(points) < 2:
            bad(f"{what} has a single vertex")
        if abs(record[2] - length) > 2 + 0.01 * length:
            bad(f"{what} says {record[2]} m, its vertices make {length:.0f} m")
        road = code in MAIN_ROADS
        if country not in (countries if road else {0}):
            bad(f"{what} has country {country:#x}")
        if road and text and not ROAD_NUMBER.fullmatch(text):
            bad(f"{what} is no road number")
        self.unsigned += road and bool(entries) and entries[0][1:] != (0, 0x10)
        if not road and entries and entries[0][2]:
            bad(f"{what} has a name with flag {entries[0][2]:#04x}")

    def _area(self, bad, what: str, code: int, points: List[Grid], record: tuple, entries: List[tuple], step: int) -> None:
        size, at = record[2], record[3:5]
        if entries and (not entries[0][1] or entries[0][2]):
            bad(f"{what} has a name with language {entries[0][1]} and flag {entries[0][2]:#04x}")
        if len(points) == 1:                                  # the name of a place
            if code != BUILT_UP or not entries:
                bad(f"{what} has one vertex: only a built-up area with a name can")
            elif max(abs(p - q) for p, q in zip(points[0], at)) > step:
                bad(f"{what} has its label away from its vertex")
            return
        if len(set(points)) < 3 or points[0] == points[-1]:
            return bad(f"{what} is no ring of three points or more, or repeats its first point")
        (x0, y0), k = points[0], cos(radians(points[0][1] / K)) * (111_320.0 / K) ** 2
        area = sum((a[0] - x0) * (b[1] - y0) - (b[0] - x0) * (a[1] - y0) for a, b in zip(points, points[1:] + points[:1])) / 2 * k
        if area >= 0:
            bad(f"{what} is {'counter-clockwise' if area else 'without area'}")
        whole = size if size < PACKED_SIZE else PACKED_SIZE + (size - PACKED_SIZE + 1) ** 2      # the most it can stand for
        slack = RING_STEPS * step / K * 111_320.0 * metres(points + points[:1])        # outlines are made simpler, and rounded
        if abs(area) > 1.01 * whole + slack:
            bad(f"{what} says {size} m2, its part here has {abs(area):.0f}")
        elif size < 1:
            bad(f"{what} has no size")

    # -------------------------------------------------------------- search
    def _string(self, block_id: int, at: int) -> str:
        d = self.data[block_id]
        return d[at:d.index(b"\0", at)].decode("latin-1") if at else ""

    def _inside(self, where: str, block_id: int, section: int, size: int, at: int, count: int) -> bool:
        """Records `at` .. of `count` lie in `section` of the block, on record boundaries."""
        start, n = struct.unpack_from(">HH", self.data[block_id], 8 + 4 * section)
        i, rest = divmod(at - start, size)
        if rest or i < 0 or not count or i + count > n:
            self.r.fault("search pointers", f"{where} names {count} records at {at:#x} of block {block_id:#x}, "
                                            f"whose section {section} has {n} of {size} bytes at {start:#x}")
            return False
        return True

    def _records(self, where: str, trie: int, root: Tuple[int, int, int], prefix: str = "", depth: int = 0) -> Iterator[Tuple[int, int, str]]:
        """(block, offset of the section 0 record, name) of every name below a slice of a letter trie, in order."""
        target_type = {LETTERS: COUNTRIES, PLACE_TRIE: PLACES, STREET_TRIE: STREET_LIST, POINT_TRIE: DETAILS}[trie]
        block_id, at, count = root
        if depth > 64:
            raise ValueError(f"{where}: the letter trie goes in circles")
        if not self.ref(where, block_id, trie) or not self._inside(where, block_id, 0, 12, at, count):
            return
        for i in range(count):
            target, letter, leaf, offset, n, _ = struct.unpack_from(">IBBHHH", self.data[block_id], at + 12 * i)
            end = letter in (0, 0x40)                         # 0x40 on the BMW discs, 0 on the others
            path = prefix + ("" if end else chr(letter))
            here = f"{trie:#04x} block {block_id:#x} entry {at + 12 * i:#x} ({path!r})"
            if not leaf:
                yield from self._records(here, trie, (target, offset, n), path, depth + 1)
            elif self.ref(here, target, target_type) and self._inside(here, target, 0, 8, offset, n):
                for k in range(n):
                    name = self._string(target, struct.unpack_from(">H", self.data[target], offset + 8 * k)[0])
                    if not fold(name).startswith(fold(path)) or end and fold(name) != fold(path):
                        self.r.fault("search names", f"{here} leads to {name!r}")
                    yield target, offset + 8 * k, name

    def _search(self) -> None:
        found = {t for t in (PLACE_TRIE, PLACES, STREET_TRIE, STREET_LIST) if self.of_type(t)}
        if not found:
            return self.r.fact("search: none of the blocks 0x0C to 0x0F, so no destination entry")
        sb = self.data[next(iter(self.types))]
        # a town (name, region), or a district with its town as the second name -> street -> district -> segments
        streets: Dict[Tuple[str, str], Dict[str, Dict[str, Set[Key]]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
        inside: Dict[Tuple[str, str], Set[Key]] = defaultdict(set)
        for tile_id, t in self.tiles.items():
            for i, s in enumerate(t.segments):
                town, key = (s.place or "", s.label.region), (tile_id, i)
                part = (s.label.district, town[0])
                for place in (town, part)[:1 + bool(part[0])]:
                    inside[place].add(key)
                    if s.name:
                        streets[place][s.name]["" if place == part else part[0]].add(key)

        reached: Set[Tuple[int, int]] = set()
        countries = list(self._records("superblock +0xc", LETTERS, struct.unpack_from(">IHH", sb, 0x0C)))
        for _ in self._records("superblock +0x44", LETTERS, struct.unpack_from(">IHH", sb, 0x44)):
            pass                                              # the second pointer to the letters has to lead somewhere, too
        roots = {}
        for block_id, at, name in countries:
            record = struct.unpack_from(">H", self.data[block_id], at + 6)[0]
            if self._inside(f"country {name!r}", block_id, 1, 56, record, 1):
                roots.setdefault(struct.unpack_from(">IHH", self.data[block_id], record), name)
                self.owners.append((None, block_id, *struct.unpack_from(">HH", self.data[block_id], record + 0x18)))
        listed: List[Tuple[str, str]] = []
        for root, country in roots.items():
            entries = self._entries_of(f"country {country!r}", PLACE_TRIE, root, reached)
            self._in_order(f"country {country!r}", entries)
            for (name, second), block_id, record in entries:
                if self._inside(f"place {name!r}", block_id, 1, 24, record, 1):
                    listed.append((name, second))
                    self.owners.append(((name, second), block_id, *struct.unpack_from(">HH", self.data[block_id], record + 8)))
                    self._place((name, second), struct.unpack_from(">IHHHHIHH", self.data[block_id], record), streets.get((name, second), {}),
                                inside[name, second], reached)
        for place in sorted(set(streets) - set(listed)):
            self.r.fault("search records", f"{place[0]!r}, {place[1]!r} is in no list of towns, it has {len(streets[place])} streets")
        for block_type in (PLACES, STREET_LIST):
            blocks = self.of_type(block_type)
            for block_id, after, before in zip(blocks, blocks[1:] + [0], [0] + blocks):
                start, n = struct.unpack_from(">HH", self.data[block_id], 8)
                lost = sum((block_id, start + 8 * i) not in reached for i in range(n))
                if lost:
                    self.r.fault("unreachable", f"{lost} of {n} names in block {block_id:#x} of type {block_type:#04x} are in no letter trie")
                chain = struct.unpack_from(">II", self.data[block_id], 0x28)
                if chain != (after, before):
                    self.r.fault("search pointers", f"{block_type:#04x} block {block_id:#x} has the neighbours {chain[0]:#x} and {chain[1]:#x} "
                                                    f"in its chain, not {after:#x} and {before:#x}")
                if len(self.data[block_id]) > MOST_BYTES:
                    self.r.fault("search pointers", f"{block_type:#04x} block {block_id:#x} has more than {MOST_BYTES} bytes")
        self.r.fact(f"search: countries {', '.join(c[2] for c in countries)}; {len(listed)} towns and districts, "
                    f"{len({s.name for t in self.tiles.values() for s in t.segments} - {None})} street names")

    def _entries_of(self, where: str, trie: int, root: Tuple[int, int, int], reached: Set[Tuple[int, int]]
                    ) -> List[Tuple[Tuple[str, str], int, int]]:
        """((name, second name), block, offset of the record) of every entry of a list, in order."""
        out, seen = [], set()
        for block_id, at, name in self._records(where, trie, root):
            if (block_id, at) in seen:
                continue                                      # one group can hang on two letters, an accented and a plain one
            seen.add((block_id, at))
            _, _, second, record = struct.unpack_from(">4H", self.data[block_id], at)
            out.append(((name, self._string(block_id, second)), block_id, record))
        reached |= seen
        return out

    def _in_order(self, where: str, entries: Sequence[Tuple[Tuple[str, str], int, int]]) -> None:
        names = [e[0] for e in entries]
        for a, b in zip(names, names[1:]):
            if list(map(fold, a)) > list(map(fold, b)):
                self.r.fault("search names", f"list of {where}: {', '.join(filter(None, b))!r} stands behind {', '.join(filter(None, a))!r}")
        for name, n in Counter(names).items():
            if n > 1:
                self.r.fault("search names", f"list of {where}: {', '.join(filter(None, name))!r} is there {n} times")

    def _place(self, town: Tuple[str, str], record: Sequence[int], streets: Dict[str, Dict[str, Set[Key]]], inside: Set[Key],
               reached: Set[Tuple[int, int]]) -> None:
        """One 0x0C record: the centre of a town or district, and its list of streets with all links. A name that is in several parts of
        a town has an entry without a second name that leads to all of them, and one for each part."""
        place = ", ".join(filter(None, town))
        *root, _, _, centre, offset, _ = record
        if self.ref(f"place {place!r}, centre", centre, STREETS) and centre in self.tiles:
            i = self.tiles[centre].segment_at.get(offset)
            if i is None:
                self.r.fault("search links", f"place {place!r}: its centre {offset} in tile {centre:#x} is no segment")
            elif (centre, i) not in inside:
                self.r.fault("search links", f"place {place!r}: its centre is {self._called((centre, i))} in {self.segment((centre, i)).place!r}")
            else:
                self.centres[town] = centre, i
        wanted: Dict[Tuple[str, str], Set[Key]] = {}
        for name, parts in streets.items():
            for part, keys in parts.items():
                wanted[name, part or (town[0] if len(parts) > 1 else "")] = keys
            if len(parts) > 1:
                wanted[name, ""] = set().union(*parts.values())
        entries = self._entries_of(f"place {place!r}", STREET_TRIE, tuple(root), reached) if root[2] or streets else []
        self._in_order(repr(place), entries)
        for name, block_id, pointer in entries:
            where = f"street {', '.join(filter(None, name))!r} in the list of {place!r}"
            if name not in wanted:
                self.r.fault("search records", f"{where} is no street or part of it")
            linked = self._links(where, block_id, pointer, name, wanted.get(name))
            missing = wanted.get(name, set()) - linked
            if missing and self._full(name[0], wanted):
                self.r.fact(f"search: list of {place!r}: {len(missing)} of {len(wanted[name])} segments of "
                            f"{', '.join(filter(None, name))!r} have no link, its record is full")
            elif missing:
                self.r.fault("unlinked pieces", f"list of {place!r}: {len(missing)} of {len(wanted[name])} segments of "
                                                f"{', '.join(filter(None, name))!r} have no link")
        for name in sorted(set(wanted) - {e[0] for e in entries}):
            if name[1] or len(streets[name[0]]) == 1 or not self._full(name[0], wanted):
                self.r.fault("search records", f"list of {place!r}: street {', '.join(filter(None, name))!r} has no record")
        self.r.fact(f"search: list of {place!r}: {len(entries)} street records")

    def _full(self, name: str, wanted: Dict[Tuple[str, str], Set[Key]]) -> bool:
        """The links of a name do not all fit: a record holds 255 of them, and all entries of one name are in one block."""
        same = {entry: len(self._runs(keys)) for entry, keys in wanted.items() if fold(entry[0]) == fold(name)}
        texts = sum(len(text) + 1 for text in {text for entry in same for text in entry if text})
        return max(same.values()) > 0xFF or 0x30 + texts + sum(14 + 24 * n for n in same.values()) > MOST_BYTES - 4

    def _runs(self, keys: Set[Key]) -> List[Key]:
        """The first segments of the runs that one link can name: neighbours in section 4 with one label."""
        name = lambda key: self.tiles[key[0]].tile.segs[key[1]].name
        return [k for k in keys if (k[0], k[1] - 1) not in keys or name((k[0], k[1] - 1)) != name(k)]

    def _links(self, where: str, block_id: int, pointer: int, name: Tuple[str, str], allowed: Optional[Set[Key]]) -> Set[Key]:
        """The segments to which the links of a street record lead."""
        linked: Set[Key] = set()
        if not self._inside(where, block_id, 1, 6, pointer, 1):
            return linked
        first, count, numbered = struct.unpack_from(">HBB", self.data[block_id], pointer)
        if not self._inside(where, block_id, 2, 24, first, count):
            return linked
        ranges = []
        for k in range(count):
            x, y, *numbers, tile_id, offset, n = struct.unpack_from(">iiHHHHIHH", self.data[block_id], first + 24 * k)
            ranges.append(any(v != NO_NUMBER for v in numbers))
            if not self.ref(where, tile_id, STREETS) or tile_id not in self.tiles:
                continue
            t = self.tiles[tile_id]
            i = t.segment_at.get(offset)
            if i is None or not n or i + n > len(t.segments):
                self.r.fault("search links", f"{where}: {n} segments at {offset} of tile {tile_id:#x} do not exist")
                continue
            run = {(tile_id, j) for j in range(i, i + n)}
            strange = sorted(key for key in run if allowed is not None and key not in allowed or self.segment(key).name != name[0])
            if strange:
                s = self.segment(strange[0])
                self.r.fault("search links", f"{where}: link {k} leads to {s.called()} in {s.label.district or s.place!r}, tile {tile_id:#x}")
                continue
            if run & linked:
                self.r.fault("search links", f"{where}: link {k} leads to segments of another link")
            if (x, y) != ((t.box[0] + t.box[2]) // 2, (t.box[1] + t.box[3]) // 2):
                self.r.fault("search links", f"{where}: link {k} has a position that is not the centre of tile {tile_id:#x}")
            if tuple(numbers) != range_of(t.numbers[i:i + n]):
                self.r.fault("search numbers", f"{where}: link {k} has the range {tuple(numbers)}, its segments {range_of(t.numbers[i:i + n])}")
            linked |= run
        if bool(numbered) != any(ranges):
            self.r.fault("search numbers", f"{where}: its record says {'' if numbered else 'no '}numbers, its links do not")
        return linked


    # -------------------------------------------------------------- points of interest
    def _points(self) -> None:
        d = self.data[self.of_type(0x07)[0]]
        at, count = struct.unpack_from(">HH", d, 8)
        offered = [struct.unpack_from(">H", d, at + 6 * i)[0] for i in range(count)]
        lists: Dict[PointList, List[Tuple[int, int]]] = {}                    # -> its records in 0x10, in order
        for owner in self.owners:
            for of, root in self._point_lists(*owner):
                lists[of] = list(dict.fromkeys(r[:2] for r in self._records(of.where, POINT_TRIE, root)))      # a group can hang on two letters
        named_in: Counter = Counter()
        for _, block_id, _, count in self.owners:
            named_in[block_id] += count
        for block_id in self.of_type(PLACES) + self.of_type(COUNTRIES):
            self._closing_record(block_id, named_in)
        if not any(self.of_type(t) for t in (SYMBOLS, DETAILS, POINT_TRIE)):
            return self.r.fact("points of interest: none")

        bad = lambda text: self.r.fault("points", text)
        if offered != sorted(set(offered)) or set(offered) != {of.category for of in lists if of.place}:
            bad(f"0x07 offers the categories {offered}, the lists of the towns have {sorted({of.category for of in lists if of.place})}")
        points = {record: self._point(*record) for records in lists.values() for record in records}
        for of, records in lists.items():
            self._point_list(bad, of, [points[r] for r in records], [points[r] for r in lists.get(of._replace(brand=None), ())])
        self._point_blocks(set(points))
        copies: Dict[int, List[Tuple[PointList, Tuple[int, int]]]] = defaultdict(list)
        for of, records in lists.items():
            for record in records:
                copies[points[record].number].append((of, record))
        national, own = set(), {}
        for number, found in sorted(copies.items()):
            own[number] = self._copies(bad, number, [(of, points[record]) for of, record in found], [record for _, record in found])
            national |= {number for of, _ in found if of.place is None}
        shown = self._symbols(bad, points, own, national)
        self.r.fact(f"points of interest: {len(copies)} in {len(offered)} categories, {sum(of.brand is None and bool(of.place) for of in lists)} lists of "
                    f"{len({of.place for of in lists if of.place})} towns and districts, {sum(of.brand is not None for of in lists)} of brands, "
                    f"{len(national)} in the list of the country, {len(points)} records, {shown} symbols")

    def _closing_record(self, block_id: int, named_in: Counter) -> None:
        """Section 3 ends with a record that is not counted. It ends the brands of the last category. `named_in`: how many records of a block its
        towns and countries name."""
        start, n = struct.unpack_from(">HH", self.data[block_id], 8 + 4 * 3)
        if start:
            brands_at, brands = struct.unpack_from(">HH", self.data[block_id], 8 + 4 * 5)
            end = brands_at + 12 * brands if brands_at else start + 12 * (n + 1)
            if self.data[block_id][start + 12 * n:][:12] != struct.pack(">10xH", end):
                self.r.fault("points", f"section 3 of block {block_id:#x} has no closing record with {end}")
        named = named_in[block_id]
        if named != n:
            self.r.fault("points", f"section 3 of block {block_id:#x} has {n} records, its towns or countries name {named}")

    def _point_lists(self, place: Optional[Tuple[str, str]], block_id: int, at: int, count: int
                     ) -> Iterator[Tuple[PointList, Tuple[int, int, int]]]:
        """The lists of a town or country with the roots of their letters."""
        name = ", ".join(filter(None, place)) if place else "the country"
        if not count or not self._inside(f"points of interest of {name!r}", block_id, 3, 12, at, count):
            return
        d = self.data[block_id]
        rows = [struct.unpack_from(">IHHHH", d, at + 12 * i) for i in range(count + 1)]        # the next record ends the brands
        categories = [row[3] for row in rows[:count]]
        if categories != sorted(set(categories)):
            self.r.fault("points", f"the categories of {name!r} are not in order: {categories}")
        for (*root, category, first), (*_, after) in zip(rows, rows[1:]):
            yield PointList(place, category, None), tuple(root)
            where = f"category {category} of {name!r}, brands"
            if after == first:
                continue
            if (after - first) % 12 or after < first or not self._inside(where, block_id, 5, 12, first, (after - first) // 12):
                self.r.fault("points", f"{where}: they go from {first} to {after}")
                continue
            for k in range(first, after, 12):
                *root, text, _ = struct.unpack_from(">IHHHH", d, k)
                yield PointList(place, category, self._string(block_id, text)), tuple(root)

    def _point(self, block_id: int, at: int) -> PointRecord:
        d = self.data[block_id]
        text = lambda where: self._string(block_id, where)
        name, _, district, record = struct.unpack_from(">4H", d, at)
        x, y, link, links, brand, street, town, region, country, _ = struct.unpack_from(">ii7HI", d, record)
        house, number, phone, postcode, _ = struct.unpack_from(">HIHHI", d, record + 26)
        self._inside(f"point of interest {number}", block_id, 1, 40, record, 1)
        self._inside(f"point of interest {number}", block_id, 4, 8, link, links)
        return PointRecord(text(name), text(district), (x, y), text(brand), text(street), (text(town), text(region)), text(country), text(house),
                      text(phone), text(postcode), number, struct.unpack_from(">IHH", d, link))

    def _point_list(self, bad, of: PointList, points: List[PointRecord], category: List[PointRecord]) -> None:
        """One list: its order, the town of its points, and for a list of a brand that it has all of them."""
        where = of.where
        names = [fold(p.name) for p in points]
        if names != sorted(names):
            bad(f"{where}: the names are not in order")
        if len({p.number for p in points}) < len(points) or not points:
            bad(f"{where}: it is empty, or has a point twice")
        if of.place:
            for p in points:
                if p.town != of.place:
                    bad(f"{where}: {p.name!r} is filed in {', '.join(p.town)!r}")
        if of.brand is not None and {p.number for p in points} != {p.number for p in category if p.brand == of.brand}:
            bad(f"{where}: these are not the points of that brand")

    def _point_blocks(self, reached: Set[Tuple[int, int]]) -> None:
        """Every record of 0x10 is in a list, and its blocks are a chain."""
        blocks = self.of_type(DETAILS)
        for block_id, after, before in zip(blocks, blocks[1:] + [0], [0] + blocks):
            d = self.data[block_id]
            start, n = struct.unpack_from(">HH", d, 8)
            lost = sum((block_id, start + 8 * i) not in reached for i in range(n))
            if lost:
                self.r.fault("unreachable", f"{lost} of {n} points of interest in block {block_id:#x} are in no list")
            if struct.unpack_from(">II", d, 0x28) != (after, before):
                self.r.fault("points", f"0x10 block {block_id:#x} has wrong neighbours in its chain")
        for block_id in blocks + self.of_type(POINT_TRIE) + self.of_type(SYMBOLS):
            if len(self.data[block_id]) > MOST_BYTES:
                self.r.fault("points", f"block {block_id:#x} has more than {MOST_BYTES} bytes")

    def _copies(self, bad, number: int, found: List[Tuple[PointList, PointRecord]], records: List[Tuple[int, int]]
                ) -> Tuple[Optional[Tuple[int, int]], int]:
        """The records of one point agree, and are in the lists where its segment is filed. -> its record in the list of its town, category."""
        (of, p), *_ = found
        what = f"point of interest {number}, {p.name!r}"
        bare = lambda q: q._replace(district="", town=("", ""))
        if any(bare(q) != bare(p) for _, q in found) or len({o.category for o, _ in found}) > 1:
            bad(f"{what}: its records differ")
        if any(not (c.isalnum() or c in " ',.") or c != c.lower() for c in p.name + p.brand) or not p.name:
            bad(f"{what}: its name or brand has letters that no name on the donor has")
        tile_id, offset, side = p.link
        if not self.ref(what, tile_id, STREETS) or tile_id not in self.tiles:
            return None, of.category
        i = self.tiles[tile_id].segment_at.get(offset)
        if i is None:
            bad(f"{what}: {offset} in tile {tile_id:#x} is no segment")
            return None, of.category
        s = self.segment((tile_id, i))
        if p.street != (s.name or ""):
            bad(f"{what}: its street is {p.street!r}, its segment is {s.called()}")
        shrink = cos(radians(p.at[1] / K))
        flat = lambda q: (q[0] * shrink / K * 111_320.0, q[1] / K * 111_320.0)
        away, _, left, sure = beside_line(flat(p.at), [flat(q) for q in s.points])
        if away > MOST_BESIDE:
            bad(f"{what}: it is {away:.0f} m from its segment, {s.called()}")
        if (side == 2) != (of.category == CENTRE) or side > 2 or side < 2 and sure and away > SURE and left != (side == 0):
            bad(f"{what}: it says side {side}, but is on the {'left' if left else 'right'} of its segment")
        town = s.place or "", s.label.region
        wanted = {town: s.label.district}
        if s.label.district:
            wanted[s.label.district, town[0]] = ""
        have = {o.place: q.district for o, q in found if o.place and o.brand is None}
        if have != wanted:
            bad(f"{what}: it is in the lists of {sorted(have.items())}, its segment is in {sorted(wanted.items())}")
        if any(o.place is None and (q.town, q.district) != (town, s.label.district) for o, q in found):
            bad(f"{what}: in the list of the country it is not filed as in that of its town")
        for place in have:
            if (PointList(place, of.category, p.brand) in {o for o, _ in found}) != bool(p.brand):
                bad(f"{what}: it has the brand {p.brand!r}, which is not so in the lists of {', '.join(place)!r}")
        self.points[number] = p, of.category
        return next((r for (o, _), r in zip(found, records) if o.place == town and o.brand is None), None), of.category

    def _symbols(self, bad, points: Dict[Tuple[int, int], PointRecord], own: Dict[int, Tuple[Optional[Tuple[int, int]], int]], national: Set[int]) -> int:
        """0x06: every point once, with the values of the record in the list of its town."""
        shown: Counter = Counter()
        for block_id in self.of_type(SYMBOLS):
            d = self.data[block_id]
            start, n = struct.unpack_from(">HH", d, 8)
            x0, y0, x1, y1 = struct.unpack_from(">4i", d, SYMBOL_BOX)
            rows = [struct.unpack_from(">I6HI", d, start + 28 * i) for i in range(n)]
            if [r[2:4] for r in rows] != sorted(r[2:4] for r in rows):
                bad(f"the symbols of block {block_id:#x} are not in order")
            for target, record, u, v, category, brand, flag, number in rows:
                what = f"symbol of point {number} in block {block_id:#x}"
                shown[number] += 1
                self.ref(what, target, DETAILS)
                p = points.get((target, record))
                if p is None or own.get(number) != ((target, record), category):
                    bad(f"{what}: it does not name the record of that point in category {category} of its town")
                    continue
                if (x0 + u * STEP, y0 + v * STEP) != p.at or not (x0 <= p.at[0] < x1 and y0 <= p.at[1] < y1) or self._string(block_id, brand) != p.brand:
                    bad(f"{what}: its place or brand is not that of {p.name!r}")
                if flag != (number in national):
                    bad(f"{what}: its flag is {flag}, but it is {'' if number in national else 'not '}in the list of the country")
        wrong = [n for n in own if shown[n] != 1] + [n for n in shown if n not in own]
        if wrong:
            bad(f"{len(wrong)} points of interest are not on the map just once, such as {wrong[0]}")
        return sum(shown.values())


def whole_size(size: int) -> float:
    """The square metres that the size of an area stands for."""
    return size if size < PACKED_SIZE else PACKED_SIZE + (size - PACKED_SIZE) ** 2


def range_of(rows: Iterable[Sequence[int]]) -> Tuple[int, int, int, int]:
    """Lowest and highest even, lowest and highest odd number of a run of segments. A side of scheme 1 has all numbers between."""
    even, odd = set(), set()
    for a, b, c, d, scheme in rows:
        for low, high in map(sorted, ((a, c), (b, d))):
            if low != NO_NUMBER:
                for n in (range(low, high + 1) if scheme == 1 else (low, high)):
                    (odd if n % 2 else even).add(n)
    return tuple(f(s) if s else NO_NUMBER for s in (even, odd) for f in (min, max))


def cd_id_of(bibliography: bytes) -> Optional[int]:
    match = re.match(rb"CD-ID\s+(\d{1,5})\b", bibliography)
    return int(match[1]) if match else None


# ------------------------------------------------------------------ OpenStreetMap
class Way(NamedTuple):
    name: Optional[str]
    points: Tuple[Tuple[int, int], ...]       # CARIN units


CLASSES = {c + link for c in ("motorway", "trunk", "primary", "secondary", "tertiary") for link in ("", "_link")} | {
    "unclassified", "residential", "living_street", "road", "service"}
LOCAL = ("unclassified", "residential", "living_street", "road", "service")
NO_SERVICE = ("driveway", "parking_aisle", "drive-through", "emergency_access")


def open_road(tags: dict) -> bool:
    """A road that every car may use, a service road without a name too."""
    vehicles = next((tags[k] for k in ("motorcar", "motor_vehicle", "vehicle") if tags.get(k)), None)
    if tags.get("highway") not in CLASSES or tags.get("area") == "yes" or vehicles in ("no", "private") or \
            tags["highway"] == "service" and tags.get("service") in NO_SERVICE:
        return False
    return tags.get("access") not in ("no", "private") or vehicles in ("yes", "designated", "permissive", "destination")


def walked(tags: dict) -> bool:
    """A pedestrian street that anybody may use, whatever is said of cars. No square."""
    foot = tags.get("foot")
    return tags.get("highway") == "pedestrian" and tags.get("area") != "yes" and foot not in ("no", "private") and (
        tags.get("access") not in ("no", "private") or foot in ("yes", "designated", "permissive", "destination"))


def is_lane(tags: dict) -> bool:
    return tags.get("highway") == "service" and not tags.get("name")


# who may pass, by the most special tag; of several words the kindest one counts, and one that is not here lets everybody pass
SOME_CARS = ("private", "permit", "customers", "delivery", "residents", "residential", "employees", "key", "military")
NO_CARS = ("no", "agricultural", "forestry", "emergency", "bus", "psv", "hgv", "bicycle", "foot")


def who_may_pass(tags: dict) -> Optional[str]:
    """all, destination, some, none; None when the tags do not say."""
    value = next((tags[k] for k in ("motorcar", "motor_vehicle", "vehicle", "access") if k in tags), None)
    if value is None:
        return None
    words = [w.strip() for w in value.split(";")]
    if any(w not in SOME_CARS + NO_CARS + ("destination",) for w in words):
        return "all"
    return "destination" if "destination" in words else "some" if any(w in SOME_CARS for w in words) else "none"


BLOCKS_CARS = {"bollard", "block", "concrete_block", "jersey_barrier", "log", "debris", "boulder", "planter", "chain", "bar", "fence", "wall",
               "hedge", "barrier_board", "wedge", "tank_trap", "bus_trap", "sump_buster", "cycle_barrier", "motorcycle_barrier",
               "kissing_gate", "wicket_gate", "stile", "horse_stile", "turnstile", "full-height_turnstile", "pedestrian only"}
GATES = {"gate", "lift_gate", "swing_gate", "sliding_gate", "sliding_beam", "hampshire_gate", "wire_gate", "yes"}


def barrier_of(tags: dict) -> str:
    """closed: no car passes. gate: a way in, but not a way through. open."""
    kind, who = tags.get("barrier", "no"), who_may_pass(tags)
    if kind == "no" or who == "all":
        return "open"
    if who:
        return "closed" if who == "none" else "gate"
    if tags.get("locked") == "yes" or kind == "bollard" and tags.get("bollard") == "rising" or kind in GATES:
        return "gate"
    return "closed" if kind in BLOCKS_CARS and not (kind == "bollard" and tags.keys() & {"maxwidth", "maxwidth:physical"}) else "open"


def oneway(tags: dict) -> int:
    """1 along the nodes, -1 against them, 0 both ways."""
    said = {"yes": 1, "true": 1, "1": 1, "-1": -1, "reverse": -1, "no": 0}.get(tags.get("oneway"))
    return said if said is not None else int(tags["highway"] == "motorway" or tags.get("junction") in ("roundabout", "circular"))


def signed_limit(tags: dict) -> Optional[float]:
    """The limit in km/h. A number without a unit is km/h, but mph behind GB:. It can stand behind a country and the word zone, as in
    DE:zone30, and walk and living_street are 7. Where maxspeed has no number, the keys for zones are looked at; source:maxspeed only
    when a country stands there, since it can also be a date or the name of a source."""
    for key in ("maxspeed", "zone:maxspeed", "maxspeed:type", "source:maxspeed"):
        text = re.sub(r"(?<![0-9])\s+|\s+(?![0-9])", "", tags.get(key, "").lower())           # blanks, but not between two numbers
        country = text[:2] if re.match("[a-z][a-z]:", text) else ""
        if key == "source:maxspeed" and not country:
            continue
        text = text[3:] if country else text
        if text == "walk" or country and text == "living_street":
            return 7
        if country and text.startswith("zone"):
            text = text[4:].lstrip(":")
        number = text.replace("km/h", "").replace("kmh", "").replace("mph", "").partition(".")[0]
        if re.fullmatch("[0-9]+([.][0-9]+)?(mph|km/h|kmh)?", text):
            return int(number) * (1.609344 if text.endswith("mph") or country == "gb" and "km" not in text else 1)
    return None


def slow(tags: dict) -> bool:
    """At most 20 mph; also a living street of which no limit is known."""
    limit = signed_limit(tags)
    return tags.get("highway") == "living_street" if limit is None else limit < SLOW_KMH + 0.5


def road_numbers(ref: str) -> Tuple[str, ...]:
    """British road numbers as the disc has them, at most two: "A20;A2" -> a20, a2; "A1(M)" -> "a1 m"."""
    parts = [re.sub(r"\(m\)$", " m", re.sub(r"\s", "", part.lower())) for part in ref.split(";")]
    return tuple(dict.fromkeys(p for p in parts if ROAD_NUMBER.fullmatch(p)))[:2]


def house_numbers(text: str) -> Set[int]:
    """12A -> 12; 12-16 -> 12 and 16; 12;14 -> both; a name or a flat -> none."""
    out = set()
    for part in re.split("[;,/&]", text):
        match = re.fullmatch(r"\s*(\d+)\s*[a-zA-Z]?(\s*[-\u2013]\s*(\d+)\s*[a-zA-Z]?)?\s*", part)
        out |= {int(n) for n in (match[1], match[3]) if n and 0 < int(n) < NO_NUMBER} if match else set()
    return out


# category of a point of interest: the tags of an object of it
POINT_TAGS = {
    11: "shop=car|car_repair craft=car_repair", 12: "amenity=fuel", 13: "amenity=car_rental shop=car_rental", 16: "highway=services|rest_area",
    20: "tourism=attraction|zoo|aquarium", 21: "tourism=hotel|motel|guest_house|hostel|bed_and_breakfast|apartment",
    22: "amenity=restaurant|fast_food|cafe|food_court|ice_cream", 23: "amenity=bank|bureau_de_change",
    24: "amenity=community_centre|social_centre", 25: "amenity=library", 26: "amenity=courthouse", 28: "highway=speed_camera",
    29: "office=diplomatic amenity=embassy", 30: "amenity=atm atm=yes", 31: "information=office|visitor_centre", 32: "tourism=museum|gallery",
    33: "amenity=theatre|arts_centre|concert_hall building=theatre",
    35: "leisure=sports_centre|fitness_centre|stadium|sports_hall|ice_rink|bowling_alley|horse_riding club=sport|bowling",
    36: "amenity=place_of_worship",
    37: "historic=castle|monument|manor|fort|ruins|city_gate|archaeological_site|building|memorial landuse=cemetery",
    38: "tourism=theme_park leisure=water_park",
    39: "leisure=park|nature_reserve|common landuse=recreation_ground|village_green boundary=national_park",
    40: "amenity=conference_centre|exhibition_centre|events_venue", 41: "amenity=hospital healthcare=hospital", 42: "amenity=police",
    43: "amenity=townhall office=government", 44: "amenity=post_office",
    45: "amenity=doctors|dentist|clinic|veterinary social_facility=nursing_home|assisted_living|group_home healthcare=doctor|dentist|clinic|"
        "centre|physiotherapist|alternative|psychotherapist|rehabilitation|podiatrist|midwife|hospice",
    46: "amenity=pharmacy healthcare=pharmacy shop=chemist",
    47: "shop=supermarket|convenience|department_store|mall|general|wholesale|variety_store|frozen_food", 49: "amenity=cinema",
    50: "leisure=golf_course", 51: "railway=station|halt", 52: "aeroway=aerodrome|terminal", 53: "amenity=ferry_terminal", 54: "amenity=bus_station",
    55: "leisure=marina", 56: "amenity=school|kindergarten|college|university|childcare", 57: "amenity=pub|bar|nightclub|casino|biergarten",
    58: "barrier=border_control", 59: "shop=motorcycle|motorcycle_repair", 61: "landuse=industrial|commercial office=company man_made=works"}
PARKING, PARK_AND_RIDE, SIGHTS, GREENS, CAMERAS = 14, 15, 37, 39, 28
BRANDED = (11, 12, 13, 14, 21, 22, 23, 30, 46, 47, 49, 59)        # categories whose points have a brand
LONG_NAME = 20                                # letters from which on a name can be cut on the disc
UNNAMED = (12, 14, 15, 28, 30, 42, 44)        # categories whose objects need no name; the builder makes one
WOODS = {"natural": ("wood", "heath"), "landuse": ("forest", "grass")}        # large ones with a name are among the parks
POINT_KINDS = {(key, value): category for category, text in POINT_TAGS.items() for part in text.split()
               for key, _, values in [part.partition("=")] for value in values.split("|")}


def point_categories(tags: dict) -> Set[int]:
    """The categories to which an object belongs by its tags."""
    if tags.get("shop") == "vacant" or any(tags.get(k) == "yes" for k in ("disused", "abandoned", "demolished", "closed")):
        return set()
    out = {POINT_KINDS[item] for item in tags.items() if item in POINT_KINDS}
    if tags.get("amenity") == "parking" and tags.get("access") not in ("private", "no", "customers", "permit", "residents", "employees", "staff",
            "delivery") and tags.get("parking") not in ("street_side", "lane", "on_kerb", "half_on_kerb", "shoulder"):
        ride = tags.get("park_ride", "no") != "no"
        if ride or tags.get("name") or tags.get("fee") == "yes" or tags.get("access") in ("yes", "public", "permissive"):
            out.add(PARK_AND_RIDE if ride else PARKING)
    if tags.get("tourism") != "information":
        out.discard(31)
    if tags.get("historic") == "memorial" and not (tags.get("wikipedia") or tags.get("wikidata")) and tags.get("landuse") != "cemetery":
        out.discard(SIGHTS)
    called = any(tags.get(k) for k in ("name", "brand", "operator"))
    return {c for c in out if called or c in UNNAMED and (tags.get("atm") != "yes" or tags.get("amenity") == "atm")}      # atm=yes alone: of a shop


def point_letters(name: str) -> str:
    """For comparing the names of points of interest: words of letters and digits. The disc has no other characters but ' , and . in them,
    nothing of a sign such as (TM), and no letter that is not Latin: "Jinshi \u9526\u98df" is "jinshi" there."""
    name = "".join(" " if unicodedata.category(c) == "So" else STRAIGHT.get(c, c) for c in name.lower())
    text = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    text = "".join(c if c < "\u0100" or c in "\u02bb\u02bc" else " " for c in text)
    return " ".join("".join("" if c in "'\u2018\u2019\u201b\u2032`\u00b4\u02bb\u02bc" else c if c.isalnum() else " " for c in text).split())


def letters(name: str) -> str:
    """For comparing street names: letters and digits only."""
    return "".join(c for c in unicodedata.normalize("NFKD", name).lower() if c.isalnum())


# road class of the other kinds; a tertiary road can also be a local street
CLASS_OF = {"motorway": 0, "motorway_link": 0, "trunk": 1, "primary": 2, "primary_link": 2, "secondary": 3, "secondary_link": 3}
TERTIARY, TERTIARY_RULES = ("tertiary", "tertiary_link"), ("all", "numbered")
SLIP_FORMS = {"motorway_link": 0, "trunk_link": 7}       # form of way: this, plus 1 onto the main road, 2 off it, 3 from one to another


class Road(NamedTuple):
    """An OSM way that belongs on the disc, or that can."""
    id: int
    name: Optional[str]                       # as on the disc
    nodes: Tuple[int, ...]
    tags: dict
    oneway: int
    lane: bool                                # a service road without a name: on the disc only where it joins a street to the map


class House(NamedTuple):
    street: str                               # letters() of it
    numbers: Tuple[int, ...]
    at: Tuple[int, int]                       # CARIN units
    text: str


class Osm:
    """What an Overpass answer says about the map."""

    def __init__(self, elements: Iterable[dict]):
        self.items: Dict[Tuple[str, int], dict] = {}          # the ways and relations; of a node there are only its place and its tags
        for e in elements:
            key = e["type"], e["id"]
            self.items[key] = {**self.items[key], **e} if key in self.items else e
        self.at = {i: to_carin(e["lon"], e["lat"]) for (kind, i), e in self.items.items() if kind == "node"}
        # the points that only give a line its shape have none, and are not in here
        self.tags = {key: e.get("tags") or {} for key, e in self.items.items() if key[0] != "node" or e.get("tags")}
        self.items = {key: e for key, e in self.items.items() if key[0] != "node"}
        larger = sorted(self.items.items())
        self.roads: List[Road] = []
        self.walks: List[Road] = []                           # pedestrian streets
        for (kind, i), e in larger:
            tags = self.tags[kind, i]
            if kind == "way" and walked(tags) and len(set(e.get("nodes", ()))) > 1 and all(n in self.at for n in e["nodes"]):
                nodes = tuple(n for k, n in enumerate(e["nodes"]) if not k or n != e["nodes"][k - 1])
                self.walks.append(Road(i, spelling(tags.get("name", "")) or None, nodes, tags, 0, False))
            if kind != "way" or not (open_road(tags) and who_may_pass(tags) != "none" or self.private(tags)):
                continue
            nodes = tuple(n for k, n in enumerate(e["nodes"]) if not k or n != e["nodes"][k - 1])
            self.roads.append(Road(i, spelling(tags.get("name", "")) or None, nodes, tags, oneway(tags), is_lane(tags)))
        used = {n for r in self.roads for n in r.nodes}
        self.barriers = {n: self.tags["node", n] for n in used if "barrier" in self.tags.get(("node", n), ())}
        self.restrictions = [(i, e.get("members", ()), self.tags[kind, i]) for (kind, i), e in larger
                             if kind == "relation" and self.tags[kind, i].get("type", "").startswith("restriction")]
        street_of = {(m["type"], m["ref"]): tags["name"] for (kind, i), tags in self.tags.items()
                     if kind == "relation" and tags.get("type") in ("associatedStreet", "street") and "name" in tags
                     for m in self.items[kind, i].get("members", ()) if m.get("role") in ("house", "address")}
        self.houses, self.places, self.towns = [], [], set()
        self.named: Set[str] = set()                          # everything that has a name
        for key, tags in self.tags.items():
            if not tags:
                continue
            if tags.get("name"):
                self.named.add(map_spelling(tags["name"]))
            if tags.get("addr:city"):
                self.towns.add(spelling(tags["addr:city"].strip()))
            place, street = tags.get("place"), tags.get("addr:street") or street_of.get(key) or tags.get("addr:place")
            numbers = tuple(sorted(house_numbers(tags.get("addr:housenumber", ""))))
            at = self.middle(key) if (place and tags.get("name")) or (numbers and street) else None
            if at and place and tags.get("name"):
                self.places.append((tags["name"], place, at))
            if at and numbers and street:
                self.houses.append(House(letters(street), numbers, at, f"{tags['addr:housenumber']} {street}"))
        self.between = self._interpolated(street_of)

    def far_roads(self) -> Set[int]:
        """Roads outside the box around all others that are members of a point of interest or of something historic: a relation comes with all its
        ways, also those far from the area asked for."""
        brought = {m["ref"] for (kind, i), e in self.items.items() if kind == "relation" for tags in [self.tags[kind, i]]
                   if not tags.get("type", "").startswith(("restriction", "street", "associatedStreet"))
                   and ("historic" in tags or point_categories(tags) or any(tags.get(k) in values for k, values in WOODS.items()))
                   for m in e.get("members", ()) if m["type"] == "way"}
        lines = {r.id: [self.at[n] for n in r.nodes] for r in self.roads}
        others = [p for i, line in lines.items() if i not in brought for p in line]
        if not others:
            return set()
        (x0, y0), (x1, y1) = (tuple(map(f, zip(*others))) for f in (min, max))
        return {i for i in brought & set(lines) if not any(x0 <= x <= x1 and y0 <= y <= y1 for x, y in lines[i])}

    @staticmethod
    def private(tags: dict) -> bool:
        """A destination, no way through. Such a service road without a name is on the map only where it alone joins a street to it."""
        return who_may_pass(tags) in ("destination", "some") and tags.get("highway") in CLASSES and tags.get("area") != "yes" and \
            (tags["highway"] != "service" or tags.get("service") not in NO_SERVICE)

    def middle(self, key: Tuple[str, int]) -> Optional[Tuple[int, int]]:
        """A node; the label of a relation; the middle of the box around anything else."""
        if key[0] == "node":
            return self.at.get(key[1])
        e = self.items.get(key)
        if e is None:
            return None
        members = e.get("members", ())
        label = next((m["ref"] for m in members if m["type"] == "node" and m.get("role") in ("label", "admin_centre")), None)
        if label in self.at:
            return self.at[label]
        if "center" in e:
            return to_carin(e["center"]["lon"], e["center"]["lat"])
        ways = [e] if key[0] == "way" else [self.items.get(("way", m["ref"]), m) for m in members
                                            if m["type"] == "way" and m.get("role") != "inner"]
        points = [self.at[n] for w in ways for n in w.get("nodes", ()) if n in self.at]
        points += [to_carin(p["lon"], p["lat"]) for w in ways if not w.get("nodes") for p in w.get("geometry", ()) if p]
        return tuple((min(v) + max(v)) // 2 for v in zip(*points)) if points else None

    def _interpolated(self, street_of: Dict[Tuple[str, int], str]) -> Dict[str, Set[int]]:
        """Street -> the numbers between the ends of the ways with addr:interpolation."""
        out: Dict[str, Set[int]] = defaultdict(set)
        for (kind, i), tags in self.tags.items():
            step = {"odd": 2, "even": 2, "all": 1}.get(tags.get("addr:interpolation"))
            if kind == "way" and step:
                first, last = (("node", self.items[kind, i]["nodes"][k]) for k in (0, -1))
                ends = [self.tags.get(key, {}) for key in (first, last)]
                numbers = [n for e in ends for n in house_numbers(e.get("addr:housenumber", ""))]
                street = ends[0].get("addr:street") or street_of.get(first) or ends[0].get("addr:place")
                if numbers and street:
                    out[letters(street)] |= set(range(min(numbers), max(numbers), step))
        return out


def map_spelling(name: str) -> str:
    """As on the scale layers: a name of more than MOST_ON_THE_MAP letters is cut at the last blank before."""
    text = " ".join(spelling(" ".join(name.split())).split())
    while len(text) > MOST_ON_THE_MAP:
        text = text[:text.rfind(" ")] if " " in text else text[:MOST_ON_THE_MAP]
    return text


def read_osm(path: Path) -> Osm:
    """An Overpass answer."""
    return Osm(iter(json.loads(path.read_text(encoding="utf-8"))["elements"]))    # an iterator: nothing else holds the elements then


def read_roads(path: Path) -> List[Way]:
    """The ways of an Overpass answer that a map of roads alone has: open to every car, no service roads without a name."""
    osm = read_osm(path)
    return [Way(r.name, tuple(osm.at[n] for n in r.nodes)) for r in osm.roads if open_road(r.tags) and not r.lane]


def read_graph(path: Path) -> List[Way]:
    """`{"nodes": [{id, lon, lat}], "segments": [{from, to, shape: [[lon, lat]], highway, name}]}`, filtered already."""
    graph = json.loads(path.read_text(encoding="utf-8"))
    at = {n["id"]: (n["lon"], n["lat"]) for n in graph["nodes"]}
    return [Way(spelling(s.get("name") or "") or None, tuple(to_carin(*p) for p in (at[s["from"]], *s["shape"], at[s["to"]])))
            for s in graph["segments"] if s["highway"] != "service" or s.get("name")]


# ------------------------------------------------------------------ against the input
class Step(NamedTuple):
    """A part of a segment that is driven: from its point i to its point j."""
    key: Key
    i: int
    j: int


def edges_of(tiles: Dict[int, StreetTile]) -> List[Set[int]]:
    """The places of the upright and of the level edges."""
    return [{v for t in tiles.values() for v in t.box[k::2]} for k in (0, 1)]


def grid_point(p: Point, edges: Sequence[Collection[int]]) -> Grid:
    """The nearest grid point, one step on where that is on a tile edge."""
    x, y = (round(v / STEP) * STEP for v in p)
    return x + STEP * (x in edges[0]), y + STEP * (y in edges[1])


class Traces:
    """Finds the segments that a line between two OSM nodes became."""

    def __init__(self, tiles: Dict[int, StreetTile]):
        self.tiles = tiles
        self.at: Dict[Tuple[Optional[str], Grid], List[Step]] = defaultdict(list)       # (street, point) -> the steps from there
        self.near: Dict[tuple, Set[Grid]] = defaultdict(set)
        self.edges = edges_of(tiles)
        self.crowd = crowd_at_edges(tiles)
        for tile_id, t in tiles.items():
            for n, s in enumerate(t.segments):
                for i, p in enumerate(s.points):
                    self.near[(s.name, *self._cell(p))].add(p)
                    self.at[s.name, p] += [Step((tile_id, n), i, j) for j in (i - 1, i + 1) if 0 <= j < len(s.points)]

    @staticmethod
    def _cell(p: Point) -> Tuple[int, int]:
        return int(p[0] // (2 * STEP)), int(p[1] // (2 * STEP))

    def rounded(self, p: Point) -> Grid:
        return grid_point(p, self.edges)

    def vertices(self, name: Optional[str], p: Point) -> List[Grid]:
        """The points of a street where a node can have gone, the most likely one first."""
        (x, y), best = self._cell(p), self.rounded(p)
        near = {q for i in (-1, 0, 1) for j in (-1, 0, 1) for q in self.near.get((name, x + i, y + j), ())
                if max(abs(q[0] - p[0]), abs(q[1] - p[1])) <= MAX_STEPS * STEP}
        return sorted(near, key=lambda q: (q != best, hypot(q[0] - p[0], q[1] - p[1]), q))

    def line(self, name: Optional[str], a: Point, b: Point) -> Optional[List[Step]]:
        """The way from node to node on the disc; empty when both fell on one point, None when there is none. A road shorter than a grid step is no
        segment, so its name need not be there."""
        if self.rounded(a) == self.rounded(b):
            return []
        starts, goals = self.vertices(name, a), self.vertices(name, b)
        if starts and goals and starts[0] == goals[0]:
            return []
        for start in starts:
            for goal in goals:
                found = self._walk(name, start, goal) if start != goal else None
                if found:
                    return found
        return None

    def _walk(self, name: Optional[str], start: Grid, goal: Grid) -> Optional[List[Step]]:
        dx, dy = goal[0] - start[0], goal[1] - start[1]
        n = hypot(dx, dy)
        todo: List[Tuple[Grid, float, Tuple[Step, ...]]] = [(start, 0.0, ())]
        seen = {start}
        while todo:
            point, done, way = todo.pop()
            for step in self.at[name, point]:
                q = self.tiles[step.key[0]].segments[step.key[1]].points[step.j]
                if q == goal:
                    return [*way, step]
                along, moved = ((q[0] - start[0]) * dx + (q[1] - start[1]) * dy) / n, self.crowd.get(q, 0)
                if q not in seen and done - (1 + moved) * STEP < along < n + (1 + moved) * STEP and steps_to_line(q, start, goal) <= MAX_OFF + CORNER_STEP + moved:
                    seen.add(q)
                    todo.append((q, along, (*way, step)))
        return None


def crowd_at_edges(tiles: Dict[int, StreetTile]) -> Dict[Grid, int]:
    """Where roads are cut side by side at a tile edge: point of a cut -> by how many steps it can have been moved. Each road has a point of its own, the
    nearest free one, so between a cut and its road there are only other cuts. A cut without a neighbour is not in the answer."""
    cuts: Dict[Grid, Tuple[int, int]] = {}                                    # -> the step along its edge
    for t in tiles.values():
        for p in (t.at(n) for n in t.tile.nodes5 + t.tile.nodes6):
            if p[0] in t.box[::2] or p[1] in t.box[1::2]:
                cuts[p] = (0, STEP) if p[0] in t.box[::2] else (STEP, 0)
    out = {}
    for p, (dx, dy) in cuts.items():
        for side in (-1, 1):
            n = 0
            while (p[0] + (n + 1) * side * dx, p[1] + (n + 1) * side * dy) in cuts:
                n += 1
            if n > out.get(p, 0):
                out[p] = n
    return out


class FullLines:
    """Gives the segments of a disc with thinned roads the points of the input back.

    A segment lies on one way of the input, from one place of it to another. Its line is looked for on every way of its name that passes both
    its ends. It fits when its points are points of the way, in order, when no point of the way between is more than the tolerance away from
    it, and when the length of the way between is the one that is stored. Of several ways that fit, such as two carriageways that part and meet
    again, it is on one that no other segment is on, then on one with its direction. The segments that fit nowhere are faults, and stay as they are."""
    CELL = 16 * STEP

    def __init__(self, ways: Sequence[Tuple[Optional[str], Sequence[Point], Optional[int], bool]], disc: Disc, report: Report, tolerance: float,
                 jobs: int = 1):
        """`ways`: name, points, direction as in `Road` or None if not known, whether it is a roundabout."""
        self.jobs = jobs
        self.ways, self.disc, self.r, self.tolerance = ways, disc, report, tolerance
        edges, self.crowd = edges_of(disc.tiles), crowd_at_edges(disc.tiles)
        self.rounded = [[grid_point(p, edges) for p in points] for _, points, *_ in ways]
        self.at: Dict[tuple, Set[Tuple[int, int]]] = defaultdict(set)         # (name, square) -> way, number of a line of it
        for w, (name, points, *_) in enumerate(ways):
            for k, (a, b) in enumerate(zip(points, points[1:])):
                for p in along((a, b), self.CELL / 2):
                    self.at[(name, *self._cell(p))].add((w, k))

    @staticmethod
    def flat(points: Sequence[Point], at: Point) -> List[Point]:
        """In metres, as far as they are near to `at`."""
        shrink = cos(radians(at[1] / K))
        return [(p[0] / K * 111_320.0 * shrink, p[1] / K * 111_320.0) for p in points]

    def _cell(self, p: Point) -> Tuple[int, int]:
        return int(p[0] // self.CELL), int(p[1] // self.CELL)

    def places(self, name: Optional[str], p: Grid, wide: bool) -> Dict[int, Dict[float, float]]:
        """Way -> where on it an end of a segment can be, the number of a point or between two, and how far that is from the end. At a cut
        beside a point of the way the nearest place decides, the same one for the segments on both sides. But rounding can move that point
        over the cut; `wide` gives the places just before and just behind each point there."""
        x, y = self._cell(p)
        reach = MAX_OFF + CORNER_STEP + self.crowd.get(p, 0)
        found: Dict[int, Dict[float, float]] = defaultdict(dict)
        for w, k in {item for i in (-1, 0, 1) for j in (-1, 0, 1) for item in self.at.get((name, x + i, y + j), ())}:
            a, b = self.ways[w][1][k:k + 2]
            nodes = [i for i in (k, k + 1) if self.rounded[w][i] == p]
            away = steps_to_line(p, a, b)
            if wide:
                found[w].update({i + side: hypot(p[0] - q[0], p[1] - q[1]) for i, q in ((k, a), (k + 1, b)) for side in (-0.001, 0.001)
                                 if hypot(p[0] - q[0], p[1] - q[1]) <= (reach + 1) * STEP})
            if nodes:
                found[w].update({float(i): 0.0 for i in nodes})
            elif away <= reach:
                dx, dy = b[0] - a[0], b[1] - a[1]
                t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy or 1)
                found[w][k + min(1.0, max(0.0, t))] = away
        return found

    def between(self, w: int, start: float, end: float, s: Segment, box: Box) -> Tuple[Grid, ...]:
        """The points of a way from place to place, with the ends of the segment. Where the edge of the tile cuts the way just beside one of its points,
        that point belongs to the segment in the tile to which rounding took it."""
        (low, first), (high, last) = sorted(((start, s.points[0]), (end, s.points[-1])))
        points, rounded = self.ways[w][1], self.rounded[w]
        within = lambda p: box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]
        cut = lambda p: p[0] in box[::2] or p[1] in box[1::2]
        came = lambda i: box[0] < rounded[i][0] < box[2] and box[1] < rounded[i][1] < box[3] and not (
            box[0] < points[i][0] < box[2] and box[1] < points[i][1] < box[3])
        inner = [i for i in range(max(0, int(low)), min(len(points), int(high) + 2)) if (low < i < high and within(rounded[i]))
                 or (low - 1 < i <= low and cut(first) and came(i)) or (high <= i < high + 1 and cut(last) and came(i))]
        out = [s.points[0]]
        for i in inner if start < end else inner[::-1]:
            if rounded[i] != out[-1]:
                out.append(rounded[i])
        while len(out) > 1 and out[-1] == s.points[-1]:
            out.pop()
        return (*out, s.points[-1])

    def judge(self, w: int, start: float, end: float, s: Segment, box: Box) -> Tuple[tuple, Tuple[Grid, ...], float, float]:
        """(how badly the segment fits, the points of the way, how far the farthest one is from the line, their length)."""
        points = self.between(w, start, end, s, box)
        i = 0
        for p in points:
            i += i < len(s.points) and max(abs(p[0] - s.points[i][0]), abs(p[1] - s.points[i][1])) <= (MAX_STEPS * STEP if 0 < i < len(s.points) - 1 else 0)
        line = self.flat(s.points, s.points[0])
        away = max((beside_line(p, line)[0] for p in self.flat(points[1:-1], s.points[0])), default=0.0)
        tolerance, length = min(self.tolerance, RING_TOLERANCE) if self.ways[w][3] else self.tolerance, metres(points)
        wrong = i < len(s.points), away > tolerance + AS_WELL, abs(length - s.metres) > 2 + 0.01 * s.metres
        return (*wrong, round(away, 1) if wrong[1] else 0, round(abs(length - s.metres), 1)), points, away, length

    def _tries(self, tile_ids: Sequence[int]) -> List[Tuple[Key, List[tuple], Optional[tuple]]]:
        """The segments of some tiles, each with the places where it fits, or with the one where it does least badly."""
        out = []
        for tile_id in tile_ids:
            for i, s in enumerate(self.disc.tiles[tile_id].segments):
                for wide in (False, True):
                    starts, ends = self.places(s.name, s.points[0], wide), self.places(s.name, s.points[-1], wide)
                    tries = [(*self.judge(w, a, b, s, self.disc.tiles[tile_id].box), w, a, b, off_a + off_b) for w in sorted(set(starts) & set(ends))
                             for a, off_a in starts[w].items() for b, off_b in ends[w].items() if a != b]
                    best = {}
                    for how, points, away, length, w, a, b, _ in sorted(tries, key=lambda x: (x[0][:3], round(x[-1], 3), x[0], len(x[1]))):
                        best.setdefault(w, (how, w, min(a, b), max(a, b), a > b, points, away, length))
                    good = [x for x in best.values() if not any(x[0][:3])]
                    if good:
                        break
                out.append(((tile_id, i), good, None if good else min(best.values(), default=None)))
        return out

    def run(self) -> None:
        fitting: Dict[Key, List[tuple]] = {}                                  # -> (how badly, way, start, end, points, away)
        pieces = in_pieces(list(self.disc.tiles), self.jobs)
        for key, good, best in (x for found in all_of([lambda ids=ids: self._tries(ids) for ids in pieces], self.jobs) for x in found):
            if good:
                fitting[key] = good
            else:
                self._misfit(key, best)
        taken: Dict[int, List[Tuple[float, float]]] = defaultdict(list)       # way -> the parts of it that have a segment
        farthest = left_out = 0.0
        for key, good in sorted(fitting.items(), key=lambda item: len(item[1])):
            s = self.disc.segment(key)

            def rank(x: tuple) -> tuple:
                how, w, a, b, back, *_ = x
                oneway = self.ways[w][2]
                other_way = oneway is not None and s.direction != {0: 0, 1: 1, -1: 2}[-oneway if back else oneway]
                return any(min(b, d) - max(a, c) > 1e-6 for c, d in taken[w]), other_way, how
            _, w, a, b, back, points, away, _ = min(good, key=rank)
            taken[w].append((a, b))
            farthest, left_out = max(farthest, away), left_out + len(points) - len(s.points)
            self._directions(key, points, [self.rounded[w][max(0, int(place) - 1):int(place) + 3] for place in ((b, a) if back else (a, b))])
            self.disc.tiles[key[0]].segments[key[1]] = s._replace(points=points)
        self.disc.on_streets([x for x in self.disc.over if all(k in fitting for k in x[3])], 0)
        self.r.fact(f"shapes of the roads: {left_out:.0f} points of the input are left out, the farthest is {farthest:.2f} m from its line")

    def _misfit(self, key: Key, best: Optional[tuple]) -> None:
        s, called = self.disc.segment(key), self.disc._called(key)
        if best is None:
            return self.r.fault("road shapes", f"{called}: no road of the input with its name leads from {place_of(s.points[0])} to {place_of(s.points[-1])}")
        (stray, far, _, *_), *_, points, away, length = best
        if stray or far:
            self.r.fault("road shapes", f"{called} at {place_of(s.points[0])}: " + ("one of its points is no point of the road" if stray else
                                        f"a point of the road is {away:.1f} m from its line"))
        else:
            self.r.fault("segment length", f"{called} says {s.metres} m, the road of the input has {length:.0f} m")

    def _directions(self, key: Key, points: Sequence[Grid], there: Sequence[Sequence[Grid]]) -> None:
        """The direction bytes are those of the full road. Where another point of the road, one of `there`, is very near to an end, rounding
        decides which of the two comes first."""
        raw = self.disc.tiles[key[0]].tile.segs[key[1]].raw
        for at, a, b, near in ((0x0E, points[0], points[1], there[0]), (0x0F, points[-1], points[-2], there[1])):
            wanted = degrees(atan2((b[0] - a[0]) * cos(radians(a[1] / K)), b[1] - a[1])) / 360 * 256
            if all(p == a or hypot(p[0] - a[0], p[1] - a[1]) > 5 * STEP for p in near) and abs((raw[at] - wanted + 128) % 256 - 128) > TURNED + 0.5:
                self.r.fault("bearings", f"{self.disc._called(key)} leaves {place_of(a)} with the bearing byte {raw[at]}, its road with {wanted % 256:.0f}")


class Arm(NamedTuple):
    """A road that ends at a node or runs through it, seen from there."""
    road: Road
    node: int
    leaves: bool                              # it can be driven away from the node
    arrives: bool
    heading: float                            # degrees, of the direction away from the node
    leg: int                                  # number of the first line of the way on this side
    key: Optional[Key]                        # its segment on the disc; None outside the tiles and where the node is inside a segment
    end: int                                  # the end of the segment at the node


INSIDE = -1                                   # Arm.end of a node that is a vertex inside a segment
Entry = Tuple[Key, int, Key]                  # owner, its end, target
RESTRICTION = re.compile("(no|only)_((left|right|u)_turn|straight_on)|no_entry|no_exit")
TURNS = {"left_turn": 90, "right_turn": -90, "straight_on": 0, "u_turn": 180}


class Extract:
    """The rules of an OpenStreetMap extract against the disc. `Disc.run` has to come first.

      one-way, road numbers, class    segment by segment. The class is that of the tag; `_classes` and `_slip_roads` say how it is
                                      with tertiary and slip roads. Class 6 are private streets, and what is reached only over them or through
                                      gates, unless it has a main road in it. Class 5 with the 20 mph speed value are exactly the
                                      other local streets with a limit of at most 20 mph, or living streets without one. A tertiary road
                                      of class 3 with such a limit has the speed value too, and no other road
      pedestrian streets              each that hangs on a street of the map is on the disc, class 6 and closed both ways, and shares a node with
                                      each street that it meets; no other segment is of this kind. The streets for cars are joined exactly as
                                      in the input, see `_car_net`
      junctions                       the roads that end at one node of the disc hang together there in the input, see `_false_junctions`
      service roads without a name    only where they join streets that nothing else joins; and none is missing within LANE_REACH
      turn restrictions               each gives its bans, or is reported with a reason; no ban without a restriction
      barriers                        closed ones are closed; a gate is closed exactly where the road goes on at both sides
      house numbers                   each is in the range of the nearest segment of its street; no range ends at another number, and
                                      the numbers rise the same way
      areas                           what is large enough is drawn, and what is drawn is there; see `_ground`
      names                           towns, districts and centres; names of places and areas and road numbers on the map
      roads far away                  outside the box around all others, and in the input only as a part of a point of interest or of something
                                      historic: they may be missing
      points of interest              each is an object of the input with a tag of its category and with its name, not too far away; a ring
                                      is a place. No category has lost many objects of the input, or is missing (speed cameras may be), nor many of
                                      the brands in its tags, and none has another brand than its object
    """
    LANE_REACH = 1000.0                       # metres

    def __init__(self, osm: Osm, disc: Disc, report: Report, partial: bool = False, tertiary: str = "all", pond: float = 300,
                 area_tolerance: float = 10, pedestrian: bool = True, meadows: bool = True, jobs: int = 1):
        self.jobs = jobs
        self.pond, self.area_tolerance, self.pedestrian, self.meadows = pond, area_tolerance, pedestrian, meadows
        self.osm, self.disc, self.r, self.partial, self.rule = osm, disc, report, partial, tertiary
        self.traces = Traces(disc.tiles)
        self.lines: Dict[Tuple[int, int], Optional[List[Step]]] = {}      # (way, number of the line) -> its way on the disc
        self.touch: Dict[int, List[Tuple[Road, int]]] = defaultdict(list)   # node -> places in the roads of the map
        self.drives: Optional[Groups] = None                              # the nodes that drives join, and the groups of them at each street; see `_drive_to`
        self.doors: Dict[str, Set[Hashable]] = {}

    def run(self) -> None:
        self._find_roads()
        ways = [Way(r.name, tuple(self.osm.at[n] for n in r.nodes)) for r in (*self.whole, *self.found_walks)]
        ways += [Way(None, leg) for r in self.lanes for k, leg in enumerate(self._legs(r)) if (r.id, k) in self.used]
        for road, k in self.streets:
            self.touch[road.nodes[k]].append((road, k))
            self.touch[road.nodes[k + 1]].append((road, k + 1))
        self.kind = {n: barrier_of(tags) for n, tags in self.osm.barriers.items()}
        report, about_classes = self.r, Report()
        self.r = about_classes
        self.classes = self._classes([*self.whole, *self.lanes])
        self.behind = self._destinations()

        def told(rule: Callable[[], None]) -> Report:
            self.r = Report()
            rule()
            return self.r

        # from here on no rule changes what another one reads
        rules = [lambda: Roads(ways, self.disc.tiles, self.r, self.partial).run(), lambda: self._lanes(self.lanes), lambda: self.r.add(about_classes), self._attributes,
                 self._on_foot, self._car_net, self._false_junctions, self._slip_roads, self._barriers, self._restrictions, self._houses, self._places, self._ground, self._sights]
        slowest = [rules.index(rule) for rule in (self._ground, rules[0], self._houses, self._sights)]
        for part in all_of([lambda rule=rule: told(rule) for rule in rules], self.jobs, slowest):
            report.add(part)
        self.r = report

    def run_junctions(self) -> None:
        """Only whether roads meet on the disc that do not in the input."""
        self._find_roads()
        self._false_junctions()

    def _find_roads(self) -> None:
        """Every line of the input on the disc."""
        def lines(roads: Sequence[Road]) -> List[Optional[List[Step]]]:
            return [self.traces.line(road.name, a, b) if self._on_tiles(a) and self._on_tiles(b) else None for road in roads for a, b in self._legs(road)]

        found = (line for some in all_of([lambda roads=roads: lines(roads) for roads in in_pieces(self.osm.roads, self.jobs)], self.jobs) for line in some)
        self.lines.update(zip(((road.id, k) for road in self.osm.roads for k in range(len(road.nodes) - 1)), found))
        far = self.osm.far_roads()
        gone = {r.id for r in self.osm.roads if r.id in far and not any(self.lines[r.id, k] for k in range(len(r.nodes) - 1))}
        if gone:                                              # a map without points of interest has them
            self.r.fact(f"roads far from all others that only a point of interest or a historic route brought, not on the disc: {len(gone)}")
        self.lanes = [r for r in self.osm.roads if r.lane]
        self.whole = [r for r in self.osm.roads if not r.lane and r.id not in gone]           # the roads that are on the map with all their lines
        for road in self.whole:
            for k, (a, b) in enumerate(self._legs(road)):
                if self.lines[road.id, k] is None and self._on_tiles(a) and self._on_tiles(b):
                    self.r.fault("geometry", f"no segments lead along way {road.id} ({road.name or 'unnamed'}) from {place_of(a)} to {place_of(b)}")
        self.used = {(r.id, k) for r in self.lanes for k in range(len(r.nodes) - 1) if self.lines[r.id, k]}     # lines of lanes on the disc
        met = Counter(n for r in self.whole for n in {*r.nodes}) + Counter(n for way, k in self.used for n in self.osm.items["way", way]["nodes"][k:k + 2])
        for r in self.lanes:                                  # lines shorter than a grid step have no segment of their own: they are there when they go on from one that
            there = [(r.id, k) in self.used for k in range(len(r.nodes) - 1)]                          # is, to another one or to a street
            for short, run in groupby(range(len(there)), key=lambda k: self.lines[r.id, k] == []):
                run = list(run)
                before, after = run[0] > 0 and there[run[0] - 1], run[-1] + 1 < len(there) and there[run[-1] + 1]
                if short and (before or after) and (before or met[r.nodes[run[0]]]) and (after or met[r.nodes[run[-1] + 1]]):
                    self.used |= {(r.id, k) for k in run}
        self.found_walks = self._walks({n for r in self.whole for n in r.nodes} | {r.nodes[i] for r in self.lanes for k in range(len(r.nodes) - 1)
                                                                                   if (r.id, k) in self.used for i in (k, k + 1)})
        self.walks = [(r, k) for r in self.found_walks for k in range(len(r.nodes) - 1)]   # the lines of the pedestrian streets
        self.streets = [(r, k) for r in self.whole for k in range(len(r.nodes) - 1)]       # the lines of the map
        self.streets += [(r, k) for r in self.lanes for k in range(len(r.nodes) - 1) if (r.id, k) in self.used]
        self.lines_of: Dict[int, List[int]] = defaultdict(list)                            # way -> its places in `streets`
        for i, (road, _) in enumerate(self.streets):
            self.lines_of[road.id].append(i)

    def _legs(self, road: Road) -> List[Tuple[Grid, Grid]]:
        points = [self.osm.at[n] for n in road.nodes]
        return list(zip(points, points[1:]))

    def _on_tiles(self, p: Point) -> bool:
        return on_tiles(p, self.disc.index)

    # -------------------------------------------------------------- service roads
    def _walks(self, nodes: Collection[int]) -> List[Road]:
        """The pedestrian streets that hang on one of the nodes, over others or not. The rest is not on the disc."""
        if not self.pedestrian:
            return []
        net = Groups()
        for road in self.osm.walks:
            for a, b in zip(road.nodes, road.nodes[1:]):
                net.join(a, b)
        joined = {net.of(n) for road in self.osm.walks for n in road.nodes if n in nodes}
        found = [r for r in self.osm.walks if net.of(r.nodes[0]) in joined]
        for road in found:
            for k, (a, b) in enumerate(self._legs(road)):
                there = self._on_tiles(a) and self._on_tiles(b)
                self.lines[road.id, k] = self.traces.line(road.name, a, b) if there else None
                if there and self.lines[road.id, k] is None:
                    self.r.fault("pedestrian streets", f"way {road.id} ({road.name or 'unnamed'}) is not on the disc from {place_of(a)} to {place_of(b)}")
        self.r.fact(f"pedestrian streets: {len(found)} ways, {len(self.osm.walks) - len(found)} more hang on no street of the map")
        return found

    def _on_foot(self) -> None:
        bad = lambda text: self.r.fault("pedestrian streets", text)
        raw = lambda key: self.disc.tiles[key[0]].tile.segs[key[1]].raw
        found = {}
        for road, k in self.walks:
            for step in self.lines[road.id, k] or ():
                found.setdefault(step.key, road)
        for key, road in sorted(found.items()):
            s, wanted = self.disc.segment(key), (FOOT_NAMED if road.name else FOOT_UNNAMED, SHUT, FOOT_SPEED, FOOT_FORM)
            have = raw(key)[0x10], s.direction, s.speed, s.form
            if have != wanted:
                bad(f"way {road.id}: {self.disc._called(key)} has class byte, direction, speed and form {have}, not {wanted}")
        for tile_id, t in self.disc.tiles.items():
            for i, s in enumerate(t.segments):
                if s.direction == SHUT and (tile_id, i) not in found and self._on_tiles(s.points[0]) and self._on_tiles(s.points[-1]):
                    bad(f"{self.disc._called((tile_id, i))} at {place_of(s.points[0])} is no pedestrian street of the input")
        for n in sorted({r.nodes[i] for r, k in self.walks for i in (k, k + 1) if r.nodes[i] in self.touch and self._on_tiles(self.osm.at[r.nodes[i]])}):
            names = {r.name for r, _ in self.touch[n]}
            here = [[key for key, _ in self.disc.ends.get(p, ())] for name in names for p in self.traces.vertices(name, self.osm.at[n])]
            if not any({self.disc.segment(key).direction == SHUT for key in keys} == {True, False} for keys in here):
                bad(f"node {n} at {place_of(self.osm.at[n])}: the pedestrian street and the street for cars there do not meet on the disc")

    def _car_net(self) -> None:
        """The streets for cars that hang together in the input do so on the disc, and no others do. Pedestrian streets are left aside on both
        sides: they add no way for a car, and cut none off. One-way directions and barriers have checks of their own."""
        disc, ours = Groups(), self._groups(self.streets, ())
        for t in self.disc.tiles.values():
            for s in t.segments:
                if s.direction != SHUT:
                    disc.join(s.points[0], s.points[-1])
        there, back, example = defaultdict(set), defaultdict(set), {}
        for road, k in self.streets:
            for step in self.lines[road.id, k] or ():
                pair = ours.of((road.nodes[k], None)), disc.of(self.disc.segment(step.key).points[0])
                there[pair[0]].add(pair[1])
                back[pair[1]].add(pair[0])
                example.setdefault(pair, f"{road.name or 'an unnamed road'} at {place_of(self.osm.at[road.nodes[k]])}")
        for (mine, theirs), what in example.items() if not self.partial else ():
            if len(there[mine]) > 1 and theirs != disc.of(min(there[mine])):
                self.r.fault("car network", f"{what} is cut off from streets that it is joined to in the input")
            if len(back[theirs]) > 1 and mine != min(back[theirs], key=str):
                self.r.fault("car network", f"{what} is joined to streets that it does not meet in the input")
        self.r.fact(f"streets for cars: {len(there)} separate parts in the input, {len(back)} on the disc")

    def _false_junctions(self) -> None:
        """Roads that share a node of the disc share one in the input, or roads too short for the grid join their nodes. A bridge and the road
        below, or two carriageways side by side, must not meet because their nodes were rounded to one point.

        Where two roads run within a step of each other the line of one can be found on the segments of the other (`Traces`), and then seems to end
        at its nodes. So a place is a fault only when more segments end there than one of the junctions of the input has roads."""
        at: Dict[Grid, Dict[object, str]] = defaultdict(dict)                    # node of the disc -> nodes of the input there, or the line that is cut there
        joined, arms = Groups(), Counter()                                       # of the nodes of the input
        for road, k in (*self.streets, *self.walks):
            steps, a, b = self.lines[road.id, k], road.nodes[k], road.nodes[k + 1]
            if steps != []:
                arms.update((a, b))
            if steps is None:
                continue
            if not steps:
                joined.join(a, b)
                continue
            for n, step in enumerate(steps):
                points = self.disc.segment(step.key).points
                for i in (step.i, step.j):
                    if i in (0, len(points) - 1):
                        node = a if n == 0 and i == step.i else b if n == len(steps) - 1 and i == step.j else (road.id, k)
                        at[points[i]].setdefault(node, f"way {road.id} ({road.name or 'unnamed'})")
        roads: Counter = Counter()
        for node, n in arms.items():
            roads[joined.of(node)] += n
        ends = Counter(p for t in self.disc.tiles.values() for s in t.segments for p in (s.points[0], s.points[-1]))
        for p, nodes in sorted(at.items()):
            there = {joined.of(n) for n in nodes}
            if len(there) > 1 and ends[p] > max(roads[n] or 2 for n in there):        # 2: a road that is cut between two nodes
                self.r.fault("false junctions", f"{' and '.join(sorted(set(nodes.values()))[:4])} meet at {place_of(p)}, but share no node in the input")

    def _groups(self, lines: Iterable[Tuple[Road, int]], shut: Collection[int]) -> Groups:
        """The nodes that the lines join; at a node of `shut` every line has an end of its own."""
        net = Groups()
        for road, k in lines:
            net.join(*self._line_ends(road, k, shut))
        return net

    @staticmethod
    def _line_ends(road: Road, k: int, shut: Collection[int]) -> List[Tuple[int, object]]:
        return [(n, (road.id, k) if n in shut else None) for n in (road.nodes[k], road.nodes[k + 1])]

    def _lanes(self, lanes: Sequence[Road]) -> None:
        bad = lambda text: self.r.fault("service roads", text)
        blocked = {n for n, kind in self.kind.items() if kind == "closed"}
        others = self._groups([(r, i) for r, i in self.streets if (r.id, i) not in self.used], blocked)
        ends = {(r.id, k): tuple(map(others.of, self._line_ends(r, k, blocked))) for r, k in self.streets if (r.id, k) in self.used}
        needed, start = only_ways(ends), {r.id: r.nodes for r in lanes}
        for way, k in sorted(self.used - needed):
            bad(f"way {way} is on the disc at {place_of(self.osm.at[start[way][k]])}, but joins no street that is not joined without it")
        net = self._groups(self.streets, blocked)
        homes = defaultdict(set)                              # group -> its ends of lines
        for road, k in self.streets:
            for end in self._line_ends(road, k, blocked):
                homes[net.of(end)].add(end)
        onward = defaultdict(list)
        for road in lanes:
            for k, leg in enumerate(self._legs(road)):
                a, b = self._line_ends(road, k, blocked)
                for p, q in ((a, b), (b, a)):
                    onward[p].append((metres(leg), q))
        main = max(homes, key=lambda g: len(homes[g]), default=None)
        for group in sorted(set(homes) - {main}, key=str):
            heap, seen = [(0.0, i, n) for i, n in enumerate(sorted(homes[group], key=str))], set()      # in order already
            count = len(heap)
            while heap:
                far, _, n = heapq.heappop(heap)
                if n in seen:
                    continue
                seen.add(n)
                if n in net.above and net.of(n) != group:
                    names = {r.name for r, k in self.streets if net.of(self._line_ends(r, k, blocked)[0]) == group}
                    if self._on_tiles(self.osm.at[n[0]]):
                        bad(f"{', '.join(sorted(map(str, names))[:3])} is cut off, but service roads of {far:.0f} m lead from there to "
                            f"node {n[0]}")
                    break
                for more, q in onward[n]:
                    if far + more <= self.LANE_REACH:
                        count += 1
                        heapq.heappush(heap, (far + more, count, q))
        self.r.fact(f"service roads that join streets: {len({way for way, _ in self.used})} ways")

    # -------------------------------------------------------------- one-way, road numbers, class
    def _classes(self, roads: Sequence[Road]) -> Dict[int, Set[int]]:
        """Way id -> the road classes it can have as long as it is no private street. By the rule "all" a tertiary way is a main road, by "numbered"
        only one with a road number in its own tags; else it is a local street."""
        out, km = {}, Counter()
        for r in roads:
            kind, local = r.tags["highway"], SLOW_STREET if slow(r.tags) else LOCAL_STREET
            if kind in TERTIARY:
                main_road = self.rule == "all" or r.tags.get("ref", "").strip() != ""
                out[r.id] = {MAIN_CLASS if main_road else local}
                km[main_road] += metres([self.osm.at[n] for n in r.nodes]) / 1000
            else:                                             # a trunk_link: see `_slip_roads`
                out[r.id] = {1, 2} if kind == "trunk_link" else {CLASS_OF.get(kind, local)}
        self.r.fact(f"tertiary roads of the input by the rule {self.rule!r}: {km[True]:.1f} km main roads, {km[False]:.1f} km local streets")
        return out

    def _slip_roads(self) -> None:
        """A motorway_link has the class of the motorway, a trunk_link class 1 from trunk road to trunk road and else 2. The form of way says whether it
        leads onto the main road, off it, or from one to another; one that is open both ways and has a main road at one end only leads off it. A link road
        that is a roundabout has the class of a link road, but the form of every roundabout.
        Each end is followed line by line, over links, up to the first node with another road."""
        def ends(road: Road, k: int, ahead: bool) -> Set[int]:
            """The nodes of a line at which it is left, or entered."""
            return {road.nodes[k + ((way > 0) == ahead)] for way in (1, -1) if road.oneway in (0, way)}

        starts, stops = defaultdict(list), defaultdict(list)
        for road, k in self.streets:
            for lines, ahead in ((stops, True), (starts, False)):
                for n in ends(road, k, ahead):
                    lines[n].append((road, k))

        def reached(road: Road, k: int, ahead: bool, end: int) -> List[Road]:
            """The roads behind one end of a line: where it leads to, or where it comes from."""
            seen, todo, out = {(road.id, k)}, [(road, k)], []
            while todo:
                here = todo.pop()
                for n in ends(*here, ahead) & ({end} if here == (road, k) else set(here[0].nodes)):
                    there = (starts if ahead else stops)[n]
                    others = [r for r, _ in there if not r.tags["highway"].endswith("_link")]
                    out += others
                    for r, i in () if others else there:
                        if (r.id, i) not in seen:
                            seen.add((r.id, i))
                            todo.append((r, i))
            return out

        told, count = set(), 0
        for road, k in self.streets:
            kind = road.tags["highway"]
            if kind not in SLIP_FORMS or not self.lines[road.id, k]:
                continue
            main_kinds = ("motorway",) if kind == "motorway_link" else ("motorway", "trunk")
            line = road.nodes[k:k + 2] if road.oneway >= 0 else road.nodes[k:k + 2][::-1]
            sides = [reached(road, k, False, end) + reached(road, k, True, end) for end in line]
            off, onto = (any(r.tags["highway"] in main_kinds and r.tags.get("junction") not in RINGS for r in side) for side in sides)
            form = RING_FORM if road.tags.get("junction") in RINGS else SLIP_FORMS[kind] + (3 if off and onto else 2 if off or not road.oneway else 1)
            wanted = 0 if kind == "motorway_link" else 1 if all(not side or any(r.tags["highway"] in main_kinds for r in side) for side in sides) else 2
            for step in self.lines[road.id, k]:
                s, count = self.disc.segment(step.key), count + 1
                if road.id not in told and (s.form != form or s.road_class not in (wanted, RESTRICTED)):
                    told.add(road.id)
                    self.r.fault("slip roads", f"way {road.id} ({road.name or 'unnamed'}): segment {step.key[1]} of tile {step.key[0]:#x} has class {s.road_class} "
                                               f"and form {s.form}, not {wanted} and {form}, but the way is a {kind}")
        self.r.fact(f"slip roads of motorways and trunk roads: {count} pieces")

    def _attributes(self) -> None:
        told: Set[Tuple[int, str]] = set()

        def bad(kind: str, road: Road, text: str) -> None:
            if (road.id, kind) not in told:                   # once for every way
                told.add((road.id, kind))
                self.r.fault(kind, f"way {road.id} ({road.name or 'unnamed'}): {text}")

        counts: Counter = Counter()
        slow_pieces = 0
        for road, k in self.streets:
            numbers, limit = road_numbers(road.tags.get("ref", "")), road.tags.get("maxspeed", "not known")
            wanted = self.classes[road.id]
            for step in self.lines[road.id, k] or ():
                s, where = self.disc.segment(step.key), f"segment {step.key[1]} of tile {step.key[0]:#x}"
                right = lambda step: self.disc.segment(step.key).direction == {0: 0, 1: 1, -1: 2}[road.oneway if step.j > step.i else -road.oneway]
                if not right(step) and not any(map(right, self._beside(road.name, step))):
                    bad("one-way", road, f"{where} has the direction {s.direction}, the way is {'one-way' if road.oneway else 'open both ways'}")
                if s.label.numbers != numbers:
                    bad("road numbers", road, f"{where} has {s.label.numbers or 'no number'}, the way {numbers or 'none'}")
                if (s.road_class == RESTRICTED) != ((road.id, k) in self.behind):
                    bad("private streets", road, f"{where} has class {s.road_class}, but the way is "
                                                 f"{'only a destination' if (road.id, k) in self.behind else 'open to through traffic'}")
                if s.road_class != RESTRICTED:
                    if s.road_class not in wanted:
                        only_slow = {s.road_class, *wanted} == {LOCAL_STREET, SLOW_STREET}
                        bad("slow streets" if only_slow else "road classes", road, f"{where} has class {s.road_class} and not {' or '.join(map(str, sorted(wanted)))}, "
                                                                                    f"but the way is a {road.tags['highway']} with the limit {limit}")
                    elif (s.speed == SLOW_SPEED) != (s.road_class == SLOW_STREET or s.road_class == MAIN_CLASS and road.tags["highway"] == "tertiary"
                                                     and slow(road.tags)):
                        bad("slow streets", road, f"{where} has the speed value {s.speed}, the limit is {limit}")
                    slow_pieces += s.road_class == SLOW_STREET
                counts[road.oneway != 0, s.road_class == RESTRICTED] += 1
        self.r.fact(f"attributes: {sum(counts.values())} pieces of road compared, {counts[True, False] + counts[True, True]} one-way, "
                    f"{counts[False, True] + counts[True, True]} only destinations, {slow_pieces} slow streets")

    def _beside(self, name: Optional[str], step: Step) -> List[Step]:
        """The same step on other segments of the street. Where a street parts, the first points of its two arms can fall on one point of the grid;
        then the line of either can be found on the other."""
        points = self.disc.segment(step.key).points
        return [other for other in self.traces.at.get((name, points[step.i]), ()) if other.key != step.key
                and self.disc.segment(other.key).points[other.j] == points[step.j]]

    def _destinations(self) -> Set[Tuple[int, int]]:
        """The lines of private streets, and of local streets that are reached only over them or through gates."""
        private = {(r.id, k) for r, k in self.streets if who_may_pass(r.tags) in ("destination", "some")}
        free = [(r, k) for r, k in self.streets if (r.id, k) not in private]
        shut = {n for n, kind in self.kind.items() if kind != "open"}
        blocked = {n for n in shut if self.kind[n] == "closed"}
        net, whole = self._groups(free, shut), self._groups(self.streets, blocked)
        group = {(r.id, k): net.of(self._line_ends(r, k, shut)[0]) for r, k in free}
        if not group:
            return private
        main = Counter(group.values()).most_common(1)[0][0]
        joined = {whole.of(self._line_ends(r, k, blocked)[0]) for r, k in free if group[r.id, k] == main}
        with_main_road = {group[r.id, k] for r, k in free if min(self.classes[r.id]) <= MAIN_CLASS}
        return private | {(r.id, k) for r, k in free if group[r.id, k] not in with_main_road | {main}
                          and whole.of(self._line_ends(r, k, blocked)[0]) in joined}

    # -------------------------------------------------------------- arms
    def _arms(self, node: int) -> List[Arm]:
        """The roads of the map at a node; a way that runs through it gives two."""
        out = []
        for road in {road.id: road for road, _ in self.touch[node]}.values():
            for i, n in enumerate(road.nodes):
                if n != node:
                    continue
                for step in (-1, 1):
                    if not 0 <= i + step < len(road.nodes):
                        continue
                    leg = i if step > 0 else i - 1
                    if road.lane and (road.id, leg) not in self.used:
                        continue
                    a, b = self.osm.at[node], self.osm.at[road.nodes[i + step]]
                    heading = degrees(atan2(b[1] - a[1], (b[0] - a[0]) * cos(radians(a[1] / K))))
                    key, end = self._segment_at(road, leg, step)
                    out.append(Arm(road, node, road.oneway in (0, step), road.oneway in (0, -step), heading, leg, key, end))
        return out

    def _segment_at(self, road: Road, leg: int, step: int) -> Tuple[Optional[Key], int]:
        """The segment that begins at a node of the way in one direction, and its end there."""
        while 0 <= leg < len(road.nodes) - 1:
            steps = self.lines[road.id, leg]
            if steps is None:
                break
            if steps:
                first = steps[0] if step > 0 else steps[-1]
                i = first.i if step > 0 else first.j
                last = len(self.disc.segment(first.key).points) - 1
                return (first.key, int(i == last)) if i in (0, last) else (None, INSIDE)
            leg += step                                       # a line shorter than a grid step
        return None, 0

    def _ends_at(self, key: Key, end: int, nodes: Iterable[int]) -> bool:
        """Does an end of a segment lie at one of the nodes? Asked only for a part of the input, where roads are cut."""
        x, y = self.disc.segment(key).points[-end]
        return self.partial and any(max(abs(p[0] - x), abs(p[1] - y)) <= MAX_STEPS * STEP for p in map(self.osm.at.get, nodes))

    # -------------------------------------------------------------- barriers
    def _barriers(self) -> None:
        bad = lambda n, text: self.r.fault("barriers", f"node {n} at {place_of(self.osm.at[n])} ({self.osm.barriers[n]['barrier']}) {text}")
        may_close: Set[Entry] = set()
        closed_gates, open_gates, counts = [], [], Counter()
        arms_at = {n: [a for a in self._arms(n) if a.key or a.end == INSIDE] for n in self.kind}
        past = {n: {(a.key, a.end, b.key) for a, b in permutations(arms, 2) if a.key and b.key} for n, arms in arms_at.items()}
        shut_there = set().union(*(past[n] for n, kind in self.kind.items() if kind != "open"))
        for n, kind in sorted(self.kind.items()):
            arms, pairs = arms_at[n], past[n]
            there = pairs & self.disc.closed
            if kind == "open" and there <= shut_there:        # the other barrier is so near that both are one point of the disc
                there = set()
            if kind != "open":
                may_close |= pairs
            if kind == "open" and not there:
                counts["open"] += bool(arms)
                continue
            if len(arms) < 2:
                counts["at the end of a road"] += bool(arms)
                continue
            if there and there != pairs:
                bad(n, f"is closed for {len(there)} of {len(pairs)} ways past it")
            if kind == "closed":
                counts["closed"] += 1
                if not there:
                    bad(n, "lets no car pass, but the road goes on there on the disc")
            elif kind == "gate" and there:
                counts["gates that are closed"] += 1
                closed_gates.append((n, arms))
            elif kind == "gate":
                counts["gates that are a way in"] += 1
                open_gates.append((n, arms))
            else:
                bad(n, "lets cars pass, but is closed on the disc")
        shut = {n for n, kind in self.kind.items() if kind != "open"}
        net = self._groups([(r, k) for r, k in self.streets if (r.id, k) not in self.behind], shut)
        ends = lambda arms: [(a.node, (a.road.id, a.leg)) for a in arms]
        through = lambda arms: not any((a.road.id, a.leg) in self.behind for a in arms)
        for n, arms in open_gates:
            if through(arms):
                first, *others = ends(arms)
                if all(net.of(first) == net.of(other) for other in others):
                    bad(n, "is on a road that goes on at both sides, but is open on the disc: it would be a way through")
                for other in others:
                    net.join(first, other)
        for n, arms in closed_gates:
            if not through(arms) or len({net.of(end) for end in ends(arms)}) > 1:
                bad(n, "is closed on the disc, but it is a way in")
        cut = {n for n, kind in self.kind.items() if kind != "open" and any(not a.key for a in self._arms(n))}
        for owner, end, target in sorted(self.disc.closed - may_close):
            if self._ends_at(owner, end, cut):
                continue
            self.r.fault("barriers", f"the passage from {self.disc._called(owner)} to {self.disc._called(target)} is closed without a barrier")
        self.r.fact("barriers: " + (", ".join(f"{n} {what}" for what, n in counts.items() if n) or "none on the roads of the map"))

    # -------------------------------------------------------------- turn restrictions
    def _restrictions(self) -> None:
        explained: Set[Entry] = set()
        cut: Set[int] = set()                                 # junctions with a road that is not wholly on the tiles
        left_out, placed = [], 0
        on_disc = self.disc.bans | self.disc.closed
        entries = Counter((owner, end) for owner, end, _ in on_disc)
        for i, members, tags in self.osm.restrictions:
            word, reason = self._word(tags)
            role = defaultdict(list)
            for m in members:
                role[m["role"], m["type"]].append(m["ref"])
            came, to, nodes, ways = role["from", "way"], role["to", "way"], role["via", "node"], role["via", "way"]
            bans: List[Tuple[Arm, Arm, Tuple[Step, ...]]] = []
            if word:
                if not came or not to or len(nodes) + bool(ways) != 1:
                    reason = "a member is missing"
                elif nodes:
                    bans, reason = self._over_node(came, nodes[0], to, word)
                else:
                    bans, reason = self._over_ways(came, set(ways), to, word)
            wanted = []
            for source, target, way in bans:
                if not source.key or not target.key:
                    reason = "a road is not on the tiles"
                    cut.add(source.node)
                    continue
                explained.add((source.key, source.end, target.key))
                between = {step.key: self.disc.segment(step.key) for step in way}
                if len(between) > MOST_BETWEEN or sum(s.metres for s in between.values()) > LONGEST_BETWEEN:
                    reason = "the two roads are too far apart"
                elif any(s.junction not in (0, BETWEEN) for s in between.values()):
                    reason = "it leads over a roundabout"
                elif way == bans[0][2]:                       # over the nearest way; others may be there as well
                    wanted.append((source, target))
            for source, target in wanted:
                if (source.key, source.end, target.key) not in on_disc and entries[source.key, source.end] < MOST_BANS:
                    self.r.fault("turn restrictions", f"relation {i} ({word}): there is no ban from {self.disc._called(source.key)}, end "
                                                      f"{source.end}, to {self.disc._called(target.key)}")
            placed += bool(wanted)
            if not wanted:
                left_out.append((i, reason))
        for owner, end, target in sorted(self.disc.bans - explained):
            if self._ends_at(owner, end, cut):                # the roads of its lines cannot be told apart there
                continue
            self.r.fault("turn restrictions", f"{self.disc._called(owner)}, end {end}: the ban on {self.disc._called(target)} is in no relation")
        self.r.fact(f"turn restrictions: {len(self.osm.restrictions)} relations, {placed} on the disc, {len(left_out)} left out")
        for reason in sorted({reason for _, reason in left_out}):
            self.r.fact(f"  left out, {reason}: {', '.join(str(i) for i, why in left_out if why == reason)}")

    @staticmethod
    def _word(tags: dict) -> Tuple[Optional[str], str]:
        """The restriction for a private car, or None and the reason."""
        word = next((tags[k] for k in ("restriction:motorcar", "restriction:motor_vehicle", "restriction") if k in tags), None)
        if word is None:
            return None, "not for cars, or only under a condition"
        if {"motorcar", "motor_vehicle"} & {w.strip() for w in tags.get("except", "").split(";")}:
            return None, "cars are excepted"
        if {"day_on", "day_off", "hour_on", "hour_off"} & set(tags):
            return None, "at certain hours"
        return (word, "") if RESTRICTION.fullmatch(word) else (None, f"unknown word {word!r}")

    def _forbidden(self, arms: Sequence[Arm], source: Arm, to: Sequence[int], word: str, inside: Collection[int] = ()) -> List[Arm]:
        """The arms at a node that nobody may take who came over `source`."""
        same = lambda a: (a.road.id, a.leg) == (source.road.id, source.leg)
        out = [a for a in arms if a.leaves and a.road.id not in inside]
        named = []
        for way in to:
            found = [a for a in out if a.road.id == way and (word == "no_u_turn" or not same(a))]
            angle = TURNS.get(word.split("_", 1)[1])
            if len(found) > 1 and angle is not None:          # the way runs through: the side in the direction of the word
                off = lambda a: abs((a.heading - source.heading - 180 - angle + 180) % 360 - 180)
                found = [min(found, key=off)]
            named += found
        if not word.startswith("only_") or not named:
            return named
        return [a for a in out if a not in named and not same(a)]

    def _over_node(self, came: Sequence[int], node: int, to: Sequence[int], word: str) -> Tuple[list, str]:
        arms, bans, reason = self._arms(node), [], "it starts on no road of the map that leads to the junction"
        for way in came:
            source = [a for a in arms if a.road.id == way and a.arrives]
            if len(source) > 1:
                reason = "the way it starts from runs through the junction"
            elif source:
                bans += [(source[0], target, ()) for target in self._forbidden(arms, source[0], to, word)]
                reason = "it leads to no road of the map that can be driven from the junction"
        return bans, reason

    def _over_ways(self, came: Sequence[int], via: Set[int], to: Sequence[int], word: str) -> Tuple[list, str]:
        """The bans over the roads of `via`, the shortest way first."""
        inside = [self.streets[i] for i in sorted(i for way in via for i in self.lines_of.get(way, ()))]
        onward = defaultdict(list)
        for road, k in inside:
            for a, b, ok in ((k, k + 1, road.oneway >= 0), (k + 1, k, road.oneway <= 0)):
                if ok:
                    steps = self.lines[road.id, k] or []
                    onward[road.nodes[a]].append((metres([self.osm.at[road.nodes[i]] for i in (a, b)]), road.nodes[b], (road.id, k), tuple(steps)))
        heap: list = []
        count = 0
        for node in {road.nodes[i] for road, k in inside for i in (k, k + 1)}:
            for a in self._arms(node):
                if a.road.id in came and a.arrives and a.road.id not in via:
                    heap.append((0.0, count, node, a, (), ()))
                    count += 1
        heapq.heapify(heap)
        bans, seen = [], set()
        while heap:
            far, _, node, source, legs, way = heapq.heappop(heap)
            if (node, source.road.id, source.leg) in seen:
                continue
            seen.add((node, source.road.id, source.leg))
            if legs:
                arms = self._arms(node)
                last = next((a for a in arms if (a.road.id, a.leg) == legs[-1]), source)
                bans += [(source, target, way) for target in self._forbidden(arms, last, to, word, via if word != "no_u_turn" else ())
                         if word == "no_u_turn" or (target.road.id, target.leg) != (source.road.id, source.leg)]
            for more, there, leg, steps in onward[node]:
                if leg not in legs and far + more <= 2 * LONGEST_BETWEEN:
                    count += 1
                    heapq.heappush(heap, (far + more, count, there, source, legs + (leg,), way + steps))
        return bans, "the chain of its ways cannot be driven on the map"

    # -------------------------------------------------------------- house numbers
    HOUSE_REACH, STRAY_REACH = 120.0, 150.0   # metres
    HARDLY = 0.01                             # share of a distance that hangs on the latitude at which it is measured
    SPREAD = 10.0                             # metres along the road between houses that say which way the numbers run

    def _houses(self) -> None:
        streets = defaultdict(list)
        lat = next(iter(self.disc.tiles.values())).box[1] / K
        flat = lambda p: (p[0] / K * 111_320.0 * cos(radians(lat)), p[1] / K * 111_320.0)
        for tile_id, t in self.disc.tiles.items():
            for i, (s, row) in enumerate(zip(t.segments, t.numbers)):
                if s.name and s.junction != ROUNDABOUT:
                    streets[letters(s.name)].append(((tile_id, i), [flat(p) for p in s.points], row))
        beyond = defaultdict(list)                            # street -> its lines that are not wholly on the tiles
        for road, k in [*self.streets, *self.walks] if self.partial else ():
            leg = self._legs(road)[k]
            if road.name and not all(map(self._on_tiles, leg)):
                beyond[letters(road.name)].append(leg)
        houses = defaultdict(list)
        for h in self.osm.houses:
            houses[h.street].append((h, flat(h.at)))
        counts: Counter = Counter()
        square, reach = 200.0, self.HOUSE_REACH + 2
        around = defaultdict(list)                            # (street, square) -> its segments whose boxes are within reach of a part of the square
        for street in houses:
            for segment in streets.get(street, ()):
                columns, rows = (range(int((min(v) - reach - 1) // square), int((max(v) + reach + 1) // square) + 1) for v in zip(*segment[1]))
                for i in columns:
                    for j in rows:
                        around[street, i, j].append(segment)
        next_to: Dict[str, Dict[Tuple[int, int], list]] = {}               # street -> square -> its houses, where they are asked for

        def neighbours(street: str, p: Point) -> List[Tuple[House, Point]]:
            """The houses of a street that can be within STRAY_REACH."""
            if street not in next_to:
                next_to[street] = defaultdict(list)
                for h, q in houses[street]:
                    next_to[street][int(q[0] // square), int(q[1] // square)].append((h, q))
            x, y = int(p[0] // square), int(p[1] // square)
            return [found for i in (-1, 0, 1) for j in (-1, 0, 1) for found in next_to[street].get((x + i, y + j), ())]

        near_numbers = defaultdict(set)                       # segment -> numbers within reach
        slopes = defaultdict(list)                            # (segment, side) -> [(position, number, no other segment as near)]
        for street, found in houses.items():
            for h, p in found:
                beside = sorted((*beside_line(p, points), key, row) for key, points, row in around.get((street, int(p[0] // square), int(p[1] // square)), ()))
                beside = [b for b in beside if b[0] <= reach]
                if not beside:
                    counts["whose street is not near" if street in streets else "whose street is not on the disc"] += 1
                    continue
                for *_, key, _ in beside:
                    near_numbers[key].update(h.numbers)
                nearest = [b for b in beside if b[0] <= beside[0][0] + 1.5]
                for n in h.numbers:
                    held = [(key, side, along) for _, along, left, sure, key, row in nearest
                            for side in ((int(not left),) if sure else (0, 1)) if holds(row, side, n)]
                    if held:
                        counts["found"] += 1
                        for key, side, along in held:         # at a corner or an end of a road only the numbers say on which side a house is
                            slopes[key, side].append((along, n, len(nearest) == 1))
                    elif self._stray(n, p, neighbours(street, p)):
                        counts["far from the numbers beside them"] += 1
                    elif self._belongs_beyond(h.at, beyond[street], beside[0][0]):
                        counts["at a part of the street that is not on the disc"] += 1
                    elif beside[0][0] > self.HOUSE_REACH - 2:
                        counts["whose street is not near"] += 1
                    else:
                        counts["missing"] += 1
                        _, _, left, _, key, row = beside[0]
                        self.r.fault("addresses", f"{h.text}, {'left' if left else 'right'} of {self.disc._called(key)}, is not in its "
                                                  f"numbers {row}")
        for key, side in sorted(slopes):
            row, found = self.disc.tiles[key[0]].numbers[key[1]], slopes[key, side]
            stored = row[side + 2] - row[side]
            street = letters(self.disc.segment(key).name)
            if self.osm.between.get(street, set()) & set(range(min(row[side::2][:2]), max(row[side::2][:2]) + 1)):
                continue                                      # where numbers between two houses were counted out, the houses alone do not say
            # a house at a corner can be counted for either road, so the numbers have to run the other way with and without those
            if stored and all(self._slope(houses) * stored < 0 for houses in (found, [h for h in found if h[2]])):
                self.r.fault("addresses", f"{self.disc._called(key)}: its numbers {row} run against those of the houses")
        for street, segments in streets.items():
            for key, _, row in segments:
                strange = {n for n in row[:4] if n != NO_NUMBER} - near_numbers[key] - self.osm.between.get(street, set())
                if strange:
                    self.r.fault("addresses", f"{self.disc._called(key)}: no house of the input has the number {min(strange)}")
        self.r.fact("addresses: " + ", ".join(f"{n} {what}" for what, n in counts.items()) if counts else "addresses: none in the input")

    def _belongs_beyond(self, p: Point, lines: Sequence[Tuple[Grid, Grid]], far: float) -> bool:
        """Is a point of the street that is not on the tiles nearer to the house than `far`, the distance to the street on the disc?"""
        k = cos(radians(p[1] / K))
        for a, b in lines:
            dx, dy = (b[0] - a[0]) * k, b[1] - a[1]
            n = dx * dx + dy * dy
            t = min(1.0, max(0.0, ((p[0] - a[0]) * k * dx + (p[1] - a[1]) * dy) / n)) if n else 0.0
            q = a[0] + t * (b[0] - a[0]), a[1] + t * dy
            if not self._on_tiles(q) and metres((p, q)) < far + 1.5:
                return True
        return False

    def _slope(self, houses: Sequence[Tuple[float, int, bool]]) -> float:
        """How clearly the numbers rise (1) or fall (-1) along a road; 0 where the houses do not say."""
        positions, numbers = [h[0] for h in houses] or [0], [h[1] for h in houses] or [0]
        if max(positions) - min(positions) < self.SPREAD or len(set(numbers)) == 1:
            return 0
        middles = sum(positions) / len(houses), sum(numbers) / len(houses)
        along, up = [p - middles[0] for p in positions], [n - middles[1] for n in numbers]
        slope = sum(a * b for a, b in zip(along, up)) / (hypot(*along) * hypot(*up))        # their correlation
        return slope if abs(slope) > 0.5 else 0

    def _stray(self, n: int, p: Point, houses: Sequence[Tuple[House, Point]]) -> bool:
        """A number far from those of the next houses of the street with the same parity is a slip of the mapper."""
        others = sorted((hypot(p[0] - q[0], p[1] - q[1]), m) for h, q in houses for m in h.numbers if (n - m) % 2 == 0 and (q, m) != (p, n))
        near = [m for far, m in others[:6] if far <= (1 - self.HARDLY) * self.STRAY_REACH]
        more = [m for far, m in others[:6] if far <= (1 + self.HARDLY) * self.STRAY_REACH]      # the same as `near`, but for a house at the very end
        return any(len(x) >= 3 and abs(n - median(x)) > 3 * median(abs(m - median(x)) for m in x) + 20 for x in (near, more))

    # -------------------------------------------------------------- names
    OFF_MAIN = 300.0                          # metres that a main road may lie farther from the middle of a town than the next street

    def _places(self) -> None:
        kinds = ("city", "town", "village", "suburb")
        known = {spelling(name) for name, kind, _ in self.osm.places if kind in kinds} | self.osm.towns
        if known:
            for place in sorted({x for t in self.disc.tiles.values() for s in t.segments for x in (s.place, s.label.district) if x} - known):
                self.r.fault("towns", f"{place!r} is no place and no post town of the input")
        by_town = defaultdict(list)
        for t in self.disc.tiles.values():
            for s in t.segments:
                for town in ((s.place, s.label.region), (s.label.district, s.place)):
                    by_town[town].append(s)
        middles_of, written = defaultdict(list), defaultdict(list)             # by the two spellings of the names
        for name, kind, at in self.osm.places:
            written[map_spelling(name)].append(at)
            if kind in kinds:
                middles_of[spelling(name)].append(at)
        for town, key in self.disc.centres.items():
            middles = middles_of.get(town[0], [])
            away = lambda s, p: min(metres((p, q)) for q in s.points)
            named = [s for s in by_town[town] if s.name and s.direction != SHUT]
            if len(middles) > 1 and by_town[town]:            # several places of one name: those at its own streets count
                near = [min(away(s, p) for s in by_town[town]) for p in middles]
                middles = [p for p, far in zip(middles, near) if far <= min(near) + self.OFF_MAIN + 5]
            if middles and named and all(away(self.disc.segment(key), p) > min(away(s, p) for s in named) + self.OFF_MAIN + 5 for p in middles):
                far = min(away(self.disc.segment(key), p) for p in middles)
                self.r.fault("towns", f"the centre of {town[0]!r} is {self.disc._called(key)}, {far:.0f} m from its place on the map, and "
                                      "nearer streets are there")
        numbers = {n for r in self.osm.roads for n in road_numbers(r.tags.get("ref", ""))}
        for label in dict.fromkeys(self.disc.labels):
            step = 1 << SCALES[self.disc.types[label.block]].shift
            if label.kind == "road":
                fine = label.text in numbers
            elif label.kind == "area":
                fine = label.text in self.osm.named
            else:
                fine = any(max(abs(a - b) for a, b in zip(at, label.at)) <= step for at in written.get(label.text, ()))
            if not fine:
                self.r.fault("map names", f"block {label.block:#x}: the input has no {label.kind} {label.text!r}"
                                          + (f" at {place_of(label.at)}" if label.kind == "place" else ""))


    # tags of areas by their category on the disc, the first category that fits counts; the second green line only with a name
    WATERS = {"natural": ("water",), "landuse": ("reservoir", "basin"), "waterway": ("riverbank", "dock")}
    WOODED = {"leisure": ("park", "common", "nature_reserve"), "natural": ("wood",), "landuse": ("forest", "village_green")}
    MEADOWS = {"landuse": ("meadow",), "natural": ("heath",)}
    OTHER_GREENS = {"boundary": ("national_park",)}
    NAMED_GREENS = {"landuse": ("grass",), "leisure": ("garden",)}
    GROUNDS = {"leisure": ("golf_course", "sports_centre", "stadium"), "landuse": ("recreation_ground", "playing_fields", "cemetery", "industrial",
               "commercial"), "amenity": ("grave_yard", "hospital", "university", "college"), "aeroway": ("aerodrome",)}
    FIRST_MAPS = 1000      # m2 of the smallest water to look for with a tolerance of 0: outlines are then thinned whatever their size is
    ALWAYS = 10_000                           # m2 from which on a wood or park is on the map
    CUTS = 15.0                               # metres: strips and bays narrower than this are cut off or filled, which moves a corner as well
    STRAY = 0.02                              # share of the corners of a category that may lie elsewhere
    MOVED, LARGE, APART = 0.03, 15_000, 24.0  # of the outlines of areas from LARGE m2 on, APART metres from any other, the share that may have moved too far
    FEW_POINTS = 20                           # so many of them say nothing: a corner at the edge of the map has them
    WIDE = 1.1                                # a water of so many times the smallest one of a far layer is surely there

    def _outlines(self) -> Dict[int, List[Tuple[Tuple[str, int], str, List[Tuple[Grid, Grid]], float]]]:
        """Category -> (object, wood, meadow, water or "", the sides of its outlines, m2) of the input. An area with a part that is not in the
        input is left out."""
        tagged = lambda tags, values: any(tags.get(k) in v for k, v in values.items())
        out: Dict[int, list] = defaultdict(list)
        per_unit = self._per_unit()
        for key, tags in self.osm.tags.items():
            if key[0] == "node" or tags.get("area") == "no" or tags.get("location") == "underground" or (
                    key[0] == "relation" and tags.get("type") != "multipolygon"):
                continue
            if tagged(tags, self.WATERS):
                code, kind = WATER, "" if tags.get("basin") in ("detention", "infiltration") else "water"
            elif tagged(tags, self.WOODED):
                code, kind = GREEN, "wood"
            elif tagged(tags, self.MEADOWS):
                code, kind = GREEN, "meadow"
            elif tagged(tags, self.OTHER_GREENS) or (tags.get("name") and tagged(tags, self.NAMED_GREENS)):
                code, kind = GREEN, ""
            elif tagged(tags, self.GROUNDS):
                code, kind = SITE, ""
            else:
                continue
            e = self.osm.items[key]
            members = [e] if key[0] == "way" else [self.osm.items.get(("way", m["ref"]), m) for m in e.get("members", ()) if m["type"] == "way"]
            lines = [[self.osm.at.get(n) for n in w["nodes"]] if w.get("nodes") else
                     [p and to_carin(p["lon"], p["lat"]) for p in w.get("geometry", ())] for w in members]
            ends = Counter(p for line in lines if line for p in (line[0], line[-1]))
            if not lines or any(not line or None in line for line in lines) or any(n % 2 for n in ends.values()):
                continue                                      # parts are missing, or it is no closed line
            sides = [side for line in lines for side in zip(line, line[1:])]
            measured = lambda sides: sum(b - a for stretches in rows_of(sides).values() for a, b in stretches) * ROW * per_unit
            size = measured(sides)
            if code == WATER and size < 2 * self.pond:        # the rows are too coarse for a small one: in rows a sixteenth as high
                size = measured([tuple((16 * (x - a[0]), 16 * (y - a[1])) for x, y in side) for a in sides[0][:1] for side in sides]) / 256
            out[code].append((key, kind, sides, size))
        return out

    def _per_unit(self) -> float:
        """Square metres of one square CARIN unit in the middle of the map."""
        y = median(t.box[1] for t in self.disc.tiles.values())
        return cos(radians(y / K)) * (111_320.0 / K) ** 2

    def _ground(self) -> None:
        """The areas of the layer CLOSE. A map of roads alone has none."""
        shapes = [s for s in self.disc.shapes if s.layer == CLOSE]
        if not shapes:
            return
        bad = lambda text: self.r.fault("areas of the input", text)
        north = 111_320.0 / K                                 # metres of a unit
        squeeze = self._per_unit() / north ** 2
        x0, y0, x1, y1 = (f(s.box[k] for s in shapes) for k, f in enumerate((min, min, max, max)))
        for block_id in self.disc.of_type(CLOSE):
            box = struct.unpack_from(">4i", self.disc.data[block_id], SCALE_BOX)
            x0, y0, x1, y1 = min(x0, box[0]), min(y0, box[1]), max(x1, box[2]), max(y1, box[3])
        square = {row: [(x0, x1)] for row in range(y0 // ROW, y1 // ROW + 1)}
        sides = lambda points: list(zip(points, points[1:] + points[:1]))
        have, found, slivers = self._outlines(), Counter(), 0
        pond = max(1.02 * self.pond, 0 if self.area_tolerance else self.FIRST_MAPS)
        for code, kind, least, what in ((GREEN, "wood", self.ALWAYS, "wood or park"), (GREEN, "meadow", self.ALWAYS, "meadow"), (WATER, "water", pond, "water")):
            if kind == "meadow" and not self.meadows:
                continue
            drawn = joined_rows(rows_of(sides(s.points)) for s in shapes if s.code == code)
            common = Counter(p for _, _, outline, _ in have[code] for p in {p for side in outline for p in side})
            for key, own, outline, size in have[code]:
                if own != kind or size < least:
                    continue
                rows = rows_of(outline)
                if share_in(rows, square) < 0.95:             # it runs over the edge of the map
                    continue
                share = share_in(rows, drawn)
                if share < 0.5 and 2 * size < self.area_tolerance / 2 * sum(map(metres, outline)) and any(common[p] > 1 for side in outline for p in side):
                    slivers += 1                              # as narrow as half the tolerance and a part of another one, whose outline moved over it
                    continue
                found[what] += 1
                if share < 0.5:
                    bad(f"the {what} {key[0]} {key[1]} ({self.osm.tags[key].get('name') or 'no name'}) at {place_of(outline[0][0])} has "
                        f"{size:.0f} m2, but {100 * share:.0f} % of it is drawn")
        for code, what in ((GREEN, "green areas"), (WATER, "waters"), (SITE, "grounds")):
            lines = Legs(side for _, _, outline, _ in have[code] for side in outline)
            reach = (self.area_tolerance + self.CUTS) / north
            edge = lambda p, box: any(abs(p[k % 2] - box[k]) < 2 * STEP for k in range(4))
            corners = [p for s in shapes if s.code == code for p in s.points if not edge(p, s.box)]
            off = [p for p in corners if not lines.near(p, reach, squeeze)]
            if len(off) > self.STRAY * len(corners):
                bad(f"{len(off)} of {len(corners)} corners of the {what} lie more than {reach * north:.0f} m from every outline of the input, "
                    f"the first at {place_of(off[0])}")
            self.r.fact(f"corners of the {what}: {len(corners)}, {len(off)} of them away from the outlines of the input")
            self._moved(bad, what, have[code], Legs(side for s in shapes if s.code == code for side in sides(s.points)), north, squeeze)
        if slivers:
            self.r.fact(f"narrow arms of larger areas of the input that are not drawn: {slivers}")
        self._far_waters(bad, have[WATER], square)
        self.r.fact("areas of the input that have to be on the map: " + ", ".join(f"{n} {what}" for what, n in found.items()))

    def _moved(self, bad, what: str, have: Sequence[tuple], drawn: Legs, north: float, squeeze: float) -> None:
        """Points along the large outlines of the input against what is drawn. Where no drawn outline is near at all, a strip was cut off or an area
        joined with another one, and the same can be where two outlines of the input run side by side. Elsewhere the drawn one is within the tolerance, not
        somewhat farther away."""
        flat = lambda p: (p[0] * squeeze * north, p[1] * north)
        points, cells = [], defaultdict(list)                 # (area, metres along its outlines, unit position)
        for n, (_, _, outline, size) in enumerate(have):
            done = 0.0
            for a, b in outline:
                (ax, ay), (bx, by) = flat(a), flat(b)
                long = hypot(bx - ax, by - ay)
                for t in (i * 8 / long for i in range(max(1, int(long // 8))) if long):
                    at = ax + (bx - ax) * t, ay + (by - ay) * t
                    cells[int(at[0] // self.APART), int(at[1] // self.APART)].append((n, done + long * t, at))
                    if size >= self.LARGE:
                        points.append((n, done + long * t, at, (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)))
                done += long

        def alone(n: int, along_it: float, at: Point, _: Point) -> bool:
            x, y = int(at[0] // self.APART), int(at[1] // self.APART)
            return not any((m != n or abs(far - along_it) > 4 * self.APART) and hypot(p[0] - at[0], p[1] - at[1]) < self.APART
                           for i in (-1, 0, 1) for j in (-1, 0, 1) for m, far, p in cells.get((x + i, y + j), ()))

        tolerance = self.area_tolerance or 10                 # with 0 the builder thins by steps of the grid, which is less than that
        near = [p for p in points if drawn.near(p[3], (2 * tolerance + 5) / north, squeeze) and alone(*p)]
        off = [p for p in near if not drawn.near(p[3], (tolerance + 2) / north, squeeze)]
        if len(off) > max(self.FEW_POINTS, self.MOVED * len(near)):
            bad(f"{len(off)} of {len(near)} points along the outlines of the {what} in the input lie {tolerance + 2:.0f} to {2 * tolerance + 5:.0f} m from what is "
                f"drawn, the first at {place_of(off[0][3])}: the outlines moved by more than the tolerance")
        self.r.fact(f"points along the outlines of the {what} of the input: {len(near)}, {len(off)} of them farther from the drawn outline than the tolerance")

    def _far_waters(self, bad, waters: Sequence[tuple], square: Rows) -> None:
        """The waters of the far layers. What shares a point is one water."""
        net = Groups()
        bodies = defaultdict(list)
        for _, kind, outline, _ in waters:
            for a, b in outline if kind else ():
                net.join(a, b)
        for key, kind, outline, size in waters:
            if kind:
                bodies[net.of(outline[0][0])].append((key, outline, size))
        for layer in (NEXT, FAR):
            drawn = joined_rows(rows_of(list(zip(s.points, s.points[1:] + s.points[:1]))) for s in self.disc.shapes if s.layer == layer and s.code == WATER)
            wide = [body for body in bodies.values() if sum(size for *_, size in body) >= self.WIDE * SMALLEST[layer][WATER]] if self.disc.of_type(layer) else []
            for body in wide:
                rows = joined_rows(rows_of(outline) for _, outline, _ in body)
                if share_in(rows, square) >= 0.95 and share_in(rows, drawn) < 0.5:
                    (kind, i), *more = [key for key, _, _ in body]
                    bad(f"the water {kind} {i}{f' and {len(more)} more that touch it' if more else ''} at {place_of(body[0][1][0][0])} has "
                        f"{sum(size for *_, size in body):.0f} m2, but is not drawn on layer {layer:#04x}")
            self.r.fact(f"waters of the input that are large enough for layer {layer:#04x}: {len(wide)}")

    SIGHT_REACH, RING_REACH = 750.0, 1500.0   # metres from an object to the street it is tied to; from a place to its centre
    DRIVE_REACH = 2500.0                      # the same when a drive of the input leads from the object to that street
    FEW, KEPT = 4, 0.75                       # of so many objects this share must be on the disc: some are mapped twice, or have no street

    def _sights(self) -> None:
        if not self.disc.points:
            return
        bad = lambda text: self.r.fault("points of the input", text)
        objects: Dict[int, List[Tuple[Tuple[str, int], List[str]]]] = defaultdict(list)       # category -> (object, its names)
        there: Counter = Counter()                            # category -> objects on the tiles
        for key, tags in self.osm.tags.items():
            if not tags:
                continue
            found = point_categories(tags)
            wood = GREENS not in found and tags.get("name") and any(tags.get(k) in values for k, values in WOODS.items())
            names = [point_letters(tags[k]) for k in ("name", "brand", "operator") if tags.get(k)]
            for category in found | ({GREENS} if wood else set()):
                objects[category].append((key, names))
            middle = self.osm.middle(key) if found else None
            if middle and self._on_tiles(middle):
                there.update(found)
        for name, _, at in self.osm.places:
            objects[CENTRE].append((None, [point_letters(name)], at))
        have = Counter(category for _, category in self.disc.points.values())
        at = {category: Near([self._points_of(key, *place) for key, _, *place in objects[category]], self.RING_REACH if category == CENTRE else self.SIGHT_REACH)
              for category in have}
        named = {category: sorted((name, n) for n, (_, names, *_) in enumerate(objects[category]) for name in names) for category in have}
        nameless = {category: {n for n, (_, names, *_) in enumerate(objects[category]) if not names} for category in have}
        branded, bare, far_in = Counter(), Counter(), []
        same = lambda n, text: n == text or len(text) > LONG_NAME and n.startswith(text)
        for number, (p, category) in sorted(self.disc.points.items()):
            title = point_letters(p.name)
            reach = self.RING_REACH if category == CENTRE else self.SIGHT_REACH
            names, called = named[category], set()            # those with the title in their name: together in the sorted names
            for i in range(bisect_left(names, (title,)), len(names)):
                if not same(names[i][0], title):
                    break
                called.add(names[i][1])
            fitting = (key for n in at[category].numbers(p.at) if n in called or n in nameless[category]
                       for key, _, *place in [objects[category][n]] if self._near(p.at, key, reach, *place))
            found = list(fitting if category in BRANDED else islice(fitting, 1))             # only the brands have to be those of all
            if not found and category != CENTRE:
                found = [key for key in (objects[category][n][0] for n in sorted(called)) if self._near(p.at, key, self.DRIVE_REACH) and self._drive_to(key, p.street)][:1]
                far_in += found
            if not found:
                bad(f"{p.name!r} of category {category} at {place_of(p.at)}: the input has no such object")
            brands = [self.osm.tags[key].get("brand", "") for key in found] if category in BRANDED else []
            if brands and all(map(point_letters, brands)):
                branded[category] += 1
                bare[category] += not p.brand
                if p.brand and not any(same(point_letters(b), point_letters(p.brand)) for text in brands for b in text.split(";")):
                    bad(f"{p.name!r} of category {category} at {place_of(p.at)} has the brand {p.brand!r}, the input {brands[0]!r}")
        for category, n in sorted(bare.items()):
            if branded[category] >= self.FEW and n > (1 - self.KEPT) * branded[category]:
                bad(f"{n} of {branded[category]} points of category {category} whose object has a brand are on the disc without one")
        for category in sorted(set(there) - set(have) - {CAMERAS}):
            if there[category] >= self.FEW and not self.partial:
                bad(f"category {category} is not on the disc, the input has {there[category]} objects of it")
        for category in sorted(set(have) - {CENTRE}):
            if there[category] >= self.FEW and have[category] < self.KEPT * there[category] and not self.partial:
                bad(f"category {category} has {have[category]} points, the input has {there[category]}")
        self.r.fact("points of interest by category, on the disc of those in the input: "
                    + ", ".join(f"{c}: {have[c]}" + (f" of {there[c]}" if c != CENTRE else "") for c in sorted(have)))
        if far_in:
            self.r.fact(f"points more than {self.SIGHT_REACH:.0f} m from their object, where its drive meets the street: {len(far_in)}")
        missing = {c: n for c, n in sorted(there.items()) if not have[c]}
        if missing:
            self.r.fact("objects of categories that the disc does not have: " + ", ".join(f"{c}: {n}" for c, n in missing.items()))

    def _drive_to(self, key: Tuple[str, int], street: str) -> bool:
        """Roads that are no streets of the map, or private ones, lead from the object to a street of that name."""
        if self.drives is None:
            self.drives, self.doors = Groups(), defaultdict(set)
            free = {road.id for road, k in self.streets if (road.id, k) not in self.behind}
            for (kind, i), tags in self.osm.tags.items():
                if kind == "way" and i not in free and tags.get("highway") in CLASSES and tags.get("area") != "yes":
                    nodes = [n for n in self.osm.items[kind, i].get("nodes", ()) if n in self.osm.at]
                    for a, b in zip(nodes, nodes[1:]):
                        self.drives.join(a, b)
            for road, k in self.streets:
                if road.id in free:
                    self.doors[road.name or ""].update(self.drives.of(n) for n in road.nodes[k:k + 2] if n in self.drives.above)
        xs, ys = zip(*self._points_of(key))
        return any(min(xs) <= x <= max(xs) and min(ys) <= y <= max(ys) and self.drives.of(n) in self.doors.get(street, ())
                   for n in list(self.drives.above) for x, y in [self.osm.at[n]])

    def _near(self, p: Grid, key: Optional[Tuple[str, int]], reach: float, at: Optional[Point] = None) -> bool:
        """A point of the object, or the place `at`, is within `reach` metres."""
        return any(metres((p, q)) <= reach for q in self._points_of(key, at))

    def _points_of(self, key: Optional[Tuple[str, int]], at: Optional[Point] = None) -> List[Point]:
        if at is None and key[0] == "node":
            at = self.osm.at[key[1]]
        if at is not None:
            return [at]
        e = self.osm.items[key]
        ways = [e] if key[0] == "way" else [self.osm.items.get(("way", m["ref"]), m) for m in e.get("members", ()) if m["type"] == "way"]
        points = [self.osm.at[n] for w in ways for n in w.get("nodes", ()) if n in self.osm.at]
        points += [to_carin(q["lon"], q["lat"]) for w in ways if not w.get("nodes") for q in w.get("geometry", ()) if q]
        return points


class Near:
    """Finds the things that can have a point within a reach of a place, by the boxes around them."""
    CELL, MOST_CELLS = 1 << 17, 400           # CARIN units; of one thing, those in more are always looked at

    def __init__(self, things: Iterable[Sequence[Point]], reach: float):
        """`things` are the points of each, `reach` is in metres."""
        self.at: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        self.large: List[int] = []
        north = 1.01 * reach / 111_320.0 * K + 1
        for n, points in enumerate(things):
            if not points:
                continue
            (x0, x1), (y0, y1) = ((min(v), max(v)) for v in zip(*points))
            east = north / max(0.01, cos(radians(min(90.0, (max(abs(y0), abs(y1)) + north) / K))))
            columns, rows = (range(int((a - far) // self.CELL), int((b + far) // self.CELL) + 1) for a, b, far in ((x0, x1, east), (y0, y1, north)))
            if len(columns) * len(rows) > self.MOST_CELLS:
                self.large.append(n)
                continue
            for i in columns:
                for j in rows:
                    self.at[i, j].append(n)

    def numbers(self, p: Point) -> List[int]:
        """The places of the things in `things`, in their order."""
        return sorted(self.at.get((int(p[0] // self.CELL), int(p[1] // self.CELL)), []) + self.large)


def on_tiles(p: Point, index: TileIndex) -> bool:
    """Well inside: nearer to the end of the map a point can round to beyond it."""
    reach = MAX_STEPS * STEP
    return all(index.at(p[0] + dx, p[1] + dy) for dx in (-reach, reach) for dy in (-reach, reach))


def place_of(p: Point) -> str:
    lon, lat = to_wgs84(*p)
    return f"{lat:.5f},{lon:.5f}"


def beside_line(p: Point, points: Sequence[Point]) -> Tuple[float, float, bool, bool]:
    """(distance, position along the line, left of it, sure of the side) of a point; the side is not sure where the nearest point is a
    corner or an end."""
    best, done = (float("inf"), 0.0, False, False), 0.0
    for a, b in zip(points, points[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = hypot(dx, dy)
        t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (n * n) if n else 0.0
        at = min(1.0, max(0.0, t))
        far = hypot(p[0] - a[0] - at * dx, p[1] - a[1] - at * dy)
        if far < best[0]:
            best = far, done + at * n, dx * (p[1] - a[1]) - dy * (p[0] - a[0]) > 0, 0 < t < 1
        done += n
    return best


def holds(row: Sequence[int], side: int, n: int) -> bool:
    """The number is in the range of the left (0) or right (1) side of a segment."""
    low, high = sorted((row[side], row[side + 2]))
    return low <= n <= high and low != NO_NUMBER and (row[4] == 1 or (n - low) % 2 == 0)


class Roads:
    """The roads of the input against the segments of the disc.

    Of a road only what lies inside the street tiles counts; the rest is a fault unless `partial`. Then:
      names      the two sets of names are equal
      length     all roads together agree within TOTAL_TOLERANCE, each name within NAME_TOLERANCE or NAME_METRES
      geometry   every input point inside has a vertex of a segment with its name within MAX_STEPS in x and y, and every vertex is
                 at most MAX_OFF away from a line of a road with its name, on a tile edge CORNER_STEP more, and as many
                 steps more as other cuts stand side by side there (`crowd_at_edges`). A way that lies on one grid point is no
                 segment; there the vertex can be one of any name
    """

    def __init__(self, ways: List[Way], tiles: Dict[int, StreetTile], report: Report, partial: bool = False):
        self.ways, self.tiles, self.r, self.partial = ways, tiles, report, partial
        self.index, self.crowd = TileIndex(tiles), crowd_at_edges(tiles)

    def run(self) -> None:
        legs = defaultdict(list)                              # (tile, name) -> lines that come near the tile
        want, outside = defaultdict(float), 0.0
        for way in self.ways:
            for a, b in zip(way.points, way.points[1:]):
                inside = 0.0
                margin = 4 * STEP
                for block_id in self.index.touched(min(a[0], b[0]) - margin, min(a[1], b[1]) - margin, max(a[0], b[0]) + margin, max(a[1], b[1]) + margin):
                    legs[block_id, way.name].append((a, b))
                    part = clip(a, b, self.tiles[block_id].box)
                    inside += metres(part) if part else 0.0
                want[way.name] += inside
                outside += max(0.0, metres((a, b)) - inside)
        have = defaultdict(float)
        for t in self.tiles.values():
            for s in t.segments:
                have[s.name] += metres(s.points)
        self.r.fact(f"input: {sum(want.values()) / 1000:.2f} km inside the street tiles, {outside / 1000:.2f} km outside; "
                    f"disc {sum(have.values()) / 1000:.2f} km")
        if outside > SHORT and not self.partial:
            self.r.fault("coverage", f"{outside / 1000:.2f} km of road lie outside the street tiles")
        self._lengths(want, have)
        self._geometry(legs)

    def _lengths(self, want: Dict[Optional[str], float], have: Dict[Optional[str], float]) -> None:
        total, on_disc = sum(want.values()), sum(have.values())
        if abs(total - on_disc) > TOTAL_TOLERANCE * total:
            self.r.fault("length", f"{on_disc / 1000:.2f} km on the disc, {total / 1000:.2f} km in the input (tolerance {TOTAL_TOLERANCE:.1%})")
        worst = 0.0
        for name in sorted(set(want) | set(have), key=lambda n: n or ""):
            label = repr(name) if name else "unnamed roads"
            if name not in have:
                if want[name] > SHORT:
                    self.r.fault("name set", f"{label} ({want[name]:.0f} m) is not on the disc")
            elif self.partial and name in want and not want[name] and have[name] <= SHORT:
                continue                                      # it only touches the edge of a tile; `_geometry` says whether it is near
            elif name not in want or not want[name]:
                self.r.fault("name set", f"{label} ({have[name]:.0f} m) is on the disc, but not in the input")
            else:
                gap = abs(want[name] - have[name])
                worst = max(worst, gap)
                most = max(NAME_METRES, NAME_TOLERANCE * want[name])
                if gap > most and abs(want[name] + self._rounding(name) - have[name]) > most:
                    self.r.fault("length", f"{label}: {have[name]:.0f} m on the disc, {want[name]:.0f} m in the input")
        self.r.fact(f"names: {sum(1 for n in want if n and want[n])} in the input there, {len(set(have) - {None})} on the disc; "
                    f"largest difference in length of one name {worst:.1f} m")

    def _rounding(self, name: Optional[str]) -> float:
        """By how many metres the roads of a name get longer when their points go to the grid. That is next to nothing, but not on a street that winds and
        has a point every few metres."""
        edges = edges_of(self.tiles)
        return sum(metres((grid_point(a, edges), grid_point(b, edges))) - metres((a, b)) for way in self.ways if way.name == name
                   for a, b in zip(way.points, way.points[1:]) if self.index.at(*a) and self.index.at(*b))

    def _geometry(self, legs: Dict[tuple, list]) -> None:
        cell = 2 * STEP
        vertices = defaultdict(list)
        far = 0.0
        for block_id, t in self.tiles.items():
            lines_of: Dict[Optional[str], LeastSteps] = {}
            for i, s in enumerate(t.segments):
                if s.name not in lines_of:
                    lines_of[s.name] = LeastSteps(legs.get((block_id, s.name), ()))
                lines = lines_of[s.name]
                off = beyond = 0.0
                for p in s.points:
                    vertices[s.name, p[0] // cell, p[1] // cell].append(p)
                    steps = lines.of(p)
                    on_edge = p[0] in t.box[::2] or p[1] in t.box[1::2]
                    off, beyond = max(off, steps), max(beyond, steps - MAX_OFF - (CORNER_STEP + self.crowd.get(p, 0)) * on_edge)
                far = max(far, off)
                if beyond > 0:
                    self.r.fault("geometry", f"tile {block_id:#x}, segment {i} ({s.name or 'unnamed'}): a vertex is {off:.1f} grid steps "
                                             "away from every road of the input with that name")
        reach = MAX_STEPS * STEP
        points = missing = 0
        edges = edges_of(self.tiles)
        on_one = {(way.name, p) for way in self.ways if len({grid_point(p, edges) for p in way.points}) == 1 for p in way.points}
        for name, x, y in list(vertices) if on_one else ():
            vertices[None, "any", x, y] += vertices[name, x, y]
        for name, p in sorted({(w.name, p) for w in self.ways for p in w.points}, key=lambda x: (x[0] or "", x[1])):
            if not on_tiles(p, self.index):
                continue
            points += 1
            street = (None, "any") if (name, p) in on_one else (name,)
            near = (v for i in (-1, 0, 1) for j in (-1, 0, 1) for v in vertices.get((*street, p[0] // cell + i, p[1] // cell + j), ()))
            if not any(max(abs(v[0] - p[0]), abs(v[1] - p[1])) <= reach for v in near):
                missing += 1
                lon, lat = to_wgs84(*p)
                self.r.fault("geometry", f"input point {lat:.5f},{lon:.5f} of {name or 'an unnamed road'!r} has no vertex within {MAX_STEPS} steps")
        self.r.fact(f"geometry: {points} input points, {missing} without a vertex; the vertex farthest from its road is {far:.2f} steps away")




# ------------------------------------------------------------------ against the donor
class ReadAhead:
    """An image that is read from front to back, in large pieces: the donor has 70,000 blocks, and a request to a slow drive for each takes longer
    than all the rest."""
    PIECE = 1 << 23

    def __init__(self, image: IsoImage):
        self.image, self.files = image, image.files
        self.piece: Tuple[object, int, bytes] = None, 0, b""

    def read(self, file, offset: int, length: int) -> bytes:
        length = min(length, file.size - offset)
        if length <= 0:
            return b""
        of, start, data = self.piece
        if of is not file or not start <= offset or offset + length > start + len(data):
            self.piece = of, start, data = file, offset, self.image.read(file, offset, max(length, self.PIECE))
        return data[offset - start:offset - start + length]


def compare_donor(disc: Disc, donor: Path, report: Report) -> None:
    """Blocks with the bytes of a donor block, and the CD-ID."""
    content = lambda raw: raw[8:].rstrip(b"\0")
    wanted = defaultdict(list)
    for block_id, raw in disc.stored.items():
        if content(raw):
            wanted[raw[8:32]].append(block_id)
    image = open_image(str(donor))
    try:
        equal = set()
        vol, count = CarinVolume(ReadAhead(image)), 0
        for head in vol.walk():
            count += 1
            start = vol.read_sectors(head.sector, 1)[8:32]
            if start in wanted:
                raw = vol.read_sectors(head.sector, head.length)
                equal |= {(i, head.sector) for i in wanted[start] if content(raw) == content(disc.stored[i])}
        path = next((p for p in image.files if p.upper() == "/BIBLIOGR"), None)
        theirs = cd_id_of(image.read(image.files[path], 0, 64)) if path else None
    finally:
        image.close()
    if not count:
        report.fault("donor", f"no blocks were found in {donor.name}")
    report.fact(f"donor: {count} blocks compared, CD-ID {theirs}, blocks with the bytes of a donor block: {len({i for i, _ in equal})}")
    for block_id, sector in sorted(equal):
        block_type = disc.types[block_id]
        text = f"block {block_id:#x} of type {block_type:#04x} has the bytes of the donor's block at sector {sector}"
        report.fact(f"  {text}") if block_type in START_UP else report.fault("donor", text)
    if theirs is not None and theirs == disc.cd_id:
        report.fault("donor", f"the CD-ID {theirs} is the donor's")


# ------------------------------------------------------------------ command line
def far_lines_of(text: str) -> Dict[int, float]:
    """15:100,1C:375 as layer -> metres; what is not named is as in FAR_LINES. 0 alone: 0 for all."""
    out = dict.fromkeys(FAR_LINES, 0.0) if text == "0" else dict(FAR_LINES)
    for item in text.split(",") if text != "0" else ():
        layer, _, far = item.partition(":")
        if int(layer, 16) not in FAR_LINES or float(far) < 0:
            raise ValueError(item)
        out[int(layer, 16)] = float(far)
    return out


def check_image(path: Path, source: Union[Osm, List[Way], None] = None, partial: bool = False, donor: Optional[Path] = None, *,
                tertiary: str = "all", pond: float = 300, area_tolerance: float = 10, road_tolerance: float = 2,
                pedestrian: bool = True, meadows: bool = True, junctions: bool = False, jobs: int = 1,
                far_lines: Optional[Dict[int, float]] = None, minor_rings: bool = MINOR_RINGS) -> Report:
    """`source` is a whole OpenStreetMap extract, or only the ways of a map of roads; `tertiary` one of TERTIARY_RULES. `pond` is the
    smallest water in m2, `area_tolerance` and `road_tolerance` by how many metres an outline or a road can move, as the builder was told.
    `far_lines` has the metres for the lines of the far layers (default FAR_LINES); without `minor_rings` roundabouts of class 2 are not among the lines.
    Without `pedestrian` the map has no pedestrian streets, without `meadows` only some of its meadows are green. With `junctions` only
    the chains, the edge nodes and, with an extract, where its roads meet are looked at. `jobs` processes share the
    work, on Linux; the report is the same."""
    jobs = jobs if sys.platform.startswith("linux") else 1
    report = Report()
    disc = Disc(path, report, road_tolerance, far_lines, minor_rings)
    disc.run_junctions() if junctions else disc.run()

    def donor_report() -> Report:
        compare_donor(disc, donor, found := Report())
        return found

    beside = Aside(donor_report) if donor is not None and jobs > 1 else None
    if disc.tiles and source is not None and road_tolerance > 0:
        if isinstance(source, Osm):
            ways = [(r.name, [source.at[n] for n in r.nodes], r.oneway, r.tags.get("junction") in RINGS)
                    for r in (*source.roads, *(source.walks if pedestrian else ()))]
        else:
            ways = [(w.name, w.points, None, False) for w in source]
        FullLines(ways, disc, report, road_tolerance, jobs).run()
    if disc.tiles and isinstance(source, Osm):
        extract = Extract(source, disc, report, partial, tertiary, pond, area_tolerance, pedestrian, meadows, jobs)
        extract.run_junctions() if junctions else extract.run()
    elif disc.tiles and source is not None:
        Roads(source, disc.tiles, report, partial).run()
    if donor is not None:
        report.add(beside.result() if beside else donor_report())
    return report


def check_chains(path: Path) -> Report:
    """Only the chains, closing records, edge bits and roundabouts of all road tiles. Reads block by block, so it is for whole CDs too."""
    report, image = Report(), open_image(str(path))
    try:
        volume, tiles = CarinVolume(image), Counter()
        shared: Counter = Counter()
        for head in volume.walk():
            if head.type in ROAD_TILES:
                t = RoadBytes(volume.block(head.sector).payload)
                tiles[head.type] += 1
                shared[head.type] += sum(n.section == 6 and len(t.ends[o]) > 1 for o, n in t.nodes.items())
                for kind, text in chain_faults(t):
                    report.fault(kind, f"tile {head.sector << 8 | head.length:#x} of type {head.type:#04x}: {text}")
        for kind, count in sorted(tiles.items()):
            report.fact(f"{kind:#04x}: {count} tiles, {shared[kind]} edge nodes with two or more segments on a side")
    finally:
        image.close()
    return report


def main(argv: Optional[Iterable[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("image", type=Path)
    source = p.add_mutually_exclusive_group()
    source.add_argument("--osm", type=Path, metavar="OSM.json", help="the Overpass JSON the disc was built from")
    source.add_argument("--graph", type=Path, metavar="GRAPH.json", help="the same as a list of nodes and segments")
    p.add_argument("--roads-only", action="store_true", help="the disc was built from the roads of OSM.json alone, without its rules, places "
                                                             "and addresses")
    p.add_argument("--tertiary", choices=TERTIARY_RULES, default="all", help="the rule for tertiary roads with which the disc was built (default %(default)s)")
    p.add_argument("--without", action="append", default=[], choices=("pedestrian",), help="the disc was built without pedestrian streets")
    p.add_argument("--pond", type=float, default=300, metavar="M2", help="the smallest water with which the disc was built (default %(default)s)")
    p.add_argument("--meadows", choices=("named", "all"), default="all", help="the meadows with which the disc was built (default %(default)s)")
    p.add_argument("--road-tolerance", type=float, default=2, metavar="M", help="the tolerance for roads with which the disc was built (default %(default)s)")
    p.add_argument("--area-tolerance", type=float, default=10, metavar="M",
                   help="the larger one of the two tolerances for areas with which the disc was built (default %(default)s)")
    p.add_argument("--far-line-tolerance", type=far_lines_of, default=FAR_LINES, metavar="LAYER:M,...",
                   help="the option of that name with which the disc was built (default: that of the builder, "
                        f"{','.join(f'{t:02X}:{m:g}' for t, m in FAR_LINES.items())})")
    p.add_argument("--rings", choices=("main", "all"), default="all" if MINOR_RINGS else "main", help="the roundabouts with which the disc was built (default %(default)s)")
    p.add_argument("--partial", action="store_true", help="the image holds only a part of the input")
    p.add_argument("--donor", type=Path, metavar="DONOR.img", help="the disc the constants came from")
    p.add_argument("--chains", action="store_true", help="only the chains of segments at the nodes of all road tiles; also for the official CDs")
    p.add_argument("--junctions", action="store_true", help="the same for a disc of ours: one road at an edge node too, and with --osm no road meets another that "
                                                            "it does not meet in the input; for large maps")
    p.add_argument("--max", type=int, default=10, metavar="N", help="faults shown of each kind (default %(default)s)")
    p.add_argument("--jobs", type=int, default=1, metavar="N", help="processes that share the work, on Linux; each needs some memory of its own. The report is the same "
                                                                     "(default %(default)s)")
    a = p.parse_args(argv)
    if a.roads_only and not a.osm:
        p.error("--roads-only goes with --osm")
    if a.chains and (a.osm or a.graph or a.donor or a.junctions):
        p.error("--chains looks at the image alone")
    if a.junctions and (a.graph or a.donor or a.roads_only):
        p.error("--junctions goes with the image alone, or with --osm")
    collecting = gc.isenabled()
    gc.disable()                                              # nearly all that is read stays to the end, and the collector would go through it again and again
    try:
        if a.chains:
            report = check_chains(a.image)
            print(report.text(a.max))
            return 1 if report.faults else 0
        read = (read_roads(a.osm) if a.roads_only else read_osm(a.osm)) if a.osm else read_graph(a.graph) if a.graph else None
        report = check_image(a.image, read, a.partial, a.donor, tertiary=a.tertiary, pond=a.pond, area_tolerance=a.area_tolerance,
                             road_tolerance=a.road_tolerance, pedestrian="pedestrian" not in a.without, meadows=a.meadows == "all", junctions=a.junctions, jobs=a.jobs,
                             far_lines=a.far_line_tolerance, minor_rings=a.rings == "all")
    except (OSError, ValueError, KeyError) as e:
        print(f"error: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    finally:
        if collecting:
            gc.enable()
    print(report.text(a.max))
    return 1 if report.faults else 0


if __name__ == "__main__":
    sys.exit(main())
