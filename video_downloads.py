"""Bounded local video queue. All extractor work runs in a disposable child process."""
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit, urlunsplit
import uuid

ROOT = Path(__file__).resolve().parent
ACTIVE = {'queued', 'fetching', 'downloading', 'processing', 'cancelling'}
EXTENSIONS = {'.mp4', '.webm', '.mkv', '.mov', '.m4v', '.flv', '.avi', '.ts'}
HOSTS = {'vk.com', 'www.vk.com', 'm.vk.com', 'vk.ru', 'www.vk.ru', 'm.vk.ru',
         'vkvideo.ru', 'www.vkvideo.ru', 'm.vkvideo.ru',
         'youtube.com', 'www.youtube.com', 'm.youtube.com', 'youtu.be',
         'rutube.ru', 'www.rutube.ru'}


def validate_url(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 2048:
        raise ValueError('Вставьте ссылку на один видеоролик.')
    value = value.strip()
    if any(ord(c) < 32 for c in value) or '\\' in value:
        raise ValueError('Некорректная ссылка.')
    try:
        parts = urlsplit(value)
        valid = (parts.scheme in ('http', 'https') and parts.hostname in HOSTS
                 and not parts.username and not parts.password and parts.port in (None, 80, 443))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError('Поддерживаются ссылки VK, VK Видео, YouTube и Rutube.')
    if not parts.path or parts.path == '/':
        raise ValueError('Нужна ссылка на ролик, а не главная страница сайта.')
    return urlunsplit(('https', parts.netloc.lower(), parts.path, parts.query, ''))


def stop_process(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=subprocess.CREATE_NO_WINDOW, timeout=10, check=False)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if process.poll() is None:
        process.kill()
    process.wait(timeout=10)


class VideoDownloads:
    def __init__(self, root, *, command=None, require_tools=True, timeout=3600):
        self.root = Path(root).resolve()
        self.command = command or [sys.executable, '-u', str(ROOT / 'video_worker.py')]
        self.require_tools = require_tools
        self.timeout = timeout
        self.condition = threading.Condition(threading.RLock())
        self.jobs = []
        self.thread = None
        self.stopping = False
        history = self.root / 'history.json'
        if history.exists():
            try:
                records = json.loads(history.read_text(encoding='utf-8'))
                if not isinstance(records, list):
                    raise ValueError()
                for job in records[-100:]:
                    if (not isinstance(job, dict) or not re.fullmatch(r'[a-f0-9]{32}', job.get('id', ''))
                            or job.get('quality') not in ('best', '1080', '720', '480')
                            or job.get('state') not in ACTIVE | {'done','error','cancelled','interrupted'}
                            or not isinstance(job.get('url'),str)):
                        continue
                    if job.get('state') in ACTIVE:
                        job.update(state='interrupted', message='Программа была остановлена. Нажмите «Повторить».')
                    self.jobs.append(job)
            except (ValueError, TypeError, OSError):
                raise RuntimeError('Не удалось прочитать историю видео: data/videos/history.json. Сохраните её копию перед исправлением.') from None

    def _save(self):
        self.root.mkdir(parents=True, exist_ok=True)
        temp = self.root / 'history.tmp'
        temp.write_text(json.dumps(self.jobs, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(self.root / 'history.json')

    def _job(self, ident):
        for job in self.jobs:
            if job['id'] == ident:
                return job
        raise ValueError('Загрузка не найдена.')

    def status(self):
        with self.condition:
            return {'jobs': [self._public(j) for j in reversed(self.jobs)],
                    'available': not self.require_tools or importlib.util.find_spec('yt_dlp') is not None,
                    'storage': 'data/videos', 'limit_mb': 2048}

    def _public(self, job):
        result = {k: job.get(k) for k in ('id', 'url', 'quality', 'state', 'title', 'created',
                                        'downloaded', 'total', 'speed', 'eta', 'message', 'size', 'filename')}
        result['file_url'] = f"/api/videos/{job['id']}/file" if job['state'] == 'done' else None
        return result

    def submit(self, url, quality='best'):
        url = validate_url(url)
        if quality not in ('best', '1080', '720', '480'):
            raise ValueError('Выберите качество из списка.')
        with self.condition:
            if self.stopping:
                raise RuntimeError('Программа завершает работу.')
            if self.require_tools and importlib.util.find_spec('yt_dlp') is None:
                raise RuntimeError('Не установлен загрузчик. Закройте программу и запустите Setup.cmd, затем Start.cmd.')
            for job in self.jobs:
                if job['state'] in ACTIVE and job['url'] == url and job['quality'] == quality:
                    return self._public(job)
            if sum(j['state'] in ACTIVE for j in self.jobs) >= 8:
                raise ValueError('В очереди уже 8 видео. Дождитесь загрузки или отмените лишние.')
            job = dict(id=uuid.uuid4().hex, url=url, quality=quality, state='queued', title='',
                       created=int(time.time()), downloaded=0, total=None, speed=None, eta=None,
                       message='', filename=None, size=None)
            # Keep the newest 100 records; never remove downloaded files automatically.
            if len(self.jobs) >= 100:
                oldest = next((j for j in self.jobs if j['state'] not in ACTIVE), None)
                if oldest:
                    self.jobs.remove(oldest)
            self.jobs.append(job)
            try:
                self._save()
            except OSError:
                self.jobs.remove(job)
                raise
            if self.thread is None:
                self.thread = threading.Thread(target=self._loop, name='video-queue', daemon=True)
                self.thread.start()
            self.condition.notify_all()
            return self._public(job)

    def cancel(self, ident):
        with self.condition:
            job = self._job(ident)
            if job['state'] in ACTIVE:
                job.update(state='cancelled' if job['state'] == 'queued' else 'cancelling', message='Отменено пользователем.')
                self._save()
            return self._public(job)

    def retry(self, ident):
        with self.condition:
            job = self._job(ident)
            if job['state'] not in ('error', 'cancelled', 'interrupted'):
                raise ValueError('Повтор доступен после ошибки, отмены или остановки программы.')
            return self.submit(job['url'], job['quality'])

    def _path(self, job, filename):
        if not isinstance(filename, str) or not filename or Path(filename).name != filename:
            raise ValueError('Недопустимое имя видеофайла.')
        folder = self.root / job['id']
        path = (folder / filename).resolve()
        if (folder.resolve().parent != self.root or path.parent != folder.resolve()
                or path.suffix.lower() not in EXTENSIONS or not path.is_file()):
            raise ValueError('Видеофайл не найден в папке загрузки.')
        return path

    def file(self, ident):
        with self.condition:
            job = self._job(ident)
            if job['state'] != 'done':
                raise ValueError('Видео ещё не готово.')
            return self._path(job, job.get('filename'))

    def _loop(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.stopping or any(j['state'] == 'queued' for j in self.jobs))
                if self.stopping:
                    return
                job = next(j for j in self.jobs if j['state'] == 'queued')
                job['state'] = 'fetching'
            try:
                self._run(job)
            except Exception:
                with self.condition:
                    job.update(state='error', message='Не удалось запустить загрузку или сохранить файл. Проверьте место на диске и Setup.cmd.')
            finally:
                with self.condition:
                    try:
                        self._save()
                    except OSError:
                        job.update(state='error', message='Не удалось сохранить историю. Проверьте свободное место и права на папку data/videos.')

    def _run(self, job):
        folder = self.root / job['id']
        folder.mkdir(parents=True, exist_ok=True)
        if folder.resolve().parent != self.root:
            raise ValueError('Invalid download folder')
        options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
        env = dict(os.environ, PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
        process = subprocess.Popen(self.command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace', env=env, **options)
        finished = threading.Event()
        deadline = time.monotonic() + self.timeout
        timed_out = threading.Event()

        def watch():
            while not finished.wait(.15):
                with self.condition:
                    cancelled = self.stopping or job['state'] == 'cancelling'
                if cancelled or time.monotonic() >= deadline:
                    if not cancelled:
                        timed_out.set()
                    stop_process(process)
                    return

        watcher = threading.Thread(target=watch, name='video-cancel', daemon=True)
        watcher.start()
        result = None
        error = None
        try:
            try:
                process.stdin.write(json.dumps({'url': job['url'], 'quality': job['quality'], 'folder': str(folder)}) + '\n')
                process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            for line in process.stdout:
                if len(line) > 32768:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                with self.condition:
                    if job['state'] == 'cancelling' or self.stopping:
                        continue
                    if event.get('event') == 'progress':
                        if event.get('state') in ('fetching', 'downloading', 'processing'):
                            job['state'] = event['state']
                        if isinstance(event.get('title'), str):
                            job['title'] = event['title'][:300]
                        for key in ('downloaded', 'total', 'speed', 'eta'):
                            number = event.get(key)
                            job[key] = number if isinstance(number, (int, float)) and math.isfinite(number) and number >= 0 else None
                    elif event.get('event') == 'done':
                        result = event.get('filename')
                    elif event.get('event') == 'error':
                        error = str(event.get('message', 'Ошибка загрузки.'))[:500]
            code = process.wait(timeout=10)
            with self.condition:
                if self.stopping:
                    job.update(state='interrupted', message='Программа остановлена. Нажмите «Повторить».')
                elif job['state'] == 'cancelling':
                    job.update(state='cancelled', message='Отменено пользователем.')
                elif timed_out.is_set():
                    job.update(state='error', message='Загрузка превысила 60 минут. Попробуйте меньшее качество.')
                elif code == 0 and result:
                    path = self._path(job, result)
                    if path.stat().st_size == 0:
                        raise ValueError('Empty download')
                    job.update(state='done', filename=path.name, size=path.stat().st_size, message='Файл готов.')
                else:
                    job.update(state='error', message=error or 'Загрузчик не сохранил видео. Проверьте ссылку и обновите yt-dlp через Setup.cmd.')
        finally:
            finished.set()
            watcher.join(timeout=12)
            stop_process(process)
            process.stdout.close()
            if not process.stdin.closed:
                process.stdin.close()

    def close(self):
        with self.condition:
            self.stopping = True
            for job in self.jobs:
                if job['state'] == 'queued':
                    job.update(state='interrupted', message='Программа остановлена. Нажмите «Повторить».')
            self.condition.notify_all()
        if self.thread:
            self.thread.join(timeout=25)
        if self.root.exists():
            with self.condition:
                self._save()
