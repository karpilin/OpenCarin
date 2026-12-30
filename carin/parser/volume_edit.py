"""Write edited blocks back into a disc image, in place.

A block keeps its sectors: the re-encoded bytes must fit the extent the BLOCK_ID names (its low byte is
the length in sectors, repeated in every reference), the rest is zero padding. Nothing is moved.
The caller passes the path of a *copy* of the image; the original is never opened for writing here.
"""
from __future__ import annotations

import struct
import zlib

from . import cf1
from .iso import CARIN_WINDOW, CarinBlock, CarinVolume, IsoImage


class FitError(Exception):
    """The re-encoded block does not fit its sectors."""


def pack(vol: CarinVolume, blk: CarinBlock, payload: bytes) -> bytes:
    """Raw bytes of a block (header included) for a decoded `payload`, same compression as the original, padded to its extent.

    A CF=1 block is decoded again and Cf1Error is raised when that does not give `payload` (bytes 6 and 7 aside, where
    decode_block leaves field widths): encode_type0E cuts a value that is too large for its field without an error.
    A section descriptor that points outside the block is a Cf1Error too.
    """
    room = blk.length * vol.sector_size
    if blk.comp and (len(payload) % vol.sector_size or not 1 <= len(payload) // vol.sector_size <= 255):
        raise FitError(f"block {blk.sector:#x}: decoded length {len(payload)} is not 1..255 whole sectors")
    if blk.comp == 0:
        raw = payload
    elif blk.comp == 2:
        # header +7 is the decoded size in sectors (every zlib block on the disc: usize * 512 == len(payload))
        raw = payload[:7] + bytes([len(payload) // vol.sector_size]) + zlib.compress(payload[8:], 9)
    elif blk.comp & 1:
        enc = cf1.ENCODERS.get(blk.type)
        if enc is None:
            raise FitError(f"no CF=1 encoder for BLOCK_TYPE {blk.type:#04x}")
        more = {}
        if enc is cf1.encode_type14_16:
            more["original"] = blk.raw or vol.read_sectors(blk.sector, blk.length)      # walk() yields blocks without raw
        try:
            raw = enc(payload, vol.layout, vol.db_rel, vol.subrel, vol.sector_size, **more)
            # encode_type0E writes the length it needs into the BLOCK_ID; the block keeps its extent, and so its BLOCK_ID
            raw = bytes(payload[:4]) + raw[4:]
            again = cf1.decode_block(raw, vol.layout, vol.db_rel, vol.subrel, vol.sector_size)
        except (struct.error, IndexError) as e:
            raise cf1.Cf1Error(f"block {blk.sector:#x} (type {blk.type:#04x}): the payload is inconsistent: {e}") from e
        if again[:6] != payload[:6] or again[8:] != payload[8:]:
            raise cf1.Cf1Error(f"block {blk.sector:#x} (type {blk.type:#04x}): the packed block does not decode to the payload")
    else:
        raise FitError(f"unknown COMPRESSION_FLAG {blk.comp}")
    if len(raw) > room:
        raise FitError(f"block {blk.sector:#x} (type {blk.type:#04x}): {len(raw)} bytes do not fit {room}")
    return raw + bytes(room - len(raw))


def write_block(vol: CarinVolume, image_path: str, sector: int, raw: bytes) -> None:
    """Overwrite the sectors of block `sector` (virtual CARINdb address) in the image file."""
    if getattr(vol.image, "raw_mode", None):
        raise ValueError("raw CD image: writing needs new EDC/ECC per sector, which is not implemented")
    idx, local = divmod(sector, CARIN_WINDOW)
    off = vol.parts[idx].offset + local * vol.sector_size
    with open(image_path, "r+b") as f:
        f.seek(off)
        f.write(raw)


def reopen(image_path: str) -> CarinVolume:
    vol = CarinVolume(IsoImage(image_path))
    vol.calibrate()
    return vol
