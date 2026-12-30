"""CF=1 encoder for the scale-layer blocks 0x14, 0x15, 0x16, 0x1C, 0x1D, 0x1E: the inverse of decoder_14.py.

Unlike the encoders of 0x00 and 0x0E it needs the packed block that the content came from: the field widths, the text
dictionaries and one field that the decoder reads and drops (S1, pass DB-REL >= 20) are not in the decoded bytes.
"""
from __future__ import annotations

import struct
from typing import Dict, List, Tuple

from .constants import (SECTOR, T_PROLOG_141516, T_REC_E4_141516, T_REC_E5_141516, T_REC_S0_141516, T_REC_S1_141516,
                        T_REC_S2_141516)
from .core import BitWriter, Cf1Context, Cf1Error, bits_needed
from .decoder_00 import enc_text
from .decoder_14 import decode_type14_16, s3_record_size


class _Trace(Cf1Context):
    """A decoder context that also keeps what the decoded bytes do not hold: every value read with its width."""

    def __init__(self, **fields):
        super().__init__(**fields)
        self.tokens: List[Tuple[int, int]] = []
        self.after: Dict[int, int] = {}      # block offset -> number of tokens when it was written last
        self.last = 0                        # number of tokens at the last write of a u16
        self.blobs: List[Tuple[int, int]] = []   # per text: tokens before it since that write, index of its dictionary
        self.texts = _Texts(self)

    def g(self, width: int) -> int:
        value = super().g(width)
        self.tokens.append((width, value))
        return value

    def w(self, off: int, val: int) -> None:
        self.after[off] = self.last = len(self.tokens)
        super().w(off, val)


class _Texts(list):
    def __init__(self, trace: _Trace):
        super().__init__()
        self._trace = trace

    def append(self, span) -> None:          # dec_text calls it after start and end, before the dictionary
        t = self._trace
        t.blobs.append((len(t.tokens) - 2 - t.last, len(t.tokens)))
        super().append(span)


def _run(ctx: Cf1Context) -> Cf1Context:
    """Decode with this context, as cf1.decode_ctx does; its type is not looked at."""
    ctx.ptrbits = bits_needed(len(ctx.dst))
    decode_type14_16(ctx)
    return ctx


def encode_type14_16(decoded: bytes, table: dict, dbrel: int, subrel: int = 9, sector_size: int = SECTOR, *,
                     original: bytes) -> bytes:
    """Re-encode a decoded block of type 0x14-0x16 or 0x1C-0x1E (as returned by decode_block) to CF=1 raw bytes.

    `original` is the packed block it came from, header included. Field values may differ from the original's, the
    bounding box and the fields at 0x30-0x33 included.

    Cf1Error is raised for a change of the header (BLOCK_ID, type), of the section descriptor, of the vertex size that
    the field at 0x30 selects or of the decoded length; for a value that the stream cannot carry (odd offset, S3 pointer
    between two vertices, name byte without a text code); for DB-REL <= 23, whose stream ends differently; and whenever
    the result does not decode to `decoded` again. The last check covers what is taken from `original`, such as the
    text ranges, and bytes that no section covers, so no edit is lost silently.

    Verified (tools/unit_emulator/edit_roundtrip.py --repack): an unchanged block comes out bit for bit on CD 21462
    (1,559 of 1,559 blocks). On DVD 21729 it does for 710 of 712 blocks tried; for the other two the disc's encoder did
    not take the longest word of the dictionary, and they decode to the same bytes. Edited 0x16 blocks were drawn by the
    BMW V32 software run in the emulator, not on a unit.
    """
    if not original[6] & 1:
        raise Cf1Error(f"the original is not packed with CF=1 (COMPRESSION_FLAG={original[6]})")
    if dbrel <= 0x17:
        raise Cf1Error(f"only the DB-REL > 23 stream is written, not {dbrel}")
    prologue = table[T_PROLOG_141516]
    if decoded[:6] != original[:6] or decoded[8:32] != original[8:32]:
        raise Cf1Error("the header or the section descriptor differs from the original's")
    if s3_record_size(decoded, table) != s3_record_size(original, table):
        raise Cf1Error("the field at 0x30 selects another vertex size than the original's")
    t = _Trace(table=table, src=original, dst=bytearray(original[7] * sector_size), dbrel=dbrel, subrel=subrel)
    if len(decoded) != len(t.dst):
        raise Cf1Error(f"decoded length {len(decoded)}, the original's is {len(t.dst)}")
    pb = _run(t).ptrbits
    raw4 = original[prologue:prologue + 4]
    out = BitWriter()
    sections = [t.entry(i) for i in range(6)]
    sizes = [table[T_REC_S0_141516], table[T_REC_S1_141516], table[T_REC_S2_141516], s3_record_size(decoded, table),
             table[T_REC_E4_141516], table[T_REC_E5_141516]]
    index_bits = bits_needed(sections[3].count + 1)

    def u16(at: int) -> int:
        return struct.unpack_from(">H", decoded, at)[0]

    def records(i: int) -> List[int]:
        n = sections[i].count
        return [sections[i].off + sizes[i] * k for k in range(n + (i < 3) if n else 0)]

    def put(width: int, value: int) -> None:
        if value < 0 or value >> width:
            raise Cf1Error(f"value {value} does not fit {width} bits")
        out.put(width, value)

    def sized(value: int, width: int, full: int) -> None:
        """A field of the block's own width, or of its full width after a 1 bit."""
        big = bool(value >> width)
        put(1, big)
        put(full if big else width, value)

    def halved(at: int) -> None:
        if u16(at) & 1:
            raise Cf1Error(f"odd offset at {at:#x}")
        put(pb - 1, u16(at) >> 1)

    def head(at: int, width: int) -> None:
        put(pb, u16(at))
        first, rest = divmod(u16(at + 2) - sections[3].off, sizes[3])
        if rest:
            raise Cf1Error(f"record at {at:#x} points between two vertices")
        put(index_bits, first)
        sized(struct.unpack_from(">I", decoded, at + 4)[0], width, 32)

    def text(k: int) -> None:
        start, end = t.texts[k]
        i, words = t.blobs[k][1], []
        if start or end:
            for _ in range(6):
                n = t.tokens[i][1]
                words.append(bytes(v for _, v in t.tokens[i + 1:i + 1 + n]))
                i += 1 + n
            enc_text(out, decoded, start, end, pb, words)
        else:
            enc_text(out, decoded, 0, -1, pb)

    for at in records(0):
        put(7, decoded[at])
        put(1, decoded[at + 1])
        halved(at + 2)
    for at in records(1):
        head(at, raw4[1])
        put(32, struct.unpack_from(">I", decoded, at + 8)[0])
        put(32, struct.unpack_from(">I", decoded, at + 12)[0])
    for at in records(2):
        head(at, raw4[0])
    before = None
    for at in records(3):
        if sizes[3] == 8:
            put(32, struct.unpack_from(">I", decoded, at)[0])
            put(32, struct.unpack_from(">I", decoded, at + 4)[0])
            continue
        for field in (0, 2):
            value = u16(at + field)
            if before is None:
                put(16, value)
                continue
            step = value - u16(before + field)
            if abs(step) >> raw4[2]:
                put(2, 3)
                put(16, value)
            elif step < 0:
                put(2, 2)
                put(raw4[2], -step)
            else:
                put(1, 0)
                put(raw4[2], step)
        before = at
    text(0)
    widths = [v for w, v in t.tokens[t.blobs[0][1]:] if w == 8][:5]      # no other field up to here has 8 bits
    for w in widths:
        put(8, w)
    for at in records(4):
        for k in range(3):
            sized(u16(at + 2 * k), widths[2 + k], 16)
    for at in records(1):
        halved(at + 0x10)
        i = t.after[at + 0x10]               # +0x10 is written in this pass only; the field after it is not stored
        out.put(*t.tokens[i])
        out.put(*t.tokens[i + 1])
    for at in records(2):
        halved(at + 8)
        sized(u16(at + 0x0A), widths[1], 16)
    before = None
    for at in records(5):
        for off, width, size in ((0, pb, 2), (2, 8, 1), (3, 5, 1)):
            value = decoded[at + off:at + off + size]
            same = before is not None and decoded[before + off:before + off + size] == value
            put(1, not same)
            if not same:
                put(width, int.from_bytes(value, "big"))
        before = at
    for at in records(1):
        halved(at + 0x12)
    for at in records(2):
        halved(at + 0x0C)
    later = {t.blobs[k][0]: k for k in range(1, len(t.texts))}
    if len(later) == 2:
        first, second = 1, 2
    else:                                    # one text: after one flag it is the first, after two the second
        first, second = later.get(1), later.get(2)
    for k in (first, second):
        put(1, k is not None)
        if k is not None:
            text(k)
    previous = None
    for at in records(2):
        value = u16(at + 0x0E)
        put(1, value != previous)
        if value != previous:
            put(16, value)
        previous = value
    raw = original[:8] + decoded[8:prologue] + raw4 + out.to_bytes()
    again = _run(Cf1Context(table=table, src=raw, dst=bytearray(len(decoded)), dbrel=dbrel, subrel=subrel)).dst
    again[6:8] = bytes(2)                    # as decode_block returns it
    if again != decoded:
        at = next(i for i, (a, b) in enumerate(zip(again, decoded)) if a != b)
        raise Cf1Error(f"the packed block would not give back the byte at {at:#x}")
    return raw
