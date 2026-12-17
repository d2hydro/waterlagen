/* Gebruik de kaart en formulieren met de lokale Waterlagen-run. */
let defaults;
let regionKey = "";
let rectangleVersion = 0;
const minValue = values => values.reduce((a,b) => Math.min(a,b),Infinity);
const maxValue = values => values.reduce((a,b) => Math.max(a,b),-Infinity);

async function call(action, values = {}, signal) {
  const res = await fetch("api/"+action,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(values),signal});
  const data = await res.json();
  if (!res.ok) throw Error(data.error || "Opdracht mislukt.");
  return data;
}
const command = (action,values,signal) => call("drainage-design-"+action,values,signal);
const choose = kind => command("choose",{kind});
function attempt(fn) {
  return async (...args) => {
    try { return await fn(...args); }
    catch (error) { dialog("<h2>Controleer de invoer</h2><p>"+esc(error.message)+"</p>",[["Sluiten","primary"]]); }
  };
}
function authorityNames(codes) {
  return codes.map(c=>defaults?.authorities.features.find(f=>f.properties.code===c)?.properties.name || c).join(", ");
}
function authorityChoices(codes){
  const options=defaults.authorities.features.map(f=>f.properties).sort((a,b)=>a.name.localeCompare(b.name,"nl"));
  return `<input type="search" id="authority-search" placeholder="Zoek een waterschap" aria-label="Zoek een waterschap">
    <div class="ddlist" id="authorities" role="group" aria-label="Waterschappen">
    ${options.map(({code,name})=>`<label class="chk"><input type="checkbox" data-code="${esc(code)}" ${codes.includes(code)?"checked":""}> ${esc(name)}</label>`).join("")}</div>`;
}
function toggleAuthority(code){
  const area=S.run.area;
  area.codes=area.codes.includes(code)?area.codes.filter(c=>c!==code):[...area.codes,code];
  areaLabel();
  render();
}
ACT.wsdrop=()=>{S.wsDrop=!S.wsDrop;render();$("authority-search")?.focus();};
ACT.cleararea=()=>{Object.assign(S.run.area,{file:null,layers:[],layer:""});areaLabel();render();};
ACT.clearhydamo=()=>{sourcePreviews.delete(S.run.network);S.run.network.hydamo=null;render();};
function pathFor(geometry) {
  if(!geometry)return "";
  const rings=geometry.type==="Polygon"?geometry.coordinates:geometry.coordinates.flat();
  return rings.map(r=>pathLine(r)+"Z").join(" ");
}
function pathLine(line) {
  return line.map(([lon,lat],i)=>(i?"L":"M")+ll2sch(lon,lat).map(x=>x.toFixed(5)).join(",")).join(" ");
}
async function refreshArea({redraw=true}={}) {
  const run=S.run, a=run?.area;
  if(!a || !defaults)return;
  if(run.basis){
    AREA=pathFor(run.basisCoverage);
    areaPreview=null;
    if(redraw)drawMap();
    return;
  }
  const key=JSON.stringify([a.mode,a.codes,a.how,a.file,a.layer,a.bounds]);
  if(key===regionKey)return;
  regionKey=key;
  const features=a.mode==="nl"?[defaults.country].filter(Boolean):a.mode==="waterschap"?
    defaults.authorities.features.filter(f=>a.codes.includes(f.properties.code)):[];
  AREA=features.map(f=>pathFor(f.geometry)).join(" ");
  if(AREA)M.fitted=false;
  areaPreview=null;
  try {
    let feature;
    if(a.mode==="eigen"&&a.how==="bestand"&&a.file) feature=(await call("polygon_layer",{path:a.file,layer:a.layer})).feature;
    if(a.mode==="eigen"&&a.how==="rechthoek") feature=(await call("bounds",{bounds:Object.values(a.bounds)})).feature;
    if(run!==S.run||key!==regionKey)return;
    if(feature){
      const pts=feature.geometry.coordinates.flat(feature.geometry.type==="Polygon"?1:2).map(p=>ll2sch(...p));
      const xs=pts.map(p=>p[0]),ys=pts.map(p=>p[1]);
      areaPreview={geometry:feature.geometry,path:pathFor(feature.geometry),extent:[[minValue(xs),minValue(ys)],[maxValue(xs),maxValue(ys)]]};
      if(a.how==="bestand"&&S.view==="area"&&xs.length)return fitBox(xs,ys,0);
    }
    drawMap();
  } catch(e){if(key===regionKey)toast(e.message);}
}
function updateRectangle(a,b) { S.pendingRectangle=[sch2ll(...a),sch2ll(...b)];areaPreview={extent:[[Math.min(a[0],b[0]),Math.min(a[1],b[1])],[Math.max(a[0],b[0]),Math.max(a[1],b[1])]]};drawMap(); }
$("map").addEventListener("pointerup",attempt(async()=>{
  if(!S.pendingRectangle)return;
  const corners=S.pendingRectangle;S.pendingRectangle=null;
  const version=++rectangleVersion;
  const data=await command("rectangle",{corners});
  if(version===rectangleVersion){S.run.area.bounds=data.bounds;areaLabel();render();}
}));
function lineBounds(line) {
  const x=line.map(p=>p[0]),y=line.map(p=>p[1]);
  return [minValue(x),minValue(y),maxValue(x),maxValue(y)];
}
function mapBounds() {
  const [west,north]=ps(0,0),[east,south]=ps(M.w,M.h);
  return {west,north,east,south};
}
function visibleLines(bounds = mapBounds()) {
  const [west,north]=sch2ll(bounds.west,bounds.north),[east,south]=sch2ll(bounds.east,bounds.south);
  return LINES.filter(l=>l.box[0]<=east && l.box[2]>=west && l.box[1]<=north && l.box[3]>=south);
}
function waterwayLabel(properties) {
  const guid = /^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?$/i;
  const code = [properties.code, properties.naam].find(value=>value && !guid.test(value));
  const rawCategory=String(properties.categorieoppervlaktewater ?? properties.categorieoppwaterlichaam ?? "").toLowerCase();
  const category=({1:"primair",2:"secundair",3:"tertiair"})[rawCategory]||
    (["primair","secundair","tertiair"].includes(rawCategory)?rawCategory:"");
  const sourceCode=String(properties.bron_id||"").split(".").pop();
  return [code || "Waterloop "+(/^\d+$/.test(sourceCode)?sourceCode:properties.segment_id), category].filter(Boolean).join(" · ");
}
let LINES_BY_KEY=new Map();
function readNetwork(data) {
  const rows=Array.isArray(data.lines)?data.lines:data.lines.features.map(({geometry,properties:p})=>
    [p.bron_id,p.segment_id,p.code,p.naam,p.categorieoppervlaktewater,
      p.categorieoppwaterlichaam,p.ambigu_begin,p.ambigu_einde,geometry?.coordinates]);
  const lines=rows.flatMap(([source,segment,code,name,category,legacyCategory,begin,end,coordinates],key)=>{
    if(!coordinates?.length)return [];
    const parts=Array.isArray(coordinates[0]?.[0])?coordinates:[coordinates];
    const projected=parts.map(part=>part.map(xy=>ll2sch(...xy)));
    const label=waterwayLabel({bron_id:source,segment_id:segment,code,naam:name,
      categorieoppervlaktewater:category,categorieoppwaterlichaam:legacyCategory});
    return [{
      key,source:source||"",label,segment,ambiguous:{begin,einde:end},
      parts:projected,box:lineBounds(parts.flat()),begin:projected[0][0],einde:projected.at(-1).at(-1),
    }];
  });
  const works=data.works.map(([kind,code,lon,lat,classification])=>[kind,...ll2sch(lon,lat),classification]);
  return {lines,works,codes:data.works.map(v=>v[1]),calculated_at:data.calculated_at||data.saved_at};
}
function applyNetwork(network) {
  LINES=network.lines;
  LINES_BY_KEY=new Map(LINES.map(line=>[line.key,line]));
  WORKS=network.works;
  WCODE=network.codes;
  WORK_BY_CODE.clear();
  WCODE.forEach((code,i)=>WORK_BY_CODE.set(code,WORKS[i]));
}
const loadingBasis=new WeakSet();
let lastModelMap;
async function openRun(item,{deferNetwork=false}={}){
  const d=await command("open-run",item?{path:item.path,defer_results:true,defer_network:deferNetwork}:{});
  if(d.cancelled)return;
  const {removedPointHistory=[],...stored}=d.run;
  const initial=freshRun("new"), r={...initial,...stored};
  for(const key of ["area","network","brand","settings","analyses","discharge"]){
    r[key]={...initial[key],...stored[key]};
  }
  r.discharge.zip=false;
  const savedAhn=(d.production?.extra_options||r.importedOptions||[])
    .find(option=>option.layer==="afwateringseenheden"&&option.flag==="ahn-version");
  if(savedAhn)r.settings.ahn=String(savedAhn.value);
  const savedDistance=(d.production?.extra_options||r.importedOptions||[])
    .find(option=>option.layer==="afwateringseenheden"&&option.flag==="waterloop-snapafstand");
  if(savedDistance)r.settings.snapafstand=String(savedDistance.value);
  if(r.discharge.replay?.length){
    r.reopenWarning="Herhaal gearchiveerde afvoerkaarten in de terminal met afvoerkaart --opnieuw.";
    delete r.discharge.replay;
  }
  r.basis??=d.completed_basis;
  if(d.basis_progress){
    r.status=d.basis_progress.status;
    r.error=d.basis_progress.error;
  }
  r.scenarios=allScenarios(r.scenarios);
  if(!stored.analyses?.sets){
    const old=r.analyses;
    r.analyses={sets:[]};
    if(old.upstream){
      if(old.upstreamTargets==="punten"){
        r.analyses.legacyGoals=true;
        r.reopenWarning=[r.reopenWarning,"Oude kaartpunten kunnen niet worden gebruikt. Kies een puntenlaag uit een GeoPackage en bereken opnieuw."].filter(Boolean).join(" ");
      }else{
        const path=old.upstreamTargets==="alle-stuwen"?null:old.upstreamTargets;
        const set={scenario:old.scenario||null,source:path?"puntenbestand":"alle-stuwen",
          path,layer:old.goalLayer||null,withLines:!!old.withLines,withSub:!!old.withSub,id:newRunId()};
        set.name=suggestSetName(set,[]);
        r.analyses.sets.push(set);
      }
    }
  }
  if(d.legacy_location&&stored.area?.mode&&!r.area.confirmed&&!r.basis){
    r.reopenWarning=[r.reopenWarning,"Controleer en bevestig het gebied opnieuw."].filter(Boolean).join(" ");
  }
  for(const entry of [...r.analyses.sets,...r.points,...r.groups])entry.id=String(entry.id??newRunId());
  let network;
  const remembered=!d.deferred_model_validation&&lastModelMap?.digest===r.basis_sha256&&
    lastModelMap?.path===r.basis?lastModelMap:null;
  const loadMapLater=d.deferred_network&&!r.basisError&&!remembered;
  if(loadMapLater){
    loadingBasis.add(r);
    r.status="voltooid";
  }
  if(r.basis&&!d.missing_basis_directory&&!loadMapLater){
    try{
      if(!$("startup").hidden)$("startup-detail").textContent="Waterlopen en kunstwerken laden…";
      network=readCompletedBasis(r,remembered?.data||await command("network",{
        path:r.basis,standalone:true,compact:true,sha256:r.basis_sha256,
      }));
    }catch(error){
      r.basisError="Het afwateringsmodel kon niet worden geladen. "+error.message;
    }
  }
  clearRun();
  S.calculatedAt=d.calculated_at||d.basis_progress?.calculated_at||item?.calculated_at||network?.calculated_at;
  S.missingBasisPath=d.missing_basis_directory;
  S.importedFrom=d.imported_from||null;
  S.importedAreaKey=d.imported_area_key;
  S.importedSelection=areaSelection(r.area);
  if(S.missingBasisPath)S.step="1";
  if(S.importedFrom){
    // Oude labels mogen spaties bevatten. Valideer de zichtbare naam vóór opslag.
    r.name=r.label||r.name;
    r.label=r.name;
    S.step="1";
    if(r.area.how==="teken"&&r.area.closed)r.area.saved=false;
  }
  S.createdAt=null;S.run=r;S.ifExists=r.basis?"analyse":d.when||"hervatten";
  S.analysisProgress=d.analysis_progress;
  S.basisStop=d.basis_progress;
  S.basisSourceRemoved=Boolean(d.basis_source_removed);
  if(removedPointHistory.length)removedPoints.set(r,removedPointHistory);
  if(network)applyNetwork(network);
  else if(!r.basis)areaLabel();
  $("stored-runs").hidden=true;
  await refreshArea({redraw:false});rememberRunSetup();
  migrateSupplyPoints(r);
  go("home");
  if(loadMapLater)loadOpenedNetwork(r);
  if(r.status==="bezig")watchBasis(r);
  if(S.analysisProgress?.status==="bezig")watchAnalyses(r,S.analysisProgress.revisie);
  if(!loadMapLater&&S.analysisProgress?.status==="controleren")checkOpenedResults(r);
}

async function loadOpenedNetwork(run){
  let data;
  try{
    data=await command("network",{path:run.basis,standalone:true,compact:true,reopen:true,sha256:run.basis_sha256});
  }catch(error){
    if(S.run!==run)return;
    run.basisError="Het afwateringsmodel kon niet worden geladen. "+error.message;
  }
  if(S.run!==run)return;
  loadingBasis.delete(run);
  if(data){
    const clean=!hasUnsavedRunChanges();
    applyNetwork(readCompletedBasis(run,data));
    S.calculatedAt ||= data.calculated_at || data.saved_at;
    if(clean)rememberRunSetup();
    void refreshArea({redraw:false});
  }
  if(S.view==="home"||!data)render();
  else{
    updateRunToolbar(run);
    drawMap();
  }
  if(S.analysisProgress?.status==="controleren")checkOpenedResults(run);
}

async function checkOpenedResults(run){
  const pending=S.analysisProgress, path=run.run_file;
  let progress;
  try{
    progress=await command("analysis-progress",{path});
  }catch(error){
    progress={status:"mislukt",fout:"Eerdere resultaten controleren is mislukt. "+error.message};
  }
  // Een volgende run, opslag of nieuwe analyse heeft inmiddels eigen resultaten.
  if(S.run!==run||run.run_file!==path||S.analysisProgress!==pending)return;
  S.analysisProgress=progress;
  if(progress.status==="bezig")watchAnalyses(run,progress.revisie);
  refreshResultStatus(run);
  if(S.view==="home")refreshPointReview(run);
}
function clearRun() {
  closeRunMenu();
  Object.assign(S,{waterMenu:null,waterTab:"pt",moreDis:false,moreBrand:false,moreNet:false,wsDrop:false,urlOpen:false,calculatedAt:null});
  checkingArea=null;
  S.importedFrom=null;
  S.copyOf=null;
  S.missingBasisPath=null;
  S.basisSourceRemoved=false;
  S.step=undefined;S.modelChecks=null;S.areaBefore=null;
  S.analysisProgress=null;S.analysisWatch=null;S.basisStop=null;
  M.fitted=false;AREA="";areaPreview=null;regionKey="";
  applyNetwork({lines:[],works:[],codes:[]});
  Object.assign(S,{selected:null,scen:null,mapScen:null,dischargeMapScen:null,group:null,areaSet:null,listSelection:null,
    listType:"",listReview:false,listSort:null,listQuery:"",listReturn:false});
}
function closeRunMenu(){
  const chooser=$("stored-runs");
  if(!chooser.classList.contains("switcher"))return;
  chooser.hidden=true;
  $("switch-run").setAttribute("aria-expanded","false");
  $("run-list").replaceChildren();
}
function placeRunMenu(){
  const panel=$("panel").getBoundingClientRect();
  const button=$("switch-run").getBoundingClientRect();
  const menu=$("stored-runs");
  menu.style.setProperty("--menu-y",button.bottom-panel.top+6+"px");
  menu.style.setProperty("--menu-x",Math.max(12,Math.min(button.left-panel.left,panel.width-452))+"px");
}
window.addEventListener("resize",()=>{if(!$("stored-runs").hidden&&S.run)placeRunMenu();});
ACT.runs=()=>{
  const chooser=$("stored-runs"),button=$("switch-run");
  if(!chooser.hidden){closeRunMenu();return;}
  placeRunMenu();
  chooser.classList.add("switcher");
  chooser.classList.remove("empty");
  chooser.hidden=false;
  button.setAttribute("aria-expanded","true");
  showStoredRuns($("run-list"));
};
document.addEventListener("keydown",event=>{
  if($("dlg").open||$("switch-run").getAttribute("aria-expanded")!=="true")return;
  if(event.key==="Escape"){
    event.preventDefault();
    closeRunMenu();
    $("switch-run").focus();
  }else if(event.key==="ArrowDown"&&event.target===$("switch-run")){
    event.preventDefault();
    $("run-list").querySelector(".stored-run:not([hidden])")?.focus();
  }
});
function closeOutside(event){
  if(!event.target.closest("#stored-runs,#switch-run,#dlg:has(.run-delete-confirm)"))closeRunMenu();
}
document.addEventListener("pointerdown",closeOutside);
document.addEventListener("focusin",closeOutside);
const newRun=ACT.new;
ACT.new=()=>changeRun(()=>{
  clearRun();
  $("stored-runs").hidden=true;
  newRun();
  refreshArea();
});
function forkBasis(run){
  const {basis,basisSettings,basisCoverage,basisError,basis_source_name,basis_local,basis_scope,basis_sha256,previous_model_sha256,hasBasisInlets,run_file,run_directory,saved_at,reopenWarning,error,...input}=run;
  const draft=JSON.parse(JSON.stringify(input));
  draft.name="";
  draft.label="";
  delete draft.name_locked;
  delete draft.draft_revision;
  draft.status="gewijzigd";
  draft.wvOwned=false;
  delete draft.area.confirmed;
  const history=removedPoints.get(run);
  if(history?.length)removedPoints.set(draft,JSON.parse(JSON.stringify(history)));
  return draft;
}
ACT.copyrun=attempt(async()=>{
  const run=S.run;
  if(!canUseBasis(run)||run.basis_source_name||S.saving)return;
  const {runs}=await command("listed-runs",{summary:true});
  if(S.run!==run)return;
  const draft=forkBasis(run);
  const from=run.label||run.name;
  const stem=from.replace(/[^a-z0-9_-]+/gi,"_").replace(/^[-_]+/,"")||"run";
  if(draft.area.how==="teken"&&draft.area.closed)draft.area.saved=false;
  if(areaValid(draft.area))draft.area.confirmed=areaSelection(draft.area);
  delete draft.outputRoot;
  if(run.wvOwned){
    draft.source=null;
    draft.wvSaved=!(draft.points.length||draft.groups.length);
  }
  clearRun();
  Object.assign(S,{run:draft,copyOf:from,step:"1",runChoices:runs||[],
    importedSelection:areaSelection(draft.area),importedAreaKey:run.basis_scope,
    createdAt:new Date().toISOString(),ifExists:"hervatten"});
  areaLabel();
  let number=2;
  do{
    const suffix="_"+number++;
    draft.label=draft.name=stem.slice(0,100-suffix.length)+suffix;
  }while(duplicateRunName(draft.name));
  go("home");
  $("rename-run").click();
  await refreshArea();
});
ACT.copybasis=attempt(()=>{
  const path=S.run.basis;
  return copyRunPath(document.querySelector('[data-act="copybasis"]'),/\.gpkg$/i.test(path)?parentDirectory(path):path);
});
ACT.recalculate=()=>{
  const run=S.run;
  const draft=forkBasis(run);
  const existing=run.name_locked;
  const source=S.importedFrom;
  if(!existing){
    for(const key of ["name","label","run_directory","run_file","draft_revision","saved_at"]){
      if(key in run)draft[key]=run[key];
    }
  }
  draft.status="nieuw";
  clearRun();
  Object.assign(S,{run:draft,importedFrom:source,createdAt:new Date().toISOString(),ifExists:"hervatten"});
  areaLabel();
  refreshArea();
  go("home");
};
ACT.detachbasis=()=>{
  const run=S.run;
  dialog("<h2>Model loskoppelen?</h2><p>Je gaat verder in een nieuwe run met de huidige invoer. Het modelbestand blijft behouden. Kies het gebied opnieuw.</p>",[
    ["Annuleren",""],
    ["Doorgaan met een nieuwe run","primary",()=>{
      const draft=forkBasis(run);
      clearRun();
      Object.assign(S,{run:draft,createdAt:new Date().toISOString(),ifExists:"hervatten"});
      areaLabel();
      refreshArea();
      go("home");
    }],
  ]);
};
ACT.pickbasis=attempt(async()=>{
  const run=S.run;
  const checkedInput=modelReviewInput();
  const review=inputData();
  const data=await command("basis",{standalone:true,review});
  if(data.cancelled||run!==S.run)return;
  const same=run.basis_sha256?run.basis_sha256===data.sha256:run.basis===data.path;
  const useModel=async draft=>{
    const progress=draft===run?S.analysisProgress:null;
    const source=draft===run?S.importedFrom:null;
    draft.basis_local=Boolean(draft.basis_local&&draft.run_directory===data.model_directory);
    if(!draft.basis_local)draft.basis_source_name=data.basis_source_name;
    const network=readCompletedBasis(draft,data);
    clearRun();
    Object.assign(S,{run:draft,importedFrom:source,ifExists:"analyse",analysisProgress:progress,calculatedAt:data.calculated_at||data.saved_at});
    rememberModelChecks(data.model_checks,checkedInput);
    applyNetwork(network);
    await refreshArea();
    go("home");
  };
  if(!same&&(run.basis||run.run_file)){
    dialog("<h2>Nieuw afwateringsmodel</h2><p>De inhoud van dit model wijkt af. Gebruik het model in een nieuwe run. De eerdere run blijft beschikbaar.</p>",[
      ["Annuleren",""],
      ["Doorgaan met een nieuwe run","primary",attempt(()=>useModel(forkBasis(run)))],
    ]);
  }else await useModel(run);
});
function readCompletedBasis(run,data){
  run.status="voltooid";
  delete run.basisError;
  run.basis=data.path||run.basis;
  run.basis_sha256=data.sha256||run.basis_sha256;
  run.previous_model_sha256=data.previous_model_sha256||run.previous_model_sha256;
  run.basis_scope=data.scope||run.basis_scope;
  run.basisCoverage=data.coverage;
  run.basisSettings=data.basis_settings||{};
  run.area.label=data.area_name||data.scope||"Gebied van het model";
  run.hasBasisInlets=Boolean(data.basis_inlets);
  const codes=run.basisSettings.waterbeheercode;
  if(codes){
    run.area.codes=String(codes).split(",");
  }else if(!run.basis_source_name&&!run.run_file){
    run.area.codes=[];
  }
  if(lastModelMap?.data===data)return lastModelMap.network;
  const network=readNetwork(data);
  // Bewaar de bruikbare kaart en metadata. De JSON met brongeometrie kan weg.
  const {lines,works,...metadata}=data;
  lastModelMap=data.sha256?{path:run.basis,digest:data.sha256,data:metadata,network}:null;
  return network;
}
function modelReviewInput(){
  const {points,groups,scenarios,analyses}=S.run;
  return JSON.stringify([points,groups,scenarios,analyses]);
}
function rememberModelChecks(checks,input){
  if(checks)S.modelChecks={input,checks};
}
function currentModelChecks(){
  if(!S.modelChecks||S.modelChecks.input!==modelReviewInput()){
    // Runnen controleert de gewijzigde invoer opnieuw voordat de gebruiker start.
    return {};
  }
  return S.modelChecks.checks;
}
function watchBasis(run){
  const path=run.run_file;
  const setup=()=>JSON.stringify([productionOptions(run),run.brand]);
  const started=setup();
  const watch={};
  S.basisWatch=watch;
  const active=()=>S.basisWatch===watch&&S.run===run&&!run.basis&&run.run_file===path;
  async function check(){
    if(!active())return;
    try{
      const progress=await command("basis-progress",{path});
      if(!active())return;
      if(["onderbroken","mislukt","gewijzigd"].includes(progress.status)){
        const clean=!hasUnsavedRunChanges();
        S.basisStop=progress;
        Object.assign(run,{status:progress.status,error:progress.error,name_locked:false});
        if(clean)rememberRunSetup();
        render();
        return;
      }
      if(progress.status==="voltooid"){
        const checkedInput=modelReviewInput();
        let data;
        try{
          data=await command("network",{path:progress.path,standalone:true,review:inputData()});
        }catch(error){
          if(!active())return;
          const clean=!hasUnsavedRunChanges();
          Object.assign(run,{status:"mislukt",error:error.message});
          S.basisStop={status:"mislukt",error:error.message};
          if(clean)rememberRunSetup();
          render();
          return;
        }
        if(!active())return;
        const clean=!hasUnsavedRunChanges();
        if(setup()===started){
          S.calculatedAt=progress.calculated_at||data.saved_at;
          S.step=null;
          run.basis_local=true;
          run.name_locked=true;
          const network=readCompletedBasis(run,data);
          S.ifExists="analyse";
          rememberModelChecks(data.model_checks,checkedInput);
          applyNetwork(network);
          M.fitted=false;
          await refreshArea();
        }else run.status="gewijzigd";
        if(clean)rememberRunSetup();
        go("home");
        return;
      }
    }catch{
      // De productiemap kan tijdens het schrijven tijdelijk onleesbaar zijn.
    }
    if(active())setTimeout(check,2500);
  }
  setTimeout(check,1500);
}
function watchAnalyses(run,revision){
  const path=run.run_file, watch={};
  S.analysisWatch=watch;
  S.analysisProgress={...S.analysisProgress,status:"bezig"};
  const active=()=>S.analysisWatch===watch&&S.run===run&&run.run_file===path;
  async function check(){
    if(!active())return;
    try{
      const progress=await command("analysis-progress",{path,poll:true});
      if(!active())return;
      if(progress.revisie===revision){
        S.analysisProgress=progress;
        if(progress.status!=="bezig"){render();return;}
      }
    }catch{
      // Het statusbestand kan tijdens het opstarten nog ontbreken.
    }
    if(active())setTimeout(check,1500);
  }
  setTimeout(check,1000);
}
// Houd de bronkeuze in de run en de tijdelijke uitsnede uitsluitend op de kaart.
function previewAreas(run){
  if(run.basis&&run.basisCoverage)return [run.basisCoverage];
  const area=run.area;
  if(area.mode==="waterschap"){
    return defaults.authorities.features.filter(f=>area.codes.includes(f.properties.code)).map(f=>f.geometry);
  }
  if(area.mode==="nl")return defaults.country?[defaults.country.geometry]:[];
  if(area.how==="teken"&&area.closed){
    const ring=area.draw.map(point=>sch2ll(...point));
    if(ring.length>=3)return [{type:"Polygon",coordinates:[[...ring,ring[0]]]}];
  }
  return areaPreview?.geometry?[areaPreview.geometry]:[];
}
function previewWindow(){
  const {west,north,east,south}=mapBounds();
  const [x0,y0]=sch2ll(west,south),[x1,y1]=sch2ll(east,north);
  return [x0,y0,x1,y1];
}
function mapQuery(fit=false){
  const areas=previewAreas(S.run);
  return {areas,window:fit&&areas.length?null:previewWindow()};
}
function previewKey(){
  return JSON.stringify([areaSelection(S.run.area), S.run.basis, Boolean(areaPreview?.geometry),previewWindow()]);
}
let lastPreviewRun=null,lastPreviewKey="",previewTimer;
function refreshMapSources(run,targets){
  const raster=run&&selectedRaster(run);
  if(!run||!raster&&!["network","brand","upstream"].includes(S.view)){
    lastPreviewKey="";
    clearTimeout(previewTimer);
    return;
  }
  const key=previewKey();
  const area=areaSelection(run.area);
  const scope=JSON.stringify([key,S.view,raster?.path]);
  if(run===lastPreviewRun&&scope===lastPreviewKey)return;
  lastPreviewRun=run;
  lastPreviewKey=scope;
  clearTimeout(previewTimer);
  // Wis oude kaartgegevens direct, ook als de vorige aanvraag nog loopt.
  for(const entry of [run.network.extraGoals,...targets]){
    if(entry&&areaGoalPreviews.get(entry)?.area!==area)areaGoalPreviews.delete(entry);
  }
  if(sourcePreviews.get(run.network)?.area!==area)sourcePreviews.delete(run.network);
  for(const layer of run.brand.own){
    if(brandPreviews.get(layer)?.area!==area)brandPreviews.delete(layer);
  }
  if(raster&&raster.area!==area)delete raster.png;
  previewTimer=setTimeout(()=>{
    if(run!==S.run||scope!==lastPreviewKey||key!==previewKey())return;
    const source=sourceForMap(run);
    if(source)showSourceNetwork(source);
    if(S.view==="network")restoreExtraGoals(run.network.extraGoals);
    if(S.view==="brand")run.brand.own.forEach(layer=>showBrandLayer(layer));
    if(S.view==="upstream")targets.forEach(set=>loadGoalPreview(set,"area-goal-layer"));
    if(raster&&raster===selectedRaster(run)&&raster.key!==key)loadRasterPreview(run,raster,false);
  },160);
}
const sourcePreviews=new WeakMap();
function sourceForMap(run){
  const n=run?.network;
  return !run?.basis&&["network","brand"].includes(S.view)&&n?.source==="eigen"&&n.hydamo?n:null;
}
// Projecteer lijnen en ringen één keer. Bij zoomen verandert alleen de transformatie.
function previewPaths({coordinates,lengths,polygon}){
  let index=0;
  const parts=lengths.map(length=>{
    const points=coordinates.slice(index,index+length);
    index+=length;
    const box=lineBounds(points.map(([lon,lat])=>ll2sch(lon,lat)));
    const path="M"+points.map(([lon,lat])=>ll2w(lon,lat,16).map(n=>n.toFixed(2)).join(",")).join("L")+(polygon?"Z":"");
    return {path,box,polygon};
  });
  return parts;
}
function previewTransform(){
  const [x,y]=ll2w(...M.c,M.z);
  return "translate("+(M.w/2-x)+" "+(M.h/2-y)+") scale("+2**(M.z-16)+")";
}
function showSourceNetwork(network,zoom=false){
  const key=previewKey(), area=areaSelection(S.run.area);
  const old=sourcePreviews.get(network);
  if(old?.path===network.hydamo&&old.key===key&&!zoom)return;
  const state={path:network.hydamo,works:[],key,area};
  sourcePreviews.set(network,state);
  const current=()=>network===sourceForMap(S.run)&&sourcePreviews.get(network)===state;
  command("hydamo-preview",{path:state.path,...mapQuery(zoom)}).then(data=>{
    if(sourcePreviews.get(network)!==state||!S.run||key!==previewKey())return;
    const parts=previewPaths(data);
    state.pathData=parts.map(part=>part.path).join("");
    state.count=parts.length;
    if(!current())return;
    if(zoom&&parts.length&&S.view==="network")zoomPreview(parts);
    else drawMap();
  }).catch(error=>{
    state.error=error.message;
    if(current())drawMap();
  });
}
function loadSourceWorks(source){
  if(source.worksRequested)return;
  source.worksRequested=true;
  command("hydamo-preview",{path:source.path,works_only:true,...mapQuery()}).then(data=>{
    source.works=data.works.map(([kind,lon,lat])=>[kind,...ll2sch(lon,lat)]);
  }).catch(error=>{
    source.error=error.message;
  }).finally(()=>{
    if(source===sourcePreviews.get(sourceForMap(S.run)))drawMap();
  });
}
function drawSourceNetwork(svg,source,bounds,scale){
  if(!source?.pathData)return;
  if($("lyLines").checked){
    svg.push(`<path class="hydamo-preview" transform="${previewTransform()}" vector-effect="non-scaling-stroke" d="${source.pathData}" stroke="#087ca9" stroke-width="1.8" fill="none" pointer-events="none"/>`);
  }
  if($("lyWorks").checked&&M.z>=MIN_WORKS_ZOOM){
    loadSourceWorks(source);
    for(const [kind,x,y] of source.works){
      if(x<bounds.west||x>bounds.east||y<bounds.north||y>bounds.south)continue;
      svg.push(structureMarkup(kind,false,...sp(x,y),scale));
    }
  }
}
ACT.pickhydamo=attempt(async()=>{
  const run=S.run;
  const v=await call("browse",{layer:"afwateringseenheden",flag:"eigen-hydamo"});
  if(v.error)throw Error(v.error);
  if(!v.path||run!==S.run)return;
  run.network.hydamo=v.path;
  $("lyLines").checked=true;
  showSourceNetwork(run.network,true);
  render();
});
ACT["pick-extra-goals"]=attempt(async()=>{
  const run=S.run;
  const result=await choose("extra-goals");
  if(!result.path||S.run!==run)return;
  const useLayer=attempt(async layer=>{
    const key=previewKey(),area=areaSelection(run.area);
    const selection=await command("extra-goal-layer",{path:result.path,layer,preview:true,...mapQuery(true)});
    if(S.run!==run||area!==areaSelection(run.area))return;
    Object.assign(selection,{key,area});
    const goals={path:selection.path,layer:selection.layer};
    run.network.extraGoals=goals;
    areaGoalPreviews.set(goals,selection);
    render();
    if(S.view==="network")zoomToGoals(selection);

  });
  if(!result.requires_layer){await useLayer(result.layers[0]);return;}
  dialog("<h2>Kies een puntenlaag</h2>",
    [["Annuleren",""],...result.layers.map(layer=>[layer,"",()=>useLayer(layer)])]);
});
ACT["clear-extra-goals"]=()=>{S.run.network.extraGoals=null;render();};
ACT.pickarea=attempt(async()=>{const area=S.run.area;const d=await call("polygon_file");if(d.path&&area===S.run?.area){Object.assign(area,{file:d.path,layers:d.layers,layer:d.layers[0],saved:false});areaLabel();render();}});
function areaSelection(area){
  if(area.mode==="nl")return JSON.stringify([area.mode]);
  if(area.mode==="waterschap")return JSON.stringify([area.mode,[...area.codes].sort()]);
  const selection=area.how==="teken"?[area.closed,area.draw]:
    area.how==="bestand"?[area.file,area.layer]:Object.values(area.bounds);
  return JSON.stringify([area.mode,area.how,selection]);
}
function areaConfirmed(run){
  if(run.basis)return canUseBasis(run);
  return run.area.confirmed===areaSelection(run.area);
}
function drawingForRun(run){
  const area=run.area;
  if(run.basis||area.mode!=="eigen"||area.how!=="teken"||!area.closed)return null;
  return area.draw.map(point=>sch2ll(...point));
}
ACT.choosearea=()=>go("area");
ACT.pointlist=()=>go("points");
// Bewaar het kaartvoorbeeld buiten de run, zodat run.toml alleen de laagkeuze krijgt.
const brandPreviews=new WeakMap();
const brandColors=["#b13277","#087672","#9446cb","#b75110"];
function brandColor(i){return brandColors[i%brandColors.length];}
// Pas bij het openen de uitsnede één keer aan alle actieve eigen lagen aan.
let pendingBrandFit=null;
function fitSavedLayers(){
  if(!pendingBrandFit||pendingBrandFit!==S.run||S.view!=="brand")return;
  const previews=S.run.brand.own.filter(l=>l.on).map(l=>brandPreviews.get(l));
  if(previews.some(preview=>!preview?.parts&&!preview?.error))return;
  pendingBrandFit=null;
  const parts=previews.flatMap(preview=>preview.parts||[]);
  if(parts.length)zoomPreview(parts);
}
function showBrandLayer(layer,zoom=false){
  if(!layer.on||S.view!=="brand")return;
  const key=previewKey(),area=areaSelection(S.run.area);
  const active=()=>S.view==="brand"&&S.run?.brand.own.includes(layer)&&layer.on&&brandPreviews.get(layer)===cache&&key===previewKey();
  let cache=brandPreviews.get(layer);
  if(zoom)pendingBrandFit=null;
  if(!cache||cache.key!==key||zoom||pendingBrandFit&&cache.error){
    cache={key,area};
    brandPreviews.set(layer,cache);
    command("brand-preview",{path:layer.path,layer:layer.layer,...mapQuery(zoom||pendingBrandFit===S.run)}).then(data=>{
      cache.parts=previewPaths(data);
      if(active()){
        if(cache.zoom&&cache.parts.length){cache.zoom=false;zoomPreview(cache.parts);}
        else if(pendingBrandFit===S.run)fitSavedLayers();
        else drawMap();
      }
    }).catch(error=>{
      cache.error=error.message;
      if(active()){
        fitSavedLayers();
        drawMap();
        toast("Kaartvoorbeeld "+layer.layer+": "+cache.error);
      }
    });
  }
  if(zoom){
    if(cache.parts)zoomPreview(cache.parts);
    else if(cache.error)toast(cache.error);
    else cache.zoom=true;
  }
}
function zoomPreview(parts){
  if(!parts.length)return;
  fitBox(parts.flatMap(({box})=>[box[0],box[2]]),parts.flatMap(({box})=>[box[1],box[3]]),0);
}
function drawBrandLayers(svg,layers,bounds){
  layers.forEach((layer,i)=>{
    if(!layer.on)return;
    const parts=brandPreviews.get(layer)?.parts;
    if(!parts)return;
    const paths=[];
    for(const {box,path} of parts){
      if(box[2]<bounds.west||box[0]>bounds.east||box[3]<bounds.north||box[1]>bounds.south)continue;
      paths.push(path);
    }
    if(!paths.length)return;
    const d=paths.join(" "),color=brandColor(i);
    svg.push(`<g class="brand-preview" data-brand-index="${i}" transform="${previewTransform()}" pointer-events="none" stroke-linecap="round" stroke-linejoin="round"><path vector-effect="non-scaling-stroke" d="${d}" stroke="white" stroke-width="5" fill="none"/><path vector-effect="non-scaling-stroke" d="${d}" stroke="${color}" stroke-width="3" fill="${parts[0].polygon?color:"none"}" fill-rule="evenodd" fill-opacity=".16"/></g>`);
  });
}
ACT.addownbrand=attempt(async()=>{const f=await choose("own");if(!f.path)return;
  dialog("<h2>Kies een laag</h2><select id='ownlayer'>"+f.layers.map(l=>"<option>"+esc(l)+"</option>").join("")+"</select>",[["Annuleren",""],["Toevoegen","primary",()=>{
    const layer={path:f.path,layer:$("ownlayer").value,value:-1,prio:0,on:true};
    S.run.brand.own.push(layer);
    render();
    showBrandLayer(layer,true);
  }]]);
});
function applyInput(r,d,lines) {
  const points=d.points.map(p=>{const [x,y]=ll2sch(...p.xy);const isAnchor=/^ANK-\d+-(BEGIN|EINDE)(-\d+)?$/.test(p.code) && ["begin","einde"].includes(p.aansl);
    return {...p,id:String(p.id??newRunId()),x,y,anker:isAnchor,naam:isAnchor?waterwayName(p.van||p.naar,lines):undefined};});
  const groups=d.groups.map(g=>{const [x,y]=g.xy?ll2sch(...g.xy):[0,0];return {...g,id:String(g.id??newRunId()),x,y,spot:!!g.xy,pos:Object.fromEntries(Object.entries(g.pos).map(([k,p])=>[k,ll2sch(...p)]))};});
  Object.assign(r,{source:null,wvFile:"waterverdeling.gpkg",wvSaved:false,wvOwned:false,points,groups});
  removedPoints.delete(r);
}
function loadInput(d) {
  applyInput(S.run,d,LINES);
  tableStates.delete(S.run);
  migrateSupplyPoints(S.run);
  S.selected=null;S.group=null;S.scen=null;S.listSelection=null;S.listType="";S.listReview=false;S.listSort=null;S.listQuery="";
}
function showWaterverdeling(data) {
  loadInput(data);
  $("lyPts").checked=true;
  render();
  toast("Waterverdeling geïmporteerd.");
  if(data.points.length){
    fitBox(S.run.points.map(p=>p.x),S.run.points.map(p=>p.y),0);
  }
}
function suggestSourceField(layer,names,allowed){
  const valid=layer.columns.filter(field=>{
    const values=layer.examples[field].map(v=>String(v).trim().toLowerCase()).filter(Boolean);
    return values.length>0&&values.every(value=>allowed.includes(value));
  });
  const named=valid.filter(field=>names.includes(field.toLowerCase()));
  if(named.length===1)return named[0];
  return valid.length===1?valid[0]:"";
}
function importWaterverdeling(preview, selection=null, errorMessage="") {
  const run=S.run;
  const points=preview.format==="points", delivery=preview.format==="aa-en-maas";
  const scenarios=run.scenarios.map(s=>s.code).filter(code=>!["alles_open","inlaten_dicht"].includes(code));
  const options=(columns,prefix="")=>columns.map(name=>`<option value="${esc(prefix+name)}">${esc(name)}</option>`).join("");
  const functionSelect=`<label class="field">Functie van het punt <select id="import-function"></select></label>`;
  const form=points
    ? `<label class="field">Puntenlaag <select id="import-layer" autofocus>
        ${preview.layers.map(layer=>`<option value="${esc(layer.name)}">${esc(layer.name)}${layer.count>=0?" · "+layer.count+" punten":""}</option>`).join("")}
      </select></label>
      <label class="field">Code <select id="import-code"></select></label>
      <label class="field">Soort punt (de kolom met inlaat/doorlaat/uitlaat/lozing) <select id="import-kind"></select></label>
      ${functionSelect}`
    : delivery
      ? `<p>Wateraanvoersysteem · ${preview.count} punten</p>
        <label class="field">Soort punt (de kolom met inlaat/doorlaat/uitlaat/lozing)
        <select id="import-classification" autofocus>${options(Object.keys(preview.classification_examples))}</select></label>
        <p id="classification-examples" class="sub"></p>${functionSelect}<p id="function-examples" class="sub"></p>`
      : "";
  const error=errorMessage?`<p class="box bad" role="alert">${esc(errorMessage)}</p>`:"";
  const mapping=()=>[...$("scenario-fields").querySelectorAll("select")].map(select=>({
    field:select.value, scenario:select.dataset.scenario,
  })).filter(row=>row.field);
  async function importChoices(choices){
    const workspace=document.querySelector("main");
    const wasInert=workspace.inert;
    workspace.inert=true;
    try{
      const data=await command("import-input",choices);
      if(S.run===run)showWaterverdeling(data);
    }catch(error){
      if(S.run===run)importWaterverdeling(preview,choices,error.message);
    }finally{
      workspace.inert=wasInert;
    }
  }
  function submitChoices(){
    const choices={source:preview.source,format:preview.format,scenarios,
      mapping:$("import-values").checked?mapping():[], import_values:$("import-values").checked};
    if(delivery){
      choices.kind_field=$("import-classification").value;
      choices.function_field=$("import-function").value;
    }
    if(points){
      const mode=$("import-kind").value,unit=$("import-unit").value;
      Object.assign(choices,{layer:$("import-layer").value,code:$("import-code").value,
        kind_field:mode.startsWith("field:")?mode.slice(6):"",kind:mode.startsWith("fixed:")?mode.slice(6):"",
        function_field:$("import-function").value,unit_field:unit.startsWith("field:")?unit.slice(6):"",
        unit:unit.startsWith("field:")?"":unit});
    }
    if(run.points.length||run.groups.length){
      const pointsText=run.points.length===1?"1 punt":`${run.points.length} punten`;
      const groupsText=run.groups.length===1?"1 verdeelregel":`${run.groups.length} verdeelregels`;
      dialog(`<h2>Waterverdeling vervangen?</h2><p>Vervang de huidige waterverdeling met ${pointsText} en ${groupsText}.</p>`,[
        ["Annuleren",""],["Vervangen","primary",()=>importChoices(choices)],
      ]);
    }else{
      importChoices(choices);
    }
  }
  dialog(`<div class="import-form">
    <div class="screen-heading"><h2>Waterverdeling importeren</h2>${hlp("waterverdeling-importeren/","Handleiding · Waterverdeling importeren")}</div>
    <p class="import-source" title="${esc(preview.name)}">${esc(preview.name)}</p>
    ${form}
    <label class="checkrow"><input type="checkbox" id="import-values"> Ook scenariowaarden importeren</label>
    <div id="import-mapping"><div id="scenario-fields"></div>
      ${points?`<label class="field" id="import-unit-field">Eenheid <select id="import-unit" aria-describedby="import-reason"></select></label>`:""}
    </div>
    ${points?'<div id="import-sample"></div>':""}${error}</div>`,[
    ["Annuleren",""],["Importeren","primary",submitChoices],
  ]);

  const submit=$("dlgfoot").querySelector(".primary");
  const reason=document.createElement("span");
  reason.id="import-reason";
  reason.setAttribute("role","status");
  $("dlgfoot").prepend(reason);
  const layer=$("import-layer"), code=$("import-code"), kind=$("import-kind"), func=$("import-function");
  const unit=$("import-unit"), include=$("import-values");
  const currentLayer=()=>preview.layers.find(item=>item.name===layer.value);
  function updateMapping(){
    const fields=include.checked?mapping().map(row=>row.field):[];
    $("import-mapping").hidden=!include.checked;
    submit.disabled=points&&fields.length>0&&!unit.value;
    reason.textContent=submit.disabled?"Kies m³/s, % of de kolom met de eenheid.":"";
    if(!points)return;
    unit.required=fields.length>0;
    $("import-unit-field").hidden=!fields.length;
    const columns=[...new Set([code.value,kind.value.startsWith("field:")?kind.value.slice(6):"",func.value,...fields].filter(Boolean))];
    const examples=currentLayer().examples;
    $("import-sample").innerHTML=columns.length?`<table class="vp-table" aria-label="Voorbeeld uit de puntenlaag">
      <thead><tr>${columns.map(name=>`<th scope="col">${esc(name)}</th>`).join("")}</tr></thead>
      <tbody>${examples[columns[0]].map((_,i)=>`<tr>${columns.map(name=>`<td>${esc(examples[name][i]||"—")}</td>`).join("")}</tr>`).join("")}</tbody>
    </table>`:"";
  }
  function chooseColumns(columns,saved){
    $("scenario-fields").innerHTML=scenarios.map(scenario=>`<label class="field import-mapping"><span>${esc(scenarioLabel(scenario))}</span>
      <select aria-label="${esc(scenarioLabel(scenario))}" data-scenario="${esc(scenario)}"><option value="">Leeg laten</option>${options(columns)}</select></label>`).join("");
    for(const select of $("scenario-fields").querySelectorAll("select")){
      select.value=saved
        ? saved.mapping.find(row=>row.scenario===select.dataset.scenario)?.field||""
        : columns.find(name=>name.toLowerCase()===select.dataset.scenario.toLowerCase())||"";
      select.onchange=updateMapping;
    }
    include.checked=saved?.import_values??Boolean(mapping().length);
    updateMapping();
  }
  if(delivery){
    const classification=$("import-classification");
    classification.value=selection?.kind_field||"RIBASIM";
    func.innerHTML=classification.innerHTML;
    func.value=selection?.function_field||"FUNCTIE";
    for(const [select,id] of [[classification,"classification-examples"],[func,"function-examples"]]){
      select.onchange=()=>{
        const values=preview.classification_examples[select.value]||[];
        $(id).textContent=values.length?"Voorbeeld: "+values.join(", "):"";
      };
      select.onchange();
    }
  }
  if(points){
    function chooseLayer(saved){
      const columns=currentLayer().columns;
      code.innerHTML='<option value="">Punten nummeren</option>'+options(columns);
      code.value=saved?.code??columns.find(name=>["code","kunstwerkcode","code_1"].includes(name.toLowerCase()))??"";
      kind.innerHTML='<option value="">Te beoordelen</option>'+
        Object.entries(KLASS).map(([key,label])=>`<option value="fixed:${key}">${label}</option>`).join("")+
        `<optgroup label="Uit een kolom">${options(columns,"field:")}</optgroup>`;
      const classification=suggestSourceField(currentLayer(),["classificatie","ribasim","soort"],Object.keys(KLASS));
      kind.value=saved
        ? saved.kind_field?"field:"+saved.kind_field:saved.kind?"fixed:"+saved.kind:""
        : classification?"field:"+classification:"";
      func.innerHTML='<option value="">Afleiden uit soort punt</option>'+options(columns);
      func.value=saved?.function_field??suggestSourceField(currentLayer(),["functie","bronfunctie"],[...Object.keys(FUNCTIE),"rwzi","overige"]);
      unit.innerHTML='<option value="">Kies een eenheid…</option><option value="m3/s">m³/s</option><option value="%">%</option>'+
        `<optgroup label="Uit een kolom">${options(columns,"field:")}</optgroup>`;
      const unitField=saved?saved.unit_field:suggestSourceField(currentLayer(),["eenheid","unit"],["%","m3/s","m³/s"]);
      unit.value=unitField?"field:"+unitField:saved?.unit||"";
      chooseColumns(columns,saved);
    }
    if(selection)layer.value=selection.layer;
    chooseLayer(selection);
    layer.onchange=()=>chooseLayer(null);
    code.onchange=kind.onchange=func.onchange=unit.onchange=updateMapping;
  }else{
    chooseColumns(preview.columns,selection);
  }
  include.onchange=updateMapping;
}
ACT.pickwv=attempt(async()=>{
  const run=S.run;
  const preview=await command("open-input",{});
  if(S.run===run&&!preview.cancelled)importWaterverdeling(preview);
});
function waterwayName(source,lines=LINES) {
  if(!source)return "";
  return lines.find(line=>line.source.toLowerCase()===source.toLowerCase())?.label || source;
}
function inputData() {
  const {basisCoverage,basisError,reopenWarning,previous_model_sha256,...r}=S.run;
  const removed=(removedPoints.get(S.run)||[]).map(({point})=>point.original).filter(Boolean);
  return {...r,removedPointCodes:removed,points:r.points.map(p=>({...p,xy:sch2ll(p.x,p.y)})),
    groups:r.groups.map(g=>({
      ...g,xy:g.spot===false?null:sch2ll(g.x,g.y),
      rules:Object.fromEntries(Object.entries(g.rules).map(([scenario,rules])=>{
        const destinations=groupDestinations(g,scenario);
        if(!rules.active||destinations.length!==1||rules.r?.[destinations[0]]?.regel){
          return [scenario,rules];
        }
        return [scenario,{...rules,r:{...rules.r,[destinations[0]]:{regel:"restant"}}}];
      })),
      pos:Object.fromEntries(Object.entries(g.pos||{}).map(([k,p])=>[k,sch2ll(...p)])),
    }))};
}
const rasterPreviews=new WeakMap();
function selectedRaster(run){
  const preview=rasterPreviews.get(run);
  return S.step==="3B"&&preview&&run.scenarios.includes(preview.scenario)
    &&preview.scenario.load.type==="kaart"&&preview.scenario.load.file===preview.path?preview:null;
}
function drawRasterPreview(svg,preview){
  if(!preview?.png)return;
  const [west,south,east,north]=preview.bounds;
  const [x,y]=sp(...ll2sch(west,north)),[right,bottom]=sp(...ll2sch(east,south));
  svg.push(`<image class="raster-preview" href="data:image/png;base64,${preview.png}" x="${x}" y="${y}" width="${right-x}" height="${bottom-y}" preserveAspectRatio="none" pointer-events="none"/>`);
}
const pickRaster=attempt(async s=>{
  const run=S.run;
  const data=await choose("raster");
  if(!data.path||S.run!==run)return;
  Object.assign(s.load,{type:"kaart",raster:"eigen",file:data.path});
  const preview={scenario:s,path:data.path};
  rasterPreviews.set(run,preview);
  render();
  await loadRasterPreview(run,preview,true);
});
async function loadRasterPreview(run,preview,fit){
  const key=previewKey();
  preview.key=key;
  preview.area=areaSelection(run.area);
  try{
    const data=await command("raster-preview",{path:preview.path,...mapQuery(fit)});
    if(S.run!==run||selectedRaster(run)!==preview||preview.key!==key||key!==previewKey())return;
    Object.assign(preview,{error:null,png:null},data);
    if(!fit){drawMap();return;}
    if(preview.error){toast(preview.error);return;}
    if(!preview.bounds)return;
    const [west,south,east,north]=preview.bounds;
    const [[x1,y1],[x2,y2]]=[ll2sch(west,north),ll2sch(east,south)];
    fitBox([x1,x2],[y1,y2],0);
  }catch(error){
    if(S.run===run&&selectedRaster(run)===preview)toast("Kaartvoorbeeld niet beschikbaar. "+error.message);
  }
}
const areaGoalPreviews = new WeakMap();
function zoomToGoals(selection){
  if(selection.total!=null||!selection.coordinates?.length)return;
  const points=selection.coordinates.map(xy=>ll2sch(...xy));
  fitBox(points.map(p=>p[0]),points.map(p=>p[1]),0);
}
function restoreExtraGoals(goals){
  return loadGoalPreview(goals,"extra-goal-layer");
}
async function loadGoalPreview(set,action){
  if(!set?.path||!set.layer||set.source==="alle-stuwen")return;
  const {path,layer}=set;
  const key=previewKey(),area=areaSelection(S.run.area);
  const cached=areaGoalPreviews.get(set);
  if(cached?.path===path&&cached.layer===layer&&cached.key===key)return;
  const state={key,area,path,layer};
  areaGoalPreviews.set(set,state);
  const current=()=>S.run&&set.path===path&&set.layer===layer&&areaGoalPreviews.get(set)===state&&key===previewKey();
  try{
    const selection=await command(action,{path,layer,preview:true,...mapQuery()});
    if(!current())return;
    Object.assign(state,selection);
    drawMap();
  }catch(error){
    if(current())toast(error.message);
  }
}
function showAreaSetOnMap(set){
  S.areaSet=set;
  drawMap();
  return loadGoalPreview(set,"area-goal-layer");
}
const pickAreaSetSource=attempt(async(run,set)=>{
  const result=await choose("goals");
  if(!result.path||S.run!==run)return;
  const useLayer=attempt(async layer=>{
    const key=previewKey(),area=areaSelection(run.area);
    const selection=await command("area-goal-layer",{path:result.path,layer,preview:true,...mapQuery(true)});
    if(area!==areaSelection(run.area))return;
    Object.assign(selection,{key,area});
    if(S.run!==run||(!run.analyses.sets.includes(set)&&run.analyses.subareas!==set))return;
    areaGoalPreviews.set(set,selection);
    S.areaSet=set;
    if(run.analyses.subareas===set){
      Object.assign(set,{path:selection.path,layer:selection.layer});
      render();
    }else changeAreaSet(set,{path:selection.path,layer:selection.layer},run.analyses.sets);
    if(S.view==="upstream")zoomToGoals(selection);
  });
  if(!(result.requires_layer??result.layers.length>1)){await useLayer(result.layers[0]);return;}
  dialog("<h2>Kies een puntenlaag</h2>",
    [["Annuleren",""],...result.layers.map(layer=>[layer,"",()=>useLayer(layer)])]);
});
function productionOptions(r){
  const a=r.area,st=r.settings;
  const extra=(r.importedOptions||[]).filter(o=>!["inlaten-doorlaten","classificatielaag","classificatieveld","extra-afwateringsdoelen","extra-afwateringsdoelen-laag","ahn-version","waterloop-snapafstand"].includes(o.flag));
  const set=(flag,value)=>{if(value!==""&&value!=null&&value!==false)extra.push({layer:"afwateringseenheden",flag,value});};
  if(r.network.source==="eigen"){
    set("eigen-hydamo",r.network.hydamo);
  }
  set("extra-afwateringsdoelen",r.network.extraGoals?.path);
  set("extra-afwateringsdoelen-laag",r.network.extraGoals?.layer);
  set("ahn-version",st.ahn);
  if(st.dem!=="min")set("dem-resampling",st.dem);if(st.duiker!=="0.5")set("duiker-tolerance",st.duiker);
  set("waterloop-snapafstand",st.snapafstand);
  set("max-aansluitlengte",st.aansluit);if(st.complex!=="100")set("max-complex-routelengte",st.complex);
  set("rijkswateren-url",st.rws);
  if(a.mode==="waterschap"){
    set("met-rijkswateren",st.metRws);
    set("overige-waterschappen",st.overige);
  }
  return {mode:a.mode==="waterschap"?"authorities":a.mode==="nl"?"country":({bestand:"file",rechthoek:"bounds",teken:"draw"})[a.how],
    authorities:a.codes,bounds:Object.values(a.bounds),area_file:a.file,area_layer:a.layer,drawing_saved:drawingSaved(a),
    layers:["afwateringseenheden"],run_id:r.name,workers:st.workers,extra_options:extra,offline:st.offline,refresh_sources:st.refresh,debug:st.debug,
    run_mode:S.ifExists==="overschrijven"?"overwrite":"resume",output_root:r.outputRoot||""};
}
function runAreaValues(run){
  return {area_confirmed:areaConfirmed(run),drawing:drawingForRun(run),drawing_outline:JSON.stringify(run.area.draw)};
}
function payload(){
  return {production:productionOptions(S.run),run:inputData(),when:S.ifExists,...runAreaValues(S.run)};
}
function willRunBasis(run){
  return !run.basis;
}
let previewPreparation;
function queueAnalysisPreparation(){
  const run=S.run;
  const eligible=run?.run_file&&run.basis&&!run.basisError&&!loadingBasis.has(run)&&
    S.analysisProgress&&S.analysisProgress.status!=="bezig"&&S.view!=="script";
  if(!eligible){
    if(previewPreparation?.run!==run){
      clearTimeout(previewPreparation?.timer);
      previewPreparation?.controller.abort();
      previewPreparation=null;
    }
    return;
  }
  const key=runSetup();
  if(previewPreparation?.run===run&&previewPreparation.key===key)return;
  clearTimeout(previewPreparation?.timer);
  previewPreparation?.controller.abort();
  const values=Object.fromEntries(run.scenarios.map(({code,load,calc})=>[code,
    JSON.stringify([load,calc,run.points.map(point=>point.vals[code]),run.groups.map(group=>group.rules[code])])]));
  const previous=previewPreparation?.run===run?previewPreparation:null;
  const changed=previous?Object.keys(values).filter(code=>values[code]!==previous.values[code]):[];
  const controller=new AbortController();
  const preparation={run,key,values,changed,controller,pending:Boolean(previous)};
  previewPreparation=preparation;
  preparation.timer=setTimeout(async()=>{
    if(S.run!==run||S.view==="script"||runReviewErrors(run).length)return;
    try{
      const input=payload();
      const reviews=[command("review-model",{run:input.run},controller.signal)];
      if(previous)reviews.push(command("preview",{...input,managed:true,review_links:true,
        defer_model_checks:true,warm:true},controller.signal));
      await Promise.all(reviews);
    }catch{
      // Runnen toont de uitkomst van de actuele controle, inclusief eventuele fouten.
    }finally{
      preparation.pending=false;
    }
  },300);
}
$("body").addEventListener("change",()=>queueMicrotask(queueAnalysisPreparation));

function pendingRunFiles(run){
  const area=run.area;
  const basis=willRunBasis(run);
  return {
    drawing:basis&&area.mode==="eigen"&&area.how==="teken"&&!drawingSaved(area),
    water:!run.wvSaved&&Boolean(run.points.length||run.groups.length),
  };
}
function draftRun(){
  const {basisCoverage,basisError,reopenWarning,previous_model_sha256,...draft}=S.run;
  return {...draft,removedPointHistory:removedPoints.get(S.run)||[]};
}
function runSetup(){
  const {run_file,run_directory,saved_at,reopenWarning,...draft}=draftRun();
  return JSON.stringify([draft,S.ifExists]);
}
function rememberRunSetup(){
  ensureRules(S.run);
  S.savedSetup=runSetup();
}
function hasUnsavedRunChanges(){
  return !!S.run && (!!S.importedFrom||!!S.copyOf||S.savedSetup!==runSetup());
}
function changeRun(open){
  if(S.saving||S.switching)return;
  closeRunMenu();
  const proceed=attempt(async save=>{
    S.switching=true;
    const workspace=document.querySelector("main");
    const wasInert=workspace.inert;
    workspace.inert=true;
    try{
      if(save&&!(await saveDraft())?.run_file)return;
      await open();
    }finally{
      workspace.inert=wasInert;
      S.switching=false;
    }
    if(S.importedFrom&&(runNameError(S.run.name)||duplicateRunName(S.run.name))){
      $("rename-run").click();
    }
  });
  if(!hasUnsavedRunChanges())return proceed(false);
  const nameError=runNameError(S.run.name)||duplicateRunName(S.run.name);
  const message=nameError||(!areaConfirmed(S.run)?"Bevestig eerst het gebied om de run te kunnen bewaren.":"Bewaar de run voordat je wisselt.");
  dialog("<h2>Niet bewaarde wijzigingen</h2><p>"+message+"</p>",[
    ["Annuleren",""],
    ["Doorgaan zonder bewaren","",()=>proceed(false)],
    ...(areaConfirmed(S.run)&&!nameError?[["Bewaren en doorgaan","primary",()=>proceed(true)]]:[]),
  ]);
}
window.addEventListener("beforeunload",event=>{
  if(hasUnsavedRunChanges()){
    event.preventDefault();
    event.returnValue="";
  }
});

// Het model vervangt LINES bij het openen. Indexeer de waterlopen één keer per netwerk.
const sourcesPerNetwork=new WeakMap();
function waterwaySources(lines){
  if(sourcesPerNetwork.has(lines)){
    return sourcesPerNetwork.get(lines);
  }
  const sources=new Set();
  for(const line of lines){
    const id=String(line.source).trim().toLowerCase();
    sources.add(id);
    sources.add(id.replace(/^hydroobject:/,""));
  }
  sourcesPerNetwork.set(lines,sources);
  return sources;
}
function waterwayLinks(run, scenarios=null, groupsOnly=false){
  if(!run.basis||!canUseBasis(run)||(!run.points.length&&!run.groups.length)){
    return [];
  }
  // 'waterloop' is een omschrijving. Alleen van/naar verwijzen naar bron-ID's.
  const selected=scenarios??run.scenarios;
  const sources=waterwaySources(LINES);
  const points=new Map(run.points.map(point=>[point.code,point]));
  const missing=selector=>{
    const references=String(selector||"").split(";").map(id=>id.trim().toLowerCase()).filter(Boolean);
    return references.some(id=>!sources.has(id));
  };
  const errors=new Set(), groupPoints=new Set();
  for(const group of run.groups)for(const [direction,codes] of [["in",group.ins],["out",group.outs]])for(const code of codes){
    if(scenarios&&!scenarios.some(s=>group.rules[s.code]?.active&&!skipped(group,s.code,code)))continue;
    const point=points.get(code);
    if(direction==="out"&&(!point||group.bindings?.[code]?.bestemming)&&externalDestination(group,code))continue;
    groupPoints.add(code);
    const selector=direction==="in"?(point?.van||point?.naar):(point?.naar||point?.van);
    if(missing(selector)||(!point&&!externalDestination(group,code))){
      errors.add(`Koppel ${connectionName(group,code)} bij ${group.name} opnieuw aan een waterloop in dit model.`);
    }
  }
  if(groupsOnly){return [...errors];}
  for(const point of run.points){
    if(groupPoints.has(point.code)||point.uit)continue;
    for(const {code} of selected){
      const rule=point.vals[code];
      if(!pointActive(point,code))continue;
      const from=rule.van_waterloop?.trim()||point.van;
      const to=rule.naar_waterloop?.trim()||point.naar;
      if(missing(from)||missing(to)){
        errors.add(`Koppel ${point.code} opnieuw aan een waterloop in dit model.`);
        break;
      }
    }
  }
  return [...errors];
}

function waterReviewErrors(run,scenarios=availableScenarios(run)){
  const areas=(run.analyses.sets||[]).flatMap(set=>areaScenarios(set,scenarios));
  const requested=new Set([...selectedDischarge(run),...areas].map(s=>s.code));
  const errors=distributionErrors(run,requested);
  // Losse punten zonder passende passage blijven controlepunten, geen startblokkade.
  errors.push(...waterwayLinks(run,scenarios.filter(s=>requested.has(s.code)),true));
  return errors;
}

function runReviewErrors(run){
  const issues=[];
  const nameError=runNameError(run.name)||duplicateRunName(run.name);
  if(nameError)issues.push({target:"home",messages:[nameError]});
  const scenarios=availableScenarios(run);
  const errors=waterReviewErrors(run,scenarios);
  if(errors.length)issues.push({target:"points",messages:errors});
  if(run.basisError){
    issues.push({target:"home",messages:[S.missingBasisPath?run.basisError:"Kies run.toml van de bronrun in stap 1."]});
  }else if(willRunBasis(run)){
    const distance=Number(run.settings.snapafstand??2);
    if(run.settings.snapafstand===""||!Number.isFinite(distance)||distance<0)
      issues.push({target:"settings",messages:["Kies een snapafstand van minimaal 0 m."]});
    if(!areaConfirmed(run))
      issues.push({target:"area",messages:["Kies en bevestig het gebied."]});
    if(run.network.source==="eigen"&&!run.network.hydamo)
      issues.push({target:"network",messages:["Kies de eigen HyDAMO-levering."]});
  }
  const setIssues=[];
  const parts=run.analyses.subareas;
  if(parts&&!Object.hasOwn(pointSources,parts.source)){
    setIssues.push("Afwateringsdeelgebieden: kies Alle stuwen of Eigen punten.");
  }else if(parts?.source==="puntenbestand"&&!parts.path){
    setIssues.push("Afwateringsdeelgebieden: kies een GeoPackage met punten.");
  }
  const names=new Set();
  for(const set of run.analyses.sets||[]){
    const name=set.name.toLowerCase();
    if(!/^[a-z0-9][a-z0-9_-]{0,99}$/.test(name)||/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/.test(name))
      setIssues.push("De opgeslagen bestandsnaam is ongeldig. Controleer de runconfiguratie.");
    else if(names.has(name))setIssues.push(`Twee berekeningen schrijven naar ${set.name}.gpkg. Controleer de runconfiguratie.`);
    names.add(name);
    if(set.scenario!==ALL_AREA_SCENARIOS&&!areaScenarioCodes(set.scenario,scenarios).length){
      setIssues.push(`Kies voor ${areaSourceSummary(set)} minstens één scenario.`);
    }
    if(set.scenario===ALL_AREA_SCENARIOS&&!scenarios.length){
      setIssues.push("Maak eerst een scenario beschikbaar voor de afwateringsgebieden.");
    }
    if(areaScenarios(set,scenarios).length&&set.source==="puntenbestand"&&!set.path)
      setIssues.push(`Kies bij Volledige afwateringsgebieden een GeoPackage met punten.`);
  }
  if(setIssues.length)issues.push({target:"upstream",messages:setIssues});
  return issues;
}

function warningCount(count){
  return count===1?"1 waarschuwing":count+" waarschuwingen";
}

function reviewIssue({target,messages},severity="bad"){
  const destination={
    home:"Terug naar de run",points:"Waterverdeling openen",upstream:"Afwateringsgebieden openen",
    settings:"Instellingen openen",area:"Gebied kiezen",network:"Waternetwerk openen"
  }[target];
  if(target==="points" && severity==="warn"){
    const label=warningCount(messages.length);
    return `<li class="warn review-issue"><div><details><summary>${label}</summary>
      <ul>${messages.map(message=>`<li>${esc(message)}</li>`).join("")}</ul></details></div>
      <button class="btn" data-go="points">${destination}</button></li>`;
  }
  const [first,...rest]=messages;
  const more=rest.length?`<details><summary>Nog ${rest.length} ${rest.length===1?"melding":"meldingen"}</summary>
    <ul>${rest.map(message=>`<li>${esc(message)}</li>`).join("")}</ul></details>`:"";
  return `<li class="${severity} review-issue"><div>${esc(first)}${more}</div>
    <button class="btn" data-go="${target}">${destination}</button></li>`;
}

function reviewFooter(disabled,note){
  const waiting=disabled||S.saving;
  foot(`<button class="btn small" data-act="export" ${waiting?"disabled":""}>Runscript exporteren…</button>
    <button class="btn" data-go="home" title="Terug naar de run (Esc)" ${S.saving?"disabled":""}>Annuleren</button>
    <button class="btn primary" data-act="start" ${waiting?"disabled":""}>Starten</button>`,note);
}

function updateReviewDescription(run){
  const description=$("review-run");
  if(description)description.textContent=[run.label,runDescription(run)].filter(Boolean).join(" · ");
}
function showReplacements(run,checkedProgress){
  const block=$("run-replacements");
  if(!block||(!checkedProgress&&block.dataset.checked))return;
  if(checkedProgress)block.dataset.checked="true";
  const progress=checkedProgress||S.analysisProgress;
  const files=progress?.bijwerken;
  block.hidden=willRunBasis(run)||!files?.length;
  block.replaceChildren();
  if(block.hidden)return;
  const plan=progress.vervangingen||{};
  const groups=new Map([
    ["afwateringsdeelgebieden","Afwateringsdeelgebieden"],
    ["bovenstrooms","Afwateringsgebieden"],
    ["afvoerkaart","Stationaire afvoer"]
  ]);
  const rows=[];
  for(const [kind,label] of groups){
    const matches=Object.values(plan).filter(info=>info.analyse===kind);
    if(!matches.length)continue;
    const names=[...new Set(matches.map(info=>info.scenario).filter(Boolean).map(scenarioLabel))];
    rows.push(names.length?label+" — "+names.join(", "):label);
  }
  const other=files.filter(path=>!groups.has(plan[path]?.analyse));
  if(other.length)rows.push("Overig — "+other.map(path=>path.split(/[\\/]/).pop()).join(", "));
  const count=files.length===1?"1 bestand":files.length+" bestanden";
  block.innerHTML=`Starten vervangt de vorige uitkomsten van:
    <ul>${rows.map(row=>`<li>${esc(row)}</li>`).join("")}</ul>
    <details class="analysis-update"><summary>${count}</summary>
    <ul>${files.map(path=>`<li>${esc(path)}</li>`).join("")}</ul></details>`;
}

let retryAnalysis=null;
V.script=()=>{
  const r=S.run, selected=selectedDischarge(r), items=[];
  const goals=willRunBasis(r)?r.network.extraGoals:null;
  const goalFile=goals?.path?.split(/[\\/]/).pop();
  if(willRunBasis(r)){
    items.push(["Afwateringseenheden",r.area.label+" · "+(r.network.source==="eigen"?"Eigen HyDAMO":"GKW + rijkswateren")]);
    const layers=[...r.brand.layers,...r.brand.own].filter(layer=>layer.on);
    items.push(["Extra waterlopen + duikers",layers.map(layer=>layer.label||layer.layer||layer.bron).join(", ")||"Geen"]);
    if(goalFile)items.push(["Extra afwateringsdoelen",goalFile+(goals.layer?" · "+goals.layer:"")]);
    items.push(["Hoogtebron",drainageAhnLabel(r.settings.ahn)]);
  }
  const analyses=[];
  if(selected.length){
    analyses.push(["Stationaire afvoer",selected.map(s=>scenarioLabel(s.code)).join(", ")]);
  }
  if(r.analyses.subareas)analyses.push(["Afwateringsdeelgebieden",areaSourceSummary(r.analyses.subareas)]);
  if(selectedUpstream(r))analyses.push(["Afwateringsgebieden",upstreamSummary(r,true)]);
  const later=willRunBasis(r)&&analyses.length;
  if(!later)items.push(...analyses);
  const summaries=items.map(([label,value])=>`<div class="run-check-item"><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join("");
  $("body").innerHTML=`<section class="run-check">${screenHeader("script","Runnen",{close:true})}
    <div id="run-progress" role="status" hidden></div>
    ${summaries?`<h3>Dit gaat er draaien</h3><dl class="run-check-items">${summaries}</dl>`:"<p>De QGIS-kaart wordt bijgewerkt.</p>"}
    ${later?`<p>Klik na het berekenen van de afwateringseenheden opnieuw op Runnen voor ${analyses.map(([title])=>title).join(", ")}.</p>`:""}
    <div id="run-replacements" hidden></div>
    <ul class="run-check-list" id="run-checks" aria-live="polite"></ul>
    <p id="review-run"></p>
    ${r.basis?"":`<div class="field" id="run-existing" ${basisStopped(r)?"":"hidden"}><label class="l" for="ie">Als de run al bestaat</label>
      <select id="ie"><option value="hervatten">Hervatten</option><option value="overschrijven">Overschrijven</option></select>
    </div>`}
    <details><summary>Geplande opdrachten</summary>
      <pre id="scriptText"></pre></details></section>`;
  showReplacements(r);
  const checks=$("run-checks"), pre=$("scriptText");
  foot("");
  updateReviewDescription(r);
  const mode=$("ie"), existing=$("run-existing");
  if(mode){
    mode.value=S.ifExists;
    mode.onchange=()=>{S.ifExists=mode.value;render();};
  }
  async function checkScript(){
    const issues=runReviewErrors(r);
    const warnings=inletPending(r)?["Inlaten dicht wordt overgeslagen tot er een inlaat is."]:[];
    if(r.previous_model_sha256)warnings.push("Het afwateringsmodel is gewijzigd. Starten berekent de resultaten met dit model.");
    for(const s of availableScenarios(r).filter(s=>!needsInlet(r,s.code)&&s.calc&&scenErrors(s).length)){
      warnings.push(`${esc(scenarioLabel(s.code))} wordt overgeslagen. ${esc(scenErrors(s).join(" "))}`);
    }
    const active=new Set(availableScenarios(r).map(s=>s.code));
    for(const set of r.analyses.sets||[]){
      for(const code of areaScenarioCodes(set.scenario,availableScenarios(r))){
        if(!active.has(code)){
          warnings.push(`${esc(areaSourceSummary(set))} wordt overgeslagen voor scenario ${esc(scenarioLabel(code))}. Dat scenario is niet beschikbaar.`);
        }
      }
    }
    const files=pendingRunFiles(r);
    if(files.water)warnings.push("De waterverdeling wordt bij starten in de runmap bewaard. Bij export komt een kopie naast het runscript.");
    if(files.drawing)warnings.push("Bij starten of exporteren wordt het getekende gebied in de runmap bewaard.");
    checks.innerHTML=issues.map(issue=>reviewIssue(issue)).join("")
      +warnings.map(message=>`<li class="warn">${message}</li>`).join("");
    if(issues.length){
      retryAnalysis=null;
      pre.textContent="Los eerst de fouten op.";
      reviewFooter(true,"Los eerst de fouten op.");
      return;
    }
    pre.textContent="Opdrachten controleren…";
    reviewFooter(true);
    const progress=$("run-progress");
    progress.hidden=false;
    const pending=previewPreparation?.run===r&&previewPreparation.pending?previewPreparation.changed:[];
    const task=goalFile?"Extra afwateringsdoelen uit "+goalFile:
      pending.length?"Scenario controleren · "+pending.map(scenarioLabel).join(", "):"";
    progress.innerHTML=`<span class="check-spinner" aria-hidden="true"></span>
      <div><strong>De Runmaker controleert je invoer</strong>
      <div>${esc(task)}</div>
      <div>Wacht tot Starten blauw wordt. Kies Annuleren om je invoer aan te passen.</div></div>`;
    try{
      const checkedInput=modelReviewInput();
      const input=payload();
      if(r.basis)checks.insertAdjacentHTML("beforeend",'<li data-checking-links>Koppelingen controleren…</li>');
      const [data,review]=await Promise.all([
        command("preview",{
          ...input,managed:true,
          review_links:Boolean(r.basis),
          defer_model_checks:true,
          previewDrawing:files.drawing?r.area.draw.map(p=>sch2ll(...p)):null,
        }),
        r.basis?command("review-model",{run:input.run}):null,
      ]);
      if(!pre.isConnected)return;
      progress.hidden=true;
      if(data.replacements)showReplacements(r,data.replacements);
      const spaceWarning=data.replacements?.schijfruimte_waarschuwing;
      if(spaceWarning){
        warnings.push(spaceWarning);
        checks.insertAdjacentHTML("afterbegin",`<li class="warn" id="run-disk-space">${esc(spaceWarning)}</li>`);
      }
      if(goalFile&&data.large_goal_layer){
        const count=data.extra_goal_count<0?"veel":data.extra_goal_count.toLocaleString("nl-NL");
        const message=`${goalFile} bevat ${count} punten. De berekening gebruikt alleen punten in het gekozen gebied en tot 2 m buiten de grens.`;
        warnings.push(message);
        checks.insertAdjacentHTML("afterbegin",reviewIssue({target:"network",messages:[message]},"warn"));
      }
      for(const [code,message] of Object.entries(data.skipped_scenarios||{})){
        if(availableScenarios(r).some(s=>s.code===code&&scenErrors(s).length))continue;
        const note=`${esc(scenarioLabel(code))} wordt overgeslagen. ${esc(message)}`;
        warnings.push(note);
        checks.insertAdjacentHTML("beforeend",`<li class="warn">${note}</li>`);
      }
      if(existing)existing.hidden=!data.existing;
      if(data.restart){
        const note="De vorige berekening is gestopt. Stap 1 begint opnieuw met je gewijzigde instellingen.";
        warnings.push(note);
        checks.insertAdjacentHTML("beforeend",`<li class="warn">${note}</li>`);
      }
      pre.textContent=data.steps;
      pre.parentElement.hidden=!data.steps;
      checks.querySelector("[data-checking-links]")?.remove();
      if(review){
        const modelChecks=review.model_checks;
        rememberModelChecks(modelChecks,checkedInput);
        const water=modelChecks.water||[];
        if(water.length){
          warnings.push(...water);
          checks.insertAdjacentHTML("beforeend",reviewIssue({target:"points",messages:water},"warn"));
        }
        for(const message of modelChecks.sets||[]){
          warnings.push(message);
          checks.insertAdjacentHTML("beforeend",`<li class="warn">${esc(message)}</li>`);
        }
      }
      if(!warnings.length)checks.innerHTML='<li class="ok">Geen fouten gevonden.</li>';
      reviewFooter(false);
      const retry=retryAnalysis===r;
      retryAnalysis=null;
      if(retry&&!warnings.length)ACT.start();
    }catch(error){
      if(!pre.isConnected)return;
      retryAnalysis=null;
      progress.hidden=true;
      checks.querySelector("[data-checking-links]")?.remove();
      const target=goalFile&&error.message.includes(goalFile)?"network":"home";
      checks.insertAdjacentHTML("afterbegin",reviewIssue({target,messages:[error.message]}));
      pre.textContent=error.message;
      const retry=document.createElement("button");
      retry.type="button";
      retry.className="btn";
      retry.textContent="Controle herhalen";
      retry.onclick=checkScript;
      checks.firstElementChild.append(retry);
      reviewFooter(true,"Los eerst de fouten op.");
    }
  }
  checkScript();
};
ACT.addinlet=()=>{W().tab="pt";S.waterMenu=null;go("points");S.placing="inlaat";$("lyWorks").checked=true;$("lyLines").checked=true;render();};
ACT.script=()=>{
  if(!inletPending())return go("script");
  dialog(`<h3>Inlaten dicht heeft nog geen inlaat</h3><p>Zonder inlaat kan dit scenario niet worden berekend. Voeg een inlaat toe in stap 3, of run zonder Inlaten dicht; het scenario blijft dan aangevinkt voor een volgende keer.</p>`,[
    ["Runnen zonder Inlaten dicht","",()=>go("script")],["Inlaat toevoegen","prim2",ACT.addinlet]
  ]);
};
ACT.retryanalysis=()=>{
  if(S.saving||S.switching)return;
  if(inletPending())return ACT.script();
  retryAnalysis=S.run;
  go("script");
};
function applyRunSave(result){
  const r=S.run;
  r.name=result.run_id||r.name;
  r.draft_revision=result.config_sha256;
  S.importedFrom=null;
  S.copyOf=null;
  S.runChoices=S.runChoices?.filter(row=>row.path!==r.run_file);
  if(result.started){
    if(!r.basis){
      r.status="bezig";
      S.basisStop=null;
      delete r.error;
    }
  }
  r.run_directory=result.run_directory;
  r.run_file=result.run_file;
  r.saved_at=result.saved_at;
  if(Object.hasOwn(result,"waterverdeling")){
    r.source=result.waterverdeling;
    r.wvFile="waterverdeling.gpkg";
    r.wvOwned=Boolean(r.source);
    r.wvSaved=true;
    migrationMessages.delete(r);
    removedPoints.delete(r);
    if(r.source){
      for(const point of r.points)point.original=point.code;
      for(const group of r.groups)group.original=group.name;
      for(const scenario of r.scenarios)scenario.original=scenario.code;
    }
  }
  if(result.area)r.area=result.area;
  for(const key of ["basis_sha256","basis_scope","basis_local"]){
    if(!Object.hasOwn(result,key))continue;
    if(key==="basis_sha256"&&r.previous_model_sha256){
      if(result[key]===r.previous_model_sha256)continue;
      if(result[key]===r.basis_sha256)delete r.previous_model_sha256;
    }
    r[key]=result[key];
  }
  rememberRunSetup();
}
async function saveDraft(){
  const run=draftRun();
  const production=productionOptions(run);
  const result=await command("save-run",{run:{...inputData(),name:run.name,label:run.label},draft_run:run,production,when:S.ifExists,save_as:false,...runAreaValues(run)});
  if(result.run_file){
    applyRunSave(result);
    S.analysisWatch=null;
    S.analysisProgress=result.analysis_progress;
    if(result.completed_basis)await openRun({path:result.run_file});
  }
  return result;
}
ACT.saverun=attempt(async()=>{
  if(S.saving||S.switching||!areaConfirmed(S.run))return;
  const workspace=document.querySelector("main");
  const wasInert=workspace.inert;
  S.saving=true;
  workspace.inert=true;
  let result;
  try{
    result=await saveDraft();
  }finally{
    workspace.inert=wasInert;
    S.saving=false;
  }
  // Teken ook bij invoerfouten de knoppen pas nadat opslaan klaar is.
  if(result.run_file){
    render();
    toast("Run opgeslagen.");
  }
});
ACT.resumebasis=attempt(async()=>{
  const run=S.run;
  if(S.saving||S.switching||!basisStopped(run))return;
  S.ifExists="hervatten";
  if(!areaConfirmed(run)||runNameError(run.name)||duplicateRunName(run.name)){
    go("script");
    return;
  }
  S.saving=true;
  const workspace=document.querySelector("main");
  const wasInert=workspace.inert;
  workspace.inert=true;
  try{
    const result=await command("start-run",{...payload(),draft_run:draftRun(),resume_basis:true});
    applyRunSave(result);
    watchBasis(run);
    toast("De berekening is hervat. Laat het rekenvenster open.");
  }finally{
    workspace.inert=wasInert;
    S.saving=false;
    render();
  }
});
ACT.openbasislog=attempt(()=>command("open-production-log",{}));
ACT.openanalysislog=attempt(()=>command("open-analysis-log",{}));
ACT.copybasislog=attempt(()=>copyRunPath(
  $("basis-stop").querySelector('[data-act="copybasislog"]'),S.basisStop.log_path
));

async function runReviewed(start){
  if(S.saving||S.view!=="script")return;
  const issues=runReviewErrors(S.run);
  if(issues.length){render();return;}
  const workspace=document.querySelector("main");
  const wasInert=workspace.inert;
  S.saving=true;
  workspace.inert=true;
  reviewFooter(true);
  const progress=$("run-progress");
  const file=willRunBasis(S.run)&&S.run.network.extraGoals?.path?.split(/[\\/]/).pop();
  progress.hidden=false;
  progress.innerHTML=`<span class="check-spinner" aria-hidden="true"></span>
    <div><strong>${start?"De Runmaker start de run":"De Runmaker exporteert het runscript"}</strong>
    ${file?"De Runmaker selecteert de punten voor dit gebied uit "+esc(file)+". ":""}Laat dit venster open.</div>`;
  try{
    const d=await command(start?"start-run":"export-run",{...payload(),draft_run:draftRun()});
    if(start&&d.run_file){
      applyRunSave(d);
      if(d.started&&!S.run.basis)watchBasis(S.run);
      if(d.started&&S.run.basis)watchAnalyses(S.run,d.config_sha256);
      const location=S.run.run_directory?`<p style="overflow-wrap:anywhere">Runmap: ${esc(S.run.run_directory)}</p>`:"";
      dialog(`<h2>Run gestart</h2><p>${esc(runDescription(S.run))}</p>${location}`,[["Sluiten","primary"]]);
    }else if(!start&&d.path){
      if(d.run_file)applyRunSave(d);
      dialog("<h2>Runscript geëxporteerd</h2><p>"+esc(d.path)+"</p>",[["Sluiten","primary"]]);
    }
  }finally{
    workspace.inert=wasInert;
    S.saving=false;
    render();
  }
}
ACT.export=attempt(()=>runReviewed(false));ACT.start=attempt(()=>runReviewed(true));
const runSize = bytes => {
  const scale = bytes >= 1e9 ? [1e9, "GB"] : bytes >= 1e6 ? [1e6, "MB"] : bytes >= 1e3 ? [1e3, "kB"] : [1, "B"];
  return new Intl.NumberFormat("nl-NL", {maximumFractionDigits: 1}).format(bytes / scale[0]) + " " + scale[1];
};

const removeStoredRun = attempt(async (run, title, trigger) => {
  const path = run.path;
  const plan = await command("remove-run-preview", {path});
  if (!trigger.isConnected) return;
  const users = plan.users;
  title = plan.name;
  const retained = users.length ? `
    <p>De gedeelde bestanden<span id="retained-run-size"></span> blijven bewaard.
    ${users.length <= 2 ? "Deze worden gebruikt door " + users.map(esc).join(" en ") + "." :
      "Deze worden gebruikt door " + users.length + " andere runs."}</p>
    ${users.length > 2 ? `<details><summary>Runs die ze gebruiken</summary><ul>${users.map(user => `<li>${esc(user)}</li>`).join("")}</ul></details>` : ""}` : "";
  const discard = attempt(async () => {
    if (S.switching || S.saving) return;
    S.switching = true;
    const workspace = document.querySelector("main");
    const wasInert = workspace.inert;
    workspace.inert = true;
    toast(`Run ${title} verwijderen…`);
    let data;
    try {
      data = await command("remove-run", {path, users, revision: plan.revision});
    } catch (error) {
      dialog("<h2>Run blijft bewaard</h2><p>"+esc(error.message)+"</p>", [["Sluiten", ""]]);
      return;
    } finally {
      workspace.inert = wasInert;
      S.switching = false;
    }
    const chooser = $("stored-runs");
    if (S.run?.run_file === path) {
      clearRun();
      S.run = null;
      chooser.classList.remove("switcher");
      chooser.hidden = false;
      go("home");
      fitCountry();
      await showStoredRuns($("run-list"), true, false);
      chooser.querySelector("[data-act='new']").focus();
    } else {
      const storagePath = value => String(value || "").replaceAll("\\", "/").replace(/\/$/, "").toLowerCase();
      const model = storagePath(S.run?.basis).replace(/\/[^/]+\.gpkg$/, "");
      if (users.length && model === storagePath(run.run_directory)) {
        S.basisSourceRemoved = true;
        render();
      }
      if (!chooser.hidden) await showStoredRuns($("run-list"), !S.run, false);
    }
    toast(data.cleanup_pending ?
      `Run ${title} verwijderd. De bestanden worden later opgeruimd.` :
      `Run ${title} verwijderd · ${runSize(data.bytes_removed)} vrijgemaakt`);
  });
  const description = users.length ? "wordt verwijderd." : "De runmap met alle resultaten wordt verwijderd.";
  dialog(
    `<h2>Run ‘${esc(title)}’ verwijderen?</h2>
    <p id="removed-run-size" role="status">Grootte berekenen…</p>
    <p>Dit kun je niet ongedaan maken.</p>
    ${S.run?.run_file === path && hasUnsavedRunChanges() ? "<p>Je hebt niet-opgeslagen wijzigingen in deze run.</p>" : ""}
    ${retained}`,
    [["Annuleren", "", () => trigger.focus()], ["Verwijderen", "run-delete-confirm", discard]],
  );
  $("dlgfoot").firstElementChild.focus();
  const status = $("removed-run-size"), retainedSize = $("retained-run-size");
  command("remove-run-preview", {path, size: true}).then(sizes => {
    status.textContent = users.length ? `${runSize(sizes.bytes_removed)} ${description}` :
      description.replace(".", ` (${runSize(sizes.bytes_removed)}).`);
    if (retainedSize) retainedSize.textContent = ` (${runSize(sizes.bytes_retained)})`;
  }).catch(() => {status.textContent = "Kan de grootte van de runmap niet bepalen.";});
});

async function showStoredRuns(list,start=false,autoOpen=start){
  const loading=document.createElement("span");
  const chooser=$("stored-runs");
  chooser.classList.remove("empty");
  $("runs-intro").textContent="Kies een run om verder te werken, of begin een nieuwe.";
  loading.textContent="Runs zoeken…";
  list.replaceChildren(loading);
  try{
    const data=await command("listed-runs",{summary:true});
    if(!loading.isConnected){
      return;
    }
    const runs=data.runs||[];
    S.runChoices=runs;
    runs.sort((a,b)=>(Date.parse(b.saved_at)||0)-(Date.parse(a.saved_at)||0));
    if(autoOpen&&!data.show_list&&(data.recent||runs.length)){
      const path=data.recent||runs[0].path;
      const last=runs.find(run=>run.path===path);
      $("startup-detail").textContent=last?"Run openen · "+(last.label||last.name):"Laatste run openen…";
      try{
        await openRun({path});
        if(S.run)return;
      }catch(error){
        $("runs-intro").textContent="De laatste run kon niet worden geopend. "+error.message;
      }
    }
    list.replaceChildren();
    if (data.recovery_conflicts?.length) {
      const note = document.createElement("p");
      note.className = "run-recovery-note";
      note.setAttribute("role", "status");
      note.textContent = "Deze runs konden nog niet worden hersteld: " + data.recovery_conflicts.join(", ") + ".";
      list.append(note);
    }
    if(start&&!runs.length&&!data.recovery_conflicts?.length){
      chooser.classList.add("empty");
      $("runs-intro").textContent="Geen opgeslagen runs gevonden.";
      return;
    }
    const entries=!start&&(S.importedFrom||S.copyOf)?
      [{label:S.run.label,scope:S.run.area.label,area_key:S.run.basis_scope,unsaved:true},...runs]:runs;
    for(const run of entries){
      const button=document.createElement("button");
      button.type="button";
      button.className="stored-run";
      if(run.unsaved||S.run?.run_file===run.path)button.setAttribute("aria-current","true");
      const area=areaDisplayName(run.area_key,run.scope);
      const title=run.label||run.name||area;
      const status=run.unsaved?"nog niet opgeslagen":calculationStatus(run.status,run.analysis_status,run.calculated_at);
      button.innerHTML=`<span class="rmn">${esc(title)}</span>
        <span class="rms">${esc(area)} · ${esc(status)}</span>`;
      button.onclick=run.unsaved?closeRunMenu:()=>changeRun(()=>openRun(run,{deferNetwork:!start}));
      const row = document.createElement("div");
      row.className = "stored-run-row";
      row.append(button);
      if (!start && !run.unsaved) {
        if (run.running) {
          const busy = document.createElement("span");
          busy.className = "stored-run-busy";
          busy.textContent = "rekent nog";
          row.append(busy);
        } else {
          const remove = document.createElement("button");
          remove.type = "button";
          remove.className = "stored-run-remove";
          remove.setAttribute("aria-label", `Run ${title} verwijderen`);
          remove.title = "Run verwijderen";
          remove.innerHTML = ICON("M3 6h18M8 6V3h8v3M5 6l1 15h12l1-15M10 10v7m4-7v7");
          remove.onclick = () => removeStoredRun(run, title, remove);
          row.append(remove);
        }
      }
      list.append(row);
    }
    if(!start&&!entries.length){
      const empty=document.createElement("p");
      empty.className="no-runs";
      empty.textContent="Geen opgeslagen runs.";
      list.append(empty);
    }
  }catch(error){
    if(start)throw error;
    loading.textContent="Runs laden mislukt. "+error.message;
  }
}
ACT.openrun=()=>changeRun(()=>openRun());
$("dsbtn").onclick=()=>dialog("<h2>Datastore</h2><p>"+esc($("dsname").title)+"</p><p>Kies bij het opstarten welke datastore je wilt gebruiken.</p>",[["Sluiten","primary"]]);
fetch("appearance.json").then(response=>response.json()).then(({icons})=>{
  document.querySelectorAll("[data-map-icon]").forEach(el=>{
    if(!icons?.[el.dataset.mapIcon])return;
    el.style.setProperty("--icon", 'url("'+icons[el.dataset.mapIcon]+'")');
    el.classList.add("loaded");
  });
}).catch(()=>{});
bindRunChooser();
setupMap();render();setInterval(()=>call("heartbeat").catch(()=>{}),25000);
async function loadDesign(){
  const d=await command("settings");
  $("dsname").title=d.datastore;$("dsname").textContent=d.datastore.split(/[\\\\/]/).filter(Boolean).pop();
  $("startup-detail").textContent="Gebiedsgrenzen laden…";
  defaults=await call("bootstrap");
  $("startup-detail").textContent="Opgeslagen runs zoeken…";
  const chooser=$("stored-runs");
  chooser.hidden=false;
  chooser.inert=true;
  try{
    await showStoredRuns($("run-list"),true);
  }finally{
    chooser.inert=false;
    chooser.hidden=Boolean(S.run);
    if(!S.run)fitCountry();
  }
}
async function startRunmaker(){
  try{
    await loadDesign();
    document.querySelector("header").removeAttribute("inert");
    document.querySelector("main").removeAttribute("inert");
    document.body.classList.remove("starting");
    $("startup").hidden=true;
  }catch(error){
    $("startup-title").textContent="De Runmaker kon niet starten.";
    $("startup-detail").textContent=error.message;
    $("startup").querySelector(".startup-spinner").hidden=true;
    $("startup-retry").hidden=false;
    $("startup-retry").onclick=()=>location.reload();
  }
}
startRunmaker();
