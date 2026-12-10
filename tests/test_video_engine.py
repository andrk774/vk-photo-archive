"""Exercise the real yt-dlp + bundled FFmpeg against generated localhost media."""
from functools import partial
import hashlib
from http.server import SimpleHTTPRequestHandler,ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from video_worker import ffmpeg_path

ROOT=Path(__file__).resolve().parents[1]


class MediaHandler(SimpleHTTPRequestHandler):
    extensions_map={**SimpleHTTPRequestHandler.extensions_map,'.mpd':'application/dash+xml'}
    def log_message(self,fmt,*args):self.server.trace.append(fmt % args)


class VideoEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg=ffmpeg_path()
        if not cls.ffmpeg:raise unittest.SkipTest('FFmpeg not installed')

    def test_single_file_and_separate_dash_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);media=root/'media';media.mkdir()
            options={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {}
            def ffmpeg(*args):
                return subprocess.run([self.ffmpeg,'-hide_banner','-loglevel','error',*args],cwd=media,capture_output=True,timeout=40,check=True,**options)
            source=media/'sample.mp4'
            ffmpeg('-f','lavfi','-i','color=c=blue:s=128x72:r=10','-f','lavfi','-i','sine=frequency=440:sample_rate=22050',
                   '-t','1','-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac','-y',str(source))
            ffmpeg('-i',str(source),'-c','copy','-f','dash',str(media/'sample.mpd'))
            server=ThreadingHTTPServer(('127.0.0.1',0),partial(MediaHandler,directory=str(media)))
            server.trace=[]
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                for name in ('sample.mp4','sample.mpd'):
                    with self.subTest(source=name):
                        folder=root/name;folder.mkdir()
                        result=subprocess.run([sys.executable,'-u','-c','import json,sys; from video_worker import download; download(json.loads(sys.stdin.read()))'],cwd=ROOT,
                            input=json.dumps(dict(url=f'http://127.0.0.1:{server.server_port}/{name}',quality='720',folder=str(folder))),
                            capture_output=True,text=True,encoding='utf-8',timeout=60,
                            env=dict(os.environ,PYTHONUTF8='1',PYTHONIOENCODING='utf-8'),**options)
                        events=[json.loads(line) for line in result.stdout.splitlines() if line.startswith('{')]
                        self.assertEqual(result.returncode,0,(events,result.stderr[-200:],server.trace,[p.name for p in media.iterdir()]))
                        done=[event for event in events if event['event']=='done'];self.assertEqual(len(done),1,events)
                        output=folder/done[0]['filename'];self.assertGreater(output.stat().st_size,0)
                        ffmpeg('-i',str(output),'-map','0:v:0','-map','0:a:0','-f','null','-')
                        self.assertTrue(any(event['event']=='progress' for event in events))
                        if name=='sample.mp4':
                            self.assertEqual(hashlib.sha256(output.read_bytes()).digest(),hashlib.sha256(source.read_bytes()).digest())
            finally:server.shutdown();server.server_close();thread.join(timeout=5)


if __name__=='__main__':unittest.main()
