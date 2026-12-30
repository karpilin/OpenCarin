"""A packed (CF=1) scale layer block built field by field, for the tests of its encoder and of the tools that edit it."""
import struct

from carin.parser import cf1
from carin.parser.cf1.core import BitWriter, bits_needed
from carin.parser.cf1.decoder_00 import enc_text

SECTOR = 2048
TABLE = {0x05: 8, 0x15: 6, 0x3A: 20, 0x3B: 4, 0x3C: 16, 0x3D: 52, 0x3F: 24, 0x59: 4}
NAMES = b"old town\0mill\0"
E4_WIDTHS = (2, 3, 5)


def packed_layer(step_bits=4, unread=5, wide=False, e4=(), more=(False, False), last=0):
    """A packed 0x16 block written field by field from the description in decoder_14.py: one area with two names, one
    line, four vertices. `unread` is the value the decoder reads and does not keep, `last` the last field, `wide` takes vertices of 8 bytes, `e4`
    holds triples for section 4, `more` says which of the two additional texts there are."""
    s0, s1, s2, s3 = 52, 64, 104, 136
    s4 = s3 + (32 if wide else 16)
    e5 = s4 + 6 * len(e4) + 2 * (len(e4) % 2)
    text = e5 + 8
    pb = bits_needed(SECTOR)
    head = struct.pack(">IHBB", 0x701, 0x16, 1, 1) + struct.pack(
        ">12H", s0, 2, s1, 1, s2, 1, s3, 4, s4 if e4 else 0, len(e4), e5, 2) + struct.pack(">4iHH", 0, 0, 1 << 19, 1 << 18, not wide, 6)
    bw = BitWriter()
    put = bw.put
    for category, line, at in ((3, 0, s1), (0x66, 1, s2), (0, 0, s2 + 16)):
        put(7, category), put(1, line), put(pb - 1, at >> 1)
    index = bits_needed(5)
    for name, first, size, x in ((text, 0, 9, 1000), (0, 3, 0, 0)):
        put(pb, name), put(index, first), put(1, 0), put(6, size), put(32, x), put(32, x)
    for name, first in ((text + 9, 3), (0, 4)):
        put(pb, name), put(index, first)
        put(1, first == 3), put(32 if first == 3 else 4, 70000 * (first == 3))
    if wide:
        for k in range(4):
            put(32, 100000 + k), put(32, (1 << 32) - 7 * k - 1)
    else:
        put(16, 100), put(16, 200)
        for sign, dx, dy in ((0, 5, 7), (1, 3, 2), (0, 0, 15)):
            for d in (dx, dy):
                put(1, sign and d > 0)
                if sign and d > 0:
                    put(1, 0)
                put(step_bits, d)
    enc_text(bw, bytes(text) + NAMES, text, text + len(NAMES) - 1, pb, [b"l"])
    for width in (3, 4, *E4_WIDTHS):
        put(8, width)
    for triple in e4:
        for value, width in zip(triple, E4_WIDTHS):
            big = value >> width > 0
            put(1, big), put(16 if big else width, value)
    for _ in range(2):                       # S1 +0x10 and the field that is not kept
        put(pb - 1, 0), put(1, unread > 7), put(16 if unread > 7 else 3, unread)
    for _ in range(2):                       # S2 +8, +0x0a
        put(pb - 1, 0), put(1, 0), put(4, 11)
    put(1, 1), put(pb, text), put(1, 1), put(8, 1), put(1, 1), put(5, 2)
    put(1, 1), put(pb, text + 9), put(1, 0), put(1, 1), put(5, 3)
    put(pb - 1, e5 >> 1), put(pb - 1, (e5 + 8) >> 1)
    put(pb - 1, (e5 + 4) >> 1), put(pb - 1, (e5 + 8) >> 1)
    at = text + len(NAMES)
    for there, words in zip(more, (b"first more\0", b"second\0")):
        put(1, there)
        if there:
            enc_text(bw, bytes(at) + words, at, at + len(words) - 1, pb, [b"e", b"s"])
            at += len(words)
    put(1, 1), put(16, 223), put(1, last != 223)
    if last != 223:
        put(16, last)
    return (head + bytes((4, 6, step_bits, 0)) + bw.to_bytes()).ljust(SECTOR, b"\0")


def decode(raw):
    return cf1.decode_block(raw, TABLE, 34, 8, SECTOR)


def encode(decoded, raw):
    return cf1.encode_type14_16(decoded, TABLE, 34, 8, SECTOR, original=raw).ljust(SECTOR, b"\0")
