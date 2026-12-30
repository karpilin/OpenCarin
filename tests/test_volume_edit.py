"""volume_edit.pack on synthetic blocks, for discs that count in 512-byte sectors and in 2048-byte sectors."""
import dataclasses
import struct
import zlib

import pytest

from carin.parser import cf1
from carin.parser.cf1.constants import T_DESC_BASE, T_PROLOG_0E, T_REC_S0_0E, T_REC_S1_0E, T_REC_S2_0E
from carin.parser.iso import CarinBlock
from carin.parser.volume_edit import FitError, pack
from tests import scale_layer_fixture as layer
from tests.test_type00_codec import SECTOR_SIZE, TABLES, _tile

TABLE_0E = {T_DESC_BASE: 8, T_PROLOG_0E: 48, T_REC_S0_0E: 8, T_REC_S1_0E: 6, T_REC_S2_0E: 24}


class _Volume:
    db_rel, subrel = 34, 8

    def __init__(self, layout, unit, sectors=b""):
        self.layout, self.sector_size, self.sectors = layout, unit, sectors

    def read_sectors(self, sector, count):
        return self.sectors


def _decode(vol, raw):
    return cf1.decode_block(raw, vol.layout, vol.db_rel, vol.subrel, vol.sector_size)


def _names(unit, usize, length):
    """A decoded 0x0E block as the decoder gives it: 2 records in sections 0 to 2, two names; `length` sectors on the disc."""
    data = bytearray(unit * usize)
    text = 48 + 16 + 12 + 48
    struct.pack_into(">IHBB6H", data, 0, 0x1234 << 8 | length, 0x0E, 5, 6, 48, 2, 64, 2, 76, 2)      # +6, +7: field widths
    struct.pack_into(">HBBHH", data, 48, text, 1, 0, 0, 64)
    struct.pack_into(">HBBHH", data, 56, text + 5, 0x12, 2, text, 70)
    struct.pack_into(">HBB2xHBB", data, 64, 76, 1, 1, 100, 1, 0)
    for i, houses in enumerate(((2, 40, 1, 339), (0x7FFF,) * 4)):
        struct.pack_into(">ii4HIHH", data, 76 + 24 * i, 1000 * i, -7, *houses, 0x777 << 8 | 3, 96 + 2 * i, 3 + i)
    data[text:text + 15] = b"mill\0mill lane\0"
    return bytes(data)


@pytest.mark.parametrize("unit, usize", [(512, 12), (2048, 3)])
def test_street_tile_keeps_its_content(unit, usize):
    vol = _Volume(TABLES[34], unit)
    payload = _tile(34, 3)
    assert len(payload) == 3 * SECTOR_SIZE == unit * usize
    raw = pack(vol, CarinBlock(0x12345, usize, 0x00, 1, usize, b"", payload), payload)
    assert raw[7] == usize and len(raw) == unit * usize
    assert raw[:4] == payload[:4] and _decode(vol, raw) == payload


@pytest.mark.parametrize("unit, usize", [(512, 8), (2048, 2)])
def test_name_block_keeps_its_content_and_its_block_id(unit, usize):
    """The packed block needs one sector and its extent has three: the BLOCK_ID must go on saying three."""
    vol, payload = _Volume(TABLE_0E, unit), _names(unit, usize, 3)
    raw = pack(vol, CarinBlock(0x1234, 3, 0x0E, 1, usize, b"", payload), payload)
    assert raw[7] == usize and len(raw) == 3 * unit and not any(raw[unit:])
    assert struct.unpack_from(">I", raw)[0] == 0x1234 << 8 | 3
    assert _decode(vol, raw) == payload


def test_a_value_that_the_name_block_cannot_carry_is_an_error():
    vol, payload = _Volume(TABLE_0E, 2048), _names(2048, 2, 3)
    block = CarinBlock(0x1234, 3, 0x0E, 1, 2, b"", payload)
    wide = bytearray(payload)
    struct.pack_into(">H", wide, 76 + 22, 1 << 5)           # the block's own width for this field is 5 bits
    with pytest.raises(cf1.Cf1Error, match="does not decode"):
        pack(vol, block, bytes(wide))


@pytest.mark.parametrize("at", [8, 10])
def test_a_section_outside_the_block_is_an_error(at):
    vol, payload = _Volume(TABLE_0E, 512), bytearray(_names(512, 8, 3))
    payload[at] = 0xFF                                      # offset or count of section 0
    with pytest.raises(cf1.Cf1Error, match="inconsistent") as e:
        pack(vol, CarinBlock(0x1234, 3, 0x0E, 1, 8, b"", bytes(payload)), bytes(payload))
    assert isinstance(e.value.__cause__, (struct.error, IndexError))


def test_the_extent_is_the_limit_to_the_byte():
    vol, block = _Volume({}, 512), CarinBlock(9, 1, 0x05, 0, 0, b"", b"")
    assert pack(vol, block, bytes(512)) == bytes(512)
    with pytest.raises(FitError, match="513 bytes do not fit 512"):
        pack(vol, block, bytes(513))


def test_scale_layer_is_packed_with_the_original():
    raw = layer.packed_layer()
    payload = layer.decode(raw)
    vol = _Volume(layer.TABLE, layer.SECTOR, raw)
    block = CarinBlock(7, 1, 0x16, 1, 1, raw, payload)
    assert pack(vol, block, payload) == raw
    assert pack(vol, dataclasses.replace(block, raw=b""), payload) == raw          # a block from walk()
    edited = payload.replace(b"old town", b"new city")
    assert _decode(vol, pack(vol, block, edited)) == edited != payload


@pytest.mark.parametrize("comp", [1, 2])
def test_refused_payloads(comp):
    vol = _Volume(TABLE_0E, 512)
    payload = _names(512, 8, 3)
    block = CarinBlock(0x1234, 3, 0x0E, comp, 8, b"", payload)
    for bad in (payload[:-1], bytes(256 * 512), b""):
        with pytest.raises(FitError, match="whole sectors"):
            pack(vol, block, bad)
    if comp == 1:
        with pytest.raises(FitError, match="no CF=1 encoder"):
            pack(vol, dataclasses.replace(block, type=0x0C), payload)
        with pytest.raises(FitError, match="do not fit"):
            pack(vol, dataclasses.replace(block, length=0), payload)


def test_plain_and_zlib_blocks():
    vol, payload = _Volume({}, 2048), struct.pack(">IHBB", 0x902, 0x05, 0, 0) + bytes(range(200)) + bytes(2 * 2048 - 208)
    assert pack(vol, CarinBlock(9, 2, 0x05, 0, 0, b"", payload), payload) == payload
    raw = pack(vol, CarinBlock(9, 1, 0x05, 2, 2, b"", payload), payload)
    assert raw[7] == 2 and len(raw) == 2048 and zlib.decompressobj().decompress(raw[8:]) == payload[8:]
