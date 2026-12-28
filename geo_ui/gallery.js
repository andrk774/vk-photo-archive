/* Independent gallery navigation; only already loaded, filtered results. */
window.createPhotoGallery = ({dialog,surface,render}) => {
  let items=[],index=0,origin,scroll=0,preloads=[],gesture,token;
  const bar=document.createElement('div');bar.className='gallery-navigation';
  const previous=document.createElement('button'),next=document.createElement('button'),counter=document.createElement('span');
  previous.textContent='←';next.textContent='→';previous.type=next.type='button';previous.setAttribute('aria-label','Предыдущее фото');next.setAttribute('aria-label','Следующее фото');counter.setAttribute('role','status');
  bar.append(previous,counter,next);surface.before(bar);
  function clearPreloads(){for(const image of preloads)image.removeAttribute('src');preloads=[];}
  function show(){
    render(items[index]);previous.disabled=index===0;next.disabled=index===items.length-1;counter.textContent=`${index+1} / ${items.length}`;
    clearPreloads();for(const item of [items[index-1],items[index+1]])if(item?.image){const image=new Image();image.referrerPolicy='no-referrer';image.src=item.image;preloads.push(image);}
    const image=surface.querySelector('img');if(image)image.loading='eager';
  }
  function move(delta){if(index+delta>=0&&index+delta<items.length){index+=delta;show();}}
  previous.onclick=()=>move(-1);next.onclick=()=>move(1);
  dialog.addEventListener('keydown',event=>{
    if(event.target.closest('input,textarea,select,[contenteditable=true]'))return;
    if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();move(event.key==='ArrowLeft'?-1:1);}
  });
  surface.addEventListener('pointerdown',event=>{if(!event.isPrimary){gesture=null;return;}if(event.button===0){gesture={id:event.pointerId,x:event.clientX,y:event.clientY};surface.setPointerCapture(event.pointerId);}});
  surface.addEventListener('pointercancel',()=>{gesture=null;});
  surface.addEventListener('lostpointercapture',()=>{gesture=null;});
  surface.addEventListener('pointerup',event=>{
    const start=gesture;gesture=null;if(!start||event.pointerId!==start.id)return;
    const dx=event.clientX-start.x,dy=event.clientY-start.y;
    if(Math.abs(dx)>60&&Math.abs(dx)>Math.abs(dy)*1.5)move(dx<0?1:-1);
    else if(dy>110&&Math.abs(dy)>Math.abs(dx)*1.5)dialog.close();
  });
  surface.addEventListener('dragstart',event=>event.preventDefault());
  dialog.addEventListener('close',()=>{
    clearPreloads();gesture=null;items=[];
    if(origin?.isConnected)origin.focus({preventScroll:true});window.scrollTo(0,scroll);
    if(token&&history.state?.photoViewer===token)history.back();token=null;
  });
  window.addEventListener('popstate',()=>{if(dialog.open&&history.state?.photoViewer!==token)dialog.close();});
  return {open(item,list){
    if(!dialog.open){origin=document.activeElement;scroll=scrollY;token='photo-'+Date.now()+'-'+Math.random();history.pushState({...history.state,photoViewer:token},'');}
    items=list.slice();index=items.findIndex(p=>p.id===item.id);if(index<0){items=[item];index=0;}show();if(!dialog.open)dialog.showModal();
  }};
};
