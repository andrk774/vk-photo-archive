"""Bot startup checks with synthetic credentials; no VK traffic or messages."""
import unittest
from unittest.mock import Mock, patch

import bot
from vk_core import Community, CommunitySetupError, Settings, VkApiError


class CommunityStartupTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Settings(group_id=10, community_token='fixture_community_secret',
                            search_token='fixture_search_secret')

    def test_missing_permissions_stop_before_longpoll(self):
        for present, missing in ((['messages'], 'manage'), (['manage'], 'messages'), ([], 'manage')):
            with self.subTest(present=present):
                client=Mock()
                client.call.return_value={'permissions':[{'name':name,'setting':1} for name in present]}
                community=Community(self.cfg,client=client)
                with self.assertRaisesRegex(CommunitySetupError,missing):
                    community.prepare()
                client.call.assert_called_once_with('groups.getTokenPermissions')
                self.assertIsNone(community._longpoll_info)

    def test_prepared_session_is_reused_for_first_poll(self):
        client=Mock()
        client.call.side_effect=[
            {'permissions':[{'name':'messages','setting':4096},{'name':'manage','setting':262144}]},
            {'is_enabled':True,'events':{'message_new':True},'api_version':'5.199'},
            {'server':'https://example.invalid/longpoll','key':'fixture_lp_secret','ts':'1'},
        ]
        community=Community(self.cfg,client=client)
        community.longpoll_http=Mock()
        community.longpoll_http.get.return_value.json.return_value={
            'ts':'2','updates':[{'type':'message_new','object':{'message':{'from_id':1,'text':'help'}}}]
        }
        community.prepare()
        listener=community.listen()
        try:
            self.assertEqual(next(listener),{'from_id':1,'text':'help'})
        finally:
            listener.close()
        self.assertEqual(client.call.call_count,3)
        client.call.assert_called_with('groups.getLongPollServer',group_id=10)
        community.longpoll_http.get.assert_called_once()

    def test_disabled_longpoll_or_missing_message_event_stops_before_connecting(self):
        for settings, hint in (
            ({'is_enabled':False,'events':{}},'Long Poll API'),
            ({'is_enabled':True,'events':{'message_new':False}},'message_new'),
        ):
            with self.subTest(settings=settings):
                client=Mock()
                client.call.side_effect=[
                    {'permissions':[{'name':'messages','setting':4096},{'name':'manage','setting':262144}]},
                    settings,
                ]
                community=Community(self.cfg,client=client)
                with self.assertRaisesRegex(CommunitySetupError,hint):
                    community.prepare()
                self.assertEqual(client.call.call_count,2)
                client.call.assert_called_with('groups.getLongPollSettings',group_id=10)
                self.assertIsNone(community._longpoll_info)

    def test_failed_preflight_does_not_start_background_workers(self):
        community=Mock()
        community.prepare.side_effect=CommunitySetupError('Missing manage')
        service=bot.ArchiveService(self.cfg,Mock(),Mock(),community)
        with patch('bot.threading.Thread') as thread:
            with self.assertRaises(CommunitySetupError):
                service.serve()
            thread.assert_not_called()
        community.listen.assert_not_called()
        community.send.assert_not_called()

    def test_entrypoint_reports_configuration_failure_without_secret_or_traceback(self):
        for error in (CommunitySetupError('Missing manage'),
                      VkApiError('groups.getLongPollServer',15,self.cfg.community_token)):
            with self.subTest(kind=type(error).__name__), \
                 patch('dotenv.load_dotenv'), \
                 patch('bot.Settings.from_env',return_value=self.cfg), \
                 patch('bot.Store'), patch('bot.Searcher'), patch('bot.Community'), \
                 patch('bot.ArchiveService') as factory:
                service=factory.return_value
                service.serve.side_effect=error
                with self.assertLogs('vk_photo_archive',level='ERROR') as logs:
                    self.assertEqual(bot.main(),1)
                output='\n'.join(logs.output)
                self.assertIn('manage',output)
                self.assertNotIn(self.cfg.community_token,output)
                self.assertNotIn('Traceback',output)
                service.stop.set.assert_called_once()


if __name__ == '__main__':
    unittest.main()
