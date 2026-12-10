"""Browser harness with no VK credentials or external downloads."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from geo_web import make_server
from video_downloads import VideoDownloads

root=Path(sys.argv[1])
manager=VideoDownloads(root/'videos',command=[sys.executable,'-u',str(Path(__file__).with_name('video_fixture_worker.py'))],require_tools=False)
class NoCities:
    def search(self,name):return []
server=make_server(0,cities=NoCities(),settings_path=root/'.env',video_downloads=manager)
print(f'http://127.0.0.1:{server.server_port}',flush=True)
try:server.serve_forever()
finally:server.server_close()
