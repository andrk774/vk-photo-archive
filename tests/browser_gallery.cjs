const {createRequire}=require('node:module'),path=require('node:path'),fs=require('node:fs'),http=require('node:http'),assert=require('node:assert/strict');
const {chromium}=createRequire(process.env.PLAYWRIGHT_PACKAGE||path.join(process.env.APPDATA,'npm/node_modules/playwright/package.json'))('playwright');
const root=path.resolve(__dirname,'../geo_ui'),picture='data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="500" height="300"><rect width="500" height="300" fill="blue"/></svg>');
const rows=Array.from({length:12},(_,i)=>({id:String(i),url:'https://vk.com/photo1_'+i,image:picture,text:'Fixture '+i,date:'2026-01-'+String(i+1).padStart(2,'0')+'T00:00:00Z'}));
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://localhost');res.setHeader('Content-Type','application/json');
 if(url.pathname==='/api/status')return res.end(JSON.stringify({configured:true,csrf:'fixture'}));
 if(url.pathname==='/api/search')return res.end(JSON.stringify({items:rows,total:12,next:null,fingerprint:'fixture'}));
 if(url.pathname==='/api/videos')return res.end(JSON.stringify({jobs:[]}));
 const file=path.join(root,url.pathname==='/'?'index.html':url.pathname);
 if(!file.startsWith(root+path.sep)||!fs.existsSync(file)){res.statusCode=404;return res.end('{}');}
 res.setHeader('Content-Type',file.endsWith('.js')?'text/javascript':file.endsWith('.css')?'text/css':'text/html');res.end(fs.readFileSync(file));
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));const base='http://127.0.0.1:'+server.address().port;
 const browser=await chromium.launch({channel:'chrome',headless:true});try{
 const page=await browser.newPage({viewport:{width:390,height:844}}),errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.addInitScript(()=>{const Native=window.Image;window.prefetches=[];window.Image=function(){const image=new Native();window.prefetches.push(image);return image;};});
 await page.route('**/*',r=>r.request().url().startsWith(base)||r.request().url().startsWith('data:')?r.continue():r.abort());
 await page.goto(base);await page.locator('#useGeo').uncheck();await page.locator('#searchText').fill('test');await page.locator('#findPhotos').click();await page.locator('.card').first().waitFor();
 await page.locator('#captionFilter').fill('Fixture 1');assert.equal(await page.locator('.card').count(),3);
 const button=page.locator('.image-open').nth(1);await button.scrollIntoViewIfNeeded();const y=await page.evaluate(()=>scrollY);await button.click();
 await page.getByText('2 / 3',{exact:true}).waitFor();await page.keyboard.press('ArrowRight');await page.getByText('3 / 3',{exact:true}).waitFor();assert.equal(await page.getByRole('button',{name:'Следующее фото'}).isDisabled(),true);
 assert.ok(await page.evaluate(()=>window.prefetches.filter(i=>i.hasAttribute('src')).length<=2));
 await page.keyboard.press('Escape');await page.waitForFunction(()=>!document.querySelector('#photoDialog').open&&history.state?.photoViewer===undefined);
 assert.equal(await page.locator('#captionFilter').inputValue(),'Fixture 1');assert.ok(Math.abs(await page.evaluate(()=>scrollY)-y)<3);assert.equal(await page.evaluate(()=>document.activeElement.className),'image-open');
 await button.click();await page.getByText('2 / 3',{exact:true}).waitFor();await page.goBack();await page.waitForFunction(()=>!document.querySelector('#photoDialog').open);
 await button.click();const box=await page.locator('#detailImage').boundingBox();await page.mouse.move(box.x+box.width*.8,box.y+30);await page.mouse.down();await page.mouse.move(box.x+20,box.y+30);await page.mouse.up();await page.getByText('3 / 3',{exact:true}).waitFor();
 await page.keyboard.press('Escape');assert.deepEqual(errors,[]);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),true);
 await page.waitForFunction(()=>history.state?.photoViewer===undefined);
 await page.evaluate(()=>{document.querySelector('.image-open').click();document.querySelector('#photoDialog').close();document.querySelector('.image-open').click();});
 await page.waitForTimeout(150);
 assert.equal(await page.locator('#photoDialog').evaluate(d=>d.open),true,'immediate reopen survives queued close');
 await page.keyboard.press('ArrowRight');await page.getByText('2 / 3',{exact:true}).waitFor({timeout:3000});
 await page.keyboard.press('Escape');await page.waitForFunction(()=>history.state?.photoViewer===undefined);
 const historySize=await page.evaluate(()=>history.length);
 await page.evaluate(()=>{document.querySelector('.image-open').click();const dialog=document.querySelector('#photoDialog');dialog.close();dialog.dispatchEvent(new Event('close'));document.querySelector('.image-open').click();});
 await page.getByText('1 / 3',{exact:true}).waitFor();await page.waitForTimeout(100);
 assert.equal(await page.locator('#photoDialog').evaluate(d=>d.open),true,'reopen waits for previous history traversal');
 assert.equal(await page.evaluate(()=>history.length),historySize,'reopen does not accumulate stale history entries');
 const cancelBox=await page.locator('#detailImage').boundingBox();await page.mouse.move(cancelBox.x+cancelBox.width*.8,cancelBox.y+30);await page.mouse.down();
 await page.locator('#detailImage').dispatchEvent('pointercancel');await page.mouse.move(cancelBox.x+20,cancelBox.y+30);await page.mouse.up();
 assert.equal(await page.locator('.gallery-navigation [role=status]').innerText(),'1 / 3','cancelled swipe is not navigation');
 await page.keyboard.press('Escape');await page.waitForFunction(()=>history.state?.photoViewer===undefined);
 assert.equal(await page.locator('#detailImage img').count(),0);assert.ok(await page.evaluate(()=>window.prefetches.every(i=>!i.hasAttribute('src'))));assert.deepEqual(errors,[]);
 console.log('PASS filtered gallery, keyboard/edge buttons, swipe, bounded preloading, Escape/Back, focus and scroll restoration');
 }finally{await browser.close();await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
