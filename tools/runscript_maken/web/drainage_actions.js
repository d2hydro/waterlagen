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
  const a=S.run?.area;
  if(!a || !defaults)return;
  const key=JSON.stringify([a.mode,a.codes,a.how,a.file,a.layer,a.bounds]);
  if(key===regionKey)return;
  regionKey=key;
  const features=a.mode==="nl"?[defaults.country]:defaults.authorities.features.filter(f=>a.codes.includes(f.properties.code));
  AREA=features.map(f=>pathFor(f.geometry)).join(" ");
  areaPreview=null;
  try {
    let feature;
    if(a.mode==="eigen"&&a.how==="bestand"&&a.file) feature=(await call("polygon_layer",{path:a.file,layer:a.layer})).feature;
    if(a.mode==="eigen"&&a.how==="rechthoek") feature=(await call("bounds",{bounds:Object.values(a.bounds)})).feature;
    if(key!==regionKey)return;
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
  return {lines,works,codes:data.works.map(v=>v[1]),previous:data.previous};
}
function applyNetwork(network) {
  LINES=network.lines;
  LINES_BY_KEY=new Map(LINES.map(line=>[line.key,line]));
  WORKS=network.works;
  WCODE=network.codes;
  WORK_BY_CODE.clear();
  WCODE.forEach((code,i)=>WORK_BY_CODE.set(code,WORKS[i]));
  PREVIOUS=network.previous;
}
async function openRun(item){
  const d=await command("open-run",item?{path:item.path}:{});
  if(d.cancelled)return;
  const {removedPointHistory=[],...r}=d.run;
  r.basis??=d.completed_basis;
  r.scenarios=allScenarios(r.scenarios);
  if(!r.analyses.sets){
    const old=r.analyses;
    r.analyses={sets:[]};
    if(old.upstream){
      if(old.upstreamTargets==="punten"){
        r.analyses.legacyGoals=true;
      }else{
        const path=old.upstreamTargets==="alle-stuwen"?null:old.upstreamTargets;
        const set={scenario:old.scenario||null,source:path?"puntenbestand":"alle-stuwen",
          path,layer:old.goalLayer||null,withLines:!!old.withLines,withSub:!!old.withSub};
        set.name=suggestSetName(set,[]);
        r.analyses.sets.push(set);
      }
    }
  }
  if(d.legacy_location&&r.area.mode&&!r.area.confirmed)r.area.confirmed=areaSelection(r.area);
  let network;
  if(r.basis){
    try{
      network=readCompletedBasis(r,await command("network",{path:r.basis}));
    }catch(error){
      r.reopenWarning="De basisrun kon niet worden geladen. "+error.message;
    }
  }
  clearRun();
  S.createdAt=null;S.run=r;S.ifExists=r.basis?"analyse":d.when||"hervatten";
  if(removedPointHistory.length)removedPoints.set(r,removedPointHistory);
  if(network)applyNetwork(network);
  else areaLabel();
  await refreshArea();rememberRunSetup();go("home");
}
function clearRun() { S.step=null;areaPreview=null; LINES=[];LINES_BY_KEY.clear();WORK_BY_CODE.clear();WORKS=[];WCODE=[];PREVIOUS=[];regionKey="";S.selected=null;S.scen=null;S.mapScen=null;S.group=null;S.listSelection=null;S.listType="";S.listReview=false;S.listSort=null;S.listQuery="";S.listReturn=false; }
const newRun=ACT.new;
ACT.new=()=>changeRun(()=>{clearRun();newRun();rememberRunSetup();refreshArea();});
ACT.forkbasis=()=>dialog(
  "<h2>Stap 1 wijzigen</h2><p>Je maakt een nieuwe run met de huidige instellingen. De bestaande basisrun en resultaten blijven beschikbaar. Kies na de nieuwe basisberekening opnieuw welke analyses je wilt uitvoeren.</p>",[
    ["Annuleren",""],
    ["Doorgaan met een nieuwe run","primary",()=>{
      const {basis,basisSettings,hasBasisInlets,run_file,run_directory,saved_at,reopenWarning,removedPointHistory,...draft}=draftRun();
      const r=JSON.parse(JSON.stringify(draft));
      r.name=newRunId();
      r.status="nieuw";
      r.wvOwned=false;
      r.analyses={sets:[]};
      r.discharge.replay=[];
      r.scenarios.forEach(s=>{s.calc=false;});
      if(removedPointHistory.length)removedPoints.set(r,removedPointHistory);
      clearRun();
      Object.assign(S,{run:r,step:"1",createdAt:new Date().toISOString(),ifExists:"hervatten"});
      areaLabel();
      refreshArea();
      go("home");
    }],
  ]);
function readCompletedBasis(run,data){
  run.status="voltooid";
  run.basisSettings=data.basis_settings||{};
  run.area.label=data.scope;
  run.hasBasisInlets=Boolean(data.basis_inlets);
  const codes=run.basisSettings.waterbeheercode;
  run.area.codes=codes?String(codes).split(","):data.scope.match(/\d+/g)||[];
  return readNetwork(data);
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
  return Boolean(run.basis||run.area.confirmed===areaSelection(run.area));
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
  const previous=new Map(r.scenarios.map(s=>[s.code,s]));
  const imported=new Set(d.scenarios.map(s=>s.code));
  const scenarios=d.scenarios.map(s=>({
    ...s, available:s.available??previous.get(s.code)?.available??true,
  }));
  for(const s of r.scenarios){
    if(!imported.has(s.code))scenarios.push({...s,original:null});
  }
  Object.assign(r,{source:d.path,wvFile:d.path,wvSaved:true,wvOwned:Boolean(d.owned),points,groups,scenarios:allScenarios(scenarios)});
  removedPoints.delete(r);
}
function loadInput(d) {
  applyInput(S.run,d,LINES);
  S.selected=null;S.group=null;S.scen=null;S.mapScen=null;S.listSelection=null;S.listType="";S.listReview=false;S.listSort=null;S.listQuery="";
}
function showWaterverdeling(data) {
  loadInput(data);
  render();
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
function importWaterverdeling(preview, selection=null, errorMessage='') {
  const recognized=preview.format==="aa-en-maas";
  const choices={source:preview.source,format:preview.format};
  const mapping=()=>[...document.querySelectorAll("#scenario-fields .import-mapping")].map(row=>({
    field:row.querySelector("select").value,scenario:row.querySelector("input").value.trim(),
  }));
  const save=async()=>{
    choices.function_field=$("import-function").value;
    if(recognized){
      choices.kind_field=$("import-classification").value;
      choices.seasons=[...document.querySelectorAll("[name=import-season]:checked")].map(input=>input.value);
    }else{
      const unit=$("import-unit").value;
      choices.unit_field=unit.startsWith("field:")?unit.slice(6):"";
      choices.unit=choices.unit_field?"":unit;
      choices.mapping=$("import-values").checked?mapping():[];
      const mode=$("import-kind").value;
      Object.assign(choices,{
        layer:$("import-layer").value,
        code:$("import-code").value,
        kind_field:mode.startsWith("field:")?mode.slice(6):"",
        kind:mode.startsWith("fixed:")?mode.slice(6):"",
      });
    }
    try {
      const result=await command("import-input",choices);
      if(result.path){
        showWaterverdeling(result);
      }else{
        importWaterverdeling(preview,choices);
      }
    } catch (error) {
      importWaterverdeling(preview,choices,error.message);
    }
  };
  const functionSelect=`<label class="field">Functie van het punt <select id="import-function"></select></label>`;
  const form=recognized
    ? `<p>Wateraanvoersysteem · ${preview.count} punten</p>
        <label class="field">Welke kolom bevat Inlaat, Doorlaat of Uitlaat?
          <select id="import-classification" autofocus>${Object.keys(preview.classification_examples).map(name=>`<option value="${esc(name)}">${esc(name)}</option>`).join("")}</select></label>
        <p id="classification-examples" class="sub"></p>${functionSelect}
        <p id="function-examples" class="sub"></p>
        <fieldset><legend>Welke scenario’s wil je overnemen?</legend>
        ${preview.seasons.map(season=>`<label class="checkrow"><input type="checkbox" name="import-season" value="${esc(season)}" ${!selection||selection.seasons.includes(season)?"checked":""}> ${esc(season.toUpperCase())} → <b>${esc(season)}</b></label>`).join("")}</fieldset>
        <p>De berekening koppelt de punten aan de basisrun. In QGIS zie je welke regels zijn toegepast en waar de koppeling aandacht vraagt.</p>`
    : `<label class="field">Puntenlaag <select id="import-layer" autofocus>
        ${preview.layers.map(layer=>`<option value="${esc(layer.name)}">${esc(layer.name)}${layer.count>=0?" · "+layer.count+" punten":""}</option>`).join("")}
      </select></label>
      <label class="field">Code <select id="import-code"></select></label>
      <label class="field">Welke kolom of vaste waarde geeft Inlaat, Doorlaat of Uitlaat aan? <select id="import-kind"></select></label>
      ${functionSelect}
      <label class="checkrow"><input type="checkbox" id="import-values"> Ook scenariowaarden importeren</label>
      <div id="import-mapping" hidden>
        <div id="scenario-fields"></div>
        <button type="button" class="btn small" id="add-scenario-field">＋ Scenariokolom</button>
        <label class="field">Eenheid van de bronwaarden <select id="import-unit"></select></label>
      </div>
      <div id="import-sample"></div>`;
  const error=errorMessage?`<p class="box bad" role="alert">${esc(errorMessage)}</p>`:"";
  dialog(`<div class="screen-heading"><h2>Waterverdeling importeren</h2>${hlp("waterverdeling-importeren/","Handleiding · Waterverdeling importeren")}</div><p>${esc(preview.name)}</p>${form}${error}`,[
    ["Annuleren",""],
    ["Opslaan als GeoPackage…","primary",save],
  ]);
  const submit=$("dlgfoot").querySelector(".primary");
  if(recognized){
    const kind=$("import-classification");
    kind.value=selection?.kind_field||"RIBASIM";
    kind.onchange=()=>{
      const values=preview.classification_examples[kind.value]||[];
      $("classification-examples").textContent=values.length?"Voorbeeld: "+values.join(", "):"";
    };
    kind.onchange();
    const func=$("import-function");
    func.innerHTML=kind.innerHTML;
    func.value=selection?.function_field||"FUNCTIE";
    func.onchange=()=>{
      const values=preview.classification_examples[func.value]||[];
      $("function-examples").textContent=values.length?"Voorbeeld: "+values.join(", "):"";
    };
    func.onchange();
    const inputs=[...document.querySelectorAll("[name=import-season]")];
    const update=()=>{
      const count=inputs.filter(input=>input.checked).length;
      submit.disabled=!count;
      submit.textContent=count===3?"Alle drie overnemen…":"Opslaan als GeoPackage…";
    };
    inputs.forEach(input=>input.onchange=update);
    update();
    return;
  }
  const layer=$("import-layer"), code=$("import-code"), kind=$("import-kind");
  const currentLayer=()=>preview.layers.find(item=>item.name===layer.value);
  const fieldOptions=(columns,prefix="")=>columns.map(name=>
    `<option value="${esc(prefix+name)}">${esc(name)}</option>`
  ).join("");
  const refreshSample=()=>{
    const fields=[code.value,kind.value.startsWith("field:")?kind.value.slice(6):""].filter(Boolean);
    if($("import-values").checked){
      fields.push(...mapping().map(row=>row.field).filter(Boolean));
    }
    if($("import-function").value)fields.push($("import-function").value);
    const columns=[...new Set(fields)];
    if(!columns.length){
      $("import-sample").textContent="";
      return;
    }
    const examples=currentLayer().examples;
    $("import-sample").innerHTML=`<table class="vp-table" aria-label="Voorbeeld uit de puntenlaag">
      <thead><tr>${columns.map(name=>`<th scope="col">${esc(name)}</th>`).join("")}</tr></thead>
      <tbody>${examples[columns[0]].map((_,i)=>`<tr>${columns.map(name=>`<td>${esc(examples[name][i]||"—")}</td>`).join("")}</tr>`).join("")}</tbody>
    </table>`;
  };
  function addMapping(field="",scenario=""){
    const row=document.createElement("div");
    row.className="import-mapping";
    row.innerHTML=`<label>Bronkolom<select><option value="">Kies kolom…</option>${fieldOptions(currentLayer().columns)}</select></label>
      <label>Scenario<input type="text" placeholder="bijv. winter"></label>
      <button type="button" class="btn small" aria-label="Koppeling verwijderen">×</button>`;
    const source=row.querySelector("select"), name=row.querySelector("input");
    source.value=field;name.value=scenario;
    source.onchange=()=>{
      if(!name.value)name.value=source.value.toLowerCase().replace(/[^a-z0-9_]+/g,"_");
      updateMapping();
    };
    name.oninput=updateMapping;
    row.querySelector("button").onclick=()=>{row.remove();updateMapping();};
    $("scenario-fields").appendChild(row);
  }
  function updateMapping(){
    const enabled=$("import-values").checked, rows=mapping();
    $("import-mapping").hidden=!enabled;
    submit.disabled=enabled&&(!rows.length||!$("import-unit").value||rows.some(row=>!row.field||!row.scenario));
    refreshSample();
  }
  function chooseLayer(){
    const columns=currentLayer().columns;
    code.innerHTML='<option value="">Punten nummeren</option>'+fieldOptions(columns);
    kind.innerHTML='<option value="">Te beoordelen</option>'+
      Object.entries(KLASS).map(([key,label])=>`<option value="fixed:${key}">${label}</option>`).join("")+
      `<optgroup label="Uit een kolom">${fieldOptions(columns,"field:")}</optgroup>`;
    code.value=columns.find(name=>["code","kunstwerkcode","code_1"].includes(name.toLowerCase()))||"";
    const classification=suggestSourceField(currentLayer(),["classificatie","ribasim","soort"],Object.keys(KLASS));
    const func=$("import-function");
    func.innerHTML='<option value="">Afleiden uit soort punt</option>'+fieldOptions(columns);
    func.value=suggestSourceField(currentLayer(),["functie","bronfunctie"],[...Object.keys(FUNCTIE),"rwzi","overige"]);
    if(classification){
      kind.value="field:"+classification;
    }
    const unit=$("import-unit");
    unit.innerHTML='<option value="">Kies een eenheid…</option><option value="m3/s">m³/s</option><option value="%">%</option>'+
      `<optgroup label="Uit een kolom">${fieldOptions(columns,"field:")}</optgroup>`;
    const unitField=suggestSourceField(currentLayer(),["eenheid","unit"],["%","m3/s","m³/s"]);
    if(unitField)unit.value="field:"+unitField;
    $("scenario-fields").replaceChildren();
    const matches=columns.filter(field=>["zomer_droog","zomer","winter"].includes(field.toLowerCase()));
    matches.forEach(field=>addMapping(field,field.toLowerCase()));
    $("import-values").checked=matches.length>0;
    updateMapping();
  }
  if(selection){
    layer.value=selection.layer;
  }
  chooseLayer();
  if(selection){
    code.value=selection.code;
    $("import-function").value=selection.function_field||"";
    kind.value=selection.kind_field?"field:"+selection.kind_field:selection.kind?"fixed:"+selection.kind:"";
    $("scenario-fields").replaceChildren();
    (selection.mapping||[]).forEach(({field,scenario})=>addMapping(field,scenario));
    $("import-values").checked=Boolean(selection.mapping?.length);
    $("import-unit").value=selection.unit_field?"field:"+selection.unit_field:selection.unit||"";
    updateMapping();
  }
  $("import-values").onchange=()=>{
    if($("import-values").checked&&!mapping().length)addMapping();
    updateMapping();
  };
  $("add-scenario-field").onclick=()=>{addMapping();updateMapping();};
  $("import-unit").onchange=updateMapping;
  layer.onchange=chooseLayer;
  code.onchange=kind.onchange=$("import-function").onchange=refreshSample;
}
ACT.pickwv=()=>{
  const chooser=attempt(async()=>{
    const data=await command("open-input",{});
    if(data.path){
      showWaterverdeling(data);
    }else if(data.source){
      importWaterverdeling(data);
    }
  });
  if(!S.run.wvSaved){
    dialog("<h2>Niet bewaarde wijzigingen</h2><p>Bewaar je wijzigingen of open een andere waterverdeling zonder ze te bewaren.</p>",[
      ["Annuleren",""],
      ["Doorgaan zonder bewaren","",chooser],
      ["Opslaan als… en doorgaan","primary",async()=>{if(await saveWaterverdeling(true))chooser();}],
    ]);
  }else{
    chooser();
  }
};
function waterwayName(source,lines=LINES) {
  if(!source)return "";
  return lines.find(line=>line.source.toLowerCase()===source.toLowerCase())?.label || source;
}
function inputData() {
  const r=S.run;
  const removed=(removedPoints.get(r)||[]).map(({point})=>point.original).filter(Boolean);
  return {...r,removedPointCodes:removed,points:r.points.map(p=>({...p,xy:sch2ll(p.x,p.y)})),
    groups:r.groups.map(g=>({
      ...g,xy:g.spot===false?null:sch2ll(g.x,g.y),
      rules:Object.fromEntries(Object.entries(g.rules).map(([scenario,rules])=>{
        const destinations=groupDestinations(g,scenario);
        if(destinations.length!==1||rules.r?.[destinations[0]]?.regel){
          return [scenario,rules];
        }
        return [scenario,{...rules,r:{...rules.r,[destinations[0]]:{regel:"restant"}}}];
      })),
      pos:Object.fromEntries(Object.entries(g.pos||{}).map(([k,p])=>[k,sch2ll(...p)])),
    }))};
}
const saveWaterverdeling=attempt(async(saveAs=false)=>{
  const errors=allErrors();if(errors.length){showErrors(errors,"Controleer de waterverdeling");return false;}
  const d=await command("save-input",{run:inputData(),save_as:saveAs});
  if(!d.path)return false;
  const r=S.run;r.source=r.wvFile=d.path;r.wvSaved=true;r.wvOwned=Boolean(d.owned);
  removedPoints.delete(r);
  for(const p of r.points)p.original=p.code;
  for(const s of r.scenarios)s.original=s.code;
  for(const g of r.groups)g.original=g.name;
  render();toast("Opgeslagen in "+d.path);return true;
});
ACT.savewv=()=>saveWaterverdeling(false);
ACT.savewvas=()=>saveWaterverdeling(true);
ACT.droot=attempt(async()=>{const d=await call("choose_output_root");if(d.path){S.run.discharge.root=d.path;render();}});
const pickRaster=attempt(async s=>{const d=await choose("raster");if(d.path)Object.assign(s.load,{type:"kaart",raster:"eigen",file:d.path});render();});
const pickAreaSetSource=attempt(async(run,set)=>{
  const result=await choose("goals");
  if(!result.path||S.run!==run)return;
  const useLayer=attempt(async layer=>{
    const selection=await command("area-goal-layer",{path:result.path,layer});
    if(S.run!==run||!run.analyses.sets.includes(set))return;
    changeAreaSet(set,selection,run.analyses.sets);
  });
  if(!(result.requires_layer??result.layers.length>1)){await useLayer(result.layers[0]);return;}
  dialog("<h2>Kies een puntenlaag</h2>",
    [["Annuleren",""],...result.layers.map(layer=>[layer,"",()=>useLayer(layer)])]);
});
function productionOptions(r){
  const a=r.area,st=r.settings;
  const extra=(r.importedOptions||[]).filter(o=>!["inlaten-doorlaten","classificatielaag","classificatieveld","extra-afwateringsdoelen","extra-afwateringsdoelen-laag"].includes(o.flag));
  const set=(flag,value)=>{if(value!==""&&value!=null&&value!==false)extra.push({layer:"afwateringseenheden",flag,value});};
  if(r.network.source==="eigen"){
    set("eigen-hydamo",r.network.hydamo);
  }
  set("extra-afwateringsdoelen",r.network.extraGoals?.path);
  set("extra-afwateringsdoelen-laag",r.network.extraGoals?.layer);
  if(st.dem!=="min")set("dem-resampling",st.dem);if(st.duiker!=="0.5")set("duiker-tolerance",st.duiker);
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
    water:!run.wvSaved,
  };
}
async function prepare(){
  const files=pendingRunFiles(S.run);
  if(files.water&&!await saveWaterverdeling())return false;
  return true;
}
function draftRun(){
  return {...S.run,removedPointHistory:removedPoints.get(S.run)||[]};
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

function missingGroupWaterways(run){
  const scenarios=selectedDischarge(run);
  if(!run.basis||!LINES.length||!scenarios.length)return [];
  const sources=new Set();
  for(const line of LINES){
    const id=String(line.source).trim().toLowerCase();
    sources.add(id);
    sources.add(id.replace(/^hydroobject:/,""));
  }
  const points=new Map(run.points.map(point=>[point.code,point]));
  const errors=new Set();
  for(const group of run.groups)for(const [direction,codes] of [["in",group.ins],["out",group.outs]])for(const code of codes){
    if(!scenarios.some(s=>group.rules[s.code]?.active&&!skipped(group,s.code,code)))continue;
    const point=points.get(code);
    if(direction==="out"&&(!point||group.bindings?.[code]?.bestemming)&&externalDestination(group,code))continue;
    const selector=direction==="in"?(point?.van||point?.naar):(point?.naar||point?.van);
    const references=(selector||"").split(";").map(id=>id.trim().toLowerCase()).filter(Boolean);
    if(references.length&&!references.some(id=>sources.has(id))){
      errors.add(`Koppel ${connectionName(group,code)} bij ${group.name} opnieuw aan een waterloop in deze basisrun.`);
    }
  }
  return [...errors];
}

function runReviewErrors(run){
  const issues=[];
  const distributionErrors=allErrors();
  distributionErrors.push(...missingGroupWaterways(run));
  if(distributionErrors.length)issues.push({target:"points",messages:distributionErrors});
  if(willRunBasis(run)){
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
  foot(`<button class="btn" data-act="export" ${waiting?"disabled":""}>Runscript exporteren…</button>
    <button class="btn primary" data-act="start" ${waiting?"disabled":""}>Starten</button>`,note);
}

V.script=()=>{
  const r=S.run, selected=selectedDischarge(r), items=[];
  if(willRunBasis(r)){
    items.push(["Basisrun",r.area.label+" · "+(r.network.source==="eigen"?"Eigen HyDAMO":"GKW + rijkswateren")]);
  }
  if(selected.length){
    items.push(["Afvoerkaarten",selected.map(s=>s.code).join(", ")+" + één QGIS-kaart"]);
  }
  if(r.discharge.replay.length)items.push(["Afvoerkaarten opnieuw",r.discharge.replay.join(", ")]);
  if(selectedUpstream(r))items.push(["Afwateringsgebieden",upstreamSummary(r,true)]);
  const summaries=items.map(([label,value])=>`<div class="run-check-item"><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join("");
  $("body").innerHTML=`<section class="run-check">${screenHeader("script","Runnen",{back:"home"})}
    <h3>Dit gaat er draaien</h3><dl class="run-check-items">${summaries}</dl>
    <ul class="run-check-list" id="run-checks" aria-live="polite"></ul>
    <p id="review-run">${r.label?`<strong>${esc(r.label)}</strong> · `:""}${esc(runDescription(r))}</p>
    ${r.basis?"":`<div class="field" id="run-existing" ${r.status==="mislukt"?"":"hidden"}><label class="l" for="ie">Als de run al bestaat</label>
      <select id="ie"><option value="hervatten">Hervatten</option><option value="overschrijven">Overschrijven</option></select>
    </div>`}
    <details><summary>Geplande opdrachten</summary><pre id="scriptText"></pre></details></section>`;
  const checks=$("run-checks"), pre=$("scriptText");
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
    if(files.water)warnings.push(r.wvOwned
      ?`De wijzigingen in waterverdeling worden eerst bewaard in <code>${esc(rasterName(r.wvFile))}</code>.`
      :"Kies bij starten of exporteren een bestand voor de gewijzigde waterverdeling.");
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
      const data=await command("preview",{
        ...payload(),managed:true,
        previewDrawing:files.drawing?r.area.draw.map(p=>sch2ll(...p)):null,
      });
      if(!pre.isConnected)return;
      for(const [code,message] of Object.entries(data.skipped_scenarios||{})){
        if(availableScenarios(r).some(s=>s.code===code&&scenErrors(s).length))continue;
        const note=`${esc(scenarioLabel(code))} wordt overgeslagen. ${esc(message)}`;
        warnings.push(note);
        checks.insertAdjacentHTML("beforeend",`<li class="warn">${note}</li>`);
      }
      if(existing)existing.hidden=!(r.status==="mislukt"||data.existing);
      pre.textContent=data.steps;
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
ACT.script=()=>{if(!S.run.basis||hasAnalysis(S.run))go("script");};
function applyRunSave(result){
  const r=S.run;
  r.name=result.run_id||r.name;
  r.run_directory=result.run_directory;
  r.run_file=result.run_file;
  r.saved_at=result.saved_at;
  if(result.area)r.area=result.area;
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
  const result=await command("save-run",{run,production,when:S.ifExists,save_as:Boolean(label),...runAreaValues(run)});
  if(result.run_file){
    if(label){
      S.run.label=label;
      S.run.wvOwned=false;
    }
    applyRunSave(result);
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
    if(!await prepare())return;
    const d=await command(start?"start-run":"export-run",{...payload(),draft_run:draftRun()});
    if(start&&d.run_file){
      applyRunSave(d);
      const buttons=[["Sluiten","primary"]];
      if(S.run.run_directory||S.run.basis)buttons.unshift(["Runmap openen","",ACT.openfolder]);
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
      const complete=run.status!=="draft";
      button.innerHTML=`<span><strong>${esc(title)}</strong>
        <span class="run-description">${esc(description)}</span></span>
        <span class="chip ${complete?"ok":"info"}">${complete?"Voltooid":"Concept"}</span>`;
      button.onclick=()=>changeRun(()=>openRun(run));
      list.append(button);
    }
  }catch(error){
    list.textContent="Runs laden mislukt. "+error.message;
  }
}
ACT.openrun=()=>changeRun(openRun);
ACT.openfolder=attempt(async()=>{
  const {folder_path}=await command("open-run-folder",{path:S.run.run_directory||S.run.basis});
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
setupMap();render();setInterval(()=>call("heartbeat").catch(()=>{}),25000);
async function loadDesign(){
  const d=await command("settings");
  $("dsname").title=d.datastore;$("dsname").textContent=d.datastore.split(/[\\\\/]/).filter(Boolean).pop();
  defaults=await call("bootstrap");
  fitCountry();
  return ACT.new();
}
attempt(loadDesign)();
