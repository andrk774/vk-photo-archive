// Real local settings API and persistence; only synthetic credentials and VK replies.
const {chromium}=require(process.env.PLAYWRIGHT_PACKAGE||'playwright');
const assert=require('node:assert/strict'),fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {spawn,spawnSync}=require('node:child_process'),{once}=require('node:events');
const search='fixture_search_token_alpha_12345',replacement='fixture_search_token_beta_12345',community='fixture_community_token_12345',invalid='invalid_search_token_123456789';
const directory=fs.mkdtempSync(path.join(os.tmpdir(),'vk-settings-qa-')),envPath=path.join(directory,'.env');
let child,browser;
async function start(){
 child=spawn(process.env.PYTHON_PATH||'.venv/Scripts/python.exe',['-u','tests/settings_fixture_server.py','--env',envPath],{windowsHide:true,stdio:['ignore','pipe','pipe']});
 return await new Promise((resolve,reject)=>{
  const timer=setTimeout(()=>reject(Error('QA server did not start')),10000);let text='';
  child.on('error',e=>{clearTimeout(timer);reject(e)});
  child.once('exit',code=>{clearTimeout(timer);reject(Error('QA server stopped: '+code))});
  child.stdout.on('data',data=>{text+=data;const found=text.match(/http:\/\/127\.0\.0\.1:\d+/);if(found){clearTimeout(timer);resolve(found[0])}});
 });
}
async function stop(){if(child&&child.exitCode===null){const done=once(child,'exit');child.kill();await done;}child=null;}
(async()=>{
 try{
  fs.writeFileSync(envPath,'# Synthetic browser QA\nPOLL_SECONDS=600\n');
  let url=await start();
  const existing=spawnSync(process.env.PYTHON_PATH||'.venv/Scripts/python.exe',['geo_web.py','--port',new URL(url).port,'--no-browser','--settings'],{encoding:'utf8',windowsHide:true,timeout:5000});
  assert.equal(existing.status,0,existing.stderr);assert.ok(existing.stdout.includes('Already running:'));
  browser=await chromium.launch({executablePath:process.env.CHROME_PATH||'C:/Program Files/Google/Chrome/Application/chrome.exe',headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/tile.openstreetmap.org/**',r=>r.abort());
  await page.goto(url);await page.locator('#settingsSection').waitFor();
  assert.equal(await page.locator('#searchToken').getAttribute('type'),'password');
  async function saveSearch(value){
   await page.locator('#searchToken').fill(value);const response=page.waitForResponse(r=>r.url()===url+'/api/settings'&&r.request().method()==='POST');
   await page.locator('#saveSearchToken').click();const data=await (await response).json();assert.equal(data.configured,true);assert.ok(!JSON.stringify(data).includes(value));
   await page.waitForFunction(()=>document.querySelector('#searchToken').value==='');
  }
  await page.locator('#searchToken').fill(search);await page.locator('#showSearchToken').click();assert.equal(await page.locator('#searchToken').getAttribute('type'),'text');
  await saveSearch(search);assert.equal(await page.locator('#searchToken').getAttribute('type'),'password');
  await page.locator('#checkSearchToken').click();await page.waitForFunction(()=>document.querySelector('#searchTokenState').textContent==='Доступ проверен');
  await page.locator('#settingsDone').click();await page.locator('.manual > summary').click();await page.locator('#lat').fill('0');await page.locator('#lon').fill('0');await page.locator('#usePoint').click();
  const photos=page.waitForResponse(r=>r.url()===url+'/api/photos');await page.locator('#findPhotos').click();assert.equal((await photos).status(),200);
  await page.locator('#settingsTab').click();await saveSearch(invalid);await page.locator('#checkSearchToken').click();await page.waitForFunction(()=>document.querySelector('#settingsStatus').classList.contains('error'));
  assert.ok((await page.locator('#settingsStatus').innerText()).includes('5'));assert.ok(!(await page.locator('body').innerText()).includes(invalid));
  await saveSearch(replacement);await page.locator('#checkSearchToken').click();await page.waitForFunction(()=>document.querySelector('#searchTokenState').textContent==='Доступ проверен');
  await page.locator('#communitySettings > summary').click();await page.locator('#communityGroupId').fill('42');await page.locator('#communityToken').fill(community);
  await page.locator('#saveCommunityToken').click();await page.waitForFunction(()=>document.querySelector('#communityTokenState').textContent.includes('Сохранён'));
  await page.locator('#communityGroupId').fill('99');await page.locator('#saveCommunityToken').click();await page.waitForFunction(()=>!document.querySelector('#saveCommunityToken').disabled);
  assert.equal((await page.request.get(url+'/api/status')).status(),200);
  const state=await (await page.request.get(url+'/api/status')).json();assert.equal(state.group_id,'99');assert.equal(state.community_configured,true);
  const disk=fs.readFileSync(envPath,'utf8');assert.ok(disk.includes(replacement));assert.ok(disk.includes(community));assert.ok(disk.includes('POLL_SECONDS=600'));assert.ok(!disk.includes(search));
  assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0);
  await page.evaluate(()=>{document.querySelector('header span').textContent='ТЕСТОВЫЕ КЛЮЧИ · VK НЕ ВЫЗЫВАЛСЯ';});await page.screenshot({path:'docs/token-settings-fixture-desktop.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);await page.screenshot({path:'docs/token-settings-fixture-mobile.png',fullPage:true});
  await stop();url=await start();await page.goto(url+'/?settings=1');await page.locator('#settingsSection').waitFor();
  assert.equal(await page.locator('#searchToken').inputValue(),'');assert.equal(await page.locator('#communityToken').inputValue(),'');assert.equal(await page.locator('#communityGroupId').inputValue(),'99');
  await page.locator('#deleteCommunityToken').click();await page.waitForFunction(()=>document.querySelector('#communityTokenState').textContent==='Не добавлен');
  assert.equal((await (await page.request.get(url+'/api/status')).json()).configured,true);
  await page.locator('#deleteSearchToken').click();await page.waitForFunction(()=>document.querySelector('#searchTokenState').textContent==='Не добавлен');
  await stop();url=await start();await page.goto(url);await page.locator('#settingsSection').waitFor();
  const deleted=await (await page.request.get(url+'/api/status')).json();assert.equal(deleted.configured,false);assert.equal(deleted.community_configured,false);
  assert.ok(!fs.readFileSync(envPath,'utf8').includes(replacement));assert.ok(!fs.readFileSync(envPath,'utf8').includes(community));assert.deepEqual(errors,[]);
  const regression=spawnSync(process.execPath,['tests/browser_map.cjs'],{env:{...process.env,BASE_URL:url},windowsHide:true,stdio:'inherit',timeout:60000});assert.equal(regression.status,0);
  fs.writeFileSync('docs/browser-settings-result.json',JSON.stringify({passed:true,date:new Date().toISOString(),liveVk:false,isolatedTemporaryEnv:true,browser:await browser.version(),checks:['first-run settings','password reveal new input only','save and replace without restart','check success and sanitized failure','live local search using new client','community token and group ID edit','no secrets in responses or browser storage','persistence across server restart','scoped deletion','deletion persists after restart','mobile overflow'],pageErrors:errors},null,2));
  console.log('Settings browser checks passed. Real project .env untouched.');
 }finally{if(browser)await browser.close();await stop();if(fs.existsSync(envPath))fs.unlinkSync(envPath);fs.rmdirSync(directory);}
})().catch(e=>{console.error(e);process.exitCode=1;});
