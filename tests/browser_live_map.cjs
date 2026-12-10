// Optional network check: one manual center, real OSM tiles, no VK requests.
const {chromium}=require(process.env.PLAYWRIGHT_PACKAGE||'playwright');
const fs=require('node:fs'),assert=require('node:assert/strict');
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME_PATH||'C:/Program Files/Google/Chrome/Application/chrome.exe',headless:true});
 try{
  const page=await browser.newPage({viewport:{width:1440,height:1000}}),errors=[],tiles=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(r.url().startsWith('https://tile.openstreetmap.org/'))tiles.push({status:r.status(),referrer:r.request().headers().referer||''});});
  // If UI regresses into an automatic search, do not send a real search.
  await page.route('**/api/photos',r=>r.abort());
  await page.goto('http://127.0.0.1:8787');await page.locator('#geoTab').click();await page.locator('.manual > summary').click();
  await page.locator('#lat').fill('55.04552');await page.locator('#lon').fill('60.10756');await page.locator('#usePoint').click();
  await page.waitForFunction(()=>{
   const images=[...document.querySelectorAll('.leaflet-tile-container img')];
   return images.length>=4&&images.every(i=>i.complete&&i.naturalWidth>0&&i.classList.contains('leaflet-tile-loaded'));
  },null,{timeout:25000});
  await page.locator('#map').screenshot({path:'docs/geo-live-map.png',animations:'disabled'});
  assert.ok(tiles.some(t=>t.status===200));assert.ok(tiles.every(t=>t.referrer==='http://127.0.0.1:8787/'));assert.deepEqual(errors,[]);
  fs.writeFileSync('docs/browser-live-map-result.json',JSON.stringify({passed:true,liveVkSearch:false,liveMapTiles:true,tiles,pageErrors:errors,date:new Date().toISOString()},null,2));
  console.log('Live OSM map loaded with local origin Referer. No VK searches sent.');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
