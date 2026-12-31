# A map disc made from OpenStreetMap

> **Status: run in the emulator only.** The unmodified V32 software of the RoadRunner takes the disc in
> [`tools/unit_emulator`](../../tools/unit_emulator/README.md), draws it, finds towns, streets, house numbers and points of interest, and guides along routes.
> **Nothing was tried on a real unit**, and no disc was burned. FW-0089 to FW-0113 in the registry, all `verified` as runs in the emulator,
> are about small discs with made-up maps. What was seen on the map of Chislehurst only is marked "no claim" and names its command.

`tools/build_osm_disc.py` makes a whole CD image from an Overpass extract. The test map is 80 km² of south-east London around
Chislehurst (51.377,0.011,51.458,0.139; S,W,N,E): 54 street tiles, 12,431 segments, 2,367 street names, 812 km of road, 56 towns and
districts, house numbers in 873 streets, 1,874 points of interest, 980 sectors of `/CARINDB`, an image of 2,056,192 bytes.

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
| `0x06`, `0x10`, `0x11` | 6, 19, 2 | points of interest: symbols on the map, records, letter trees (3.2) | `osm/pois.py`, `serializer/poi.py` |
| `0x03` | 4 | coarse road level: the road classes 0 to 2 once more, for planning long routes | `osm/coarse.py` |
| `0x16`, `0x15`, `0x1C`, `0x14`, `0x1D`, `0x1E` | 16, 3, 1, 1, 1, 1 | the ground at every scale, and the main roads from 1 km up: areas, railways, rivers, road numbers, names | `osm/ground.py`, `serializer/scale_layer.py` |
| `0x09`, `0x08` | 9 each | grids of the street level, the coarse level, the points of interest and the six scale layers | `serializer/database.py` |

Around them an ISO 9660 image with `/BIBLIOGR`, `/COPYRIGH`, `/ABSTRACT` and `/CARINDB`; there is no `/CARINET`.

A map of roads alone has no `0x04` and no `0x03`, and `0x16` is its only scale layer: the kind of disc that FW-0090 to FW-0095 are about. FW-0096 to FW-0106 are about one without points of interest. `--without FEATURE` leaves
out `towns`, `numbers`, `restrictions`, `barriers`, `ground`, `coarse` or `pois`.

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

### 3.1 Road classes

The class of a road follows its OSM `highway` value: motorway 0, trunk 1, primary 2, secondary and tertiary 3, local streets 4 (`KINDS` in `streets.py`). Two classes need more:
6 is a private or gated street, and **5 is a slow local street**.

What class 5 is on the official discs, measured in the box of the test map: it carries the speed value of 20 mph (5 in the low bits of `+0x0A`) on all 75 km of CD 21462 and on 119.4 of
119.8 km of DVD 21729, and no class 4 road carries it there (500 and 464 km). ROAD-0061 checks this on all tiles that touch the box, and on a sample of each disc: class 5 always has
a speed value of 5 or less. So a residential, unclassified, living_street, road or service way with a `maxspeed` of 20 mph or less that is
neither private nor gated becomes class 5 with the speed byte `0x85`. Tertiary roads get that byte but stay class 3: the official discs have those of 20 mph in 3, 4 and 5 alike,
and class 5 is not on the map from 1 km up. On the test map 427.7 km are class 4 and 125.1 km class 5; the tool prints the km of every class, and the checker compares class and speed of
these streets with the tags.

The discs are older than the 20 mph zones of today's OSM. Under the roads of the test map the rule finds 65 % of the class 5 of DVD 21729 (2016) and 55 % of that of CD 21462 (2013), and 62 % and 31 % of
what it calls class 5 is class 5 there. A rule that also asks for speed humps on the street is right more often (82 % and 40 %) but finds less (51 % and 41 %); it was not built: the limit alone is the plainer rule, and the zones have grown since the discs were made.

What the software does with it: **it plans around class 5** (FW-0113, on a made-up map: 3.4 km around a street of 1.2 km, 2.1 km over it when it is class 4). Run in the emulator, no claim: it draws class 5 like class 4,
and still takes such a street when the way round is long. On CD 21462, with only the class of one street changed from 5 to 4 by a patch:

| Street | Trip | Class 5, as on the CD | Class 4 |
|---|---|---|---|
| Sutherland Avenue | 51.45923,0.08457 to SIDCUP / MERINO PLACE | 4.9 km | 2.1 km |
| Mottingham Lane | 51.44162,0.02890 to LONDON / DOWNLEYS CLOSE | 4.1 km | 1.8 km |

The speed byte alone changed no route in seven tries.

### 3.2 Points of interest

`carin/osm/pois.py` picks the objects, `carin/serializer/poi.py` writes them. Which tags make which category is data: **`carin/osm/poi_categories.toml`**. To change it, copy the file, edit the copy
and build with `--poi-table my_categories.toml`; it replaces the table. Every category has a switch (`on`), its tags, a name for objects without one and, where wanted, a single brand; the comments in the file explain the keys, and a misspelt
key is an error. **The query fetches only what the shipped table needs:** a tag or value that is new in the copy has to be added to the block "points of interest" of `tools/build_osm_disc.overpassql` too, and
the extract fetched again, else the category stays empty or has gaps without a word. The table is read with Python 3.11 or newer; the rest of the repository, and this tool with `--without pois`, need 3.9. Only the category codes of the 2013/14 CDs can be used, because the software has their names, groups and symbols, not the disc. `--without pois` leaves all of them out, and the image is then the same, byte for byte, as before there were any.

| Part | On the disc |
|---|---|
| `0x07`, section 0 | the categories used, no others, so that the menus have no empty entry. 48 has to be listed when there are rings, else no symbol at all is drawn from 100 to 500 m (FW-0111) |
| `0x10` | one record for every list a point is in: post town, district, country, and the brand lists of towns. All have the same `POI_ID`. A record links to a segment of a street tile, with the side (section 4 `+6`: 0 left, 1 right, seen from the start node; GEO-0048) |
| `0x11` | the letter tree of each list, for the speller |
| `0x0C`, sections 3 and 5 | the categories of a town or district, and the brands of a category. Section 3 ends with a closing record that the header does not count (ARCH-0108) |
| `0x0A`, section 3 | the categories of the country, with such a closing record too. Only a few points are of that rank (14 here): monuments and attractions with a Wikipedia or Wikidata tag, stadiums, airports and the like |
| `0x06`, layer 1 | position, category and brand of the symbols; `+0x0E` is 1 for the points that are in the country's list (GEO-0047) |

Rules: a point needs a name, or its category a default one, which gets the street behind it ("CAR PARK RED HILL"). It goes to the nearest street, at most 300 m away, or to that of its address when this is at most 75 m farther away, and is written 2 m
beside that street, not on the building. A large ground goes to the street from which a road or drive leads in. Town and district are those of the street; a house number is stored only with the street of its address. An object mapped twice
counts once: two objects within 60 m with the same name and not of two brands, or one inside the other whose name is a part of the other's; the tool lists them. A town centre (48) needs five shops, restaurants, banks or the like within 400 m and is at least 1,200 m from the next.
Of the car dealers only those of BMW are taken, because the software calls the category "BMW SERVICE".

**Limits of a city.** All points of one name in the list of a town share one block of 16 KB, some 200 to 290 of them; the last ones of the list are left out. So do the categories and brands of one town, some 500 brands with 18 letters each; the points of the
rarest brands are then stored without their brand. And so do the points of the smallest tile, some 580; the last ones of each category are left out. The tool names the town in each case. This was tried with made-up extracts in the builder and the checker, not in the emulator.
The checker reports a category that has less than three quarters of its objects on the disc as a fault, also when that is the reason.

With points of interest, a road that is far from all others and came into the extract only as a part of a park, a site or a historic route is left out and counted; other roads never are.

The test map has 1,874 points in 36 categories. In the same box, CD 21462 has 1,573. Numbers are CD 21462 / this map:

| | Categories |
|---|---|
| As many or more | restaurants 345 / 512, shopping 67 / 191, parks 26 / 137, churches 68 / 109, entertainment 71 / 101, sports centres 31 / 69, parking 30 / 52, business addresses 25 / 41, monuments 3 / 36, community centres 6 / 31, post offices 12 / 21, city centres 16 / 21, libraries 11 / 16, railway stations 15 / 15, golf 9 / 10, theatres 4 / 5, hospitals 2 / 4, museums 1 / 4, town halls 1 / 4, cinemas 1 / 3, law courts 1 / 2, park and ride 1 / 1 |
| Fewer | medical assistance 363 / 172, colleges and schools 149 / 146, cash dispensers 90 / 45, BMW service 78 / 3 (the CD files other makes there too), chemists 54 / 53, banks 30 / 21, petrol 27 / 24, hotels 19 / 11, car rental 7 / 4, places of interest 5 / 4, police 5 / 2 |
| Only here | convention centres 0 / 2, bus stations 0 / 1, tourist information 0 / 1 |

The counts say nothing about quality: OSM lists cafes and corner shops that the CD leaves out, and the CD has a telephone number for 88 % of its points.

**Speed cameras are left out.** The software has no such category. OSM's cameras could be filed under 28, the switch is in the table (`on = false`), but V32 calls that category "MILITARY BASE", shows a tank on the map and
only after that list was opened, and says nothing when the car passes such a point (FW-0112, run in the emulator). OSM also knows only a part of the cameras: 14 in this extract.

## 4. What the software does with it

### 4.1 Claims

The checks build discs of their own from made-up maps in the North Sea with the same code and donor (`evidence/checks/osm_disc.py`; FW-0089 mostly uses original
discs). FW-0090 to FW-0095 are about 13 roads and nothing else, FW-0096 to FW-0113 about the maps of `evidence/checks/invented_map.py`: one with ground, two towns, house
numbers and a street for every rule about driving, the same with points of interest and a slow road, and two long ones. For a rule the check compares the length of the route with that on the same map without the rule.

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
| A database with points of interest (`0x06`, `0x10`, `0x11`) is accepted, also with the car outside the map | FW-0107 |
| The categories offered around the car are those listed in `0x07`, for a town or district those of `0x0C`, for the country those of `0x0A` | FW-0108 |
| Points can be chosen from each of these lists, and by the speller, and get a route | FW-0109 |
| At the end of the drive the software says on which side the point lies, right from both directions | FW-0110 |
| Unasked the map shows only the rings of category 48, from 100 to 500 m; the symbols of a category come after its list was opened. **When there are rings and 48 is not listed in `0x07`, no symbol of any category is drawn from 100 to 500 m** | FW-0111 |
| Category 28 is "MILITARY BASE", not speed cameras: a symbol only after its list was opened, no words on the way past | FW-0112 |
| Road class 5 is planned around: 3.4 instead of 2.1 km | FW-0113 |

`evidence run --only FW-0089` runs one of them (`evidence/README.md`); the commands are in `evidence/claims/firmware.toml`. When a map gets new
block types, `evidence/checks/osm_disc.py` ends with an error (code 3) until its `TYPES`, `expected_types` and the claims fit again.

### 4.2 The map of Chislehurst: run in the emulator, no claim

`IMG` is the test map, `ROUTE` is `tools/unit_emulator/drive_route.py IMG --country "UNITED KINGDOM"`. The commands need what the
[README of the emulator](../../tools/unit_emulator/README.md) lists. **Always give `--pos`:** the default position lies outside this map. No run had a processor exception.
**Repeated on the map as it is today**, with class 5 and points of interest: accepted and drawn, OLD FARM AVENUE 222, FARRINGTON PLACE, BARHAM ROAD, HAINAULT STREET and HAYES GARDEN, all with the same distances. HIGH STREET in all four places, SIDCUP without
a street, HADLOW ROAD, ALBYFIELD and number 999 were repeated on the map before its last change, which touched points of interest only. All other rows, the discs built with `--without`, the small tiles and the comparison without `0x03` are from the map before class 5 and the points.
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

### 4.3 Points of interest on that map: run in the emulator, no claim

What the software does with points of interest in general is FW-0107 to FW-0112 (4.1), on a made-up map. This is what was seen on the map of Chislehurst.

`POI` is `tools/unit_emulator/poi_route.py IMG --pos 51.417,0.075`. In the unit's menus: Destination input, Information, General Destinations, then "Info on location" (nearest to the car), "Info on destination" (by town) or
"Country information". No run had a processor exception. The petrol stations with the route to HARVEST ENERGY, QUEEN MARY'S HOSPITAL and the drive of 1.8 km were repeated on the map as it is today; the other rows are from the map before its last change,
which moved 21 points to a nearer street, separated two pharmacies and took 42 house numbers of other streets away.

| Seen | Command |
|---|---|
| Around the car 7 groups with 38 entries are offered: the 36 categories, two of them in two groups. In SIDCUP and CHISLEHURST 7 groups with fewer categories, for the country one group with three | `POI`; `POI --from destination --town SIDCUP --country "UNITED KINGDOM"`; `POI --from country --town CHISLEHURST --country "UNITED KINGDOM"` |
| The nearest petrol stations come in the order of distance: BP 1.1 km, HARVEST ENERGY 1.7, SHELL 2.2 | `POI --category "PETROL STATIONS" --list 5` |
| Routes: petrol 3.9 km, car park 1.3, station 5.3, BMW service 5.1 | `POI --category "PETROL STATIONS" --pick "HARVEST ENERGY" --route`; the others alike |
| By town 3.2 km to QUEEN MARY'S HOSPITAL; by the speller 6.4 km to NANDO'S in BROMLEY; from the country list 5.4 km to ELTHAM PALACE | `POI --from destination --town BROMLEY --country "UNITED KINGDOM" --category RESTAURANTS --spell --pick "NANDO'S" --route` |
| A district has lists of its own: PETTS WOOD, RAILWAY STATION | `POI --from destination --town "PETTS WOOD" --country "UNITED KINGDOM" --category "RAILWAY STATION"` |
| A category that a town lacks is not offered, and a town without any point (KESTON MARK) shows seven grey groups; the software goes on | `POI --from destination --town "KESTON MARK" --country "UNITED KINGDOM"` |
| The flag stands 2 to 4 m from the position on the disc (six points, read from the map at 100 m). The scale and the centre of the picture were fitted to the same six points, so this says that they agree with each other, not how exact each one is. How far the position itself is from the place: section 5 | the routes with `--streets` from a place nearby |
| Two drives of 1.8 and 2.0 km ended with "you have arrived, the destination is to the left" and "to the right", both true of the track driven | `tools/unit_emulator/poi_route.py IMG --category "PETROL STATIONS" --pick JET --track FILE --streets` |
| **Unasked, the map shows only the rings of category 48**, from 100 to 500 m. The symbols of a category appear after its list was opened; petrol stations, restaurants and shops were seen up to 1 km | the map after `POI --category ...`; no tool of the repository opens it there |
| **Where points lie close together only one symbol is drawn.** At 100 m on the High Street of Chislehurst 12 restaurants of this disc lie in the picture and 2 are drawn; of the 12 of CD 21462 there, 1 | as above, no tool of the repository opens it: the map at 51.4174,0.0680, scale 100 m, after the list RESTAURANTS |
| A ring hides symbols: at 500 m the one of a shop beside the ring of Sidcup is missing, at 200 m and 1 km it is there | as above: the map at 51.4270,0.1030, scales 200 m, 500 m and 1 km, after the list SHOPPING CENTRES |

## 5. What is missing or wrong

- **Outside the map there is nothing.** At 5 km the whole map is a patch in an empty country, from 10 km up a speck with the A20. The map square reaches 5.2 km beyond
  the roads, and some place names (GREENWICH, KESTON, HALSTEAD) stand there on bare ground.
- The ground is more broken up than on CD 21462: at 1 and 2 km grey gaps between the areas where that CD has solid built-up land. South-east of
  Chislehurst station several parallel tracks remain. Labels are cut off at the edge of the picture or stand under the car symbol, as on that CD; some shields and street names that it shows are absent.
- 25 streets are not joined to the rest; 24 of them lie at the edge of the box. The unit lists them and calculates a route (FW-0095), but no road of this map
  leads to them. Where such a route ends was not looked at.
- House numbers: two entries of three offer junctions only. There are no letters ("12A").
- Points of interest: names, categories and gaps are those of OSM. It tags a medical centre with dialysis beds as a hospital and an independent garage as a BMW dealer; a large ground has one position, at a street beside it; most points have no telephone number.
- **A point of interest stands at a street of this map, and that can be far from the place.** Measured from the 1,853 points on the disc to the outlines of their objects: half are within 11 m, 8 % (155) are farther than 56 m, 4 % (68) farther than 100 m, 16 farther than 200 m, the worst
  693 m, TREE CENTRE, tagged as a college, at the end of a long drive. The main case are **pedestrian streets, which are not on the map**: Bromley's High Street is one, and 15 points share the spot where the part of it for cars ends (Halifax 108 m from its place,
  Superdrug 153 m). CD 21462 has that street as a road. Sites with private roads, such as a university campus, are the other case. A route ends at that spot too.
- Different places can look the same in a list: 14 entries have the name, category, town and street of another one, such as two TESCO in Edgington Way or two SHELL in Sidcup Road. The lists by town show nothing else to tell them apart; the list around the car shows the distance.
- The ring of Chislehurst stands at the OSM place node on the common, not on the High Street as on CD 21462, and that of Bromley on the dual carriageway beside the pedestrian High Street. Not every category was opened, and no symbol was watched while driving. There are no speed cameras (3.2).
- Restrictions for certain hours, signposts, lanes and traffic message references. **So a route may still contain a turn that is forbidden at that hour.**
- Of the 60 bans about ten were seen to change a route, among them bans over a road in between. The others are on the disc, as the checker says, and were not tried one by one.
  **Three forbid turning back into the same road (`no_u_turn` with one way as `from` and `to`). Two of these were tried and changed neither route nor arrow.** The car stood on that
  road itself, so this may be a turn in the middle of the road; that this form works was never seen.
- The coarse levels `0x02` and `0x01`, packing (`COMPRESSION_FLAG` 1), and maps larger than one grid (about 52 x 84 km by calculation).
- Offsets in a street tile end at 64 KB, about 1,700 segments on a made-up street grid. Where one tile has more, all street tiles of the map are made smaller, down to 100 x 160 m; each halving
  of their height halves the largest map too.
- An entry of a street list holds 255 pieces of a street, and all entries of one name in a town have 16 KB together. Of a longer list the smallest pieces are left out; the tool names them.
  The test map has at most a few dozen.
- Values from other sources than OSM: road class, speed and form of way come from a table fitted to CD 21462 (`carin/osm/streets.py`); of the speed limits only fast trunk roads and slow streets (3.1) are used. Road numbers are read in their British form only.

Open: whether a real unit takes such a disc. The emulator knows no medium, no copy protection and no read errors.

## 6. Credits

[Issue 53](https://github.com/fdemusso/OpenCarin/issues/53) showed that a self-made map can work, on another machine, and led to this work.
[OpenLion](https://github.com/hyprninja/OpenLion) (MIT, commit e3b5607) was read for its rules about tiles and search blocks; no code was taken from it.
