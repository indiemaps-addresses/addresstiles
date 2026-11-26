"""Prepare a separate public pilot from verified Actions outputs; does not upload."""
import argparse
import copy
import json
import shutil
import tempfile
from pathlib import Path
from .build import descriptor, digest, encode
from .client import install_chunk


def local_file(root, spec):
    name=spec['url'].rsplit('/',1)[-1]
    if not name or name in ('.','..'):
        raise ValueError('Invalid artifact filename')
    path=root/name;body=path.read_bytes()
    if len(body)!=spec['bytes'] or digest(body)!=spec['sha256']:
        raise ValueError('Artifact checksum/size mismatch')
    return path


def prepare(source, target, base_url, venue_manifest=None):
    source=Path(source);target=Path(target)
    if not base_url.startswith('https://') or 'example.invalid' in base_url:
        raise ValueError('A real immutable HTTPS base URL is required')
    target.mkdir(parents=True,exist_ok=False)
    manifest=json.loads((source/'pilot-manifest.json').read_text())
    with tempfile.TemporaryDirectory() as cache:
        for kind in ('address','postcode'):
            key=kind+'_search'
            if key not in manifest:continue
            spec=manifest[key];catalog=json.loads(local_file(source,spec).read_text())
            if catalog['build_id']!=spec['build_id']:raise ValueError('Catalog revision mismatch')
            for chunk in catalog['chunks']:
                path=local_file(source,chunk)
                install_chunk(path.read_bytes(),chunk,catalog['build_id'],cache)
                shutil.copyfile(path,target/path.name)
                chunk['url']=base_url.rstrip('/')+'/'+path.name
            body=encode(catalog);name=kind+'-catalog-'+digest(body)+'.json'
            (target/name).write_bytes(body)
            manifest[key]={**spec,**descriptor(target/name,base_url)}
            label_key=kind+'_labels'
            if label_key in manifest:
                path=local_file(source,manifest[label_key]);shutil.copyfile(path,target/path.name)
                manifest[label_key]={**manifest[label_key],**descriptor(target/path.name,base_url)}
    for name in ('coverage-report.json','label-verification.json'):
        if (source/name).exists():shutil.copyfile(source/name,target/name)
    (target/'pilot-manifest.json').write_bytes(encode(manifest))
    if venue_manifest:
        combined=copy.deepcopy(venue_manifest)
        matched=0
        additions={k:v for k,v in manifest.items() if k.endswith(('_search','_labels'))}
        for region in combined['regions']:
            if region['id'] in ('southend-west','southend-east'):
                region.update(additions);matched+=1
        if matched!=2:raise ValueError('Expected both Southend venue regions')
        combined['address_pilot_status']='partial-observed-coverage'
        combined['address_contract']='kartat-address-v1'
        (target/'manifest.json').write_bytes(encode(combined))
    sources={encode(s) for key,value in manifest.items() if key.endswith('_search') for s in value['sources']}
    notice=['Address/postcode pilot: observed coverage only.','Derived OSM address database is available under ODbL-1.0.','https://opendatacommons.org/licenses/odbl/1-0/']
    for item in sorted(sources):
        source_info=json.loads(item)
        notice += [source_info.get('attribution',source_info['source']),source_info.get('licence_url',source_info['licence'])]
    (target/'ATTRIBUTION.txt').write_text('\n'.join(notice)+'\n')
    return manifest

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True);p.add_argument('--target',required=True);p.add_argument('--base-url',required=True);p.add_argument('--venue-manifest',type=Path)
    a=p.parse_args();prepare(a.source,a.target,a.base_url,json.loads(a.venue_manifest.read_text()) if a.venue_manifest else None)
