
const $=id=>document.getElementById(id);
let csrf='',configured=false,city=null,query=null,next=null,busy=false,retryOffset=null,apiTotal=null,map=null,markers=null,centerLayers=null;
let tokenBusy=false,settingsState={revision:0,community_configured:false,search_verified:false};
let mode='photos';
const modes={photos:{title:'Фотографии',method:'photos.search',hint:'Поиск публичных фотографий по тексту, месту и дате загрузки.'},posts:{title:'Записи',method:'newsfeed.search',hint:'Поиск публичных записей по тексту, месту и дате публикации. Область вокруг точки определяет VK; радиус не задаётся.'},communities:{title:'Сообщества',method:'wall.get',hint:'Просмотр стен выбранных сообществ. Фильтры по фразе, датам и геометке применяются к полученным записям. Совпадения могут встретиться на следующих страницах.'}};
const useGeo=()=>$('useGeo').checked;
const hasRadius=()=>useGeo()&&mode!=='posts';
const itemLabel=p=>p.kind==='post'?'Запись':'Фото';
const distanceText=p=>Number.isFinite(p.distance_m)?' · '+fmt(p.distance_m)+' от центра':'';
function ready(){return configured&&(!useGeo()||city)&&(mode==='communities'?$('communities').value.trim():useGeo()||$('searchText').value.trim());}
function accessText(m){const c=settingsState.capabilities?.[m];return !configured?'Ключ не добавлен':c?.state==='ok'?'Запрос выполнен успешно'+(c.community?' · '+c.community:''):c?.state==='error'?'Отказ VK'+(c.code?' · код '+c.code:'')+(c.community?' · '+c.community:''):'Доступ ещё не проверен';}
function renderAccess(){
 $('modeAccess').textContent=modes[mode].method+' · '+accessText(mode);
 $('capabilities').replaceChildren();for(const [key,value] of Object.entries(modes)){const li=document.createElement('li');li.textContent=value.title+' — '+accessText(key);li.dataset.state=settingsState.capabilities?.[key]?.state||'unknown';$('capabilities').append(li);}
}
function syncMode(){
 for(const b of document.querySelectorAll('[data-mode]'))b.setAttribute('aria-pressed',String(b.dataset.mode===mode));
 $('communitiesField').hidden=mode!=='communities';$('communities').required=mode==='communities';$('communities').disabled=mode!=='communities'||busy||tokenBusy;
 $('placeFields').hidden=!useGeo();$('radiusField').hidden=!hasRadius();$('dateLabel').textContent=mode==='photos'?'Дата загрузки: с':'Дата публикации: с';
 $('searchText').required=mode!=='communities'&&!useGeo();$('findPhotos').textContent=mode==='photos'?'Показать фотографии':'Показать записи';
 $('modeHint').textContent=modes[mode].hint;$('filterNote').textContent='Даты в UTC, последний день включён. '+(mode==='posts'?'Точка поиска не означает, что каждая запись имеет геометку.':mode==='communities'&&useGeo()?'Без собственной геометки запись исключается из поиска.':hasRadius()?'Радиус — окружность вокруг точки, а не границы города.':'Место поиска не ограничено.');
 $('onlyInside').disabled=!hasRadius();$('centerMap').disabled=!useGeo()||!city;
 $('order').querySelector('[value="near"]').disabled=!useGeo()||!city;
 if(!useGeo()&&$('order').value==='near')$('order').value='new';
 if(!hasRadius())$('onlyInside').checked=false;
 renderAccess();
}
for(const b of document.querySelectorAll('[data-mode]'))b.onclick=()=>{if(busy||tokenBusy||mode===b.dataset.mode)return;mode=b.dataset.mode;$('useGeo').checked=mode==='photos';$('checkMode').value=mode;reset();syncMode();centerMap();lock(false);status(modes[mode].hint);};
$('useGeo').onchange=()=>{reset();syncMode();centerMap();lock(false);};
for(const id of ['searchText','communities'])$(id).oninput=()=>{reset();lock(false);};
const photos=new Map(),fingerprints=new Set(),photoMarkers=new Map();
const today=new Date(),ago=new Date(today);ago.setUTCDate(ago.getUTCDate()-30);
$('end').value=today.toISOString().slice(0,10);$('start').value=ago.toISOString().slice(0,10);
const validGeo=p=>p.geo&&Number.isFinite(p.geo.lat)&&Number.isFinite(p.geo.long);
const mappable=p=>validGeo(p)&&Math.abs(p.geo.lat)<=85.05112878;
const fmt=m=>m<1000?m+' м':(m/1000).toFixed(1)+' км';
const coords=g=>g.lat.toFixed(5)+', '+g.long.toFixed(5);
const osm=g=>'https://www.openstreetmap.org/?mlat='+g.lat+'&mlon='+g.long+'#map=16/'+g.lat+'/'+g.long;
function status(text){$('status').textContent=text;}
function lock(value){
 busy=value;$('geoSection').setAttribute('aria-busy',String(value));
 const blocked=value||tokenBusy;
 for(const id of ['cityFind','usePoint','more','retry','start','end','radius','cityName','lat','lon','searchText','useGeo'])$(id).disabled=blocked;
 for(const b of document.querySelectorAll('[data-mode]'))b.disabled=blocked;
 $('findPhotos').disabled=blocked||!ready();syncMode();
 for(const el of document.querySelectorAll('.city-choice'))el.disabled=blocked;
 tokenControls();
}
async function api(path,data){
 const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),125000);
 try{const response=await fetch('/api/'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':csrf},body:JSON.stringify(data),signal:controller.signal});const result=await response.json();if(result.capabilities){settingsState.capabilities=result.capabilities;renderAccess();}if(!response.ok)throw Error(result.error||'Ошибка запроса');return result;}
 catch(e){if(e.name==='AbortError')throw Error('Превышено время ожидания. Запрос сервера может ещё завершаться; повторите позже.');throw e;}
 finally{clearTimeout(timeout);}
}
function ensureMap(){
 $('mapPanel').hidden=false;
 if(!window.L){$('tileStatus').hidden=false;$('tileStatus').textContent='Библиотека карты недоступна. Используйте внешние ссылки.';return;}
 if(!map){
  map=L.map('map',{scrollWheelZoom:false}).setView([55,60],10);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,referrerPolicy:'strict-origin-when-cross-origin',attribution:'&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap contributors</a>'}).on('tileerror',()=>{$('tileStatus').hidden=false;}).addTo(map);
  L.control.scale({imperial:false}).addTo(map);markers=L.layerGroup().addTo(map);centerLayers=L.layerGroup().addTo(map);
 }
 requestAnimationFrame(()=>map.invalidateSize());
}
function centerMap(){
 if(!useGeo()||!city){centerLayers?.clearLayers();$('mapPanel').hidden=!visible().some(validGeo);return;}ensureMap();if(!map)return;centerLayers.clearLayers();
 $('projectionNote').hidden=Math.abs(city.lat)<=85.05112878;
 if(!$('projectionNote').hidden){map.setView([0,0],2);return;}
 const point=[city.lat,city.long],circle=hasRadius()?L.circle(point,{radius:Number($('radius').value),color:'#1976d2',weight:1.5,dashArray:'5 7',fillOpacity:.04}).addTo(centerLayers):null;
 L.circleMarker(point,{radius:6,color:'#fff',weight:3,fillColor:'#1976d2',fillOpacity:1}).bindTooltip('Центр поиска').addTo(centerLayers);
 if(circle)map.fitBounds(circle.getBounds(),{padding:[24,24],maxZoom:16});else map.setView(point,12);
}
function reset(){
 photos.clear();fingerprints.clear();query=null;next=null;retryOffset=null;apiTotal=null;
 if($('photoDialog').open)$('photoDialog').close();
 $('retry').hidden=true;$('more').hidden=true;$('captionFilter').value='';$('onlyGeo').checked=false;$('onlyInside').checked=false;
 $('resultTitle').textContent='Ваш следующий поиск';$('notice').textContent='Геометка — данные VK, не подтверждённое место съёмки. Фото без координат не размещаются на карте.';render();
}
function select(c){
 city=c;reset();$('cityOptions').replaceChildren();$('selected').hidden=false;$('cityLabel').textContent=c.label;$('coordinates').textContent=coords(c);
 $('lat').value=c.lat;$('lon').value=c.long;$('mapLink').href=osm(c);centerMap();lock(false);
 status(configured?'Место выбрано. Укажите даты и запустите поиск.':'Место выбрано. Добавьте токен поиска в разделе «Токены VK».');
}
$('pointForm').onsubmit=e=>{e.preventDefault();if(busy)return;const lat=Number($('lat').value),lon=Number($('lon').value);
 if(!$('lat').value.trim()||!$('lon').value.trim()||!Number.isFinite(lat)||!Number.isFinite(lon)||Math.abs(lat)>90||Math.abs(lon)>180){status('Введите корректные широту и долготу.');return;}
 select({id:'manual',name:'Выбранная точка',label:'Точка '+lat.toFixed(5)+', '+lon.toFixed(5),lat,long:lon});
};
$('cityName').oninput=()=>{city=null;$('selected').hidden=true;$('cityOptions').replaceChildren();reset();$('mapPanel').hidden=true;lock(false);};
$('cityForm').onsubmit=async e=>{
 e.preventDefault();if(busy)return;city=null;reset();$('selected').hidden=true;$('mapPanel').hidden=true;lock(true);status('Ищем город…');$('cityOptions').replaceChildren();
 try{const result=await api('cities',{name:$('cityName').value});if(!result.cities.length){status('Город не найден. Уточните название или добавьте страну.');return;}
 for(const c of result.cities){const b=document.createElement('button');b.type='button';b.className='city-choice';b.textContent=c.label;b.onclick=()=>select(c);$('cityOptions').append(b);}
 status('Выберите нужный город — названия могут совпадать.');}catch(e){status(e.message);}finally{lock(false);}
};
function visible(){
 const text=$('captionFilter').value.trim().toLocaleLowerCase('ru'),order=$('order').value;
 return [...photos.values()].filter(p=>(!text||p.text.toLocaleLowerCase('ru').includes(text))&&(!$('onlyGeo').checked||validGeo(p))&&(!$('onlyInside').checked||p.inside_radius===true)).sort((a,b)=>order==='near'?(a.distance_m??Infinity)-(b.distance_m??Infinity):order==='old'?a.date.localeCompare(b.date):b.date.localeCompare(a.date));
}
function makeLink(text,url){const a=document.createElement('a');a.textContent=text;a.href=url;a.target='_blank';a.rel='noopener noreferrer';return a;}
function imageBox(p,className='picture'){
 const box=document.createElement('div');box.className=className+(p.kind==='post'&&!p.image?' text-post':'');box.textContent=p.kind==='post'?'Текстовая запись':'Превью недоступно';
 if(p.image){const image=document.createElement('img');image.src=p.image;image.alt='Фотография VK '+p.id;image.loading='lazy';image.referrerPolicy='no-referrer';image.onerror=()=>{box.replaceChildren();box.textContent='Превью недоступно — откройте оригинал VK';};box.replaceChildren(image);}return box;
}
function drawDetail(p){
 $('detailTitle').textContent=itemLabel(p)+' '+p.id;$('detailImage').replaceChildren(imageBox(p,'large-picture'));$('detailCaption').textContent=p.text||'Без текста';
 $('detailGeo').textContent=validGeo(p)?'Геометка '+(p.kind==='post'?'записи':'фотографии')+' VK: '+coords(p.geo)+distanceText(p):'VK не вернул корректных координат. Место по вложениям не определяется.';
 $('detailLinks').replaceChildren(makeLink('Оригинал VK ↗',p.url));
 if(validGeo(p)){
  $('detailLinks').append(makeLink('OpenStreetMap ↗',osm(p.geo)),makeLink('Google Maps ↗','https://www.google.com/maps/search/?api=1&query='+encodeURIComponent(p.geo.lat+','+p.geo.long)));
  const copy=document.createElement('button');copy.textContent='Скопировать координаты';copy.onclick=async()=>{try{await navigator.clipboard.writeText(coords(p.geo));copy.textContent='Скопировано';}catch{copy.textContent='Скопируйте координаты из строки выше';}};$('detailLinks').append(copy);
 }
}
const gallery=createPhotoGallery({dialog:$('photoDialog'),surface:$('detailImage'),render:drawDetail});
function showDetail(p){gallery.open(p,visible());}
$('closeDetail').onclick=()=>$('photoDialog').close();
function mapPhoto(p){
 if(validGeo(p)&&!mappable(p)){showDetail(p);return;}
 if(!validGeo(p))return;ensureMap();if(!map)return;$('mapPanel').scrollIntoView({behavior:'smooth',block:'start'});map.invalidateSize();map.setView([p.geo.lat,p.geo.long],16);photoMarkers.get(p.id)?.openPopup();
}
function renderMap(rows){
 if(!map)return;markers.clearLayers();photoMarkers.clear();const withGeo=rows.filter(validGeo),points=withGeo.filter(mappable);$('mapCount').textContent=withGeo.length+' геометок · '+(rows.length-withGeo.length)+' без координат'+(withGeo.length>points.length?' · '+(withGeo.length-points.length)+' вне проекции карты':'');
 for(const p of points){
  const marker=L.circleMarker([p.geo.lat,p.geo.long],{radius:8,weight:2,color:'#fff',fillColor:p.inside_radius===false?'#ce7e20':'#2367c4',fillOpacity:.9,bubblingMouseEvents:false});
  const popup=document.createElement('div'),title=document.createElement('b'),description=document.createElement('p'),button=document.createElement('button');
  title.textContent=itemLabel(p)+' '+p.id;description.textContent=coords(p.geo)+distanceText(p);button.textContent='Подробнее';button.onclick=()=>showDetail(p);popup.append(title,description,button);marker.bindPopup(popup).addTo(markers);
  const el=marker.getElement();if(el){el.setAttribute('tabindex','0');el.setAttribute('role','button');el.setAttribute('aria-label','Геометка '+p.id);el.onkeydown=e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();marker.openPopup();}};}photoMarkers.set(p.id,marker);
 }
}
function render(){
 const rows=visible();$('grid').replaceChildren();$('resultTools').hidden=photos.size===0;
 $('counter').textContent=photos.size?'Показано '+rows.length+' / загружено '+photos.size+(apiTotal!==null?' · VK: '+apiTotal:''):'';
 $('empty').hidden=rows.length>0;$('emptyTitle').textContent=photos.size?'Нет совпадений с фильтрами':query?'Совпадений пока нет':'Настройте поиск';
 $('emptyText').textContent=photos.size?'Измените фильтр текста или условия геометок.':query&&next!==null?'На просмотренных страницах нет совпадений. Нажмите «Показать ещё».':query?'Измените условия. Пустая выдача не доказывает отсутствие публикаций.':mode==='communities'?'Укажите сообщества, период и при необходимости текст или место.':'Введите текст или выберите город, затем задайте период.';
 for(const p of rows){
  const article=document.createElement('article');article.className='card';const imageButton=document.createElement('button');imageButton.className='image-open';imageButton.setAttribute('aria-label',itemLabel(p)+' '+p.id);imageButton.append(imageBox(p));imageButton.onclick=()=>showDetail(p);
  const content=document.createElement('div');content.className='card-content';const time=document.createElement('time');time.textContent=(p.kind==='post'?'Опубликовано ':'Загружено ')+new Date(p.date).toLocaleDateString('ru-RU',{timeZone:'UTC'});time.dateTime=p.date;
  const source=document.createElement('small');source.className='result-source';source.textContent=p.source||itemLabel(p);content.append(source);
  const badge=document.createElement('div');badge.className='geo-badge'+(p.inside_radius===false?' outside':'');badge.textContent=validGeo(p)?'◎ '+coords(p.geo)+distanceText(p)+(p.inside_radius===false?' · за радиусом':''):'Без координат VK';
  const caption=document.createElement('p');caption.textContent=p.text||'Без подписи';const actions=document.createElement('div');actions.className='card-actions';actions.append(makeLink('Оригинал ↗',p.url));
  const onMap=document.createElement('button');onMap.textContent=validGeo(p)&&!mappable(p)?'Координаты':'На карте';onMap.disabled=!validGeo(p);onMap.title=validGeo(p)?'Показать указанную в VK геометку':'VK не вернул координаты';onMap.onclick=()=>mapPhoto(p);actions.append(onMap);
  content.append(time,badge,caption,actions);article.append(imageButton,content);$('grid').append(article);
 }
 if(rows.some(validGeo))ensureMap();else if(!useGeo()||!city)$('mapPanel').hidden=true;
 renderMap(rows);for(const id of ['exportCsv','exportGeo','exportHtml'])$(id).disabled=!rows.length||(id==='exportGeo'&&!rows.some(validGeo));
}
$('fitMap').onclick=()=>{const pts=visible().filter(mappable).map(p=>[p.geo.lat,p.geo.long]);if(!map)return;if(pts.length)map.fitBounds(L.latLngBounds(pts),{padding:[35,35],maxZoom:16});else centerMap();};
$('centerMap').onclick=centerMap;
async function load(cursor){
 if(busy||!query)return;lock(true);$('retry').hidden=true;$('more').hidden=true;status('Запрашиваем '+modes[mode].method+'…');
 try{
  const data=await api('search',{...query,cursor}),repeated=data.fingerprint&&fingerprints.has(data.fingerprint);if(data.fingerprint)fingerprints.add(data.fingerprint);
  for(const p of data.items){if(!photos.has(p.id))photos.set(p.id,p);}
  next=repeated?null:data.next;apiTotal=data.total;retryOffset=null;$('more').hidden=next===null;$('notice').textContent=data.notice;render();
  const message=repeated?'VK повторил страницу. Продолжение остановлено.':data.limited?'Достигнут лимит просмотра этой выборки.':photos.size?'Результаты загружены.':'В просмотренной части совпадений нет.';status([message,next!==null?'Доступно продолжение — «Показать ещё».':'',...(data.warnings||[])].filter(Boolean).join('\n'));
 }catch(e){retryOffset={cursor};$('retry').hidden=false;status(e.message);}finally{lock(false);}
}
$('filters').onsubmit=e=>{
 e.preventDefault();if(!ready()||busy||tokenBusy)return;if($('start').value>$('end').value){status('Дата начала должна быть не позже окончания.');return;}
 reset();query={mode,q:$('searchText').value.trim(),use_geo:useGeo(),start:$('start').value,end:$('end').value,settings_revision:settingsState.revision};
 if(mode==='communities')query.communities=$('communities').value.trim();
 if(hasRadius())query.radius=Number($('radius').value);
 if(useGeo()){query.city_id=city.id;if(city.id==='manual')Object.assign(query,{lat:city.lat,long:city.long});}
 $('resultTitle').textContent=modes[mode].title+(useGeo()?' · '+city.name:'');load(mode==='photos'?0:null);
};
for(const id of ['start','end','radius'])$(id).onchange=()=>{reset();if(id==='radius')centerMap();status('Условия поиска изменены. Запустите поиск заново.');};
for(const id of ['captionFilter','onlyGeo','onlyInside','order'])$(id).addEventListener(id==='captionFilter'?'input':'change',render);
$('more').onclick=()=>{if(next!==null)load(next);};$('retry').onclick=()=>{if(retryOffset!==null)load(retryOffset.cursor);};
function download(format){
 const rows=visible(),meta={...query,place:useGeo()?city?.label:null,visible:rows.length,loaded:photos.size,caption:$('captionFilter').value,only_geo:$('onlyGeo').checked,inside_radius:$('onlyInside').checked,exported_utc:new Date().toISOString()};
 const text=format==='csv'?PhotoExport.csv(rows):format==='geojson'?PhotoExport.geojson(rows,meta):PhotoExport.html(rows,meta);
 const blob=new Blob([text],{type:format==='html'?'text/html;charset=utf-8':format==='csv'?'text/csv;charset=utf-8':'application/geo+json'});
 const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='vk-'+mode+'-'+new Date().toISOString().slice(0,10)+'.'+format;a.click();setTimeout(()=>URL.revokeObjectURL(url),10000);
}
$('exportCsv').onclick=()=>download('csv');$('exportGeo').onclick=()=>download('geojson');$('exportHtml').onclick=()=>download('html');
function clearSecrets(){
 for(const [input,button] of [['searchToken','showSearchToken'],['communityToken','showCommunityToken']]){
  $(input).value='';$(input).type='password';$(button).textContent='Показать';$(button).setAttribute('aria-pressed','false');
 }
}
function showSection(section){
 if(section!=='settingsSection')clearSecrets();
 for(const [id,s] of [['geoTab','geoSection'],['videoTab','videoSection'],['tagTab','tagSection'],['settingsTab','settingsSection']]){$(s).hidden=s!==section;$(id).classList.toggle('active',s===section);}
 if(section==='geoSection')requestAnimationFrame(()=>map?.invalidateSize());
 document.dispatchEvent(new CustomEvent('sectionchange',{detail:section}));
}
function tokenMessage(text,error=false){$('settingsStatus').textContent=text;$('settingsStatus').classList.toggle('error',error);}
function tokenControls(){
 const blocked=busy||tokenBusy||!csrf;$('settingsSection').setAttribute('aria-busy',String(blocked));
 for(const id of ['searchToken','communityToken','communityGroupId','saveSearchToken','saveCommunityToken','showSearchToken','showCommunityToken','checkMode'])$(id).disabled=blocked;
 $('checkSearchToken').disabled=blocked||!configured;$('deleteSearchToken').disabled=blocked||!configured;
 $('deleteCommunityToken').disabled=blocked||!settingsState.community_configured;
}
function applySettings(data,clear=false){
 const changed=Number.isInteger(data.revision)&&data.revision!==settingsState.revision;
 csrf=data.csrf;configured=Boolean(data.configured);settingsState={revision:0,...data};
 $('setup').hidden=configured;
 const cloud=data.environment==='codespaces',saved=cloud?'Сохранён в вашем Codespace':'Сохранён на этом ПК';
 $('runtimeLocation').textContent=cloud?'Ваш GitHub Codespace':'На вашем компьютере';$('runtimeStorage').textContent=cloud?'Ключи хранятся в облачном окружении':'Ключи хранятся на этом ПК';$('runtimeBadge').textContent=cloud?'● Codespaces':'● Локальный режим';
 $('tokenStorageNote').textContent=cloud?'Ключи сохраняются в .env вашего Codespace без шифрования на уровне программы. Они не входят в Git. Порт 8787 должен оставаться Private. Удаление ключа здесь очищает сохранённое значение; отзыв выполняется в VK.':'Ключи сохраняются локально в .env без шифрования. Сохранённые значения обратно в страницу не выдаются. Удаление здесь очищает локальный ключ; для отзыва удалите его в VK.';
 $('searchTokenState').textContent=configured?saved:'Не добавлен';renderAccess();
 $('communityTokenState').textContent=data.community_configured?saved:'Не добавлен';
 $('communityGroupId').value=data.group_id||'';$('communityToken').required=!data.community_configured;
 $('saveSearchToken').textContent=configured?'Заменить токен':'Сохранить токен';
 if(clear||changed)reset();else render();lock(busy);
}
async function refreshSettings(){
 const r=await fetch('/api/status');if(!r.ok)throw Error('Сервер недоступен. Запустите Start.cmd и обновите страницу.');applySettings(await r.json());
}
async function openSettings(){
 showSection('settingsSection');tokenMessage('');
 try{await refreshSettings();}catch(e){tokenMessage(e.message,true);}
}
async function tokenAction(scope,action){
 if(busy||tokenBusy||!csrf)return;
 const payload={scope,action,revision:settingsState.revision};
 if(action==='check'){payload.mode=$('checkMode').value;if(payload.mode==='communities')payload.communities=$('communities').value.trim();}
 if(action==='save'){
  payload.token=$(scope==='search'?'searchToken':'communityToken').value;
  if(scope==='community')payload.group_id=$('communityGroupId').value.trim();
 }
 tokenBusy=true;lock(busy);tokenMessage(action==='check'?'Проверяем доступ к поиску VK…':'Сохраняем настройки…');
 try{
  const data=await api(action==='check'?'settings/check':'settings',payload);clearSecrets();applySettings(data,scope==='search'&&action!=='check');
  tokenMessage(action==='check'?'VK принял запрос '+modes[payload.mode].method+'. Результат проверки относится к выбранному режиму.':action==='delete'?'Локальный токен удалён.':scope==='search'?'Токен сохранён. Можно проверить доступ или перейти к поиску.':'Ключ сообщества и ID сохранены. Запустите или перезапустите StartBot.cmd.');
 }catch(e){tokenMessage(e.message,true);}
 finally{tokenBusy=false;lock(busy);}
}
for(const [input,button] of [['searchToken','showSearchToken'],['communityToken','showCommunityToken']])$(button).onclick=()=>{const show=$(input).type==='password';$(input).type=show?'text':'password';$(button).textContent=show?'Скрыть':'Показать';$(button).setAttribute('aria-pressed',String(show));};
$('searchTokenForm').onsubmit=e=>{e.preventDefault();tokenAction('search','save');};
$('communityTokenForm').onsubmit=e=>{e.preventDefault();tokenAction('community','save');};
$('deleteSearchToken').onclick=()=>tokenAction('search','delete');$('deleteCommunityToken').onclick=()=>tokenAction('community','delete');$('checkSearchToken').onclick=()=>tokenAction('search','check');
for(const id of ['settingsTab','setupTokens','tagTokens'])$(id).onclick=openSettings;
$('settingsDone').onclick=()=>showSection('geoSection');$('geoTab').onclick=()=>showSection('geoSection');$('tagTab').onclick=()=>showSection('tagSection');
$('videoTab').onclick=()=>showSection('videoSection');
lock(true);refreshSettings().then(()=>{lock(false);const query=new URLSearchParams(location.search),force=query.has('settings');if(query.has('video')&&!force){showSection('videoSection');}else if(force||!configured){showSection('settingsSection');$('communitySettings').open=force;tokenMessage(configured?'':'Добавьте токен для поиска VK. Раздел «Скачать видео», город и карта доступны без него.');}}).catch(e=>{status(e.message);tokenMessage(e.message,true);});
