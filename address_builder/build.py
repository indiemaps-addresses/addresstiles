"""Build bounded, immutable FTS4 chunks from provenance-bearing JSONL observations."""
import argparse
import collections
import contextlib
import gzip
import hashlib
import json
import math
import re
import sqlite3
import unicodedata
from pathlib import Path

SCHEMA = 'kartat-address-v1'
TEXT = ('house_number', 'suffix', 'unit', 'street', 'locality', 'postcode')


def fold(value):
    value = ''.join(c for c in unicodedata.normalize('NFD', str(value)) if not unicodedata.combining(c)).casefold()
    return ' '.join(''.join(c if c.isalnum() else ' ' for c in value).split())


def postcode_key(value):
    return fold(value).replace(' ', '')


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':' )).encode()


def digest(body):
    return hashlib.sha256(body).hexdigest()


def inside(lon, lat, bounds):
    return bounds[0] <= lon <= bounds[2] and bounds[1] <= lat <= bounds[3]


def descriptor(path, base_url, **extra):
    body = path.read_bytes()
    return dict(url=base_url.rstrip('/') + '/' + path.name, bytes=len(body), sha256=digest(body), **extra)


def build(rows, out, build_id, base_url, bounds, max_rows=2000, region="southend", aliases=()):
    if not re.fullmatch(r'[A-Za-z0-9._-]+', build_id) or max_rows < 1:
        raise ValueError('Invalid build ID or chunk limit')
    if not base_url.startswith('https://'):
        raise ValueError('HTTPS artifact base URL required')
    if len(bounds) != 4 or not (-180 <= bounds[0] < bounds[2] <= 180 and -90 <= bounds[1] < bounds[3] <= 90):
        raise ValueError('Invalid WGS84 bounds')
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    audit = collections.Counter()
    records, seen = [], set()
    for raw in rows:
        audit['input_observations'] += 1
        row = dict(raw)
        try:
            lon, lat = float(row['lon']), float(row['lat'])
            if not math.isfinite(lon + lat) or not inside(lon, lat, bounds):
                raise ValueError('Outside bounds')
            for key in ('source', 'source_id', 'licence', 'source_date', 'precision', 'kind'):
                if not row.get(key):
                    raise ValueError('Missing provenance')
            if row['kind'] not in ('address', 'postcode'):
                raise ValueError('Unknown kind')
            if row['kind'] == 'postcode' and row['precision'] != 'postcode_representative':
                raise ValueError('Postcode precision')
            if row['kind'] == 'address' and row['precision'] not in ('osm_node', 'geometry_bbox_center', 'source_address_point', 'interpolated'):
                raise ValueError('Address precision')
            for key in TEXT:
                row[key] = str(row.get(key) or '')
            if row['kind'] == 'address' and not row['house_number']:
                audit['missing_house_number'] += 1
            if row['kind'] == 'address' and not row['street']:
                audit['missing_street'] += 1
            if not row['postcode']:
                audit['missing_postcode'] += 1
            if row['kind'] == 'postcode' and not row['postcode']:
                raise ValueError('Missing postcode')
            row.update(lon=lon, lat=lat)
        except (KeyError, TypeError, ValueError):
            audit['rejected'] += 1
            continue
        # Only identical observations merge. Distinct units, geometries or sources survive.
        fingerprint = digest(encode(row))
        if fingerprint in seen:
            audit['identical_duplicates'] += 1
            continue
        seen.add(fingerprint)
        row['id'] = fingerprint
        records.append(row)
    # Geographic cells bound chunk extent; record cap also bounds dense urban cells.
    groups = collections.defaultdict(list)
    for r in records:
        cell = f"{math.floor((r['lon']+180)*100)}-{math.floor((r['lat']+90)*100)}"
        groups[(r['kind'], cell)].append(r)
    catalogs = {}
    for kind in ('address', 'postcode'):
        chunks, routing = [], collections.defaultdict(set)
        for (group_kind, cell), group in sorted(groups.items()):
            if group_kind != kind:
                continue
            group.sort(key=lambda r: r['id'])
            for offset in range(0, len(group), max_rows):
                batch = group[offset:offset+max_rows]
                chunk_id = f'{kind}-{cell}-{offset//max_rows}'
                db_path = out / (chunk_id + '.db')
                with contextlib.closing(sqlite3.connect(db_path)) as db:
                    db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
                    db.executemany('INSERT INTO metadata VALUES (?,?)', [('schema', SCHEMA), ('build_id', build_id), ('kind', kind)])
                    db.execute('CREATE TABLE records(id TEXT UNIQUE,kind TEXT,house_number TEXT,suffix TEXT,unit TEXT,street TEXT,locality TEXT,postcode TEXT,lon REAL,lat REAL,precision TEXT,payload TEXT)')
                    db.execute("CREATE VIRTUAL TABLE search USING fts4(words,tokenize=unicode61,prefix='2,3,4')")
                    for row in batch:
                        cursor = db.execute('INSERT INTO records VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                            (row['id'],kind,*(row[k] for k in TEXT),row['lon'],row['lat'],row['precision'],encode(row).decode()))
                        words = fold(' '.join(row[k] for k in TEXT)) + ' ' + postcode_key(row['postcode'])
                        db.execute('INSERT INTO search(docid,words) VALUES (?,?)', (cursor.lastrowid,words))
                        for key in ('locality', 'postcode'):
                            val = postcode_key(row[key]) if key == 'postcode' else fold(row[key])
                            if val:
                                routing[key + ':' + val].add(chunk_id)
                        if row.get('country') == 'GB' and ' ' in row['postcode'].strip():
                            routing['postcode:' + postcode_key(row['postcode'].split()[0])].add(chunk_id)
                    db.execute("INSERT INTO search(search) VALUES ('optimize')")
                    db.commit()
                    if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                        raise ValueError('Corrupt database')
                body = db_path.read_bytes()
                packed = gzip.compress(body, mtime=0)
                path = out / f'{chunk_id}-{digest(packed)}.db.gz'
                path.write_bytes(packed)
                db_path.unlink()
                b = [min(r['lon'] for r in batch),min(r['lat'] for r in batch),max(r['lon'] for r in batch),max(r['lat'] for r in batch)]
                x,y=map(int,cell.split('-'))
                routing_bounds=[round(x/100-180,8),round(y/100-90,8),round((x+1)/100-180,8),round((y+1)/100-90,8)]
                chunks.append(descriptor(path,base_url,id=chunk_id,records=len(batch),bounds=b,routing_bounds=routing_bounds,uncompressed_bytes=len(body),database_sha256=digest(body)))
        for alias in aliases:
            routing['region:'+fold(alias)].update(c['id'] for c in chunks)
        sources = sorted({encode({k:r[k] for k in ('source','licence','source_date','licence_url','attribution','attribution_url') if k in r}).decode() for r in records if r['kind']==kind})
        catalog = dict(schema=SCHEMA,build_id=build_id,kind=kind,bounds=bounds,coverage='partial',completeness=None,
            sources=[json.loads(s) for s in sources],chunks=chunks,routing={k:sorted(v) for k,v in sorted(routing.items())},
            offline_bundle=dict(chunk_ids=[c['id'] for c in chunks],bytes=sum(c['bytes'] for c in chunks)))
        if chunks:
            body = encode(catalog)
            path = out / f'{kind}-catalog-{digest(body)}.json'
            path.write_bytes(body)
            catalogs[kind + '_search'] = descriptor(path,base_url,schema=SCHEMA,build_id=build_id,bounds=bounds,sources=catalog['sources'])
    audit.update(accepted=len(records),numbered_addresses=sum(r['kind']=='address' and bool(r['house_number']) for r in records))
    report = dict(counts=dict(audit),bounds=bounds,completeness=None,
        by_kind=dict(collections.Counter(r['kind'] for r in records)),
        unique_numbered_premises_keys=len({tuple(fold(r[k]) for k in TEXT) for r in records if r['kind']=='address' and r['house_number'] and r['street']}),
        by_cell={cell:dict(records=len(group),numbered=sum(bool(r['house_number']) for r in group)) for (kind,cell),group in groups.items() if kind=='address'},
        precision=dict(collections.Counter(r['precision'] for r in records)),
        by_postcode=dict(collections.Counter(r['postcode'] for r in records if r['kind']=='address')),
        warning='Counts are observations, not residential completeness; no authoritative denominator.')
    (out/'coverage-report.json').write_bytes(encode(report))
    (out/'pilot-manifest.json').write_bytes(encode(dict(schema='kartat-address-pilot-v1',region=region,**catalogs)))
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--input', type=Path, required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--build-id', required=True)
    p.add_argument('--base-url', required=True)
    p.add_argument('--bounds', nargs=4, type=float)
    regions=json.loads(Path(__file__).with_name('regions.json').read_text())
    p.add_argument('--region',choices=sorted(regions),default='southend')
    args = p.parse_args()
    with args.input.open() as stream:
        report = build((json.loads(line) for line in stream),args.out,args.build_id,args.base_url,args.bounds or regions[args.region]['bounds'],region=args.region,aliases=regions[args.region]['aliases'])
    print(json.dumps(report,indent=2))

if __name__ == '__main__':
    main()
