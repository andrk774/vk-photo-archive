"""Synthetic download process: no network access, used by queue and browser tests."""
import json
from pathlib import Path
import sys
import time

job=json.loads(sys.stdin.readline())
folder=Path(job['folder'])
def emit(**data):print(json.dumps(data),flush=True)
emit(event='progress',state='downloading',title='Тестовое видео <script>window.BAD=true</script>',downloaded=16,total=32,speed=8,eta=2)
if 'slow' in job['url']:
    time.sleep(60)
elif 'error' in job['url']:
    emit(event='error',message='Тест: видео недоступно.')
    raise SystemExit(1)
else:
    time.sleep(.35)
    (folder/'Тестовый ролик.mp4').write_bytes(b'local video test fixture')
    emit(event='done',filename='../outside.mp4' if 'escape' in job['url'] else 'Тестовый ролик.mp4')
