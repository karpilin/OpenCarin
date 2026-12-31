"""Donor constants with a list of POI categories, and points of interest for the made-up map discs of the tests."""
import struct
from dataclasses import replace

from carin.osm.streets import STEP, step_metres
from carin.parser.iso import to_carin
from carin.serializer.database import DIR_TAIL
from carin.serializer.poi import Poi, Stretch, tie_pois
from tests.osm_fixture import GRID

CATEGORIES = (11, 12, 14, 37, 48, 57, 61)
ROOT = GRID.x0, GRID.y0, GRID.side
METRES = tuple(v / STEP for v in step_metres(GRID))


def with_poi_blocks(constants, categories=CATEGORIES):
    """The constants of a donor that has points of interest: categories with empty names, and entries in the BLOCK_MAP."""
    superblock = bytearray(constants.superblock)
    at, count = struct.unpack_from(">HH", superblock, 0x4C)
    for i, block_type in enumerate((0x10, 0x11)):
        struct.pack_into(">H", superblock, at + 16 * (count + i), block_type)
    struct.pack_into(">H", superblock, 0x4E, count + 2)
    names = 0x174 + 6 * len(categories)
    records = b"".join(struct.pack(">3H", c, names + i, 0) for i, c in enumerate(categories))
    return replace(constants, superblock=bytes(superblock), directory_head=struct.pack(">6H", 0x174, len(categories), 0x174, 0, 0x174, 0),
                   directory_tail=(bytes(0x174 - DIR_TAIL) + records).ljust(0x100, b"\0"))


def at(u, v):
    """Grid steps from the corner of the root -> CARIN units."""
    return GRID.x0 + STEP * u, GRID.y0 + STEP * v


def poi_on(data, way, category, name, u, v, **more):
    """A point of interest on the piece of a way that is nearest to it, at grid steps (u, v)."""
    x, y = at(u, v)
    lines = [Stretch(r.key, None, 0, [to_carin(*p) for p in r.points], "", "", "t", "") for r in data.graph.roads if r.way == way]
    road = next(r.road for r in lines if tie_pois([Poi(category, name, x, y, r.road)], [r], ROOT, METRES)[0])
    return Poi(category, name, x, y, road, **more)
