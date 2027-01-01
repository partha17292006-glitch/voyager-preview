# India location index

Snapshot prepared 18 December 2026. The route engine loads both JSON files offline. Coordinates are latitude then longitude in decimal degrees.

- [OurAirports](https://ourairports.com/data/) provides public-domain [airports.csv](https://davidmegginson.github.io/ourairports-data/airports.csv). Select iso_country IN, scheduled_service yes and nonempty iata_code. Key each entry by IATA code and retain latitude, longitude and airport name. Service flags are hints. Verify operating routes against dated fare results.
- [GeoNames](https://www.geonames.org/export/) provides [cities15000.zip](https://download.geonames.org/export/dump/cities15000.zip) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This adaptation filters country IN, case-folds ASCII names, excludes duplicate names and retains only coordinates. Local aliases are applied separately. Smaller settlements and ambiguous city names may require a specific airport.
- Corrected by hand on 24 December 2026: `manali`. GeoNames lists only the suburb of Chennai with that name above 15,000 people, so travelers to Manali in Himachal Pradesh were sent to Chennai.

- `world_airports.json` covers the rest of the world for the v5 engine. It keeps large and medium OurAirports entries with scheduled service, their city, country and place aliases. Indian airports are included only as a fallback for city names the directory above drops as duplicates, such as Udaipur. Rebuild it with `scripts/build_world_airports.py`. Snapshot prepared 23 December 2026. Cities with several airports need a choice.

Optional road data comes from [openrouteservice](https://openrouteservice.org/) using [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

- `rail_hubs.json` holds Indian stations with coordinates, from [datameet/railways](https://github.com/datameet/railways) (CC0, last changed August 2016). It only finds a station by its code when the timetable is not installed. Rebuild it with `python scripts/build_rail_hubs.py stations.json schedules.json`.
- `timetable.json` (not in Git) holds train times and running days from [RailGrid India](https://github.com/134shubhamyadav/railgrid-india), snapshot of 15 December 2026. No open licence is confirmed, so never commit or ship it. Build it with `python -m scripts.build_timetable`.
- `air_routes.json` holds pairs of airports in `airports.json` with a direct flight, from [OpenFlights](https://openflights.org/data). The route data is as of June 2014 and is under the [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). This derived file is under the same licence. It only decides where to look and is never shown as a timetable. Rebuild it with `python scripts/build_air_routes.py routes.dat`.
