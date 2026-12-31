"""Evidence check: the speed category of the road classes 4 and 5 (docs/carindb/14-osm-disc.md 3.1).

    python evidence/checks/road_class5.py dataset/GBR_IR_13_14.img --stride 40 [--box 0.011,51.377,0.139,51.458] [--least 100]

Reads section 4 of 0x00 tiles: road class (+0x10 & 0x0F), speed category (+0x0A & 0x1F) and length in metres (+0x0C). Categories up to
SLOW = 5 are those of 20 mph or 30 km/h and less (ROAD-0009). It requires, by length:
  sample  every --stride-th tile of the disc: all of class 5 has a category from 1 to SLOW, less than 0.5 % of class 4 has one
  box     all tiles that touch --box (west, south, east, north in degrees): class 5 has category 5 on at least --least per cent, and no
          class 4 segment has a category from 1 to SLOW
Exit 0 only if both hold.
"""
import argparse
import struct
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from carin.parser.iso import CarinVolume, IsoImage, to_carin  # noqa: E402
from carin.parser.spatial import SpatialIndex  # noqa: E402

SLOW = 5
STEP = 4096                                      # CARIN units between the points at which the tiles of the box are looked up
fails = []


def ok(holds, text):
    print(("PASS " if holds else "FAIL ") + text)
    if not holds:
        fails.append(text)


def metres(vol, sectors):
    """{class: {speed category: metres}} of these tiles."""
    T, out = vol.layout, {4: Counter(), 5: Counter()}
    for sector in sectors:
        d = vol.block(sector).payload
        start, count = struct.unpack_from(">HH", d, T[0x05] + 4 * 4)
        for at in range(start, start + T[0x08] * count, T[0x08]):          # the record that closes the section is not counted
            road_class = d[at + 0x10] & 0x0F
            if road_class in out:
                out[road_class][d[at + 0x0A] & 0x1F] += struct.unpack_from(">H", d, at + 0x0C)[0]
    return out


def slow(found):
    return sum(m for category, m in found.items() if 1 <= category <= SLOW)


def described(found):
    return ", ".join(f"{category}: {m / 1000:.1f}" for category, m in found.most_common())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--stride", type=int, required=True)
    ap.add_argument("--box", type=lambda text: tuple(map(float, text.split(","))))
    ap.add_argument("--least", type=float, default=100, help="per cent of class 5 in the box that must have category 5 (default: 100)")
    a = ap.parse_args()
    vol = CarinVolume(IsoImage(a.image))
    vol.calibrate()
    tiles = [b.sector for b in vol.walk() if b.type == 0x00][::a.stride]
    found = metres(vol, tiles)
    four, five = (sum(found[c].values()) for c in (4, 5))
    print(f"INFO sample of {len(tiles)} tiles, km by speed category: class 4 {described(found[4])}; class 5 {described(found[5])}")
    ok(five > 0 and slow(found[5]) == five, f"sample: {slow(found[5]) / 1000:.1f} of {five / 1000:.1f} km of class 5 have a category from 1 to {SLOW}")
    ok(four > 0 and slow(found[4]) < 0.005 * four, f"sample: {slow(found[4]) / 1000:.1f} of {four / 1000:.1f} km of class 4 have one")
    if a.box:
        index = SpatialIndex(vol)
        (x0, y0), (x1, y1) = to_carin(*a.box[:2]), to_carin(*a.box[2:])
        ids = {index.tile_at_xy(0, x, y) for x in [*range(x0, x1, STEP), x1] for y in [*range(y0, y1, STEP), y1]} - {None, 0}
        found = metres(vol, sorted(i >> 8 for i in ids))
        four, five = (sum(found[c].values()) for c in (4, 5))
        print(f"INFO box, {len(ids)} tiles, km by speed category: class 4 {described(found[4])}; class 5 {described(found[5])}")
        ok(five > 0 and found[5][SLOW] >= a.least / 100 * five, f"box: {found[5][SLOW] / 1000:.1f} of {five / 1000:.1f} km of class 5 have category {SLOW}")
        ok(four > 0 and not slow(found[4]), f"box: {slow(found[4]) / 1000:.1f} of {four / 1000:.1f} km of class 4 have a category from 1 to {SLOW}")
    print("SUMMARY", "FAIL" if fails else "PASS", len(fails), "failed assertions")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
