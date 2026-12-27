import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock
import requests

from geo_web import make_server
from video_downloads import ACTIVE, VideoDownloads, validate_url
from video_worker import friendly_error

FIXTURE=[sys.executable,'-u',str(Path(__file__).with_name('video_fixture_worker.py'))]
URL='https://vkvideo.ru/video-1_2'


def wait_job(manager,ident,states,seconds=8):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        job=next(j for j in manager.status()['jobs'] if j['id']==ident)
        if job['state'] in states:return job
        time.sleep(.04)
    raise AssertionError(f'Job did not reach {states}: {job}')


class VideoQueueTests(unittest.TestCase):
    def test_disk_access_is_not_a_login_request(self):
        for error in (PermissionError('Permission denied'), PermissionError('Отказано в доступе'),
                      'ERROR: unable to open for writing: [Errno 13] Permission denied'):
            self.assertIn('data/videos', friendly_error(error))
        self.assertIn('Сайт', friendly_error('HTTP Error 403: Forbidden'))

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.manager=VideoDownloads(self.root/'videos',command=FIXTURE,require_tools=False)
    def tearDown(self):
        self.manager.close();self.temp.cleanup()

    def test_only_supported_public_web_urls(self):
        for url in ('file:///etc/passwd','http://127.0.0.1/private','https://vk.com.evil.test/video',
                    'https://vk.com@localhost/video','https://vk.com:9000/video','https://vk.com\\@localhost/video',
                    'https://vk.com/\nvideo','https://vk.com/',None,123,'https://[bad/video'):
            with self.subTest(url=url),self.assertRaises(ValueError):validate_url(url)
        self.assertEqual(validate_url(' http://vk.ru/video-1_2#fragment '),'https://vk.ru/video-1_2')
        for url in ('https://youtu.be/a','https://www.youtube.com/watch?v=a','https://rutube.ru/video/a/'):
            self.assertEqual(validate_url(url),url)

    def test_finish_file_and_history_after_restart(self):
        job=self.manager.submit(URL,'720');done=wait_job(self.manager,job['id'],{'done'})
        self.assertEqual(done['quality'],'720');self.assertGreater(done['size'],0)
        self.assertEqual(self.manager.file(job['id']).read_bytes(),b'local video test fixture')
        self.manager.close()
        restored=VideoDownloads(self.root/'videos',command=FIXTURE,require_tools=False)
        try:
            self.assertEqual(restored.status()['jobs'][0]['state'],'done')
            self.assertTrue(restored.file(job['id']).exists())
        finally:restored.close()

    def test_deduplication_cancel_running_and_queued_then_new_job(self):
        first=self.manager.submit(URL+'?slow=1');wait_job(self.manager,first['id'],{'downloading'})
        self.assertEqual(self.manager.submit(URL+'?slow=1')['id'],first['id'])
        second=self.manager.submit(URL);self.assertEqual(second['state'],'queued')
        self.assertEqual(self.manager.cancel(second['id'])['state'],'cancelled')
        self.manager.cancel(first['id']);wait_job(self.manager,first['id'],{'cancelled'})
        retried=self.manager.retry(second['id'])
        self.assertNotEqual(retried['id'],second['id']);wait_job(self.manager,retried['id'],{'done'})

    def test_failure_never_exposes_file_and_next_job_runs(self):
        failed=self.manager.submit(URL+'?error=1');good=self.manager.submit(URL)
        result=wait_job(self.manager,failed['id'],{'error'})
        self.assertIsNone(result['file_url'])
        with self.assertRaises(ValueError):self.manager.file(failed['id'])
        wait_job(self.manager,good['id'],{'done'})

    def test_worker_output_cannot_escape_job_directory(self):
        (self.root/'videos').mkdir()
        (self.root/'videos'/'outside.mp4').write_bytes(b'not a job file')
        job=self.manager.submit(URL+'?escape=1');wait_job(self.manager,job['id'],{'error'})
        with self.assertRaises(ValueError):self.manager.file(job['id'])

    def test_queue_limit_and_shutdown_recovery(self):
        first=self.manager.submit(URL+'?slow=1');wait_job(self.manager,first['id'],{'downloading'})
        for n in range(7):self.manager.submit(URL+f'?n={n}')
        with self.assertRaises(ValueError):self.manager.submit(URL+'?n=8')
        self.manager.close()
        self.assertFalse(self.manager.thread.is_alive())
        self.assertTrue(all(j['state']=='interrupted' for j in self.manager.status()['jobs']))
        restored=VideoDownloads(self.root/'videos',command=FIXTURE,require_tools=False)
        try:self.assertTrue(all(j['state']=='interrupted' for j in restored.status()['jobs']))
        finally:restored.close()

    def test_ungraceful_stop_is_not_reported_as_running(self):
        folder=self.root/'videos';folder.mkdir()
        (folder/'history.json').write_text(json.dumps([dict(id='a'*32,quality='best',state='downloading',url=URL)]),encoding='utf-8')
        restored=VideoDownloads(folder,require_tools=False)
        self.assertEqual(restored.status()['jobs'][0]['state'],'interrupted');restored.close()

    def test_worker_timeout(self):
        self.manager.timeout=.2
        job=self.manager.submit(URL+'?slow=1');result=wait_job(self.manager,job['id'],{'error'})
        self.assertIn('60 минут',result['message'])

    def test_errors_do_not_echo_private_urls(self):
        private='https://site.test/video?access_token=secret'
        for error in (Exception('403 '+private),Exception('unexpected '+private)):
            self.assertNotIn('secret',friendly_error(error));self.assertNotIn(private,friendly_error(error))


class VideoHTTPTests(unittest.TestCase):
    def test_tokenless_download_still_requires_local_csrf_and_serves_only_ready_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);manager=VideoDownloads(root/'videos',command=FIXTURE,require_tools=False)
            server=make_server(0,cities=Mock(),settings_path=root/'.env',video_downloads=manager)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{server.server_port}'
            try:
                status=requests.get(base+'/api/status',timeout=5).json()
                self.assertFalse(status['configured'])
                headers={'X-Local-Token':status['csrf']}
                self.assertEqual(requests.post(base+'/api/videos',json={'url':URL},timeout=5).status_code,403)
                self.assertEqual(requests.post(base+'/api/videos',json={'url':URL},headers=dict(headers,Origin='https://other.test'),timeout=5).status_code,403)
                self.assertEqual(requests.post(base+'/api/videos',json={'url':'http://localhost/private'},headers=headers,timeout=5).status_code,400)
                response=requests.post(base+'/api/videos',json={'url':URL},headers=headers,timeout=5)
                self.assertEqual(response.status_code,202);ident=response.json()['id']
                self.assertEqual(requests.get(base+f'/api/videos/{ident}/file',timeout=5).status_code,404)
                wait_job(manager,ident,{'done'})
                response=requests.get(base+f'/api/videos/{ident}/file',timeout=5)
                self.assertEqual(response.content,b'local video test fixture')
                self.assertEqual(int(response.headers['Content-Length']),len(response.content))
                self.assertIn("filename*=UTF-8''",response.headers['Content-Disposition'])
                self.assertTrue(response.headers['Content-Disposition'].startswith('attachment;'))
                missing=requests.get(base+'/api/videos/'+'b'*32+'/file',timeout=5)
                self.assertEqual(missing.status_code,404)
                self.assertEqual(requests.get(base+'/api/videos',headers={'Host':'evil.test'},timeout=5).status_code,403)
                self.assertEqual(requests.get(base+'/video.js',timeout=5).status_code,200)
                self.assertNotIn(str(root),requests.get(base+'/api/videos',timeout=5).text)
            finally:server.shutdown();server.server_close();thread.join(timeout=5)


if __name__=='__main__':unittest.main()
