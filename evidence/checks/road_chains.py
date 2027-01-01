"""Evidence check: how the segments of a road tile hang together at its nodes (docs/carindb/03-road-network.md 6.7).

    python evidence/checks/road_chains.py dataset/GBR_IR_13_14.img [--stride N] [--edge-nodes TYPE:N1,N2,...]...

Reads the bytes of every 0x01, 0x02 and 0x03 tile and of every --stride-th 0x00 tile. A node names its first segment (+4), and each segment the next
one at its start node (+6) and at its end node (+8). It requires, without exception:
  inner nodes  (section 5) the chain holds every segment end at the node once and comes back to the first segment
  edge nodes   (section 6) the chain holds every segment end at the node once and the last one names 0
  order        both run clockwise by the bearing that leaves the node (+0x0E at the start node, +0x0F at the end node): from 0, north, at an inner
               node, and from straight out of the tile at an edge node. A node on a corner may take either side
  edge bit     bit 0x2000 of the node flags (+6) is set at every edge node and at no inner node
  closing      word 0 of the record that closes section 4 is that of the last segment, its start node, in 0x01 to 0x03, and 0 in 0x00
  roundabouts  no segment of junction type 6 (+0x11 bits 0-3) has the form of way (+0x0B bits 0-3) of a motorway or a slip road, 0 to 3 or 8 to 10
--edge-nodes, with the block type in hexadecimal: so many edge nodes of these tiles have one segment, two, three ...
Exit 0 only if all of that holds.
"""
import argparse
import struct
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from carin.parser.geometry import VERTEX_SHIFT  # noqa: E402
from carin.parser.iso import CarinVolume, open_image  # noqa: E402

STREETS, COARSE = 0x00, (0x01, 0x02, 0x03)
SEGMENT = {STREETS: 32, **dict.fromkeys(COARSE, 26)}                 # bytes of a record of section 4
NODE = {5: 8, 6: 16}                                                 # and of sections 5 and 6
EDGE_BIT = 0x2000
ROUNDABOUT, FAST_FORMS = 6, {0, 1, 2, 3, 8, 9, 10}
RULES = {5: "inner nodes", 6: "edge nodes"}


def outward(u, v, wide, high):
    """The bearings (256 to the circle) that point straight out of the tile at a place on its edge: two on a corner."""
    return [bearing for bearing, there in ((192, u == 0), (64, u == wide), (128, v == 0), (0, v == high)) if there]


def chain(first, node, segments):
    """(offsets of the segments in the order of the chain, where it leads after them). It stops at a segment it had already."""
    found, link = [], first
    while link in segments and link not in found and node in segments[link][:2]:
        found.append(link)
        link = segments[link][2 + segments[link][:2].index(node)]
    return found, link


def look_at(data, seen, edges, wrong):
    """Adds to `seen` what was looked at, to `edges` (type, number of segments) of each edge node, and to `wrong` (rule, text)."""
    kind = struct.unpack_from(">H", data, 4)[0]
    size = SEGMENT[kind]
    sections = [struct.unpack_from(">HH", data, 8 + 4 * i) for i in range(7)]
    x0, y0, x1, y1 = struct.unpack_from(">4i", data, 0x44)
    wide, high = (x1 - x0) >> VERTEX_SHIFT, (y1 - y0) >> VERTEX_SHIFT
    at, count = sections[4]
    segments, ends = {}, defaultdict(list)                           # offset: start node, end node, next at each; node: [(segment, bearing)]
    for o in range(at, at + size * count, size):
        a, b, _, next_a, next_b = struct.unpack_from(">5H", data, o)
        segments[o] = (a, b, next_a, next_b)
        ends[a].append((o, data[o + 0x0E]))
        ends[b].append((o, data[o + 0x0F]))
        if data[o + 0x11] & 15 == ROUNDABOUT:
            form = data[o + 0x0B] & 15
            seen["roundabouts"] += 1
            seen[f"roundabouts of form {form}"] += 1
            if form in FAST_FORMS:
                wrong.append(("roundabouts", f"form {form}"))
    closing, last = struct.unpack_from(">H", data, at + size * count)[0], segments[max(segments)][0] if kind != STREETS and segments else 0
    seen["closing"] += 1
    if closing != last:
        wrong.append(("closing", f"{closing:#x}, not {last:#x}"))
    for section, step in NODE.items():
        at, count = sections[section]
        for o in range(at, at + step * count, step):
            u, v, first, flags = struct.unpack_from(">4H", data, o)
            found, link = chain(first, o, segments)
            seen[RULES[section]] += 1
            if not found or sorted(found) != sorted(s for s, _ in ends[o]) or link != (found[0] if section == 5 else 0):
                wrong.append((RULES[section], f"({u}, {v}): {len(found)} of {len(ends[o])} segments, then {link:#x}"))
            if section == 6:
                edges[kind, len(ends[o])] += 1
            bearing = dict(ends[o])
            if len(found) > 1:
                seen["order"] += 1
                starts = [0] if section == 5 else outward(u, v, wide, high)
                turns = [[(bearing[s] - start) % 256 for s in found] for start in starts]
                if not any(t == sorted(t) for t in turns):
                    wrong.append(("order", f"section {section} ({u}, {v}): bearings {[bearing[s] for s in found]}"))
            seen["edge bit"] += 1
            if bool(flags & EDGE_BIT) != (section == 6):
                wrong.append(("edge bit", f"section {section} ({u}, {v}): flags {flags:#06x}"))


def main():
    def numbers(text):
        kind, counts = text.split(":")
        return int(kind, 16), [int(n) for n in counts.split(",")]

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image")
    ap.add_argument("--stride", type=int, default=1)
    ap.add_argument("--edge-nodes", type=numbers, action="append", default=[], metavar="TYPE:N1,N2,...")
    a = ap.parse_args()
    vol = CarinVolume(open_image(a.image))
    vol.calibrate()
    blocks = list(vol.walk())
    tiles = [b for b in blocks if b.type in COARSE] + [b for b in blocks if b.type == STREETS][::a.stride]
    seen, edges, wrong = Counter(), Counter(), defaultdict(list)
    for b in tiles:
        faults = []
        look_at(vol.block(b.sector).payload, seen, edges, faults)
        for rule, text in faults:
            wrong[rule].append(f"{b.type:#04x} at sector {b.sector}: {text}")
    print("INFO", ", ".join(f"{n} tiles {kind:#04x}" for kind, n in sorted(Counter(b.type for b in tiles).items())))
    failed = 0
    for rule in ("inner nodes", "edge nodes", "order", "edge bit", "closing", "roundabouts"):
        holds = seen[rule] > 0 and not wrong[rule]
        failed += not holds
        print("PASS" if holds else "FAIL", f"{rule}: {len(wrong[rule])} of {seen[rule]} break the rule", "; ".join(wrong[rule][:3]))
    print("INFO roundabouts by form of way:", ", ".join(f"{k.rsplit(' ', 1)[1]}: {n}" for k, n in sorted(seen.items()) if " form " in k))
    by_type = {kind: [edges[kind, n] for n in range(1, max((n for k, n in edges if k == kind), default=0) + 1)] for kind in (STREETS, *COARSE)}
    for kind, counts in by_type.items():
        print(f"INFO {kind:#04x}: edge nodes with 1, 2, ... segments: {counts}")
    for kind, counts in a.edge_nodes:
        holds = by_type.get(kind) == counts
        failed += not holds
        print("PASS" if holds else "FAIL", f"{kind:#04x}: edge nodes with 1, 2, ... segments: {by_type.get(kind)}, expected {counts}")
    print("SUMMARY", "FAIL" if failed else "PASS", failed, "failed assertions")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
