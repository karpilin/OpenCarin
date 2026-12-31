# A small map disc made from OpenStreetMap

> **Status: proof of concept, run in the emulator only.** The unmodified V32 software of the RoadRunner takes the disc in
> [`tools/unit_emulator`](../../tools/unit_emulator/README.md), draws it, finds its streets and guides along routes. **Nothing was
> tried on a real unit**, and no disc was burned. The statements below have no registry claims yet; each names its command.

`tools/build_osm_disc.py` makes a whole CD image from an Overpass extract. The test map is Chislehurst (south-east London): 21 street
tiles, 3,324 segments, 772 street names, 251 km of road, 169 sectors of `/CARINDB`, an image of 618,496 bytes.

```sh
python tools/build_osm_disc.py chislehurst.json --donor dataset/GBR_IR_13_14.img --out build/osm_disc/chislehurst.iso
python tools/verify/check_osm_disc.py build/osm_disc/chislehurst.iso --osm chislehurst.json --donor dataset/GBR_IR_13_14.img
```

The query and the road filter are described in `carin/osm/graph.py`; the test map used the box 51.395,0.040,51.440,0.110 (S,W,N,E).
**The streets are complete only in that box.** The tiles reach further (51.3796..51.4503 N, 0.0279..0.1223 E), but there only the ends of
roads that run out of the box are drawn. `build_osm_disc.py` names the streets that are not joined to the rest, and says so when a map has no
road of class tertiary or higher: such a map is empty from 1 km up, and the unit starts at 1 km.

The second command checks the structure with code of its own and compares names, lengths and geometry with the extract. The image is not in the repository and must not be
published: it holds some bytes of the donor. Its map data is (c) OpenStreetMap contributors, ODbL 1.0; `/COPYRIGH` says so.

## 1. What comes from the donor

A donor is a 2013/14 BMW CD (DB-REL 34, 2048-byte units; used: CD-ID 21462). It gives constants that nobody can compute yet. No
road, name or map block is taken; the tool prints what it read:

| From | Taken | Replaced |
|---|---|---|
| `0x12` superblock | the sector, with `RECORD_SIZE_TABLE` | `BLOCK_MAP`, count of the country letters |
| `0x07` | `+0x08`..`+0x13`, four parameters per layer written, the part behind the layer directory | layer directory entries |
| one street tile | header `+0x5C`..`+0x6F` (20 bytes) | |
| `0x0A` | the 56-byte record of the country | its links |
| `/BIBLIOGR` | the text | `CD-ID` |

## 2. What is written

All blocks are plain (`COMPRESSION_FLAG` 0). In disc order:

| Block | Number | Content |
|---|---|---|
| `0x12`, `0x13`, `0x07`, `0x0B`, `0x0A` | 1 each | start blocks in sectors 0 to 4; `0x13` is a header and zeros |
| `0x0D`, `0x0C`, `0x0F`, `0x0E` | 1, 1, 1, 3 | destination entry: one town, all named streets, their links to the tiles |
| `0x00` | 21 | streets with names, joined across tile edges |
| `0x09`, `0x08` | 1 each per layer | grids of the street layer and of the layer `0x16` |
| `0x16` | 2 | the main roads as lines, for 1 km and coarser |

Around them an ISO 9660 image with `/BIBLIOGR`, `/COPYRIGH`, `/ABSTRACT` and `/CARINDB`; there is no `/CARINET`. The code is `carin/osm` (graph, tiles, the
whole disc) and `carin/serializer` (blocks, placement, search blocks, ISO 9660).

## 3. What the software does with it

`IMG` is `build/osm_disc/chislehurst.iso`, `TOOLS` is `tools/unit_emulator`. The commands need what the
[README of the emulator](../../tools/unit_emulator/README.md) lists. **Always give `--pos`:** the default position lies outside this map.

| Seen in the emulator | Command |
|---|---|
| The disc is accepted and the map drawn, without a processor exception. So these are enough: the blocks of section 2, all of them plain, an empty `0x13`, and a new `CD-ID` (98066) | `evidence/checks/unit_disc.py IMG --pos 51.417,0.075 --expect accepted --expect-map yes` |
| **The volume set identifier (PVD offset 190) must be `CARIN`.** With blanks there the disc is refused after one read; so is CD 21462 with the same change | `evidence/checks/unit_disc.py IMG --pos 51.417,0.075 --patch-file @PVD:0xBE=2020202020 --expect refused`, and the same with `dataset/GBR_IR_13_14.img` |
| Plain `0x00` tiles are drawn at 100 m to 500 m, with street names at 100 m and 200 m; the two `0x16` tiles at 1 km to 5 km | `TOOLS/trace_disc.py IMG --pos 51.417,0.075 --step scale:-1 --step scale:-1 --step scale:-1 --step scale:4 --step scale:1` |
| Up to these maps the database process asks for `0x12`, `0x07`, `0x08`, `0x09`, `0x00`, `0x0B`, `0x0A` and `0x16`, not for `0x13`. The drive delivers the whole database in 4 reads, before the menu is there | the same; `demand.csv` and `reads.csv` |
| Destination entry and a route to six streets, 1 to 3.1 km. WARATAH DRIVE and BETTENSON CLOSE cannot be entered on CD 21462; WALDEN ROAD can, and the route is 2.4 km long on both discs. `result=route` says only that a route was calculated, not that it reaches the street: ACACIA WAY, which no road of this map joins to the rest, gives a route of 5.4 km too | `TOOLS/drive_route.py IMG --pos 51.4115,0.0700 --country "UNITED KINGDOM" --town CHISLEHURST --street "WARATAH DRIVE" --expect result=route` |
| Guidance to a street that CD 21462 lacks: at 2,529 m the car is on WALDEN RD., next WARATAH DR., 0 km left; at 2,540 m it is on WARATAH DR., and the picture shows the destination symbol. With the voice (`--speech`) 8 announcements of 50 words in all were given; what they say was not checked | the same with `--streets --speech --track FILE --expect result=driven --expect traps=0`; the track is made from the OSM points of the way there. `result=driven` says only that the car came to the end of the track; the arrival is in the lines with the road and the distance |
| Guidance over 2.1 km and across a tile edge to the near end of WALDEN ROAD (the track goes on for 0.45 km): the line with the road goes from CAMDEN CL. over SCHOOL RD., ROYAL PARADE, CENTRE COM. RD., HIGH ST. and WILLOW GROVE to WALDEN RD. This drive had no voice | the same with `--street "WALDEN ROAD" --streets --track FILE --expect result=driven --expect traps=0` |
| With the car in central London, outside the map: accepted, an empty map, no exception | `evidence/checks/unit_disc.py IMG --pos 51.5074,-0.1278 --expect accepted` |

The 100 m map was also compared with the extract by pixel (tolerance 2 pixels, that is 5 m, at 51.417,0.075): 99.7 % of the pixels of the OSM road lines have a road on
the picture. For CD 21462 at the same place it is 78.6 %. The script for this is not in the repository.

## 4. What is missing

- Areas (water, green, built-up), railways, place names and road numbers on the map: the ground is one colour.
- Points of interest, house numbers, turn restrictions, signposts, traffic message references. **So a route may contain a forbidden turn.**
- Barriers: tags of nodes are not read. In the test map 46 gates and bollards lie on the roads, 9 of them bollards or closed to cars by their tags,
  **so a route may lead through a closed road.**
- Streets joined to the rest. Where an extract ends, or where an unnamed service road is left out, a street can stand alone. The unit lists it and
  calculates a route, but guidance ends on another road near the flag. In the test map these are Acacia Way, Cleeve Park Gardens, Great Thrift,
  Hazelmere Road, Little Thrift, Manor Way and Simone Close, and parts of Silverdale Road and Station Approach.
- The coarse road levels `0x01` to `0x03`, and other area layers than `0x16`. Routes far beyond the size of this map were not tried.
- Real places: every street is filed under one town, also when it lies in another. Streets with the same name are one entry, and the software chooses the part.
- Packing (`COMPRESSION_FLAG` 1): all blocks are plain.
- Values from other sources than OSM: road class, speed and form of way come from a table fitted to CD 21462 (`carin/osm/streets.py`).

Open: whether a real unit takes such a disc. The emulator knows no medium, no copy protection and no read errors.

## 5. Credits

[Issue 53](https://github.com/fdemusso/OpenCarin/issues/53) showed that a self-made map can work, on another machine, and led to this work.
[OpenLion](https://github.com/hyprninja/OpenLion) (MIT, commit e3b5607) was read for its rules about tiles and search blocks; no code was taken from it.
