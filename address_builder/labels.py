"""Optional, separately licensed high-zoom PMTiles labels; never a text search index."""
import argparse
import json
import math
import subprocess
from pathlib import Path
from .build import descriptor, digest, encode


def features(rows, kind):
    result=[]
    for row in rows:
        if row['kind']!=kind or (kind=='address' and not row.get('house_number')):
            continue
        if kind=='address' and row['precision']=='postcode_representative':
            raise ValueError('A postcode point cannot label a house')
        props={k:row.get(k,'') for k in ('house_number','suffix','unit','street','postcode','precision','source','source_id','licence')}
        props['id']=digest(encode(row))
        props['label']=row['postcode'] if kind=='postcode' else row['house_number']+row.get('suffix','')
        # Units stay separate and retained; client can suppress overlapping labels visually.
        result.append(dict(type='Feature',geometry=dict(type='Point',coordinates=[row['lon'],row['lat']]),properties=props))
    return result


def verify(path, expected, zoom):
    text=subprocess.check_output(['tippecanoe-decode',f'-Z{zoom}',f'-z{zoom}',str(path)],text=True)
    decoder=json.JSONDecoder();offset=0;decoded=[]
    def visit(obj):
        if obj.get('type')=='Feature' and 'id' in obj.get('properties',{}):
            decoded.append(obj)
        for child in obj.get('features',[]):visit(child)
    while offset<len(text):
        if text[offset].isspace():offset+=1;continue
        obj,offset=decoder.raw_decode(text,offset);visit(obj)
    index={f['properties']['id']:f for f in expected};seen=set();max_distance=0
    for f in decoded:
        key=f['properties']['id']
        if key not in index:raise ValueError('Unexpected label')
        original=index[key]
        if original['properties']!=f['properties']:raise ValueError('Label properties changed')
        x,y=f['geometry']['coordinates'];a,b=original['geometry']['coordinates']
        distance=111320*math.hypot((x-a)*math.cos(math.radians(b)),y-b)
        if distance>3:raise ValueError('Label coordinate changed excessively')
        max_distance=max(distance,max_distance);seen.add(key)
    if seen!=set(index):raise ValueError('Labels lost during tile compilation')
    return dict(decoded_unique_ids=len(seen),max_geometry_error_metres=max_distance)


def export(rows, out, base_url):
    out=Path(out)
    manifest=json.loads((out/'pilot-manifest.json').read_text())
    report={}
    for kind in ('address','postcode'):
        source=features(rows,kind)
        if not source:continue
        geo=out/(kind+'-labels.geojsonl')
        geo.write_bytes(b'\n'.join(encode(f) for f in source)+b'\n')
        path=out/(kind+'-labels.pmtiles')
        # Both products decode-verified at z17; postcode labels can start at z14.
        minzoom=17 if kind=='address' else 14
        subprocess.run(['tippecanoe','-o',str(path),'-l',kind+'_labels',f'-Z{minzoom}','-z17','--no-feature-limit','--no-tile-size-limit',str(geo)],check=True)
        report[kind]=verify(path,source,17)
        target=out/(kind+'-labels-'+digest(path.read_bytes())+'.pmtiles');path.rename(target)
        manifest[kind+'_labels']=descriptor(target,base_url,format='pmtiles',layer=kind+'_labels',minzoom=minzoom,maxzoom=17,
            build_id=manifest[kind+'_search']['build_id'],bounds=manifest[kind+'_search']['bounds'],sources=manifest[kind+'_search']['sources'])
        geo.unlink()
    (out/'pilot-manifest.json').write_bytes(encode(manifest))
    (out/'label-verification.json').write_bytes(encode(report))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--input',type=Path,required=True);p.add_argument('--out',required=True);p.add_argument('--base-url',required=True)
    a=p.parse_args();export([json.loads(line) for line in a.input.read_text().splitlines()],a.out,a.base_url)
