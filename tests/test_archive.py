"""No VK credentials or network needed: deterministic offline checks."""
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock

from bot import ArchiveService
from storage import Store
from vk_core import Photo, Searcher, Settings, VkApiError, has_tag, normalize_tag


def cfg(path, **options):
    base = Settings(group_id=10, community_token='group_token', search_token='user_token',
                    database_path=str(path), search_page_size=2, max_pages_per_window=2,
                    min_window_seconds=3600, send_interval_seconds=3.0)
    return replace(base, **options)


class FakeSearch:
    def __init__(self, results):
        self.responses=list(results)
        self.calls=[]

    def call(self, method, **params):
        self.calls.append((method,params))
        return self.responses.pop(0)


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.dbpath=Path(self.tmp.name)/'state.sqlite3'
        self.store=Store(str(self.dbpath))
        self.cfg=cfg(self.dbpath)

    def tearDown(self):
        self.tmp.cleanup()

    def test_single_hashtag_starts_archive_and_monitor_subscription(self):
        community=Mock()
        service=ArchiveService(self.cfg,self.store,Mock(),community)
        service.handle(7,' #TANKIX ')
        status=self.store.archive_status(7,'#tankix')
        self.assertTrue(status['subscribed'])
        self.assertTrue(status['archive_enabled'])
        self.assertGreater(status['windows']['pending'],0)
        self.assertIn('архивный поиск запущен',community.send.call_args.args[2].lower())

    def test_repeated_hashtag_does_not_duplicate_archive_or_send_history(self):
        community=Mock()
        service=ArchiveService(self.cfg,self.store,Mock(),community)
        service.handle(7,'#tankix')
        windows_before=self.store.archive_status(7,'#tankix')['windows'].copy()
        service.handle(7,'#tankix')
        self.assertEqual(windows_before,self.store.archive_status(7,'#tankix')['windows'])
        self.assertIn('уже отслеживается',community.send.call_args.args[2])

    def test_bare_hashtag_upgrades_new_only_subscription(self):
        self.store.subscribe(7,'#tankix',archive=False,max_tags=5)
        community=Mock()
        service=ArchiveService(self.cfg,self.store,Mock(),community)
        service.handle(7,'#tankix')
        self.assertTrue(self.store.archive_status(7,'#tankix')['archive_enabled'])

    def test_bare_hashtag_invalid_does_not_subscribe(self):
        community=Mock()
        service=ArchiveService(self.cfg,self.store,Mock(),community)
        service.handle(7,'#tankix #другое')
        self.assertEqual(self.store.list_subscriptions(7),[])
        self.assertIn('один хештег',community.send.call_args.args[2])

    def test_text_with_hashtag_does_not_subscribe(self):
        community=Mock()
        service=ArchiveService(self.cfg,self.store,Mock(),community)
        service.handle(7,'Привет! #tankix')
        self.assertEqual(self.store.list_subscriptions(7),[])

    def test_new_hashtag_does_not_break_legacy_archive_command(self):
        community=Mock()
        service=ArchiveService(self.cfg,self.store,Mock(),community)
        service.handle(7,'архив #tankix')
        self.assertTrue(self.store.archive_status(7,'#tankix')['archive_enabled'])

    def test_hashtag_just_tag(self):
        self.assertEqual(normalize_tag(' #TANKIX '),'#tankix')
        self.assertTrue(has_tag('текст #TANKIX!','#tankix'))
        self.assertFalse(has_tag('текст #tankix100','#tankix'))
        self.assertFalse(has_tag('#tankixabc','#tankix'))
        self.assertIsNone(normalize_tag('#has tag'))

    def test_extractor_works_for_photo_caption_and_post_attachments(self):
        photos=Searcher.extract('photos.search',{'items':[
            {'owner_id':1,'id':4,'date':1,'text':'#tankix'},
            {'owner_id':1,'id':5,'date':1,'text':'#tankix2026'}]},'#tankix')
        self.assertEqual([p.key for p in photos],['1_4'])
        posts=Searcher.extract('newsfeed.search',{'items':[
            {'owner_id':-9,'id':10,'date':100,'text':'#tankix',
              'attachments':[{'type':'photo','photo':{'owner_id':11,'id':12}},
                             {'type':'photo','photo':{'owner_id':11,'id':13}}]},
            {'owner_id':-9,'id':11,'date':100,'text':'не связано',
              'attachments':[{'type':'photo','photo':{'owner_id':11,'id':14,'text':'#tankix'}}]}
            ]},'#tankix')
        self.assertEqual(len(posts),3)
        self.assertEqual(posts[0].source_url,'https://vk.com/wall-9_10')

    def test_photos_search_uses_offset_pages(self):
        fake=FakeSearch([
            {'count':3,'items':[{'owner_id':1,'id':1,'text':'#tankix'},
                                {'owner_id':1,'id':2,'text':'#tankix'}]},
            {'count':3,'items':[{'owner_id':1,'id':3,'text':'#tankix'}]},
        ])
        search=Searcher(self.cfg,client=fake)
        result=[]
        success,reason,pages=search.walk_window('photos.search','#tankix',100,200,result.extend)
        self.assertTrue(success)
        self.assertEqual(pages,2)
        self.assertEqual([p.key for p in result],['1_1','1_2','1_3'])
        self.assertEqual(fake.calls[1][1]['offset'],2)
        self.assertEqual(fake.calls[0][1]['end_time'],199)

    def test_newsfeed_uses_cursor_not_offset(self):
        fake=FakeSearch([
            {'items':[{'owner_id':-1,'id':10,'text':'#tankix','attachments':[
                {'type':'photo','photo':{'owner_id':-1,'id':100}}]}], 'next_from':'AB'},
            {'items':[{'owner_id':-1,'id':11,'text':'#tankix','attachments':[
                {'type':'photo','photo':{'owner_id':-1,'id':101}}]}]},
        ])
        result=[]
        ok,_,n=Searcher(self.cfg,client=fake).walk_window(
            'newsfeed.search','#tankix',0,500,result.extend)
        self.assertTrue(ok)
        self.assertEqual(n,2)
        self.assertEqual([p.key for p in result],['-1_100','-1_101'])
        self.assertEqual(fake.calls[1][1]['start_from'],'AB')
        self.assertNotIn('offset',fake.calls[1][1])

    def test_archive_windows_progress_and_resume(self):
        t0=int(datetime(2025,1,1,tzinfo=timezone.utc).timestamp())
        self.assertEqual(self.store.subscribe(5,'#tankix',archive=True,max_tags=5,
                                              archive_from=t0),'added')
        status=self.store.archive_status(5,'#tankix')
        self.assertGreaterEqual(status['windows']['pending'],4)
        one=self.store.next_window()
        self.assertEqual(one['status'],'pending')
        # Process crash before finishing: reopen store must resume pending work.
        self.store=Store(str(self.dbpath))
        row=self.store.next_window()
        self.assertEqual(row['id'],one['id'])
        self.store.finish_window(row['id'],True,'',3600)
        self.assertEqual(self.store.archive_status(5,'#tankix')['windows']['done'],1)

    def test_archive_splits_overflow_and_marks_tiny_incomplete(self):
        self.store.subscribe(1,'#tankix',archive=True,max_tags=5,archive_from=100000)
        w=self.store.next_window()
        self.assertEqual(self.store.finish_window(w['id'],False,'Лимит страниц',3600),'split')
        self.assertGreater(self.store.archive_status(1,'#tankix')['windows']['pending'],0)
        # Explicitly incomplete rather than claiming finished at minimum window size.
        from storage import connection
        with connection(str(self.dbpath)) as con:
            con.execute("""INSERT INTO scan_windows(tag,method,start_ts,end_ts,status)
                         VALUES('#tankix','photos.search',100,110,'pending')""")
        with connection(str(self.dbpath)) as con:
            row=con.execute('SELECT id FROM scan_windows WHERE start_ts=100').fetchone()
        self.assertEqual(self.store.finish_window(row[0],False,'Слишком много',3600),'partial')

    def test_queues_send_without_repeating(self):
        self.store.subscribe(7,'#tankix',archive=True,max_tags=5,archive_from=100)
        self.store.save_photos('#tankix',[Photo(1,11,100,'https://vk.com/photo1_11'),
                                           Photo(1,12,101,'https://vk.com/photo1_12')])
        batch_id=self.store.prepare_batch(7,5)
        b=self.store.load_batch(batch_id)
        self.assertEqual(len(b['photos']),2)
        self.assertEqual(self.store.prepare_batch(7,5),batch_id)
        self.store.mark_batch_sent(batch_id)
        self.assertEqual(self.store.daily_count(7),2)
        self.assertIsNone(self.store.prepare_batch(7,5))
        reopened=Store(str(self.dbpath))
        self.assertIsNone(reopened.prepare_batch(7,5))

    def test_new_only_not_receive_old(self):
        self.store.subscribe(7,'#tankix',archive=False,max_tags=5)
        self.store.save_photos('#tankix',[Photo(1,11,100,'https://vk.com/photo1_11')])
        self.assertIsNone(self.store.prepare_batch(7,5))
        self.store.save_photos('#tankix',[Photo(1,12,10**10,'https://vk.com/photo1_12')])
        self.assertIsNotNone(self.store.prepare_batch(7,5))

    def test_send_fallback_same_random_id_and_restart(self):
        self.store.subscribe(7,'#tankix',archive=True,max_tags=5,archive_from=100)
        self.store.save_photos('#tankix',[Photo(1,13,100,'https://vk.com/photo1_13')])
        sender=Mock()
        sender.send.side_effect=[VkApiError('messages.send',15,'Permission denied'), 777]
        svc=ArchiveService(self.cfg,self.store,Mock(),sender)
        self.assertFalse(svc.deliver_one(7))
        pending=self.store.next_due_batch(7)
        self.assertIsNone(pending)  # 5s retry delay protects the endpoint
        from storage import connection
        with connection(str(self.dbpath)) as con:
            row=con.execute("SELECT id,random_id,mode FROM outbox WHERE status='pending'").fetchone()
            self.assertEqual(row['mode'],'link')
            rnd=row['random_id']
            con.execute("UPDATE outbox SET next_retry=0 WHERE id=?",(row['id'],))
        self.assertTrue(svc.deliver_one(7))
        self.assertEqual(sender.send.call_count,2)
        self.assertEqual(sender.send.call_args_list[0].args[1],rnd)
        self.assertEqual(sender.send.call_args_list[1].args[1],rnd)
        self.assertEqual(self.store.daily_count(7),1)

    def test_status_reports_partial(self):
        self.store.subscribe(7,'#tankix',archive=True,max_tags=5,archive_from=100)
        first=self.store.next_window()
        self.store.fail_window(first['id'],'VK API denied',fatal=True)
        state=self.store.archive_status(7,'#tankix')
        self.assertEqual(state['windows']['blocked'],1)
        self.assertEqual(self.store.retry_window_failures('#tankix'),1)

    def test_archive_worker_fetches_and_saves_real_page_shape(self):
        started=int(datetime(2026,1,1,tzinfo=timezone.utc).timestamp())
        self.store.subscribe(5,'#tankix',archive=True,max_tags=5,archive_from=started)
        data={'count':1,'items':[{'owner_id':-8,'id':304,'text':'Фото #tankix',
                                  'date':started+500}]}
        fake=FakeSearch([data])
        service=ArchiveService(self.cfg,self.store,Searcher(self.cfg,client=fake),Mock())
        self.assertTrue(service.archive_one())
        state=self.store.archive_status(5,'#tankix')
        self.assertEqual(state['found'],1)
        self.assertEqual(state['windows'].get('done'),1)
        self.assertIsNotNone(self.store.prepare_batch(5,5))

    def test_manual_search_queue_does_not_create_subscription(self):
        photos=[Photo(11,13,100,'https://vk.com/photo11_13')]
        count=self.store.queue_manual(5,'#tankix',photos,5)
        self.assertEqual(count,1)
        self.assertEqual(self.store.list_subscriptions(5),[])
        self.assertEqual(self.store.available_users(),[5])
        self.assertEqual(self.store.queue_manual(5,'#tankix',photos,5),0)

    def test_manual_search_reports_both_profile_denials_without_secrets(self):
        fake=Mock()
        fake.call.side_effect=[VkApiError(method,1051,'secret-upstream-value')
                               for method in Searcher.METHODS]
        community=Mock()
        svc=ArchiveService(self.cfg,self.store,Searcher(self.cfg,client=fake),community)
        with self.assertLogs('vk_photo_archive',level='WARNING') as logs:
            svc.handle(5,'найти #tankix')
        reply=community.send.call_args.args[2]
        self.assertIn('Поиск не выполнен',reply)
        self.assertIn('Settings.cmd',reply)
        for method in Searcher.METHODS:
            self.assertIn(method+': VK API 1051',reply)
        self.assertNotIn('secret-upstream-value',reply+' '.join(logs.output))
        self.assertEqual(self.store.list_subscriptions(5),[])
        self.assertEqual(self.store.available_users(),[])

    def test_manual_search_preserves_partial_success_and_marks_partial_empty(self):
        for uid,items in ((5,[{'owner_id':1,'id':4,'date':100,'text':'#tankix'}]),(6,[])):
            with self.subTest(items=bool(items)):
                fake=Mock()
                fake.call.side_effect=[{'items':items},VkApiError('newsfeed.search',1051,'private')]
                community=Mock()
                svc=ArchiveService(self.cfg,self.store,Searcher(self.cfg,client=fake),community)
                with self.assertLogs('vk_photo_archive',level='WARNING'):
                    svc.handle(uid,'найти #tankix')
                reply=community.send.call_args.args[2]
                self.assertIn('Поиск выполнен частично',reply)
                self.assertIn('newsfeed.search: VK API 1051',reply)
                self.assertNotIn('photos.search: VK API',reply)
                self.assertNotIn('Поиск не выполнен',reply)
                self.assertNotIn('private',reply)
                self.assertEqual(self.store.list_subscriptions(uid),[])
                self.assertEqual(self.store.next_due_batch(uid) is not None,bool(items))

    def test_manual_search_distinguishes_transport_failure_from_profile_denial(self):
        fake=Mock()
        fake.call.side_effect=RuntimeError('secret-upstream-value')
        community=Mock()
        svc=ArchiveService(self.cfg,self.store,Searcher(self.cfg,client=fake),community)
        with self.assertLogs('vk_photo_archive',level='WARNING') as logs:
            svc.handle(5,'найти #tankix')
        reply=community.send.call_args.args[2]
        self.assertIn('Поиск не выполнен',reply)
        self.assertIn('RuntimeError',reply)
        self.assertNotIn('1051',reply)
        self.assertNotIn('Settings.cmd',reply)
        self.assertNotIn('secret-upstream-value',reply+' '.join(logs.output))

    def test_profile_denials_block_archive_until_explicit_retry(self):
        started=int(datetime(2020,1,1,tzinfo=timezone.utc).timestamp())
        self.store.subscribe(5,'#tankix',archive=True,max_tags=5,archive_from=started)
        fake=Mock()
        fake.call.side_effect=lambda method,**params: (_ for _ in ()).throw(
            VkApiError(method,1051,'secret-upstream-value'))
        svc=ArchiveService(self.cfg,self.store,Searcher(self.cfg,client=fake),Mock())
        with self.assertLogs('vk_photo_archive',level='WARNING') as logs:
            self.assertTrue(svc.archive_one())
            self.assertTrue(svc.archive_one())
        self.assertFalse(svc.archive_one())
        self.assertEqual(fake.call.call_count,2)
        reopened=Store(str(self.dbpath))
        self.assertIsNone(reopened.next_window())
        status=reopened.archive_status(5,'#tankix')
        self.assertGreater(status['windows']['blocked'],2)
        self.assertEqual(status['found'],0)
        self.assertNotIn('secret-upstream-value',str(status)+' '.join(logs.output))
        self.assertGreater(reopened.retry_window_failures('#tankix'),2)
        fake.call.side_effect=None
        fake.call.return_value={'count':0,'items':[]}
        self.assertTrue(svc.archive_one())
        self.assertEqual(reopened.archive_status(5,'#tankix')['windows']['done'],1)

    def test_fatal_method_blocks_years_instead_of_hammering(self):
        started=int(datetime(2020,1,1,tzinfo=timezone.utc).timestamp())
        self.store.subscribe(5,'#tankix',archive=True,max_tags=5,archive_from=started)
        fake=FakeSearch([])
        fake.call=Mock(side_effect=VkApiError('photos.search',27,'Method unavailable'))
        svc=ArchiveService(self.cfg,self.store,Searcher(self.cfg,client=fake),Mock())
        self.assertTrue(svc.archive_one())
        from storage import connection
        with connection(str(self.dbpath)) as con:
            blocked=con.execute("SELECT COUNT(*) FROM scan_windows WHERE method='photos.search' AND status='blocked'").fetchone()[0]
            pending=con.execute("SELECT COUNT(*) FROM scan_windows WHERE method='photos.search' AND status='pending'").fetchone()[0]
        self.assertGreater(blocked,1)
        self.assertEqual(pending,0)

    def test_monitor_keeps_checkpoint_on_failure(self):
        svc=ArchiveService(self.cfg,self.store,Mock(),Mock())
        svc._scan_interval=Mock(return_value=False)
        self.assertFalse(svc.monitor_tag('#tankix'))
        self.assertIsNone(self.store.last_monitor('#tankix'))
        svc._scan_interval=Mock(return_value=True)
        self.assertTrue(svc.monitor_tag('#tankix'))
        self.assertIsNotNone(self.store.last_monitor('#tankix'))

    def test_old_database_migration_preserves_sent(self):
        import sqlite3
        legacy=str(Path(self.tmp.name)/'old.sqlite3')
        c=sqlite3.connect(legacy)
        c.executescript('''CREATE TABLE users(user_id INTEGER PRIMARY KEY,paused INTEGER DEFAULT 0);
          CREATE TABLE subscriptions(user_id INTEGER,tag TEXT,started_at INTEGER,PRIMARY KEY(user_id,tag));
          CREATE TABLE sent(user_id INTEGER,photo_key TEXT,tag TEXT,sent_at INTEGER,
               PRIMARY KEY(user_id,photo_key));
          INSERT INTO users VALUES(9,0);
          INSERT INTO subscriptions VALUES(9,'#tankix',2);
          INSERT INTO sent VALUES(9,'1_2','#tankix',3);''')
        c.commit();c.close()
        old=Store(legacy)
        self.assertEqual(old.list_subscriptions(9),[('#tankix',False)])
        self.assertEqual(old.subscribe(9,'#tankix',archive=True,max_tags=5,
                                       archive_from=100),'upgraded')
        self.assertTrue(old.archive_status(9,'#tankix')['archive_enabled'])
        from storage import connection
        with connection(legacy) as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM sent').fetchone()[0],1)


if __name__=='__main__':
    unittest.main()
