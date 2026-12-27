const {chromium}=require(process.env.PLAYWRIGHT_PACKAGE||'playwright');
const assert=require('node:assert/strict'),fs=require('node:fs');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||'C:/Program Files/Google/Chrome/Application/chrome.exe',headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[];page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/tile.openstreetmap.org/**',r=>r.fulfill({contentType:'image/svg+xml',body:'<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256"><rect width="256" height="256" fill="#e5ede6"/><path d="M0 128H256M128 0V256" stroke="#fff" stroke-width="12"/><text x="20" y="30" fill="#789" font-size="12">Test map / fixture</text></svg>'}));
  await page.route('**/api/status',r=>r.fulfill({json:{configured:true,csrf:'fixture'}}));
  await page.route('**/api/cities',r=>r.fulfill({json:{cities:[{id:'1',name:'Миасс',label:'Миасс — тестовые данные',lat:55.04552,long:60.10756}]}}));
  let fail=true,calls=0;const items=[
   {kind:'photo',id:'1_1',url:'https://vk.com/photo1_1',image:'',text:'Тестовая фотография у центра',date:'2026-01-03T00:00:00Z',geo:{lat:55.046,long:60.108},distance_m:60,inside_radius:true},
   {kind:'photo',id:'1_2',url:'https://vk.com/photo1_2',image:'',text:'Тестовая фотография за радиусом',date:'2026-01-02T00:00:00Z',geo:{lat:55.2,long:60.3},distance_m:21000,inside_radius:false},
   {kind:'photo',id:'1_3',url:'https://vk.com/photo1_3',image:'',text:'<script>window.injected=true</script>',date:'2026-01-01T00:00:00Z',geo:null,distance_m:null,inside_radius:null}
  ];
  await page.route('**/api/search',r=>{calls++;if(fail){fail=false;return r.fulfill({status:502,json:{error:'Тестовый сбой сети'}});}const q=r.request().postDataJSON();assert.equal(q.start,'2026-01-01');assert.equal(q.end,'2026-01-31');return r.fulfill({json:{items,total:50,next:3,fingerprint:'same-raw-page',warnings:[],notice:'ТЕСТОВАЯ ВЫДАЧА: фотографии и карта — фикстуры для проверки.',limited:false}});});
  await page.goto(process.env.BASE_URL||'http://127.0.0.1:8787');await page.locator('#cityName').fill('Миасс');await page.locator('#cityFind').click();await page.locator('.city-choice').click();await page.locator('#start').fill('2026-01-01');await page.locator('#end').fill('2026-01-31');await page.locator('#findPhotos').click();await page.locator('#retry').waitFor({state:'visible'});await page.locator('#retry').click();await page.waitForFunction(()=>document.querySelectorAll('.card').length===3);
  assert.equal(await page.locator('#map [aria-label^="Геометка "]').count(),2);assert.equal(await page.locator('.card-actions button:disabled').count(),1);assert.equal(await page.evaluate(()=>window.injected),undefined);
  await page.locator('.card-actions button').first().click();await page.locator('.leaflet-popup-content').waitFor();assert.ok((await page.locator('.leaflet-popup-content').innerText()).includes('55.04600'));
  await page.getByRole('button',{name:'Подробнее',exact:true}).click();await page.locator('#photoDialog').waitFor();assert.ok((await page.getByRole('link',{name:'Google Maps ↗',exact:true}).getAttribute('href')).includes('55.046'));await page.keyboard.press('Escape');
  await page.locator('#onlyInside').check();assert.equal(await page.locator('.card').count(),1);assert.equal(await page.locator('#map [aria-label^="Геометка "]').count(),1);await page.locator('#onlyInside').uncheck();
  await page.locator('#onlyGeo').check();assert.equal(await page.locator('.card').count(),2);await page.locator('#onlyGeo').uncheck();
  await page.locator('#captionFilter').fill('центра');assert.equal(await page.locator('.card').count(),1);await page.locator('#captionFilter').fill('');
  await page.locator('#order').selectOption('old');assert.ok((await page.locator('.card p').first().innerText()).includes('<script>'));await page.locator('#order').selectOption('new');
  fs.mkdirSync('docs/qa',{recursive:true});
  for(const [id,ext] of [['exportGeo','geojson'],['exportHtml','html'],['exportCsv','csv']]){const event=page.waitForEvent('download');await page.locator('#'+id).click();const file=await event;await file.saveAs('docs/qa/fixture.'+ext);}
  const geo=JSON.parse(fs.readFileSync('docs/qa/fixture.geojson','utf8'));assert.equal(geo.features.length,2);assert.deepEqual(geo.features[0].geometry.coordinates,[60.108,55.046]);
  assert.ok(fs.readFileSync('docs/qa/fixture.html','utf8').includes('&lt;script&gt;'));
  await page.locator('#more').click();await page.waitForFunction(()=>document.querySelector('#status').textContent.includes('повторил'));assert.equal(await page.locator('.card').count(),3);
  await page.locator('#centerMap').click();await page.evaluate(()=>{document.querySelector('header span').textContent='ТЕСТОВЫЕ ДАННЫЕ · НЕ РЕАЛЬНАЯ ВЫДАЧА VK';});await page.screenshot({path:'docs/geo-map-fixture-desktop.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});await page.screenshot({path:'docs/geo-map-fixture-mobile.png',fullPage:true});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await page.locator('#start').fill('2026-01-04');assert.equal(await page.locator('.card').count(),0);assert.equal(await page.locator('#map [aria-label^="Геометка "]').count(),0);
  await page.locator('.manual > summary').click();await page.locator('#lat').fill('0');await page.locator('#lon').fill('0');await page.locator('#usePoint').click();assert.ok((await page.locator('#coordinates').innerText()).includes('0.00000'));
  await page.locator('#lat').fill('90');await page.locator('#usePoint').click();await page.locator('#projectionNote').waitFor();assert.ok((await page.locator('#coordinates').innerText()).includes('90.00000'));
  await page.unroute('**/api/search');await page.route('**/api/search',r=>r.fulfill({json:{items:[{...items[0],geo:{lat:90,long:0},distance_m:0}],total:1,next:null,fingerprint:'polar',warnings:[],notice:'Тестовая полярная точка',limited:false}}));
  await page.locator('#findPhotos').click();await page.waitForFunction(()=>document.querySelectorAll('.card').length===1);assert.equal(await page.locator('#map [aria-label^="Геометка "]').count(),0);
  await page.getByRole('button',{name:'Координаты',exact:true}).click();assert.ok((await page.locator('#detailGeo').innerText()).includes('90.00000'));await page.keyboard.press('Escape');
  await page.locator('#tagTab').click();await page.locator('#tagSection').waitFor();await page.locator('#geoTab').click();await page.locator('#map').waitFor();assert.deepEqual(errors,[]);
  fs.writeFileSync('docs/browser-map-result.json',JSON.stringify({passed:true,browser:await browser.version(),date:new Date().toISOString(),liveVkSearch:false,fixtures:'All photos, city lookup and map tiles mocked; screenshot labeled.',checks:['network retry','2 GPS markers for 3 photos','missing coordinates','photo-specific popup and links','dialog Escape','distance filter','GPS filter','caption filter','sort','CSV/GeoJSON/HTML downloads','pagination duplicates','reset on query change','manual zero coordinates','polar center and photograph without false map marker','mobile overflow','tabs'],photoRequests:calls+1,pageErrors:errors},null,2));
  console.log('Map browser checks passed.');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
