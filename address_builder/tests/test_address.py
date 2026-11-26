import json
import tempfile
import unittest
from pathlib import Path
from address_builder.acquire import convert
from address_builder.build import build
from address_builder.client import install_chunk, search, route, fallback_reason, photon_results, photon_url

class AddressTests(unittest.TestCase):
    def row(self, **changes):
        return dict(dict(kind='address',house_number='12A',unit='1',suffix='',street='Tést Road',locality='Southend',postcode='SS1 1AA',lon=.7,lat=51.54,country='GB',source='fixture',source_id='1',licence='test-only',source_date='2026-11-17',precision='source_address_point'),**changes)

    def make(self, root, rows):
        out=Path(root)/'out'
        report=build(rows,out,'test-1','https://example.invalid/test-1',[.615,51.505,.825,51.575],max_rows=2)
        return out,report,json.loads(next(out.glob('address-catalog-*.json')).read_text())

    def test_roundtrip_unit_number_and_remote_routing(self):
        with tempfile.TemporaryDirectory() as root:
            out,report,cat=self.make(root,[self.row(),self.row(),self.row(unit='2'),self.row(house_number='12',unit='1')])
            self.assertEqual(report['counts']['identical_duplicates'],1)
            self.assertEqual(report['counts']['accepted'],3)
            selected=route(cat,postcode='ss11aa',focus=(20,60))
            self.assertEqual(len(selected),2)
            results=[]
            for spec in cat['chunks']:
                packed=(out/spec['url'].split('/')[-1]).read_bytes()
                path=install_chunk(packed,spec,'test-1',Path(root)/'cache')
                results.extend(search(path,'test road',house_number='12A',unit='2'))
            self.assertEqual(len(results),1)
            self.assertEqual(results[0]['unit'],'2')
            self.assertEqual(route(cat,locality='SOUTHEND'),selected)
            self.assertEqual(route(cat,postcode='UNKNOWN'),[])

    def test_corruption_and_build_mismatch(self):
        with tempfile.TemporaryDirectory() as root:
            out,_,cat=self.make(root,[self.row()]); spec=cat['chunks'][0]
            packed=(out/spec['url'].split('/')[-1]).read_bytes()
            with self.assertRaises(ValueError):install_chunk(packed+b'x',spec,'test-1',root)
            with self.assertRaises(ValueError):install_chunk(packed,spec,'wrong-build',root)

    def test_no_postcode_coordinate_as_house(self):
        with tempfile.TemporaryDirectory() as root:
            _,report,_=self.make(root,[self.row(),self.row(precision='postcode_representative')])
            self.assertEqual(report['counts']['rejected'],1)
            self.assertEqual(report['counts']['accepted'],1)

    def test_geometry_and_interpolation(self):
        data=dict(osm3s={'timestamp_osm_base':'2026-11-17T00:00:00Z'},elements=[dict(type='node',id=1,lon=.7,lat=51.54,tags={'addr:housenumber':'4B','addr:unit':'2'}),dict(type='way',id=2,center={'lon':.7,'lat':51.54},tags={'addr:housenumber':'5'}),dict(type='way',id=3,tags={'addr:interpolation':'even'})])
        rows,counts=convert(data)
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0]['house_number'],'4B')
        self.assertEqual(rows[1]['precision'],'geometry_bbox_center')
        self.assertEqual(counts['interpolation_objects_not_expanded'],1)

    def test_fallback_offline_and_precision(self):
        params=dict(online=False,endpoint='https://geocoder.example',coverage='partial',resolved=False,chunks_available=False)
        self.assertIsNone(fallback_reason(**params))
        params['online']=True
        self.assertEqual(fallback_reason(**params),'missing_chunks')
        url=photon_url(params['endpoint'],'12 Road & Town',focus=(.7,51.54))
        self.assertNotIn('bbox=',url)
        self.assertIn('%26',url)
        result=photon_results({'features':[{'geometry':{'type':'Point','coordinates':[.7,51.54]},'properties':{'type':'street','housenumber':'12'}}]})
        self.assertEqual(result[0]['kind'],'place')
        self.assertEqual(result[0]['precision'],'place_representative')

    def test_postcode_product_separate(self):
        with tempfile.TemporaryDirectory() as root:
            out,report,_=self.make(root,[self.row(),self.row(kind='postcode',house_number='',unit='',precision='postcode_representative')])
            manifest=json.loads((out/'pilot-manifest.json').read_text())
            self.assertIn('postcode_search',manifest)
            self.assertEqual(report['counts']['numbered_addresses'],1)

    def test_codepoint_schema_and_precision(self):
        import io
        from address_builder.postcodes import convert_csv
        text='"SS1 1AA",10,123456,234567,"E","R","H","C","D","W"\n'
        rows=convert_csv(io.StringIO(text),lambda x,y:(.7,51.54),'2026-11')
        self.assertEqual(rows[0]['house_number'],'')
        self.assertEqual(rows[0]['precision'],'postcode_representative')
        self.assertIn('National Statistics',rows[0]['attribution'])
        with self.assertRaises(ValueError):
            convert_csv(io.StringIO(text.replace('SS1 1AA','BT1 1AA')),lambda x,y:(.7,51.54),'2026-11')

    def test_labels_keep_units_and_exclude_unnumbered(self):
        from address_builder.labels import features
        rows=[self.row(),self.row(unit='2'),self.row(house_number='')]
        output=features(rows,'address')
        self.assertEqual(len(output),2)
        self.assertNotEqual(output[0]['properties']['id'],output[1]['properties']['id'])
        self.assertEqual(output[1]['properties']['unit'],'2')

    def test_auto_download_cache_and_offline_bundle(self):
        from address_builder.client import ensure_chunks,install_offline_region,load_catalog
        with tempfile.TemporaryDirectory() as root:
            out,_,cat=self.make(root,[self.row()]);calls=[]
            def fetch(url,limit):
                calls.append(url)
                return (out/url.split('/')[-1]).read_bytes()[:limit]
            cache=Path(root)/'cache'
            ids=cat['offline_bundle']['chunk_ids']
            paths,missing=ensure_chunks(cat,ids,cache,online=False,fetch=fetch)
            self.assertEqual(missing,ids);self.assertEqual(calls,[])
            pin=install_offline_region(cat,cache,fetch=fetch)
            self.assertTrue(pin.exists());self.assertEqual(len(calls),1)
            paths,missing=ensure_chunks(cat,ids,cache,online=False,fetch=fetch)
            self.assertEqual(missing,[]);self.assertEqual(len(paths),1);self.assertEqual(len(calls),1)
            manifest=json.loads((out/'pilot-manifest.json').read_text())
            self.assertEqual(load_catalog(manifest['address_search'],fetch=fetch)['build_id'],'test-1')

    def test_publication_preserves_venue_contract(self):
        from address_builder.publication import prepare
        import copy
        with tempfile.TemporaryDirectory() as root:
            out,_,_=self.make(root,[self.row()])
            venue={'regions':[{'id':key,'search':{'build_id':'venue-old'},'build_id':'venue-old'} for key in ('southend-west','southend-east')]}
            original=copy.deepcopy(venue)
            target=Path(root)/'published'
            result=prepare(out,target,'https://cdn.example/immutable-1',venue)
            self.assertEqual(venue,original)
            combined=json.loads((target/'manifest.json').read_text())
            for r in combined['regions']:
                self.assertEqual(r['search']['build_id'],'venue-old')
                self.assertEqual(r['build_id'],'venue-old')
                self.assertEqual(r['address_search']['build_id'],'test-1')
            self.assertNotIn('example.invalid',json.dumps(result))

    def test_regional_directory_does_not_claim_country_coverage(self):
        from address_builder.directory import build_directory,route_regions,coverage_at
        directory=build_directory({'southend':{'address_search':{'build_id':'southend-1'}}})
        selected=route_regions(directory,locality='Southend-on-Sea',focus=(18,59))
        self.assertEqual(selected[0]['id'],'southend')
        self.assertEqual(coverage_at(directory,focus=(.7,51.54)),'partial')
        self.assertEqual(coverage_at(directory,focus=(-.12,51.5)),'unknown')
        self.assertEqual(route_regions(directory,locality='Chișinău')[0]['coverage'],'unknown')

if __name__ == '__main__':unittest.main()



