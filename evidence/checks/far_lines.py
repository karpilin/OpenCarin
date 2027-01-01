"""Evidence check: the road lines of the far scale layers against the streets of the same disc (docs/carindb/14-osm-disc.md, "The far scales").

    python evidence/checks/far_lines.py dataset/GBR_IR_13_14.img --boxes isles --distance 16:6.9 15:100.3
        [--followed TYPE:A,B,C ...] [--missing TYPE:N ...] [--alone TYPE:N ...] [--length TYPE:PER_CENT ...]

Looks at the sample boxes of BOXES. A piece of a line between two neighbouring vertices is a leg. Where a line is cut at the edge of a layer tile,
the legs on both sides of the cut count as one leg with a bend, if just two meet there. For each layer, with the streets of its classes (CLASSES):
  classes   in and around the boxes the layer has lines of each of these classes and of no other
  vertices  every line vertex that is not on the edge of its tile has a street vertex of its class at it: within half a vertex step of the layer
            and one of the streets, in x and in y. An INFO line counts the middles of the legs that have one, for comparison
  distance  for each leg that crosses a box there is a way in the streets of its class from the street vertex at its one end to that at the other.
            That is the shortest one or, when another leg has a part of it, the shortest of the ways that no other leg has, if it stays within
            METRES. No vertex of a way is more than METRES away from its leg, and the farthest, rounded up to a tenth of a metre, is as far as that
  followed  of the metres of the streets in the boxes so many per cent, rounded down to a tenth, lie on such ways: roads, slip roads, roundabouts
  missing   junctions, nodes of a street tile inside it where three or more street ends of the classes meet, without a line vertex at them
  alone     ends of lines at whose place no other line of these classes has a vertex, in this tile or the next, nor the same line another one
  length    of the lines in the boxes, in per cent of that of the streets, rounded to a tenth
TYPE is the block type in hexadecimal. Exit 0 only if the first three hold in every layer that has a --distance, and the other options are met.
"""
import argparse
import heapq
import struct
import sys
from collections import Counter, defaultdict
from math import ceil, cos, floor, hypot, radians
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[2]), str(Path(__file__).resolve().parent)]
from scale_layers import LINE_CLASS, LOOK_UP, records  # noqa: E402

from carin.parser.geometry import VERTEX_SHIFT  # noqa: E402
from carin.parser.iso import CarinVolume, K, open_image, to_carin, to_wgs84  # noqa: E402
from carin.parser.spatial import SpatialIndex  # noqa: E402

LAYER = {0x16: 7, 0x15: 6, 0x1C: 9, 0x14: 5, 0x1D: 10}                                        # block type: its layer in the directory of 0x07
CLASSES = {0x16: (0, 1, 2), 0x15: (0, 1, 2), 0x1C: (0, 1), 0x14: (0,), 0x1D: (0,)}            # and the road classes it has lines of
BOXES = {                                                                                    # west, south, east, north
    "isles": {"Chislehurst": (0.011, 51.377, 0.139, 51.458), "Kidbrooke": (-0.034, 51.458, 0.082, 51.496), "Swanley": (0.139, 51.354, 0.255, 51.426),
              "Maidstone": (0.45, 51.22, 0.62, 51.33), "Harlow": (0.05, 51.70, 0.22, 51.81), "Crawley": (-0.28, 51.06, -0.11, 51.17),
              "Watford": (-0.45, 51.60, -0.30, 51.71), "Cardiff": (-3.40, 51.45, -3.10, 51.60), "Leeds": (-1.65, 53.68, -1.40, 53.83),
              "Glasgow": (-4.25, 55.75, -4.00, 55.90), "Dublin": (-6.45, 53.25, -6.25, 53.42)},
    "continent": {"Cologne": (6.85, 50.85, 7.10, 51.00), "Lyon": (4.75, 45.65, 5.00, 45.85), "Utrecht": (5.00, 52.00, 5.25, 52.15),
                  "Bologna": (11.20, 44.42, 11.45, 44.58), "Madrid": (-3.85, 40.30, -3.60, 40.50)},
}
AROUND = (0.3, 0.2)                              # degrees round a box in which ways are followed
SEGMENT, EDGE_NODE = 32, 16                      # bytes of a record of section 4 and of section 6
MIDDLE = 8                                       # a leg whose middle is looked at has at least so many vertex steps
DETOUR = (3, 500)                                # a way is given up when it is longer than so many times its leg and so many metres more
SLIPS, ROUNDS = (1, 2, 3, 8, 9, 10), (2, 5, 6)   # forms of way of a slip road, junction types of a roundabout
KINDS = ("road", "slip road", "roundabout")
fails = []


def ok(holds, text):
    print(("PASS " if holds else "FAIL ") + text)
    if not holds:
        fails.append(text)


def street_segments(d, sector):
    """[(road class, kind, points in CARIN units, node at the start, node at the end)] of a 0x00 tile. A node on the edge of the tile is None."""
    at = [struct.unpack_from(">HH", d, 8 + 4 * s) for s in range(7)]
    x0, y0 = struct.unpack_from(">2i", d, 0x44)
    place = lambda o: tuple(a + (w << VERTEX_SHIFT) for a, w in zip((x0, y0), struct.unpack_from(">HH", d, o)))
    edge = range(at[6][0], at[6][0] + EDGE_NODE * at[6][1])
    first, count = at[4]
    out = []
    for o in range(first, first + SEGMENT * count, SEGMENT):
        a, b, shape = struct.unpack_from(">3H", d, o)
        kind = "roundabout" if d[o + 0x11] & 15 in ROUNDS else "slip road" if d[o + 0x0B] & 15 in SLIPS else "road"
        points = [place(a), *(place(p) for p in range(shape, struct.unpack_from(">H", d, o + SEGMENT + 4)[0], 6)), place(b)]
        out.append((d[o + 0x10] & 15, kind, points, *(None if n in edge else (sector, n) for n in (a, b))))
    return out


def layer_tile(d):
    """(box, vertex step, [(road class, points)]) of a scale layer block, with the lines that are roads."""
    step = 1 << struct.unpack_from(">H", d, 50)[0]
    return struct.unpack_from(">4i", d, 0x20), step, [(LINE_CLASS[c], points) for c, points in records(d)[1] if c in LINE_CLASS]


def on_edge(p, box):
    return p[0] in (box[0], box[2]) or p[1] in (box[1], box[3])


def inside(p, box):
    return box[0] <= p[0] < box[2] and box[1] <= p[1] < box[3]


def part_in(a, b, box):
    """The share of the line from a to b that lies in the box."""
    enter, leave = 0.0, 1.0
    for k in (0, 1):
        d = b[k] - a[k]
        if d == 0:
            if not box[k] <= a[k] <= box[k + 2]:
                return 0.0
            continue
        near, far = sorted(((box[k] - a[k]) / d, (box[k + 2] - a[k]) / d))
        enter, leave = max(enter, near), min(leave, far)
    return max(0.0, leave - enter)


class Places:
    """Points by place, to find those within `reach` of another in x and in y."""

    def __init__(self, reach):
        self.reach, self.cells = reach, defaultdict(set)

    def add(self, p):
        self.cells[p[0] // self.reach, p[1] // self.reach].add(p)

    def near(self, p):
        i, j = p[0] // self.reach, p[1] // self.reach
        return [q for x in (i - 1, i, i + 1) for y in (j - 1, j, j + 1) for q in self.cells.get((x, y), ())
                if abs(q[0] - p[0]) <= self.reach and abs(q[1] - p[1]) <= self.reach]


def legs(tiles, classes):
    """([(road class, points)], the same of those left open): the legs of the lines. One that is cut at tile edges has the places of the cuts between its ends."""
    whole, cut, left = [], defaultdict(list), []
    for box, _, lines in tiles:
        for road_class, points in lines:
            for a, b in zip(points, points[1:]):
                if road_class not in classes or a == b:
                    continue
                ends = [(road_class, p, on_edge(p, box)) for p in (a, b)]
                if any(e[2] for e in ends):
                    cut[ends[0]].append(ends[1])
                    cut[ends[1]].append(ends[0])
                else:
                    whole.append((road_class, [a, b]))
    for start in [e for e in cut if not e[2]]:
        for here in cut[start]:
            before, points = start, [start[1], here[1]]
            while here[2] and len(cut[here]) == 2:
                one, other = cut[here]
                before, here = here, other if one == before else one
                points.append(here[1])
            if here[2]:
                left.append((start[0], points))
            elif points[0] < points[-1]:                                     # it is met from both ends
                whole.append((start[0], points))
    return whole, left


def pieces(road_class, points):
    """The names of the pieces of a way."""
    return [(road_class, min(p, q), max(p, q)) for p, q in zip(points, points[1:]) if p != q]


class Streets:
    """The streets of some classes round a box: their vertices, and the ways along them."""

    def __init__(self, segments, classes, scale, reach):
        self.scale = scale
        self.places = {c: Places(reach) for c in classes}
        self.links = {c: defaultdict(dict) for c in classes}
        self.pieces = {}                                                     # (class, end, end): kind
        ends, where = Counter(), {}
        for road_class, kind, points, a, b in segments:
            if road_class not in classes:
                continue
            for node, p in ((a, points[0]), (b, points[-1])):
                if node:
                    ends[node] += 1
                    where[node] = p
            for p in points:
                self.places[road_class].add(p)
            for p, q in zip(points, points[1:]):
                if p != q:
                    self.links[road_class][p][q] = self.links[road_class][q][p] = self.metres(p, q)
                    self.pieces[road_class, min(p, q), max(p, q)] = kind
        self.junctions = [where[node] for node, n in ends.items() if n > 2]

    def metres(self, p, q):
        return hypot((q[0] - p[0]) * self.scale[0], (q[1] - p[1]) * self.scale[1])

    def vertex(self, road_class, p):
        """The nearest vertex of a street of the class within reach of p, or None."""
        return min(self.places[road_class].near(p), key=lambda q: (self.metres(p, q), q), default=None)

    def way(self, road_class, a, b, most, taken=()):
        """The vertices of the shortest way from a to b that has no piece in `taken`, or None if it is longer than `most` metres."""
        links, best, before, heap = self.links[road_class], {a: 0.0}, {}, [(0.0, a)]
        while heap:
            far, p = heapq.heappop(heap)
            if p == b:
                out = [b]
                while out[-1] != a:
                    out.append(before[out[-1]])
                return out
            if far > best[p]:
                continue
            for q, long in links[p].items():
                if far + long < best.get(q, most) and (road_class, min(p, q), max(p, q)) not in taken:
                    best[q], before[q] = far + long, p
                    heapq.heappush(heap, (far + long, q))
        return None

    def off(self, p, a, b):
        """Metres from p to the line from a to b."""
        dx, dy, px, py = ((q[k] - a[k]) * self.scale[k] for q in (b, p) for k in (0, 1))
        t = min(1, max(0, (px * dx + py * dy) / (dx * dx + dy * dy or 1)))
        return hypot(px - t * dx, py - t * dy)


def look_at(box, segments, tiles, classes, most):
    """(counts, [metres between a leg and its way], {kind: [metres in the box, metres of them followed]}) of one layer in one box, in CARIN units."""
    north = 111320 / K
    streets = Streets(segments, classes, (north * cos(radians(to_wgs84(box[0], (box[1] + box[3]) // 2)[1])), north), tiles[0][1] // 2 + (1 << VERTEX_SHIFT))
    seen, drawn, here = Counter(), Places(streets.places[classes[0]].reach), Counter()
    for tile, _, lines in tiles:
        for road_class, points in lines:
            seen["class", road_class] += 1
            if road_class in classes:
                seen["metres"] += sum(part_in(a, b, box) * streets.metres(a, b) for a, b in zip(points, points[1:]))
            for before, p in zip([None, *points], points) if road_class in classes else ():
                drawn.add(p)
                here[p] += p != before
                if inside(p, box):
                    what = "cut" if on_edge(p, tile) else "ends" if p in (points[0], points[-1]) else "inner"
                    seen[what] += 1
                    seen[what, "off"] += streets.vertex(road_class, p) is None
    for _, _, lines in tiles:
        for p in (p for road_class, points in lines if road_class in classes for p in (points[0], points[-1]) if inside(p, box)):
            seen["all ends"] += 1
            seen["all ends", "off"] += here[p] < 2
    for p in streets.junctions:
        if inside(p, box):
            seen["junctions"] += 1
            seen["junctions", "off"] += not drawn.near(p)
    found, taken = [], set()
    whole, left = legs(tiles, classes)
    crosses = lambda points: any(part_in(a, b, box) for a, b in zip(points, points[1:]))
    length = lambda points: sum(map(streets.metres, points, points[1:]))
    seen["left open"] = sum(crosses(points) for _, points in left)
    for road_class, points in sorted(whole, key=lambda leg: (length(leg[1]), leg)):
        if not crosses(points):
            continue
        a, b = points[0], points[-1]
        seen["legs"] += 1
        if len(points) == 2 and inside(a, box) and inside(b, box) and max(abs(b[0] - a[0]), abs(b[1] - a[1])) >= MIDDLE * tiles[0][1]:
            seen["middles"] += 1
            seen["middles", "off"] += streets.vertex(road_class, ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)) is None
        ends = [streets.vertex(road_class, p) for p in (a, b)]
        far = lambda way: max(min(streets.off(p, c, d) for c, d in zip(points, points[1:])) for p in way)
        limit = DETOUR[0] * length(points) + DETOUR[1]
        way = streets.way(road_class, *ends, limit) if None not in ends else None
        if way is None:
            seen["legs", "off"] += 1
            continue
        if not taken.isdisjoint(pieces(road_class, way)):
            other = streets.way(road_class, *ends, limit, taken)
            way = other if other and far(other) <= most else way
        found.append(far(way))
        taken.update(pieces(road_class, way))
    metres = {kind: [0.0, 0.0] for kind in KINDS}
    for piece, kind in streets.pieces.items():
        long = part_in(piece[1], piece[2], box) * streets.metres(piece[1], piece[2])
        metres[kind][0] += long
        metres[kind][1] += long * (piece in taken)
    return seen, found, metres


def measure(vol, boxes, distance):
    """{block type: (counts, distances, metres)} over the boxes, for the layers that have a distance."""
    index, units = SpatialIndex(vol), lambda w, s, e, n: (*to_carin(w, s), *to_carin(e, n))
    out = {t: (Counter(), [], {kind: [0.0, 0.0] for kind in KINDS}) for t in LAYER if t in distance}
    tiles = {}

    def over(layer, area, read):
        """What `read` makes of each tile of the layer over the area."""
        x0, y0, x1, y1 = area
        ids = {index.tile_at_xy(layer, x, y) for x in [*range(x0, x1, LOOK_UP), x1] for y in [*range(y0, y1, LOOK_UP), y1]} - {None, 0}
        for i in sorted(ids):
            if i not in tiles:
                tiles[i] = read(vol.block(i >> 8).payload, i)
        return [tiles[i] for i in sorted(ids)]

    for name, (w, s, e, n) in boxes.items():
        area = units(w - AROUND[0], s - AROUND[1], e + AROUND[0], n + AROUND[1])
        segments = [segment for tile in over(0, area, lambda d, i: [g for g in street_segments(d, i) if g[0] <= 2]) for segment in tile]
        for block_type, (seen, found, metres) in out.items():
            one = look_at(units(w, s, e, n), segments, over(LAYER[block_type], area, lambda d, _: layer_tile(d)), CLASSES[block_type], distance[block_type])
            seen.update(one[0])
            found += one[1]
            for kind in KINDS:
                metres[kind] = [a + b for a, b in zip(metres[kind], one[2][kind])]
            if one[1]:
                print(f"INFO {name} {block_type:#04x}: {one[0]['legs']} legs, farthest {max(one[1]):.1f} m")
    return out


def judge(block_type, seen, found, metres, distance, followed=None, missing=None, alone=None, length=None):
    name = f"{block_type:#04x}:"
    found = sorted(found) or [0.0]
    there = tuple(c for c in range(3) if seen["class", c])
    ok(there == CLASSES[block_type], f"{name} lines of the road classes {there}, expected {CLASSES[block_type]}")
    for what in ("inner", "ends"):
        ok(seen[what] and not seen[what, "off"], f"{name} {seen[what] - seen[what, 'off']} of {seen[what]} {'inner vertices' if what == 'inner' else 'ends'} of lines are at a street vertex")
    print(f"INFO {name} {seen['middles'] - seen['middles', 'off']} of {seen['middles']} middles of legs are; {seen['cut']} vertices on a tile edge and {seen['left open']} legs cut there left out")
    ok(seen["legs"] and not seen["legs", "off"], f"{name} {seen['legs'] - seen['legs', 'off']} of {seen['legs']} legs have a way in the streets")
    half, most = (found[int(share * (len(found) - 1))] for share in (0.5, 0.95))
    ok(ceil(10 * found[-1]) == round(10 * distance), f"{name} the ways are up to {found[-1]:.2f} m from their legs, expected {distance} (half of them up to {half:.1f}, 95 % up to {most:.1f})")
    shares = [floor(1000 * metres[kind][1] / metres[kind][0]) / 10 if metres[kind][0] else None for kind in KINDS]
    text = f"{name} followed: " + ", ".join(f"{share} % of {metres[kind][0] / 1000:.1f} km of {kind}s" for kind, share in zip(KINDS, shares))
    print(f"INFO {text}") if followed is None else ok(shares == followed, f"{text}, expected {followed}")
    share = round(100 * seen["metres"] / (sum(metres[kind][0] for kind in KINDS) or 1), 1)
    text = f"{name} the lines are {seen['metres'] / 1000:.1f} km long, {share} % of the streets"
    print(f"INFO {text}") if length is None else ok(share == length, f"{text}, expected {length}")
    for what, count, text in (("junctions", missing, "junctions have no vertex of a line"), ("all ends", alone, "ends of lines are at no other line")):
        text = f"{name} {seen[what, 'off']} of {seen[what]} {text}"
        print(f"INFO {text}") if count is None else ok(seen[what] and seen[what, "off"] == count, f"{text}, expected {count}")


def main():
    def pair(read):
        def parse(text):
            block_type, value = text.split(":")
            if int(block_type, 16) not in LAYER:
                raise ValueError
            return int(block_type, 16), read(value)
        return parse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--boxes", nargs="+", choices=sorted(BOXES), required=True)
    ap.add_argument("--distance", type=pair(float), nargs="+", action="extend", required=True, metavar="TYPE:METRES")
    ap.add_argument("--followed", type=pair(lambda text: [float(v) for v in text.split(",")]), nargs="+", action="extend", default=[], metavar="TYPE:A,B,C")
    ap.add_argument("--missing", type=pair(int), nargs="+", action="extend", default=[], metavar="TYPE:N")
    ap.add_argument("--alone", type=pair(int), nargs="+", action="extend", default=[], metavar="TYPE:N")
    ap.add_argument("--length", type=pair(float), nargs="+", action="extend", default=[], metavar="TYPE:PER_CENT")
    a = ap.parse_args()
    vol = CarinVolume(open_image(a.image))
    vol.calibrate()
    distance, *others = (dict(given) for given in (a.distance, a.followed, a.missing, a.alone, a.length))
    if any(set(given) - set(distance) for given in others):
        ap.error("a layer without --distance is not looked at")
    for block_type, (seen, found, metres) in measure(vol, {name: box for group in a.boxes for name, box in BOXES[group].items()}, distance).items():
        judge(block_type, seen, found, metres, distance[block_type], *(given.get(block_type) for given in others))
    print("SUMMARY", "FAIL" if fails else "PASS", len(fails), "failed assertions")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
