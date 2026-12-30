"""cf1.encode_type14_16, the encoder of the scale layers, on a synthetic packed block."""
import struct

import pytest

from carin.parser import cf1
from tests.scale_layer_fixture import SECTOR, TABLE, decode, encode, packed_layer


def test_all_scale_layer_types_are_registered():
    for t, decoder in cf1.DECODERS.items():
        assert (cf1.ENCODERS[t] is cf1.encode_type14_16) == (decoder is cf1.decode_type14_16)
    with pytest.raises(TypeError, match="original"):
        cf1.encode_type14_16(decode(packed_layer()), TABLE, 34, 8, SECTOR)


@pytest.mark.parametrize("unread, last", [(0, 0), (5, 223), (600, 7)])
def test_scale_layer_comes_out_bit_for_bit(unread, last):
    raw = packed_layer(unread=unread, last=last)
    decoded = decode(raw)
    assert b"old town\0mill\0" in decoded
    assert encode(decoded, raw) == raw


@pytest.mark.parametrize("more", [(False, False), (True, False), (False, True), (True, True)])
@pytest.mark.parametrize("wide", [False, True])
def test_every_part_of_a_scale_layer_comes_out_bit_for_bit(wide, more):
    raw = packed_layer(wide=wide, e4=((3, 7, 31), (4, 8, 32), (0, 1, 2)), more=more)
    decoded = decode(raw)
    s4 = 168 if wide else 152
    assert struct.unpack_from(">9H", decoded, s4) == (3, 7, 31, 4, 8, 32, 0, 1, 2)
    assert (b"first more\0" in decoded, b"second\0" in decoded) == more
    if wide:
        assert struct.unpack_from(">2I", decoded, 136 + 8) == (100001, (1 << 32) - 8)
    assert encode(decoded, raw) == raw


def test_no_change_of_a_scale_layer_is_lost_silently():
    """One bit flipped in any byte: the encoder keeps it or refuses it."""
    raw = packed_layer(e4=((3, 7, 31),), more=(True, True))
    decoded = decode(raw)
    kept = set()
    for at in range(300):
        data = bytearray(decoded)
        data[at] ^= 2
        try:
            assert decode(encode(bytes(data), raw)) == bytes(data), at
            kept.add(at)
        except cf1.Cf1Error:
            pass
    assert set(range(0x20, 0x34)) <= kept                       # bounding box and the fields after it
    assert not kept & set(range(0x20)) and max(kept) < 240      # header, descriptor; after the last text


@pytest.mark.parametrize("y", [9000, 230, 217, 216])
def test_scale_layer_edits_survive(y):
    raw = packed_layer()
    data = bytearray(decode(raw).replace(b"old town", b"new city"))
    struct.pack_into(">H", data, 136 + 2, y)                 # steps of up to 4 bits and longer ones, there and back
    struct.pack_into(">I", data, 64 + 4, 1 << 20)            # likewise for the size field of the area
    data[52] = 6
    again = decode(encode(bytes(data), raw))
    assert again == bytes(data)


def test_scale_layer_refuses_what_it_cannot_write():
    raw = packed_layer()
    decoded = decode(raw)
    for at, value, why in ((2, 0x702, "header"), (8, 53, "descriptor"), (64 + 2, 137, "between two vertices"),
                           (52 + 2, 65, "odd offset"), (52, 0x8300, "does not fit 7 bits")):
        data = bytearray(decoded)
        struct.pack_into(">H", data, at, value)
        with pytest.raises(cf1.Cf1Error, match=why):
            encode(bytes(data), raw)
    with pytest.raises(cf1.Cf1Error, match="DB-REL"):
        cf1.encode_type14_16(decoded, TABLE, 23, 8, SECTOR, original=raw)
    at_24 = cf1.decode_block(raw, TABLE, 24, 8, SECTOR)
    assert cf1.encode_type14_16(at_24, TABLE, 24, 8, SECTOR, original=raw).ljust(SECTOR, b"\0") == raw
    with pytest.raises(cf1.Cf1Error, match="length"):
        cf1.encode_type14_16(decoded + bytes(SECTOR), TABLE, 34, 8, SECTOR, original=raw)
    with pytest.raises(cf1.Cf1Error, match="vertex size"):
        encode(decoded[:0x30] + b"\0\0" + decoded[0x32:], raw)
    with pytest.raises(cf1.Cf1Error, match="not packed"):
        encode(decoded, raw[:6] + b"\0" + raw[7:])
    with pytest.raises(cf1.Cf1Error, match="no CF=1 text code"):
        encode(decoded.replace(b"mill", b"mi!l"), raw)


def test_the_sector_size_counts():
    """The same stream, its length counted in 512-byte sectors, as on the DVDs."""
    raw = packed_layer()
    small = raw[:7] + b"\4" + raw[8:]
    decoded = cf1.decode_block(small, TABLE, 34, 8, 512)
    assert decoded == decode(raw)
    assert cf1.encode_type14_16(decoded, TABLE, 34, 8, 512, original=small).ljust(SECTOR, b"\0") == small
    with pytest.raises(cf1.Cf1Error, match="length"):
        cf1.encode_type14_16(decoded, TABLE, 34, 8, 2048, original=small)
