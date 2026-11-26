"""Bounded OSM pilot acquisition, restricted to Actions. No POI tag filter."""
import argparse
import collections
import datetime
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from .build import digest, encode, inside

BOUNDS = [0.615,51.505,0.825,51.575]
ENDPOINT = 'https://overpass-api.de/api/interpreter'


def convert(data, bounds=BOUNDS, country="GB"):
    counts = collections.Counter()
    rows = []
    snapshot = data['osm3s']['timestamp_osm_base']
    for e in data['elements']:
        tags = e.get('tags', {})
        counts['address_objects_returned'] += 1
        if tags.get('addr:interpolation'):
            counts['interpolation_objects_not_expanded'] += 1
            continue
        pos = e if e['type'] == 'node' else e.get('center', {})
        if 'lon' not in pos or 'lat' not in pos:
            counts['missing_geometry'] += 1
            continue
        if not inside(pos['lon'],pos['lat'],bounds):
            counts['representative_outside_bounds'] += 1
            continue
        rows.append(dict(kind='address',country=tags.get('addr:country',country),
            source='OpenStreetMap',source_id=f"{e['type']}/{e['id']}",
            licence='ODbL-1.0',licence_url='https://opendatacommons.org/licenses/odbl/1-0/',
            attribution='© OpenStreetMap contributors',attribution_url='https://www.openstreetmap.org/copyright',
            source_date=snapshot,object_date=e.get('timestamp'),source_version=e.get('version'),
            precision='osm_node' if e['type']=='node' else 'geometry_bbox_center',
            lon=pos['lon'],lat=pos['lat'],house_number=tags.get('addr:housenumber',''),
            suffix=tags.get('addr:housenumber:suffix',''),unit=tags.get('addr:unit',''),
            street=tags.get('addr:street',tags.get('addr:place','')),
            locality=tags.get('addr:city',tags.get('addr:town',tags.get('addr:village',''))),
            postcode=tags.get('addr:postcode',''),raw_tags=tags))
    return rows, dict(counts)


def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise SystemExit('Bulk acquisition runs on GitHub Actions only')
    regions=json.loads(Path(__file__).with_name('regions.json').read_text())
    parser=argparse.ArgumentParser();parser.add_argument('--region',choices=sorted(regions),default='southend')
    args=parser.parse_args();region=regions[args.region];bounds=region['bounds']
    root = Path('address-input'); root.mkdir(exist_ok=False)
    w,s,e,n = bounds
    query = f'[out:json][timeout:180][maxsize:134217728];nwr[~"^addr:"~"."]({s},{w},{n},{e});out meta center;'
    failures = []
    for attempt, endpoint in enumerate((ENDPOINT, ENDPOINT, 'https://overpass.private.coffee/api/interpreter')):
        if attempt:
            time.sleep(20 * attempt)
        req = urllib.request.Request(endpoint, data=urllib.parse.urlencode({'data':query}).encode(),headers={'User-Agent':'Kartat-address-pilot/1.0'})
        try:
            with urllib.request.urlopen(req, timeout=240) as response:
                body = response.read(134217729)
            break
        except (urllib.error.URLError, TimeoutError) as error:
            failures.append(dict(endpoint=endpoint,error=str(error)))
            (root/'download-failures.json').write_bytes(encode(failures))
    else:
        raise RuntimeError('All bounded OSM acquisition attempts failed')
    if len(body)>134217728:
        raise ValueError('Response exceeded bound')
    data = json.loads(body)
    if data.get('remark'):
        raise ValueError('Incomplete Overpass response: '+data['remark'])
    rows, counts = convert(data,bounds,region['country'])
    if not rows:
        raise ValueError('Empty acquisition; refusing successful coverage report')
    (root/'osm-response.json').write_bytes(body)
    (root/'observations.jsonl').write_bytes(b'\n'.join(encode(r) for r in rows)+b'\n')
    (root/'acquisition.json').write_bytes(encode(dict(source_url=endpoint,query=query,bounds=bounds,region=args.region,
        sha256=digest(body),bytes=len(body),source_date=data['osm3s']['timestamp_osm_base'],counts=counts,
        acquired_at=datetime.datetime.now(datetime.timezone.utc).isoformat())))

if __name__ == '__main__':
    main()
