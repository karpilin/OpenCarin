"""Evidence check: what the scale layers of a disc hold, compared with its streets and measured (docs/carindb/14-osm-disc.md 3.1 and 3.4).

    python evidence/checks/scale_layers.py dataset/GBR_IR_13_14.img roads --stride 100
    python evidence/checks/scale_layers.py dataset/GBR_IR_13_14.img smallest --least 15:3:1.6e6 [--least TYPE:CATEGORY:M2]...

roads     every --stride-th 0x00 tile with the 0x16 and 0x15 tiles over it. A point every STEP metres of the road lines and of the streets is
          compared with what lies within REACH of it. By length it requires, for both layers:
            a line of category 0x68, 0x69 or 0x6A has a street of class 0, 1 or 2 under it, on at least LINES per cent of each category
            a street of class 0 to 2 has such a line, on at least STREETS per cent
            a street of class 3 to 6 with no street of class 0 to 2 near it has one on at most OTHERS per cent
smallest  the smallest area of each category in the far layers, from every block of the disc. The size is the field of the record (S1 +4), that
          of the whole area and not of its part in the tile; names of places, areas with one vertex, do not count. --least, with the
          block type and category in hexadecimal: no area of that kind is smaller, and the smallest is at most a tenth larger.
Exit 0 only if all of that holds.
"""
import argparse
import struct
import sys
from collections import Counter, defaultdict
from math import cos, hypot, radians
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from carin.parser.cf1.tile00 import Tile00  # noqa: E402
from carin.parser.geometry import VERTEX_SHIFT  # noqa: E402
from carin.parser.iso import CarinVolume, K, open_image, to_wgs84  # noqa: E402
from carin.parser.spatial import SpatialIndex  # noqa: E402

LAYER = {0x16: 7, 0x15: 6}                       # block type: its layer in the directory of 0x07
REACH = {0x16: 35, 0x15: 120}                    # metres: a vertex step of these layers is 1.3 and 2.5 m, and their lines are simpler than the streets
STEP, CELL = 50, 250                             # metres between two points that are looked at; side of the cells of Near
LOOK_UP = 4096                                   # CARIN units between the points at which tiles are looked up
LINE_CLASS = {0x68: 0, 0x69: 1, 0x6A: 2}         # category of a line: road class
LINES, STREETS, OTHERS = 99, 99, 2
FAR = (0x15, 0x1C)
KINDS = {0x01: "water", 0x03: "green", 0x05: "built-up", 0x06: "site"}
LARGE = 1 << 30
fails = []


def ok(holds, text):
    print(("PASS " if holds else "FAIL ") + text)
    if not holds:
        fails.append(text)


def records(d):
    """(areas, lines) of a scale layer block: [(category, size in m2, number of different vertices)], [(category, points in CARIN units)]."""
    (s0, n0), (s1, n1), (s2, n2), (s3, n3) = [struct.unpack_from(">HH", d, 8 + 4 * i) for i in range(4)]
    x0, y0 = struct.unpack_from(">2i", d, 0x20)
    shift = struct.unpack_from(">H", d, 50)[0]
    vertices = [(x0 + (u << shift), y0 + (v << shift)) for u, v in struct.iter_unpack(">HH", d[s3:s3 + 4 * n3])]
    groups = [struct.unpack_from(">BBH", d, s0 + 4 * i) for i in range(n0)]
    out = ([], [])
    for kind, start, count, size in ((0, s1, n1, 20), (1, s2, n2, 16)):
        for at in range(start, start + size * count, size):
            category = [code for code, flag, first in groups if flag == kind and first <= at][-1]
            points = vertices[(struct.unpack_from(">H", d, at + 2)[0] - s3) // 4:(struct.unpack_from(">H", d, at + size + 2)[0] - s3) // 4]
            number = struct.unpack_from(">I", d, at + 4)[0]
            out[kind].append((category, points) if kind else (category, number if number < LARGE else LARGE + (number - LARGE) ** 2, len(set(points))))
    return out


def samples(line):
    """(x, y, metres it stands for) along a line in metres."""
    for a, b in zip(line, line[1:]):
        long = hypot(b[0] - a[0], b[1] - a[1])
        n = max(1, round(long / STEP))
        for i in range(n):
            t = (i + 0.5) / n
            yield a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]), long / n


class Near:
    """Which kinds of line come within `reach` metres of a point."""

    def __init__(self, lines, reach):
        self.reach, self.cells = reach, defaultdict(list)
        for kind, line in lines:
            for a, b in zip(line, line[1:]):
                lo, hi = [[int((f(p, q) + side * reach) // CELL) for p, q in zip(a, b)] for f, side in ((min, -1), (max, 1))]
                for i in range(lo[0], hi[0] + 1):
                    for j in range(lo[1], hi[1] + 1):
                        self.cells[i, j].append((kind, a, b))

    def __call__(self, x, y):
        found = set()
        for kind, a, b in self.cells.get((int(x // CELL), int(y // CELL)), ()):
            if kind not in found:
                dx, dy = b[0] - a[0], b[1] - a[1]
                t = ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy or 1)
                t = min(1, max(0, t))
                if hypot(x - a[0] - t * dx, y - a[1] - t * dy) <= self.reach:
                    found.add(kind)
        return found


def streets(tile):
    """[(road class, points in CARIN units)] of a 0x00 tile. The box is the tile's."""
    f = tile.frame
    at = lambda uv: (f.x0 + (uv[0] << VERTEX_SHIFT), f.y0 + (uv[1] << VERTEX_SHIFT))
    return [(s.raw[0x10] & 0x0F, [at(s.a.xy), *(at(struct.unpack_from(">HH", p)) for p in s.shape), at(s.b.xy)]) for s in tile.segs]


def roads(vol, stride):
    index, blocks = SpatialIndex(vol), [b.sector for b in vol.walk() if b.type == 0x00][::stride]
    under, over, others = ({t: Counter() for t in LAYER} for _ in range(3))
    for sector in blocks:
        d = vol.block(sector).payload
        x0, y0, x1, y1 = struct.unpack_from(">4i", d, 0x44)
        east = 111320 * cos(radians(to_wgs84(x0, (y0 + y1) // 2)[1])) / K
        metres = lambda line: [((x - x0) * east, (y - y0) * 111320 / K) for x, y in line]
        wide, high = metres([(x1, y1)])[0]
        ways = [(c, metres(line)) for c, line in streets(Tile00.parse(d, vol.layout, vol.sector_size))]
        for block_type, layer in LAYER.items():
            reach = REACH[block_type]
            inside = lambda x, y: reach < x < wide - reach and reach < y < high - reach        # what lies near is in this tile too
            ids = {index.tile_at_xy(layer, x, y) for x in [*range(x0, x1, LOOK_UP), x1 - 1] for y in [*range(y0, y1, LOOK_UP), y1 - 1]} - {None, 0}
            lines = [(LINE_CLASS[c], metres(line)) for i in ids for c, line in records(vol.block(i >> 8).payload)[1] if c in LINE_CLASS]
            street, drawn = Near(ways, reach), Near(lines, reach)
            for road_class, line in lines:
                for x, y, m in samples(line):
                    if inside(x, y):
                        under[block_type][road_class, road_class in street(x, y)] += m
            for road_class, line in ways:
                for x, y, m in samples(line):
                    if inside(x, y):
                        if road_class <= 2:
                            over[block_type][road_class, road_class in drawn(x, y)] += m
                        elif not street(x, y) & {0, 1, 2}:
                            others[block_type][road_class, bool(drawn(x, y))] += m
    print(f"INFO {len(blocks)} street tiles")
    for block_type in LAYER:
        def share(found, classes):
            yes, no = (sum(m for (c, holds), m in found[block_type].items() if c in classes and holds == want) / 1000 for want in (True, False))
            return yes + no, 100 * yes / (yes + no or 1)
        for category, road_class in LINE_CLASS.items():
            km, per_cent = share(under, (road_class,))
            ok(km > 0 and per_cent >= LINES, f"{block_type:#04x}: {per_cent:.1f} % of {km:.0f} km of category {category:#04x} lie over class {road_class}")
            km, per_cent = share(over, (road_class,))
            ok(km > 0 and per_cent >= STREETS, f"{block_type:#04x}: {per_cent:.1f} % of {km:.0f} km of class {road_class} have a line of category {category:#04x}")
        for road_class in range(3, 7):
            km, per_cent = share(others, (road_class,))
            ok(km > 0 and per_cent <= OTHERS, f"{block_type:#04x}: {per_cent:.2f} % of {km:.0f} km of class {road_class} away from the classes 0 to 2 have a line")


def smallest(vol, least):
    sizes = defaultdict(list)
    for block in list(vol.walk()):
        if block.type in {*FAR, *(t for t, _ in least)}:
            for category, size, vertices in records(vol.block(block.sector).payload)[0]:
                if vertices > 2:
                    sizes[block.type, category].append(size)
    for (block_type, category), found in sorted(sizes.items()):
        print(f"INFO {block_type:#04x} {KINDS.get(category, hex(category))}: {len(found)} parts, smallest {', '.join(f'{m / 1e6:.3f}' for m in sorted(set(found))[:5])} km2")
    for (block_type, category), m2 in least.items():
        found = min(sizes[block_type, category], default=0)
        ok(m2 <= found <= 1.1 * m2, f"{block_type:#04x}: the smallest {KINDS[category]} area has {found / 1e6:.3f} km2, expected {m2 / 1e6:.3f} or up to a tenth more")


def main():
    def limit(text):
        block_type, category, m2 = text.split(":")
        return (int(block_type, 16), int(category, 16)), float(m2)

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("what", choices=("roads", "smallest"))
    ap.add_argument("--stride", type=int, default=1)
    ap.add_argument("--least", type=limit, action="append", default=[], metavar="TYPE:CATEGORY:M2")
    a = ap.parse_args()
    if a.what == "smallest" and not a.least:
        ap.error("smallest needs at least one --least")
    vol = CarinVolume(open_image(a.image))
    vol.calibrate()
    roads(vol, a.stride) if a.what == "roads" else smallest(vol, dict(a.least))
    print("SUMMARY", "FAIL" if fails else "PASS", len(fails), "failed assertions")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
