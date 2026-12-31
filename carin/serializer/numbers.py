"""House numbers as the disc stores them: block 0x04 beside a street tile, and the ranges in the links of the street list 0x0E.

A 0x04 block has one record of 10 bytes per segment of section 4 of its street tile, in the same order (03-road-network.md 6.4):

    u16 at the start on the left, start right, end left, end right, scheme

Left and right are seen from the start node to the end node. A side without numbers has NO_NUMBER at both ends. Run in the
emulator, the V32 software takes a number that lies between the two ends of a side; it does not look closer where on the segment
the house is.

    rows = [(1, 2, 87, 84, BY_SIDE), NOTHING, ...]     # one per segment, in the order of the tile
    block_id = db.reserve(NUMBERS, number_block_size(len(rows)))     # behind the last street tile, only for tiles with a number
    tile.prolog = numbered_header(tile.prolog, block_id)             # before the tile is built; and +0x1D bit 0 of the segments
    db.fill(block_id, number_block(tile_id, rows))
    link = link._replace(numbers=envelope(rows[i:i + link.count]))   # carin.serializer.search.Link

Without the two header fields the software accepts a number and leads to another place of the street, without a message (run in the
emulator).
"""
from __future__ import annotations

import struct
from typing import Sequence, Tuple

NUMBERS = 0x04
NO_NUMBER = 0x7FFF
EMPTY, MIXED, BY_SIDE = 0, 1, 2          # scheme: no numbers; odd and even on a side; every side has only odd or only even ones
HEADER, RECORD = 16, 10
BLOCK_AT, FLAGS_AT = 0x54, 0x70          # street tile header: BLOCK_ID of the 0x04 block; a word that says whether there is one
HAS_BLOCK = 0x01010000                   # 0x00010000 on tiles without

Range = Tuple[int, int, int, int]         # lowest and highest even, lowest and highest odd number
Row = Tuple[int, int, int, int, int]      # a record, as above; any sequence of the five values will do, a named tuple too
NOTHING: Row = (NO_NUMBER, NO_NUMBER, NO_NUMBER, NO_NUMBER, EMPTY)


def _check(row: Row) -> None:
    *numbers, scheme = row
    sides = tuple(zip(numbers[:2], numbers[2:]))
    if scheme not in (EMPTY, MIXED, BY_SIDE) or not all(0 < n <= NO_NUMBER for n in numbers):
        raise ValueError(f"{tuple(row)}: numbers go from 1 to {NO_NUMBER - 1}, schemes from 0 to 2")
    if any((a == NO_NUMBER) != (b == NO_NUMBER) for a, b in sides):
        raise ValueError(f"{tuple(row)}: a side has a number at both ends or at none")
    if (scheme == EMPTY) != all(a == NO_NUMBER for a, _ in sides):
        raise ValueError(f"{tuple(row)}: scheme 0 goes with a segment without numbers, and only with it")
    if scheme == BY_SIDE and any((a - b) % 2 for a, b in sides):
        raise ValueError(f"{tuple(row)}: in scheme 2 a side has only odd or only even numbers")


def number_block_size(segments: int) -> int:
    return HEADER + RECORD * segments


def number_block(tile_id: int, rows: Sequence[Row]) -> bytes:
    """Block 0x04 of the street tile with BLOCK_ID `tile_id`, with a row for every one of its segments."""
    for row in rows:
        _check(row)
    head = struct.pack(">IHBBHHI", 0, NUMBERS, 0, 0, HEADER, len(rows), tile_id)
    return head + b"".join(struct.pack(">5H", *row) for row in rows)


def numbered_header(prolog: bytes, block_id: int) -> bytes:
    """The header of a street tile that has the 0x04 block `block_id`. Its size does not change."""
    out = bytearray(prolog)
    struct.pack_into(">I", out, BLOCK_AT, block_id)
    struct.pack_into(">I", out, FLAGS_AT, HAS_BLOCK)
    return bytes(out)


def envelope(rows: Sequence[Row]) -> Range:
    """Lowest and highest even number, lowest and highest odd number of a run of segments: the ranges of a link in 0x0E.
    A side of scheme 1 counts with all numbers between its ends."""
    found = {0: [], 1: []}
    for row in rows:
        for a, b in ((row[0], row[2]), (row[1], row[3])):
            if a == NO_NUMBER:
                continue
            low, high = sorted((a, b))
            for n in {low, high} | ({low + 1, high - 1} if row[4] == MIXED and low < high else set()):
                found[n % 2].append(n)
    return tuple(n for parity in (0, 1) for n in ((min(found[parity]), max(found[parity])) if found[parity] else (NO_NUMBER,) * 2))
