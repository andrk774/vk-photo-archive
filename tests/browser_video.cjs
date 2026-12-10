// Real UI + HTTP queue + isolated synthetic download process; no external requests.
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {spawn,spawnSync}=require('node:child_process');
const root=path.resolve(__dirname,'..');
const {chromium}=require(process.env.PLAYWRIGHT_PACKAGE||require.resolve('playwright',{paths:[root,path.join(root,'.qa')]}));
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'vk-video-'));
const python=process.env.PYTHON_PATH||path.join(root,process.platform==='win32'?'.venv/Scripts/python.exe':'.venv/bin/python');
const server=spawn(python,['tests/video_fixture_server.py',tmp],{cwd:root,windowsHide:true,stdio:['ignore','pipe','pipe']});
let browser,base;
(async()=>{
 base=await new Promise((resolve,reject)=>{let out='';const timer=setTimeout(()=>reject(Error('Fixture startup timed out')),15000);server.stdout.on('data',b=>{out+=b;if(out.includes('\n')){clearTimeout(timer);resolve(out.trim());}});server.on('error',reject);server.stderr.on('data',b=>process.stderr.write(b));});
 browser=await chromium.launch({headless:true,...(process.env.CHROME_PATH?{executablePath:process.env.CHROME_PATH}:{})});
 const page=await browser.newPage({viewport:{width:1440,height:1050}}),errors=[];
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',r=>r.request().url().startsWith(base)?r.continue():r.abort());
 await page.goto(base+'/?video=1');await page.locator('#videoSection').waitFor({state:'visible'});
 await page.locator('#videoUrl').fill('http://127.0.0.1/private');await page.locator('#videoSubmit').click();
 await page.waitForFunction(()=>document.getElementById('videoStatus').classList.contains('error'));
 assert.match(await page.locator('#videoStatus').innerText(),/Поддерживаются/);
 await page.locator('#videoQuality').selectOption('720');
 await page.locator('#videoUrl').fill('https://vkvideo.ru/video-1_2');await page.locator('#videoSubmit').click();
 await page.locator('.video-job[data-state=done]').waitFor();
 assert.equal(await page.locator('.video-job').count(),1);
 assert.match(await page.locator('.video-detail').innerText(),/720p/);
 assert.equal(await page.evaluate(()=>window.BAD),undefined);
 assert.match(await page.locator('.video-job h3').innerText(),/<script>/);
 const downloaded=page.waitForEvent('download');await page.locator('.video-save').click();
 const file=await downloaded;assert.equal(file.suggestedFilename(),'Тестовый ролик.mp4');
 assert.equal(fs.readFileSync(await file.path(),'utf8'),'local video test fixture');
 await page.reload();await page.locator('.video-job[data-state=done]').waitFor();
 await page.locator('#videoUrl').fill('https://vkvideo.ru/video-1_2?error=1');await page.locator('#videoSubmit').click();
 await page.locator('.video-job[data-state=error]').waitFor();
 assert.match(await page.locator('.video-job[data-state=error] .video-note').innerText(),/недоступно/);
 await page.locator('.video-job[data-state=error]').getByRole('button',{name:'Повторить',exact:true}).click();
 await page.waitForFunction(()=>document.querySelectorAll('.video-job[data-state=error]').length===2);
 await page.locator('#videoUrl').fill('https://vkvideo.ru/video-1_2?slow=1');await page.locator('#videoSubmit').click();
 await page.locator('.video-job[data-state=downloading]').waitFor();
 await page.locator('.video-job[data-state=downloading]').getByRole('button',{name:'Отменить',exact:true}).click();
 await page.locator('.video-job[data-state=cancelled]').waitFor();
 await page.locator('#settingsTab').click();assert.equal(await page.locator('#videoSection').isVisible(),false);
 await page.locator('#geoTab').click();assert.equal(await page.locator('#geoSection').isVisible(),true);
 await page.locator('#videoTab').click();assert.equal(await page.locator('#settingsSection').isVisible(),false);
 const artifacts=path.join(root,'.qa');fs.mkdirSync(artifacts,{recursive:true});
 await page.locator('#videoUrl').fill('');await page.evaluate(()=>scrollTo(0,0));
 await page.screenshot({path:path.join(artifacts,'video-desktop.png'),fullPage:true});
 await page.setViewportSize({width:390,height:844});
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
 await page.screenshot({path:path.join(artifacts,'video-mobile.png'),fullPage:true});
 assert.deepEqual(errors,[]);
 console.log('Video browser checks passed: no VK key, URL validation, quality, queue, download bytes, persistent history, error/retry, cancellation, safe titles, tabs, mobile.');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(async()=>{
 await browser?.close();
 if(base&&server.exitCode===null){
  try{const status=await(await fetch(base+'/api/status')).json();const data=await(await fetch(base+'/api/videos')).json();for(const job of data.jobs)if(['queued','fetching','downloading','processing'].includes(job.state))await fetch(base+'/api/videos/'+job.id+'/cancel',{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':status.csrf},body:'{}'});}catch{}
 }
 if(server.exitCode===null){const stopped=new Promise(resolve=>server.once('exit',resolve));if(process.platform==='win32')spawnSync('taskkill',['/PID',String(server.pid),'/T','/F'],{windowsHide:true,stdio:'ignore'});else server.kill();await stopped;}
 const resolved=path.resolve(tmp);if(path.dirname(resolved)!==path.resolve(os.tmpdir())||!path.basename(resolved).startsWith('vk-video-'))throw Error('Unexpected temporary directory');
 fs.rmSync(resolved,{recursive:true,force:true});
});
