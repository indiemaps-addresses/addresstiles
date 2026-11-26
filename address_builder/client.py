"""Executable reference contract for routing, verified cache and Photon fallback.
SFOS Kartat should port these semantics; this module is not its UI integration.
"""
import contextlib
import gzip
import json
import math
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path
from .build import SCHEMA, digest, fold, inside, postcode_key


def route(catalog, *, locality='', postcode='', focus=None):
    """Explicit location takes precedence over viewport. Return all matching IDs."""
    routing = catalog['routing']
    if postcode:
        return routing.get('postcode:'+postcode_key(postcode), [])
    if locality:
        return sorted(set(routing.get('locality:'+fold(locality), [])) | set(routing.get('region:'+fold(locality), [])))
    if focus:
        return [c['id'] for c in catalog['chunks'] if inside(*focus,c.get('routing_bounds',c['bounds']))]
    return []


def install_chunk(packed, spec, build_id, cache):
    if len(packed)!=spec['bytes'] or digest(packed)!=spec['sha256']:
        raise ValueError('Compressed checksum/size mismatch')
    import io
    with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
        body = stream.read(spec['uncompressed_bytes']+1)
    if len(body)!=spec['uncompressed_bytes'] or digest(body)!=spec['database_sha256']:
        raise ValueError('Database checksum/size mismatch')
    root=Path(cache); root.mkdir(parents=True,exist_ok=True)
    path=root/(spec['database_sha256']+'.db')
    # Random temporary file avoids sharing in-progress writes between requests.
    import tempfile
    with tempfile.NamedTemporaryFile(dir=root,delete=False) as f:
        f.write(body); temporary=Path(f.name)
    try:
        with contextlib.closing(sqlite3.connect(temporary)) as db:
            meta=dict(db.execute('SELECT key,value FROM metadata'))
            if meta.get('schema')!=SCHEMA or meta.get('build_id')!=build_id:
                raise ValueError('Database/catalog revision mismatch')
            if db.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise ValueError('Database integrity failure')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


def search(path, query, *, house_number=None, unit=None, suffix=None, limit=20):
    tokens=fold(query).split()
    if not tokens:
        return []
    expression=' AND '.join(token+'*' for token in tokens)
    with contextlib.closing(sqlite3.connect(path)) as db:
        # Apply exact premises constraints BEFORE LIMIT; punctuation remains meaningful.
        clauses=['search MATCH ?']; params=[expression]
        for key,value in (('house_number',house_number),('unit',unit),('suffix',suffix)):
            if value is not None:
                clauses.append(f'lower(r.{key})=lower(?)');params.append(value.strip())
        sql='SELECT r.payload FROM search JOIN records r ON r.rowid=search.docid WHERE '+ ' AND '.join(clauses)+' ORDER BY r.id LIMIT ?'
        return [json.loads(r[0]) for r in db.execute(sql,(*params,limit))]


def fallback_reason(*, online, endpoint, coverage, resolved, chunks_available):
    if not online or not endpoint:
        return None
    if not chunks_available:
        return 'missing_chunks'
    if not resolved:
        return 'unresolved_query'
    if coverage in ('partial','unknown','absent'):
        return 'local_coverage_gap'
    return None


def photon_url(endpoint, query, *, focus=None, country=None):
    if not endpoint.startswith('https://'):
        raise ValueError('HTTPS Photon endpoint required')
    params={'q':query,'limit':10}
    if focus:
        params.update(lon=focus[0],lat=focus[1])
    if country:
        params['countrycode']=country
    # Do not constrain to the viewport; remote locality searches must work.
    return endpoint.rstrip('/')+'/api?'+urllib.parse.urlencode(params)


def photon_results(data):
    results=[]
    for feature in data.get('features',[]):
        p=feature.get('properties',{}); geom=feature.get('geometry',{})
        xy=geom.get('coordinates',[])
        if geom.get('type')!='Point' or len(xy)!=2:
            continue
        lon,lat=xy
        if not all(isinstance(v,(int,float)) and math.isfinite(v) for v in xy) or not (-180<=lon<=180 and -90<=lat<=90):
            continue
        layer=p.get('type') or p.get('layer')
        kind='address' if p.get('housenumber') and layer=='house' else ('postcode' if layer=='postcode' else 'place')
        results.append(dict(kind=kind,house_number=p.get('housenumber',''),street=p.get('street',''),
            locality=p.get('city',''),postcode=p.get('postcode',''),lon=lon,lat=lat,
            precision='provider_address_unspecified' if kind=='address' else ('postcode_representative' if kind=='postcode' else 'place_representative'),
            source='Photon / OpenStreetMap',licence='ODbL-1.0',raw=feature))
    return results


def photon_search(endpoint, query, **kwargs):
    """Caller applies debounce, cancellation and retry backoff; failures preserve local results."""
    req=urllib.request.Request(photon_url(endpoint,query,**kwargs),headers={'User-Agent':'Kartat-address-search/1.0'})
    with urllib.request.urlopen(req,timeout=5) as response:
        body=response.read(2_000_001)
    if len(body)>2_000_000:
        raise ValueError('Photon response too large')
    return photon_results(json.loads(body))


def fetch_verified(spec, *, max_bytes, fetch=None):
    """Bounded download; callers may inject their native network/cache layer."""
    if not spec['url'].startswith('https://') or not 0 < spec['bytes'] <= max_bytes:
        raise ValueError('Invalid URL or size limit')
    if fetch:
        body=fetch(spec['url'],spec['bytes']+1)
    else:
        with urllib.request.urlopen(spec['url'],timeout=15) as response:
            body=response.read(spec['bytes']+1)
    if len(body)!=spec['bytes'] or digest(body)!=spec['sha256']:
        raise ValueError('Download verification failed')
    return body


def load_catalog(spec, fetch=None):
    catalog=json.loads(fetch_verified(spec,max_bytes=2_000_000,fetch=fetch))
    if catalog['schema']!=SCHEMA or catalog['build_id']!=spec['build_id']:
        raise ValueError('Catalog revision mismatch')
    if catalog['kind'] not in ('address','postcode'):
        raise ValueError('Unknown catalog kind')
    return catalog


def ensure_chunks(catalog, chunk_ids, cache, *, online, fetch=None):
    """On-demand installation; offline never fetches. Return usable paths and missing IDs."""
    paths=[];missing=[]
    for spec in catalog['chunks']:
        if spec['id'] not in chunk_ids:continue
        if not 0 < spec['uncompressed_bytes'] <= 32_000_000:
            raise ValueError('Chunk expansion limit exceeded')
        path=Path(cache)/(spec['database_sha256']+'.db')
        if path.exists() and path.stat().st_size==spec['uncompressed_bytes'] and digest(path.read_bytes())==spec['database_sha256']:
            paths.append(path);continue
        if not online:
            missing.append(spec['id']);continue
        packed=fetch_verified(spec,max_bytes=4_000_000,fetch=fetch)
        paths.append(install_chunk(packed,spec,catalog['build_id'],cache))
    missing.extend(sorted(set(chunk_ids)-{c['id'] for c in catalog['chunks']}))
    return paths,missing


def install_offline_region(catalog, cache, fetch=None):
    """Pin a complete catalog only after every chunk is verified; failed downloads don't pin."""
    from .build import encode
    import tempfile
    ids=catalog['offline_bundle']['chunk_ids']
    paths,missing=ensure_chunks(catalog,ids,cache,online=True,fetch=fetch)
    if missing or len(paths)!=len(ids):raise ValueError('Incomplete offline region')
    body=encode(catalog)
    root=Path(cache);root.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=root,delete=False) as f:
        f.write(body);temporary=Path(f.name)
    target=root/('pinned-'+digest(body)+'.json')
    temporary.replace(target)
    return target
