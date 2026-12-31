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
// points of interest; carin/osm/poi_categories.toml says what is made of them. A tag that is new there has to be here too
(
  nwr[amenity~"^(fuel|car_rental|parking|restaurant|fast_food|cafe|food_court|ice_cream|bank|bureau_de_change|community_centre|social_centre|library|courthouse|embassy|atm|theatre|arts_centre|concert_hall|cinema|place_of_worship|conference_centre|exhibition_centre|events_venue|hospital|police|townhall|post_office|doctors|dentist|clinic|veterinary|pharmacy|ferry_terminal|bus_station|school|kindergarten|college|university|childcare|pub|bar|nightclub|casino|biergarten|vehicle_inspection)$"]({{box}});
  nwr[shop~"^(car|car_repair|tyres|car_rental|chemist|supermarket|convenience|department_store|mall|general|wholesale|variety_store|frozen_food|motorcycle|motorcycle_repair)$"]({{box}});
  nwr[tourism~"^(attraction|zoo|aquarium|hotel|motel|guest_house|hostel|bed_and_breakfast|apartment|museum|gallery|theme_park)$"]({{box}});
  nwr[tourism=information][information~"^(office|visitor_centre)$"]({{box}});
  nwr[leisure~"^(sports_centre|fitness_centre|stadium|sports_hall|ice_rink|bowling_alley|horse_riding|water_park|marina|golf_course|park|nature_reserve|common)$"]({{box}});
  nwr[club~"^(sport|bowling)$"]({{box}});
  nwr[healthcare]({{box}});
  nwr[social_facility~"^(nursing_home|assisted_living|group_home)$"]({{box}});
  nwr[office~"^(diplomatic|government|company)$"]({{box}});
  nwr[craft~"^(car_repair|car_painter)$"]({{box}});
  nwr[historic][name]({{box}});
  nwr[landuse~"^(cemetery|industrial|commercial|recreation_ground|village_green)$"][name]({{box}});
  nwr[railway~"^(station|halt)$"]({{box}});
  nwr[aeroway~"^(aerodrome|terminal)$"]({{box}});
  nwr[highway~"^(services|rest_area|speed_camera)$"]({{box}});
  nwr[barrier=border_control]({{box}});
  nwr[man_made=works][name]({{box}});
  nwr[building=theatre][name]({{box}});
  nwr[atm=yes]({{box}});
  nwr[boundary=national_park]({{box}});
)->.pois;
// not of type=route: "Watling Street" is historic, and its member ways are roads of half of England
rel.pois[type~"^(multipolygon|boundary|site)$"]->.poirels;
way(r.poirels)->.poiways;
rel[type=enforcement]({{box}})->.enforcement;      // cameras of average speed and red light schemes, where mapped
node(r.enforcement)->.devices;
node[entrance]({{box}})->.doors;                   // the main entrance of large grounds
(
  .roads; .turns; .turnways; .areaways; .arearels; .arearelways; .rail; .places; .placeways; .regions; .regionways;
  .addresses; .addressways; .streetrels;
  .pois; .poiways; .enforcement; .devices; .doors;
)->.all;
( .all; node(w.all); );
out body qt;
