"""Three explicit, read-only VK sources. No source switching on access denial."""
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from geo_search import PAGE_SIZE, RADII, coordinates, dates, distance_m, photo_page, preview
from vk_core import VkApiError

METHODS = {'photos':'photos.search', 'posts':'newsfeed.search', 'communities':'wall.get'}
POST_LIMIT = 1000
WALL_LIMIT = 3000
WALL_PAGE = 100


def mode_name(value):
    if not isinstance(value,str) or value not in METHODS:
        raise ValueError('Выберите режим: фотографии, записи или сообщества.')
    return value


def phrase(value):
    if not isinstance(value,str) or len(value)>300:
        raise ValueError('Поисковая фраза — не больше 300 символов.')
    return value.strip()


def integer(value,low,high,label):
    if type(value) is not int or not low<=value<=high:raise ValueError(label)
    return value


def community_refs(value):
    if not isinstance(value,str) or len(value)>1500:raise ValueError('Укажите до 10 сообществ: ссылки, короткие адреса или ID.')
    refs=[]
    for raw in re.split(r'[\s,;]+',value.strip()):
        if not raw:continue
        name=raw
        if '://' in name or name.startswith(('vk.ru/','vk.com/','www.vk.')):
            u=urlsplit(name if '://' in name else 'https://'+name)
            if u.scheme not in ('https','http') or u.hostname not in ('vk.com','vk.ru','www.vk.com','www.vk.ru') or u.username or u.password or u.port not in (None,80,443) or u.query or u.fragment:
                raise ValueError('Нужна ссылка на главную страницу сообщества VK без параметров.')
            name=u.path.strip('/')
        match=re.fullmatch(r'(?:club|public|-)?([0-9]+)',name)
        if match:
            number=int(match[1])
            if not 0<number<2**63:raise ValueError('Некорректный ID сообщества.')
            name='club'+str(number)
        elif not re.fullmatch(r'[A-Za-z][A-Za-z0-9_.]{1,63}',name):
            raise ValueError('Укажите ID или короткий адрес сообщества, например public192104129.')
        if name.casefold() not in [v.casefold() for v in refs]:refs.append(name)
    if not 1<=len(refs)<=10:raise ValueError('Укажите от 1 до 10 сообществ.')
    return refs


def resolve_community(client,ref):
    if re.fullmatch(r'club[0-9]+',ref):return int(ref[4:])
    result=client.call('utils.resolveScreenName',screen_name=ref)
    if not isinstance(result,dict) or result.get('type') not in ('group','page'):
        raise ValueError('Адрес '+ref+' не распознан как сообщество. Укажите его числовой ID.')
    return integer(result.get('object_id'),1,2**63-1,'VK вернул некорректный ID сообщества.')


def post_geo(post):
    # Only the post's own geotag. An attached/reposted photo may show another place.
    geo=post.get('geo')
    if not isinstance(geo,dict):return None
    point=geo.get('coordinates')
    if isinstance(point,dict):return coordinates(point.get('latitude'),point.get('longitude'))
    if isinstance(point,str):
        pair=point.split()
        if len(pair)==2:return coordinates(*pair)
    return None


def post_image(post):
    attachments=post.get('attachments')
    if isinstance(attachments,list):
        for item in attachments:
            if isinstance(item,dict) and item.get('type')=='photo' and isinstance(item.get('photo'),dict):
                image=preview(item['photo'])
                if image:return image
    return ''


def post_rows(rows,lo,hi,center=None,radius=None,q='',exact_text=False):
    items=[];seen=set();raw_ids=[];skipped=0
    for p in rows:
        try:
            if not isinstance(p,dict):raise ValueError()
            owner=int(p.get('owner_id',p.get('source_id',0)));ident=int(p.get('id',p.get('post_id',0)));stamp=int(p['date'])
            if owner==0 or ident<=0:raise ValueError()
            key=f'{owner}_{ident}';raw_ids.append(key)
            text=str(p.get('text') or '')
            if not lo<=stamp<=hi or exact_text and q.casefold() not in text.casefold():continue
            geo=post_geo(p);distance=distance_m(center,geo) if center and geo else None
            if exact_text and center and (distance is None or distance>radius):continue
            if key in seen:continue
            seen.add(key)
            items.append({'id':'wall'+key,'kind':'post','url':'https://vk.com/wall'+key,
                          'image':post_image(p),'text':text[:12000],
                          'date':datetime.fromtimestamp(stamp,timezone.utc).isoformat(),
                          'has_geo':geo is not None,'geo':geo,'geo_source':'post' if geo else None,
                          'distance_m':distance,'inside_radius':distance<=radius if distance is not None and radius is not None else None,
                          'source':'Сообщество '+str(-owner) if owner<0 else 'Стена '+str(owner)})
        except (ValueError,TypeError,KeyError,OverflowError,OSError):skipped+=1
    return items,raw_ids,skipped


def response_rows(response):
    if not isinstance(response,dict) or not isinstance(response.get('items'),list):
        raise RuntimeError('VK вернул неожиданный ответ вместо списка записей.')
    return response['items']


def fingerprint(ids,source=''):
    return hashlib.sha256(json.dumps([source,ids]).encode()).hexdigest() if ids else None


def posts_page(client,city,start,end,q,cursor=None):
    lo,hi=dates(start,end);q=phrase(q)
    if not q and city is None:raise ValueError('Введите поисковую фразу или выберите место.')
    cursor={} if cursor is None else cursor
    if not isinstance(cursor,dict):raise ValueError('Некорректная страница. Начните поиск заново.')
    seen=integer(cursor.get('seen',0),0,POST_LIMIT-1,'Достигнут лимит 1000 записей. Сузьте период.')
    start_from=cursor.get('start_from','')
    if not isinstance(start_from,str) or len(start_from)>2048 or (seen and not start_from):raise ValueError('Некорректный указатель страницы.')
    params=dict(q=q,start_time=lo,end_time=hi,count=min(PAGE_SIZE,POST_LIMIT-seen),extended=0)
    if city:params.update(latitude=city['lat'],longitude=city['long'])
    if start_from:params['start_from']=start_from
    result=client.call('newsfeed.search',**params);rows=response_rows(result)
    items,ids,skipped=post_rows(rows,lo,hi,city)
    token=result.get('next_from');warnings=[];limited=False;next_cursor=None
    if token:
        if not isinstance(token,str) or len(token)>2048:raise RuntimeError('VK вернул некорректную следующую страницу.')
        if token==start_from:warnings.append('VK повторил указатель страницы. Продолжение остановлено.')
        elif not rows:warnings.append('VK вернул пустую страницу с указателем продолжения. Сузьте период.')
        elif seen+len(rows)>=POST_LIMIT:limited=True
        else:next_cursor={'start_from':token,'seen':seen+len(rows)}
    if skipped:warnings.append(f'Пропущено некорректных записей: {skipped}.')
    try:total=max(0,int(result['total_count']))
    except (KeyError,TypeError,ValueError):total=None
    return dict(items=items,total=total,next=next_cursor,limited=limited,raw_count=len(rows),fingerprint=fingerprint(ids),warnings=warnings,
                notice='Даты — публикация записи (UTC). Геометка относится к записи; место съёмки вложения не подтверждено. Радиус newsfeed.search не задаётся. Индекс может быть неполным.')


def communities_page(client,city,start,end,q,communities,radius=6000,cursor=None):
    lo,hi=dates(start,end);q=phrase(q);refs=community_refs(communities)
    if type(radius) is not int or radius not in RADII:raise ValueError('Неподдерживаемый радиус.')
    cursor={'group':0,'offset':0} if cursor is None else cursor
    if not isinstance(cursor,dict):raise ValueError('Некорректная страница. Начните поиск заново.')
    group=integer(cursor.get('group'),0,len(refs)-1,'Некорректный номер сообщества.')
    offset=integer(cursor.get('offset'),0,WALL_LIMIT-1,'Достигнут лимит просмотра стены.')
    ref=refs[group];following={'group':group+1,'offset':0} if group+1<len(refs) else None
    # One wall page per user action: bounded work, including pages with no matches.
    gid=resolve_community(client,ref)
    try:response=client.call('wall.get',owner_id=-gid,filter='all',offset=offset,count=min(WALL_PAGE,WALL_LIMIT-offset))
    except VkApiError as error:
        if error.code not in (7,15,18,30,203):raise
        return dict(items=[],total=None,next=following,limited=False,raw_count=0,fingerprint=None,
                    warnings=[f'Сообщество {ref}: VK отказал в чтении стены (код {error.code}).'],
                    notice='Недоступная стена пропущена. Остальные сообщества можно проверить кнопкой «Показать ещё».',
                    method_available=False,vk_error_code=error.code,checked_community=ref)
    rows=response_rows(response)
    # wall.get has no text/date/GPS filter: apply these to returned posts locally.
    items,ids,skipped=post_rows(rows,lo,hi,city,radius,q,exact_text=True)
    scanned=offset+len(rows)
    try:total=max(0,int(response['count']))
    except (KeyError,TypeError,ValueError):total=None
    more=bool(rows) and (scanned<total if total is not None else len(rows)>=WALL_PAGE)
    limited=more and scanned>=WALL_LIMIT
    next_cursor={'group':group,'offset':scanned} if more and not limited else following
    warnings=[f'Сообщество {ref}: просмотрено {scanned} записей'+(f' из {total}.' if total is not None else '.')]
    if skipped:warnings.append(f'Пропущено некорректных записей: {skipped}.')
    if limited:warnings.append('Достигнут лимит 3000 записей этой стены. Это неполная выборка; далее — следующее сообщество, если оно указано.')
    return dict(items=items,total=None,next=next_cursor,limited=limited,raw_count=len(rows),fingerprint=fingerprint(ids,ref),warnings=warnings,
                method_available=True,checked_community=ref,
                notice='Показаны совпадения только среди просмотренных записей выбранных стен. Даты — публикация (UTC). Фраза ищется как подстрока. При фильтре места остаются только записи с собственной геометкой внутри радиуса.')


def search_page(client,mode,city,data):
    mode=mode_name(mode)
    if mode=='photos':
        result=photo_page(client,city,data.get('start',''),data.get('end',''),data.get('radius',6000),data.get('cursor',0),phrase(data.get('q','')))
        result['next']=result['next_offset']
    elif mode=='posts':result=posts_page(client,city,data.get('start',''),data.get('end',''),data.get('q',''),data.get('cursor'))
    else:result=communities_page(client,city,data.get('start',''),data.get('end',''),data.get('q',''),data.get('communities',''),data.get('radius',6000),data.get('cursor'))
    return dict(result,mode=mode,method=METHODS[mode])
