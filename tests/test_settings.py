"""Credential storage/HTTP lifecycle checks. Only synthetic tokens and temporary files."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from geo_web import make_server
from local_settings import LocalSettings, SettingsConflict
from vk_core import VkApiError

SEARCH = 'fixture_search_token_one_12345'
SECOND = 'fixture_search_token_two_12345'
COMMUNITY = 'fixture_community_token_12345'


class StorageTests(unittest.TestCase):
    def test_transient_windows_lock_on_replace(self):
        import os
        self.save()
        real_replace = os.replace
        errors = [5, 32]
        def replace(source, target):
            if errors:
                error = PermissionError('locked')
                error.winerror = errors.pop(0)
                raise error
            real_replace(source, target)
        with patch('local_settings.os.replace', side_effect=replace):
            self.save(SECOND)
        self.assertEqual(self.store.values()['VK_SEARCH_TOKEN'], SECOND)
        self.assertEqual(self.store.revision, 2)

    def test_persistent_windows_lock_keeps_settings(self):
        self.save()
        error = PermissionError('locked')
        error.winerror = 5
        with patch('local_settings.os.replace', side_effect=error):
            with self.assertRaises(PermissionError):
                self.save(SECOND)
        self.assertEqual(self.store.values()['VK_SEARCH_TOKEN'], SEARCH)
        self.assertEqual(self.store.revision, 1)
        self.assertEqual(list(self.path.parent.glob('.env.*.tmp')), [])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)/'.env'
        self.store = LocalSettings(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def save(self, token=SEARCH, scope='search', **extra):
        return self.store.update(scope, 'save', {'revision':self.store.revision, 'token':token, **extra})

    def test_save_replace_reload_delete_and_keep_unrelated_values(self):
        self.path.write_text('# keep me\nSQLITE_PATH="data/custom.sqlite3"\nOTHER="line1\nline2"\n', encoding='utf-8')
        self.save(); self.save(SECOND)
        self.assertEqual(LocalSettings(self.path).values()['VK_SEARCH_TOKEN'], SECOND)
        text = self.path.read_text(encoding='utf-8')
        self.assertIn('# keep me\n', text); self.assertIn('OTHER="line1\nline2"', text)
        self.assertNotIn(SEARCH, text)
        self.store.update('search', 'delete', {'revision':2})
        self.assertFalse(LocalSettings(self.path).status()['search_configured'])
        self.assertNotIn(SECOND, self.path.read_text())

    def test_duplicate_and_multiline_token_assignments_removed(self):
        self.path.write_text("export VK_SEARCH_TOKEN='first_old_value'\nVK_SEARCH_TOKEN=\"second\nold\"\nKEEP=yes\n", encoding='utf-8')
        self.save()
        text = self.path.read_text()
        self.assertEqual(text.count('VK_SEARCH_TOKEN='), 1)
        self.assertNotIn('old', text); self.assertIn('KEEP=yes', text)

    def test_status_never_returns_secret_even_partial(self):
        self.save(); self.save(COMMUNITY, 'community', group_id='42')
        result = self.store.status()
        self.assertEqual(set(result), {'search_configured','community_configured','group_id','revision'})
        self.assertNotIn(SEARCH, json.dumps(result)); self.assertNotIn(COMMUNITY, json.dumps(result))
        self.assertTrue(self.store.bot_ready())

    def test_validate_no_injection_no_echo_and_no_write(self):
        for token in ['', 'short', 'PASTE_SEARCH_TOKEN_HERE', 'https://example.com/#access_token=value', SEARCH+'\nOTHER=abc', '"'+SEARCH+'"', None, True]:
            with self.assertRaises(ValueError) as error:
                self.save(token)
            self.assertNotIn(SEARCH, str(error.exception))
            self.assertFalse(self.path.exists())

    def test_community_group_only_and_scoped_delete(self):
        self.save(); self.save(COMMUNITY, 'community', group_id='00042')
        self.save('', 'community', group_id='99')
        self.assertEqual(self.store.values()['VK_COMMUNITY_TOKEN'], COMMUNITY)
        self.assertEqual(self.store.status()['group_id'], '99')
        self.store.update('community', 'delete', {'revision':3})
        self.assertTrue(self.store.status()['search_configured'])
        self.assertFalse(self.store.status()['community_configured'])

    def test_same_token_wrong_group_and_conflict_leave_file_unchanged(self):
        self.save(); before = self.path.read_bytes()
        for token, group in [(SEARCH, '42'), (COMMUNITY, '-1'), (COMMUNITY, 'club42'), (COMMUNITY, '0'), (COMMUNITY, '9223372036854775808')]:
            with self.assertRaises(ValueError): self.save(token, 'community', group_id=group)
            self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaises(SettingsConflict):
            self.store.update('search', 'delete', {'revision':0})
        self.assertEqual(self.path.read_bytes(), before)

    def test_failed_atomic_replace_keeps_previous_token_and_cleans_temp(self):
        self.save(); before = self.path.read_bytes()
        with patch('local_settings.os.replace', side_effect=PermissionError('fixture failure')):
            with self.assertRaises(PermissionError): self.save(SECOND)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.store.revision, 1)
        self.assertEqual(list(self.path.parent.glob('.env.*.tmp')), [])


class SettingsHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.path = Path(self.tmp.name)/'.env'
        self.factory = Mock(); self.fake = Mock(); self.fake.call.return_value={'items':[], 'count':0}; self.factory.return_value=self.fake
        self.start()

    def start(self):
        self.server=make_server(0, cities=Mock(), settings_path=self.path, client_factory=self.factory)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.url='http://127.0.0.1:'+str(self.server.server_port)
        self.state=requests.get(self.url+'/api/status').json()

    def stop(self):
        self.server.shutdown();self.server.server_close();self.thread.join()

    def tearDown(self):
        self.stop(); self.tmp.cleanup()

    def post(self, route, data):
        return requests.post(self.url+route,json=data,headers={'X-Local-Token':self.state['csrf']},timeout=5)

    def save(self, token=SEARCH):
        r=self.post('/api/settings', {'scope':'search','action':'save','token':token,'revision':self.state['revision']})
        self.assertEqual(r.status_code,200);self.state=r.json();return r

    def test_persist_replace_live_client_delete_restart_and_no_secret_echo(self):
        self.assertFalse(self.state['configured']);self.save()
        self.factory.assert_called_with(SEARCH,'5.199')
        self.save(SECOND);self.factory.assert_called_with(SECOND,'5.199')
        self.assertNotIn(SECOND,json.dumps(self.state));self.assertNotIn(SEARCH,json.dumps(self.state))
        self.stop();self.start();self.assertTrue(self.state['configured'])
        r=self.post('/api/settings',{'scope':'search','action':'delete','revision':self.state['revision']})
        self.assertEqual(r.status_code,200);self.assertFalse(r.json()['configured'])
        self.stop();self.start();self.assertFalse(self.state['configured'])
        self.assertEqual(self.post('/api/photos',{}).status_code,503)

    def test_no_csrf_cross_origin_cannot_save_or_delete(self):
        payload={'scope':'search','action':'save','token':SEARCH,'revision':0}
        self.assertEqual(requests.post(self.url+'/api/settings',json=payload).status_code,403)
        self.assertEqual(requests.post(self.url+'/api/settings',json=payload,headers={'X-Local-Token':self.state['csrf'],'Origin':'https://example.org'}).status_code,403)
        self.assertFalse(self.path.exists())
        self.assertEqual(requests.get(self.url+'/.env').status_code,404)

    def test_server_port_has_one_owner(self):
        with self.assertRaises(OSError):
            make_server(self.server.server_port,cities=Mock(),settings_path=self.path,client_factory=self.factory)
        self.assertEqual(requests.get(self.url+'/api/status').json()['app_id'],'vk-photo-geo-local')

    def test_save_does_not_call_vk_and_check_hides_upstream_error(self):
        self.save();self.fake.call.assert_not_called()
        r=self.post('/api/settings/check',{});self.assertTrue(r.json()['search_verified'])
        self.fake.call.assert_called_once_with('photos.search',q='VK Photo Geo',count=1)
        self.fake.call.side_effect=VkApiError('photos.search',5,SEARCH)
        r=self.post('/api/settings/check',{})
        self.assertEqual(r.status_code,502);self.assertNotIn(SEARCH,r.text)
        self.assertFalse(requests.get(self.url+'/api/status').json()['search_verified'])

    def test_revision_conflict_and_old_photo_query_are_rejected(self):
        self.save()
        r=self.post('/api/settings',{'scope':'search','action':'delete','revision':0})
        self.assertEqual(r.status_code,409);self.assertTrue(requests.get(self.url+'/api/status').json()['configured'])
        self.assertEqual(self.post('/api/photos',{'settings_revision':0}).status_code,409)
        self.fake.call.assert_not_called()

    def test_profile_type_denial_on_check_and_search_preserves_key_and_clears_verification(self):
        self.save()
        self.assertTrue(self.post('/api/settings/check',{}).json()['search_verified'])
        self.fake.call.side_effect=VkApiError('photos.search',1051,SEARCH)
        for route, payload in (
            ('/api/photos', {'city_id':'manual','lat':55,'long':60,'start':'2026-01-01','end':'2026-01-02'}),
            ('/api/settings/check', {}),
        ):
            with self.subTest(route=route):
                response=self.post(route,payload)
                self.assertEqual(response.status_code,502)
                self.assertEqual(response.json()['vk_error_code'],1051)
                self.assertIn('photos.search',response.json()['error'])
                self.assertIn('тип',response.json()['error'])
                self.assertNotIn(SEARCH,response.text)
                self.assertFalse(requests.get(self.url+'/api/status').json()['search_verified'])
                self.assertEqual(LocalSettings(self.path).values()['VK_SEARCH_TOKEN'],SEARCH)
        self.assertEqual(self.fake.call.call_count,3)
        self.fake.call.side_effect=None
        self.assertTrue(self.post('/api/settings/check',{}).json()['search_verified'])

    def test_cannot_mutate_token_while_vk_request_runs(self):
        self.save();entered=threading.Event();release=threading.Event();responses=[]
        def wait_call(*args,**kwargs):
            entered.set();release.wait(3);return {'items':[],'count':0}
        self.fake.call.side_effect=wait_call
        worker=threading.Thread(target=lambda:responses.append(self.post('/api/settings/check',{})))
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            r=self.post('/api/settings',{'scope':'search','action':'delete','revision':1})
            self.assertEqual(r.status_code,409)
            self.assertTrue(LocalSettings(self.path).status()['search_configured'])
        finally:release.set();worker.join()
        self.assertEqual(responses[0].status_code,200)


if __name__=='__main__':unittest.main()
