/* Gebruik de kaart en formulieren met de lokale Waterlagen-run. */
let defaults;
let regionKey = "";
let rectangleVersion = 0;
const minValue = values => values.reduce((a,b) => Math.min(a,b),Infinity);
const maxValue = values => values.reduce((a,b) => Math.max(a,b),-Infinity);

async function call(action, values = {}) {
  const res = await fetch("api/"+action,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(values)});
  const data = await res.json();
  if (!res.ok) throw Error(data.error || "Opdracht mislukt.");
  return data;
}
const command = (action,values) => call("drainage-design-"+action,values);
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
function authorityChoices(codes) {
  return '<div class="field"><label class="l">Waterschappen</label><select multiple id="authorities">'+
    (defaults?.authorities.features || []).map(f=>'<option value="'+esc(f.properties.code)+'" '+(codes.includes(f.properties.code)?"selected":"")+'>'+esc(f.properties.name)+'</option>').join("")+'</select></div>';
}
document.addEventListener("change",e=>{
  if(e.target.id!=="authorities")return;
  S.run.area.codes=Array.from(e.target.selectedOptions,o=>o.value);
  areaLabel();render();
});
function pathFor(geometry) {
  if(!geometry)return "";
  const rings=geometry.type==="Polygon"?geometry.coordinates:geometry.coordinates.flat();
  return rings.map(r=>pathLine(r)+"Z").join(" ");
}
function pathLine(line) {
  return line.map(([lon,lat],i)=>(i?"L":"M")+ll2sch(lon,lat).map(x=>x.toFixed(5)).join(",")).join(" ");
}
async function refreshArea() {
  const run=S.run, a=run?.area;
  if(!a || !defaults)return;
  if(run.basis){
    AREA=pathFor(run.basisCoverage);
    areaPreview=null;
    drawMap();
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
      areaPreview={path:pathFor(feature.geometry),extent:[[minValue(xs),minValue(ys)],[maxValue(xs),maxValue(ys)]]};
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
  const lines=data.lines.features.flatMap((f,i)=>{
    const coordinates=f.geometry?.coordinates;
    if(!coordinates?.length)return [];
    const parts=f.geometry.type==="MultiLineString"?coordinates:[coordinates];
    const label=waterwayLabel(f.properties);
    return [{
      key:i, source:f.properties.bron_id || "", label, segment:f.properties.segment_id,
      ambiguous:{begin:f.properties.ambigu_begin,einde:f.properties.ambigu_einde},
      parts:parts.map(part=>part.map(xy=>ll2sch(...xy))),
      d:parts.map(pathLine).join(" "), box:lineBounds(parts.flat()),
      begin:ll2sch(...parts[0][0]), einde:ll2sch(...parts.at(-1).at(-1)),
    }];
  });
  const works=data.works.map(([kind,code,lon,lat,classification])=>[kind,...ll2sch(lon,lat),classification]);
  return {lines,works,codes:data.works.map(v=>v[1])};
}
function applyNetwork(network) {
  LINES=network.lines;
  LINES_BY_KEY=new Map(LINES.map(line=>[line.key,line]));
  WORKS=network.works;
  WCODE=network.codes;
  WORK_BY_CODE.clear();
  WCODE.forEach((code,i)=>WORK_BY_CODE.set(code,WORKS[i]));
}
async function openRun(item){
  const d=await command("open-run",item?{path:item.path}:{});
  if(d.cancelled)return;
  const {removedPointHistory=[],...stored}=d.run;
  const initial=freshRun("new"), r={...initial,...stored};
  for(const key of ["area","network","brand","settings","analyses","discharge"]){
    r[key]={...initial[key],...stored[key]};
  }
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
    r.reopenWarning=[r.reopenWarning,"Controleer en bevestig het gebied opnieuw met Gereed."].filter(Boolean).join(" ");
  }
  for(const set of r.analyses.sets)set.id??=newRunId();
  let network;
  if(r.basis){
    try{
      network=readCompletedBasis(r,await command("network",{path:r.basis,standalone:true,sha256:r.basis_sha256}));
    }catch(error){
      r.basisError="Het afwateringsmodel kon niet worden geladen. "+error.message;
    }
  }
  clearRun();
  S.createdAt=null;S.run=r;S.ifExists=r.basis?"analyse":d.when||"hervatten";
  S.basisChoice=r.basis?"existing":"new";
  S.analysisProgress=d.analysis_progress;
  if(removedPointHistory.length)removedPoints.set(r,removedPointHistory);
  if(network)applyNetwork(network);
  else if(!r.basis)areaLabel();
  await refreshArea();rememberRunSetup();go("home");
  if(r.status==="bezig")watchBasis(r);
  if(S.analysisProgress?.status==="bezig")watchAnalyses(r,S.analysisProgress.revisie);
}
function clearRun() {
  S.step="1";S.basisChoice="new";S.modelChecks=null;
  S.analysisProgress=null;S.analysisWatch=null;
  M.fitted=false;AREA="";areaPreview=null;regionKey="";
  applyNetwork({lines:[],works:[],codes:[]});
  Object.assign(S,{selected:null,scen:null,mapScen:null,group:null,areaSet:null,listSelection:null,
    listType:"",listReview:false,listSort:null,listQuery:"",listReturn:false});
}
const newRun=ACT.new;
ACT.new=()=>changeRun(()=>{clearRun();newRun();rememberRunSetup();refreshArea();});
function forkBasis(run){
  const {basis,basisSettings,basisCoverage,basisError,basis_local,basis_scope,basis_sha256,hasBasisInlets,run_file,run_directory,saved_at,reopenWarning,error,...input}=run;
  const draft=JSON.parse(JSON.stringify(input));
  draft.name=newRunId();
  draft.status="gewijzigd";
  draft.wvOwned=false;
  delete draft.area.confirmed;
  const history=removedPoints.get(run);
  if(history?.length)removedPoints.set(draft,JSON.parse(JSON.stringify(history)));
  return draft;
}
ACT.basisMode=mode=>{
  const run=S.run;
  if(mode==="existing"){
    S.basisChoice="existing";
    render();
    return;
  }
  if(!run.basis){
    S.basisChoice="new";
    render();
    return;
  }
  render();
  dialog("<h2>Nieuwe afwateringseenheden berekenen</h2><p>Je gaat verder in een nieuwe run met de huidige invoer. Controleer het gebied en de koppelingen nadat de nieuwe basis is berekend.</p>",[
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
    draft.basis_local=Boolean(draft.basis_local&&draft.run_directory===data.model_directory);
    const network=readCompletedBasis(draft,data);
    clearRun();
    Object.assign(S,{run:draft,basisChoice:"existing",ifExists:"analyse",analysisProgress:progress});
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
  run.basis_scope=data.scope||run.basis_scope;
  run.basisCoverage=data.coverage;
  run.basisSettings=data.basis_settings||{};
  run.area.label=data.area_name||data.scope||"Gebied van het model";
  run.hasBasisInlets=Boolean(data.basis_inlets);
  const codes=run.basisSettings.waterbeheercode;
  run.area.codes=codes?String(codes).split(","):[];
  return readNetwork(data);
}
function modelReviewInput(){
  const {points,groups,scenarios,analyses}=S.run;
  return JSON.stringify([points,groups,scenarios,analyses]);
}
function rememberModelChecks(checks,input){
  if(checks)S.modelChecks={input,checks};
}
function currentModelChecks(){
  if(!S.modelChecks)return {};
  if(S.modelChecks.input===modelReviewInput())return S.modelChecks.checks;
  const {points,groups,analyses}=S.run;
  return {
    water:points.length||groups.length?["Controleer de gewijzigde koppelingen via Runnen."]:[],
    sets:analyses.sets?.some(set=>set.path)?["Controleer de gewijzigde doelkoppelingen via Runnen."]:[],
  };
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
      if(progress.status==="mislukt"||progress.status==="gewijzigd"){
        const clean=!hasUnsavedRunChanges();
        Object.assign(run,{status:progress.status,error:progress.error});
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
          if(clean)rememberRunSetup();
          render();
          return;
        }
        if(!active())return;
        const clean=!hasUnsavedRunChanges();
        if(setup()===started){
          run.basis_local=true;
          const network=readCompletedBasis(run,data);
          Object.assign(S,{ifExists:"analyse",basisChoice:"existing"});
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
      const progress=await command("analysis-progress",{path});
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
ACT.pickhydamo=attempt(async()=>{const v=await call("browse",{layer:"afwateringseenheden",flag:"eigen-hydamo"});if(v.error)throw Error(v.error);if(v.path){S.run.network.hydamo=v.path;render();}});
ACT["pick-extra-goals"]=attempt(async()=>{
  const run=S.run;
  const result=await choose("extra-goals");
  if(!result.path||S.run!==run)return;
  const useLayer=attempt(async layer=>{
    const selection=await command("extra-goal-layer",{path:result.path,layer});
    if(S.run!==run)return;
    run.network.extraGoals=selection;
    render();
  });
  if(!result.requires_layer){await useLayer(result.layers[0]);return;}
  dialog("<h2>Kies een puntenlaag</h2>",
    [["Annuleren",""],...result.layers.map(layer=>[layer,"",()=>useLayer(layer)])]);
});
ACT["clear-extra-goals"]=()=>{S.run.network.extraGoals=null;render();};
ACT.pickarea=attempt(async()=>{const d=await call("polygon_file");if(d.path){Object.assign(S.run.area,{file:d.path,layers:d.layers,layer:d.layers[0],saved:false});areaLabel();render();}});
function areaSelection(area){
  if(area.mode==="nl")return JSON.stringify([area.mode]);
  if(area.mode==="waterschap")return JSON.stringify([area.mode,[...area.codes].sort()]);
  const selection=area.how==="teken"?[area.closed,area.draw]:
    area.how==="bestand"?[area.file,area.layer]:Object.values(area.bounds);
  return JSON.stringify([area.mode,area.how,selection]);
}
function areaConfirmed(run){
  if(run.basis)return canUseBasis(run);
  return S.basisChoice!=="existing"&&run.area.confirmed===areaSelection(run.area);
}
function drawingForRun(run){
  const area=run.area;
  if(run.basis||area.mode!=="eigen"||area.how!=="teken"||!area.closed)return null;
  return area.draw.map(point=>sch2ll(...point));
}
ACT.confirmarea=attempt(async()=>{
  const run=S.run,area=run.area,selection=areaSelection(area);
  const result=await command("confirm-area",{production:productionOptions(run),drawing:drawingForRun(run)});
  if(result.confirmed&&S.view==="area"&&run===S.run&&selection===areaSelection(area)){
    area.confirmed=selection;
    go("home");
  }
});
ACT.addownbrand=attempt(async()=>{const f=await choose("own");if(!f.path)return;
  dialog("<h2>Kies een laag</h2><select id='ownlayer'>"+f.layers.map(l=>"<option>"+esc(l)+"</option>").join("")+"</select>",[["Annuleren",""],["Toevoegen","primary",()=>{S.run.brand.own.push({path:f.path,layer:$("ownlayer").value,value:-1,prio:0,on:true});render();}]]);
});
function applyInput(r,d,lines) {
  const points=d.points.map(p=>{const [x,y]=ll2sch(...p.xy);const isAnchor=/^ANK-\d+-(BEGIN|EINDE)(-\d+)?$/.test(p.code) && ["begin","einde"].includes(p.aansl);
    return {...p,x,y,anker:isAnchor,naam:isAnchor?waterwayName(p.van||p.naar,lines):undefined};});
  const groups=d.groups.map(g=>{const [x,y]=g.xy?ll2sch(...g.xy):[0,0];return {...g,x,y,spot:!!g.xy,pos:Object.fromEntries(Object.entries(g.pos).map(([k,p])=>[k,ll2sch(...p)]))};});
  Object.assign(r,{source:null,wvFile:"waterverdeling.gpkg",wvSaved:false,wvOwned:false,points,groups});
  removedPoints.delete(r);
}
function loadInput(d) {
  applyInput(S.run,d,LINES);
  S.selected=null;S.group=null;S.scen=null;S.mapScen=null;S.listSelection=null;S.listType="";S.listReview=false;S.listSort=null;S.listQuery="";
}
function showWaterverdeling(data) {
  loadInput(data);
  render();
  toast("Waterverdeling geïmporteerd.");
  if(data.points.length){
    fitBox(S.run.points.map(p=>p.x),S.run.points.map(p=>p.y),20);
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
      <label class="field">Welke kolom of vaste waarde geeft Inlaat, Doorlaat of Uitlaat aan? <select id="import-kind"></select></label>
      ${functionSelect}`
    : delivery
      ? `<p>Wateraanvoersysteem · ${preview.count} punten</p>
        <label class="field">Welke kolom bevat Inlaat, Doorlaat of Uitlaat?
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
      const groupsText=run.groups.length===1?"1 verdeelpunt":`${run.groups.length} verdeelpunten`;
      dialog(`<h2>Waterverdeling vervangen?</h2><p>Vervang de huidige waterverdeling met ${pointsText} en ${groupsText}.</p>`,[
        ["Annuleren",""],["Vervangen","primary",()=>importChoices(choices)],
      ]);
    }else{
      importChoices(choices);
    }
  }
  dialog(`<div class="screen-heading"><h2>Waterverdeling importeren</h2>${hlp("waterverdeling-importeren/","Handleiding · Waterverdeling importeren")}</div><p>${esc(preview.name)}</p>${form}
    <label class="checkrow"><input type="checkbox" id="import-values"> Ook scenariowaarden importeren</label>
    <div id="import-mapping"><div id="scenario-fields"></div>
      ${points?`<label class="field" id="import-unit-field">Eenheid van de bronwaarden <select id="import-unit"></select></label>`:""}
    </div>
    ${points?'<div id="import-sample"></div>':""}${error}`,[
    ["Annuleren",""],["Importeren","primary",submitChoices],
  ]);

  const submit=$("dlgfoot").querySelector(".primary");
  const layer=$("import-layer"), code=$("import-code"), kind=$("import-kind"), func=$("import-function");
  const unit=$("import-unit"), include=$("import-values");
  const currentLayer=()=>preview.layers.find(item=>item.name===layer.value);
  function updateMapping(){
    const fields=include.checked?mapping().map(row=>row.field):[];
    $("import-mapping").hidden=!include.checked;
    submit.disabled=points&&fields.length>0&&!unit.value;
    if(!points)return;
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
  const {basisCoverage,basisError,reopenWarning,...r}=S.run;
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
const pickRaster=attempt(async s=>{const d=await choose("raster");if(d.path)Object.assign(s.load,{type:"kaart",raster:"eigen",file:d.path});render();});
const areaGoalPreviews = new WeakMap();
async function showAreaSetOnMap(set){
  S.areaSet=set;
  drawMap();
  if(set?.source!=="puntenbestand"||!set.path||!set.layer)return;
  const {path,layer}=set;
  const cached=areaGoalPreviews.get(set);
  if(cached?.path===path&&cached.layer===layer)return;
  try{
    const selection=await command("area-goal-layer",{path,layer,preview:true});
    if(set.path===path&&set.layer===layer){
      areaGoalPreviews.set(set,selection);
      if(S.areaSet===set&&S.view==="upstream")drawMap();
    }
  }catch(error){
    if(S.areaSet===set&&S.view==="upstream")toast(error.message);
  }
}
const pickAreaSetSource=attempt(async(run,set)=>{
  const result=await choose("goals");
  if(!result.path||S.run!==run)return;
  const useLayer=attempt(async layer=>{
    const selection=await command("area-goal-layer",{path:result.path,layer,preview:true});
    if(S.run!==run||!run.analyses.sets.includes(set))return;
    areaGoalPreviews.set(set,selection);
    S.areaSet=set;
    changeAreaSet(set,{path:selection.path,layer:selection.layer},run.analyses.sets);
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
function pendingRunFiles(run){
  const area=run.area;
  const basis=willRunBasis(run);
  return {
    drawing:basis&&area.mode==="eigen"&&area.how==="teken"&&!drawingSaved(area),
    water:!run.wvSaved&&Boolean(run.points.length||run.groups.length),
  };
}
function draftRun(){
  const {basisCoverage,basisError,reopenWarning,...draft}=S.run;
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
  return !!S.run && S.savedSetup!==runSetup();
}
function changeRun(open){
  if(S.saving||S.switching)return;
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
  });
  if(!hasUnsavedRunChanges())return proceed(false);
  const message=areaConfirmed(S.run)?"Bewaar de run voordat je wisselt.":"Bevestig eerst het gebied om de run te kunnen bewaren.";
  dialog("<h2>Niet bewaarde wijzigingen</h2><p>"+message+"</p>",[
    ["Annuleren",""],
    ["Doorgaan zonder bewaren","",()=>proceed(false)],
    ...(areaConfirmed(S.run)?[["Bewaren en doorgaan","primary",()=>proceed(true)]]:[]),
  ]);
}
window.addEventListener("beforeunload",event=>{
  if(hasUnsavedRunChanges()){
    event.preventDefault();
    event.returnValue="";
  }
});

function waterwayLinks(run, scenarios=null){
  if(!run.basis||!canUseBasis(run))return [];
  const relevant=point=>!scenarios||scenarios.some(s=>pointActive(point,s.code));
  const sources=new Set();
  for(const line of LINES){
    const id=String(line.source).trim().toLowerCase();
    sources.add(id);
    sources.add(id.replace(/^hydroobject:/,""));
  }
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
    const selector=direction==="in"?(point?.van||point?.naar||point?.waterloop):(point?.naar||point?.van||point?.waterloop);
    if(missing(selector)||(!point&&!externalDestination(group,code))){
      errors.add(`Koppel ${connectionName(group,code)} bij ${group.name} opnieuw aan een waterloop in dit model.`);
    }
  }
  for(const point of run.points){
    const references=point.van||point.naar?[point.van,point.naar]:[point.waterloop];
    if(!groupPoints.has(point.code)&&relevant(point)&&references.some(missing)){
      errors.add(`Koppel ${point.code} opnieuw aan een waterloop in dit model.`);
    }
  }
  return [...errors];
}

function runReviewErrors(run){
  const issues=[];
  const requested=new Set([...selectedDischarge(run).map(s=>s.code),...(run.analyses.sets||[]).map(set=>set.scenario)]);
  const errors=distributionErrors(run,requested);
  errors.push(...waterwayLinks(run,availableScenarios(run).filter(s=>requested.has(s.code))));
  if(errors.length)issues.push({target:"points",messages:errors});
  if(run.basisError||S.basisChoice==="existing"&&!run.basis){
    issues.push({target:"home",messages:["Kies een geldig zelfstandig afwateringsmodel."]});
  }else if(willRunBasis(run)){
    const distance=Number(run.settings.snapafstand??2);
    if(run.settings.snapafstand===""||!Number.isFinite(distance)||distance<0)
      issues.push({target:"settings",messages:["Kies een snapafstand van minimaal 0 m."]});
    if(!areaConfirmed(run))
      issues.push({target:"area",messages:["Bevestig het gebied eerst met Gereed."]});
    if(run.network.source==="eigen"&&!run.network.hydamo)
      issues.push({target:"network",messages:["Kies de eigen HyDAMO-levering."]});
  }
  const setIssues=[];
  const names=new Set();
  const active=new Set(availableScenarios(run).map(s=>s.code));
  for(const set of run.analyses.sets||[]){
    const name=set.name.toLowerCase();
    if(!/^[a-z0-9][a-z0-9_-]{0,99}$/.test(name)||/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/.test(name))
      setIssues.push("Geef elke set een geldige naam.");
    else if(names.has(name))setIssues.push(`Gebruik een unieke setnaam: ${set.name}.`);
    names.add(name);
    if(!set.scenario)setIssues.push(`${set.name}: kies een scenario.`);
    if(active.has(set.scenario)&&set.source==="puntenbestand"&&!set.path)
      setIssues.push(`${set.name}: kies een GeoPackage met punten.`);
  }
  if(setIssues.length)issues.push({target:"upstream",messages:setIssues});
  return issues;
}

function reviewFooter(disabled,note){
  const waiting=disabled||S.saving;
  topActions(`<button class="btn small primary" data-act="start" ${waiting?"disabled":""}>Starten</button>
    <button class="btn small" data-act="export" ${waiting?"disabled":""}>Runscript exporteren…</button>`,note);
}

function updateReviewDescription(run){
  const description=$("review-run");
  if(description)description.textContent=[run.label,runDescription(run)].filter(Boolean).join(" · ");
}
V.script=()=>{
  const r=S.run, selected=selectedDischarge(r), items=[];
  if(willRunBasis(r)){
    items.push(["Basisrun",r.area.label+" · "+(r.network.source==="eigen"?"Eigen HyDAMO":"GKW + rijkswateren")]);
    items.push(["Hoogtebron",drainageAhnLabel(r.settings.ahn)]);
  }
  if(selected.length){
    items.push(["Stationaire afvoer",selected.map(s=>s.code).join(", ")]);
  }
  if(selectedUpstream(r))items.push(["Afwateringsgebieden",upstreamSummary(r,true)]);
  const summaries=items.map(([label,value])=>`<div class="run-check-item"><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join("");
  $("body").innerHTML=`<section class="run-check">${screenHeader("script","Runnen",{back:"home"})}
    ${summaries?`<h3>Dit gaat er draaien</h3><dl class="run-check-items">${summaries}</dl>`:"<p>De QGIS-kaart wordt bijgewerkt.</p>"}
    <ul class="run-check-list" id="run-checks" aria-live="polite"></ul>
    <p id="review-run"></p>
    ${r.basis?"":`<div class="field" id="run-existing" ${r.status==="mislukt"?"":"hidden"}><label class="l" for="ie">Als de run al bestaat</label>
      <select id="ie"><option value="hervatten">Hervatten</option><option value="overschrijven">Overschrijven</option></select>
    </div>`}
    <div class="field"><label><input id="run-zip" type="checkbox" ${r.discharge.zip?"checked":""}> Overdrachts-ZIP maken</label></div>
    <details><summary>Geplande opdrachten</summary><pre id="scriptText"></pre></details></section>`;
  const checks=$("run-checks"), pre=$("scriptText");
  $("run-zip").onchange=event=>{r.discharge.zip=event.currentTarget.checked;};
  foot("");
  updateReviewDescription(r);
  const mode=$("ie"), existing=$("run-existing");
  if(mode){
    mode.value=S.ifExists;
    mode.onchange=()=>{S.ifExists=mode.value;render();};
  }
  async function checkScript(){
    const issues=runReviewErrors(r);
    const warnings=[];
    for(const s of availableScenarios(r).filter(s=>s.calc&&scenErrors(s).length)){
      warnings.push(`${esc(scenarioLabel(s.code))} wordt overgeslagen. ${esc(scenErrors(s).join(" "))}`);
    }
    const active=new Set(availableScenarios(r).map(s=>s.code));
    for(const set of r.analyses.sets||[]){
      if(set.scenario&&!active.has(set.scenario))
        warnings.push(`${esc(set.name)} wordt overgeslagen. Het scenario is niet beschikbaar.`);
    }
    const files=pendingRunFiles(r);
    if(files.water)warnings.push("De waterverdeling wordt bij starten in de runmap bewaard. Bij export komt een kopie naast het runscript.");
    if(files.drawing)warnings.push("Bij starten of exporteren wordt het getekende gebied in de runmap bewaard.");
    checks.innerHTML=issues.map(({target,messages})=>`<li class="bad">${esc(messages.join(" · "))}
      <button class="vp-link" data-go="${target}">Bekijken</button></li>`).join("")
      +warnings.map(message=>`<li class="warn">${message}</li>`).join("");
    if(issues.length){
      pre.textContent="Los eerst de fouten op.";
      reviewFooter(true,"Los eerst de fouten op.");
      return;
    }
    pre.textContent="Opdrachten controleren…";
    reviewFooter(true);
    try{
      const checkedInput=modelReviewInput();
      const data=await command("preview",{
        ...payload(),managed:true,
        review_links:Boolean(r.basis),
        previewDrawing:files.drawing?r.area.draw.map(p=>sch2ll(...p)):null,
      });
      if(!pre.isConnected)return;
      rememberModelChecks(data.model_checks,checkedInput);
      for(const message of Object.values(data.model_checks||{}).flat()){
        warnings.push(message);
        checks.insertAdjacentHTML("beforeend",`<li class="warn">${esc(message)}</li>`);
      }
      for(const [code,message] of Object.entries(data.skipped_scenarios||{})){
        if(availableScenarios(r).some(s=>s.code===code&&scenErrors(s).length))continue;
        const note=`${esc(scenarioLabel(code))} wordt overgeslagen. ${esc(message)}`;
        warnings.push(note);
        checks.insertAdjacentHTML("beforeend",`<li class="warn">${note}</li>`);
      }
      if(existing)existing.hidden=!(r.status==="mislukt"||data.existing);
      pre.textContent=data.steps;
      pre.parentElement.hidden=!data.steps;
      if(!warnings.length)checks.innerHTML='<li class="ok">Geen fouten gevonden.</li>';
      reviewFooter(false);
    }catch(error){
      if(!pre.isConnected)return;
      checks.insertAdjacentHTML("afterbegin",`<li class="bad">${esc(error.message)} <button class="vp-link" data-go="home">Bekijken</button></li>`);
      pre.textContent=error.message;
      reviewFooter(true,"Los eerst de fouten op.");
    }
  }
  checkScript();
};
ACT.script=()=>go("script");
function applyRunSave(result){
  const r=S.run;
  r.name=result.run_id||r.name;
  r.run_directory=result.run_directory;
  r.run_file=result.run_file;
  r.saved_at=result.saved_at;
  if(Object.hasOwn(result,"waterverdeling")){
    r.source=result.waterverdeling;
    r.wvFile="waterverdeling.gpkg";
    r.wvOwned=Boolean(r.source);
    r.wvSaved=true;
    removedPoints.delete(r);
    if(r.source){
      for(const point of r.points)point.original=point.code;
      for(const group of r.groups)group.original=group.name;
      for(const scenario of r.scenarios)scenario.original=scenario.code;
    }
  }
  if(result.area)r.area=result.area;
  for(const key of ["basis_sha256","basis_scope","basis_local"]){
    if(Object.hasOwn(result,key))r[key]=result[key];
  }
  rememberRunSetup();
}
async function saveDraft(label){
  const run=draftRun();
  const production=productionOptions(run);
  if(label){
    run.name=newRunId();
    run.label=label;
    run.wvOwned=false;
    production.run_id=run.name;
  }
  const result=await command("save-run",{run:{...inputData(),name:run.name,label:run.label},draft_run:run,production,when:S.ifExists,save_as:Boolean(label),...runAreaValues(run)});
  if(result.run_file){
    if(label){
      S.run.label=label;
      S.run.wvOwned=false;
    }
    applyRunSave(result);
    S.analysisWatch=null;
    S.analysisProgress=result.analysis_progress;
    if(result.completed_basis)await openRun({path:result.run_file});
  }
  return result;
}
const saveDraftFromHome=attempt(async label=>{
  if(S.saving||S.switching||!areaConfirmed(S.run))return;
  const workspace=document.querySelector("main");
  const wasInert=workspace.inert;
  S.saving=true;
  workspace.inert=true;
  try{
    const result=await saveDraft(label);
    if(result.run_file){
      render();
      toast("Run opgeslagen.");
    }
  }finally{
    workspace.inert=wasInert;
    S.saving=false;
  }
});
ACT.saverun=()=>saveDraftFromHome();
ACT.saverunas=()=>{
  if(S.saving||S.switching||!areaConfirmed(S.run))return;
  const save=()=>saveDraftFromHome($("copy-run-name").value.trim());
  dialog(`<h2>Run opslaan als</h2><form id="copy-run-form">
    <label class="l" for="copy-run-name">Nieuwe runnaam</label>
    <input id="copy-run-name" type="text" autocomplete="off" required>
    </form>`,[["Annuleren",""],["Opslaan","primary",save]]);
  const name=$("copy-run-name"),button=$("dlgfoot").lastElementChild;
  button.disabled=true;
  name.oninput=()=>{button.disabled=!name.value.trim();};
  $("copy-run-form").onsubmit=event=>{event.preventDefault();button.click();};
  name.focus();
};
async function runReviewed(start){
  if(S.saving||S.view!=="script")return;
  const issues=runReviewErrors(S.run);
  if(issues.length){render();return;}
  const workspace=document.querySelector("main");
  const wasInert=workspace.inert;
  S.saving=true;
  workspace.inert=true;
  reviewFooter(true,start?"Run starten…":"Runscript exporteren…");
  try{
    const d=await command(start?"start-run":"export-run",{...payload(),draft_run:draftRun()});
    if(start&&d.run_file){
      applyRunSave(d);
      if(d.started&&!S.run.basis)watchBasis(S.run);
      if(d.started&&S.run.basis)watchAnalyses(S.run,d.config_sha256);
      const buttons=[["Sluiten","primary"]];
      if(S.run.run_directory)buttons.unshift(["Runmap openen","",ACT.openfolder]);
      dialog("<h2>Run gestart</h2><p>"+esc(runDescription(S.run))+"</p>",buttons);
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
async function showStoredRuns(list){
  list.textContent="Runs zoeken…";
  try{
    const data=await command("listed-runs");
    if(!list.isConnected)return;
    const runs=data.runs||[];
    runs.sort((a,b)=>(Date.parse(b.saved_at)||0)-(Date.parse(a.saved_at)||0));
    list.textContent=runs.length?"":"Geen opgeslagen runs gevonden.";
    for(const run of runs){
      const button=document.createElement("button");
      button.type="button";
      button.className="stored-run";
      const date=runTime(run.saved_at);
      const area=run.scope||"Gebied onbekend";
      const title=run.label||area;
      const description=[run.label?area:"",date].filter(Boolean).join(" · ");
      const complete=run.status==="complete";
      const status={bezig:"Analyse bezig",mislukt:"Analyse mislukt",gewijzigd:"Invoer gewijzigd"}[run.analysis_status];
      button.innerHTML=`<span><strong>${esc(title)}</strong>
        <span class="run-description">${esc(description)}</span></span>
            <span class="chip ${complete?"ok":"info"}">${status||(complete?"Berekend":"Concept")}</span>`;
      button.onclick=()=>changeRun(()=>openRun(run));
      list.append(button);
    }
  }catch(error){
    list.textContent="Runs laden mislukt. "+error.message;
  }
}
ACT.openrun=()=>changeRun(openRun);
ACT.openfolder=attempt(async()=>{
  const {folder_path}=await command("open-run-folder",{path:S.run.run_directory});
  if(folder_path){
    dialog(`<h2>Runmap</h2><p>Windows kon de map niet automatisch openen. Kopieer het pad met Ctrl+C en plak het in de adresbalk van Verkenner.</p>
      <label class="destination-field">Pad naar de runmap
        <input id="run-folder-path" type="text" readonly value="${esc(folder_path)}">
      </label>`,[["Sluiten","primary"]]);
    $("run-folder-path").focus();
    $("run-folder-path").select();
  }
});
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
  defaults=await call("bootstrap");
  fitCountry();
  return ACT.new();
}
attempt(loadDesign)();
