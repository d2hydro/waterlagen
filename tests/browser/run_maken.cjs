const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {SourceTextModule}=require('node:vm');
const {JSDOM,VirtualConsole}=require('jsdom');
const acorn=require('acorn');
const directory=path.resolve(__dirname,'../../tools/runscript_maken/web');
if(process.argv.includes('--waterverdeling')){
 runWaterverdeling().catch(error=>{console.error(error);process.exitCode=1;});
 return;
}
const script=fs.readFileSync(path.join(directory,'app.js'),'utf8');
acorn.parse(script,{ecmaVersion:'latest',sourceType:'module'});
const bootstrap=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const appearance=JSON.parse(fs.readFileSync(path.join(directory,'appearance.json'),'utf8'));
const dom=new JSDOM(fs.readFileSync(path.join(directory,'index.html'),'utf8'),{url:'http://127.0.0.1:12345/session/',runScripts:'outside-only',virtualConsole:new VirtualConsole()});
const window=dom.window;
const css=window.document.createElement('style');
css.textContent=fs.readFileSync(path.join(directory,'style.css'),'utf8');
window.document.head.append(css);
window.assert=assert;window.requests=[];
window.ResizeObserver=class{observe(){}};
if(!window.HTMLDialogElement.prototype.showModal){
 window.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
 window.HTMLDialogElement.prototype.close=function(){this.open=false;};
}
function matrix(a=1,d=1,e=0,f=0){return{a,b:0,c:0,d,e,f,inverse(){return matrix(1/a,1/d,-e/a,-f/d);}};}
window.SVGElement.prototype.getScreenCTM=function(){
 const match=(this.getAttribute('transform')||'').match(/translate\(([^ ]+) ([^)]+)\) scale\(([^)]+)\)/);
 return match?matrix(+match[3],+match[3],+match[1],+match[2]):matrix();
};
window.SVGElement.prototype.createSVGPoint=function(){return{x:0,y:0,matrixTransform(m){return{x:this.x*m.a+m.e,y:this.y*m.d+m.f};}};};
window.SVGElement.prototype.hasPointerCapture=()=>false;
window.SVGElement.prototype.setPointerCapture=()=>{};
const feature={type:'Feature',properties:{},geometry:{type:'Polygon',coordinates:[[[4.7,52.6],[4.7,52.61],[4.71,52.61],[4.71,52.6],[4.7,52.6]]]}};
window.fetch=async(url,init)=>{
 if(new URL(url,window.location.href).pathname.endsWith('/upstream.html')){
  return {ok:true,text:async()=>fs.readFileSync(path.join(directory,'upstream.html'),'utf8')};
 }
 const action=String(url).replace('api/','');
 const values=init?JSON.parse(init.body):{};
 window.requests.push({action,values});
 let result={};
 if(action==='bootstrap'){await new Promise(resolve=>{window.finishBootstrap=resolve;});result=bootstrap;}
 else if(action==='startup_status'){result={message:'Waterschapsgrenzen downloaden…'};}
 else if(action==='appearance.json'){result=appearance;}
 else if(action==='preview'){result={commands:['pixi run --locked dem --waterbeheercode 12']};}
 else if(action==='ahn_coverage'){
  if(window.deferCoverage){
   window.deferCoverage=false;
   return new Promise(resolve=>window.finishCoverage=()=>resolve({ok:true,json:async()=>({state:'partial',checked:Date.now()/1000,available:3,total:4,missing:['M_OLD'],result_id:'old'})}));
  }
  result=window.ahnResult||{state:'complete',checked:Date.now()/1000,available:4,total:4,missing:[],result_id:'new'};
 }
 else if(action==='dem_landuse'){
  if(window.deferLanduse){
   window.deferLanduse=false;
   return new Promise(resolve=>window.finishLanduse=()=>resolve({ok:true,json:async()=>({state:'reuse',message:'Verouderde selectie',path:''})}));
  }
  result=window.landuseResult||{state:'reuse',message:'Automatisch: landgebruikrun afgerond',path:'D:\\data\\afgerond'};
 }
 else if(action==='polygon_file'){result={path:window.pickPath||'D:\\gebieden.gpkg',layers:['west','oost']};}
 else if(action==='polygon_layer'){
  if(window.rejectLayer){
   window.rejectLayer=false;
   return {ok:false,json:async()=>({error:'De gebiedslaag moet uitsluitend geldige polygonen bevatten.'})};
  }
  if(window.deferLayer){
   window.deferLayer=false;
   return new Promise(resolve=>window.finishLayer=()=>resolve({ok:true,json:async()=>({feature,layers:['west','oost']})}));
  }
  result={feature,layers:['west','oost']};
 }
 else if(action==='draw_save'){result={path:'D:\\eigen-gebied.gpkg',layer:'gebied',feature};}
 else if(action==='bounds'){result={feature};}
 else if(action==='ahn_result'){return {ok:false,json:async()=>({error:'Er is nog geen AHN-overzicht voor deze run.'})};}
 else if(action==='choose_output_root'){result=window.outputChoice||{path:'D:/resultaten proef'};}
 else if(action==='save'){result={path:'D:\\proef.bat',started:!!values.start};}
 else if(action==='run_load'){result=window.loadedRun||{mode:'authorities',authorities:['38'],layers:['inwoners'],run_id:'aa-en-maas',workers:16,run_mode:'overwrite',extra_options:[],debug:true,refresh_sources:false,path:'D:\\vorige.bat'};}
 else if(action==='browse' && window.deferBrowse){
  return new Promise(resolve=>window.cancelBrowse=()=>resolve({ok:true,json:async()=>({cancelled:true})}));
 }
 else if(action==='browse' && window.failBrowse){throw new TypeError('Failed to fetch');}
 else if(action==='browse' && window.invalidBrowse){result={path:'tekst.txt',error:'Kies een TOML-bestand.'};}
 else if(action==='validate_path' && values.path==='tekst.txt'){result={error:'Kies een TOML-bestand.'};}
 else if(action==='browse' && values.flag==='landuse-run'){result={path:'D:/gekozen-run'};}
 return {ok:true,json:async()=>result};
};
window.eval(fs.readFileSync(path.join(directory,'d3.min.js'),'utf8'));
const checks=process.argv.includes('--product-only') ? `
 assert.equal(root.hidden,false);
 assert.equal(q('#rm-layers').children.length,data.layers.length);
 for (const [key] of data.layers) {
   toggleOptions(key);
   assert.equal(optionPanels.get(key).hidden,false);
 }
 assert.equal(Boolean(q('#rm-ahn-result')),data.layers.some(([key])=>key==='dem'));
 assert.equal(Boolean(q('#rm-open-upstream')),data.layers.some(([key])=>key==='afwateringseenheden'));
 if (optionPanels.has('afwateringseenheden')) {
   const terrain=optionPanels.get('afwateringseenheden').querySelector('[data-flag="ahn-version"]');
   assert.deepEqual(Array.from(terrain.options,option=>option.value),['','latest','6','5','4']);
   assert.equal(terrain.value,'');
   assert.equal(terrain.options[0].textContent,'Standaard (nieuwste bij nieuwe run)');
   assert.equal(terrain.options[1].textContent,'Nieuwste beschikbare AHN');
 }
 collectValues();
 window.result='Geslaagd: productomgeving opent alleen eigen productopties';
` : `
 const assert=window.assert;
 const settle=()=>new Promise(resolve=>setTimeout(resolve,0));
 assert.equal(root.hidden,false);
 const listButton=q('#rm-choose-authorities');
 assert(q('#rm-area-menu').hidden,'De waterschapslijst start ingeklapt');
 assert.equal(listButton.getAttribute('aria-expanded'),'false');
 listButton.click();
 assert(!q('#rm-area-menu').hidden);
 assert.equal(listButton.getAttribute('aria-expanded'),'true');
 listButton.click();
 assert(q('#rm-area-menu').hidden);
 assert.equal(q('#rm-workers').value,'8');
 assert.equal(q('#rm-run-name').value,'kaartproef');
 const offlineChoice=q('#rm-offline'), refreshChoice=q('#rm-refresh');
 offlineChoice.click();
 assert(offlineChoice.checked && !refreshChoice.checked);
 refreshChoice.click();
 assert(refreshChoice.checked && !offlineChoice.checked);
 offlineChoice.click();
 assert(offlineChoice.checked && !refreshChoice.checked);
 offlineChoice.click();
 assert(!offlineChoice.checked && !refreshChoice.checked);
 assert.equal(collectValues().output_root,'');
 assert.equal(q('#rm-output-path').textContent,'');
 assert.equal(q('#rm-output-browse').textContent,'Resultatenmap kiezen…');
 q('#rm-output-browse').click();await settle();assert.equal(collectValues().output_root,'D:/resultaten proef');
 assert(!q('#rm-output-reset').hidden && q('#rm-output-path').textContent==='D:/resultaten proef');
 window.outputChoice={cancelled:true};
 q('#rm-output-browse').click();await settle();assert.equal(collectValues().output_root,'D:/resultaten proef');
 q('#rm-output-reset').click();assert.equal(collectValues().output_root,'');assert(q('#rm-output-reset').hidden);
 assert.equal(q('#rm-output-path').textContent,'');
 q('#rm-ahn-result').click();await settle();
 assert(!q('#rm-ahn-result-notice').hidden);
 assert.equal(q('#rm-ahn-result-error').getAttribute('role'),'alert');
 assert(q('#rm-ahn-result-error').textContent.includes('geen AHN-overzicht'));
 q('#rm-output-browse').click();await settle();
 assert(!q('#rm-ahn-result-notice').hidden);
 q('#rm-ahn-result-dismiss').click();
 assert(q('#rm-ahn-result-notice').hidden);
 assert.equal(root.querySelectorAll('[data-flag]').length,Object.values(data.options).flat().length);
 assert.equal(q('#rm-layers').children.length,5);
 assert.equal(q('#rm-background').getAttribute('aria-label'),'Luchtfoto tonen');
 assert(q('#rm-attribution a').href.includes('openstreetmap.org'));
 const originalZoom=zoom;
 setZoom(1);
 const overviewOpacity=Number(liveTiles.style.opacity);
 setZoom(8);
 const middleOpacity=Number(liveTiles.style.opacity);
 setZoom(128);
 assert(overviewOpacity < middleOpacity && middleOpacity < Number(liveTiles.style.opacity));
 assert.equal(Number(liveTiles.style.opacity),1);
 q('#rm-background').click();
 assert.equal(q('#rm-background').title,'Stratenkaart tonen');
 assert.equal(tileProvider,'satellite');setZoom(1);
 assert.equal(Number(liveTiles.style.opacity),overviewOpacity);
 assert.equal(q('.authority-casing').parentElement.getAttribute('pointer-events'),'none');
 q('#rm-background').click();assert.equal(tileProvider,'streets');setZoom(originalZoom);
 const landuseField=q('[data-layer="dem"][data-flag="landuse-run"]');
 const landuseStatus=q('#rm-dem-landuse-status');
 assert.equal(landuseField.placeholder,'Automatisch');
 const folderButton=landuseField.closest('.file-control').querySelector('button');
 assert(!folderButton.disabled && folderButton.querySelector('svg'));
 assert(!q('#rm-dem-landuse-mode'));
 const dtmInput=q('[data-flag="ahn-vrt"]');
 const source=q('#rm-ahn-source');
 const dtmField=dtmInput.closest('label');
 assert.equal(source.options[0].textContent,'Nieuwste beschikbare AHN');
 assert(dtmField.hidden);
 assert(q('.ahn-status').hidden);
 if(!selected.has('12')) q('#rm-list input[value="12"]').click();
 source.value='4';source.dispatchEvent(new Event('change'));
 assert(!q('.ahn-status').hidden && !source.querySelector('option[value="4"]').disabled);
 window.deferCoverage=true;
 const previous=checkCoverage();
 source.value='6';source.dispatchEvent(new Event('change'));
 await checkCoverage();
 assert(q('.ahn-status').textContent.includes('AHN6 volledig'), q('.ahn-status').textContent);
 window.finishCoverage();await previous;
 assert(!q('.ahn-status').textContent.includes('M_OLD'));
 assert.equal(runValues().ahn_coverage_result,'new');
 q('#rm-offline').checked=true;q('#rm-offline').dispatchEvent(new Event('change',{bubbles:true}));
 assert.equal(runValues().ahn_coverage_result,'');
 window.ahnResult={state:'unknown',error:'timeout'};
 await checkCoverage();
 assert(q('.ahn-status').textContent.includes('Dekking onbekend'));
 assert(window.requests.findLast(item=>item.action==='ahn_coverage').values.offline);
 q('#rm-offline').checked=false;
 q('#rm-list input[value="12"]').click();
 assert(collectValues().extra_options.some(o=>o.flag==='ahn-version' && o.value==='6'));
 await updateLandusePreview();
 assert.equal(landuseStatus.textContent,'Automatisch: landgebruikrun afgerond');
 for(const state of ['error','create','planned','unknown']){
  window.landuseResult={state,message:"Landgebruikrun staat nog op 'bezig'.",path:''};
  scheduleLandusePreview(true);
  assert(landuseStatus.hidden);
  await updateLandusePreview();
  scheduleLandusePreview();
  assert(landuseStatus.hidden);
  assert.equal(landuseStatus.textContent,'');
 }
 const longName='hhnk-landgebruik-20261119-103026';
 window.landuseResult={state:'recorded',message:longName,path:'/data/waterschap_12/'+longName};
 scheduleLandusePreview(true);await updateLandusePreview();
 const demPanel=q('#rm-extra-dem');
 assert(!q('#rm-layers').contains(landuseStatus));
 assert.equal(landuseField.closest('label').nextElementSibling,landuseStatus);
 assert(demPanel.hidden && demPanel.contains(landuseStatus));
 q('[aria-controls="rm-extra-dem"]').click();
 assert(!demPanel.hidden && !landuseStatus.hidden);
 assert.equal(landuseStatus.querySelector('summary').textContent,'Gekoppelde landgebruikrun');
 assert.match(landuseStatus.querySelector('summary').title,/gebouwen en de tegelindeling/);
 assert(!landuseStatus.querySelector('details').open);
 landuseStatus.querySelector('summary').click();
 assert(landuseStatus.querySelector('details').open);
 assert.equal(landuseStatus.querySelector('details div').textContent,longName);
 assert.equal(landuseStatus.querySelector('details div').title,window.landuseResult.path);
 landuseStatus.querySelector('summary').click();
 assert(!landuseStatus.querySelector('details').open);
 demPanel.querySelector('header button').click();assert(demPanel.hidden);
 delete window.landuseResult;
 folderButton.click();await settle();
 assert.equal(landuseField.value,'D:/gekozen-run');
 assert(collectValues().extra_options.some(o=>o.flag==='landuse-run'&&o.value==='D:/gekozen-run'));
 landuseField.value='';landuseField.dispatchEvent(new Event('input',{bubbles:true}));
 assert(!collectValues().extra_options.some(o=>o.flag==='landuse-run'&&o.value));
 window.deferLanduse=true;
 scheduleLandusePreview(true);const pendingPreview=updateLandusePreview();
 q('#rm-refresh').checked=true;q('#rm-refresh').dispatchEvent(new Event('change',{bubbles:true}));
 window.finishLanduse();await pendingPreview;await settle();
 assert(!landuseStatus.textContent.includes('Verouderde selectie'));
 q('#rm-refresh').checked=false;q('#rm-refresh').dispatchEvent(new Event('change',{bubbles:true}));
 landuseField.value='';
 for(const button of root.querySelectorAll('.option-actions button')){
  assert(!button.disabled,'Bestanden kiezen moet ook voor niet-aangevinkte lagen werken');
 }
 for(const control of root.querySelectorAll('.file-control')){
  assert(control.querySelector('input[data-kind]'));
  assert(control.querySelector('button.file-browse svg'));
  assert(control.querySelector('button.file-browse').getAttribute('aria-label'));
 }
 // Klikken op de kaart en in de lijst geeft dezelfde selectie.
 q('[data-code="38"]').dispatchEvent(new MouseEvent('click',{bubbles:true}));
 assert(selected.has('38'));assert(q('#rm-list input[value="38"]').checked);
 q('#rm-list input[value="38"]').click();assert(!selected.has('38'));
 const extra=optionButtons.get('dem');extra.click();
 assert.equal(optionPanels.get('dem').parentElement,productionPanel);
 assert(!optionPanels.get('dem').hidden);
 const floorSettings=demPanel.querySelector('details.floor-settings');
 assert.equal(floorSettings.querySelector('summary').textContent,'Vloerpeil van gebouwen');
 assert.deepEqual(Array.from(floorSettings.querySelectorAll('[data-flag]'),input=>input.dataset.flag),['building-initial-buffer-m','building-buffer-step-m','building-max-search-distance-m','building-percentile','building-offset-m','building-workers']);
 const terrainSettings=floorSettings.nextElementSibling;
 assert.equal(terrainSettings.querySelector('summary').textContent,'Ontbrekende terreinhoogtes aanvullen');
 assert.equal(terrainSettings.querySelector('input').dataset.flag,'interpolation-max-distance-m');
 assert(!floorSettings.open && !terrainSettings.open);
 assert(!landuseField.closest('details') && dtmField.hidden);
 source.value='vrt';source.dispatchEvent(new Event('change'));assert(!dtmField.hidden && !floorSettings.open);
 dtmInput.value='D:/terrein.vrt';
 assert(!collectValues().extra_options.some(o=>o.layer==='dem'&&o.flag==='ahn-version'));
 assert(collectValues().extra_options.some(o=>o.flag==='ahn-vrt' && o.value==='D:/terrein.vrt'));
 dtmInput.value='';
 assert.throws(()=>runValues(),/Kies een VRT-bestand/);
 source.value='';source.dispatchEvent(new Event('change'));
 terrainSettings.querySelector('summary').click();assert(terrainSettings.open && !floorSettings.open);
 terrainSettings.querySelector('summary').click();assert(!terrainSettings.open);
 floorSettings.querySelector('summary').click();assert(floorSettings.open);
 q('[data-layer="dem"][data-flag="building-workers"]').value='3';
 floorSettings.querySelector('summary').click();assert(!floorSettings.open);
 optionPanels.get('dem').querySelector('header button').click();extra.click();
 assert.equal(q('[data-layer="dem"][data-flag="building-workers"]').value,'3');
 root.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
 assert(optionPanels.get('dem').hidden);
 q('#rm-preview').click();await settle();
 const scriptPreview=q('#rm-script-preview');
 assert(scriptPreview.open);assert(q('#rm-message').hidden);
 assert(scriptPreview.querySelector('pre').textContent.includes('pixi run --locked'));
 q('#rm-script-close').click();assert(!scriptPreview.open);
 q('#rm-preview').click();await settle();assert(scriptPreview.open);
 scriptPreview.click();assert(!scriptPreview.open);
 assert(window.requests.find(r=>r.action==='preview').values.extra_options.some(o=>o.flag==='building-workers'&&o.value==='3'));
 optionButtons.get('afwateringseenheden').click();
 const drainageOptions=optionPanels.get('afwateringseenheden');
 assert(drainageOptions.querySelector('[data-flag="max-complex-routelengte"]').closest("label").hidden);
 const analysisLink=q('.form-content #rm-open-upstream');
 assert(analysisLink && !drainageOptions.hidden);
 assert(!q('[role="tablist"]'));
 analysisLink.click();await settle();
 assert(productionPanel.hidden && !q('#upstream-panel').hidden);
 assert.equal(q('#rm-workspace-title').textContent,'Bovenstroomse afvoergebieden berekenen');
 assert(q('#rm-header-tools').hidden);
 assert(!q('#upstream-app'));
 const analysisApp=q('#up-run-form');
 assert(analysisApp);
 const targets=q('#up-targets');targets.value='file';targets.dispatchEvent(new Event('change',{bubbles:true}));
 assert(q('#up-goals').required && !q('[data-up-target-file]').hidden);
 targets.value='all';targets.dispatchEvent(new Event('change',{bubbles:true}));
 q('#rm-back-to-layer-options').click();
 assert(!productionPanel.hidden && q('#upstream-panel').hidden);
 assert(drainageOptions.hidden);
 assert.equal(document.activeElement,analysisLink);
 analysisLink.click();await settle();
 assert.equal(q('#up-run-form'),analysisApp);
 q('#rm-back-to-layer-options').click();
 closeOptions();
 // Het oude maximum van 32 is ruim gepasseerd.
 const overviewZoom=zoom;
 for(let i=0;i<20;i++){q('#rm-zoom-in').click();}
 assert(zoom>32);q('#rm-reset').click();assert.equal(zoom,overviewZoom);
 // De gebiedskeuze en de samenvatting horen bij dezelfde groep.
 assert.equal(q('#rm-load').closest('.tools'),q('#rm-header-tools'));
 assert.equal(q('#rm-load').textContent,'Runscript openen…');
 assert.equal(q('.area-setup').nextElementSibling,q('.map-pane'));
 assert.equal(q('.area-choices').closest('section'),q('.area-setup'));
 assert.equal(q('#rm-background').parentElement,q('.map'));
 assert.equal(q('.map-controls').parentElement,q('.map'));
 assert.equal(q('.area-summary').closest('section'),q('.area-setup'));
 const authoritiesChoice=q('[name="area-kind"][value="authorities"]');
 const customChoice=q('[name="area-kind"][value="custom"]');
 const editor=q('#rm-custom-editor'), listPanel=q('#rm-area-menu');
 function modeChange(value) {
  if (['authorities','country'].includes(value)) {
   q('[name="area-kind"][value="'+value+'"]').click();
  } else {
   if (editor.hidden) customChoice.click();
   if (q('#rm-methods').hidden) q('#rm-change-method').click();
   q('[data-method="'+value+'"]').click();
  }
 }
 assert.equal(root.querySelectorAll('#rm-methods button').length,3);
 modeChange('country');customChoice.click();
 assert(!editor.hidden&&!q('#rm-methods').hidden);
 assert.throws(()=>collectValues(),/Kies hoe/);
 modeChange('bounds');assert(!editor.hidden&&!q('#rm-bounds-panel').hidden);
 customChoice.click();assert(editor.hidden);
 customChoice.click();assert(!editor.hidden&&!q('#rm-methods').hidden);
 for(const control of root.querySelectorAll('.run-field .info')) {
  const help=document.getElementById(control.getAttribute('aria-controls'));
  assert(help.hidden);control.click();assert(!help.hidden);control.click();assert(help.hidden);
 }
 assert.equal(root.querySelectorAll('.run-field .info').length,4);
 modeChange('authorities');
 // Een lange selectie opent op de kaart.
 const detail=q('#rm-selection-detail');
 Object.defineProperty(detail,'scrollWidth',{configurable:true,value:600});
 Object.defineProperty(detail,'clientWidth',{configurable:true,value:300});
 updateSelectionDetails();assert(!selectionToggle.hidden);
 selectionToggle.click();assert(!selectionPopup.hidden);
 assert.equal(selectionPopup.parentElement,q('.map'));assert(areaPopovers.get('custom').hidden);
 closeSelectionPopup();
 modeChange('country');assert.equal(mode,'country');assert(listPanel.hidden);
 modeChange('authorities');assert(listPanel.hidden);
 authoritiesChoice.click();assert(listPanel.hidden);
 listButton.click();assert(!listPanel.hidden);
 // De hele gebiedskeuze is één venster: aanwijzen of binnenin klikken sluit niets.
 listPanel.dispatchEvent(new MouseEvent('mouseleave'));
 await new Promise(resolve=>setTimeout(resolve,250));
 assert(!listPanel.hidden,'Waterschappen blijven open als de muis de lijst verlaat');
 q('#rm-area-menu header').dispatchEvent(new MouseEvent('pointerdown',{bubbles:true}));
 assert(!listPanel.hidden,'Een klik binnen het keuzevenster sluit de lijst niet');
 q('#rm-area-menu [data-close-area]').focus();
 listPanel.dispatchEvent(new FocusEvent('focusout',{bubbles:true}));await settle();
 assert(!listPanel.hidden,'Focus op een ander onderdeel van het venster sluit de lijst niet');
 const previouslySelected=selected.has('38');
 q('#rm-list input[value="38"]').click();
 assert.equal(selected.has('38'),!previouslySelected);assert(!listPanel.hidden);
 q('#rm-list input[value="38"]').click();
 q('#rm-area-menu [data-close-area]').click();
 assert(listPanel.hidden);
 q('#rm-choose-authorities').click();assert(!listPanel.hidden);
 q('.form').dispatchEvent(new MouseEvent('pointerdown',{bubbles:true}));
 assert(listPanel.hidden);
 listButton.click();assert(!listPanel.hidden);
 q('#rm-list input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
 assert(listPanel.hidden);
 modeChange('country');assert.equal(collectValues().mode,'country');assert(country.classList.contains('selected'));
 setZoom(42,[211,260]);
 const previousView=JSON.stringify(viewCenter);
 for(const nextMode of ['file','draw','bounds','authorities']){
  modeChange(nextMode);await settle();
  assert.equal(zoom,42,'Gebiedskeuze moet de zoom behouden');
  assert.equal(JSON.stringify(viewCenter),previousView,'Gebiedskeuze moet de kaartpositie behouden');
 }
 modeChange('file');
 assert(q('#rm-file-demo svg'),'Bestandsknop heeft een mapicoon');
 assert.equal(q('#rm-file-demo').getAttribute('aria-label'),'Polygoonbestand openen (.gpkg, .geojson, .json)');
 q('#rm-file-demo').click();await settle();
 assert.equal(q('#rm-file-location').hidden,false);
 assert.equal(q('#rm-file-name').textContent,'gebieden.gpkg');
 assert.equal(q('#rm-file-path').textContent,filePath);
 q('#rm-file-location').open=true;
 assert(!q('#rm-file-demo').disabled,'Een uitgeklapt pad mag bestandskeuze niet blokkeren');
 assert.equal(q('#rm-file-layer').options.length,3);assert(!fileFeature);assert(!areaPopovers.get('custom').hidden);
 assert.equal(window.requests.filter(r=>r.action==='polygon_layer').length,0);
 const choicesBefore=window.requests.filter(r=>r.action==='polygon_file').length;
 q('#rm-file-demo').click();await settle();
 assert.equal(window.requests.filter(r=>r.action==='polygon_file').length,choicesBefore+1);
 window.deferLayer=true;q('#rm-file-layer').value='west';q('#rm-file-layer').dispatchEvent(new Event('change',{bubbles:true}));await settle();
 optionButtons.get('dem').click();
 const fileOption=root.querySelector('[data-layer="dem"][data-kind="directory"], [data-layer="dem"][data-kind="file"]');
 fileOption.closest('label').querySelector('.option-actions button').click();await settle();
 assert(window.requests.some(r=>r.action==='browse'),'Bestandsknoppen blijven werken tijdens laden');
 window.pickPath='D:/ander.gpkg';q('#rm-file-demo').click();await settle();
 assert.equal(filePath,'D:/ander.gpkg');assert(!fileFeature);
 assert.equal(q('#rm-file-name').textContent,'ander.gpkg');assert(!q('#rm-file-location').open);
 window.finishLayer();await settle();assert(!fileFeature,'Een oude laag mag een nieuwe bestandskeuze niet overschrijven');
 closeOptions();
 window.rejectLayer=true;
 q('#rm-file-layer').value='west';q('#rm-file-layer').dispatchEvent(new Event('change',{bubbles:true}));await settle();
 assert(q('#rm-message').textContent.includes('geldige polygonen'));
 assert(!fileFeature);
 closeAreaPopovers();modeChange('file');
 assert(!areaPopovers.get('custom').hidden,'Bestand wijzigen blijft opnieuw bereikbaar');
 assert(!q('#rm-file-demo').disabled);
 window.pickPath='D:/herstel.gpkg';q('#rm-file-demo').click();await settle();
 assert.equal(filePath,'D:/herstel.gpkg');assert.equal(fileLayer,'');
 assert(q('#rm-message').hidden,'Een vorige fout verdwijnt bij een nieuwe bestandskeuze');
 q('#rm-file-layer').value='oost';q('#rm-file-layer').dispatchEvent(new Event('change',{bubbles:true}));await settle();
 assert.equal(collectValues().area_layer,'oost');assert(drawing.querySelector('path'));
 assert.equal(drawing.querySelectorAll('.selection-color').length,1,'Bestandsgebied krijgt dezelfde gele selectierand als andere gebieden');
 assert(q('#rm-selection-detail').textContent.includes('Alle polygonen'));

 modeChange('draw');
 for(const [x,y] of [[190,250],[230,250],[230,290],[190,290]]){q('#rm-map').dispatchEvent(new MouseEvent('click',{clientX:x,clientY:y,bubbles:true}));}
 assert.equal(points.length,4);
 const pointZoom=zoom;
 for(const factor of [1,100,4000]){
  setZoom(factor);
  const vertex=drawing.querySelector('.point');
  const scale=Math.hypot(drawing.getScreenCTM().a,drawing.getScreenCTM().b);
  assert(Math.abs(Number(vertex.getAttribute('r'))*scale-3.5)<1e-9);
  assert.equal(window.getComputedStyle(vertex).getPropertyValue('vector-effect'),'non-scaling-stroke');
 }
 setZoom(pointZoom);
 closeDrawing.click();assert(finished);
 assert.throws(()=>collectValues(),/sla hem eerst op/i);
 saveDrawing.click();await settle();assert(drawingIsSaved());
 assert(q('#rm-message').hidden,'De kaart bevestigt het opgeslagen gebied zonder melding over de knoppen');
 assert(q('#rm-selection-detail').textContent.includes('eigen-gebied.gpkg'));
 assert(drawingToolbar.hidden);
 customChoice.click();assert(!editor.hidden&&!q('#rm-methods').hidden);
 q('[data-method="draw"]').click();assert(!drawingToolbar.hidden);
 customChoice.click();assert(drawingToolbar.hidden);assert(drawingIsSaved());
 const polygonPoints=JSON.stringify(points);
 const expectedPolygonCenter=[0,1].map(axis=>{
  const values=points.map(point=>point[axis]);
  return (Math.min(...values)+Math.max(...values))/2;
 });
 modeChange('bounds');
 useBounds.click();await settle();
 assert(mode==='bounds' && boundsFeature);
 const rectangleCenter=[...viewCenter];
 modeChange('draw');
 assert(mode==='draw' && drawingIsSaved());
 assert.equal(JSON.stringify(points),polygonPoints);
 selectionToggle.click();assert(!selectionPopup.hidden);
 assert.notDeepEqual(viewCenter,rectangleCenter,'Bekijk selectie moet van de rechthoek terugzoomen naar de polygoon');
 assert.deepEqual(viewCenter,expectedPolygonCenter);
 selectionToggle.click();assert(selectionPopup.hidden);
 assert.deepEqual(viewCenter,expectedPolygonCenter);
 modeChange('draw');assert(!drawingToolbar.hidden);
 assert.equal(collectValues().area_file,'D:\\\\eigen-gebied.gpkg');
 const drawingRequest=window.requests.find(r=>r.action==='draw_save');
 assert(drawingRequest.values.coordinates.every(([x,y])=>x>3&&x<8&&y>50&&y<54));
 undoDrawing.click();assert(!drawingIsSaved());
 // Alleen polygoon tekenen; een rechthoek blijft via coördinaten beschikbaar.
 assert.equal(q('[data-shape="rectangle"]'),null);
 assert(q('[data-method="draw"]'));
 assert(q('[data-method="bounds"]'));
 modeChange('authorities');assert(drawingToolbar.hidden);
 q('#rm-save').click();await settle();assert.equal(window.requests.filter(r=>r.action==='save').at(-1).values.start,false);
 q('#rm-start').click();await settle();assert.equal(window.requests.filter(r=>r.action==='save').at(-1).values.start,true);
 const runNotice=q('#rm-message');
 assert(runNotice.classList.contains('toast-success') && runNotice.classList.contains('toast-anchored'));
 assert.equal(runNotice.querySelector('strong').textContent,'Opgeslagen en gestart');
 assert.equal(runNotice.querySelector('.toast-detail').textContent,'proef.bat');
 assert(!runNotice.querySelector('button'),'Een bevestiging verdwijnt vanzelf');
 q('#rm-load').click();await settle();assert.equal(q('#rm-run-name').value,'aa-en-maas');assert.equal(selected.size,1);assert(selected.has('38'));
 assert(listPanel.hidden,'De lijst blijft dicht bij het laden van een run');
 assert(runNotice.hidden,'De gewijzigde velden bevestigen dat de run geladen is');
 assert(q('#rm-list input[value="38"]').checked);assert.equal(q('#rm-run-mode').value,'overwrite');
 assert(landuseStatus.hidden);
 window.loadedRun={mode:'authorities',authorities:['38'],layers:['dem'],run_id:'met-bron',workers:8,run_mode:'resume',download_root:'D:/lokale AHN',extra_options:[{layer:'dem',flag:'landuse-run',value:'D:/afgerond'},{layer:'dem',flag:'ahn-vrt',value:'D:/terrein.vrt'}]};
 q('#rm-load').click();await settle();
 assert(!landuseField.closest('label').hidden);
 assert.equal(landuseField.value,'D:/afgerond');
 assert.equal(collectValues().download_root,'D:/lokale AHN');
 assert(q('#rm-run-details').hidden);
 assert(source.value==='vrt' && !dtmField.hidden && dtmInput.value==='D:/terrein.vrt');
 assert(collectValues().extra_options.some(o=>o.flag==='landuse-run'&&o.value==='D:/afgerond'));
 window.loadedRun={...window.loadedRun,extra_options:[]};
 q('#rm-load').click();await settle();
 assert.equal(landuseField.value,'');assert(!landuseField.disabled);
 assert(source.value==='' && dtmField.hidden && dtmInput.value==='');
 const duiker=q('[data-flag="duiker-tolerance"]');
 const rekeninstellingen=duiker.closest('details');
 const bronnen=q('[data-flag="rijkswateren-url"]').closest('details');
 assert(!rekeninstellingen.open && !bronnen.open);
 window.loadedRun={...window.loadedRun,layers:['afwateringseenheden'],
   extra_options:[{layer:'afwateringseenheden',flag:'duiker-tolerance',value:'2'},
     {layer:'afwateringseenheden',flag:'waterloop-snapafstand',value:'2'},
     {layer:'afwateringseenheden',flag:'ahn-version',value:'4'}]};
 q('#rm-load').click();await settle();
 assert(rekeninstellingen.open && !bronnen.open);
 rekeninstellingen.querySelector('summary').click();
 assert(!rekeninstellingen.open);
 assert(collectValues().extra_options.some(o=>o.flag==='duiker-tolerance'&&o.value==='2'));
 const snapDistance=q('[data-flag="waterloop-snapafstand"]');
 assert.equal(snapDistance.value,'2');
 assert(collectValues().extra_options.some(o=>o.flag==='waterloop-snapafstand'&&o.value==='2'));
 snapDistance.value='0';
 assert(collectValues().extra_options.some(o=>o.flag==='waterloop-snapafstand'&&o.value==='0'));
 const drainageTerrain=q('[data-layer="afwateringseenheden"][data-flag="ahn-version"]');
 assert.equal(drainageTerrain.value,'4');
 assert(collectValues().extra_options.some(o=>o.layer==='afwateringseenheden'&&o.flag==='ahn-version'&&o.value==='4'));
 window.loadedRun={...window.loadedRun,extra_options:[]};
 q('#rm-load').click();await settle();
 assert.equal(drainageTerrain.value,'');
 assert.equal(collectValues().extra_options.find(o=>o.layer==='afwateringseenheden'&&o.flag==='ahn-version').value,'');
 setZoom(234);modeChange('bounds');await settle();assert.equal(zoom,234);useBounds.click();await settle();assert(boundsFeature);assert.equal(collectValues().bounds.length,4);
 const first=q('.bounds-fields input');first.value='105100';first.dispatchEvent(new Event('input',{bubbles:true}));
 assert.throws(()=>collectValues(),/Gebied gebruiken/);useBounds.click();await settle();assert(collectValues().bounds.includes('105100'));
 window.loadedRun={upstream:{
   basis:'D:/basis',targets:'file',goals:'D:/invoer elders/eigen punten.gpkg',goalLayer:'Gekozen doelen',
   inlets:'inherit',classes:'',layer:'',field:'classificatie',lines:true,parts:false,qgis:true,
 }};
 q('#rm-load').click();await settle();
 assert.ok(!q('#upstream-panel').hidden);
 assert.equal(q('#up-goal-layer').value,'Gekozen doelen');
 assert.ok(!q('#up-goal-layer').closest('[data-up-target-file]').hidden);
 q('#up-run-form').dispatchEvent(new Event('submit',{cancelable:true}));
 await settle();
 const upstreamPreview=window.requests.filter(r=>r.action==='upstream-run-preview').at(-1).values;
 assert.equal(upstreamPreview.goalLayer,'Gekozen doelen');
 assert.equal(upstreamPreview.goals,'D:/invoer elders/eigen punten.gpkg');
 q('#rm-back-to-layer-options').click();
 delete window.loadedRun.upstream.goalLayer;
 q('#rm-load').click();await settle();
 assert.equal(q('#up-goal-layer').value,'','Een volgend script erft de gesloten puntenlaag niet');
 window.result='Geslaagd: selectie, extra opties, run laden, commando, opslaan/starten, tekenen, GPKG-laag, rechthoek en diep zoomen';
`;
(async()=>{
 try{
  const context=dom.getInternalVMContext();
  const analysisStub=new SourceTextModule('',{context});
  await analysisStub.link(()=>{throw new Error('Geen analyse-import verwacht');});
  await analysisStub.evaluate();
  const workspace=new SourceTextModule(fs.readFileSync(path.join(directory,'workspace_tabs.js'),'utf8'),{
   context,
   importModuleDynamically(name){assert.equal(name,'./upstream.js');return analysisStub;},
  });
  await workspace.link(()=>{throw new Error('Geen statische workspace-import verwacht');});
  await workspace.evaluate();
  const app=new SourceTextModule(script+'\n'+checks,{context,identifier:'app.js met DOM-controles'});
  await app.link(name=>new SourceTextModule(fs.readFileSync(path.join(directory,name),'utf8'),{context}));
  const running=app.evaluate();
  assert(window.document.querySelector('#loading .startup-spinner'));
  await new Promise(r=>setTimeout(r,1250));
  assert.equal(window.document.querySelector('#rm-startup-message').textContent,'Waterschapsgrenzen downloaden…');
  assert.match(window.document.querySelector('#rm-startup-time').textContent,/\d+ s/);
  window.finishBootstrap();
  await running;
  assert(!window.document.querySelector('#loading'));
  console.log(window.result);
 }
 finally{window.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});

async function runWaterverdeling(){
 const fixture=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
 const map=new JSDOM(fs.readFileSync(path.join(directory,'drainage_design.html'),'utf8'),{
  url:'http://127.0.0.1:12345/session/',runScripts:'outside-only',pretendToBeVisual:true,
 });
 const win=map.window;
 const ctx=map.getInternalVMContext();
 const {runInContext}=require('node:vm');
 const requests=[];
 const source='hydroobject:38.Hydroobject.1180880';
 const target='hydroobject:38.Hydroobject.1180990';
 const origin=[5.49,51.57];
 const guiName='{292FA265-9CE2-47DD-B4CE-81553FC27567}';
 const line=(i,bronId,points)=>({type:'Feature',
  properties:{bron_id:bronId,code:guiName,naam:guiName,segment_id:i,categorieoppwaterlichaam:1},
  geometry:{type:'LineString',coordinates:points}});
 const network={
  path:'D:/basis',scope:'waterschap_38',name:'testbasis',previous:[],run_script:'D:/basis/run.ps1',
  works:[['S','211EHP',5.49,51.571,'inlaat'],['S','ST Buiten',6.5,53,'']],
  lines:{features:[
   line(1,source,[[5.485,51.57],origin]),line(2,target,[[5.4905,51.569],[5.50,51.568]]),
   ...Array.from({length:4000},(_,i)=>line(i+3,'hydroobject:overig.'+i,[[5.2+i*.00012,51.56],[5.2+i*.00012,51.559]])),
  ]},
 };
 const $=selection=>win.document.querySelector(selection);
 win.HTMLDialogElement.prototype.showModal=function(){this.open=true;};
 win.HTMLDialogElement.prototype.close=function(){this.open=false;};
 win.fetch=async(url,request)=>{
  const action=url.replace('api/','');
  const values=JSON.parse(request.body);
  requests.push({action,values});
  const area=values.run?.area;
  const savedArea=values.drawing&&area?{...area,file:'D:/concept/gebied-123.gpkg',layer:'gebied',saved:true,savedOutline:values.drawing_outline}:undefined;
  const savedRun={area:savedArea,path:'D:/concept/run.toml',run_file:'D:/concept/run.toml',run_directory:'D:/concept',
   run_id:values.run?.name,saved_at:'2026-12-14T11:00:00'};
  const openedRun=values.path?.endsWith('/run.toml')?{
   run:{...run("freshRun('new')"),name:'testbasis',label:'Beek',run_file:values.path,run_directory:'D:/basis'},
   completed_basis:network.path,calculated_at:"2026-12-14T09:02:00",
  }:win.openedRun;
  const result={
   bootstrap:fixture,'drainage-design-settings':{datastore:'D:/data'},'drainage-design-network':network,
   'drainage-design-listed-runs':{runs:win.noRuns?[]:[
    {path:'D:/andere-basis/run.toml',name:'testbasis',scope:'waterschap_12',label:'Beek',saved_at:'2026-12-10T08:30:00',status:'draft',analysis_status:'gewijzigd'},
    {path:'D:/concept/run.toml',name:'intern',scope:'waterschap_12',saved_at:'2026-12-13T10:30:00',status:'draft'},
    {path:'D:/basis/run.toml',name:'testbasis',scope:'waterschap_38',label:'Beek',saved_at:'2026-12-11T09:30:00',status:'complete'},
   ]},
   'drainage-design-open-run':values.path==='D:/concept/run.toml'?win.openedRun:openedRun,

   'drainage-design-save-run':win.savedRun||savedRun,
   'drainage-design-start-run':{...savedRun,started:true},
   'drainage-design-export-run':win.exportedRun||{path:'D:/export.ps1',snapshot:'D:/export.toml'},
   'drainage-design-open-input':{format:'points',source:'D:/locaties.gdb',name:'locaties.gdb',
    layers:[{name:'Intakes',count:1,columns:['Code','Soort','Taken','ZOMER','Hoogwater'],examples:{Code:['DL-001'],Soort:['Doorlaat'],Taken:['Verdelen'],ZOMER:['1.5'],Hoogwater:['2']}}]},
   'drainage-design-confirm-area':{confirmed:true},
   'drainage-design-import-input':win.importError?{error:win.importError}:{groups:[],
    points:[{id:'P0',code:'DL-001',xy:[5.49,51.57],klass:'doorlaat',aansl:'',van:'',naar:'',vals:{}}]},
   'drainage-design-area-goal-layer':values,
   'drainage-design-review-model':{model_checks:{water:[],sets:[]}},
   'drainage-design-choose':{path:'D:/eigen.gpkg',layers:['meetlocaties','innamepunten']},
   'drainage-design-preview':{script:'pixi run --locked afvoeranalyses afvoeranalyse-oud.json',
    steps:'pixi run --locked bovenstrooms --bestaande-run "D:\\basis"'},
  }[action]||{};
  return {ok:!result.error,json:async()=>result};
 };
 const run=code=>runInContext(code,ctx);
 const file=name=>fs.readFileSync(path.join(directory,name),'utf8');
 const settle=()=>new Promise(resolve=>setTimeout(resolve,0));
 try{
  win.noRuns=true;
  for (const script of win.document.querySelectorAll('script[src]')) {
    run(file(script.getAttribute('src')));
  }
  await settle();
  const dialogButton=name=>[...$('#dlgfoot').children].find(b=>b.textContent===name);
  const allRuns=async()=>{
    assert.ok(!$('#run-toolbar').hidden);
    $('[data-act=runs]').click();
    await settle();
  };
  const pickRun=async value=>{
    assert.equal($('#stored-runs').hidden,false);
    const entries=[...win.document.querySelectorAll('.stored-run')];
    if(value==='new'){
      $('[data-act=new]').click();
    }else if(value==='basis:D:/basis'){
      entries.find(e=>e.textContent.includes('Aa en Maas')).click();
    }else if(value==='draft'){
      entries.find(e=>e.textContent.includes('nog niet berekend')).click();
    }else{
      $('[data-act=openrun]').click();
    }
    await settle();
  };
  const typeLabel=value=>{
    $('#rename-run').click();
    $('#run-label').value=value;
    $('#run-label').dispatchEvent(new win.Event('input'));
    $('#run-label').blur();
  };
  const step=id=>$('[data-step="'+id+'"]');
  const closeStep=()=>{
    const view=run("S.view");
    if(view==='script')run('go("home")');
    else if(["brand","network","settings","area"].includes(view))$('[data-open='+view+']').click();
    else $('.sh[aria-expanded=true]').click();
  };
  const expand=id=>{
    if(step(id).getAttribute('aria-expanded')!=='true')step(id).click();
    assert.equal(win.document.querySelectorAll('[data-step][aria-expanded=true]').length,1);
    assert.equal(win.document.querySelectorAll('.step-content:not([hidden])').length,1);
    assert.ok(!$('#step-'+id).hidden);
  };
  assert.equal($('header [data-act=new], #openrun, #existing-runs'),null);
  assert.equal(run('S.run'),null);
  assert.ok($('#run-toolbar').hidden && !$('#stored-runs').hidden);
  assert.equal($('#runs-title').textContent,'Runs');
  assert.equal(win.document.querySelectorAll('[data-act=new]').length,1);
  assert.equal($('#open-run-label').textContent,'Run uit andere map…');
  assert.equal($('#new-run-label').textContent,'Nieuwe run');
  assert.ok($('#stored-runs').classList.contains('empty'));
  win.openedRun={cancelled:true};
  await pickRun('file');
  assert.equal(requests.at(-1).action,'drainage-design-open-run');
  assert.deepEqual(requests.at(-1).values,{});
  assert.equal(run('S.switching'),false);
  assert.equal(run('S.run'),null);
  win.openedRun={error:'Ongeldig runbestand.'};
  await pickRun('file');
  assert.match($('#dlgbody').textContent,/Ongeldig runbestand/);
  dialogButton('Sluiten').click();
  assert.ok(!$('#stored-runs').hidden);
  delete win.openedRun;
  await pickRun('new');
  assert.ok(!$('#run-toolbar').hidden && $('#stored-runs').hidden);
  assert.match($('#run-path').textContent,/Nog geen runmap/);
  assert.equal($('#run-status').textContent,'nog niet berekend');
  assert.deepEqual([...win.document.querySelectorAll('#run-toolbar .acts button')].map(button=>button.textContent.trim()),['Wissel van run','Opslaan','Runnen']);
  assert.equal(win.document.querySelectorAll('.run-step.lock').length,4);
  assert.equal($('#run-label').placeholder,'Naamloze run');
  assert.equal(requests.some(r=>['drainage-design-save-run','drainage-design-network'].includes(r.action)),false);
  assert.equal(run('S.run.status'),'nieuw');
  const initialId=run('S.run.name');
  assert.equal(initialId,'');
  assert.equal($('#run-label').value,'');
  assert.equal($('#run-label').required,false);
  assert.equal($('#run-label').placeholder,'Naamloze run');
  assert.equal($('#run-label').readOnly,true);
  win.noRuns=false;
  await allRuns();
  const entries=[...win.document.querySelectorAll('.stored-run')];
  assert.equal(entries.length,3);
  assert.match(entries[0].textContent,/nog niet berekend/);
  assert.match(entries[1].textContent,/Beek.*Aa en Maas.*berekend/s);
  assert.match(entries[2].textContent,/Beek.*analyses gewijzigd/s);
  assert.equal($('#run-search, .stored-run .rmp'),null);
  await pickRun('new');
  assert.equal(run('S.run.name'),'');
  typeLabel('nieuwe-opzet');
  assert.equal(run('S.run.label'),'nieuwe-opzet');
  assert.equal(run('hasUnsavedRunChanges()'),true);
  typeLabel('testbasis');
  assert.equal(run('S.run.name'),'testbasis');
  assert.equal(requests.some(r=>r.action==='drainage-design-network'),false);
  assert.equal(run('S.run.basis'),undefined);
  typeLabel('');
  assert.equal(win.document.querySelectorAll('[data-open=area]').length,1);
  assert.equal(win.document.querySelectorAll('[data-act=script]').length,1);
  assert.equal($('#foot').childElementCount,0);
  const action=$('#run-toolbar .acts');
  assert.ok($('#run-toolbar').compareDocumentPosition($('#step-1')) & win.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.equal(action.querySelector('button:last-of-type').dataset.act,'script');
  assert.ok(action.querySelector('[data-act=script]').disabled);
  assert.equal(run('hasUnsavedRunChanges()'),false);
  assert.ok($('[data-open=area]').textContent.includes("Gebied"));
  $('[data-open=area]').click();await settle();
  assert.ok(!run('areaConfirmed(S.run)'));
  $('[data-act=wsdrop]').click();
  $('#authorities [data-code="38"]').click();await settle();
  closeStep();
  $('button[data-open=settings]').click();
  $('[data-setting=offline]').click();
  assert.equal($('#cx'),null);
  assert.doesNotMatch($('#step-1').textContent,/Omlopen bij kunstwerken|Maximale complexroute/);
  assert.doesNotMatch($('#body').textContent,/Wordt berekend bij Runnen/i);
  const oldRouteOption=()=>run("payload().production.extra_options.filter(o=>o.flag==='max-complex-routelengte').map(o=>o.value).join(',')");
  assert.equal(oldRouteOption(),"");
  run('S.run.settings.complex="35";render()');
  assert.equal($("#cx"),null);
  assert.equal(oldRouteOption(),"35");
  run('S.run.settings.complex="0";render()');
  assert.equal(oldRouteOption(),"0");
  run('S.run.settings.complex="100";render()');
  $('[data-open=network]').click();
  $('[data-more=moreNet]').click();
  const snap=()=> $('[data-setting=snapafstand]');
  assert.equal(snap().value,'2');
  assert.equal(run("payload().production.extra_options.some(o=>o.flag==='waterloop-snapafstand')"),false);
  for(const value of ['1','-1','2']){
    snap().value=value;
    snap().dispatchEvent(new win.Event('change',{bubbles:true}));
    if(value==='1')assert.ok(run("payload().production.extra_options.some(o=>o.flag==='waterloop-snapafstand'&&o.value==='1')"));
    if(value==='-1')assert.ok(run("runReviewErrors(S.run).length>0"));
  }
  closeStep();
  assert.ok(step('3A').disabled);
  typeLabel('testbasis');
  assert.match($('#run-name-error').textContent,/bestaat al in Aa en Maas/);
  assert.ok($('[data-act=saverun]').disabled);
  typeLabel('testbasis-vrij');
  expand('1');
  await allRuns();await pickRun('new');
  assert.ok(dialogButton('Bewaren en doorgaan'));
  dialogButton('Annuleren').click();
  $('[data-open=settings]').click();
  assert.ok($('[data-setting=offline]').checked);
  assert.ok(run('S.run.settings.offline'));
  $('[data-setting=offline]').click();
  closeStep();
  assert.ok(run("areaConfirmed(S.run)"));
  assert.equal($('#run-toolbar [data-act=script]').textContent,'Runnen');
  typeLabel('  ');
  assert.ok($('[data-act=script]').disabled);
  assert.match($('#run-name-error').textContent,/runnaam/);
  typeLabel('CON');
  assert.match($('#run-name-error').textContent,/gereserveerd/);
  typeLabel('aaenmaas_metbgt');
  $('#run-toolbar [data-act=script]').click();await settle();
  assert.match($('#review-run').textContent,/Aa en Maas.*\d\d:\d\d/);
  assert.match($('.run-check-items').textContent,/Extra waterlopen \+ duikersGeen/);
  assert.equal($('#foot [data-act=start]').disabled,false);
  closeStep();
  expand('1');
  $('[data-open=brand]').click();
  const culverts=run("S.run.brand.layers.findIndex(l=>l.bron==='bgt_duikers')");
  const toggle=$('[data-bon="p'+culverts+'"]');
  assert.ok(!toggle.checked);
  toggle.click();
  closeStep();
  typeLabel('mijn-opzet');
  const draftRequestStart=requests.length;
  $('#run-toolbar [data-act=script]').click();await settle();
  assert.equal($('#body h2').textContent,'Runnen');
  assert.ok($('#run-label'));
  assert.match($('#review-run').textContent,/mijn-opzet/);
  assert.match($('.run-check-items').textContent,/BGT – duikers/);
  assert.equal($('#scriptText').closest('details').querySelector('p'),null);
  assert.equal(requests.filter(x=>x.action==='drainage-design-preview').at(-1).values.production.run_id,'mijn-opzet');
  assert.match($('.run-check-items').textContent,/Afwateringseenheden/);
  assert.ok($('#run-existing').hidden);
  assert.ok(!$('#scriptText').closest('details').open);
  assert.equal($('#foot [data-act=start]').textContent,'Starten');
  assert.equal($('#foot [data-act=export]').textContent,'Runscript exporteren…');
  typeLabel('opzet_bij_controle');
  await settle();
  assert.equal(requests.filter(x=>x.action==='drainage-design-preview').at(-1).values.production.run_id,'opzet_bij_controle');
  assert.ok(requests.slice(draftRequestStart).some(x=>x.action==='drainage-design-preview'&&x.values.managed));
  assert.ok(!requests.slice(draftRequestStart).some(x=>x.action.includes('save')));
  closeStep();
  for(const key of ['water','3A','3B']){
   assert.equal(step(key).closest('section').classList.contains('lock'),true);
   assert.ok(step(key).disabled);
   assert.match(step(key).textContent,/Bereken eerst stap 1/);
  }
  expand('1');
  assert.equal($('#run-label').value,'opzet_bij_controle');
  await allRuns();await pickRun('new');
  dialogButton('Annuleren').click();
  assert.equal($('#run-label').value,'opzet_bij_controle');
  assert.equal($('#stored-runs').hidden,true);
  await allRuns();await pickRun('basis:D:/basis');
  dialogButton('Doorgaan zonder bewaren').click();await settle();
  assert.equal(requests.filter(x=>x.action==='drainage-design-network').at(-1).values.path,'D:/basis');
  assert.ok($('#run-label'));
  assert.equal($('#run-label').value,'Beek');
  assert.equal($('#run-status').textContent,'');
  assert.match($('#run-path').title,/^D:\/basis\nBerekend op 14-12-2026, 09:02$/);
  assert.match(step('1').textContent,/Berekend/);
  assert.equal($('[data-act=openfolder]'),null);
  assert.equal(run("S.run.run_directory"),network.path);

  assert.deepEqual(run('Object.keys(BG).join(",")'),'osm,luchtfoto');
  assert.equal(run('M.bg'),'osm');
  const startZoom=run('M.z');
  $('[data-zoom="1"]').click();
  assert.ok(Math.abs(run('M.z')-startZoom-Math.log2(1.4))<1e-8);
  $('[data-zoom="-1"]').click();
  $('#map-background').click();
  assert.equal(run('M.bg'),'luchtfoto');
  assert.equal($('#map-background').title,'Stratenkaart tonen');
  $('#map-background').click();
  assert.equal(run('M.bg'),'osm');
  assert.equal(run('LINES.length'),4002);
  assert.match(step('1').textContent,/Berekend/);
  assert.equal(step('1').getAttribute('aria-expanded'),'false');
  assert.equal($('#step-1'),null);
  expand('1');
  assert.ok($('#step-1 .model-details'));
  step('1').querySelector('.chev2').click();
  assert.equal($('#step-1'),null);
  run('rememberModelChecks({water:["Controleer P1"]},modelReviewInput())');
  assert.equal(run("currentModelChecks().water[0]"),"Controleer P1");
  run('rememberModelChecks({water:["Controleer P1"]},"oude invoer")');
  assert.equal(run("Object.keys(currentModelChecks()).length"),0);
  run('S.modelChecks=null');
  assert.equal(step('2').getAttribute('aria-expanded'),'false');
  expand('2');
  assert.equal(win.document.activeElement,step('2'));
  assert.equal(win.document.querySelectorAll('[data-step]').length,5);
  assert.ok($('#step-2 [data-act=addscen]'));
  assert.equal($('#run-navigation'),null);
  closeStep();
  assert.equal(win.document.activeElement,step('2'));
  assert.ok(!step('water').disabled);
  assert.ok(!step('3B').disabled);
  expand('3B');
  assert.match($('#step-3B').textContent,/Alles open/);
  run('for(const s of S.run.scenarios)s.available=false; render()');
  assert.match($('#step-3B').textContent,/Kies eerst een scenario/);
  expand('3A');
  assert.doesNotMatch($('#body').textContent,/Deelstroomgebieden|Bovenstrooms/);
  assert.ok(!$('#run-toolbar [data-act=script]').disabled);
  assert.equal($('#subareas-enabled').checked,false);
  $('#subareas-enabled').click();
  assert.equal($('#subareas [data-set-source]:checked').value,'alle-stuwen');
  assert.equal(run('availableScenarios(S.run).length'),0);
  assert.equal(run('runReviewErrors(S.run).length'),0);
  assert.deepEqual([...win.document.querySelectorAll('#subareas [data-set-source]')].map(option=>option.value),['alle-stuwen','puntenbestand']);
  $('#subareas [value=puntenbestand]').click();
  $('#subareas [data-set-file]').click();await settle();
  [...win.document.querySelectorAll('#dlgfoot button')].find(b=>b.textContent==='innamepunten').click();await settle();
  assert.equal(run('S.run.analyses.subareas.layer'),'innamepunten');
  assert.equal(run('S.run.analyses.sets.length'),0);
  $('#subareas-enabled').click();
  closeStep();
  run('const scenariosBeforeAreaSets=JSON.stringify(S.run.scenarios);if(!S.run.scenarios.some(s=>s.code==="alles_open"))S.run.scenarios.push(scenarioRow("alles_open",null,{}));S.run.scenarios.find(s=>s.code==="alles_open").available=true;render()');
  expand('3A');
  assert.match(step('3A').textContent,/Afwateringsgebieden/);
  assert.equal(step('3A').getAttribute('aria-expanded'),'true');

  assert.equal($('[name=up][value=punten]'),null);
  assert.equal(run('S.run.analyses.sets.length'),0);
  $('#areas-enabled').click();
  assert.equal(run('S.run.analyses.sets[0].scenario'),'*');
  assert.equal($('[data-set-name]'),null);
  assert.equal($('[data-set-lines]').checked,true);
  assert.equal($('[data-set-parts]'),null);
  assert.equal($('[data-set-copy]'),null);
  assert.equal($('#add-area-set'),null);
  assert.equal($('[data-set-remove]'),null);
  const own='[data-area-set="0"]';
  $(own+' [value=puntenbestand]').click();
  $(own+' [data-set-file]').click();await settle();
  [...win.document.querySelectorAll('#dlgfoot button')].find(b=>b.textContent==='innamepunten').click();await settle();
  assert.equal(run('S.run.analyses.sets[0].layer'),'innamepunten');
  assert.match($('#body').textContent,/eigen.gpkg/);
  $(own+' [value=alle-stuwen]').click();
  assert.equal(run('S.run.analyses.sets.length'),1);
  closeStep();
  assert.match(step('3A').textContent,/alle stuwen/);
  assert.equal($('#step-3B'),null);
  assert.ok(!$('#run-toolbar [data-act=script]').disabled);
  assert.match(step('3A').textContent,/stuwen/i);
  $('[data-act=script]').click();await settle();
  assert.match($('#scriptText').textContent,/bovenstrooms/);
  assert.doesNotMatch($('#scriptText').textContent,/afvoeranalyse-oud/);
  assert.equal(requests.filter(x=>x.action==='drainage-design-preview').at(-1).values.run.run_file,'D:/basis/run.toml');
  assert.equal(requests.filter(x=>x.action==='drainage-design-preview').at(-1).values.run.analyses.sets[0].source,'alle-stuwen');
  assert.match($('.run-check-items').textContent,/Afwateringsgebieden.*Alle stuwen/s);
  run('S.run.wvSaved=false;render()');await settle();
  assert.equal($('#run-checks .warn'),null);
  assert.equal(run('pendingRunFiles({...S.run,points:[{}]}).water'),true);
  assert.equal($('#foot [data-act=start]').textContent,'Starten');
  const close=new win.Event('beforeunload',{cancelable:true});
  assert.equal(win.dispatchEvent(close),false);
  run('Object.assign(S.run.analyses.sets[0],{source:"puntenbestand",path:null});render()');
  assert.equal($('#run-checks .bad button').textContent,'Afwateringsgebieden openen');
  assert.ok($('#foot [data-act=start]').disabled);
  assert.ok($('#foot [data-act=export]').disabled);
  $('#run-checks .bad button').click();
  assert.match(step('3A').textContent,/Afwateringsgebieden/);
  assert.equal(step('3A').getAttribute('aria-expanded'),'true');
  run('S.run.analyses.sets=[];S.run.scenarios=JSON.parse(scenariosBeforeAreaSets);S.run.wvSaved=true;go("home")');
  expand('water');
  assert.match(step('water').textContent,/Waterverdeling/);
  assert.equal(step('water').getAttribute('aria-expanded'),'true');
  const {firstPoints, additionalPoints, largePointList}=require('./drainage_points.cjs');
  const pointsContext={win,$,run,settle,source,target};
  const firstPointValues=await firstPoints(pointsContext);
  const table='#distribution-list table';
  const groupTable='table[aria-label="Verdeelregels"]';
  const feedsList=groupTable+' tr[data-group-side=in]';
  const destinationsList=groupTable+' tr[data-group-side=out]';
  run('delete S.run.source; S.run.scenarios.length=0; addRunScenario("scenario_1"); S.run.points.length=0; S.selected=null; S.listSelection=null; render()');
  $('[data-wa=add]').click(); $('[data-wa=newvr]').click();
  run('M.z=14; drawMap(); mapClick({target:$("ov"),clientX:120,clientY:100})');
  assert.equal(run('S.run.groups.length'),1);
  const backToPoints=()=>{$('#all-rules').click();$('[data-wtab=pt]').click();};
  const openRules=()=>{$('[data-wtab=vr]').click();$('.vrrow[data-grpsel]').click();};
  const destinationButton=name=>[...$('#dlgfoot').children].find(b=>b.textContent===name);
  assert.match($('[data-linkstep=in]').textContent,/Aanvoer kiezen/);
  assert.match($('[data-linkstep=out]').textContent,/Bestemming kiezen/);
  assert.equal($('#vp-name'),null);
  assert.equal($(table),null);
  backToPoints();
  run('M.z=8;M.c=[5.3,52.1];drawMap()');
  assert.match($('[data-wtab=vr]').textContent,/Verdeelregels/);
  openRules();
  assert.equal(documentTitle(), 'Verdeelregel 1');
  assert.match($('#vp-validation').textContent,/Nog niet af/);
  assert.match($('#vp-example').textContent,/Kies eerst de aanvoer en de bestemmingen/);
  assert.ok(run('M.z>8'));
  assert.equal(run('JSON.stringify(M.c)'),run('JSON.stringify(sch2ll(S.run.groups[0].x,S.run.groups[0].y))'));
  assert.ok($('[data-grp]'));
  function documentTitle(){return $('#attribute-group h2').textContent;}
  $('#vp-rename').click();
  $('#vp-name').value='Niet bewaard';
  $('#vp-name').dispatchEvent(new win.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
  assert.equal(documentTitle(),'Verdeelregel 1');
  $('#vp-rename').click();
  $('#vp-name').value='Verdeling beek';
  $('#vp-name').form.dispatchEvent(new win.Event('submit',{bubbles:true,cancelable:true}));
  assert.equal(documentTitle(),'Verdeling beek');
  run('M.c=[5.49,51.57];M.z=10;drawMap()');
  $('[data-linkstep=in]').click();
  assert.match($('#drawbar').textContent,/Kies een punt, kunstwerk of waterloop/);
  assert.ok(win.document.querySelectorAll('[data-wl]').length>0);
  assert.equal(win.document.querySelectorAll('[data-work]').length,1);
  const intakeIcon=$('[data-work] use');
  assert.equal(intakeIcon.getAttribute('href'),'#work-S-in');
  assert.ok($('#work-S-in path'));
  const overviewSize=Number(intakeIcon.getAttribute('width'));
  run('M.z=16;drawMap()');
  assert.ok(Number($('[data-work] use').getAttribute('width'))>overviewSize);
  assert.ok(Number($('path[stroke="#658da1"][pointer-events="none"]').getAttribute('stroke-width'))>=1.6);
  assert.equal($('#waterway-directions').getAttribute('pointer-events'),'none');
  assert.match(run('waterwayArrow([[-100,20],[200,20]],100,100)'),/^M55.00,20.00L45.00,/);
  assert.match(run('waterwayArrow([[200,20],[-100,20]],100,100)'),/^M45.00,20.00L55.00,/);
  assert.equal(run('waterwayArrow([[2,2],[2,2]],100,100)'),'');
  assert.equal(run('waterwayArrow([[-5,0],[-5,20]],100,100)'),'');
  $('#lyDirection').click();
  assert.equal($('#waterway-directions'),null);
  assert.ok($('path[stroke="#658da1"]'));
  $('#lyDirection').click();
  assert.ok($('#waterway-directions'));
  $('#lyLines').click();
  assert.equal($('#waterway-directions'),null);
  $('#lyLines').click();
  run('M.z=11.9;drawMap()');
  run('mapClick({target:$("ov"),clientX:120,clientY:100})');
  assert.equal(run('S.run.points.length'),0);
  assert.ok($('#mappop').hidden);
  run('M.z=14;drawMap()');
  let seed=7;
  for(let i=0;i<40;i++){
   seed=seed*16807%2147483647;
   run('mapClick({target:$("ov"),clientX:'+String(seed%525+100)+',clientY:'+String(seed%300+90)+'})');
  }
  assert.equal(run('S.run.points.length'),0);
  const a=$('[data-wl="'+source+'"]');
  assert.match(a.dataset.tip,/1180880.*primair/);
  assert.ok(!a.dataset.tip.includes(guiName));
  a.dispatchEvent(new win.MouseEvent('pointermove',{bubbles:true}));
  assert.match($('#waterway-hover').getAttribute('d'),/^M/);
  run('M.z=10;drawMap()');
  $('[data-work]').dispatchEvent(new win.MouseEvent('pointerup',{bubbles:true}));
  assert.ok($('#mappop').hidden);
  assert.equal(run('S.run.groups[0].ins[0]'), run('WCODE[0]'));
  assert.equal(run('S.run.points[0].klass'), 'inlaat');
  run('const testWork=S.run.points.pop();removeConnection(S.run.groups[0],testWork.code,false);render()');
  $('[data-linkstep=in]').click();
  const pickWaterway=code=>$('[data-wl="'+code+'"]').dispatchEvent(new win.MouseEvent('pointerup',{bubbles:true}));
  pickWaterway(source);
  assert.ok($('#mappop').hidden);
  assert.equal(run('S.run.points[0].van'),source);
  run('M.z=14;drawMap()');
  assert.match($('[data-linkstep=out]').textContent,/Bestemming kiezen/);
  const view=run('JSON.stringify([M.z,M.c])');
  $('[data-linkstep=out]').click();
  assert.equal(run('JSON.stringify([M.z,M.c])'),view);
  run('mapClick({target:$("ov"),clientX:120,clientY:100})');
  assert.match($('#mappop').textContent,/Wat is deze bestemming/);
  assert.match($('[data-pop=exitrws]').textContent,/Rijkswater/);
  assert.match($('[data-pop=exitext]').textContent,/Ander water/);
  $('[data-pop=close]').click();
  pickWaterway(target);
  assert.equal(run('S.run.points[1].naar'),target);
  const firstDestination=$(destinationsList+'.vp-selected');
  assert.equal(firstDestination.querySelector('.vp-number select').value,'restant');
  assert.equal(run('inputData().groups[0].rules.scenario_1.r[S.run.groups[0].outs[0]].regel'),'restant');
  const groupCell=(side,code,scenario='scenario_1')=>[...win.document.querySelectorAll('[data-vp-cell][data-rule-side="'+side+'"]')]
    .find(cell=>cell.dataset.connectionCode===code&&cell.dataset.scenario===scenario);
  const selectFeed=()=>$(feedsList+' .vp-connection-name').focus();
  selectFeed();
  assert.equal(run('JSON.stringify(M.c)'),run('JSON.stringify(sch2ll(S.run.points[0].x,S.run.points[0].y))'));
  const feedName=$(feedsList+' .vp-connection-name');
  assert.equal(feedName.value,'Inlaat 1');
  feedName.value='Bakelse Aa';
  feedName.dispatchEvent(new win.Event('change',{bubbles:true}));
  assert.equal(feedName.value,'Bakelse Aa');
  assert.equal(run('S.run.groups[0].bindings[S.run.groups[0].ins[0]].label'),'Bakelse Aa');
  run('mapClick({target:document.querySelectorAll("[data-pt]")[1],clientX:0,clientY:0})');
  assert.equal($(destinationsList+'.vp-selected').dataset.connection,run('S.run.points[1].code'));
  backToPoints();
  assert.ok($('[data-wtab=vr]'));
  openRules();
  assert.ok(!$('#cmpScen'));
  run('var group=S.run.groups[0];var sole=group.outs[0]');
  const feedCode=run('group.ins[0]');
  const setGroupValue=(cell,rule,value)=>{
    const selector=cell.querySelector("select"), amount=cell.querySelector(".vp-value");
    selector.value=rule;
    amount.value=value;
    amount.dispatchEvent(new win.Event("change",{bubbles:true}));
  };
  assert.equal(groupCell('in',feedCode).querySelector("select").selectedOptions[0].textContent,'alle aanvoer');
  setGroupValue(groupCell('in',feedCode),'%','50');
  assert.equal(run('inputData().groups[0].rules.scenario_1.in[group.ins[0]].v'),50);
  assert.equal(groupCell('r',run('sole')).querySelector('select').value,'restant');
  run('var feeds=group.ins;group.ins=[];render()');
  assert.deepEqual(run('JSON.stringify(distributionErrors(S.run,new Set(["scenario_1"])))'),JSON.stringify([run('group.name')+': kies een punt via Aanvoer kiezen']));
  assert.match($('[data-linkstep=in]').textContent,/Aanvoer kiezen/);
  run('group.ins=feeds;group.skip={scenario_1:[...feeds]};render()');
  assert.match($('#vp-validation').textContent,/Kies aanvoer voor dit scenario/);
  run('delete group.skip;render()');
  // An existing zero is a rule too. Cancel keeps both the point and the group unchanged.
  run('var intake=pt("test-intake","INL-2","inlaat","inlaten","m3/s","","","",group.x,group.y,{scenario_1:{v:0,status:"dicht"},winter:{v:5}});S.run.points.push(intake);S.run.scenarios.push({...S.run.scenarios[0],code:"winter"});group.rules.winter={active:false,r:{}};render()');
  $('[data-linkstep=in]').click();
  const pickIntake=()=>run('mapClick({target:document.querySelector(\'[data-pt="test-intake"]\'),clientX:0,clientY:0})');
  const beforeTransfer=JSON.parse(run('JSON.stringify(inputData())'));
  pickIntake();
  assert.match($('#dlgbody').textContent,/INL-2 · scenario_1 · 0 m³\/s/);
  assert.doesNotMatch($('#dlgbody').textContent,/winter/);
  $('#dlgfoot button').click();
  assert.equal(run('intake.vals.scenario_1.v'),0);
  assert.equal(run('group.ins.includes(intake.code)'),false);
  pickIntake();
  $('#dlgfoot button.primary').click();
  assert.equal(run('pointActive(intake,"scenario_1")'),false);
  assert.equal(run('intake.vals.winter.v'),5);
  pickIntake();
  assert.equal(run('group.ins.filter(c=>c==="INL-2").length'),1);
  assert.equal(run('inputData().groups[0].ins.includes(intake.code)'),true);
  const afterTransfer=JSON.parse(run('JSON.stringify(inputData())'));
  backToPoints();
  assert.ok($(table+' [data-sel="test-intake"]'));
  openRules();
  const incomingConnection=()=> $('tr[data-connection="INL-2"] .vp-connection');
  assert.equal(incomingConnection().value,'INL-2');
  assert.equal(groupCell('in','INL-2','winter'),undefined);
  $('[data-ca=winter]').click();
  assert.match($('#dlgbody').textContent,/INL-2 · winter · 5 m³\/s/);
  $('#dlgfoot button').click();
  assert.equal(run('group.rules.winter.active'),false);
  incomingConnection().focus();
  assert.equal($('[data-gdel="INL-2"]').getAttribute('aria-label'),'INL-2 uit de inlaten verwijderen');
  $('[data-gdel="INL-2"]').click();
  assert.equal(run('group.ins.includes(intake.code)'),false);
  assert.equal(run('pointWithCode("INL-2").vals.winter.v'),5);
  run('S.run.points.pop();S.run.scenarios.pop();delete group.rules.winter;M.c=[5.49,51.57];M.z=14;render()');
  $('[data-linkstep=out]').click();
  run('mapClick({target:$("ov"),clientX:410,clientY:225})');
  const firstPosition=run('JSON.stringify([M.pop.x,M.pop.y])');
  $('[data-pop=exitrws]').click();
  assert.equal(run('JSON.stringify(group.pos.RWS)'),firstPosition);
  assert.equal(run('group.bindings.RWS.bestemming'),'rws');
  const outgoing=$('[data-flow=out][data-flow].flowing[marker-end="url(#flow-out)"]');
  assert.ok(outgoing);
  assert.equal(outgoing.getAttribute('stroke'),'#c25e00');
  const incoming=run('flowArrow("in",[0,0],[100,0],14,18,true,true)');
  assert.match(incoming,/x1="14" y1="0" x2="82" y2="0"/);
  assert.match(incoming,/marker-end="url\(#flow-in\)"/);
  assert.match(incoming,/stroke="#1d6b3a"/);
  assert.equal(run('flowArrow("out",[0,0],[29,0],18,12,true,true)'),'');
  assert.ok($('[data-tip="Rijkswater (RWS) · grens"]'));
  run('var anchor=group.pos.RWS;delete group.pos.RWS;render()');
  assert.ok($('[data-destination=RWS]'));
  assert.ok(!$('[data-tip="Rijkswater (RWS) · grens"]'));
  run('group.pos.RWS=anchor;render()');
  run('group.rules.scenario_1.r.RWS={regel:"m3/s",v:0,prio:null};group.rules.winter={active:false,r:{RWS:{regel:"m3/s",v:1.2,prio:2}},members:["RWS"]};group.skip={winter:["RWS"]};render()');
  run('S.run.scenarios.push({...S.run.scenarios[0],code:"winter"});render()');
  const mapScenario=$('#map-scenario');
  assert.deepEqual([...mapScenario.options].map(option=>option.value),['','scenario_1','winter']);
  mapScenario.value='';
  mapScenario.dispatchEvent(new win.Event('change'));
  assert.equal(mapScenario.value,'');
  assert.ok($('[data-flow=out][opacity="1"]'));
  assert.ok(!$('.vp-map-rule'));
  const savedBeforeScenario=run('S.run.wvSaved');
  mapScenario.value='winter';
  mapScenario.dispatchEvent(new win.Event('change'));
  assert.equal(run('S.run.wvSaved'),savedBeforeScenario);
  assert.ok($('[data-flow=out][opacity="0.4"][stroke-dasharray="9 6"]'));
  assert.ok(!$('[data-flow=out].flowing'));
  mapScenario.value='scenario_1';
  mapScenario.dispatchEvent(new win.Event('change'));
  assert.ok($('[data-flow=out][opacity="1"][stroke-dasharray="9 6"].flowing'));
  assert.ok($('.vp-map-rule'));
  run('S.run.scenarios.pop();render()');
  $('[data-destination=RWS]:not([data-vp-cell])').click();
  $('#destination-kind').value='overig';
  $('#destination-kind').dispatchEvent(new win.Event('change'));
  $('#destination-name').value='Grenskanaal';
  $('#destination-name').dispatchEvent(new win.Event('input'));
  dialogButton('Opslaan').click();
  const external='extern: Grenskanaal';
  const destinationPosition=code=>run('JSON.stringify(group.pos['+JSON.stringify(code)+'])');
  assert.equal(destinationPosition(external),firstPosition);
  assert.equal(run('group.rules.scenario_1.r["extern: Grenskanaal"].v'),0);
  assert.equal(run('group.rules.winter.r["extern: Grenskanaal"].v'),1.2);
  assert.equal(run('group.rules.winter.r["extern: Grenskanaal"].prio'),2);
  assert.equal(run('group.rules.winter.members[0]'),external);
  assert.equal(run('group.skip.winter[0]'),external);
  $('[data-destination="extern: Grenskanaal"]:not([data-vp-cell])').click();
  dialogButton('Plek verplaatsen').click();
  assert.doesNotMatch($('#drawbar').textContent,/Zonder plek/);
  run('mapClick({target:$("ov"),clientX:163,clientY:111})');
  assert.notEqual(destinationPosition(external),firstPosition);
  $('[data-destination="extern: Grenskanaal"]:not([data-vp-cell])').click();
  $('#destination-kind').value='rws';
  $('#destination-kind').dispatchEvent(new win.Event('change'));
  dialogButton('Opslaan').click();
  const movedPosition=destinationPosition('RWS');
  $('[data-linkstep=out]').click();
  run('mapClick({target:$("ov"),clientX:120,clientY:100})');
  $('[data-pop=exitrws]').click();
  assert.equal(destinationPosition('RWS'),movedPosition);
  run('mapClick({target:$("ov"),clientX:410,clientY:225})');
  $('[data-pop=exitext]').click();
  $('#destination-name').value='Ander kanaal';
  $('#destination-name').dispatchEvent(new win.Event('input'));
  dialogButton('Opslaan').click();
  assert.equal(destinationPosition('extern: Ander kanaal'),firstPosition);
  $('[data-destination="extern: Ander kanaal"]:not([data-vp-cell])').click();
  dialogButton('Verwijderen').click();
  assert.equal(run('group.outs.includes("extern: Ander kanaal")'),false);
  assert.equal(destinationPosition('extern: Ander kanaal'),undefined);
  run('delete group.rules.winter;delete group.skip.winter;group.rules.scenario_1.r.RWS={regel:"m3/s",v:0,prio:null};render()');
  const closed=groupCell('r','RWS');
  assert.deepEqual([...closed.querySelector("select").options].map(option=>option.value),['restant','%','m3/s','max']);
  assert.equal(closed.querySelector(".vp-value").value,'0');
  assert.ok(closed.nextElementSibling.querySelector(".vp-priority").hidden);
  setGroupValue(closed,'m3/s','');
  assert.match(closed.querySelector('[role=alert]').textContent,/Vul een waarde in/);
  setGroupValue(closed,'m3/s','0');
  // Een ingelezen maximaal debiet blijft bewerkbaar.
  run('group.rules.scenario_1.r[sole]={regel:"max",v:1};render()');
  setGroupValue(groupCell('r',run('sole')),'max','2');
  assert.equal(run('group.rules.scenario_1.r[sole].v'),2);
  selectFeed();
  assert.equal($(feedsList+'.vp-selected').querySelectorAll('.vp-connection').length,1);
  assert.equal(run('S.view'),'groups');
  assert.equal($('#pf-van'),null);
  backToPoints();
  $('[data-pt]').dispatchEvent(new win.MouseEvent('pointerup',{bubbles:true}));
  assert.equal(run('S.view'),'points');
  assert.equal($('.issel').dataset.sel,run('S.run.points[0].id'));
  const saved=JSON.parse(run("JSON.stringify(inputData())"));
  assert.equal(saved.points[0].van,source);assert.equal(saved.points[1].naar,target);
  assert.equal($('[data-act=savewvas]'),null);

  await additionalPoints(pointsContext);
  const withPlacedPoints=JSON.parse(run("JSON.stringify(inputData())"));
  const namedPointScenarios=largePointList(pointsContext);
  run(`S.run.scenarios=allScenarios([{code:"alles_open",available:true},
    {code:"winter",available:false,factor:25},{code:"zomer",available:false},
    {code:"zomer_droog",available:false},{code:"eigen",available:false,factor:77}]);rememberRunSetup();render();
    var beforeImport=JSON.stringify(draftRun())`);
  assert.equal($('#distribution-list [data-wsort=eigen]'),null);
  const beforeDiscard=requests.length;
  $('[data-wa=file]').click();await settle();
  assert.ok(requests.some(x=>x.action==='drainage-design-open-input'));
  assert.equal($('#import-code').value,'Code');
  assert.equal($('#import-kind').value,'field:Soort');
  assert.equal($('#import-function').value,'Taken');
  assert.equal($('#dlgfoot .primary').disabled,true);
  assert.match($('#import-reason').textContent,/Kies m³.s, % of de kolom/);
  $('#import-values').click();
  assert.equal($('#dlgfoot .primary').disabled,false);
  assert.equal($('#import-reason').textContent,'');
  $('#import-values').click();
  assert.equal(run("suggestSourceField({columns:['A','B'],examples:{A:['Inlaat'],B:['Doorlaat']}},[],Object.keys(KLASS))"),'');
  assert.deepEqual([...win.document.querySelectorAll('#scenario-fields select')].map(e=>e.dataset.scenario),
    ['winter','zomer','zomer_droog','eigen']);
  assert.equal($('[data-scenario=zomer]').value,'ZOMER');
  assert.equal($('[data-scenario=winter]').value,'');
  for(const name of ['zomer_droog','eigen'])$('[data-scenario='+name+']').value='ZOMER';
  unitChoice();
  assert.equal($('#dlgfoot .primary').disabled,false);
  assert.equal($('#import-reason').textContent,'');
  assert.match($('#import-sample').textContent,/DL-001.*Doorlaat/s);
  dialogButton('Importeren').click();
  assert.match($('#dlgbody').textContent,/59 punten en 1 verdeelregel/);
  dialogButton('Annuleren').click();
  assert.equal(requests.length,beforeDiscard+1);
  assert.equal(run('JSON.stringify(draftRun())'),run('beforeImport'));

  $('[data-wa=file]').click();await settle();
  $('[data-scenario=eigen]').value='ZOMER';unitChoice();
  dialogButton('Importeren').click();
  win.importError='Kan de bron niet lezen.';
  dialogButton('Vervangen').click();await settle();
  assert.match($('#dlgbody [role=alert]').textContent,/Kan de bron niet lezen/);
  assert.equal(run('JSON.stringify(draftRun())'),run('beforeImport'));
  win.importError=null;
  dialogButton('Importeren').click();
  dialogButton('Vervangen').click();await settle();
  const imported=requests.filter(x=>x.action==='drainage-design-import-input').at(-1).values;
  assert.equal(imported.kind_field,'Soort');assert.equal(imported.function_field,'Taken');
  assert.deepEqual(imported.mapping,[{field:'ZOMER',scenario:'zomer'},{field:'ZOMER',scenario:'eigen'}]);
  assert.equal(run('S.run.source'),null);
  assert.equal(run('S.run.points[0].code'),'DL-001');
  assert.equal(run('S.run.groups.length'),0);
  assert.equal(run('S.run.scenarios.find(s=>s.code==="eigen").factor'),77);
  assert.equal(run('S.run.scenarios.find(s=>s.code==="winter").factor'),25);
  assert.equal($('#distribution-list [data-wsort=eigen]'),null);
  run('S.run.scenarios.find(s=>s.code==="eigen").available=true; render()');
  assert.ok($('#distribution-list [data-wsort=eigen]'));
  function unitChoice(){
    $('#import-unit').value='m3/s';$('#import-unit').dispatchEvent(new win.Event('change'));
  }

  run("importWaterverdeling({format:'aa-en-maas',count:166,name:'Chris.gdb',source:'Chris.gdb',columns:['ZOMER_DROOG','ZOMER','WINTER'],classification_examples:{RIBASIM:['Inlaat'],FUNCTIE:['Verdelen']}})");
  assert.equal($('#import-classification').value,'RIBASIM');
  assert.equal($('#import-function').value,'FUNCTIE');
  assert.equal($('[data-scenario=winter]').value,'WINTER');
  $('#import-values').click();
  dialogButton('Importeren').click();
  dialogButton('Vervangen').click();await settle();
  assert.deepEqual(requests.filter(r=>r.action==='drainage-design-import-input').at(-1).values.mapping,[]);
  fs.writeFileSync(process.argv[4],JSON.stringify({saved,network,withPlacedPoints,beforeTransfer,afterTransfer,firstPointValues,namedPointScenarios}));
  network.basis_settings={
   eigen_hydamo:'D:/archief/eigen-waternet.gpkg',met_rijkswateren:true,
   brandlagen:{lagen:[{layer:'eigen_duikers'}]},dem_resampling:'bilinear',resolution_m:2,duiker_tolerance:0.25,
  };
  network.basis_inlets=true;
  win.openedRun={
   run:{...run("freshRun('new')"),basis:network.path,
    run_file:'D:/extern/run.toml',run_directory:'D:/extern',source:'D:/actueel-beheer.gpkg',wvSaved:false,
    scenarios:[{code:'zomer',calc:true,load:{type:'vast',mmd:8},factor:70}],
    points:[{id:'P0',original:'IN1',code:'IN1',x:200,y:500,klass:'inlaat',
     aansl:'',van:'',naar:'',vals:{zomer:{v:.4}}}],
   },
   when:'hervatten',
  };
  async function reopenRun(){
   run('go("home")');
   await allRuns();
   await pickRun('file');
  }
  run('go("home")');
  await allRuns();await pickRun('file');
  assert.ok($('#dlg').open);
  dialogButton('Doorgaan zonder bewaren').click();await settle();
  assert.equal(run('S.ifExists'),'analyse');
  expand('1');
  assert.match($('#body').textContent,/Eigen HyDAMO.*eigen-waternet.gpkg.*eigen_duikers.*bilinear/s);
  assert.equal(run('hasUnsavedRunChanges()'),false);
  assert.equal(run('S.run.wvSaved'),false);
const zi=run('S.run.scenarios.findIndex(s=>s.code==="zomer")');
const zinput=key=>$('[data-'+key+'="'+zi+'"]');
assert.equal(run('S.run.scenarios')[zi].load.mmd,8);
  assert.equal(run('S.run.points[0].vals.zomer.v'),.4);
  expand('2');
  assert.equal($('[data-calc]'),null);
  assert.equal($('[data-qfac]'),null);
  closeStep();
  expand('3B');
assert.ok(zinput("calc").checked);
assert.equal(zinput("qmmd").value,'8');
assert.equal(zinput("qfac"),null);
$('[data-load="'+zi+'"][value=kaart]').click();
assert.equal(zinput("qfac").value,'70');
$('[data-load="'+zi+'"][value=vast]').click();
zinput("calc").click();
assert.equal(run('S.run.scenarios')[zi].calc,false);
  expand('2');
  closeStep();
  expand('3B');
assert.equal(zinput("calc").checked,false);
zinput("calc").click();
  assert.match(step('3B').textContent,/nog te berekenen/);
  $('[data-act=script]').click();await settle();
  assert.equal($('#run-existing'),null);
  assert.doesNotMatch($('.run-check-items').textContent,/Afwateringseenheden/);


  const upstreamDraft=run("freshRun('new')");
  upstreamDraft.basis=network.path;
  upstreamDraft.analyses={upstream:true,upstreamTargets:'punten',goals:[{name:'Klik'}]};
  upstreamDraft.scenarios=[{code:'alles_open',available:true}];
  win.openedRun={run:upstreamDraft};
  await reopenRun();
  expand('3A');
  assert.match($('#body').textContent,/Oude kaartpunten/);
  assert.equal(run('S.run.analyses.sets.length'),0);
  closeStep();

  const brandDraft=run("freshRun('new')");
  assert.equal(brandDraft.brand.iso,10);
  brandDraft.brand.iso=7;
  brandDraft.settings.metRws=true;
  brandDraft.area.confirmed=run("areaSelection")(brandDraft.area);
  Object.assign(brandDraft.brand,{own:[
   {path:'D:/duikers.gpkg',layer:'eigen_duikers',value:-4,prio:2,on:true},
  ]});
  win.openedRun={run:brandDraft};
  await reopenRun();
  $('[data-open=brand]').click();
  assert.match($('#body').textContent,/eigen_duikers/);
  assert.equal($('#iso'),null);
  assert.doesNotMatch($('#body').textContent,/Verlaging geïsoleerde HyDAMO-waterlopen/);
  assert.equal(run("payload().run.brand.iso"),7);
  assert.equal($('[data-bval=o0]').value,'-4');
  assert.equal($('[data-act=pickbrand], [data-act=savebrand]'),null);
  assert(!$('#body').textContent.includes('TOML bekijken'));
  assert.equal(run('payload().run.brand.own[0].on'),true);
  $('[data-bon=o0]').click();
  assert.equal(run('payload().run.brand.iso'),7);
  assert.equal(run('payload().run.brand.own[0].on'),false);
  closeStep();
  $('[data-open=network]').click();
  assert.ok($('[data-setting=metRws]').checked);
  assert.equal(run('payload().production.extra_options.filter(o=>o.flag==="met-rijkswateren").length'),1);
  $('[data-setting=metRws]').click();
  assert.equal(run('payload().production.extra_options.filter(o=>o.flag==="met-rijkswateren").length'),0);
  run('go("home");S.selected="P0";S.run.wvSaved=false;S.run.wvOwned=true');
  const current=run('S.run');
  const unchanged=()=>{assert.equal(run('S.run'),current);assert.equal(run('S.selected'),'P0');};
  await allRuns();
  const beforeCancel=requests.length;
  await pickRun("new");
  assert.match($('#dlgbody').textContent,/Niet bewaarde wijzigingen/);
  dialogButton('Annuleren').click();
  unchanged();
  assert.equal(requests.length,beforeCancel);
  assert.equal(run('S.run.wvSaved'),false);

  win.savedRun={error:'Opslaan is mislukt.'};
  await allRuns();await pickRun('new');dialogButton('Bewaren en doorgaan').click();await settle();
  unchanged();
  assert.match($('#dlgbody').textContent,/Opslaan is mislukt/);
  dialogButton('Sluiten').click();
  assert.equal(requests.at(-1).action,'drainage-design-save-run');
  assert.equal(requests.at(-1).values.run.wvSaved,false);
  delete win.savedRun;
  const beforeSwitch=requests.length;
  await allRuns();await pickRun('new');dialogButton('Bewaren en doorgaan').click();await settle();
  assert.deepEqual(requests.slice(beforeSwitch).map(req=>req.action),['drainage-design-listed-runs','drainage-design-save-run']);
  assert.notEqual(run('S.run'),current);
  assert.equal(run('hasUnsavedRunChanges()'),false);

  run('S.run.network.source="eigen";S.run.area.mode="eigen";S.run.area.draw=[[100,200],[200,100]];S.run.wvSaved=false;render()');
  assert.ok($('[data-act=script]').disabled);
  run('go("script")');await settle();
  assert.ok($('#foot [data-act=start]').disabled && $('#foot [data-act=export]').disabled);
  closeStep();
  assert.equal($('#run-toolbar .acts [data-act=saverun]').textContent,'Opslaan');
  assert.ok($('[data-act=saverun]').disabled);
  typeLabel("concept");
  const beforeSave=requests.length;
  $('[data-act=saverun]').click();await settle();
  assert.equal(requests.length,beforeSave);
  $('[data-open=area]').click();
  $('[name=am][value=waterschap]').click();
  $('[data-act=wsdrop]').click();
  $('#authorities [data-code="38"]').click();await settle();
  closeStep();
  assert.ok(!$('[data-act=saverun]').disabled);
  $('[data-act=saverun]').click();await settle();
  assert.deepEqual(requests.slice(beforeSave).map(req=>req.action),['drainage-design-confirm-area','drainage-design-save-run']);
  const draftRequest=requests.at(-1).values;
  assert.equal(draftRequest.save_as,false);
  assert.equal(draftRequest.run.network.hydamo,null);
  assert.deepEqual(draftRequest.run.area.draw,[[100,200],[200,100]]);
  assert.equal(draftRequest.run.wvSaved,false);
  assert.equal(run('hasUnsavedRunChanges()'),false);

  win.openedRun={run:{...draftRequest.run,run_file:'D:/concept/run.toml',run_directory:'D:/concept',saved_at:'2026-12-13T10:30:00'}};
  await allRuns();
  await pickRun('draft');
  assert.equal(requests.at(-1).values.path,'D:/concept/run.toml');
  assert.equal(run('S.run.run_directory'),'D:/concept');
  assert.deepEqual(JSON.parse(run('JSON.stringify(S.run.area.draw)')),[[100,200],[200,100]]);
  assert.equal($('#run-path').title,'D:/concept');
  assert.ok($('[data-act=saverun]').disabled);
  assert.equal(run('hasUnsavedRunChanges()'),false);

  typeLabel('Nieuwe opzet met é');
  assert.ok($('[data-act=saverun]').disabled);
  assert.match($('#run-name-error').textContent,/maximaal 100/);
  typeLabel('Nieuwe_opzet');
  assert.ok($('[data-act=saverun]').classList.contains('dirty'));
  assert.ok(!$('[data-act=saverun]').disabled);
  $('[data-act=saverun]').click();await settle();
  assert.equal(requests.at(-1).action,'drainage-design-save-run');
  assert.equal(requests.at(-1).values.save_as,false);
  assert.equal(requests.at(-1).values.run.label,'Nieuwe_opzet');
  assert.equal(requests.at(-1).values.production.run_id,'Nieuwe_opzet');
  assert.equal($('#run-label').value,'Nieuwe_opzet');
  assert.ok($('[data-act=saverun]').disabled);
  win.openedRun={run:{...run("freshRun('new')"),name:'nieuw-id',run_file:'D:/concept/run.toml',run_directory:'D:/concept'}};
  await allRuns();
  await pickRun('file');
  assert.equal($('#run-label').value,'');
  assert.equal($('#run-label').placeholder,run('S.run.area.label'));
  assert.ok(!$('[data-act=saverun]').classList.contains('dirty'));
  assert.equal(run('hasUnsavedRunChanges()'),false);
  assert.equal($('[data-act=openfolder]'),null);
  assert.equal(run("S.run.run_directory"),"D:/concept");
  $('[data-open=area]').click();
  $('[name=am][value=eigen]').click();
  const outline=[[5.1,51.3],[5.3,51.3],[5.2,51.5]];
  const drawingMenu=$('#map #draw-actions');
  Object.defineProperties(drawingMenu,{offsetWidth:{value:174},offsetHeight:{value:48}});
  const drawingButtons=[...drawingMenu.querySelectorAll('button')];
  const checkDrawingTools=labels=>{
    assert.ok(!$('#draw-actions').hidden);
    assert.ok($('#drawbar').hidden);
    assert.equal($('.maptools #draw-actions'),null);
    assert.deepEqual(drawingButtons.map(button=>button.title),labels);
    assert.deepEqual(drawingButtons.map(button=>button.getAttribute('aria-label')),labels);
    assert.ok(drawingButtons.every(button=>button.querySelector('svg[aria-hidden=true]')));
  };
  assert.ok(drawingMenu.hidden);
  const pointEvent=(target,type,x,y)=>target.dispatchEvent(new win.MouseEvent(type,{bubbles:true,clientX:x,clientY:y}));
  const placeCorner=(x,y)=>{
    pointEvent($('#map'),'pointerdown',x,y);
    pointEvent($('#map'),'pointerup',x,y);
  };
  placeCorner(360,350);
  checkDrawingTools(['Punt terug','Polygoon sluiten','Opnieuw tekenen']);
  assert.deepEqual(drawingButtons.map(b=>b.disabled),[false,true,false]);
  const menuPosition=()=>[parseFloat(drawingMenu.style.left),parseFloat(drawingMenu.style.top)];
  const [left,top]=menuPosition();
  assert.ok(Math.abs(left+87-360)<1 && top+48<350);
  pointEvent($('#map'),'pointermove',140,140);
  assert.deepEqual(menuPosition(),[left,top]);
  const mapState=()=>run('JSON.stringify([M.c,M.z,M.drag,S.run.area.draw])');
  const beforeMenu=mapState(),icon=drawingButtons[0].querySelector('path');
  for(const type of ['pointerdown','pointermove','pointerup','dblclick']){
    pointEvent(icon,type,left+16,top+16);
  }
  icon.dispatchEvent(new win.WheelEvent('wheel',{deltaY:100,bubbles:true}));
  assert.equal(run('M.hover'),null);
  assert.equal(mapState(),beforeMenu);
  pointEvent(icon,'pointerdown',left+16,top+16);
  pointEvent($('#map'),'pointerup',200,200);
  assert.equal(mapState(),beforeMenu);
  placeCorner(1,1);
  assert.ok(menuPosition()[0]>=0 && menuPosition()[1]>1);
  placeCorner(799,699);
  assert.ok(menuPosition()[0]+174<=800 && menuPosition()[1]+48<699);
  drawingButtons[0].click();
  drawingButtons[0].click();
  assert.deepEqual(menuPosition(),[left,top]);
  run('zoomAt(M.z+1,400,350)');
  assert.ok(menuPosition()[0]<left);
  const zoomedLeft=menuPosition()[0],mapElement=$('#map');
  mapElement.setPointerCapture=()=>{};
  pointEvent(mapElement,'pointerdown',300,300);
  pointEvent(mapElement,'pointermove',350,300);
  pointEvent(mapElement,'pointerup',350,300);
  assert.ok(Math.abs(menuPosition()[0]-zoomedLeft-50)<1);
  Object.defineProperty(mapElement,'clientWidth',{configurable:true,value:500});
  win.dispatchEvent(new win.Event('resize'));
  assert.ok(Math.abs(menuPosition()[0]-zoomedLeft+100)<1);
  delete mapElement.clientWidth;
  win.dispatchEvent(new win.Event('resize'));
  drawingButtons[2].click();
  assert.ok(drawingMenu.hidden);
  $('[data-how=rechthoek]').click();
  assert.match($('#own-area').textContent,/sleep een rechthoek/);
  assert.match($('#drawbar').textContent,/Rechthoek/);
  $('[data-how=teken]').click();
  const drawPolygon=()=>{
    run('S.run.area.draw='+JSON.stringify(outline)+'.map(point=>ll2sch(...point));render()');
    assert.deepEqual(drawingButtons.map(b=>b.disabled),[false,false,false]);
    $('[data-act=drawclose]').click();
  };
  const confirmations=()=>requests.filter(x=>x.action==='drainage-design-confirm-area');
  drawPolygon();
  const closedPosition=menuPosition();
  checkDrawingTools(['Sluiting ongedaan maken','Polygoon sluiten','Opnieuw tekenen']);
  drawingButtons[0].click();
  assert.deepEqual(menuPosition(),closedPosition);
  checkDrawingTools(['Punt terug','Polygoon sluiten','Opnieuw tekenen']);
  assert.equal(run('S.run.area.closed'),false);
  drawingButtons[0].click();
  assert.equal(run('S.run.area.draw.length'),2);
  assert.ok(drawingButtons[1].disabled);
  drawingButtons[2].click();
  assert.equal(run('S.run.area.draw.length'),0);
  drawPolygon();
  assert.equal($('[data-act=drawsave]'),null);
  const confirmed=confirmations().length;
  closeStep();await settle();
  assert.equal(confirmations().length,confirmed);
  assert.deepEqual(confirmations().at(-1).values.drawing,outline);
  assert.equal(run('areaConfirmed(S.run)'),true);
  assert.equal(run('pendingRunFiles(S.run).drawing'),true);
  assert.ok($('#draw-actions').hidden);
  $('[data-act=script]').click();await settle();
  win.exportedRun={cancelled:true};
  $('[data-act=export]').click();await settle();
  assert.equal($('#dlg').open,false);
  delete win.exportedRun;
  $('[data-act=export]').click();await settle();
  assert.equal(confirmations().length,confirmed,'Export uses the validated area');
  assert.match($('#dlgbody').textContent,/Runscript geëxporteerd.*export.ps1/s);
  assert.equal(run('S.run.run_file'),'D:/concept/run.toml');
  assert.equal(run('hasUnsavedRunChanges()'),true);
  dialogButton('Sluiten').click();
  closeStep();
  await allRuns();await pickRun('new');
  dialogButton('Doorgaan zonder bewaren').click();await settle();
  typeLabel('driehoek');
  $('#step-1 [data-open=area]').click();
  $('[name=am][value=eigen]').click();
  drawPolygon();
  await settle();
  assert.ok(run("areaConfirmed(S.run)"));
  run('S.run.area.draw[0][0]+=1;render()');
  assert.equal(run('areaConfirmed(S.run)'),false);
  assert.ok($('[data-act=saverun]').disabled);
  $('[data-open=area]').click();
  await settle();
  $('[data-act=script]').click();await settle();
  const beforeStart=requests.length;
  $('[data-act=start]').click();await settle();
  const writes=requests.slice(beforeStart).filter(x=>x.action!=='drainage-design-preview');
  assert.deepEqual(writes.map(x=>x.action),['drainage-design-start-run']);
  assert.equal(writes[0].values.area_confirmed,true);
  assert.equal(writes[0].values.drawing.length,3);
  assert.equal(run('S.run.area.file'),'D:/concept/gebied-123.gpkg');
  assert.equal(run('S.run.run_file'),'D:/concept/run.toml');
  assert.equal(run('hasUnsavedRunChanges()'),false);
  assert.equal(requests.some(x=>x.action==='draw_save'),false);

  closeStep();
  await allRuns();
  await pickRun('basis:D:/basis');
  assert.equal(step("1").getAttribute("aria-expanded"),"false");
  assert.equal($('#step-1'),null);
  step("1").click();
  assert.equal($('#step-1 [data-open=area]'),null);
  assert.equal($('#step-1 [name=basis-mode], #step-1 [data-act=pickbasis]'),null);
  assert.ok($('#step-1 .model-details'));
  run('S.run.basisError="Het model ontbreekt";render()');
  assert.ok($('#step-1 [data-act=pickbasis]'));
  run('delete S.run.basisError;render()');
  assert.equal($('#step-1 [data-act=pickbasis]'),null);
  assert.equal(run('S.run.basis'),network.path);
  assert.equal(run('S.run.run_file'),'D:/basis/run.toml');
  await allRuns();
  await pickRun('new');
  assert.equal($('#step-1 [type=radio]'),null);
  assert.doesNotMatch($('#step-1').textContent,/Basis voor deze run/);
  assert.equal($('#step-1 [data-act=pickbasis]'),null);
  assert.equal(run('S.run.basis'),undefined);
  assert.equal(run('S.run.run_file'),undefined);
  assert.ok(!$('#step-1 [data-open=area]').disabled);
  console.log('WV-1/2/3, OV-1/2 en KP-1/2/3/4/5/6 met 4.002 segmenten.');
 }finally{win.close();}
}
