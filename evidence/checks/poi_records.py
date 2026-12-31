"""Evidence check: the points of interest (POIs) of a CD with DB-REL 34: 0x06, 0x0A, 0x0C and 0x10 (docs/carindb/14-osm-disc.md 3.2).

    python evidence/checks/poi_records.py dataset/GBR_IR_13_14.img [--national 240] [--stride 60]

  national  the POI_IDs of the 0x06 records with +0x0E = 1 are exactly those in the category lists of the countries (0x0A section 3 ->
            letters 0x11 -> names 0x10); the field has no other value than 0 and 1. --national is their number
  closing   in every 0x0A and 0x0C block with a section 3, one more record of 12 bytes follows the counted ones: ten zeros, and at +0x0A the
            end of the list of brands before it. That is the end of section 5, or of the closing record where there is no section 5
  side      in every --stride-th 0x10 block, each link of section 4 (BLOCK_ID of a 0x00 tile, offset of a section 4 record, side) of a POI
            with one link names a segment; of the POIs with side 0 or 1 that lie more than CLEAR metres off their segment and beside one of its
            straight pieces, at least 98 % are left (0) or right (1) of it, seen from its start node to its end node. Points nearer
            to the line are not judged, because positions in a tile are steps of 0.8 m; side 2 is counted only

Exit 0 only if all of it holds.
"""
import argparse
import struct
import sys
from collections import Counter, defaultdict
from math import cos, hypot, radians
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from carin.parser.cf1.tile00 import Tile00  # noqa: E402
from carin.parser.iso import CarinVolume, IsoImage, K  # noqa: E402

CLEAR = 1.2                                      # metres
unpack = struct.unpack_from
fails = []


def ok(holds, text):
    print(("PASS " if holds else "FAIL ") + text)
    if not holds:
        fails.append(text)


def section(d, i):
    """(offset, count)"""
    return unpack(">HH", d, 8 + 4 * i)


class Disc:
    def __init__(self, path):
        self.vol = CarinVolume(IsoImage(path))
        self.vol.calibrate()
        self.sectors = defaultdict(list)
        for b in self.vol.walk():
            self.sectors[b.type].append(b.sector)
        self.seen = {}

    def block(self, sector):
        if sector not in self.seen:
            self.seen[sector] = self.vol.block(sector).payload
        return self.seen[sector]

    def ids(self, block_id, offset, count):
        """The POI_IDs below `count` records of a letter tree in 0x11."""
        d = self.block(block_id >> 8)
        for at in range(offset, offset + 12 * count, 12):
            below, _, leaf, start, number = unpack(">IBBHH", d, at)
            if not leaf:
                yield from self.ids(below, start, number)
                continue
            names = self.block(below >> 8)
            for entry in range(start, start + 8 * number, 8):
                yield unpack(">I", names, unpack(">H", names, entry + 6)[0] + 0x1C)[0]


def national(disc, expected):
    flags, flagged = Counter(), set()
    for sector in disc.sectors[0x06]:
        d = disc.vol.block(sector).payload
        start, count = section(d, 0)
        for at in range(start, start + 28 * count, 28):
            flag, poi = unpack(">HI", d, at + 0x0E)
            flags[flag] += 1
            if flag:
                flagged.add(poi)
    listed = set()
    for sector in disc.sectors[0x0A]:
        d = disc.block(sector)
        start, count = section(d, 3)
        for at in range(start, start + 12 * count, 12):
            listed.update(disc.ids(*unpack(">IHH", d, at)))
    ok(set(flags) <= {0, 1}, f"0x06 +0x0E of {sum(flags.values())} records: {dict(sorted(flags.items()))}")
    ok(bool(listed) and flagged == listed, f"{len(flagged)} POIs with the value 1, {len(listed)} in the lists of the countries, {len(flagged & listed)} in both")
    if expected is not None:
        ok(len(listed) == expected, f"{expected} of them expected")


def closing(disc):
    for kind in (0x0A, 0x0C):
        blocks = bad = 0
        for sector in disc.sectors[kind]:
            d = disc.vol.block(sector).payload
            (start, count), (brands, number) = section(d, 3), section(d, 5)
            if not count:
                continue
            blocks += 1
            end = start + 12 * count
            bad += (any(d[end:end + 10]) or unpack(">H", d, end + 10)[0] != (brands + 12 * number if number else end + 12)
                    or (number and brands != end + 12))
        ok(blocks > 0 and not bad, f"0x{kind:02X}: {blocks} of {len(disc.sectors[kind])} blocks have a section 3, {bad} without its closing record")


def side_of(poi, line):
    """(metres to the line, is it on the left, is the nearest point inside a straight piece), all in metres around the POI."""
    best = None
    for (ax, ay), (bx, by) in zip(line, line[1:]):
        dx, dy = bx - ax, by - ay
        square = dx * dx + dy * dy
        along = -(ax * dx + ay * dy) / square if square else 0
        k = max(0, min(1, along))
        away = hypot(ax + k * dx, ay + k * dy)
        if best is None or away < best[0]:
            best = away, dy * ax - dx * ay > 0, 0 < along < 1
    return best


def side(disc, stride):
    links, count, left_right = defaultdict(list), Counter(), Counter()
    for sector in disc.sectors[0x10][::stride]:
        d = disc.vol.block(sector).payload
        start, number = section(d, 1)
        for at in range(start, start + 40 * number, 40):
            x, y, link, how_many = unpack(">iiHH", d, at)
            if how_many == 1:
                tile, segment, which = unpack(">IHH", d, link)
                links[tile].append((segment, x, y, which))
    T = disc.vol.layout
    for tile, found in links.items():
        d = disc.vol.block(tile >> 8).payload
        parsed = Tile00.parse(d, T)
        first = unpack(">H", d, T[0x05] + 4 * 4)[0]
        for segment, x, y, which in found:
            i, rest = divmod(segment - first, T[0x08])
            if rest or not 0 <= i < len(parsed.segs):
                count["no segment"] += 1
                continue
            s, kx, ky = parsed.segs[i], cos(radians(y / K)) * 111320 / K, 111200 / K
            line = [((parsed.frame.x0 + 64 * u - x) * kx, (parsed.frame.y0 + 64 * v - y) * ky)
                    for u, v in (s.a.xy, *(unpack(">HH", e) for e in s.shape), s.b.xy)]
            away, left, beside = side_of((x, y), line)
            count[which] += 1
            if which in (0, 1) and away > CLEAR and beside:
                left_right[which, left] += 1
    right = left_right[0, True] + left_right[1, False]
    judged = sum(left_right.values())
    ok(not count["no segment"], f"side: {sum(count.values())} links to {len(links)} tiles, {count['no segment']} of them name no segment")
    ok(judged > 0 and right >= 0.98 * judged and min(left_right[0, True], left_right[1, False]) > 0.2 * judged,
       f"side: values {dict(count)}; {right} of {judged} judged POIs lie on the side the value says (0: {left_right[0, True]} left, "
       f"{left_right[0, False]} right; 1: {left_right[1, True]} left, {left_right[1, False]} right)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--national", type=int, help="expected number of POIs in the lists of the countries")
    ap.add_argument("--stride", type=int, default=60, help="every so many 0x10 blocks for `side` (default: 60)")
    a = ap.parse_args()
    disc = Disc(a.image)
    print(f"INFO DB-REL {disc.vol.db_rel}, blocks: " + ", ".join(f"0x{t:02X} x {len(disc.sectors[t])}" for t in (0x06, 0x0A, 0x0C, 0x10, 0x11)))
    national(disc, a.national)
    closing(disc)
    side(disc, a.stride)
    print("SUMMARY", "FAIL" if fails else "PASS", len(fails), "failed assertions")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
