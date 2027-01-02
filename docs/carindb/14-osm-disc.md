# A map disc made from OpenStreetMap

> **Status: run in the emulator only.** The unmodified V32 software of the RoadRunner takes the disc in
> [`tools/unit_emulator`](../../tools/unit_emulator/README.md), draws it, finds towns, streets, house numbers and points of interest, and guides along routes.
> **Nothing was tried on a real unit**, and no disc was burned. FW-0089 to FW-0117 in the registry, all `verified` as runs in the emulator,
> are about small discs with made-up maps. What was seen on the map of Chislehurst only is marked "no claim" and names its command.

`tools/build_osm_disc.py` makes a whole CD image from an Overpass extract, or from a file in PBF for a larger map (3.7). The test map is 80 km² of south-east London around
Chislehurst (51.377,0.011,51.458,0.139; S,W,N,E): 54 street tiles, 12,449 segments, 2,372 street names, 812 km of road, 56 towns and
districts, house numbers in 874 streets, 1,926 points of interest, 883 sectors of `/CARINDB`, an image of 1,857,536 bytes. Two more areas were built and run:
Kidbrooke (51.424,-0.034,51.496,0.082: 851 km of road, 2,408,448 bytes) and junction 3 of the M25 (51.354,0.139,51.426,0.255: 278 km, 618,496 bytes).

```sh
python tools/build_osm_disc.py extract.json --donor dataset/GBR_IR_13_14.img --place Chislehurst --out build/osm_disc/map.iso
python tools/verify/check_osm_disc.py build/osm_disc/map.iso --osm extract.json --donor dataset/GBR_IR_13_14.img
```

The second command checks the structure with code of its own and compares roads, rules, house numbers, towns and map names with the extract.
Options that change roads or ground (3.1, 3.3 to 3.5) have to be given to it as well. It needs `--partial` for an image built with `--box`, and `--roads-only` for one built with `build_graph` alone. The image is not in the repository and must not be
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
| `0x16`, `0x15`, `0x1C`, `0x14`, `0x1D`, `0x1E` | 8, 1, 1, 1, 1, 1 | the ground at every scale, and the main roads from 1 km up: areas, railways, rivers, road numbers, names | `osm/ground.py`, `serializer/scale_layer.py` |
| `0x09`, `0x08` | 9 each | grids of the street level, the coarse level, the points of interest and the six scale layers | `serializer/database.py` |

Around them an ISO 9660 image with `/BIBLIOGR`, `/COPYRIGH`, `/ABSTRACT` and `/CARINDB`; there is no `/CARINET`.

A map of roads alone has no `0x04` and no `0x03`, and `0x16` is its only scale layer: the kind of disc that FW-0090 to FW-0095 are about. FW-0096 to FW-0106 are about one without points of interest. `--without FEATURE` leaves
out `towns`, `numbers`, `restrictions`, `barriers`, `ground`, `coarse`, `pois` or `pedestrian`.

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
| Pedestrian streets | `highway=pedestrian`: destinations that no route leads through, with their names and house numbers; 3.3. `--without pedestrian` leaves them out | `walkways.py` |
| Shape of the roads | shape points are left out as long as the line stays within 2 m of the one in OSM, 1 m in roundabouts (`--road-tolerance`, 0 keeps all). That leaves 7.8 points per km on the test map, where CD 21462 has 6.9 and DVD 21729 10.0; 3.5 | `thin.py` |
| Barriers that no car passes (bollard, block, `motor_vehicle=no` ...) | closed: the street stays whole on the map, and section 10 closes the passage in both directions, as on CD 21462 | `rules.py` |
| Gates without a word about cars, and private ones | closed where the road goes on at both sides; otherwise a way in, but not a way through | |
| Private and gated streets | road class 6: a destination from every entrance, no through traffic. A private service road without a name is written only where nothing else joins a street to the rest | |
| Turn restrictions | `no_*` is a banned turn, `only_*` a ban of every other way out; also over a road in between and across a tile edge. Those for certain hours, and those that name a road which is not on the disc, are left out and listed | |
| Towns | the post town of the addresses near the street; the district from OSM `place` objects; the region from the administrative boundary of level 6 or 5. Two post towns of one name become one, since an address does not tell them apart | `places.py` |
| House numbers | lowest and highest number per side of a segment, nothing in between is made up; numbered segments are cut to at most 100 m; "12A" counts as 12. A number far from those of its neighbours is a slip and left out; numbers counted out along `addr:interpolation` are no witness against a house | `numbers.py` |
| Names | lower case Latin-1. A name in another script is left out, and its street has none; the tool counts them | `streets.py` |
| Ground | water, green, sites (sports, industry, cemeteries), built-up land; grass, scrub, allotments and farmland stay grey, as on CD 21462. Names of areas from 20,000 m² up. From 2 to 10 km built-up land covers the parks in or beside it that are too small for the scale, and the fields between them; both discs have hardly any bare land there. Which areas and lines at which scale: 3.4 | `ground.py` |

On the test map: 157 barriers on roads, 8 of them closed to cars and 4 gates closed on a through road; 76 turn restrictions, 59 placed;
35,494 house numbers found on the disc by the checker; 1,622 of 2,496 street entries (65 %) have no number, because OSM has none.

### 3.1 Road classes

The class of a road follows from the tags of its own OSM way (`KINDS` and `attributes` in `streets.py`), not from its name or the roads around it. Two things need more: a slip road of a trunk
road takes its class from the roads at its ends, and a street behind a private one or a gate goes with it into class 6.

| OSM `highway` | Condition | Class |
|---|---|---|
| `motorway`, `motorway_link` | | 0 |
| `trunk` | | 1 |
| `trunk_link` | leads from trunk road or motorway to trunk road or motorway | 1 |
| | any other | 2 |
| `primary`, `primary_link` | | 2 |
| `secondary`, `secondary_link` | with or without a road number, whatever the speed limit | 3 |
| `tertiary`, `tertiary_link` | `--tertiary all`, the default | 3 |
| | `--tertiary numbered`, and the way has a road number (`ref`) | 3 |
| | `--tertiary numbered`, no number | like `residential` |
| `residential`, `unclassified`, `road`, `service` | `maxspeed` of 20 mph (32 km/h) or less | 5 |
| | any other | 4 |
| `living_street` | `maxspeed` of 20 mph or less, or none | 5 |
| | a higher one | 4 |
| any of these | private or gated: a destination, no way through | 6 |
| `pedestrian` | a line, no square; 3.3 | 6, closed to cars |

**Colours from 100 to 500 m** (FW-0114): class 0 yellow with red edges and the widest, a slip road of class 0 red; 1 red and 2 yellow, equally wide; 3 yellow and narrower; 4 and 5 brown and the same to the pixel; 6 dark grey, the thinnest or as thin as 4.

OSM calls more streets tertiary than the official discs have in class 3: in the box of the test map 40 of 83 km on CD 21462. No tag tells which. None of the tertiary ways there has a road number,
nor has one around Kidbrooke or at junction 3 of the M25, so in these places `numbered` turns every tertiary road into a local street, through roads such as Leesons Hill, Southborough Lane and Elmstead Lane too.
The checker needs the same `--tertiary` as the build.

**From 1 km up only the classes 0 to 2 are drawn**, as on both discs: CD 21462 and DVD 21729 have no line of class 3 or lower on `0x16` and `0x15`, and a line of its own category for every road of class 0, 1 and 2 (`0x68`, `0x69`, `0x6A`; ROAD-0062, sampled tiles). The software draws these lines there and nothing of the street tiles (FW-0115). So tertiary and secondary roads disappear at 1 km, also some that both discs still draw there, such as the B263: they have it in a higher class.

Length in km by class in the box of each area (the street tiles reach beyond it); "before" is the map without the rules for slip roads, limits in words and pedestrian streets:

| Area (S,W,N,E) | | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|---|---|
| Chislehurst, 51.377,0.011,51.458,0.139 | CD 21462 | | 39.5 | 71.5 | 61.6 | 500.0 | 75.5 | 85.1 |
| | DVD 21729 | | 39.5 | 71.6 | 61.5 | 465.1 | 119.8 | 83.5 |
| | before | | 40.9 | 74.1 | 106.2 | 409.1 | 117.1 | 22.8 |
| | this map | | 42.4 | 72.6 | 106.1 | 407.4 | 118.0 | 23.4 |
| Kidbrooke, 51.442,-0.005,51.478,0.053 | CD 21462 | | 19.8 | 15.1 | 12.2 | 113.5 | 55.9 | 17.5 |
| | DVD 21729 | | 19.8 | 15.1 | 12.2 | 61.9 | 105.9 | 17.2 |
| | before | | 27.4 | 13.0 | 22.2 | 29.7 | 116.3 | 10.3 |
| | this map | | 30.3 | 10.1 | 22.2 | 29.7 | 116.1 | 11.6 |
| M25 junction 3, 51.372,0.168,51.408,0.226 | CD 21462 | 20.4 | 6.1 | 5.0 | 5.2 | 42.4 | 3.7 | 1.9 |
| | DVD 21729 | 20.4 | 6.1 | 5.0 | 5.2 | 43.3 | 4.3 | 2.0 |
| | before | 15.8 | 11.2 | 6.1 | 18.0 | 26.5 | 6.7 | 0.1 |
| | this map | 23.8 | 4.3 | 5.0 | 18.0 | 26.5 | 6.7 | 0.6 |

**Slip roads**, measured in the same three areas and alike on both discs. All 6.5 km of `motorway_link` are class 0 there. They have the form of way 1 onto the motorway, 2 off it, 3 from one motorway to another (forms 1 and 2 at motorways: ROAD-0063). **That a slip road of a motorway is class 0 is not true everywhere:** in the samples of ROAD-0063 only 16 of 149 segments on CD 21462 and 10 of 150 on DVD 21729 that leave or join a motorway are class 0, the others 1 to 5; what decides it was not looked into, and this tool writes 0 for all. A `trunk_link` between two trunk roads is mostly class 1 (2.1 of 3.0 km), any other mostly
class 2 (4.7 of 6.5 km, the rest class 3); its forms are 8, 9 and 10. The end of a slip road is where it first meets a road that is none. One that is open both ways is looked at end by end: with a main road at both ends it has the form between two, else the form off the main road,
the commonest one of such roads on CD 21462 (215 of 349 km).

**Limits** are read from the first of `maxspeed`, `zone:maxspeed`, `maxspeed:type` and `source:maxspeed` that has one (the last only with a country, since it can also be a year): "20 mph", "30", "30 km/h", "DE:zone30" and "FR:zone 30" are 20 mph or less, "walk" and "XX:living_street" are walking pace, and a word that is not known is no limit. The rule is the same in all countries,
so the 30 km/h zones of the continent are class 5; that was tested on tags only, no map of the continent was built. Where a whole borough has 20 mph nearly every local street is class 5: 484 of 851 km on the map around Kidbrooke, against 107 km of class 4.

What class 5 is on the official discs, measured in the box of the test map: it carries the speed value of 20 mph (5 in the low bits of `+0x0A`) on all 75 km of CD 21462 and on 119.4 of
119.8 km of DVD 21729, and no class 4 road carries it there (500 and 464 km). ROAD-0061 checks this on all tiles that touch the box, and on a sample of each disc: class 5 always has
a speed value of 5 or less. So a residential, unclassified, living_street, road or service way with a `maxspeed` of 20 mph or less that is
neither private nor gated becomes class 5 with the speed byte `0x85`. Ways tagged `tertiary` in class 3 get that byte but stay in their class, secondary roads and `tertiary_link` get neither: the official discs have tertiary roads of 20 mph in 3, 4 and 5 alike,
and class 5 is not on the map from 1 km up. On the test map 426.6 km are class 4 and 126.2 km class 5; the tool prints the km of every class, and the checker compares class and speed of
these streets with the tags.

The discs are older than the 20 mph zones of today's OSM. Under the roads of the test map the rule finds 65 % of the class 5 of DVD 21729 (2016) and 55 % of that of CD 21462 (2013), and 62 % and 31 % of
what it calls class 5 is class 5 there. A rule that also asks for speed humps on the street is right more often (82 % and 40 %) but finds less (51 % and 41 %); it was not built: the limit alone is the plainer rule, and the zones have grown since the discs were made.

What the software does with it: **it plans around class 5** (FW-0113, on a made-up map: 3.4 km around a street of 1.2 km, 2.1 km over it when it is class 4). It draws class 5 like class 4 (FW-0114),
and, run in the emulator, no claim, still takes such a street when the way round is long. On CD 21462, with only the class of one street changed from 5 to 4 by a patch:

| Street | Trip | Class 5, as on the CD | Class 4 |
|---|---|---|---|
| Sutherland Avenue | 51.45923,0.08457 to SIDCUP / MERINO PLACE | 4.9 km | 2.1 km |
| Mottingham Lane | 51.44162,0.02890 to LONDON / DOWNLEYS CLOSE | 4.1 km | 1.8 km |

The speed byte alone changed no route in seven tries.

### 3.2 Points of interest

`carin/osm/pois.py` picks the objects, `carin/serializer/poi.py` writes them. Which tags make which category is data: **`carin/osm/poi_categories.toml`**. To change it, copy the file, edit the copy
and build with `--poi-table my_categories.toml`; it replaces the table. Every category has a switch (`on`), its tags, a name for objects without one and, where wanted, a single brand; the comments in the file explain the keys, and a misspelt
key is an error. **The query fetches only what the shipped table needs:** a tag or value that is new in the copy has to be added to the block "points of interest" of `tools/build_osm_disc.overpassql` too, and
the extract fetched again, else the category stays empty or has gaps without a word. The table is read with Python 3.11 or newer; the rest of the repository, and this tool with `--without pois`, need 3.9. Only the category codes of the 2013/14 CDs can be used, because the software has their names, groups and symbols, not the disc. `--without pois` leaves all of them out.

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
Car dealers and garages of all makes are in category 11, those for motorcycles in 59, each with its brand, as on the CDs: the map is not for one make only. Without a `brand` tag a make in the name counts, unless a road is called so ("Ford Road Garage"); "Old Ford Motors" is taken for a Ford garage, also when Old Ford is the place. **V32 calls these categories "BMW SERVICE" and "BMW MOTORCYCLE SERVICE" and lists only the brand BMW in 11** (run in the emulator,
no claim: three entries around the car, of 52 on the test map; CHISLEHURST, where none is of BMW, does not offer the category). `only_brand = "BMW"` in the table leaves the others out.

**Limits of a city.** All points of one name in the list of a town share one block of 16 KB, some 200 to 290 of them; the last ones of the list are left out. So do the categories and brands of one town, some 500 brands with 18 letters each; the points of the
rarest brands are then stored without their brand. And so do the points of the smallest tile, some 580; the last ones of each category are left out. The tool names the town in each case. This was tried with made-up extracts in the builder and the checker, not in the emulator.
The checker reports a category that has less than three quarters of its objects on the disc as a fault, also when that is the reason.

With points of interest, a road that is far from all others and came into the extract only as a part of a park, a site or a historic route is left out and counted; other roads never are.

The test map has 1,926 points in 37 categories. In the same box, CD 21462 has 1,573. Numbers are CD 21462 / this map:

| | Categories |
|---|---|
| As many or more | restaurants 345 / 512, shopping 67 / 191, parks 26 / 137, churches 68 / 109, entertainment 71 / 101, sports centres 31 / 69, parking 30 / 52, business addresses 25 / 41, monuments 3 / 36, community centres 6 / 31, post offices 12 / 21, city centres 16 / 21, libraries 11 / 16, railway stations 15 / 15, golf 9 / 10, theatres 4 / 5, hospitals 2 / 4, museums 1 / 4, town halls 1 / 4, cinemas 1 / 3, law courts 1 / 2, park and ride 1 / 1 |
| Fewer | medical assistance 363 / 172, colleges and schools 149 / 146, cash dispensers 90 / 45, BMW service 78 / 52 (all makes), chemists 54 / 53, banks 30 / 21, petrol 27 / 24, hotels 19 / 11, car rental 7 / 4, places of interest 5 / 4, police 5 / 2 |
| Only here | BMW motorcycle service 0 / 3, convention centres 0 / 2, bus stations 0 / 1, tourist information 0 / 1 |

The counts say nothing about quality: OSM lists cafes and corner shops that the CD leaves out, and the CD has a telephone number for 88 % of its points.

**Speed cameras are left out.** The software has no such category. OSM's cameras could be filed under 28, the switch is in the table (`on = false`), but V32 calls that category "MILITARY BASE", shows a tank on the map and
only after that list was opened, and says nothing when the car passes such a point (FW-0112, run in the emulator). OSM also knows only a part of the cameras: 14 in this extract.

### 3.3 Pedestrian streets

How the official discs store them, measured under the 29.4 km of `highway=pedestrian` lines of today's OSM in nine places (Bromley, Eltham, the rest of the test map, Lewisham with Catford, Greenwich with Woolwich,
Swanley, Norwich, Reading, Leeds):

| | CD 21462 | DVD 21729 |
|---|---|---|
| on the disc at all | 74 % | 80 % |
| class 6, closed in both directions, the commonest form: subtype 5 (`+0x10` = `0x56`) with speed byte `0x82` | 27 % | 34 % |
| the same with subtype 6 (`0x66`), speed byte `0x82` | 13 % | 12 % |
| subtype 6, speed byte `0x85`, such as the High Street of Bromley | 2 % | 3 % |

The rest of what is there are mostly ordinary or private streets that cars may use. Under a pedestrian street that has the same name on CD 21462, 3.8 of 6.7 km are subtype 6 and the rest 5; where OSM has no name nearly all is 5. Named ones are in the lists of
streets: every run of such a street in six of the places has its link in `0x0E` (467 runs). House numbers are on 68 % of the km of subtype 6 with `0x82`, and on 9 % of those of subtype 5.

What the software does with them, run in the emulator on CD 21462, no claim; "open" is the same disc with the pedestrian part of Bromley's High Street patched to an ordinary street of class 4:

| | As on the CD | Open |
|---|---|---|
| On the map | a thin grey line at 100 to 500 m, nothing from 1 km up; subtypes 5 and 6 look the same | brown, as a local street |
| From 51.40055,0.01690 to HIGH STREET 240, at the other end of the pedestrian part | 1.7 km around it | 0.9 km through it |
| The same with only the direction bits open, or only the class changed to 4 | 1.7 km | |
| To HIGH STREET 120, in the pedestrian part | 5.2 km, the route is drawn into the street up to the house | 5.2 km |

So this map has them as class 6, closed in both directions, speed byte `0x82`, form 12, with subtype 6 where they have a name and 5 where they have none (`WALKWAYS` in `graph.py`, where another kind of way, such as footways, would be one more row).

- They are added when all decisions about the roads for cars are made, so the class of a road, private streets, barriers and turn restrictions do not depend on them. A road for cars is cut where one joins it, no more; the checker compares which streets for cars
  hang together with the input.
- Tags about cars do not matter: also where deliveries or residents may drive in, no route leads through. Private ones are left out (6 around Kidbrooke), and those that join no road of the map: 2 of 11 on the test map, 16 of 107 around Kidbrooke.
- Squares (`area=yes`) are left out, 28 on the test map and 71 around Kidbrooke; the tool counts what it leaves out. The discs have no form for them; what lies under their outlines there are the streets and paths along and across them.
- The centre of a town, and its ring on the map, stands on one only where there is no other street. On CD 21462 that is so for 15 of 26,692 rings, all on small islands such as Sark and the Isles of Scilly.

On the test map they are 0.6 km, around Kidbrooke 6.9 km, at junction 3 of the M25 0.5 km. Run in the emulator, a route from 51.4115,0.0700 to HIGH STREET 120 in BROMLEY has 5.3 km and one to HALIFAX 5.4 km (CD 21462: 5.2 and 5.4 km), both end in the pedestrian part, and on a drive there
the software says the same words as with that CD. The way to number 240 stays 1.7 km.

### 3.4 The ground

`osm/ground.py` makes the six scale layers, `osm/greens.py` chooses the parks. Roads are lines of `0x16` too, and the software draws those of class 0 and 1 from there even at 100 to 500 m, and not from the street tiles (FW-0116). So the roundabouts of these classes have to be in `0x16`;
without them junction 3 of the M25 and the Yorkshire Grey junction in Eltham had no ring. Roundabouts of class 2 are lines too, as on both discs, else the roads have a gap there from 1 to 5 km; `--rings main` leaves them out, and a map of roads alone never has them. Every other road of class 0 to 2 is a line of `0x16` and `0x15`, also one without a road number: on CD 21462 about a third of the
lines of the kind "other road" on `0x15` have none. Without these the A222 had a gap south of Sidcup at 2 and 5 km.

An estate or a hospital is a "site"; one that is also tagged as built-up land of the same shape is written as a site only, because the software drew the town on top of it.

**Long names.** A name on these layers has at most 64 letters (`LONGEST_NAME`); a longer one ends after the last whole word. On eight of the 2013/14 CDs and DVD 21729 none has more than 37. Run in the emulator, the software restarts as soon as it draws
a name of 76 letters, whatever they are, and not with 75: a park of OpenStreetMap near Walsall with such a name made the map of Birmingham (box -2.065,52.38,-1.675,52.64) restart at 52.60,-1.75 and 52.49,-1.90. That map, and one of Greater London that restarted at 51.60,-0.35, are drawn there with this limit. The checker reports a name above 75.

**Smallest areas.** Each area is measured by itself, with two exceptions: estates and other sites at most 10 m apart are measured together against the 10,000 m² of the table, and on the far layers a river or lake that OSM has in pieces counts as one water. The tool prints how many sites and waters are left out. The far layers have limits near the smallest area on the official discs (counted on CD 21462 and DVD 21729, 50.8 to 53.6 N, 3 W to 1.2 E; the table is in `ground.py`; GEO-0049 has the smallest green areas and sites of the whole discs, which are 1.55 km² and more for green on `0x15`, 1.98 on `0x1C`):

| Layer | Scales | Green | Water | Built-up | Sites |
|---|---|---|---|---|---|
| `0x16` | up to 1 km | see below | 300 m² (`--pond`) | 5,000 m² | 2,500 m², 10,000 in built-up land |
| `0x15` | 2, 5 km | 1.66 km² | 0.17 | 0.23 | 0.38 |
| `0x1C` | 10 km | 2.3 km² | 1.8 | 1.2 | 1.9 |

So the map of Chislehurst has no green at 2 km, as on both discs. On `0x15` and `0x1C` built-up land covers a park or wood that is left out for its size and lies in or beside it, as on the discs: one of at least 15,000 m² (25,000 on `0x1C`) whose outline is for half its length
within 100 m of a built-up area at least 30 times as large; enclosed fields smaller than the smallest green of the layer go too. Compared with CD 21462, 91 % of the box of the test map then has the same kind of ground on `0x15` (76 % without this rule); at the M25 it is 84 % (87 %), because the small towns there come out larger.

**Green areas on `0x16`.** OSM maps every clump of trees; the discs have few small areas, and those stand alone. Which ones cannot be told from the tags, so the rules give about as many, not the same ones:

- wood, park, nature reserve, common, village green, meadow and heath are green; gardens and grass only with a name, unless another tag makes them green. A name counts from 20,000 m² (`NAMED_FROM`), for the text on the map and for the rules that follow;
- areas without such a name that are at most 10 m apart are one area; strips, bays and holes narrower than 15 m or smaller than 5,000 m² go;
- then the smallest size: 300 m² for parks, commons and village greens, 1,000 m² for woods in town and for named grass, 2,500 m² for woods elsewhere, 5,000 m² inside a golf course or another ground;
- a small area must be 40 m from every larger one; a park must only not touch it, and one inside a golf course or ground is exempt;
- **an area of 10,000 m² or more in OSM is always drawn.** It is measured before its strips are cut;
- woods and meadows without a name along a motorway and inside its junctions are left out below 10,000 m².

`--small-parks few` draws nothing under 2,500 m², `all` everything from 500 m² (parks from 300) wherever it lies. `--meadows named` leaves meadows and heaths without a name grey. Green areas on `0x16` in the boxes of 3.1, by m²; "before" is the map before these rules:

| Area | | under 1,000 | 2,500 | 5,000 | 10,000 | 50,000 | more | all |
|---|---|---|---|---|---|---|---|---|
| Chislehurst | CD 21462 | 11 | 29 | 36 | 28 | 49 | 55 | 208 |
| | DVD 21729 | 9 | 28 | 35 | 28 | 49 | 57 | 206 |
| | before | 114 | 157 | 106 | 113 | 185 | 78 | 753 |
| | this map | 11 | 31 | 36 | 44 | 83 | 77 | 282 |
| Kidbrooke | CD 21462 | 2 | 14 | 12 | 6 | 8 | 11 | 53 |
| | DVD 21729 | 1 | 14 | 12 | 5 | 8 | 12 | 52 |
| | before | 45 | 40 | 24 | 20 | 20 | 14 | 163 |
| | this map | 4 | 9 | 9 | 10 | 13 | 15 | 60 |
| M25 junction 3 | both discs | | | | | | | 0 |
| | before | 11 | 19 | 38 | 46 | 54 | 20 | 188 |
| | this map | | 5 | 5 | 8 | 17 | 19 | 54 |

What remains at the M25 are the woods and meadows in the fields around the junction, which the discs do not have at all, and two pieces of roadside planting of about 14,000 m².

### 3.5 Fewer points

OSM has a point every 10 m of road, the discs one every 30 to 38 m. Three options say by how many metres a line can move for having fewer; 0 switches each off:

| Option | Default | What it is about |
|---|---|---|
| `--road-tolerance` | 2 m, roundabouts at most 1 m | the shape of the streets (`osm/thin.py`). 0: every point of OSM |
| `--area-tolerance` | 10 m, more on the far layers | outlines of areas. 0: the thinning by grid steps of the first maps |
| `--outline-tolerance` | that of areas | the same for parks, woods and meadows |

What does not move: junctions, points on tile edges, the cuts at house numbers, and with them turn bans and closed passages. Length and direction bytes of a street are those of the full line, and the coarse level `0x03` is made from it. A point of interest stays on its side of the road,
no two roads cross that did not, a river crosses the same streets as before, and on `0x16` the bank of a water does not move over a street beside it. Where that would break, the piece is thinned less. Built with tolerance 0 and 2, the test map had the same segments, nodes, bans, house numbers, points of interest and lengths (compared record by record).

| Test map | CD 21462 | DVD 21729 | before | this map |
|---|---|---|---|---|
| shape points per km of road | 6.9 | 10.0 | 33.8 | 7.8 |
| median distance between points | 37.7 m | 29.9 m | 10.5 m | 26.4 m |
| shape points per km of roundabout | 38 | 43 | 176 | 62 |
| image, bytes | | | 2,056,192 | 1,857,536 |

Around Kidbrooke it is 7.4 points per km (37.5 before), at the M25 8.5 (29.8). The checker takes `--road-tolerance` and `--area-tolerance`, follows every segment along its road in OSM and reports a point that lies farther away. Of the large areas it also follows the outlines in OSM and reports when more than 3 % of them have moved by more than the tolerance.

**The far scales.** From `0x15` on a road or river is the line of its streets with fewer points, on both discs: every point of it is a point of the streets, all ends and junctions are there, and between them it was thinned by distance (measured in seven areas of England). `thin.thinned_net` does the same. `--far-line-tolerance` has the metres, `--far-outline-tolerance` those for the outlines of areas, `--rings` says which roundabouts are lines:

| Layer | Scales | A road line moves by up to | before |
|---|---|---|---|
| `0x15` | 2, 5 km | 100 m | about 5 m |
| `0x1C` | 10 km | 375 m | 10 m |
| `0x14` | 20, 50 km | 500 m | 12 m |
| `0x1D` | 100, 200 km | 1,200 m | 20 m |

At 2 km, where a pixel is about 40 m, the roads lose the small bends that neither disc has there. `0x16` stays as it was: the software draws from it at 100 to 500 m as well. Outlines have no values of their own by default. `--far-line-tolerance 0 --rings main` gives the lines of before. The checker takes the same two options
and looks at every point, at the distance of the streets from the lines and at every junction.

**The look of the first maps** comes back with `--road-tolerance 0 --old-ground`. The checker has no option for `--old-ground`: it reports faults for all that the rules of 3.4 changed. For the made-up maps of section 4.1 this gives the bytes of before (`tests/test_osm_disc_check.py`). For a map from OSM it does not quite: slip roads and the reading of speed limits (3.1) have no such option, from 1 km up roads of class 3 come back only where there is ground,
pedestrian streets go with `--without pedestrian`, and the garages of all makes with a changed table (`only_brand = "BMW"`).

### 3.6 Roads at tile edges

A road that leaves a street tile is cut at the edge. Each half ends at a node of section 6, and the two nodes of a place name each other. Each segment also names the next one at its node (`+0x06`, `+0x08`).
Inside a tile these links go round and come back to the first segment; **at an edge node the last one is 0, however many segments there are** (CD 21462 and DVD 21729, ROAD-0064; [`03-road-network.md`](03-road-network.md) section 6.7).

Until now the tool put two roads that crossed an edge within about a metre of each other on one node and closed the links to a ring. On a map of the main roads around Luton that was so at two places, one of them
the M1 and a slip road beside it north of the junction with the A5 (51.9281,-0.4957). Two things go wrong there, each shown in the emulator on a made-up map of a bridge that stands on a tile edge (FW-0117; `evidence/checks/osm_disc.py`, `--map edge edges`):

| The two roads at the edge | Route |
|---|---|
| a node each | 89 km, the only way there is |
| one node, links in a ring | none |
| one node, last link 0 | 45 km, by a turn from the road below to the one on the bridge |

Near Luton a trip of 99 km along the M1 was shown as 105 km, the way around that piece of motorway; with the rules below as 100 km. The map looked the same, so nothing on the screen warns of it. A short trip need not show it either.

The tool keeps these rules (`osm/streets.py`, `osm/coarse.py`, `parser/cf1/tile00.py`):

- **One road, one edge node.** A road that would be cut where another one is already takes the next free grid step along the edge, 0.8 m on a level edge, 1.3 m on an upright one. Roads that share a node in OSM meet at that node, inside a tile.
- Roads do not meet inside a tile either when only the rounding to the grid puts their ends on one point: the later one moves by a step. On the three test areas this never happened.
- The links at an edge node end with 0 and begin with the road that points straight out of the tile.
- A node on the edge of a street tile, but inside a coarse one, has no edge bit (`0x2000`) in the coarse tile (ROAD-0065).
- Word 0 of the closing record of section 4 is 0 in a street tile; in a coarse tile it is the start node of the last segment (ROAD-0066).
- A roundabout has the form of way 12, never that of a motorway or a slip road (ROAD-0067).

The checker tests each from the bytes of the disc, with code of its own: "node chains", "edge nodes", "false junctions" (needs `--osm`), "edge bit", "closing record", "roundabouts". With `--chains` it looks at the road tiles alone, for any disc, in
about 3 minutes for a CD: CD 21462 has no fault, and 7,572 edge nodes with more than one segment (whether the roads meet there was not looked at). With `--junctions` it does the same for
a map of this tool, where such a node is a fault, and with `--osm` it also looks for false junctions, and names the segments whose road it does not find ("road shapes"); that is for large maps, on which the whole check takes long. "Unusual, no fault" counts what the discs do not have or hardly have but the software was not seen to mind: street tiles of more than 16 KB, nodes
that can only be entered or only be left, two segments with the same ends and bearings, segments of 1 m, nodes of more than 7 segments, dead ends of the coarse level where streets go on.

### 3.7 Larger maps: PBF, `--jobs`, `--timing`

An Overpass answer for a county has hundreds of MB. For such a map the tool reads an OpenStreetMap file in PBF, as download.geofabrik.de has them, and takes from it what the query would give for the box (`osm/pbf.py`):

```sh
osmium extract --strategy smart --option types=multipolygon,boundary,site --set-bounds -b -0.28,50.89,0.69,51.77 country.osm.pbf -o cut.osm.pbf
python tools/build_osm_disc.py cut.osm.pbf --box=-0.17,50.96,0.575,51.70 --donor dataset/GBR_IR_13_14.img --place Sevenoaks --region Kent \
    --out build/osm_disc/map.iso --jobs 2 --timing
```

- **It needs `--box` and the package `osmium`, 4.0 or later.** Its wheel needs the system library libexpat, which small container images lack (Debian: `libexpat1`); the tool says so. The file has to be sorted, as downloaded ones are.
- **Cut with a margin of some 7 km and with `site` among the types**, as above. Towns are looked for up to 6 km around the box, and a large site such as a university is placed by all its parts. Without the two the map depends
  on how the file was cut. `--set-bounds` writes the box into the file; only a map in cells (3.9) asks for it.
- For boxes of 18 and 27 km in south-east London the image from the PBF and the one from a JSON answer to the query, made from the same file by another program, are the same byte for byte.
- **Regions.** A town gets its region from the boundary of level 6 or 5 around it. A county that lies around the whole box is found only when the file has all of its boundary; a cut file mostly has not. Then the town goes to `--region`, and the tool lists these towns.
- **A new rule that reads a tag needs it in three places:** in the query; in `TAGS_READ` of `osm/extract.py`, since all other tags are dropped while reading (those of the table of points of interest and `addr:*` are kept by themselves); and, when it decides which objects are taken, in
  the conditions of `osm/pbf.py`. A missing entry gives no error, the rule just never sees the tag. Tests in `tests/test_osm_extract.py` read and draw a map and compare what was asked for with what is kept.
- The checker reads JSON only. For an image made from a PBF there is no answer to compare with unless you fetch or make one; without `--osm` it checks the structure. A map cut out with `--box` from a larger file needs `--partial`.

`--jobs N` shares the work out to N processes. The image is the same for every N. It works on Linux only, elsewhere the tool says that it does nothing. It helps little above 2, since most of the time goes into steps that one process does. The checker has it too, with the same report. `--timing` prints the seconds and the
largest memory of each stage, those of the process that reads a PBF apart. The processes of `--jobs` are not counted; to plan how many builds fit side by side, measure the container (`/sys/fs/cgroup/memory.peak`).

Seconds and MB of the largest process, single runs in a container with 4 processors on a machine with other work:

| Map | Input | Before the work on speed (8b88071) | Now | With `--jobs 2` |
|---|---|---|---|---|
| 18 x 18 km, south-east London | JSON | 96 s, 1,089 MB | 39 s, 372 MB | |
| 27 x 27 km | JSON | 300 s, 3,200 MB | 96 s, 771 MB | |
| 36 x 36 km | JSON | 424 s, 3,697 MB | 118 s, 914 MB | |
| Kent, 11,678 km of roads | JSON | 618 s, 3,884 MB | 149 s, 1,001 MB | |
| Kent | PBF | | 159 s, 1,342 MB | 139 s, 1,271 MB |
| full cell, 52 x 82 km, 21,482 km of roads | PBF | | 382 s, 2,702 MB | 318 s, 2,702 MB |

All processes of the full cell together had 2,794 MB, with `--jobs 2` 3,580 MB. The rows for JSON were measured just before the repairs named below, which changed the time of the 18 and 27 km maps by a few seconds at most.

Of the 380 s of the full cell, reading the file and making roads, places and points of interest of it takes 200 s, the ground 111 s, all other steps together 69 s.

The ground relies on how GEOS works, in one step: the built-up land is grown group by group, which is much faster than at once, and is the same only because GEOS gives the parts in a known order and rounds its answer in a known way (`_grown_by_groups` in `osm/ground.py`; seen with
shapely 2.2.0). `test_land_grown_in_groups_is_that_grown_at_once` compares both ways; it is the one to look at when a new shapely changes a map. Near 0 N 180 W, the zero point of the map units, the two differ in the last digits.

The checker, with `--osm`, on maps built from JSON answers: 18 km 37 s and 1.3 GB (before: 237 s), 27 km 82 s and 3.2 GB (before: 284 s), 36 km 108 s and 4.0 GB, Kent 162 s and 6.8 GB.

Until now it reported faults on larger maps than the test areas, 3 at 18 km and 117 at 27 km; now it reports none on these two. Most of its kinds of fault were false alarms of the checker, such as winding streets that the grid makes 1 % longer. Three were faults of the builder, now repaired:

- House numbers counted out along an `addr:interpolation` line outvoted the real houses at the next corner, which were then dropped as slips of the mapper. That was most of it: 98 of 117 faults at 27 km. In the emulator number 12 of Brokesley Street in London became 40 without a message; now it is 12.
- A school or university in several places was put in the middle between them, kilometres from each. It now lies at the largest one, and is left out when that is not on the map.
- A common or meadow that is tagged as grass or a garden too was left out when it had no name.

The test areas have none of these places; their images did not change by a byte.

### 3.8 A part of a map: the table of the whole

`read_extract` can read a part of a map so that its roads come out as in the whole (`osm/national.py`). `tools/build_osm_disc.py` has no option for it and makes every map in one piece; 3.9 uses it.

```python
make_national(elements_of_the_whole, table).save(folder)
data = read_extract(elements_of_the_part, table, national=load_national(folder))
```

`make_national` has the whole map in memory. `osm/light.py` makes the same table from a file in PBF, the same in every byte of its files, and keeps of each object only what the table needs; 3.9 uses that one. **It calls the same rules but puts them together in its own way, so a change in how `pbf_elements`, `read_extract`, `split_ways` or
`_Streets` work has to be made there too.** `tests/test_osm_light.py` compares the two on invented maps, one for each thing that is easily lost and 120 drawn by lot.

A part has all its roads whole, and still some of them cannot be judged from it. The table holds the answers of the whole map:

| In the table | Why a part cannot know it |
|---|---|
| unnamed service roads that are on the map, private ones too; roads that are no way through | both depend on which net of streets is the largest |
| what becomes of each barrier, and the closed nodes | a gate closes when its two sides meet elsewhere, however far away |
| what a slip road is for | that is decided at the end of a chain of slip roads |
| the nodes where roads meet | the next junction of a road can be kilometres beyond the part |
| pedestrian streets that hang on the map, and where they cut roads | the same two reasons |
| town, district and region of every piece of road | the addresses of a whole postcode district vote on its town, the roads of a whole town on its region |
| points of interest, each with its road | that of large grounds, or of a school with several sites, can lie far beyond the part |
| places, and the town centres (category 48) | a centre must be 1.2 km from a better one, and that one from the next |
| roads left out as far from all others | a part does not see what is far |
| the latitude by which distances are measured | it is that of the first road |

The table is made by the same rules as any map, in one process, and a map that is given its own table is the same byte for byte (the three test areas, a box of one of them, and Kent). The tertiary rule and the turn restrictions are worked out for the part itself. House numbers and the ground are not in the table: they need
a margin around the part, 2,000 m in the runs below. The part has to be read with the same options as the whole, and a road that the table does not have, or has in other pieces, is an error.

A point of interest is in every part that has its road, and in no other way: a part that searched the road itself and lacked the right one would take another, and that road would keep shape points beside the object (section 3.5), so the street tile would be another one too. What the reports say about points of interest left out is about the whole map.

| Map | Pieces of road, junctions, points of interest | `make_national` | `national_of_file` |
|---|---|---|---|
| Kent, box 0.03,50.91,1.45,51.49 | 177,145; 159,082; 15,842 | 78 s, 1,313 MB | 48 s, 527 MB |
| Birmingham, box -2.065,52.38,-1.675,52.64 | 121,114; 104,723; 15,648 | 80 s, 948 MB | 57 s, 537 MB |
| Greater London, box -0.50,51.29,0.30,51.69 | 359,859; 309,401; 68,811 | 197 s, 2,405 MB | 139 s, 707 MB |
| Great Britain | 6,209,836; 5,513,711; 593,290 | not tried | 31 min, 5,021 MB |

The files of each of the first three are the same from both. Those of Great Britain have 342 MB; to load them takes a cell 0.5 s and 125 MB. Most of its time is the reading, 15 minutes, and most of its memory the positions of 238 million nodes, 16 bytes each. While it is made it needs 1.3 GB of disk in the folder of the job.

The index of the positions is the kind `sparse_mmap_array` of osmium, which grows in its place: 140 million positions take 2.3 GB at most, and the 293 million nodes of Britain and Ireland 4.8 GB. Where osmium does not have it (it needs Linux) the reader takes `flex_mem`, which copies itself at every power of two: 130 million take 2.2 GB and 140 million 4.3 GB, and
beyond 268 million it would be more than 8 GB.

**A map with Ireland on it takes very long.** The search for the service roads that join a street to the largest net starts again from every node of the net it is in, and on an island without a road to the largest net that is the net of the island, once for every group of streets that joins it. An invented island of 200,000 streets with 40 such groups takes 32 s, the same groups on
the main land 2 s; the roads of Britain and Ireland were not done after 19 minutes, those of Great Britain take 5.

**Great Britain** was cut out of the file "Britain and Ireland" of download.geofabrik.de by the boundary relations of England, Scotland and Wales (`osmium getid -r -t`, then `osmium extract -p`, 23 and 63 s, 4.2 GB). Northern Ireland, the Isle of Man, Jersey and Guernsey are in that file and have boundaries of their own, so they are left out this way; a box cannot do
that, since Northern Ireland lies beside Scotland. Which of them belong on a disc is not decided.

**Kent** (11,678 km of roads): the table has 9.3 MB in files. Four parts of 2^20 units (21 x 13 km) that meet at 51.271,0.505 were read from the same file, each with a margin, and their street tiles compared with those of Kent in one piece, before links between tiles are set.
Of 485 tiles the same byte for byte:

| Margin | With the table | Without |
|---|---|---|
| 2,000 m | 485 | 405 |
| 1,000 m | 485 | 362 |
| 300 m | 485 | 308 |
| 0 | 482 | 295 |

From 300 m on the house numbers, turn restrictions and closed barriers are the same as well. Without a margin houses and a road just beyond the edge are missing; two more tiles then have the same bytes and other house numbers, which are in a block of their own. The 4,947 points of interest are the same with every margin.

Two denser places were tried the same way. Four parts of 2^20 units in Birmingham and four of 2^19 at the Thames in London, with 2,000 m, have all 512 and all 256 street tiles as in one piece, house numbers included. With 300 m
it is 510 and 247: the others have other house numbers. So that margin is enough for Kent and not for every place. The points of interest are the same with both.

Parts are joined to one image in 3.9. Not done: the ground of a part, which is not that of the whole at any margin tried.

### 3.9 A map in cells

`tools/build_osm_country.py` builds a map in cells, each in a process of its own, and joins them to one disc. **The image is the one that `tools/build_osm_disc.py` makes of the same box, byte for byte**, when both have the same grid and tile size.

```sh
python tools/build_osm_country.py all WORK cut.osm.pbf --box 0.03,50.91,1.45,51.49 --donor dataset/GBR_IR_13_14.img --place Maidstone --region Kent \
    --cuts WORK/cuts --out build/osm_disc/kent.iso --jobs 2 --timing
```

`all` does the steps below one after the other, `--jobs` cells at a time. Each step is a process of its own and can be called alone too, as `job WORK MAP ...`, `cut WORK`, `cell WORK 1_2`, `ground WORK`, `join WORK`, `link WORK 1_2`, `image WORK --out MAP.iso`; `list WORK` prints the names of the cells and `report WORK` says
what is on the map.

| Step | What it does | What it writes |
|---|---|---|
| `job` | What all cells share: the options, what is taken from the donor, and the table of 3.8. It goes through the file of the whole map four times. Its memory grows with the number of nodes in the file | `job.json`, `donor.pickle`, `national/` |
| `cut`, with `--cuts` | A file with map data for each cell, those that are missing | the folder of `--cuts` |
| `cell`, for each | The street tiles of a cell without links, and tables about them. It reads nothing of the other cells | `cells/1_2/` |
| `ground` | The six scale layers of the whole map, in one piece. It reads the whole map once more, all of it into memory | `ground/` |
| `join` | From the tables of all cells, without their street tiles: where every block is on the disc, the coarse level, the lists of streets and of points of interest, all indexes. Its memory grows with the map, see below | `join/` |
| `link`, for each | The links between the street tiles of a cell, and to those beside them, whose places it finds in the tables of the other cells; their final bytes | `links/1_2/` |
| `image` | All blocks at their places, the CD-ID, the files around them. It is written into the file block by block, under another name until it is whole | the image, `image.json` |

- **A cell** is a square of 2^21 CARIN units (`--cell-side`; 26 x 42 km at 51 N), counted from the south-west corner of the map's grid: `1_2` is the second column, the third row. It owns the street tiles whose south-west corner is in it. It reads its square and 2,000 m around it (`--margin`), with every object whole.
- **Tiles have one size** in the whole job (`--tile W,H`). The map in one piece takes smaller ones when one is too large; here that is an error which names the cell and the tile, since a cell cannot know of the others.
- **A house or a point of interest** belongs to the tile of its road, wherever it stands itself.
- **A cell without roads**, at sea, has files with nothing in them.
- **`--cuts FOLDER`** gives each cell a file of its own, `1_2.osm.pbf`, cut as in 3.7 with some 7 km around the cell. Without it every cell looks through the whole file, which a large map does not allow: a cell of Greater London with 501 segments took 66 s and 764 MB for a file of 133 MB. The files of the cell are the same. `cut`, or `all` after the job, makes the files that are not there, with the command `osmium` (package osmium-tool); one that you put there yourself stays, and `cut` names it: nothing can tell whether it is from the same map data, and a street that it lacks is missing on the disc, mostly without a word. A file
  that was cut closer than the cell reads, or does not say its box (`--set-bounds`), is an error: what is missing in it would be gone from the disc without a word.
- **What is finished is not made again.** Every folder has a `done.json` that comes last and says what it was made from: map data, options, tables, the source of the program, the versions of Python, numpy, shapely and osmium where a step uses them, the files of the steps before. If one of them is another now, the step is done again, and only what follows from it: with another option for the ground
  the street tiles and their links stay as they are. So after a fault the same line goes on where it stopped.
  After a new `job` with other options each later step refuses to go on from the old cells. Only `cell` looks at the files of `--cuts`: after another cut, run `all` or the cells again.
- **A damaged file is found.** A step compares the sha256 of what it reads from the steps before. When a file is another one, as after a power failure, the step names it and stops, and the next run makes it again.

**Cutting the map** (`osm/cuts.py`). One `osmium extract` needs 4.1 GB with the ids that OpenStreetMap has now, however small the box is, because it keeps marks for every id there can be; four boxes in one call ended at a limit of 9 GB. So there is one box at a time. A large file with many cells is cut in two first, and the halves again, which reads the whole
file only twice. A file is written under another name and gets its own when it is complete; `marks.json` says from which map data and with which box each was made, so a run that was broken off goes on, and one with another map or margin makes them again. It has the sha256 of each cut too: a cell refuses one that is not what was written, such as one that lost its end, which can still be read, and gives it the name `damaged.1_2.osm.pbf`; the next run cuts it again. To put a file of your own in the place of a cut, take its cell out of `marks.json`. Cells that read no road, by the table of the whole map, get a file with nothing in it.

| | Cells of 2^21 units | Time | Memory | Cuts |
|---|---|---|---|---|
| Great Britain, a file of 2.2 GB | 840, of them 485 without roads | 28 min, 9 of them for 64 parts in between | 4,156 MB | 6.5 GB, the largest 149 MB |
| The square in south-east England below, 424 MB | 16 | 93 s | 4,091 MB | 0.7 GB |

The files are described at the head of `osm/cells.py` and of `osm/join.py`. The tables of a cell are about its own tiles only, so counts add up over the cells. Some files are
pickles, which can run code: read only what you made yourself. They hold map data, and `donor.pickle` bytes of the donor, so they stay private like the images.

**The size of a map.** The square of all cells is one block of the index, and with street tiles of the usual size it can be 2^23 units long, 168 km from south to north and 106 from west to east at 51 N. `job` refuses a larger one; a map of more than about 1.5 degrees would get one.

**The largest square that is possible**, `--grid 163840000,282853376,8388608`, box -0.508,50.914,0.999,52.42: Greater London, Kent as far as 1.0 E, Essex, Cambridge. All of London and all of Kent together are 137 km wide and do not fit. Only `job`, `cut` and the cells were run, two cells at a time; there is no image of it.

| | Time | Memory |
|---|---|---|
| `job`: 1,007,817 pieces of road, 123,610 points of interest | 345 s | 1,286 MB |
| `cut` | 93 s | 4,091 MB |
| 14 cells outside inner London, each | 15 to 54 s | 438 to 748 MB |
| The two cells of inner London, each with 1,019 street tiles and some 183,000 segments | 141 and 146 s | 1,469 and 1,487 MB |
| All 16 cells | 355 s | |

These are 14,610 street tiles with 851,804 segments and 58,683 km, 274 MB in files. **Street tiles of the usual size do not work there:** one in inner London, with 1,687 segments, would have 65,656 bytes, 121 more than its offsets can name. The cells were made with `--tile 65536,65536`, half as wide, which the index still holds.

**Memory of `join`, `link` and `image`.** The join loads one kind of table at a time, cell by cell, and keeps of it what it needs in arrays: a street takes some 40 bytes besides its name (`osm/packed.py`), a main road some 260 (`MainStreets` in `osm/coarse.py`), and a town is made into objects only while its list is made or written. Finished blocks go to a file at once (the sink of
`serializer/database.py`). The image takes them from there to their places; then it is read once for the CD-ID and once for its sha256. Both give the bytes that they gave when everything was in memory. Largest memory of a process, before and after that change:

| | Street tiles, points of interest | `join` | `link`, by cell | `image` |
|---|---|---|---|---|
| Birmingham, box -2.065,52.38,-1.675,52.64 | 411; 15,646 | 163 MB, now 72 (2 s, now 3) | 92 to 156 MB | 71 MB, now 48 |
| Kent, box 0.03,50.91,1.45,51.49 | 1,826; 15,842 | 203 MB, now 74 (2 s, now 4) | 66 to 169 MB | 86 MB, now 48 |
| Greater London, `--tile 65536,65536` | 1,629; 68,810 | 540 MB, now 164 (10 s, now 14) | 47 to 348 MB | 145 MB, now 48 |
| An invented country, no map data | 67,584; 593,260 | 5,372 MB, now 847 (137 s, now 136) | not run | 1,610 MB, now 65 |

`link` is as it was; what it needs follows from its cell, not from the map.

**The invented country** is there because no country was built yet: tables of 132 cells as large as Great Britain is by Kent, 37 times as much (1.0 million runs of named streets, as many names with their places, 608,256 segments of main roads, 24,000 towns; the real one has 593,290 points of interest, the other numbers are estimates). Names, towns and roads are drawn by
lot. It leaves out the cells, the ground and the links themselves (their blocks have random bytes), and its index has a block for every 2^21 units, which a disc of ours cannot have yet. Its main roads are a cross in every tile, so the coarse level is more regular than a real one; and its largest town has 52,912 points of interest, London 49,351. So **a real
Great Britain is not measured**, and 847 MB is an estimate for its join. The disc blocks that the join places are the same from both versions there too, and so is the image of 806 MB.

**The same object in two cells.** Points of interest come from the table of the whole map, so every object has one road and is in one cell. Should two cells have it all the same, the join keeps it once in each category: at the road that is nearest, of equally near ones at that with the lower key.

**Kent in cells**, from the PBF of 3.8, two processes at a time, all cells reading the whole file:

| | Four cells of 2^20 units that meet at 51.271,0.505 | All eight cells of 2^21 units |
|---|---|---|
| Image, against the map in one piece | the same, 6,621,184 bytes | the same, 21,002,240 bytes |
| `job` | 40 s, 587 MB | 75 s, 1,331 MB |
| One cell | 29 to 33 s, 493 to 528 MB | 31 to 41 s, 519 to 600 MB |
| `ground` | 52 s, 593 MB | 110 s, 958 MB |
| `join` | 1 s, 90 MB | 2 s, 201 MB |
| `link`, one cell | 0.5 to 0.7 s, 60 to 92 MB | 0.2 to 0.9 s, 64 to 167 MB |
| `image` | 0.7 s, 56 MB | 0.3 s, 84 MB |
| All steps | 162 s | 341 s |
| The map in one piece | 74 s, 591 MB | 168 s, 1,398 MB |

For Kent the cells are slower than one piece, since every cell looks through the whole file; with a file for each cell (`--cuts`) all cells took 69 s instead of 152, and 31 s to cut them by hand. The `job` of the table above still had the map in memory; its table takes 48 s and 527 MB now, and `join` and `image` need less too, see above. The cells are there for maps that do not fit one process. The files of Kent: `national/` 9 MB, `cells/` 42 MB, 34 of them street tiles,
`ground/` 3 MB, `join/` 7 MB, `links/` 12 MB.

Both images pass `check_osm_disc.py` without `--osm`, and with `--junctions`. The smaller one was run in the emulator: accepted, map drawn, and a route of 3.8 km from 51.2730,0.4880 to Week Street in Maidstone, in the cell to the east, was found. Kent has no turn restriction that leads into another street tile. A map of Birmingham has one, at 52.48 N, 1.918 W; with a border of cells laid there its image is the one of the map in one piece too. The rest was tried on an invented map
(`tests/test_osm_country.py`, `tests/test_osm_join.py`), which is compared with one piece as a whole image, with several options.

Not there yet:

- **The ground is one piece**, so `ground` needs the memory for the whole map.
- **All street tiles have one size**, and all cells lie in one square of the index, the grid of the map. Neither is enough for a country.
- **The checker reads the whole image at once**; it knows no cells.
- The largest map that was built this way is Greater London (box -0.50,51.29,0.30,51.69, 316,817 segments, eight cells): the same image as in one piece, with 2.7 GB for `ground`. Two runs of one step in the same folder at the same time write over each other; nothing stops that.

## 4. What the software does with it

### 4.1 Claims

The checks build discs of their own from made-up maps in the North Sea with the same code and donor (`evidence/checks/osm_disc.py`; FW-0089 mostly uses original
discs). FW-0090 to FW-0095 are about 13 roads and nothing else, FW-0096 to FW-0117 about the maps of `evidence/checks/invented_map.py`: one with ground, two towns, house
numbers and a street for every rule about driving, the same with points of interest and a slow road, two long ones, one road whose class is changed from disc to disc, and a bridge on a tile edge. For a rule the check compares the length of the route with that on the same map without the rule.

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
| The colour and width of a road at 100 to 500 m follow its class (3.1) | FW-0114 |
| At 1, 2 and 5 km the roads are the lines of `0x16` and `0x15`, in the look of their category; the class of the street does not matter | FW-0115 |
| **Roads and roundabouts of class 0 and 1 are missing at 100 to 500 m when `0x16` has no line for them**; class 2 and lower come from the street tiles | FW-0116 |
| **Links that form a ring at an edge node cost a trip of 89 km its route.** When they end with 0 there is one, but two roads on one edge node are then joined, also when they only cross: 45 instead of 89 km (3.6) | FW-0117 |

`evidence run --only FW-0089` runs one of them (`evidence/README.md`); the commands are in `evidence/claims/firmware.toml`. When a map gets new
block types, `evidence/checks/osm_disc.py` ends with an error (code 3) until its `TYPES`, `expected_types` and the claims fit again.

### 4.2 The map of Chislehurst: run in the emulator, no claim

`IMG` is the test map, `ROUTE` is `tools/unit_emulator/drive_route.py IMG --country "UNITED KINGDOM"`. The commands need what the
[README of the emulator](../../tools/unit_emulator/README.md) lists. **Always give `--pos`:** the default position lies outside this map. No run had a processor exception.
**Repeated on the map as it is today**, with the same results: accepted and drawn, also with the car outside; OLD FARM AVENUE 222 and 999, FARRINGTON PLACE, BARHAM ROAD, HAINAULT STREET, HAYES GARDEN, HADLOW ROAD, ALBYFIELD, SIDCUP without a street, and HIGH STREET in all four places. Of eighteen trips that
were run on the map before and after the rules of 3.1 to 3.5, two changed: MERLIN ROAD NORTH in WELLING from 7.4 to 7.7 km, and HIGH STREET 120 in BROMLEY, now in the pedestrian part, from 5.7 to 5.3. All other rows, the discs built with `--without`, the small tiles and the comparison without `0x03` are from older states of the map.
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
| Roundabouts of class 0 and 1 on the two other maps: a drive of 3.7 km from the A20 over junction 3 of the M25 to ST GEORGES ROAD in SWANLEY, and one of 1.6 km over the Yorkshire Grey roundabout to YOLANDE GARDENS in LONDON, both to the end. The road line names SWANLEY INTERCHA(NGE) and YORKSHIRE GREY RO(UNDABOUT) on the way; the ring of the junction is drawn from 100 m to 1 km | `tools/unit_emulator/drive_route.py M25.iso --country "UNITED KINGDOM" --town SWANLEY --street "ST GEORGES ROAD" --track FILE --streets --speech --speed 50`; the other alike |
| Drive over 11 km with the voice into THE OAKS: the road line names the streets of the way and THE OAKS at the end, roundabouts are drawn, 16 announcements were given. What they say was not checked | `ROUTE --town BROMLEY --street "THE OAKS" --speech --streets --speed 50 --track FILE --expect result=driven --expect traps=0` |

The full map in street tiles of a quarter of the usual size (65,536 x 32,768 CARIN units), as a map with dense streets gets them, is accepted and drawn too;
five routes over it have the same lengths, and a drive to SIDCUP / HIGH STREET came to its end. No area that dense was tried itself.

The coarse level `0x03` is not what makes the routes of this map possible: 21 of 22 trips also worked without it, and the last one failed on a wrong town name. On a made-up map
of four copies of the area side by side, trips of 22 to 39 km got a route line and a distance but no arrow without `0x03`, and all three with it (FW-0106 shows the same on a made-up map). That is no refusal, and
`drive_route.py` calls it `no-route` too: only its missing `route_km` marks the page "Route planning not possible".

### 4.3 Points of interest on that map: run in the emulator, no claim

What the software does with points of interest in general is FW-0107 to FW-0112 (4.1), on a made-up map. This is what was seen on the map of Chislehurst.

`POI` is `tools/unit_emulator/poi_route.py IMG --pos 51.417,0.075`. In the unit's menus: Destination input, Information, General Destinations, then "Info on location" (nearest to the car), "Info on destination" (by town) or
"Country information". No run had a processor exception. The offered categories, the list of petrol stations with the route to HARVEST ENERGY, QUEEN MARY'S HOSPITAL and the BMW service were repeated on the map as it is today; the other rows are from older states of the map.

| Seen | Command |
|---|---|
| Around the car 7 groups with 39 entries are offered: the 37 categories, two of them in two groups. In SIDCUP and CHISLEHURST 7 groups with fewer categories, for the country one group with three | `POI`; `POI --from destination --town SIDCUP --country "UNITED KINGDOM"`; `POI --from country --town CHISLEHURST --country "UNITED KINGDOM"` |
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
- The ground is more broken up than on CD 21462: at 1 km grey gaps between the areas where that CD has solid built-up land; at 2 km few are left. Around small towns in the country the built-up
  land at 2 to 10 km is larger than on that CD. South-east of Chislehurst station several parallel tracks remain. Labels are cut off at the edge of the picture or stand under the car symbol, as on that CD; some shields and street names that it shows are absent.
- Farmland and other open ground inside the town is grey from 100 to 500 m, such as the fields at Kemnal, Hawkwood and Frognal; both discs give it the colour of the town.
- A few green areas that lie beside a larger one or are narrow are lost with the rules of 3.4, such as those at 51.40866,0.04846 (8,342 m²), 51.43384,0.10604 (6,416) and 51.40852,0.01164 (3,657).
- Shopping centres are no ground of their own; on both discs The Glades in Bromley and Leegate in Lee are.
- 25 streets are not joined to the rest; 24 of them lie at the edge of the box. The unit lists them and calculates a route (FW-0095), but no road of this map
  leads to them. Where such a route ends was not looked at.
- House numbers: two entries of three offer junctions only. There are no letters ("12A").
- Points of interest: names, categories and gaps are those of OSM. It tags a medical centre with dialysis beds as a hospital and an independent garage as a BMW dealer; a large ground has one position, at a street beside it, and one in several places that of the largest; most points have no telephone number.
- **A point of interest stands at a street of this map, and that can be far from the place.** Measured from 1,905 points on the disc to the outlines of their objects: half are within 11 m, 7 % (138) are farther than 56 m, 4 % (67) farther than 100 m, 16 farther than 200 m, the worst
  694 m, TREE CENTRE, tagged as a college, at the end of a long drive. Shops inside a shopping centre are one case: the Superdrug of Bromley stands in one, 121 m from the High Street of its address. Sites with private roads, such as a university campus, are the other. A route ends at that spot too.
  Without pedestrian streets it would be 157, 68 and 16 points; in the middle of Bromley 35 instead of 18 are then farther than 56 m, and 15 share one spot (Halifax 108 m from its place, now 18 m).
- Footways and paths are not on the map. The official discs have many of them, drawn like pedestrian streets.
- Different places can look the same in a list: 14 entries have the name, category, town and street of another one, such as two TESCO in Edgington Way or two SHELL in Sidcup Road. The lists by town show nothing else to tell them apart; the list around the car shows the distance.
- The ring of Chislehurst stands at the OSM place node on the common, not on the High Street as on CD 21462, and that of Bromley on the dual carriageway beside the pedestrian High Street. Those of New Eltham and Kidbrooke stand on trunk roads, the A20 and the A2. Not every category was opened, and no symbol was watched while driving. There are no speed cameras (3.2).
- Restrictions for certain hours, signposts, lanes and traffic message references. **So a route may still contain a turn that is forbidden at that hour.**
- Of the 60 bans about ten were seen to change a route, among them bans over a road in between. The others are on the disc, as the checker says, and were not tried one by one.
  **Three forbid turning back into the same road (`no_u_turn` with one way as `from` and `to`). Two of these were tried and changed neither route nor arrow.** The car stood on that
  road itself, so this may be a turn in the middle of the road; that this form works was never seen.
- The coarse levels `0x02` and `0x01`, packing (`COMPRESSION_FLAG` 1), and maps larger than one grid (about 52 x 84 km by calculation).
- **No country on one disc yet.** The largest map that was built is the full cell of 3.7. A larger one can be built in cells (3.9), but not yet a country: what is missing is listed there.
- On a map that is tall, house numbers and points of interest are measured with the width of a degree in its middle; 1 degree farther north or south that is about 2 % off, so a point near two streets could go to the
  other one. On the test areas (up to 0.08 degrees) it makes no difference. The distance to the coarse level (`+0x68`) and the thinning of lines use the width at the tile.
- The checker needs much memory for a large map: 6.8 GB for Kent with all its roads (3.7). An earlier version took 6 GB and 4 minutes for the main roads of Great Britain and Ireland with `--osm`, 2 minutes with `--junctions`. It was not tried on a country with all its small roads. On a map of a few hundred metres its tolerance of 0.5 % for the length of all roads is too narrow: a few grid steps exceed it.
- The checker does not judge which way the numbers run on a side of a segment whose range has numbers that were counted out between two houses, and accepts a point of interest up to 2.5 km from its object when a drive of the input leads from there to its street.
- The checker takes two roads for a false junction only where more segments end than the larger of the two junctions of OSM has roads, because two roads within a metre of each other cannot be told apart otherwise.
  Where a road of that junction is missing on the disc too, it can miss one; the missing road is then reported.
  The checks of directions, road numbers and slip roads have no such guard, so for two roads that lie that close together they can report a fault that is none.
- Offsets in a street tile end at 64 KB, about 1,700 segments on a made-up street grid. Where one tile has more, all street tiles of the map are made smaller, down to 100 x 160 m; each halving
  of their height halves the largest map too.
- A street name of 88 letters ends the software's process for the database with an exception, one of 84 does not (run in the emulator, a High Street with an invented name). The tool does not shorten street names; the longest of a road for cars in Great Britain and Ireland has 79. The checker reports one above 84. The names
  of points of interest can have up to 183 there. One of 100 letters was on the map without harm; in the menus no long one was tried.
- An entry of a street list holds 255 pieces of a street, and all entries of one name in a town have 16 KB together. Of a longer list the smallest pieces are left out; the tool names them.
  The test map has at most a few dozen.
- Values from other sources than OSM: road class, speed and form of way come from a table fitted to CD 21462 (`carin/osm/streets.py`); of the speed limits only fast trunk roads and slow streets (3.1) are used. Road numbers are read in their British form only.

- Header of a street tile: no disc shows what belongs in `+0x60` and `+0x64`, the distances to the levels `0x01` and `0x02`, when these levels are missing, since every original has all three. This map has the value `0x20C49B`
  there, more than any distance found on the discs, which the software takes as "none" (FW-0105). The bytes `+0x59` and `+0x5B` belong to the BLOCK_ID of the coarse tile above (`+0x58`), its sector and its length; those of this map are inside the range of CD 21462.
- At four places of the test map, and 15 around Kidbrooke, the coarse level ends where streets go on. On CD 21462 it never does.

Open: whether a real unit takes such a disc. The emulator knows no medium, no copy protection and no read errors.

## 6. Credits

[Issue 53](https://github.com/fdemusso/OpenCarin/issues/53) showed that a self-made map can work, on another machine, and led to this work.
[OpenLion](https://github.com/hyprninja/OpenLion) (MIT, commit e3b5607) was read for its rules about tiles and search blocks; no code was taken from it.
