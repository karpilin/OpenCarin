"""What a car may not do, read from OpenStreetMap: barriers, private streets and turn restrictions on the road graph; and which
tertiary roads are main roads, and what slip roads are for.

Whom a road or a barrier lets pass is said by the most special tag that is there: motorcar, motor_vehicle, vehicle, access
(`car_access`).

Barriers (`verdict`, `judge_barriers`). A barrier is a node with a `barrier` tag on a road:

    tags                                                          verdict
    cars no, agricultural, forestry, emergency, bus ...           BLOCKED
    cars private, permit, customers, residents, delivery ...      PRIVATE
    cars destination                                              GATE
    cars yes, permissive, designated ...                          OPEN
    nothing about cars: locked=yes                                PRIVATE
                        bollard with a maxwidth                   OPEN
                        rising bollard                            GATE
                        bollard, block, chain, stile, fence ...   BLOCKED
                        gate, lift_gate, swing_gate, yes ...      GATE
                        height_restrictor, kerb, cattle_grid ...  OPEN

BLOCKED always closes the road at the node. PRIVATE and GATE close it where the road goes on at both sides, that is, where
both sides can be reached without the barrier; otherwise the barrier is the way into the street behind it.

Tertiary roads (`mark_minor`). They are main roads, class 3, or local streets, and who builds the map chooses one of two rules. Each
looks at nothing but the tags of the way itself:

    all       every tertiary way is a main road
    numbered  one with a road number is, that is, with a `ref` tag that is not empty

The others get `Road.minor` and are local streets in everything that follows, so this comes before the restricted roads.

Slip roads (`mark_slips`). A way tagged motorway_link or trunk_link is followed over links, along the traffic and against it, up to
the first junction with other roads: those are the ones it joins. One that leads onto a main road (a motorway, or for a trunk_link also
a trunk road) is ON, one that comes from it OFF, one that does both BETWEEN; a roundabout is no main road here. A trunk_link has
`Road.trunks` unless one of its ends leads to lesser roads only. One that is open both ways is looked at end by end too: BETWEEN when both
ends join a main road, else OFF, which is the commonest form of such roads on CD 21462 (215 of 349 km).

Restricted roads (`mark_restricted`). A private street is a destination and no way through; so is a local road that is
reached only over private streets or through gates. They get `Road.restricted`. The whole group is marked and not only the
road with the tag: run in the emulator, the V32 software does not enter a street of an ordinary class that lies behind a
restricted one.

Connectors (`mark_connectors`). Service roads without a name are not on the disc. Where one is all that joins a street to
the rest of the map it gets `Road.connector` and goes on it. A private one (`private_lane`) is taken only where no other does,
and is a restricted road then. Connectors must be marked before restricted roads.

Turn restrictions (`read_bans`). Every relation type=restriction becomes `Ban`s between pieces of the graph; `only_*` is a
ban of every other way out. A relation that gives no ban is returned with the reason.

Each `mark_*` is a `find_*`, that says which roads get the mark, by their index, and the step that sets it (`with_marks`, `with_slips`). The
first looks at no points of a road, so it can be asked about a whole country in a leaner record than `Road`, and the answer be used for the
roads of a part of it.

On the disc (`place_rules`). Bans and closed barriers become entries of section 10 of the street tiles. A segment owns the
entries for what must not follow it: the target segment and a flag, 0 / 1 for a ban where the owner is left at its start /
end node, 2 / 3 for a passage that is closed there. A target that does not touch the owner is forbidden over the short roads
in between, which have junction type 9 for that. This is how the GB CD 21462 stores them. Run in the emulator, the V32
software plans its routes around both kinds, also when the target is in another tile.

One-way roads are in the graph itself (`Road.oneway`). Restrictions for certain hours are not read.
"""
from __future__ import annotations

import heapq
import math
import re
from array import array
from collections import Counter, defaultdict
from dataclasses import replace
from typing import AbstractSet, Callable, Collection, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Set, Tuple

from carin.parser.cf1.tile00 import Seg

from .graph import BETWEEN, OFF, ON, Joined, LonLat, Plane, Road, Tags, drivable, road_kind
from .streets import AGAINST_FLOW, WITH_FLOW, Ends, Key, Point, StreetTile, TileGrid

# ------------------------------------------------------------------ who may pass
SHUT, PERMIT, DESTINATION, FREE = "shut", "permit", "destination", "free"
CAR_KEYS = ("motorcar", "motor_vehicle", "vehicle", "access")         # the most special one first
SHUT_WORDS = frozenset(("no", "agricultural", "forestry", "emergency", "bus", "psv", "hgv", "bicycle", "foot"))
PERMIT_WORDS = frozenset(("private", "permit", "customers", "delivery", "residents", "residential", "employees", "key",
                          "military"))


def car_access(tags: Tags) -> Optional[str]:
    """What the tags say about cars: SHUT, PERMIT (some may), DESTINATION, FREE; None when they say nothing. Of several words
    (`agricultural;private`) the one that lets most cars pass counts; a word that is not known is FREE."""
    value = next((tags[k] for k in CAR_KEYS if k in tags), None)
    if value is None:
        return None
    words = {SHUT if w in SHUT_WORDS else PERMIT if w in PERMIT_WORDS else DESTINATION if w == "destination" else FREE
             for w in re.split(r"\s*;\s*", value.strip())}
    return next(w for w in (FREE, DESTINATION, PERMIT, SHUT) if w in words)


def restricted_way(tags: Tags) -> bool:
    """A way that is a destination only."""
    return car_access(tags) in (PERMIT, DESTINATION)


def for_cars(tags: Tags) -> bool:
    """The roads of the full map: those of `graph.drivable`, and private streets, except private service roads without a name."""
    if not road_kind(tags) or car_access(tags) == SHUT:
        return False
    return drivable(tags) or (restricted_way(tags) and (tags["highway"] != "service" or bool(tags.get("name"))))


def private_lane(tags: Tags) -> bool:
    """A private service road without a name: on the map only as a connector."""
    return road_kind(tags) and restricted_way(tags) and not for_cars(tags)


# ------------------------------------------------------------------ barriers
BLOCKED, PRIVATE, GATE, OPEN = "blocked", "private", "gate", "open"
CAR_PROOF = frozenset((                                               # no car passes, when nothing is said about cars
    "bollard", "block", "concrete_block", "jersey_barrier", "log", "debris", "boulder", "planter", "chain", "bar", "fence",
    "wall", "hedge", "barrier_board", "wedge", "tank_trap", "bus_trap", "sump_buster", "cycle_barrier",
    "motorcycle_barrier", "kissing_gate", "wicket_gate", "stile", "horse_stile", "turnstile", "full-height_turnstile",
    "pedestrian only"))
CAR_GATES = frozenset(("gate", "lift_gate", "swing_gate", "sliding_gate", "sliding_beam", "hampshire_gate", "wire_gate", "yes"))


def verdict(tags: Tags) -> str:
    """What a barrier node means for a car: BLOCKED, PRIVATE, GATE (for those who go to a place behind it, or a gate and no word
    who may pass) or OPEN."""
    kind = tags.get("barrier", "no")
    if kind == "no":
        return OPEN
    cars = car_access(tags)
    if cars is not None:
        return {SHUT: BLOCKED, PERMIT: PRIVATE, DESTINATION: GATE, FREE: OPEN}[cars]
    if tags.get("locked") == "yes":
        return PRIVATE
    if kind == "bollard" and tags.get("bollard") == "rising":
        return GATE
    if kind == "bollard" and ("maxwidth" in tags or "maxwidth:physical" in tags):
        return OPEN                                                   # a width restriction lets cars pass
    return BLOCKED if kind in CAR_PROOF else GATE if kind in CAR_GATES else OPEN


# what was done with a barrier; the first two close the road
CLOSED_BLOCKED, CLOSED_THROUGH = "blocked", "through road"
WAY_IN, ROAD_END, PASSABLE, OFF_MAP = "way in", "end of road", "open", "not on the map"


class Barrier(NamedTuple):
    node: int                          # OSM node id; an end of every road that has it, unless the verdict is OPEN
    position: LonLat
    kind: str                          # value of `barrier`
    verdict: str
    outcome: str
    ways: Tuple[int, ...]              # OSM way ids

    @property
    def closed(self) -> bool:
        return self.outcome in (CLOSED_BLOCKED, CLOSED_THROUGH)


End = int                              # a node, and behind it which of the roads there when the node cannot be passed: one number, ordered by node and road
OF_A_ROAD = 26                         # bits of it for the road


def _end(node: int, road: int = -1) -> End:
    return (node << OF_A_ROAD) + road + 1


class _Ends:
    """The two ends of every road, by its index; at a node of `shut` each road has an end of its own. In 16 bytes a road, for the roads of a country."""

    def __init__(self, roads: Iterable[Road], shut: AbstractSet[int]):
        self.start, self.end = array("q"), array("q")
        for i, r in enumerate(roads):
            self.start.append(_end(r.start, i if r.start in shut else -1))
            self.end.append(_end(r.end, i if r.end in shut else -1))

    def __getitem__(self, i: int) -> Tuple[End, End]:
        return self.start[i], self.end[i]


def _groups(ends: _Ends, members: Iterable[int]) -> Joined:
    net = Joined()
    for i in members:
        net.join(*ends[i])
    return net


def judge_barriers(roads: Sequence[Road], barriers: Mapping[int, Tuple[LonLat, Tags, Collection[int]]]) -> List[Barrier]:
    """What is done with every barrier. `roads` are split at the barriers that are not OPEN and have their marks
    (`mark_connectors`, `mark_restricted`); `barriers` gives position, tags and way ids by node.

    A GATE is taken for a way in before a PRIVATE one, then the lowest node id. So of several gates into an area that is not
    restricted (one with a main road in it) one stays a way in and the others close.
    """
    verdicts = {n: verdict(tags) for n, (_, tags, _) in barriers.items()}
    shut = {n for n, v in verdicts.items() if v != OPEN}
    ends = _Ends(roads, shut)
    sides: Dict[int, List[int]] = defaultdict(list)
    for i, r in enumerate(roads):
        if r.on_map:
            for n in {r.start, r.end} & shut:
                sides[n].append(i)
    net = _groups(ends, (i for i, r in enumerate(roads) if r.on_map and not r.restricted))
    mapped = {r.way for r in roads if r.on_map}

    def outcome(n: int) -> str:
        v, here = verdicts[n], sides[n]
        if not mapped.intersection(barriers[n][2]):
            return OFF_MAP
        if v == OPEN:
            return PASSABLE
        if len(here) < 2:
            return ROAD_END
        if v == BLOCKED:
            return CLOSED_BLOCKED
        if any(roads[i].restricted for i in here):
            return WAY_IN
        if len({net.top(_end(n, i)) for i in here}) == 1:
            return CLOSED_THROUGH
        for i in here[1:]:
            net.join(_end(n, here[0]), _end(n, i))
        return WAY_IN

    order = sorted(barriers, key=lambda n: ((OPEN, BLOCKED, GATE, PRIVATE).index(verdicts[n]), n))
    return [Barrier(n, barriers[n][0], barriers[n][1]["barrier"], verdicts[n], outcome(n), tuple(sorted(barriers[n][2])))
            for n in order]


# ------------------------------------------------------------------ marks
def with_marks(roads: Sequence[Road], found: Collection[int], **marks: bool) -> List[Road]:
    """The roads, with these marks set on those with an index in `found`."""
    return [replace(r, **marks) if i in found else r for i, r in enumerate(roads)]


# ------------------------------------------------------------------ connectors
CONNECTOR_REACH = 1000.0               # metres


def mark_connectors(roads: Sequence[Road], blocked: AbstractSet[int], plane: Plane, reach: float = CONNECTOR_REACH,
                    avoid: Collection[int] = ()) -> List[Road]:
    """The roads, with `connector` set on those of `find_connectors`."""
    return with_marks(roads, find_connectors(roads, blocked, lambda road: plane.length(road.points), reach, avoid), connector=True)


def find_connectors(roads: Sequence[Road], blocked: AbstractSet[int], length: Callable[[Road], float], reach: float = CONNECTOR_REACH,
                    avoid: Collection[int] = ()) -> Set[int]:
    """The unnamed service roads of the shortest way from every separate group of streets towards the largest group. No way leads
    through a node of `blocked` or over an OSM way of `avoid`. One-way directions are not looked at. `length` gives the metres of a road."""
    ends = _Ends(roads, blocked)
    streets = array("q", (i for i, r in enumerate(roads) if r.on_map))
    if not streets:
        return set()
    net = _groups(ends, streets)
    on_street = {e for i in streets for e in ends[i]}
    members: Dict[End, List[End]] = defaultdict(list)                 # top of a group -> its nodes
    for n in on_street:
        members[net.top(n)].append(n)
    lanes: Dict[End, List[Tuple[End, int, float]]] = defaultdict(list)
    for i, r in enumerate(roads):
        if not r.on_map and r.way not in avoid:
            a, b = ends[i]
            metres = length(r)
            lanes[a].append((b, i, metres))
            lanes[b].append((a, i, metres))

    def way_out(group: End) -> Optional[Tuple[End, Tuple[int, ...]]]:
        """The nearest street of another group, and the lanes that lead to it."""
        home, seen = net.top(group), set()
        heap: List[Tuple[float, End, Tuple[int, ...]]] = [(0.0, n, ()) for n in sorted(members[home])]
        while heap:
            metres, n, path = heapq.heappop(heap)
            if n in seen:
                continue
            seen.add(n)
            if n in on_street and net.top(n) != home:
                return n, path
            for m, i, more in lanes.get(n, ()):
                if metres + more <= reach:
                    heapq.heappush(heap, (metres + more, m, path + (i,)))
        return None

    size = Counter(net.top(ends[i][0]) for i in streets)
    main, *others = sorted(size, key=lambda t: (-size[t], t))
    marked: Set[int] = set()
    for group in others:
        while net.top(group) != net.top(main):
            found = way_out(group)
            if found is None:
                break
            both = members.pop(net.top(group)), members.pop(net.top(found[0]))
            net.join(group, found[0])
            fewer, most = sorted(both, key=len)
            most += fewer
            members[net.top(group)] = most
            marked.update(found[1])
    return marked


# ------------------------------------------------------------------ tertiary roads
ALL, NUMBERED = "all", "numbered"
TERTIARY_RULES = (ALL, NUMBERED)
TERTIARY = ("tertiary", "tertiary_link")


def mark_minor(roads: Sequence[Road], rule: str) -> List[Road]:
    """The roads, with `minor` set on those of `find_minor`."""
    return with_marks(roads, find_minor(roads, rule), minor=True)


def find_minor(roads: Sequence[Road], rule: str) -> Set[int]:
    """The tertiary roads that are no main roads by the rule."""
    if rule not in TERTIARY_RULES:
        raise ValueError(f"{rule!r} is no rule for tertiary roads: {', '.join(TERTIARY_RULES)}")
    return {i for i, r in enumerate(roads) if rule == NUMBERED and r.highway in TERTIARY and not (r.ref or "").strip()}


# ------------------------------------------------------------------ slip roads
SLIP_ROADS = {"motorway_link": ("motorway",), "trunk_link": ("motorway", "trunk")}          # and the main roads they belong to


class Slip(NamedTuple):
    """The marks of a slip road, as in `Road`."""
    slip: int
    trunks: bool


def mark_slips(roads: Sequence[Road]) -> List[Road]:
    """The roads, with `slip` and `trunks` set as `find_slips` says."""
    return with_slips(roads, find_slips(roads))


def with_slips(roads: Sequence[Road], found: Mapping[int, Slip]) -> List[Road]:
    """The roads, with the marks of `found` by index."""
    return [replace(r, slip=found[i].slip, trunks=found[i].trunks) if i in found else r for i, r in enumerate(roads)]


def find_slips(roads: Sequence[Road]) -> Dict[int, Slip]:
    """What the slip roads of motorways and trunk roads are for, by index."""
    leaving: Dict[int, List[int]] = defaultdict(list)
    arriving: Dict[int, List[int]] = defaultdict(list)
    asked = {n for r in roads if r.highway.endswith("_link") for n in (r.start, r.end)}            # a chain goes over links only
    for i, r in enumerate(roads):
        if r.on_map and (r.start in asked or r.end in asked):
            for n in {r.start, r.end} & asked:
                if r.leaves(n):
                    leaving[n].append(i)
                if r.arrives(n):
                    arriving[n].append(i)

    def joined(i: int, node: int, along: bool) -> List[Road]:
        """The roads that a slip road leads to, or comes from, at one of its ends; over other links where it meets nothing else."""
        onward, seen, todo, found = leaving if along else arriving, {i}, [(i, (node,))], []
        while todo:
            k, nodes = todo.pop()
            for n in nodes:
                there = onward[n] if (roads[k].arrives(n) if along else roads[k].leaves(n)) else ()
                others = [j for j in there if not roads[j].highway.endswith("_link")]
                found += others
                if not others:
                    todo += [(j, (roads[j].start, roads[j].end)) for j in set(there) - seen]
                    seen.update(there)
        return [roads[k] for k in found]

    out: Dict[int, Slip] = {}
    for i, r in enumerate(roads):
        main_roads = SLIP_ROADS.get(r.highway)
        if main_roads and r.on_map:
            entry, exit_ = (r.end, r.start) if r.oneway < 0 else (r.start, r.end)
            ends = [joined(i, n, False) + joined(i, n, True) for n in (entry, exit_)]              # of a one-way road one of the two is empty
            comes, goes = (any(o.highway in main_roads and not o.roundabout for o in end) for end in ends)
            trunks = all(not end or any(o.highway in main_roads for o in end) for end in ends)
            out[i] = Slip(BETWEEN if comes and goes else OFF if comes or not r.oneway else ON, trunks and r.highway == "trunk_link")
    return out


# ------------------------------------------------------------------ restricted roads
def mark_restricted(roads: Sequence[Road], tags_of_way: Mapping[int, Tags], verdicts: Mapping[int, str]) -> List[Road]:
    """The roads, with `restricted` set on those of `find_restricted`."""
    return with_marks(roads, find_restricted(roads, tags_of_way, verdicts), restricted=True)


def find_restricted(roads: Sequence[Road], tags_of_way: Mapping[int, Tags], verdicts: Mapping[int, str]) -> Set[int]:
    """The private streets of the map, and what is reached only over them or through gates.
    `verdicts` has the barrier nodes that are not OPEN. An area behind a gate that has a main road in it is left alone;
    a tertiary road that is a local street (`mark_minor`) is none."""
    mapped = array("q", (i for i, r in enumerate(roads) if r.on_map))
    marked = {i for i in mapped if restricted_way(tags_of_way[roads[i].way])}
    free = array("q", (i for i in mapped if i not in marked))
    if free:
        ends = _Ends(roads, set(verdicts))
        net = _groups(ends, free)
        part = array("q", (net.top(ends[i][0]) for i in free))        # of each of `free`
        del net
        size = Counter(part)
        main = min(size, key=lambda t: (-size[t], t))
        with_main_road = {t for i, t in zip(free, part) if not roads[i].local}
        ends = _Ends(roads, {n for n, v in verdicts.items() if v == BLOCKED})
        whole = _groups(ends, mapped)
        centre = whole.top(ends[next(i for i, t in zip(free, part) if t == main)][0])
        marked |= {i for i, t in zip(free, part) if t != main and t not in with_main_road and whole.top(ends[i][0]) == centre}
    return marked


# ------------------------------------------------------------------ turn restrictions
class Ban(NamedTuple):
    """A forbidden way from one piece of road into another. `source`, `target` and `via` are indexes into the roads."""
    source: int
    node: int                          # OSM node id where `source` is left
    target: int
    via: Tuple[int, ...] = ()          # the pieces driven in between; only the whole chain is forbidden
    word: str = ""                     # no_left_turn ...
    relation: int = 0


RESTRICTION_KEYS = ("restriction:motorcar", "restriction:motor_vehicle", "restriction")
WORDS = re.compile(r"(no|only)_((left|right|u)_turn|straight_on)|no_entry|no_exit")
ANGLES = {"left_turn": 90, "right_turn": -90, "straight_on": 0, "u_turn": 180}
HOURS = ("day_on", "day_off", "hour_on", "hour_off")
MOST_BETWEEN = 6                       # pieces of a way between the two roads of a ban


def restriction_word(tags: Tags) -> Tuple[Optional[str], str]:
    """(the restriction for a private car, or None and the reason)."""
    value = next((tags[k] for k in RESTRICTION_KEYS if k in tags), None)
    if value is None:
        return None, "conditional" if any(k.endswith(":conditional") for k in tags) else "not for cars"
    if {"motorcar", "motor_vehicle"} & set(re.split(r"\s*;\s*", tags.get("except", ""))):
        return None, "cars are excepted"
    if any(k in tags for k in HOURS):
        return None, "at certain hours"
    if not WORDS.fullmatch(value):
        return None, f"unknown word {value!r}"
    return value, ""


class _Bans:
    """Finds the pieces a relation means. Only roads of the map take part."""

    def __init__(self, roads: Sequence[Road], plane: Plane):
        self.roads, self.plane = roads, plane
        self.at: Dict[int, List[int]] = defaultdict(list)
        self.of_way: Dict[int, List[int]] = defaultdict(list)
        for i, r in enumerate(roads):
            if r.on_map:
                self.of_way[r.way].append(i)
                for n in {r.start, r.end}:
                    self.at[n].append(i)

    def heading(self, i: int, node: int) -> float:
        """Direction in degrees in which road i leaves the node."""
        points = self.roads[i].points if self.roads[i].start == node else self.roads[i].points[::-1]
        (x0, y0), (x1, y1) = map(self.plane, points[:2])
        return math.degrees(math.atan2(y1 - y0, x1 - x0))

    def meant(self, found: List[int], source: int, node: int, word: str) -> List[int]:
        """Of the pieces of one way that runs through the junction, the one in the direction of the word."""
        want = ANGLES.get(word.split("_", 1)[1])
        if len(found) < 2 or want is None:
            return found
        ahead = self.heading(source, node) + 180
        return [min(found, key=lambda i: abs((self.heading(i, node) - ahead - want + 180) % 360 - 180))]

    def targets(self, ways: Sequence[int], source: int, node: int, word: str, not_these: Collection[int] = ()) -> List[int]:
        """The roads that must not be taken at the node, by someone who came over `source`."""
        def out(i: int) -> bool:
            return self.roads[i].leaves(node) and i not in not_these

        named = [i for w in ways for i in self.meant(
            [i for i in self.of_way.get(w, ()) if i in self.at[node] and out(i) and (i != source or word == "no_u_turn")],
            source, node, word)]
        if not word.startswith("only_") or not named:                 # when the one allowed way is not there, nothing is forbidden
            return named
        return [i for i in self.at[node] if out(i) and i not in named and i != source]

    def over_node(self, came: Sequence[int], node: int, to: Sequence[int], word: str, relation: int) -> Tuple[List[Ban], str]:
        bans, reason = [], "it starts on no road that leads to the junction"
        for way in came:
            source = [i for i in self.of_way.get(way, ()) if i in self.at[node] and self.roads[i].arrives(node)]
            if len(source) == 1:
                bans += [Ban(source[0], node, i, (), word, relation) for i in self.targets(to, source[0], node, word)]
                reason = "it leads to no road that can be driven from the junction"
            elif source:
                reason = "the way it starts from runs through the junction"
        return bans, reason

    def over_ways(self, came: Sequence[int], via: Sequence[int], to: Sequence[int], word: str, relation: int) -> Tuple[List[Ban], str]:
        """Over the fewest pieces of the via ways that lead there."""
        inside = {i for w in via for i in self.of_way.get(w, ())}
        paths = [(s, n, n, ()) for w in came for s in self.of_way.get(w, ()) for n in (self.roads[s].start, self.roads[s].end)
                 if self.roads[s].arrives(n)]
        for _ in range(MOST_BETWEEN + 1):
            bans, further = [], []
            for source, first, here, chain in paths:
                if chain:
                    bans += [Ban(source, first, i, chain, word, relation)
                             for i in self.targets(to, chain[-1], here, word, inside | {source} if word != "no_u_turn" else inside)]
                for i in self.at[here]:
                    if i in inside and i not in chain and i != source and self.roads[i].leaves(here):
                        r = self.roads[i]
                        further.append((source, first, r.end if r.start == here else r.start, chain + (i,)))
            if bans:
                return bans, ""
            paths = further
        return [], "the chain of its ways cannot be driven on the map"


def read_bans(relations: Iterable[dict], roads: Sequence[Road], plane: Plane) -> Tuple[List[Ban], List[Tuple[int, str]]]:
    """The bans of the restriction relations, and (relation id, reason) for each that gave none."""
    finder = _Bans(roads, plane)
    bans: List[Ban] = []
    left_out: List[Tuple[int, str]] = []
    for rel in sorted(relations, key=lambda r: r["id"]):
        word, reason = restriction_word(rel.get("tags", {}))
        role: Dict[Tuple[str, str], List[int]] = defaultdict(list)
        for m in rel.get("members", ()):
            role[m["role"], m["type"]].append(m["ref"])
        came, to, nodes, ways = role["from", "way"], role["to", "way"], role["via", "node"], role["via", "way"]
        found: List[Ban] = []
        if word is None:
            pass
        elif not came or not to or len(nodes) + bool(ways) != 1:
            reason = "a member is missing"
        elif not any(finder.of_way.get(w) for w in came):
            reason = "the road it starts from is not on the map"
        elif not any(finder.of_way.get(w) for w in to):
            reason = "the road it leads to is not on the map"
        elif nodes:
            found, reason = finder.over_node(came, nodes[0], to, word, rel["id"])
        else:
            found, reason = finder.over_ways(came, ways, to, word, rel["id"])
        bans += found
        if not found:
            left_out.append((rel["id"], reason))
    return bans, left_out


# ------------------------------------------------------------------ on the disc
START, END, PHYSICAL = 0, 1, 2         # section 10 flag: the end at which the owner is left; + 2 for a closed passage
INSIDE_JUNCTION = 0x29                 # junction byte +0x11 of a road between the owner of a ban and its target
MOST_ENTRIES = 8                       # per end of a segment, the length of the list in which the V32 software collects them
LONGEST_BETWEEN = 150                  # metres from the owner to a target that it does not touch


class Placed(NamedTuple):
    bans: int                          # entries of section 10 for turns
    closed: int                        # and for closed passages
    left_out: Tuple[Tuple[str, str], ...]      # ("r123" or "n123", reason), one for each entry that is not there


class _Stop(NamedTuple):
    """An end of a segment."""
    key: Key
    index: int                         # of the segment in its tile
    segment: Seg
    end: int                           # START or END
    road: Road

    def _runs(self, bit: int) -> bool:
        return self.segment.raw[0x0B] & (WITH_FLOW | AGAINST_FLOW) in (0, bit)

    @property
    def leaves(self) -> bool:
        """The segment can be driven away from this end."""
        return self._runs(WITH_FLOW if self.end == START else AGAINST_FLOW)

    @property
    def arrives(self) -> bool:
        return self._runs(AGAINST_FLOW if self.end == START else WITH_FLOW)


class _Net:
    """The segments of all tiles, by the points where they end. `roads` are the ones the tiles were made from."""

    def __init__(self, tiles: Mapping[Key, StreetTile], grid: TileGrid, roads: Sequence[Road]):
        self.ends = Ends(roads, grid)
        w, h = grid.steps
        self.at: Dict[Point, List[_Stop]] = defaultdict(list)
        self.other: Dict[Tuple[int, int], Tuple[Point, _Stop]] = {}        # (id of the segment, end) -> its other end
        for key, street in tiles.items():
            for i, (s, road) in enumerate(zip(street.tile.segs, street.roads)):
                stops = [((key[0] * w + n.u, key[1] * h + n.v), _Stop(key, i, s, end, road)) for end, n in ((START, s.a), (END, s.b))]
                for (point, stop), there in zip(stops, stops[::-1]):
                    self.at[point].append(stop)
                    self.other[id(s), stop.end] = there

    def point(self, road: Road, node: int) -> Point:
        return self.ends.point(node, road.points[0] if road.start == node else road.points[-1])

    def meet(self, road: Road, node: int) -> List[_Stop]:
        """The ends of the road's segments at one of its nodes: one, when the road is on the disc and no loop."""
        return [s for s in self.at.get(self.point(road, node), ()) if s.road.key == road.key]

    def along(self, road: Road, node: int) -> Optional[List[Seg]]:
        """The segments of a road from one of its nodes to the other one; None when they are not all on the disc."""
        here, goal = self.point(road, node), self.point(road, road.end if road.start == node else road.start)
        out: List[Seg] = []
        while here != goal:
            stop = next((s for s in self.at.get(here, ()) if s.road.key == road.key and not any(s.segment is o for o in out)), None)
            if stop is None:
                return None
            out.append(stop.segment)
            here, _ = self.other[id(stop.segment), stop.end]
        return out


def _add_entry(owner: _Stop, target: _Stop, kind: int) -> str:
    """Why the entry cannot be written, or nothing. An entry that is there already for the same way is enough."""
    entries = [t for t in owner.segment.turns if t[2] & 1 == owner.end]
    if any((there, index) == (target.key, target.index) for there, index, _ in entries):
        return ""
    if len(entries) >= MOST_ENTRIES:
        return f"more than {MOST_ENTRIES} entries at one end of a road"
    owner.segment.turns.append([target.key, target.index, owner.end | kind])
    return ""


def _place_ban(net: _Net, roads: Sequence[Road], ban: Ban) -> str:
    """Why the ban cannot be written, or nothing."""
    owners = [s for s in net.meet(roads[ban.source], ban.node) if s.arrives]
    node, between = ban.node, []
    for i in ban.via:
        segments = net.along(roads[i], node)
        if segments is None:
            return "a road in between is not in the tiles"
        between += segments
        node = roads[i].end if roads[i].start == node else roads[i].start
    targets = [s for s in net.meet(roads[ban.target], node) if s.leaves]
    if len(owners) != 1 or len(targets) != 1:
        return "a road is not in the tiles, or is a loop"
    if any(s.raw[0x11] & 15 not in (0, INSIDE_JUNCTION & 15) for s in between):
        return "it leads over a roundabout"
    if len(between) > MOST_BETWEEN or sum(s.u16(0x0C) for s in between) > LONGEST_BETWEEN:
        return "the two roads are too far apart"
    reason = _add_entry(owners[0], targets[0], 0)
    if not reason:
        for s in between:
            s.raw[0x11] = INSIDE_JUNCTION
    return reason


def place_rules(tiles: Mapping[Key, StreetTile], grid: TileGrid, roads: Sequence[Road], bans: Iterable[Ban],
                closed: Mapping[int, LonLat], counted: Callable[[Key], bool] = lambda key: True) -> Placed:
    """Write bans between `roads`, the ones the tiles were made from, and the closed nodes into the tiles. Their sizes change, so
    this comes before sectors are given out. An entry names its target by the key of the tile and the index of the segment in it, so that
    a tile can be stored without its neighbours; `streets.link_street_tiles` completes the entries.

    At a closed node there is an entry each way between any two roads that end there. Pedestrian streets need none.

    What is returned is about the tiles that are `counted`: the entries of their segments, and those left out at junctions in them."""
    net = _Net(tiles, grid, roads)
    w, h = grid.steps
    left_out: List[Tuple[str, str]] = []

    def entries() -> int:
        return sum(len(s.turns) for key, street in tiles.items() if counted(key) for s in street.tile.segs)

    def here_counted(point: Point) -> bool:
        return counted((point[0] // w, point[1] // h))

    for node, position in sorted(closed.items()):
        here = [s for s in net.at.get(net.ends.point(node, position), ()) if node in (s.road.start, s.road.end) and not s.road.on_foot]
        reasons = [_add_entry(s, t, PHYSICAL) for s in here for t in here if t.segment is not s.segment]
        if here_counted(net.ends.point(node, position)):
            left_out += [(f"n{node}", reason) for reason in reasons if reason]
    walls = entries()
    for ban in bans:
        reason = _place_ban(net, roads, ban)
        if reason and here_counted(net.point(roads[ban.source], ban.node)):
            left_out.append((f"r{ban.relation}", reason))
    return Placed(entries() - walls, walls, tuple(left_out))
