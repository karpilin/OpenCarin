// The extract that tools/build_osm_disc.py makes a full map from, as an Overpass query.
//
// Replace {{box}} by the wanted area and {{placebox}} by one 6 km larger on every side, both as S,W,N,E in degrees, and send it:
//
//   sed -e 's/{{box}}/51.395,0.040,51.440,0.110/g' -e 's/{{placebox}}/51.341,-0.0465,51.494,0.1965/g' \
//       tools/build_osm_disc.overpassql > query.txt
//   curl -A osm-extract-script --data-urlencode data@query.txt -o extract.json https://overpass-api.de/api/interpreter
//
// The box stands in every statement and not in a global [bbox:], so that member ways of relations come whole. Every way comes
// with all its nodes. The answer is about 1 MB for a square kilometre of outer London. What is made of it: carin/osm/extract.py.
[out:json][timeout:300][maxsize:536870912];
// roads, whole, also beyond the box; their nodes bring gates and bollards
way[highway]({{box}})->.roads;
// turn restrictions that name one of these roads, with the other roads they name
rel(bw.roads)[type~"^restriction"]->.turns;
way(r.turns)->.turnways;
// areas: closed ways and multipolygons
(
  way[leisure]({{box}});
  way[landuse]({{box}});
  way[natural]({{box}});
  way[waterway]({{box}});
  way[water]({{box}});
  way[boundary~"^(national_park|protected_area)$"]({{box}});
  way[amenity~"^(school|college|university|hospital|grave_yard|parking)$"]({{box}});
  way[aeroway~"^(aerodrome|runway)$"]({{box}});
)->.areaways;
(
  rel[type=multipolygon][leisure]({{box}});
  rel[type=multipolygon][landuse]({{box}});
  rel[type=multipolygon][natural]({{box}});
  rel[type=multipolygon][waterway]({{box}});
  rel[type=multipolygon][water]({{box}});
  rel[type=multipolygon][amenity~"^(school|college|university|hospital|grave_yard|parking)$"]({{box}});
)->.arearels;
way(r.arearels)->.arearelways;
// railways
way[railway]({{box}})->.rail;
// places, from the larger box, so that the nearest place of a street at the edge is there
(
  node[place]({{placebox}});
  way[place]({{placebox}});
  rel[place][place!~"^(country|state|region|island|continent)$"]({{placebox}});
  rel[boundary=place]({{placebox}});
)->.places;
way(r.places)->.placeways;
// counties and the like (levels 5 and 6), the second name of a town: those around the places in the box, since a box in the
// middle of a county has no part of its boundary
node[place]({{box}})->.middles;
.middles is_in->.around;
rel(pivot.around)[boundary=administrative][admin_level~"^(5|6)$"]->.regions;
way(r.regions)->.regionways;
// addresses: house numbers, and post towns also without a number
(
  nwr[~"^addr:(housenumber|interpolation)$"~"."]({{box}});
  nwr["addr:city"]({{box}});
)->.addresses;
way(r.addresses)->.addressways;
rel[type~"^(associatedStreet|street)$"]({{box}})->.streetrels;
(
  .roads; .turns; .turnways; .areaways; .arearels; .arearelways; .rail; .places; .placeways; .regions; .regionways;
  .addresses; .addressways; .streetrels;
)->.all;
( .all; node(w.all); );
out body qt;
