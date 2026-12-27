"""One isolated yt-dlp job; stdout is a small JSON event stream, never raw site logs."""
import json
import os
from pathlib import Path
import shutil
import sys
import time

LIMIT = 2 * 1024 ** 3


def emit(event, **values):
    print(json.dumps(dict(event=event, **values), ensure_ascii=False), flush=True)


def ffmpeg_path():
    configured = os.environ.get('FFMPEG_LOCATION')
    if configured:
        path = Path(configured)
        if path.is_dir():
            path /= 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'
        if path.is_file():
            return str(path)
    installed = shutil.which('ffmpeg')
    if installed:
        return installed
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        return None


class QuietLogger:
    def debug(self, message): pass
    def info(self, message): pass
    def warning(self, message): pass
    def error(self, message): pass


def friendly_error(error):
    text = str(error).lower()
    if isinstance(error, PermissionError) or any(word in text for word in (
            'no space left on device', 'disk full', 'not enough space on the disk',
            '[errno 13]', '[winerror 5]', 'open for writing: permission denied')):
        return 'Не удалось записать файл. Проверьте свободное место и доступ к data/videos.'
    if any(word in text for word in ('private', 'login', 'sign in', 'log in', 'cookies', 'members', 'premium', '403', 'permission')):
        return 'Сайт ограничил доступ или требует вход. Проверьте доступность ролика в браузере. Закрытые видео этим режимом не загружаются.'
    if 'drm' in text:
        return 'Видео защищено DRM и не поддерживается.'
    if 'format' in text and ('not available' in text or 'requested' in text):
        return 'Нет подходящего формата для этого качества. Выберите «Лучшее доступное»; при повторной ошибке обновите загрузчик через Setup.cmd.'
    if any(word in text for word in ('unsupported url', 'not found', '404', 'unavailable', 'removed')):
        return 'Ролик не найден, недоступен или ссылка не поддерживается загрузчиком. Нужна прямая ссылка на видео.'
    if '429' in text or 'too many' in text:
        return 'Сайт временно ограничил частоту запросов. Повторите позже.'
    if any(word in text for word in ('timed out', 'timeout', 'network', 'connection', 'resolve')):
        return 'Не удалось получить видео по сети. Проверьте соединение и повторите позже.'
    return 'Сайт не отдал видео или изменил формат страницы. Проверьте ссылку и обновите загрузчик через Setup.cmd.'


def download(job):
    import yt_dlp
    from yt_dlp.postprocessor import PostProcessor

    folder = Path(job['folder']).resolve()
    ffmpeg = ffmpeg_path()
    quality = job['quality']
    ceiling = '' if quality == 'best' else f'[height<=?{int(quality)}]'
    combined = f'b[ext=mp4]{ceiling}/b{ceiling}'
    formats = f'bv*[ext=mp4]{ceiling}+ba[ext=m4a]/{combined}/bv*{ceiling}+ba' if ffmpeg else combined
    last = 0.0

    def progress(data):
        nonlocal last
        if (data.get('downloaded_bytes') or 0) > LIMIT:
            raise RuntimeError('Лимит файла — 2 ГБ. Выберите меньшее качество.')
        now = time.monotonic()
        if data['status'] == 'downloading' and now - last < .3:
            return
        last = now
        emit('progress', state='processing' if data['status'] == 'finished' else 'downloading',
             title=str(data.get('info_dict', {}).get('title', ''))[:300],
             downloaded=data.get('downloaded_bytes'), total=data.get('total_bytes') or data.get('total_bytes_estimate'),
             speed=data.get('speed'), eta=data.get('eta'))

    def match(info, *, incomplete=False):
        if info.get('is_live') or info.get('live_status') in ('is_live', 'is_upcoming'):
            raise RuntimeError('Прямые эфиры не поддерживаются. Дождитесь записи трансляции.')
        if (info.get('filesize') or info.get('filesize_approx') or 0) > LIMIT:
            raise RuntimeError('Лимит файла — 2 ГБ. Выберите меньшее качество.')

    class Completed(PostProcessor):
        def run(self, info):
            path = Path(info['filepath']).resolve()
            if path.parent != folder or not path.is_file() or path.stat().st_size > LIMIT:
                raise RuntimeError('Файл не сохранён или превышает лимит 2 ГБ.')
            emit('done', filename=path.name)
            return [], info

    options = dict(format=formats, outtmpl=str(folder / '%(title).110B [%(id).40B].%(ext)s'),
                   windowsfilenames=True, noplaylist=True, playlistend=1, lazy_playlist=True,
                   logger=QuietLogger(), quiet=True, noprogress=True, cachedir=False,
                   socket_timeout=20, retries=2, fragment_retries=2, concurrent_fragment_downloads=1,
                   max_filesize=LIMIT, match_filter=match, progress_hooks=[progress],
                   postprocessor_hooks=[lambda _: emit('progress', state='processing')],
                   overwrites=False, continuedl=True, fixup='detect_or_warn',
                   merge_output_format='mp4/mkv', geo_bypass=False)
    if ffmpeg:
        options['ffmpeg_location'] = ffmpeg
    node = shutil.which('node')
    if node:
        options['js_runtimes'] = {'node': {'path': node}}
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(job['url'], download=False)
        if not info or info.get('_type') in ('playlist', 'multi_video') or 'entries' in info:
            raise RuntimeError('Вставьте ссылку на один ролик. Плейлисты и страницы каналов не поддерживаются.')
        match(info)
        emit('progress', state='fetching', title=str(info.get('title', ''))[:300])
        ydl.add_post_processor(Completed(ydl), when='after_move')
        ydl.process_ie_result(info, download=True)


if __name__ == '__main__':
    try:
        download(json.loads(sys.stdin.readline(8192)))
    except RuntimeError as error:
        # Only our fixed Russian diagnostics are exposed; yt-dlp DownloadError is classified below.
        emit('error', message=str(error) if str(error).startswith(('Лимит', 'Прямые', 'Вставьте', 'Файл')) else friendly_error(error))
        raise SystemExit(1)
    except Exception as error:
        emit('error', message=friendly_error(error))
        raise SystemExit(1)
