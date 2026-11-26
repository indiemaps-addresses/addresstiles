"""Actions-only GB Code-Point Open acquisition, clipped to the Southend pilot."""
import csv
import hashlib
import io
import json
import os
import urllib.request
import zipfile
from pathlib import Path
from .acquire import BOUNDS
from .build import digest, encode, inside

API='https://api.os.uk/downloads/v1/products/CodePointOpen'
LICENCE='https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/'


def fetch(url, limit):
    with urllib.request.urlopen(url,timeout=120) as response:
        body=response.read(limit+1)
    if len(body)>limit:
        raise ValueError('Download exceeds limit')
    return body


def convert_csv(stream, transform, source_date, bounds=BOUNDS):
    rows=[]
    for fields in csv.reader(stream):
        if len(fields)!=10:
            raise ValueError('Unexpected Code-Point CSV schema')
        postcode,quality,easting,northing=fields[:4]
        if postcode.startswith('BT'):
            raise ValueError('NI outside approved GB product')
        if quality=='90' or not easting or not northing:
            continue
        lon,lat=transform(float(easting),float(northing))
        if not inside(lon,lat,bounds):
            continue
        postcode=''.join(postcode.split())
        postcode=postcode[:-3]+' '+postcode[-3:]
        rows.append(dict(kind='postcode',country='GB',postcode=postcode,house_number='',unit='',suffix='',street='',locality='',lon=lon,lat=lat,
            source='OS Code-Point Open',source_id=postcode,source_date=source_date,licence='OGL-3.0',licence_url=LICENCE,
            attribution=f'Contains OS data © Crown copyright and database right {source_date[:4]}; Contains Royal Mail data © Royal Mail copyright and database right {source_date[:4]}; Contains National Statistics data © Crown copyright and database rights {source_date[:4]}',
            attribution_url='https://www.ordnancesurvey.co.uk/products/code-point-open',
            precision='postcode_representative',positional_quality_indicator=quality,
            original_easting=easting,original_northing=northing,original_crs='EPSG:27700',raw_fields=fields))
    return rows


def main():
    if os.environ.get('GITHUB_ACTIONS')!='true':
        raise SystemExit('Bulk acquisition runs on Actions only')
    from pyproj import Transformer
    root=Path('address-input')
    metadata=json.loads(fetch(API,100000))
    downloads=json.loads(fetch(API+'/downloads',100000))
    spec=next(d for d in downloads if d['format']=='CSV' and d['area']=='GB')
    if not spec['url'].startswith(API+'/downloads?'):
        raise ValueError('Unexpected download host')
    body=fetch(spec['url'],50_000_000)
    if len(body)!=spec['size'] or hashlib.md5(body).hexdigest()!=spec['md5']:
        raise ValueError('Official postcode checksum/size mismatch')
    # Exact OSGB36 transformation provenance is retained; postcode precision remains representative.
    transform=Transformer.from_crs('EPSG:27700','EPSG:4326',always_xy=True)
    rows=[]
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        names=[n for n in archive.namelist() if n.lower().endswith('/ss.csv')]
        if len(names)!=1:
            raise ValueError('Expected SS postcode-area CSV')
        member=archive.getinfo(names[0])
        if member.file_size>10_000_000:
            raise ValueError('Postcode member too large')
        with archive.open(member) as source:
            rows=convert_csv(io.TextIOWrapper(source,encoding='utf-8-sig'),transform.transform,metadata['version'])
    if not rows:
        raise ValueError('No pilot postcodes')
    with (root/'observations.jsonl').open('ab') as output:
        output.write(b'\n'.join(encode(r) for r in rows)+b'\n')
    (root/'postcodes.jsonl').write_bytes(b'\n'.join(encode(r) for r in rows)+b'\n')
    (root/'postcode-acquisition.json').write_bytes(encode(dict(product=metadata,download=spec,sha256=digest(body),rows=len(rows),bounds=BOUNDS,transform=transform.get_last_used_operation().description)))
    print('Postcode representative points:',len(rows))

if __name__=='__main__':main()
