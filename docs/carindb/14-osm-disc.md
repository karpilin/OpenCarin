# A map disc made from OpenStreetMap

> **Status: run in the emulator only.** The unmodified V32 software of the RoadRunner takes the disc in
> [`tools/unit_emulator`](../../tools/unit_emulator/README.md), draws it, finds towns, streets and house numbers, and guides along routes.
> **Nothing was tried on a real unit**, and no disc was burned. FW-0089 to FW-0106 in the registry, all `verified` as runs in the emulator,
> are about small discs with made-up maps. What was seen on the map of Chislehurst only is marked "no claim" and names its command.

`tools/build_osm_disc.py` makes a whole CD image from an Overpass extract. The test map is 80 km² of south-east London around
Chislehurst (51.377,0.011,51.458,0.139; S,W,N,E): 54 street tiles, 12,431 segments, 2,367 street names, 812 km of road, 56 towns and
districts, house numbers in 873 streets, 782 sectors of `/CARINDB`, an image of 1,650,688 bytes.

```sh
python tools/build_osm_disc.py extract.json --donor dataset/GBR_IR_13_14.img --place Chislehurst --out build/osm_disc/map.iso
python tools/verify/check_osm_disc.py build/osm_disc/map.iso --osm extract.json --donor dataset/GBR_IR_13_14.img
```

The second command checks the structure with code of its own and compares roads, rules, house numbers, towns and map names with the extract.
It needs `--partial` for an image built with `--box`, and `--roads-only` for one built with `build_graph` alone. The image is not in the repository and must not be
published: it holds some bytes of the donor. Its map data is (c) OpenStreetMap contributors, ODbL 1.0; `/COPYRIGH` says so.

## 1. What comes from the donor

A donor is a 2013/14 BMW CD (DB-REL 34, 2048-byte units; used: CD-ID 21462). It gives constants that nobody can compute yet. No
road, name or map block is taken; the tool prints what it read:

| From | Taken | Replaced |
|---|---|---|
| `0x12` superblock | the sector, with `RECORD_SIZE_TABLE` | `BLOCK_MAP`, size of the country list |
| `0x07` | `+0x08`..`+0x13`, the 4 x u16 parameters of the layers, the part behind the layer directory | layer directory entries |
| one street tile | header `+0x5C` and `+0x6C` (8 bytes) | |
| `0x0A` | the 56-byte record of the country | its links |
| `/BIBLIOGR` | the text | `CD-ID` |

## 2. What is written

All blocks are plain (`COMPRESSION_FLAG` 0). Number = on the test map.

| Block | Number | Content | Code |
|---|---|---|---|
| `0x12`, `0x13`, `0x07`, `0x0B`, `0x0A` | 1 each | start blocks in sectors 0 to 4; `0x13` is a header and zeros | `serializer/database.py` |
| `0x0D`, `0x0C`, `0x0F`, `0x0E` | 1, 1, 1, 19 | destination entry: towns and districts, their streets, the links to the tiles with the range of house numbers | `serializer/search.py` |
| `0x00` | 54 | streets with names, towns and road numbers, joined across tile edges; section 10 has the banned turns and closed passages | `osm/streets.py`, `osm/rules.py` |
| `0x04` | 47 | house numbers of the segments of one street tile; the header of that tile names the block (`+0x54`, `+0x70`) | `serializer/numbers.py` |
| `0x03` | 4 | coarse road level: the road classes 0 to 2 once more, for planning long routes | `osm/coarse.py` |
| `0x16`, `0x15`, `0x1C`, `0x14`, `0x1D`, `0x1E` | 16, 3, 1, 1, 1, 1 | the ground at every scale, and the main roads from 1 km up: areas, railways, rivers, road numbers, names | `osm/ground.py`, `serializer/scale_layer.py` |
| `0x09`, `0x08` | 8 each | grids of the street level, the coarse level and the six scale layers | `serializer/database.py` |

Around them an ISO 9660 image with `/BIBLIOGR`, `/COPYRIGH`, `/ABSTRACT` and `/CARINDB`; there is no `/CARINET`.

A map of roads alone has no `0x04` and no `0x03`, and `0x16` is its only scale layer: the kind of disc that FW-0090 to FW-0095 are about. `--without FEATURE` leaves
out `towns`, `numbers`, `restrictions`, `barriers`, `ground` or `coarse`.

Four rules whose breach the software answered with an exception, a refusal or a wrong destination:

- Section 2 of a `0x00` tile (the names) ends with a closing record. The software takes the names of a street up to the pointer of
  the next record, so without it the last street of a tile has no end (exception in the module `dbq`).
- The last pointer of section 0 of a scale block names the closing record of the last section used (else exceptions while starting).
- The header of a `0x00` tile has the metres to each coarse level (`+0x60`, `+0x64`, `+0x68`). For a level that is not there it must say so (`0x0020C49B`). With
  the donor's distances the software refused most trips of more than 6 km. No street tile of CD 21462 has this value in these words; that it works is seen in the emulator only (FW-0105).
- Without `+0x54` and `+0x70` a house number is accepted, but the route ends elsewhere in the street.

## 3. From OpenStreetMap to the disc

`tools/build_osm_disc.overpassql` is the query, `carin/osm/extract.py` the reader. The box should be larger than the area wanted: at its edge streets lose the roads that
lead to them. The tool names these streets.

| Subject | Rule | Code |
|---|---|---|
| Roads | everything a car may use. Service roads without a name are left out, except one that is all that joins a street to the rest | `graph.py`, `rules.py` |
| Barriers that no car passes (bollard, block, `motor_vehicle=no` ...) | closed: the street stays whole on the map, and section 10 closes the passage in both directions, as on CD 21462 | `rules.py` |
| Gates without a word about cars, and private ones | closed where the road goes on at both sides; otherwise a way in, but not a way through | |
| Private and gated streets | road class 6: a destination from every entrance, no through traffic. A private service road without a name is written only where nothing else joins a street to the rest | |
| Turn restrictions | `no_*` is a banned turn, `only_*` a ban of every other way out; also over a road in between and across a tile edge. Those for certain hours, and those that name a road which is not on the disc, are left out and listed | |
| Towns | the post town of the addresses near the street; the district from OSM `place` objects; the region from the administrative boundary of level 6 or 5. Two post towns of one name become one, since an address does not tell them apart | `places.py` |
| House numbers | lowest and highest number per side of a segment, nothing in between is made up; numbered segments are cut to at most 100 m; "12A" counts as 12 | `numbers.py` |
| Names | lower case Latin-1. A name in another script is left out, and its street has none; the tool counts them | `streets.py` |
| Ground | water, green, sites (sports, industry, cemeteries), built-up land; grass, scrub, allotments and farmland stay grey, as on CD 21462. Names of areas from 20,000 m² up | `ground.py` |

On the test map: 157 barriers on roads, 8 of them closed to cars and 4 gates closed on a through road; 76 turn restrictions, 59 placed;
35,493 house numbers found on the disc by the checker; 1,618 of 2,491 street entries (65 %) have no number, because OSM has none.

## 4. What the software does with it

### 4.1 Claims

The checks build discs of their own from made-up maps in the North Sea with the same code and donor (`evidence/checks/osm_disc.py`; FW-0089 mostly uses original
discs). FW-0090 to FW-0095 are about 13 roads and nothing else, FW-0096 to FW-0106 about the maps of `evidence/checks/invented_map.py`: one with ground, two towns, house
numbers and a street for every rule about driving, and two long ones. For a rule the check compares the length of the route with that on the same map without the rule.

| Fact | Claim |
|---|---|
| **On a CD the volume set identifier (PVD offset 190) must begin with `CARIN`.** With blanks there the CDs 21462 and 21425 and the made-up disc are refused; for the two originals the check also shows that it happens after one read and before the database is opened. `CARINX` is as good as the original. The DVDs 21729 and 21730 are accepted without it. CD 21462 made so long with zeros that the emulated drive reports a DVD is accepted without it too (once, notes of the claim) | FW-0089 |
| A database that is written new and made of the blocks `0x12`, `0x13`, `0x07` to `0x0F`, `0x00` and `0x16` only, all of them plain, with an empty `0x13` and a new `CD-ID`, is accepted without a processor exception, also with the car outside the map | FW-0090 |
| Up to the map the software asks for `12 07 08 09 00 0B 0A 08 09 16` in this order, not for `0x13`; at 2 km and 5 km it asks for nothing more when `0x16` is the only area layer | FW-0091 |
| Plain `0x00` tiles are drawn at 100 m to 500 m, with street names at 100 m and 200 m; plain `0x16` tiles at 1 km, 2 km and 5 km | FW-0092 |
| Destination entry works with search blocks of one country and one town that are written new, and gives a route | FW-0093 |
| Guidance names the streets of the way in the right order, over two tile edges, up to the destination street | FW-0094 |
| **A route on the screen does not mean that the street can be reached:** the software shows one to a street that no road joins to the rest | FW-0095 |
| A newly written database with `0x03`, `0x04` and all six scale layers as well, all plain, is accepted | FW-0096 |
| Each scale has one layer: `0x16` up to 1 km, `0x15` at 2 and 5 km, `0x1C` at 10 km, `0x14` at 20 and 50 km, `0x1D` at 100 and 200 km, `0x1E` at 500 and 1000 km | FW-0097 |
| Built-up land is drawn from 100 m to 100 km, a park at 100 m and 1 km, a railway, a place name and road numbers at 1 km | FW-0098 |
| Banned turns (section 10, flags 0 and 1) are obeyed by the route planning, also over a road in between and across a tile edge: 3.6 instead of 0.8 km, 4.8 instead of 1.9 km. ROAD-0024 is too narrow for that | FW-0099 |
| Flags 2 and 3 in section 10 close a passage: 4 instead of 1.2 km. ROAD-0025 calls their meaning unknown | FW-0100 |
| Road class 6 is a destination but no way through: 5.2 instead of 2.4 km | FW-0101 |
| One-way streets are obeyed: 4.4 instead of 1.6 km | FW-0102 |
| House numbers can be entered and lead to different ends of a street. **A number above the highest is not refused,** it becomes the highest of the same (odd or even) side | FW-0103 |
| Two towns with a street of the same name, a district as an entry of its own, and a town without a street all lead to the right distance | FW-0104 |
| Where there is no coarse road level, the street tiles must say so (`+0x60`, `+0x64`, `+0x68`): with a false distance a trip of 10 km gets no route | FW-0105 |
| With the coarse level `0x03` a trip of 20 km through dense streets gets a distance and an arrow; without it the arrow does not come within 60 s | FW-0106 |

`evidence run --only FW-0089` runs one of them (`evidence/README.md`); the commands are in `evidence/claims/firmware.toml`. When a map gets new
block types, `evidence/checks/osm_disc.py` ends with an error (code 3) until its `TYPES`, `expected_types` and the claims fit again.

### 4.2 The map of Chislehurst: run in the emulator, no claim

`IMG` is the test map, `ROUTE` is `tools/unit_emulator/drive_route.py IMG --country "UNITED KINGDOM"`. The commands need what the
[README of the emulator](../../tools/unit_emulator/README.md) lists. **Always give `--pos`:** the default position lies outside this map. No run had a processor exception.
The extract is not in the repository, so none of this is a check; where a claim of 4.1 says the same about a made-up map, that is the proof.

| Seen | Command |
|---|---|
| Accepted and drawn; with the car in central London, outside the map, accepted too | `evidence/checks/unit_disc.py IMG --pos 51.417,0.075 --expect accepted --expect-map yes`; `... --pos 51.5074,-0.1278 --expect accepted` |
| At 100 m to 20 km the map shows built-up land, parks, water, dashed railways, place names and road numbers. Section 5 says what looks wrong | `tools/unit_emulator/trace_disc.py IMG --pos 51.4056,0.0574 --step scale:-1 --step scale:-1 --step scale:-1 --step scale:4 --step scale:1 --step scale:1 --step scale:1` |
| Up to 1 km the ground comes from `0x16`, at 2 and 5 km from `0x15`, at 10 km from `0x1C`, at 20 km from `0x14` | the same run, `demand.csv` |
| The unit offers all 56 towns and districts. HIGH STREET leads to four places: 1.5 km in CHISLEHURST, 3.7 in SIDCUP, 4.7 in ORPINGTON, 5.2 in BROMLEY; the first two were driven to the end | `ROUTE --pos 51.4115,0.0700 --town SIDCUP --street "HIGH STREET"` |
| A town without a street leads to a main road at its centre: SIDCUP 9 m from the OSM place node, MOTTINGHAM 186 m | `ROUTE --pos 51.4115,0.0700 --town SIDCUP` |
| House numbers: OLD FARM AVENUE 222, SLADES DRIVE 60 and PETTS WOOD ROAD 150 are taken as typed; the flag stands 50, 33 and 24 m from the house in OSM. The destination is the end of a segment, not a point in it | `ROUTE --pos 51.4115,0.0700 --town SIDCUP --street "OLD FARM AVENUE" --number 222 --speech --expect "number=HOUSE NUMBER 222"` |
| **A number that is not there is not refused.** The number page then shows another one of the same (odd or even) side, a lower one in all tries: in OLD FARM AVENUE 999 becomes 385, the highest odd number, and 700 becomes 354, the highest even one, although 385 is nearer | the same with `--number 999` or `--number 700` |
| Banned turns: 4.8 km to FARRINGTON PLACE, 2.9 km on a disc built with `--without restrictions`; 2.2 and 1.3 km to BARHAM ROAD. A route search on the extract gives the same lengths (4.7 and 3.1; 2.2 and 1.4) | `ROUTE --pos 51.43498,0.06407 --town CHISLEHURST --street "FARRINGTON PLACE"`; `ROUTE --pos 51.43508,0.06334 --town CHISLEHURST --street "BARHAM ROAD"` |
| At that junction (Green Lane, U-turn banned) arrow and road line go straight on to PARKVIEW RD.; without the ban the arrow asks for the U-turn | the second with `--streets --track FILE` |
| One-way street: 0.5 km to HADLOW ROAD, 0.1 km when the extract has no `oneway` tags | `ROUTE --pos 51.42561,0.10430 --town SIDCUP --street "HADLOW ROAD"` |
| Closed gate in Reventlow Road: 0.6 km to HAINAULT STREET, 0.3 km with `--without barriers` | `ROUTE --pos 51.4398,0.0722 --town LONDON --street "HAINAULT STREET"` |
| Private streets are no way through: 2.4 km to ALBYFIELD, 1.5 km with `--without barriers`. They can be reached: a drive ended in QUEENBOROUGH GARDENS. Five drives to CAMDEN CLOSE did not get to the end of their track: the simulated car circled at a sharp bend of it, so they say nothing about that street; the route to it is shown | `ROUTE --pos 51.40404,0.04317 --town BROMLEY --street ALBYFIELD` |
| Long routes: 26 trips over 5 to 12 km in a straight line all get a route; the longest is 17 km, from the north-east corner to HAYES GARDEN | `ROUTE --pos 51.45718,0.13602 --town BROMLEY --street "HAYES GARDEN"` |
| Drive over 11 km with the voice into THE OAKS: the road line names the streets of the way and THE OAKS at the end, roundabouts are drawn, 16 announcements were given. What they say was not checked | `ROUTE --town BROMLEY --street "THE OAKS" --speech --streets --speed 50 --track FILE --expect result=driven --expect traps=0` |

The full map in street tiles of a quarter of the usual size (65,536 x 32,768 CARIN units), as a map with dense streets gets them, is accepted and drawn too;
five routes over it have the same lengths, and a drive to SIDCUP / HIGH STREET came to its end. No area that dense was tried itself.

The coarse level `0x03` is not what makes the routes of this map possible: 21 of 22 trips also worked without it, and the last one failed on a wrong town name. On a made-up map
of four copies of the area side by side, trips of 22 to 39 km got a route line and a distance but no arrow without `0x03`, and all three with it (FW-0106 shows the same on a made-up map). That is no refusal, and
`drive_route.py` calls it `no-route` too: only its missing `route_km` marks the page "Route planning not possible".

## 5. What is missing or wrong

- **Outside the map there is nothing.** At 5 km the whole map is a patch in an empty country, from 10 km up a speck with the A20. The map square reaches 5.2 km beyond
  the roads, and some place names (GREENWICH, KESTON, HALSTEAD) stand there on bare ground.
- The ground is more broken up than on CD 21462: at 1 and 2 km grey gaps between the areas where that CD has solid built-up land. South-east of
  Chislehurst station several parallel tracks remain. Labels are cut off at the edge of the picture or stand under the car symbol, as on that CD; some shields and street names that it shows are absent.
- 25 streets are not joined to the rest; 24 of them lie at the edge of the box. The unit lists them and calculates a route (FW-0095), but no road of this map
  leads to them. Where such a route ends was not looked at.
- House numbers: two entries of three offer junctions only. There are no letters ("12A").
- Restrictions for certain hours, points of interest, signposts, lanes and traffic message references. **So a route may still contain a turn that is forbidden at that hour.**
- Of the 60 bans about ten were seen to change a route, among them bans over a road in between. The others are on the disc, as the checker says, and were not tried one by one.
  **Three forbid turning back into the same road (`no_u_turn` with one way as `from` and `to`). Two of these were tried and changed neither route nor arrow.** The car stood on that
  road itself, so this may be a turn in the middle of the road; that this form works was never seen.
- The coarse levels `0x02` and `0x01`, packing (`COMPRESSION_FLAG` 1), and maps larger than one grid (about 52 x 84 km by calculation).
- Offsets in a street tile end at 64 KB, about 1,700 segments on a made-up street grid. Where one tile has more, all street tiles of the map are made smaller, down to 100 x 160 m; each halving
  of their height halves the largest map too.
- An entry of a street list holds 255 pieces of a street, and all entries of one name in a town have 16 KB together. Of a longer list the smallest pieces are left out; the tool names them.
  The test map has at most a few dozen.
- Values from other sources than OSM: road class, speed and form of way come from a table fitted to CD 21462 (`carin/osm/streets.py`). Road numbers are read in their British form only.

Open: whether a real unit takes such a disc. The emulator knows no medium, no copy protection and no read errors.

## 6. Credits

[Issue 53](https://github.com/fdemusso/OpenCarin/issues/53) showed that a self-made map can work, on another machine, and led to this work.
[OpenLion](https://github.com/hyprninja/OpenLion) (MIT, commit e3b5607) was read for its rules about tiles and search blocks; no code was taken from it.
