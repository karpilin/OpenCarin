"""A made-up road network, and the record sizes of DB-REL 34 that tests/test_tile00.py uses too, for the tests of the
OpenStreetMap map disc (no disc, no OSM data)."""
from carin.osm.streets import STEP, Place, TileGrid
from carin.parser.cf1.constants import (T_DESC_BASE, T_PROLOG, T_REC_S0, T_REC_S3, T_REC_S4, T_REC_S5, T_REC_S6, T_REC_S7,
                                        T_REC_S9, T_REC_S10, T_REC_S11, T_REC_S12, T_REC_S13, T_REC_S14, T_TAIL_S4)
from carin.parser.iso import to_wgs84

TABLE = {T_DESC_BASE: 8, T_REC_S6: 16, T_REC_S4: 32, T_TAIL_S4: 26, T_PROLOG: 116, T_REC_S7: 6,
         T_REC_S9: 8, T_REC_S5: 8, T_REC_S3: 4, T_REC_S11: 6, T_REC_S10: 8, T_REC_S12: 6,
         T_REC_S0: 10, T_REC_S13: 8, T_REC_S14: 4}
GRID = TileGrid(163_840_000, 283_115_520, 524_288)
PLACE = Place("Testham", "Nowhere", "Madeupland", 223)

NODES = {                                 # grid steps from the corner of the root; the edge between tiles 0 and 1 is x = 2048
    1: (100, 100), 2: (1900, 110), 3: (2300, 130), 4: (2350, 900), 5: (1900, 700), 6: (1000, 500), 7: (1000, 900),
    8: (1050, 950), 9: (1100, 900), 10: (2300, 1100), 11: (100, 600)}
WAYS = [
    (10, [1, 2, 3], {"highway": "residential", "name": "Zebra Road"}),
    (11, [3, 4], {"highway": "residential", "name": "Zebra Road", "oneway": "yes"}),
    (12, [4, 5, 6], {"highway": "primary", "name": "Main Street", "ref": "A1"}),
    (13, [2, 5], {"highway": "tertiary", "name": "Apple Lane", "maxspeed": "20 mph"}),
    (14, [6, 7, 8, 9, 6], {"highway": "residential", "name": "Ring Close"}),
    (15, [4, 10], {"highway": "unclassified"}),
    (16, [6, 1], {"highway": "residential", "name": "Zebra Road"}),
    (17, [6, 11], {"highway": "service"}),
    (18, [2, 6], {"highway": "footway", "name": "Foot Path"}),
]


def lonlat(xy):
    return to_wgs84(GRID.x0 + xy[0] * STEP, GRID.y0 + xy[1] * STEP)


def elements(nodes=NODES, ways=WAYS):
    out = [{"type": "way", "id": i, "nodes": n, "tags": t} for i, n, t in ways]
    return out + [{"type": "node", "id": i, "lon": lonlat(p)[0], "lat": lonlat(p)[1]} for i, p in nodes.items()]
