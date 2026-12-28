"""Local-only browser UI. Does not launch bot workers or send messages."""
import argparse,errno,http.client,json,mimetypes,os,re,secrets,socket,threading,webbrowser
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote,urlsplit
from video_downloads import VideoDownloads
from local_settings import LocalSettings,SettingsConflict,usable_token
from geo_search import Cities,photo_page,manual_center
from search_modes import METHODS,mode_name,search_page,community_refs,resolve_community
from vk_core import VKClient,VkApiError

ROOT=Path(__file__).resolve().parent

def codespaces_host(port):
    """Trust only this Codespace's configured hostname, never forwarded headers."""
    name=os.environ.get('CODESPACE_NAME','')
    domain=os.environ.get('GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN','')
    if (os.environ.get('CODESPACES')=='true' and domain=='app.github.dev'
            and len(name)<=100 and re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',name)):
        return f'{name}-{port}.{domain}'
    return ''

class LocalServer(ThreadingHTTPServer):
    # Windows SO_REUSEADDR permits two listeners on one port. Keep one owner.
    allow_reuse_address=False
    def server_bind(self):
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        super().server_bind()
    def server_close(self):
        try:
            if getattr(self,'close_videos',None):self.close_videos()
        finally:super().server_close()
def make_server(port=8787,cities=None,client=None,settings_path=None,client_factory=None,video_downloads=None):
    settings=LocalSettings(settings_path or ROOT/'.env')
    client_factory=client_factory or (lambda token,version:VKClient(token,version,min_interval=.6))
    def new_client():
        values=settings.values();token=values.get('VK_SEARCH_TOKEN')
        return client_factory(token,values.get('VK_API_VERSION') or '5.199') if usable_token(token) else None
    client=client or new_client()
    verified=False
    capabilities={mode:{'state':'unknown','method':method} for mode,method in METHODS.items()}
    cities=cities or Cities(ROOT/'data'/'geo_cache.sqlite3')
    csrf=secrets.token_urlsafe(32)
    search_slot=threading.BoundedSemaphore(1)
    video_lock=threading.Lock()
    def videos():
        nonlocal video_downloads
        with video_lock:
            if video_downloads is None:video_downloads=VideoDownloads(ROOT/'data'/'videos')
            return video_downloads
    def public_status():
        return dict(settings.status(),configured=client is not None,search_verified=verified,capabilities=capabilities,csrf=csrf,app_id='vk-photo-geo-local',ui_version='2026-12-10-video',environment='codespaces' if cloud_host else 'local')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def allowed(self):
            host=self.headers.get('Host','');allowed={f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}
            origin=self.headers.get('Origin')
            origins={'http://'+h for h in allowed}
            if cloud_host:allowed.add(cloud_host);origins.add('https://'+cloud_host)
            return host in allowed and (not origin or origin in origins)
        def send(self,status,data,kind='application/json; charset=utf-8'):
            body=json.dumps(data,ensure_ascii=False).encode() if kind.startswith('application/json') else data
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','strict-origin-when-cross-origin')
            self.send_header('Content-Security-Policy',"default-src 'self'; img-src https: data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'")
            self.end_headers()
            try:self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
        def do_GET(self):
            if not self.allowed():return self.send(403,{'error':'Доступ только с локальной страницы.'})
            path=urlsplit(self.path).path
            if path=='/api/status':return self.send(200,public_status())
            if path=='/api/videos':
                try:return self.send(200,videos().status())
                except (OSError,RuntimeError):return self.send(500,{'error':'Не удалось прочитать историю видео. Проверьте data/videos/history.json и место на диске.'})
            match=re.fullmatch(r'/api/videos/([a-f0-9]{32})/file',path)
            if match:
                try:
                    file=videos().file(match[1])
                    stream=file.open('rb')
                except (OSError,ValueError,RuntimeError):return self.send(404,{'error':'Готовый файл не найден. Возможно, он был перемещён или удалён.'})
                with stream:
                    self.send_response(200)
                    self.send_header('Content-Type',mimetypes.guess_type(file.name)[0] or 'application/octet-stream')
                    self.send_header('Content-Length',str(os.fstat(stream.fileno()).st_size))
                    self.send_header('Content-Disposition',"attachment; filename=\"video"+file.suffix+"\"; filename*=UTF-8''"+quote(file.name,safe=''))
                    self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.end_headers()
                    try:
                        while chunk:=stream.read(256*1024):self.wfile.write(chunk)
                    except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):pass
                return
            files={'/':('index.html','text/html; charset=utf-8'),'/app.js':('app.js','text/javascript; charset=utf-8'),'/style.css':('style.css','text/css; charset=utf-8')}
            files.update({'/video.js':('video.js','text/javascript; charset=utf-8'),'/video.css':('video.css','text/css; charset=utf-8')})
            files['/gallery.js']=('gallery.js','text/javascript; charset=utf-8')
            files.update({'/vendor/leaflet.js':('vendor/leaflet.js','text/javascript'),'/vendor/leaflet.css':('vendor/leaflet.css','text/css'),'/export.js':('export.js','text/javascript')})
            if path not in files:return self.send(404,{'error':'Не найдено'})
            file,kind=files[path];return self.send(200,(ROOT/'geo_ui'/file).read_bytes(),kind)
        def do_POST(self):
            nonlocal client,verified
            active_mode='photos'
            # Drain bounded request bodies before rejecting them. Closing a socket
            # with unread POST data can reset it before Windows receives our 403.
            try:length=int(self.headers.get('Content-Length','0'))
            except ValueError:return self.send(400,{'error':'Некорректный размер запроса.'})
            if not 0<length<=16384:return self.send(400,{'error':'Слишком большой или пустой запрос.'})
            previous_timeout=self.connection.gettimeout()
            try:
                self.connection.settimeout(10)
                body=self.rfile.read(length)
            except OSError:return self.send(400,{'error':'Не удалось прочитать запрос.'})
            finally:self.connection.settimeout(previous_timeout)
            if not self.allowed() or not secrets.compare_digest(self.headers.get('X-Local-Token',''),csrf):return self.send(403,{'error':'Обновите локальную страницу.'})
            try:
                data=json.loads(body)
                if not isinstance(data,dict):raise ValueError('Ожидается объект JSON.')
                if self.path=='/api/videos':return self.send(202,videos().submit(data.get('url'),data.get('quality','best')))
                video_action=re.fullmatch(r'/api/videos/([a-f0-9]{32})/(cancel|retry)',self.path)
                if video_action:
                    action=videos().cancel if video_action[2]=='cancel' else videos().retry
                    return self.send(200,action(video_action[1]))
                if self.path in ('/api/settings','/api/settings/check'):
                    if not search_slot.acquire(blocking=False):return self.send(409,{'error':'Запрос VK ещё выполняется. Дождитесь его окончания и повторите действие.'})
                    try:
                        if self.path=='/api/settings':
                            settings.update(data.get('scope'),data.get('action'),data)
                            if data.get('scope')=='search':
                                client=new_client();verified=False
                                for mode,method in METHODS.items():capabilities[mode]={'state':'unknown','method':method}
                            return self.send(200,public_status())
                        if client is None:raise ValueError('Сначала сохраните токен поиска.')
                        active_mode=mode_name(data.get('mode','photos'))
                        capabilities[active_mode]={'state':'unknown','method':METHODS[active_mode]}
                        if active_mode=='photos':verified=False
                        checked=None
                        if active_mode=='communities':
                            refs=community_refs(data.get('communities') or settings.status().get('group_id') or '')
                            checked=refs[0];gid=resolve_community(client,checked)
                            result=client.call('wall.get',owner_id=-gid,count=1,filter='all')
                        else:result=client.call(METHODS[active_mode],q='VK Photo Geo',count=1)
                        if not isinstance(result,dict) or not isinstance(result.get('items'),list):
                            raise RuntimeError('VK вернул неожиданный ответ. Доступ к поиску не подтверждён.')
                        capabilities[active_mode]={'state':'ok','method':METHODS[active_mode],'community':checked}
                        if active_mode=='photos':verified=True
                        return self.send(200,public_status())
                    finally:search_slot.release()
                if self.path=='/api/cities':return self.send(200,{'cities':cities.search(data.get('name',''))})
                if self.path in ('/api/photos','/api/search'):
                    if not search_slot.acquire(blocking=False):return self.send(429,{'error':'Предыдущий запрос VK ещё выполняется. Повторите немного позже.'})
                    try:
                        if client is None:return self.send(503,{'error':'Добавьте токен поиска в разделе «Токены VK».'})
                        if 'settings_revision' in data and data['settings_revision']!=settings.revision:
                            raise SettingsConflict('Настройки изменились. Откройте «Токены VK», затем запустите поиск заново.')
                        active_mode=mode_name(data.get('mode','photos')) if self.path=='/api/search' else 'photos'
                        use_geo=data.get('use_geo',True)
                        if type(use_geo) is not bool:raise ValueError('Некорректный фильтр места.')
                        center=None
                        if use_geo:center=manual_center(data.get('lat'),data.get('long')) if data.get('city_id')=='manual' else cities.get(data.get('city_id',''))
                        if self.path=='/api/photos':
                            result=photo_page(client,center,data.get('start',''),data.get('end',''),data.get('radius',6000),data.get('offset',0),data.get('q',''))
                        else:result=search_page(client,active_mode,center,data)
                        if result.get('method_available',True):
                            capabilities[active_mode]={'state':'ok','method':METHODS[active_mode],'community':result.get('checked_community')}
                            if active_mode=='photos':verified=True
                        else:capabilities[active_mode]={'state':'error','method':METHODS[active_mode],'code':result.get('vk_error_code'),'community':result.get('checked_community')}
                        result['capabilities']=capabilities
                    finally:search_slot.release()
                    return self.send(200,result)
                return self.send(404,{'error':'Не найдено'})
            except VkApiError as e:
                method=e.method if e.method in (*METHODS.values(),'utils.resolveScreenName') else METHODS[active_mode]
                capabilities[active_mode]={'state':'error','method':method,'code':e.code}
                if active_mode=='photos':verified=False
                if e.code == 1051:
                    message=(f'VK запретил {method} для текущего типа профиля (код 1051). '
                             'Результаты этого запроса не получены. Уточните доступ в поддержке VK для разработчиков. '
                             'Другие режимы проверяются отдельно; автоматического переключения нет.')
                else:
                    message=f'VK отказал в вызове {method} (код {e.code}). Проверьте доступ ключа. Результаты не получены.'
                return self.send(502,{'error':message,'vk_error_code':e.code,'method':method,'mode':active_mode,'capabilities':capabilities})
            except SettingsConflict as e:return self.send(409,{'error':str(e)})
            except OSError:return self.send(500,{'error':'Не удалось сохранить данные загрузки. Проверьте место на диске и доступ к data/videos.' if self.path.startswith('/api/videos') else 'Не удалось прочитать или сохранить настройки. Проверьте доступ к папке проекта.'})
            except ValueError as e:return self.send(400,{'error':str(e)[:180]})
            except TypeError:return self.send(400,{'error':'Проверьте город, период, радиус и номер страницы.'})
            except RuntimeError as e:return self.send(502,{'error':str(e)})
            except Exception:return self.send(500,{'error':'Не удалось обработать запрос. Попробуйте снова.'})
    server=LocalServer(('127.0.0.1',port),Handler);server.daemon_threads=True
    server.close_videos=lambda:video_downloads.close() if video_downloads else None
    cloud_host=codespaces_host(server.server_port)
    return server

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=8787);parser.add_argument('--no-browser',action='store_true');parser.add_argument('--settings',action='store_true');args=parser.parse_args()
    try:server=make_server(args.port)
    except OSError as error:
        if error.errno not in (errno.EADDRINUSE,errno.EACCES) and getattr(error,'winerror',None) not in (10048,10013):raise
        connection=http.client.HTTPConnection('127.0.0.1',args.port,timeout=2)
        try:
            connection.request('GET','/api/status');response=connection.getresponse()
            existing=response.status==200 and json.loads(response.read(16384)).get('app_id')=='vk-photo-geo-local'
        except (OSError,ValueError,AttributeError,http.client.HTTPException):existing=False
        finally:connection.close()
        if not existing:parser.exit(1,'Port is busy. Stop the old server with Ctrl+C or use --port 8788.\n')
        url=f'http://127.0.0.1:{args.port}'+('/?settings=1' if args.settings else '')
        print(f'Already running: {url}',flush=True)
        if not args.no_browser:webbrowser.open(url)
        return
    url=f'http://127.0.0.1:{server.server_port}'+('/?settings=1' if args.settings else '')
    print(f'VK Photo Geo: {url}\nCtrl+C stops the local server.',flush=True)
    if not args.no_browser:threading.Timer(.5,lambda:webbrowser.open(url)).start()
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
if __name__=='__main__':main()
