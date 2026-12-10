"""Synthetic VK contracts and local HTTP routing; no remote API calls."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

import requests
from geo_search import dates
from geo_web import make_server
from search_modes import communities_page, community_refs, posts_page, resolve_community, search_page
from vk_core import VkApiError

START, END = '2026-12-01', '2026-12-07'
LO, HI = dates(START, END)
CENTER = {'lat':55.0, 'long':60.0}


def post(ident=1, **kwargs):
    return dict({'id':ident, 'owner_id':-12, 'date':LO, 'text':'Hello Miass'}, **kwargs)


class ModesTests(unittest.TestCase):
    def client(self, **response):
        return Mock(call=Mock(return_value=response))

    def test_photo_text_search_without_location(self):
        client=self.client(items=[post(lat=55,long=60)],count=1)
        result=search_page(client,'photos',None,dict(start=START,end=END,q='Miass'))
        method,=client.call.call_args.args
        self.assertEqual(method,'photos.search')
        params=client.call.call_args.kwargs
        self.assertEqual(params['q'],'Miass')
        self.assertFalse({'lat','long','radius'} & params.keys())
        self.assertEqual(result['items'][0]['kind'],'photo')
        self.assertIsNone(result['items'][0]['distance_m'])
        self.assertIsNone(result['next'])

    def test_posts_cursor_and_coordinates_use_newsfeed_contract(self):
        client=self.client(items=[post()],next_from='opaque-page-2',total_count=5)
        first=posts_page(client,CENTER,START,END,'Miass')
        params=client.call.call_args.kwargs
        self.assertEqual(client.call.call_args.args,('newsfeed.search',))
        self.assertEqual((params['latitude'],params['longitude']),(55,60))
        self.assertFalse({'lat','long','radius','offset','start_from'} & params.keys())
        self.assertEqual(first['next'],dict(start_from='opaque-page-2',seen=1))
        client.call.return_value={'items':[post(2)],'next_from':'opaque-page-3'}
        second=posts_page(client,None,START,END,'Miass',first['next'])
        self.assertEqual(client.call.call_args.kwargs['start_from'],'opaque-page-2')
        self.assertNotIn('latitude',client.call.call_args.kwargs)
        self.assertEqual(second['next']['seen'],2)

    def test_posts_newsfeed_source_id_and_own_geo(self):
        row={'post_id':33,'source_id':-12,'date':HI,'text':'text','geo':{'coordinates':'55 60'}}
        result=posts_page(self.client(items=[row]),CENTER,START,END,'x')
        item=result['items'][0]
        self.assertEqual(item['url'],'https://vk.com/wall-12_33')
        self.assertEqual(item['geo_source'],'post')
        self.assertEqual(item['distance_m'],0)
        self.assertIsNone(item['inside_radius'])

    def test_attachment_geo_not_used_as_post_location(self):
        row=post(attachments=[{'type':'photo','photo':{'lat':55,'long':60,'sizes':[{'url':'https://cdn.userapi.com/image.jpg','width':5,'height':5}]}}])
        item=posts_page(self.client(items=[row]),CENTER,START,END,'x')['items'][0]
        self.assertIsNone(item['geo'])
        self.assertTrue(item['image'].startswith('https://cdn.userapi.com/'))

    def test_bad_previews_and_malformed_rows_do_not_escape(self):
        row=post(attachments=[{'type':'photo','photo':{'sizes':[{'url':'http://127.0.0.1/private'}]}}])
        result=posts_page(self.client(items=[None,row,post(2,date=LO-1),post(3,date=HI+1)]),None,START,END,'x')
        self.assertEqual(len(result['items']),1)
        self.assertEqual(result['items'][0]['image'],'')
        self.assertTrue(result['warnings'])

    def test_repeated_empty_and_budget_cursors_stop(self):
        client=self.client(items=[post()],next_from='same')
        self.assertIsNone(posts_page(client,None,START,END,'x',dict(start_from='same',seen=1))['next'])
        client.call.return_value={'items':[],'next_from':'new'}
        self.assertIsNone(posts_page(client,None,START,END,'x')['next'])
        client.call.return_value={'items':[post()],'next_from':'new'}
        result=posts_page(client,None,START,END,'x',dict(start_from='old',seen=999))
        self.assertEqual(client.call.call_args.kwargs['count'],1)
        self.assertTrue(result['limited']);self.assertIsNone(result['next'])

    def test_invalid_requests_do_not_call_vk(self):
        for cursor in (12,{'seen':1},{'seen':True},{'seen':1000},{'start_from':42}):
            with self.subTest(cursor=cursor):
                client=self.client(items=[])
                with self.assertRaises(ValueError):posts_page(client,None,START,END,'x',cursor)
                client.call.assert_not_called()
        for mode in ('photos','posts'):
            client=self.client(items=[])
            with self.assertRaises(ValueError):search_page(client,mode,None,dict(start=START,end=END,q=''))
            client.call.assert_not_called()

    def test_community_references_and_profile_rejection(self):
        self.assertEqual(community_refs('public12, https://vk.ru/club12/; -13\nasrsmart'),['club12','club13','asrsmart'])
        for invalid in ('','https://example.com/club12','https://vk.ru/wall-12_1','https://vk.ru/club12?q=x','0','\n'.join(str(i) for i in range(1,12))):
            with self.subTest(value=invalid),self.assertRaises(ValueError):community_refs(invalid)
        client=self.client(type='user',object_id=12)
        with self.assertRaises(ValueError):resolve_community(client,'some_user')
        client.call.return_value={'type':'group','object_id':12}
        self.assertEqual(resolve_community(client,'mygroup'),12)

    def test_wall_filters_text_and_dates_locally_not_api(self):
        client=self.client(count=5,items=[post(date=HI),post(2,date=LO-1),post(3,text='other'),post(4,date=HI+1),post(5,text='HELLO MIASS')])
        result=communities_page(client,None,START,END,'miass','public12')
        self.assertEqual([p['id'] for p in result['items']],['wall-12_1','wall-12_5'])
        client.call.assert_called_once_with('wall.get',owner_id=-12,filter='all',offset=0,count=100)
        self.assertIsNone(result['total']);self.assertIsNone(result['next'])

    def test_wall_location_excludes_missing_and_far_geotags(self):
        client=self.client(count=3,items=[post(geo={'coordinates':{'latitude':55,'longitude':60}}),post(2),post(3,geo={'coordinates':'56 61'})])
        result=communities_page(client,CENTER,START,END,'','12',radius=800)
        self.assertEqual([p['id'] for p in result['items']],['wall-12_1'])

    def test_wall_empty_filtered_page_and_old_pin_keep_continuation(self):
        client=self.client(count=150,items=[post(i+1,date=LO-100,is_pinned=i==0) for i in range(100)])
        first=communities_page(client,None,START,END,'','12,13')
        self.assertEqual(first['items'],[])
        self.assertEqual(first['next'],{'group':0,'offset':100})
        client.call.return_value={'count':101,'items':[post(101)]}
        second=communities_page(client,None,START,END,'','12,13',cursor=first['next'])
        self.assertEqual(second['next'],{'group':1,'offset':0})
        self.assertEqual(len(second['items']),1)

    def test_wall_denial_skips_only_this_group_not_profile_restriction(self):
        client=self.client()
        client.call.side_effect=VkApiError('wall.get',15,'private upstream message')
        result=communities_page(client,None,START,END,'','12,13')
        self.assertFalse(result['method_available'])
        self.assertEqual(result['next'],{'group':1,'offset':0})
        self.assertNotIn('private',str(result))
        client.call.side_effect=VkApiError('wall.get',1051,'private')
        with self.assertRaises(VkApiError):communities_page(client,None,START,END,'','12,13')

    def test_wall_budget_moves_to_following_group(self):
        client=self.client(items=[post()],count=4000)
        result=communities_page(client,None,START,END,'','12,13',cursor={'group':0,'offset':2999})
        self.assertEqual(client.call.call_args.kwargs['count'],1)
        self.assertTrue(result['limited'])
        self.assertEqual(result['next'],{'group':1,'offset':0})


class HTTPModesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'.env'
        self.path.write_text('VK_SEARCH_TOKEN=fixture_search_token_only\nVK_GROUP_ID=12\n',encoding='utf-8')
        self.client=Mock(call=Mock(return_value={'items':[],'count':0}))
        self.server=make_server(0,cities=Mock(),client=self.client,settings_path=self.path)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
        self.csrf=requests.get(self.url+'/api/status',timeout=5).json()['csrf']

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()

    def request(self,path,**data):
        return requests.post(self.url+'/api/'+path,json=data,headers={'X-Local-Token':self.csrf},timeout=5)

    def test_three_sources_route_and_separate_capabilities(self):
        for mode,method in [('photos','photos.search'),('posts','newsfeed.search'),('communities','wall.get')]:
            response=self.request('search',mode=mode,use_geo=False,q='Miass',communities='12',start=START,end=END)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['method'],method)
            self.assertEqual(self.client.call.call_args.args,(method,))
        self.client.call.side_effect=VkApiError('photos.search',1051,'fixture_search_token_only')
        denied=self.request('settings/check',mode='photos')
        self.assertEqual(denied.status_code,502)
        caps=denied.json()['capabilities']
        self.assertEqual([caps[m]['state'] for m in ('photos','posts','communities')],['error','ok','ok'])
        self.assertNotIn('fixture_search_token_only',denied.text)
        self.assertEqual(self.client.call.call_count,4)  # No automatic fallback calls.

    def test_check_selected_mode_and_numeric_default_community(self):
        result=self.request('settings/check',mode='communities')
        self.assertEqual(result.status_code,200)
        self.client.call.assert_called_with('wall.get',owner_id=-12,count=1,filter='all')
        self.assertEqual(result.json()['capabilities']['communities']['community'],'club12')
        self.assertFalse(result.json()['search_verified'])

    def test_bad_mode_geo_and_csrf_rejected_before_vk(self):
        self.assertEqual(self.request('search',mode='invalid',use_geo=False).status_code,400)
        self.assertEqual(self.request('search',mode='posts',use_geo='false').status_code,400)
        self.assertEqual(self.request('search',mode='posts',city_id='manual',lat=999,long=60).status_code,400)
        self.assertEqual(requests.post(self.url+'/api/search',json={'mode':'photos'},timeout=5).status_code,403)
        self.client.call.assert_not_called()


if __name__=='__main__':unittest.main()
