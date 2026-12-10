import json,tempfile,threading,unittest
from pathlib import Path
from unittest.mock import Mock,patch
import requests
from geo_search import Cities,dates,photo_page,safe_image,coordinates,distance_m,manual_center
from geo_web import make_server

class GeoTests(unittest.TestCase):
    def test_coordinates_invalid_missing_zero(self):
        self.assertEqual(coordinates(0,0),{'lat':0.,'long':0.})
        for pair in [(None,30),('',30),(True,30),(91,30),(0,181),('nan',30),('inf',30),([],30)]:
            self.assertIsNone(coordinates(*pair))
        with self.assertRaises(ValueError):manual_center(None,30)
    def test_distance_across_dateline(self):
        self.assertEqual(distance_m({'lat':0,'long':0},{'lat':0,'long':0}),0)
        self.assertAlmostEqual(distance_m({'lat':0,'long':179.9},{'lat':0,'long':-179.9}),22239,delta=2)
    def test_photo_geo_missing_and_outside(self):
        c=Mock();lo,_=dates('2026-01-01','2026-01-01')
        c.call.return_value={'items':[{'owner_id':1,'id':1,'date':lo,'lat':0,'long':0},{'owner_id':1,'id':2,'date':lo,'lat':'nan','long':0},{'owner_id':1,'id':3,'date':lo,'lat':1,'long':0}]}
        rows=photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-01')['items']
        self.assertTrue(rows[0]['has_geo']);self.assertEqual(rows[0]['distance_m'],0);self.assertIsNone(rows[1]['geo']);self.assertFalse(rows[2]['inside_radius'])
    def test_broken_preview_does_not_lose_photo(self):
        c=Mock();lo,_=dates('2026-01-01','2026-01-01')
        for sizes in [None,42,[{'url':'https://sun.userapi.com/x','width':'bad','height':100}]]:
            c.call.return_value={'items':[{'owner_id':1,'id':1,'date':lo,'sizes':sizes}]}
            self.assertEqual(len(photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-01')['items']),1)
    def test_inconsistent_empty_page_and_budget(self):
        c=Mock();c.call.return_value={'items':[],'count':100}
        result=photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-01');self.assertTrue(result['warnings']);self.assertIsNone(result['next_offset'])
        with self.assertRaises(ValueError):photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-01',offset=3000)
    def test_fingerprint_survives_date_filter(self):
        c=Mock();c.call.return_value={'items':[{'owner_id':1,'id':2,'date':0}],'count':50}
        a=photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-01')
        b=photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-01',offset=1)
        self.assertEqual(a['items'],[]);self.assertTrue(a['fingerprint']);self.assertEqual(a['fingerprint'],b['fingerprint'])
    def test_dates_inclusive_utc(self):
        a,b=dates('2026-12-01','2026-12-01');self.assertEqual(b-a,86399)
        with self.assertRaises(ValueError):dates('2026-12-02','2026-12-01')
    def test_image_allowlist(self):
        self.assertEqual(safe_image('https://sun9.userapi.com/a.jpg'),'https://sun9.userapi.com/a.jpg')
        for url in ['javascript:alert(1)','https://userapi.com.evil.test/x','https://x@userapi.com/x','http://userapi.com/x']:self.assertEqual(safe_image(url),'')
    def test_city_cache_and_ambiguity(self):
        with tempfile.TemporaryDirectory() as tmp:
            http=Mock();http.get.return_value.json.return_value={'results':[{'id':1,'name':'Город','latitude':55,'longitude':60,'feature_code':'PPL','country':'Страна'},{'id':2,'name':'Город','latitude':56,'longitude':61,'feature_code':'PPL','country':'Другая страна'}]}
            cities=Cities(Path(tmp)/'c.db',http);self.assertEqual(len(cities.search('Город')),2);self.assertEqual(cities.search('город')[0]['lat'],55);http.get.assert_called_once();self.assertEqual(cities.get('2')['long'],61)
            with self.assertRaises(ValueError):cities.get('unknown')
    def test_vk_parameters_pagination_and_filter(self):
        client=Mock();lo,hi=dates('2026-12-01','2026-12-02')
        client.call.return_value={'count':50,'items':[{'owner_id':1,'id':2,'date':lo,'text':'<script>bad</script>','sizes':[{'url':'https://sun.userapi.com/x','width':100,'height':100}]},{'owner_id':1,'id':3,'date':lo-1}]}
        result=photo_page(client,{'lat':55,'long':60},'2026-12-01','2026-12-02')
        self.assertEqual(len(result['items']),1);self.assertEqual(result['next_offset'],2);self.assertEqual(result['items'][0]['url'],'https://vk.com/photo1_2')
        client.call.assert_called_once_with('photos.search',lat=55,long=60,radius=6000,start_time=lo,end_time=hi,sort=0,count=30,offset=0)
    def test_invalid_radius_and_offset_no_call(self):
        c=Mock()
        for radius,offset in [(3000,0),(6000,-1),(6000,4000),(True,0)]:
            with self.assertRaises(ValueError):photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-02',radius,offset)
        c.call.assert_not_called()
    def test_missing_preview_and_duplicate(self):
        c=Mock();lo,_=dates('2026-01-01','2026-01-01');p={'owner_id':-10,'id':5,'date':lo}
        c.call.return_value={'items':[p,p],'count':2};r=photo_page(c,{'lat':0,'long':0},'2026-01-01','2026-01-01');self.assertEqual(len(r['items']),1);self.assertEqual(r['items'][0]['image'],'');self.assertIsNone(r['next_offset'])

class WebTests(unittest.TestCase):
    def setUp(self):
        self.cities=Mock();self.cities.search.return_value=[{'id':'1','name':'Миасс','label':'Миасс, Россия','lat':55,'long':60}];self.cities.get.return_value=self.cities.search.return_value[0]
        self.client=Mock();self.client.call.return_value={'items':[],'count':0}
        self.server=make_server(0,self.cities,self.client);self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.url='http://127.0.0.1:'+str(self.server.server_port);self.token=requests.get(self.url+'/api/status').json()['csrf']
    def tearDown(self):self.server.shutdown();self.server.server_close();self.thread.join()
    def test_local_access_and_no_token_leak(self):
        r=requests.get(self.url+'/');self.assertEqual(r.status_code,200);self.assertIn("frame-ancestors 'none'",r.headers['Content-Security-Policy']);self.assertEqual(requests.get(self.url+'/api/status',headers={'Host':'evil.test'}).status_code,403)
        self.assertEqual(requests.post(self.url+'/api/cities',json={'name':'Миасс'}).status_code,403)
        self.assertEqual(requests.post(self.url+'/api/cities',json={'name':'Миасс'},headers={'X-Local-Token':self.token,'Origin':'https://evil.test'}).status_code,403)
    def test_city_and_photo_endpoints(self):
        headers={'X-Local-Token':self.token};r=requests.post(self.url+'/api/cities',json={'name':'Миасс'},headers=headers);self.assertEqual(len(r.json()['cities']),1)
        r=requests.post(self.url+'/api/photos',json={'city_id':'1','start':'2026-01-01','end':'2026-01-02'},headers=headers);self.assertEqual(r.status_code,200);self.assertEqual(r.json()['items'],[])
    def test_vk_error_sanitized(self):
        from vk_core import VkApiError
        self.client.call.side_effect=VkApiError('photos.search',5,'secret internal text')
        r=requests.post(self.url+'/api/photos',json={'city_id':'1','start':'2026-01-01','end':'2026-01-02'},headers={'X-Local-Token':self.token})
        self.assertEqual(r.status_code,502);self.assertNotIn('secret',r.text);self.assertIn('5',r.text)
    def test_manual_center_validated_and_vendor(self):
        headers={'X-Local-Token':self.token};payload={'city_id':'manual','lat':0,'long':0,'start':'2026-01-01','end':'2026-01-02'}
        self.assertEqual(requests.post(self.url+'/api/photos',json=payload,headers=headers).status_code,200)
        self.assertEqual(self.client.call.call_args.kwargs['lat'],0)
        payload['lat']=91;self.assertEqual(requests.post(self.url+'/api/photos',json=payload,headers=headers).status_code,400)
        self.assertEqual(requests.get(self.url+'/vendor/leaflet.js').status_code,200)
        self.assertEqual(requests.get(self.url+'/.env').status_code,404)
if __name__=='__main__':unittest.main()
