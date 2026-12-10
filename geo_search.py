"""City lookup and bounded public VK photo search; no community messages."""
import hashlib,json,math,sqlite3,threading,time
from contextlib import contextmanager
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
from urllib.parse import urlsplit
import requests

RADII=(10,100,800,6000,50000)
PAGE_SIZE=30
MAX_OFFSET=3000

def coordinates(lat,lon):
    """Missing/invalid GPS stays missing; (0,0) is a valid pair, not a default."""
    if lat is None or lon is None or isinstance(lat,bool) or isinstance(lon,bool):return None
    if isinstance(lat,str) and not lat.strip() or isinstance(lon,str) and not lon.strip():return None
    try:
        lat,lon=float(lat),float(lon)
        if math.isfinite(lat) and math.isfinite(lon) and -90<=lat<=90 and -180<=lon<=180:
            return {'lat':lat,'long':lon}
    except (ValueError,TypeError):pass
    return None

def manual_center(lat,lon):
    point=coordinates(lat,lon)
    if point is None:raise ValueError('Широта: −90…90; долгота: −180…180. Нужны оба значения.')
    return dict(point,id='manual',name='Выбранная точка',label=f"Точка {point['lat']:.5f}, {point['long']:.5f}")

def distance_m(a,b):
    lat1,lat2=math.radians(a['lat']),math.radians(b['lat'])
    dlat=lat2-lat1;dlon=math.radians(b['long']-a['long'])
    h=math.sin(dlat/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return round(6371008.8*2*math.asin(math.sqrt(min(1,max(0,h)))))

def preview(photo):
    candidates=[]
    sizes=photo.get('sizes')
    if not isinstance(sizes,list):return ''
    for size in sizes:
        if not isinstance(size,dict):continue
        url=safe_image(size.get('url'))
        try:area=max(0,int(size.get('width',0)))*max(0,int(size.get('height',0)))
        except (ValueError,TypeError):area=0
        if url:candidates.append((area,url))
    # A broken size must not remove the whole photograph.
    return max(candidates,default=(0,''))[1]

def dates(start,end):
    try:
        a=date.fromisoformat(start);b=date.fromisoformat(end)
        if a.year<1970 or a>b:raise ValueError()
        return int(datetime.combine(a,datetime.min.time(),timezone.utc).timestamp()),int(datetime.combine(b+timedelta(days=1),datetime.min.time(),timezone.utc).timestamp())-1
    except (ValueError,TypeError,OverflowError):raise ValueError('Укажите правильные даты с 1970 года: начало не позже окончания.')

def safe_image(url):
    if not isinstance(url,str):return ''
    try:
        u=urlsplit(url);host=(u.hostname or '').lower()
        domains=('userapi.com','vkuserphoto.ru','vkuser.net','vk.com','vk.ru','vk-cdn.net')
        return url if u.scheme=='https' and not u.username and not u.password and (u.port in (None,443)) and any(host==d or host.endswith('.'+d) for d in domains) else ''
    except ValueError:return ''

class Cities:
    @contextmanager
    def db(self):
        connection=sqlite3.connect(self.path)
        try:
            with connection:yield connection
        finally:connection.close()
    def __init__(self,path,session=None):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.http=session or requests.Session();self.lock=threading.Lock();self.last=0
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS queries (q TEXT PRIMARY KEY, data TEXT, created REAL)')
            db.execute('CREATE TABLE IF NOT EXISTS cities (id TEXT PRIMARY KEY, data TEXT)')
    def search(self,name):
        if not isinstance(name,str):raise ValueError('Название города должно быть текстом.')
        name=name.strip()
        if not 2<=len(name)<=100:raise ValueError('Введите название города: от 2 до 100 символов.')
        key=name.casefold()
        with self.lock:
            with self.db() as db:
                cached=db.execute('SELECT data FROM queries WHERE q=? AND created>?',(key,time.time()-30*86400)).fetchone()
                if cached:return json.loads(cached[0])
            time.sleep(max(0,1.1-(time.monotonic()-self.last)));self.last=time.monotonic()
            try:
                r=self.http.get('https://geocoding-api.open-meteo.com/v1/search',params={'name':name,'count':8,'language':'ru','format':'json'},headers={'User-Agent':'VKPhotoGeoLocal/1.0'},timeout=15)
                r.raise_for_status();data=r.json()
                if not isinstance(data,dict) or not isinstance(data.get('results',[]),list):raise ValueError()
            except (requests.RequestException,ValueError):raise RuntimeError('Сервис поиска городов недоступен. Попробуйте позже.')
            result=[]
            for row in data.get('results',[]):
                try:
                    lat=float(row['latitude']);lon=float(row['longitude'])
                    if not math.isfinite(lat) or not math.isfinite(lon) or not -90<=lat<=90 or not -180<=lon<=180:continue
                    if not str(row.get('feature_code','')).startswith('PPL'):continue
                    result.append({'id':str(int(row['id'])),'name':str(row['name']),'label':', '.join(dict.fromkeys(str(row[k]) for k in ('name','admin1','country') if row.get(k))),'lat':lat,'long':lon})
                except (KeyError,ValueError,TypeError):continue
            with self.db() as db:
                db.execute('INSERT OR REPLACE INTO queries VALUES(?,?,?)',(key,json.dumps(result,ensure_ascii=False),time.time()))
                for city in result:db.execute('INSERT OR REPLACE INTO cities VALUES(?,?)',(city['id'],json.dumps(city,ensure_ascii=False)))
            return result
    def get(self,ident):
        with self.db() as db:row=db.execute('SELECT data FROM cities WHERE id=?',(str(ident),)).fetchone()
        if not row:raise ValueError('Сначала найдите и выберите город из списка.')
        return json.loads(row[0])

def photo_page(client,city,start,end,radius=6000,offset=0,q=''):
    lo,hi=dates(start,end)
    if not isinstance(q,str) or len(q)>300:raise ValueError('Поисковая фраза — не больше 300 символов.')
    q=q.strip()
    center=coordinates(city.get('lat'),city.get('long')) if isinstance(city,dict) else None
    if city is not None and center is None:raise ValueError('Некорректные координаты центра.')
    if center is None and not q:raise ValueError('Укажите поисковую фразу или выберите место.')
    if isinstance(radius,bool) or not isinstance(radius,int) or radius not in RADII:raise ValueError('Неподдерживаемый радиус.')
    if isinstance(offset,bool) or not isinstance(offset,int) or offset<0 or offset>=MAX_OFFSET:raise ValueError('Достигнут лимит страниц. Сузьте период.')
    params=dict(start_time=lo,end_time=hi,sort=0,count=min(PAGE_SIZE,MAX_OFFSET-offset),offset=offset)
    if center:params.update(lat=center['lat'],long=center['long'],radius=radius)
    if q:params['q']=q
    response=client.call('photos.search',**params)
    if not isinstance(response,dict):raise RuntimeError('VK вернул неожиданный ответ.')
    rows=response.get('items')
    if not isinstance(rows,list):raise RuntimeError('VK вернул неожиданный ответ вместо списка фотографий.')
    items=[];seen=set();raw_ids=[];skipped=0
    for p in rows:
        try:
            if not isinstance(p,dict):raise ValueError()
            owner=int(p['owner_id']);ident=int(p['id']);stamp=int(p.get('date',0))
            raw_ids.append(f'{owner}_{ident}')
            if owner==0 or ident<=0 or not lo<=stamp<=hi:
                skipped+=1;continue
            key=f'{owner}_{ident}'
            if key in seen:continue
            seen.add(key)
            geo=coordinates(p.get('lat'),p.get('long'))
            distance=distance_m(center,geo) if geo and center else None
            items.append({'id':key,'kind':'photo','url':f'https://vk.com/photo{key}','image':preview(p),'text':str(p.get('text') or '')[:2000],'date':datetime.fromtimestamp(stamp,timezone.utc).isoformat(),'has_geo':geo is not None,'geo':geo,'geo_source':'photo' if geo else None,'distance_m':distance,'inside_radius':distance<=radius if distance is not None else None})
        except (ValueError,KeyError,TypeError,OverflowError,OSError):skipped+=1
    next_offset=offset+len(rows)
    try:total=max(0,int(response['count']))
    except (KeyError,ValueError,TypeError):total=None
    more=len(rows)>0 and (next_offset<total if total is not None else len(rows)>=PAGE_SIZE)
    limited=more and next_offset>=MAX_OFFSET
    warnings=[]
    if total is not None and not rows and offset<total:warnings.append('VK вернул пустую страницу раньше заявленного конца выдачи.')
    if skipped:warnings.append(f'Пропущено некорректных или выходящих за даты записей: {skipped}.')
    fingerprint=hashlib.sha256(json.dumps(raw_ids).encode()).hexdigest() if raw_ids else None
    return {'items':items,'city':city,'total':total,'next_offset':next_offset if more and not limited else None,'limited':limited,'radius':radius,'raw_count':len(rows),'fingerprint':fingerprint,'warnings':warnings,'notice':'Геометки предоставлены VK, а не проверены по EXIF. Даты — загрузка фото (UTC), не момент съёмки. Выдача может быть неполной.'}
