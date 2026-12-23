# India location index

Snapshot prepared 18 December 2026. The route engine loads both JSON files offline. Coordinates are latitude then longitude in decimal degrees.

- [OurAirports](https://ourairports.com/data/) provides public-domain [airports.csv](https://davidmegginson.github.io/ourairports-data/airports.csv). Select iso_country IN, scheduled_service yes and nonempty iata_code. Key each entry by IATA code and retain latitude, longitude and airport name. Service flags are hints. Verify operating routes against dated fare results.
- [GeoNames](https://www.geonames.org/export/) provides [cities15000.zip](https://download.geonames.org/export/dump/cities15000.zip) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). This adaptation filters country IN, case-folds ASCII names, excludes duplicate names and retains only coordinates. Local aliases are applied separately. Smaller settlements and ambiguous city names may require a specific airport.

Optional road data comes from [openrouteservice](https://openrouteservice.org/) using [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).
