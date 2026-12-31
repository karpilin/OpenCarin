"""What is written on the map: road numbers, names of places, and which of two names wins.

The software draws a name when no stronger one is too near; the stronger one has the larger size field (it is the square
metres of an area). A place has no area of its own, so it gets a size here that puts it in order with the others: only
the order counts, not the value. A town stands above every park and wood, a village above most of them.

The names of areas and places are stored in lower case like all text on the disc; the software shows capitals.
"""
from __future__ import annotations

import re
from typing import Optional, Tuple

from .places import PlacePoint

PLACE_SIZES = {"city": 16_000_000, "town": 8_000_000, "suburb": 2_000_000, "village": 1_000_000, "quarter": 300_000,
               "hamlet": 200_000}                                    # m2; kinds that are not here are not written on the map
NUMBER = re.compile(r"([abm])([0-9]{1,4})(\(m\))?")
MAX_NUMBERS = 2                                                      # of one road, the most on CD 21462


def road_numbers(ref: Optional[str]) -> Tuple[str, ...]:
    """The British road numbers in an OSM `ref`, as the disc stores them: `A20;A2` -> a20, a2; `A1(M)` -> "a1 m".

    Anything else in `ref` is left out: the numbers of footpaths and cycle routes are there too."""
    found = (NUMBER.fullmatch("".join(part.split())) for part in (ref or "").lower().split(";"))
    return tuple(dict.fromkeys(m[1] + m[2] + (" m" if m[3] else "") for m in found if m))[:MAX_NUMBERS]


def place_size(place: PlacePoint) -> Optional[int]:
    """The size field for the name of a place, None for a kind that is not written on the map.

    Of two places of one kind the one with more people wins; people never lift a place above the next kind."""
    base = PLACE_SIZES.get(place.kind)
    return None if base is None else base + min(place.population, base // 3)
