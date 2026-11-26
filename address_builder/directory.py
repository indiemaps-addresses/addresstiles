"""Small region-routing directory; catalog references remain independent of venues."""
import json
from pathlib import Path
from .build import fold, inside


def build_directory(manifests):
    configs=json.loads(Path(__file__).with_name('regions.json').read_text())
    entries=[]
    for region,config in configs.items():
        entry=dict(id=region,country=config['country'],bounds=config['bounds'],aliases=config['aliases'],coverage='unknown',products={})
        manifest=manifests.get(region)
        if manifest:
            entry['products']={k:manifest[k] for k in ('address_search','postcode_search') if k in manifest}
            entry['coverage']='partial'
        entries.append(entry)
    return dict(schema='kartat-address-directory-v1',regions=entries)


def route_regions(directory, *, locality='', country='', focus=None):
    """An explicit locality routes outside the viewport; a centre pilot is never a whole city."""
    candidates=[]
    for entry in directory['regions']:
        if country and entry['country']!=country.upper():continue
        if locality:
            if fold(locality) not in {fold(a) for a in entry['aliases']}:continue
        elif focus:
            if not inside(*focus,entry['bounds']):continue
        else:continue
        candidates.append(entry)
    return candidates


def coverage_at(directory, *, focus):
    entries=route_regions(directory,focus=focus)
    return 'partial' if any(e['products'] for e in entries) else 'unknown'
