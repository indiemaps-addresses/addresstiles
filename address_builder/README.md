# Independent address builder

This component builds address search separately from Fresh venue acquisition, merging,
search and releases. It has no venue-pipeline imports. `address-pilot.yml` acquires only
the Southend rectangle [0.615, 51.505, 0.825, 51.575] on Actions, using all addr:* OSM
objects rather than POI filters. This is a bounded pilot, not a national coverage claim.

Run validation: `python -m unittest discover -s address_builder/tests -v`.
Run acquisition on Actions: `python -m address_builder.acquire`.
Build from JSONL with `python -m address_builder.build --input observations.jsonl
--out new-output --build-id unique-revision --base-url https://host/immutable-revision`.
The output directory must not already exist. The search builder uses Python standard library; postcode acquisition uses pinned pyproj
3.7.2 and optional labels use the existing pinned tippecanoe compiler. FTS4/unicode61
must be enabled in SQLite. Raw acquisition and audit are saved.

## Artifact and SFOS Kartat contract (v1)

The standalone `pilot-manifest.json` is an integration fragment; it does not replace the
venue manifest. Its optional `address_search` and `postcode_search` references carry
schema, independent build_id, HTTPS URL, SHA-256, byte size, WGS84 bounds and source
dates/licences. Absent product means unavailable, not complete or empty coverage.
The build workflow initially emits review artifacts with example.invalid URLs. These
must be rebuilt with a real immutable publication path before client installation.

Each reference points to a JSON catalog (`kartat-address-v1`) of one kind. The catalog
contains chunks, exact postcode/locality routing keys and offline_bundle (all chunk IDs
and total download bytes). Chunk descriptors include compressed SHA-256/bytes,
uncompressed SHA-256/bytes, record count, actual data bounds and routing_bounds for the enclosing 0.01-degree cell. Each gzip contains a
complete SQLite database, never a range-query SQLite connection. Chunk filenames and
catalog filenames contain their content hashes. Do not overwrite released revisions.
Catalog routing is embedded for the small pilot; Europe requires a separate sharded
routing directory and measured byte limits before rollout. This first implementation
caps chunks at 2,000 rows per 0.01-degree cell, not at a guaranteed byte size.

SQLite tables:
- metadata(key,value): schema, build_id, kind.
- records(id,kind,house_number,suffix,unit,street,locality,postcode,lon,lat,precision,payload).
- FTS4 search(words), joined by search.docid = records.rowid.

`payload` holds the complete observation: source ID, licence URL/attribution when
provided, snapshot date, object date/version, raw tags and precision. House numbers,
suffixes and units are text; 12, 12A, 12-14 and units 1/2 remain distinct. Number suffixes
already embedded in source house_number remain there; they are not guessed or split.
Deduplication removes identical observations only. Different OSM objects and sources
remain candidates even when nearby. This avoids destructive building/unit merging.

One search box should search Fresh venues and typed address/postcode candidates in
parallel, displaying source and precision. Explicit parsed locality/postcode routes
before viewport. `client.route` accepts those parsed values; parsing arbitrary query
text is the SFOS client's responsibility. Normalization folds case/diacritics for text;
postcode keys also remove spaces. Apply exact number/unit/suffix predicates before
limiting text results. `client.search` is an executable reference, not SFOS integration.
Where OSM omits locality/postcode, routing cannot infer it: use focus/cell lookup or
Photon; don't fabricate geography. A global locality directory remains expansion work.

Download the catalog once, validate its referenced size/hash and schema, then download
only routed chunks. `load_catalog` verifies catalog size/hash and identity; `ensure_chunks` downloads selected
chunks on demand, reuses verified cache files and never downloads offline.
`install_offline_region` atomically pins a full verified catalog. `install_chunk` validates compressed and expanded sizes/hashes,
SQLite integrity and schema/build identity before atomic cache installation. Cache keys
are database content hashes. Client must enforce absolute download/expanded-byte limits
before trusting sizes in a catalog, coalesce downloads, cap concurrency, keep active
readers on the old revision until replacement succeeds, and evict unpinned chunks by
LRU. Missing/corrupt downloads do not erase a usable previous revision. Optional offline
region installation pins every chunk listed by offline_bundle only after all verify;
interrupted installs remain incomplete. Offline searches use cached products and report
that more results need a download. Never perform a Photon request while offline.

## Photon fallback

`client.fallback_reason`, `photon_url`, `photon_search` and `photon_results` implement
testable reference behaviour. The configured endpoint is empty by default. Trigger
online lookup for unresolved queries, missing chunks, or partial/unknown/absent coverage
at the requested location, not a country-wide blacklist. Bias by location without hard
viewport clipping. Debounce at least 400ms, cancel obsolete requests, use a bounded
response and five-second timeout, preserve local results on failures, honour Retry-After
and use exponential backoff for 429/5xx. These scheduling/UI responsibilities belong to
SFOS. Do not fetch offline bundles from the public Photon API.

Only a provider house-layer result with a house number is typed as address, and its
precision remains provider_address_unspecified: it is not automatically rooftop or
entrance precision. Streets/localities remain place_representative; postcode results
remain postcode_representative. Neither may become a house pin. Keep online provenance
and attribution visible; deduplicate only with compatible premises and location evidence.
A production self-hosted/contracted Photon endpoint must be chosen before rollout.

## Source findings, checked 17 November 2026

- OSM: https://www.openstreetmap.org/copyright — ODbL, attribution and share-alike apply
  to the derived database. Preserve raw OSM response and make the derived database
  available under ODbL. The acquisition timestamp is the source snapshot date, not the
  object's last edited date. Nodes retain osm_node precision; way/relation centers are
  geometry_bbox_center, possibly outside the building. Interpolation ways are counted
  but not expanded. AssociatedStreet relation inheritance is not implemented.
- OpenAddresses: https://openaddresses.io/ and
  https://github.com/openaddresses/openaddresses/tree/8bab7c664e8efea9ed2ccf5d41f645ce6b15aa61/sources
  — the current source catalog has no gb directory. This does not prove there are no
  historical or third-party GB outputs. Southend OA rows/licence remain unverified and
  no OA data is ingested. Individual licences need review; the collection's general
  description is not a substitute for per-source redistribution terms.
- https://postcodes.io/docs/licences/ distinguishes GB OS OpenData permission from NI
  ONSPD conditions (commercial NI use needs a separate licence). Do not generalize GB
  permission. https://postcodes.io/docs/overview/ reports August 2026 ONSPD and July
  2026 OS Open Names, with representative postcode coordinates. The pilot now independently acquires official November 2026 OS Code-Point Open GB CSV,
  checks the published MD5 and size, records SHA-256, clips SS-area representative
  points to the pilot and preserves PQI and EPSG:27700 coordinates. OS data is OGL-3.0;
  OS, Royal Mail and National Statistics attribution is included. NI is excluded. See
  https://docs.os.uk/os-downloads/products/areas-and-zones-portfolio/code-point-open
  and https://www.ordnancesurvey.co.uk/products/open-data. Datum conversion uses pyproj;
  actual selected operation is recorded. These points are never used to fill house coordinates.
- https://github.com/komoot/photon and its docs/api-v1.md — the demo service permits
  reasonable usage but can throttle/ban, has no availability guarantee and can change
  without notice. No fixed public quota is documented. Production must not depend on it.
- https://docs.protomaps.com/pmtiles/ — PMTiles is addressed by z/x/y, not address text.
  Optional address_labels (z17) and postcode_labels (z14–17) are separate PMTiles
  products, compiled and decoded on Actions. Every expected ID/property and coordinate
  is checked; maximum tile quantization error must be below 3 metres. Only numbered
  observations appear in house labels. Units remain distinct. Labels preserve precision
  and do not claim rooftop accuracy. Keep attribution visible for each enabled layer.
- https://github.com/pnoll1/osmand_map_creation — useful integration reference, not
  evidence of Southend completeness or permission to redistribute every upstream source.

## European expansion gates

Sweden, Romania, Hungary, Moldova, Ireland, Belgium and the Balkans start as unknown
coverage at location level. Run bounded OSM audits per target locality first, then
compare approved national/OA datasets by exact snapshot and source-specific licence.
The current OA catalog contains se, ro, be and some Balkan countries (bg, hr, rs, si,
xk); absence/presence of a country directory is not a measured address coverage claim.
Do not enable a country based solely on an OA directory. Keep native Unicode and raw
premises syntax, audit units and locale-specific postcode routing, shard the routing
catalog, measure chunk sizes, and publish independent region builds. Photon helps
unresolved queries but uses OSM too, so cannot guarantee filling OSM gaps.

Required before production: query parsing and regional routing directory; production Photon host; SFOS integration;
actual device checks of FTS4, downloads, cache replacement and offline bundles. No
residential completeness percentage is justified without an authoritative denominator.
