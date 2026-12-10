/* Local video jobs use the app CSRF token, never a VK access token. */
(() => {
 'use strict';
 const el=id=>document.getElementById(id), cards=new Map();
 const names={queued:'В очереди',fetching:'Получаем информацию',downloading:'Скачиваем',processing:'Обрабатываем видео',cancelling:'Отменяем',cancelled:'Отменено',done:'Готово',error:'Ошибка',interrupted:'Прервано'};
 const active=new Set(['queued','fetching','downloading','processing','cancelling']);
 let timer, loading=false, working=false;
 const bytes=n=>Number.isFinite(n)?(n>=1073741824?(n/1073741824).toFixed(2)+' ГБ':n>=1048576?(n/1048576).toFixed(1)+' МБ':n>=1024?(n/1024).toFixed(0)+' КБ':n+' Б'):'—';
 function message(text,error=false){el('videoStatus').textContent=text;el('videoStatus').classList.toggle('error',error);}
 function node(tag,cls,text){const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
 function create(job){
  const card=node('article','video-job'), heading=node('div','video-job-heading'), title=node('h3'), state=node('span','video-state');
  heading.append(title,state);const link=node('a','video-source','Открыть источник');link.target='_blank';link.rel='noopener noreferrer';
  const meter=node('progress');meter.max=100;meter.setAttribute('aria-label','Загрузка текущего потока');
  const detail=node('p','video-detail'), note=node('p','video-note'), actions=node('div','video-actions');
  const save=node('a','primary video-save','Сохранить файл'), cancel=node('button','','Отменить'), retry=node('button','','Повторить');
  cancel.type=retry.type='button';cancel.onclick=()=>action(job.id,'cancel');retry.onclick=()=>action(job.id,'retry');
  actions.append(save,cancel,retry);card.append(heading,link,meter,detail,note,actions);card.dataset.id=job.id;
  return {card,title,state,link,meter,detail,note,save,cancel,retry};
 }
 function render(data){
  const seen=new Set();
  for(const job of data.jobs){
   seen.add(job.id);let c=cards.get(job.id);if(!c){c=create(job);cards.set(job.id,c);}
   c.title.textContent=job.title||'Видео по ссылке';c.state.textContent=names[job.state]||job.state;c.card.dataset.state=job.state;
   try{const url=new URL(job.url);c.link.href=['https:','http:'].includes(url.protocol)?url.href:'#';c.link.textContent=url.hostname+' · Открыть источник';}catch{c.link.removeAttribute('href');}
   c.meter.hidden=!['downloading','processing'].includes(job.state);
   if(job.state==='downloading'&&job.total>0)c.meter.value=Math.min(100,100*(job.downloaded||0)/job.total);else c.meter.removeAttribute('value');
   const quality=job.quality==='best'?'Лучшее доступное':`До ${job.quality}p`;
   c.detail.textContent=job.state==='done'?`${quality} · ${bytes(job.size)} · ${job.filename}`:quality;
   if(job.state==='downloading')c.detail.textContent+=` · Текущий поток: ${bytes(job.downloaded)} / ${bytes(job.total)}${job.speed?' · '+bytes(job.speed)+'/с':''}${job.eta?' · ≈ '+Math.ceil(job.eta)+' с':''}`;
   c.note.textContent=job.message||'';c.note.hidden=!job.message;
   c.save.hidden=job.state!=='done';c.save.download=job.filename||'video';
   if(job.state==='done')c.save.href='/api/videos/'+job.id+'/file';else c.save.removeAttribute('href');
   c.cancel.hidden=!active.has(job.state);c.cancel.disabled=working||job.state==='cancelling';
   c.retry.hidden=!['error','cancelled','interrupted'].includes(job.state);c.retry.disabled=working;
  }
  for(const [id,c] of cards)if(!seen.has(id)){c.card.remove();cards.delete(id);}
  data.jobs.forEach((job,index)=>{const c=cards.get(job.id).card;if(el('videoJobs').children[index]!==c)el('videoJobs').insertBefore(c,el('videoJobs').children[index]||null);});
  el('videoEmpty').hidden=data.jobs.length>0;
  const count=data.jobs.filter(j=>active.has(j.state)).length;
  el('videoCount').textContent=count?`В работе и очереди: ${count}`:`Загрузок в истории: ${data.jobs.length}`;
  el('videoMissing').hidden=data.available;el('videoSubmit').disabled=working||!data.available;
  const cloud=settingsState.environment==='codespaces';
  el('videoStorage').textContent=cloud?'Файлы хранятся в data/videos вашего Codespace. Нажмите «Сохранить файл», чтобы скачать на устройство до удаления Codespace.':'Файлы хранятся в папке проекта data/videos. Кнопка «Сохранить файл» создаёт копию в загрузках браузера.';
 }
 async function refresh(){
  clearTimeout(timer);if(loading||el('videoSection').hidden)return;loading=true;
  try{const response=await fetch('/api/videos',{signal:AbortSignal.timeout(10000)});const data=await response.json();if(!response.ok)throw Error(data.error||'Не удалось прочитать очередь.');render(data);}
  catch(error){message(error.name==='TimeoutError'?'Сервер не отвечает. Проверьте окно программы.':error.message,true);}
  finally{loading=false;if(!el('videoSection').hidden)timer=setTimeout(refresh,1200);}
 }
 async function action(id,verb){
  if(working)return;working=true;
  try{await api(`videos/${id}/${verb}`,{});message(verb==='retry'?'Новая попытка добавлена в очередь.':'Отмена запрошена.');}
  catch(error){message(error.message,true);}
  finally{working=false;await refresh();}
 }
 el('videoForm').onsubmit=async event=>{
  event.preventDefault();if(working)return;working=true;el('videoSubmit').disabled=true;
  try{if(!csrf)await refreshSettings();await api('videos',{url:el('videoUrl').value.trim(),quality:el('videoQuality').value});message('Видео добавлено в очередь. Можно вставить следующую ссылку.');}
  catch(error){message(error.message,true);}
  finally{working=false;el('videoSubmit').disabled=false;await refresh();}
 };
 el('videoRefresh').onclick=refresh;
 document.addEventListener('sectionchange',event=>{clearTimeout(timer);if(event.detail==='videoSection')refresh();});
 if(!el('videoSection').hidden)refresh();
})();
