"""Start the private Codespaces web UI and return when it is ready. No VK calls."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
PORT=8787

def status():
    connection=http.client.HTTPConnection('127.0.0.1',PORT,timeout=2)
    try:
        connection.request('GET','/api/status');response=connection.getresponse()
        return response.status==200 and json.loads(response.read(16384)).get('app_id')=='vk-photo-geo-local'
    except (OSError,ValueError,http.client.HTTPException,AttributeError):return False
    finally:connection.close()

def main():
    if status():
        print(f'VK Photo Archive is already running: http://localhost:{PORT}');return 0
    runtime=ROOT/'.runtime';runtime.mkdir(exist_ok=True)
    with (runtime/'web.log').open('ab') as log:
        options={'creationflags':subprocess.CREATE_NO_WINDOW} if os.name=='nt' else {'start_new_session':True}
        process=subprocess.Popen([sys.executable,'geo_web.py','--no-browser','--port',str(PORT)],cwd=ROOT,
                                 stdin=subprocess.DEVNULL,stdout=log,stderr=log,**options)
    for _ in range(40):
        if process.poll() is not None:break
        if status():
            (runtime/'web.pid').write_text(str(process.pid),encoding='ascii')
            print(f'VK Photo Archive: http://localhost:{PORT}')
            print('Open Ports > 8787 > Open in Browser. Keep Port Visibility: Private.')
            return 0
        time.sleep(.25)
    if process.poll() is None:process.terminate()
    print('Web startup failed. See .runtime/web.log; check that port 8787 is free.',file=sys.stderr)
    return 1

if __name__=='__main__':raise SystemExit(main())
