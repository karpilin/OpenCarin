"""Evidence check: the form and the class of the slip roads of motorways (docs/carindb/14-osm-disc.md 3.1).

    python evidence/checks/slip_roads.py dataset/GBR_IR_13_14.img --stride 20

Looks at the nodes of every --stride-th 0x00 tile where a motorway carriageway (section 4: class 0 in +0x10 & 0x0F, form of way 0 in +0x0B & 0x0F)
arrives and one leaves, by the one-way bits 4 and 5 of +0x0B. A slip road is a one-way segment of form 1 or 2 at such a node. It requires:
  a slip road of form 1 arrives there, so it leads onto the motorway, and one of form 2 leaves, without exception
  less than half of them are of class 0
Exit 0 only if all of that holds.
"""
import argparse
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from carin.parser.cf1.tile00 import Tile00  # noqa: E402
from carin.parser.iso import CarinVolume, open_image  # noqa: E402

FEWEST = 30                                      # slip roads of each form; fewer prove nothing
ARRIVES, LEAVES = "arrives", "leaves"
WANTED = {1: ARRIVES, 2: LEAVES}


def at_motorways(tile):
    """Counter of (form, ARRIVES or LEAVES, road class) of the slip roads of one tile."""
    nodes, out = defaultdict(list), Counter()
    for s in tile.segs:
        direction = s.raw[0x0B] >> 4 & 3
        if direction in (1, 2):                  # passable from start to end, or only against it
            first, last = (s.a, s.b) if direction == 1 else (s.b, s.a)
            for node, what in ((first, LEAVES), (last, ARRIVES)):
                nodes[id(node)].append((s.raw[0x0B] & 0x0F, what, s.raw[0x10] & 0x0F))
    for met in nodes.values():
        if {(0, ARRIVES, 0), (0, LEAVES, 0)} <= set(met):
            out.update(m for m in met if m[0] in WANTED)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--stride", type=int, required=True)
    a = ap.parse_args()
    vol = CarinVolume(open_image(a.image))
    vol.calibrate()
    sectors = [b.sector for b in vol.walk() if b.type == 0x00][::a.stride]
    found = sum((at_motorways(Tile00.parse(vol.block(s).payload, vol.layout, vol.sector_size)) for s in sectors), Counter())
    failed = 0
    for form, wanted in WANTED.items():
        every = sum(n for (f, _, _), n in found.items() if f == form)
        right = sum(n for (f, what, _), n in found.items() if f == form and what == wanted)
        holds = every >= FEWEST and right == every
        failed += not holds
        print("PASS" if holds else "FAIL", f"{len(sectors)} tiles: {right} of {every} slip roads of form {form}: the road {wanted}, seen from the motorway")
    classes = Counter()
    for (_, _, road_class), n in found.items():
        classes[road_class] += n
    holds = 0 < 2 * classes[0] < sum(classes.values())
    failed += not holds
    print("PASS" if holds else "FAIL", f"less than half are of class 0; number by class: {', '.join(f'{c}: {n}' for c, n in sorted(classes.items()))}")
    print("SUMMARY", "FAIL" if failed else "PASS", failed, "failed assertions")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
