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
async function openScript(){
  const d=await command("open-script");
  if(d.cancelled)return;
  const r=d.run||freshRun("new");
  if(d.production){
    const v=d.production;
    const known={"dem-resampling":"dem","duiker-tolerance":"duiker","waterloop-snapafstand":"snapafstand",
      "max-aansluitlengte":"aansluit","max-complex-routelengte":"complex","rijkswateren-url":"rws",
      "met-rijkswateren":"metRws","overige-waterschappen":"overige"};
    r.name=v.run_id;r.outputRoot=v.output_root;
    Object.assign(r.settings,{workers:v.workers,refresh:v.refresh_sources,offline:v.offline,debug:v.debug});
    r.area.mode=({authorities:"waterschap",country:"nl"})[v.mode]||"eigen";
    r.area.codes=v.authorities;r.area.how=v.mode==="bounds"?"rechthoek":"bestand";
    if(v.bounds.length)r.area.bounds=Object.fromEntries(["xmin","ymin","xmax","ymax"].map((k,i)=>[k,+v.bounds[i]]));
    r.area.file=v.area_file;r.area.layer=v.area_layer;
    for(const o of v.extra_options){
      if(o.flag==="eigen-hydamo")Object.assign(r.network,{source:"eigen",hydamo:o.value});
      else if(o.flag==="brandlagen-config")loadBrand(r.brand,d.brand);
      else if(known[o.flag])r.settings[known[o.flag]]=o.value;
      else (r.importedOptions??=[]).push(o);
    }
  }
  if(d.upstream){
    const a=d.upstream;r.basis=a.basis;r.status="voltooid";
    r.name=a.basis.split(/[\\/]/).pop();Object.assign(r.analyses,{upstream:true,upstreamTargets:a.targets==="all"?"alle-stuwen":a.goals,goalLayer:a.goalLayer,withLines:a.lines,withSub:a.parts,inlets:a.inlets==="none"?"open":"inherit"});
    if(a.inlets==="file")throw Error("Dit losse script bevat een afzonderlijke inlaatlaag. Open de basisrun en kies het bijbehorende beheerbestand.");
  }
  const basis=r.basis?await command("network",{path:r.basis}):null;
  r.analyses.goals??=[];
  r.wvOwned=false;
  const network=basis?readCompletedBasis(r,basis):null;
  if(d.waterverdeling)applyInput(r,d.waterverdeling,network?.lines||[]);
  delete r.reopenWarning;
  if(d.verwijderde_scenarios?.length){
    r.reopenWarning="Ontbrekende scenario’s in de actuele waterverdeling: "+d.verwijderde_scenarios.join(", ")+". Kies opnieuw welke afvoerkaarten je wilt maken.";
  }
  clearRun();
  S.run=r;S.areaSeen=true;S.ifExists=r.basis?"analyse":d.when||"hervatten";
  if(network)applyNetwork(network);
  else areaLabel();
  await refreshArea();rememberRunSetup();go("home");
}
function clearRun() { areaPreview=null; LINES=[];LINES_BY_KEY.clear();WORK_BY_CODE.clear();WORKS=[];WCODE=[];PREVIOUS=[];regionKey="";S.selected=null;S.scen=null;S.mapScen=null;S.goalPick=false;S.group=null;S.listSelection=null;S.listType="";S.listReview=false;S.listSort=null;S.listQuery="";S.listReturn=false; }
const newRun=ACT.new;
ACT.new=()=>changeRun(()=>{clearRun();S.areaSeen=false;newRun();rememberRunSetup();refreshArea();});
function readCompletedBasis(run,data){
  run.status="voltooid";
  run.basisSettings=data.basis_settings||{};
  run.area.label=data.scope;
  run.hasBasisInlets=Boolean(data.basis_inlets||run.analyses.inlets==="inherit");
  const codes=run.basisSettings.waterbeheercode;
  run.area.codes=codes?String(codes).split(","):data.scope.match(/\d+/g)||[];
  return readNetwork(data);
}
ACT.opendone=path=>changeRun(async()=>{
  const data=path?await command("network",{path}):await command("basis");
  if(data.cancelled)return;
  const r=freshRun("new");r.basis=data.path;r.name=data.name;
  const network=readCompletedBasis(r,data);
  clearRun();S.run=r;S.ifExists="analyse";
  applyNetwork(network);
  await refreshArea();rememberRunSetup();go("home");
});
ACT.pickhydamo=attempt(async()=>{const v=await call("browse",{layer:"afwateringseenheden",flag:"eigen-hydamo"});if(v.error)throw Error(v.error);if(v.path){S.run.network.hydamo=v.path;render();}});
ACT.pickarea=attempt(async()=>{const d=await call("polygon_file");if(d.path){Object.assign(S.run.area,{file:d.path,layers:d.layers,layer:d.layers[0]});areaLabel();render();}});
ACT.drawsave=attempt(async()=>{const a=S.run.area;const d=await call("draw_save",{coordinates:a.draw.map(p=>sch2ll(...p))});if(d.path){Object.assign(a,{file:d.path,layer:d.layer,saved:true,savedOutline:JSON.stringify(a.draw)});render();}return !!d.path;});
function loadBrand(b,d){
  if(!d?.path)return;
  b.file=d.path;b.layers=brandDefaults().map(l=>({...l,on:false}));b.own=[];
  for(const entry of d.config.lagen||[]){
    const val=entry.brandwaarde??d.config.defaults?.brandwaarde;
    const prio=entry.prioriteit??d.config.defaults?.prioriteit??null;
    if(entry.bron){const item=b.layers.find(l=>l.bron===entry.bron);if(!item)throw Error("Onbekende bron: "+entry.bron);Object.assign(item,{value:val,prio,on:true});}
    else b.own.push({path:entry.path,layer:entry.layer,value:val,prio,on:true});
  }
  b.iso=d.config.geisoleerde_branddiepte_m??10;b.saved=true;b.loaded=true;
}
ACT.pickbrand=attempt(async()=>{
  const d=await choose("brand");if(!d.path)return;
  loadBrand(S.run.brand,d);
  render();
});
ACT.addownbrand=attempt(async()=>{const f=await choose("own");if(!f.path)return;
  dialog("<h2>Kies een laag</h2><select id='ownlayer'>"+f.layers.map(l=>"<option>"+esc(l)+"</option>").join("")+"</select>",[["Annuleren",""],["Toevoegen","primary",()=>{S.run.brand.own.push({path:f.path,layer:$("ownlayer").value,value:-1,prio:0,on:true});S.run.brand.saved=false;render();}]]);
});
ACT.savebrand=attempt(async()=>{const d=await command("save-brand",{toml:brandToml()});if(d.path){S.run.brand.file=d.path;S.run.brand.saved=true;render();}return !!d.path;});
function applyInput(r,d,lines) {
  const points=d.points.map(p=>{const [x,y]=ll2sch(...p.xy);const isAnchor=/^ANK-\d+-(BEGIN|EINDE)(-\d+)?$/.test(p.code) && ["begin","einde"].includes(p.aansl);
    return {...p,x,y,anker:isAnchor,naam:isAnchor?waterwayName(p.van||p.naar,lines):undefined};});
  const groups=d.groups.map(g=>{const [x,y]=g.xy?ll2sch(...g.xy):[0,0];return {...g,x,y,spot:!!g.xy,pos:Object.fromEntries(Object.entries(g.pos).map(([k,p])=>[k,ll2sch(...p)]))};});
  Object.assign(r,{source:d.path,wvFile:d.path,wvSaved:true,wvOwned:Boolean(d.owned),points,groups,scenarios:d.scenarios});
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
const pickRaster=attempt(async s=>{const d=await choose("raster");if(d.path){Object.assign(s.load,{type:"kaart",raster:"eigen",file:d.path});S.run.wvSaved=false;} render();});
ACT["open-goals"]=attempt(async()=>{
  const result=await choose("goals");
  if(!result.path)return;
  const useLayer=layer=>{
    S.run.analyses.upstream=true;
    S.run.analyses.upstreamTargets=result.path;
    S.run.analyses.goalLayer=layer;
    S.goalPick=false;
    render();
  };
  if(result.layers.length===1){useLayer(result.layers[0]);return;}
  dialog("<h2>Kies een puntenlaag</h2>",
    [["Annuleren",""],...result.layers.map(layer=>[layer,"",()=>useLayer(layer)])]);
});
let goalQueue=Promise.resolve();
function pickUpstreamPoint(screen){
  const run=S.run, analysis=run.analyses;
  const workIndex=nearWork(...screen);
  const nearest=workIndex===null?closestWaterway(...screen,POINT_SNAP_PX):null;
  if(workIndex===null&&!nearest){S.goalHint="Klik op een waterloop of kunstwerk.";drawMap();return;}
  const pick={doel_id:crypto.randomUUID()};
  if(workIndex!==null){
    const [kind,x,y]=WORKS[workIndex];
    pick.xy=sch2ll(x,y);
    pick.work={code:WCODE[workIndex],kind:WTYPE[kind]};
    pick.name=pick.work.kind+" "+pick.work.code;
  }else{
    pick.xy=sch2ll(...ps(...nearest.point));
    pick.segment_id=nearest.line.segment;
  }
  goalQueue=goalQueue.then(async()=>{
    if(S.run!==run)return;
    pick.name??=`Punt ${analysis.goals.length+1} op ${nearest.line.label}`;
    try{
      await command("goal-propose",{path:run.basis,pick});
      if(S.run!==run)return;
      analysis.goals.push(pick);
      S.goalHint="";
      render();
    }catch(error){toast(error.message);}
  });
}
function payload(){
  const r=S.run,a=r.area,st=r.settings;
  const extra=(r.importedOptions||[]).filter(o=>!["inlaten-doorlaten","classificatielaag","classificatieveld"].includes(o.flag));
  const set=(flag,value)=>{if(value!==""&&value!=null&&value!==false)extra.push({layer:"afwateringseenheden",flag,value});};
  if(r.network.source==="eigen"){
    if(!r.network.hydamo)throw Error("Kies de eigen HyDAMO-levering.");
    set("eigen-hydamo",r.network.hydamo);
  }
  if(usesBrandConfig(r.brand))set("brandlagen-config",r.brand.file);
  if(st.dem!=="min")set("dem-resampling",st.dem);if(st.duiker!=="0.5")set("duiker-tolerance",st.duiker);
  if(Number(st.snapafstand??1)!==1)set("waterloop-snapafstand",st.snapafstand);
  set("max-aansluitlengte",st.aansluit);if(st.complex!=="100")set("max-complex-routelengte",st.complex);
  set("rijkswateren-url",st.rws);
  if(a.mode==="waterschap"){
    set("met-rijkswateren",st.metRws);
    set("overige-waterschappen",st.overige);
  }
  const production={mode:a.mode==="waterschap"?"authorities":a.mode==="nl"?"country":({bestand:"file",rechthoek:"bounds",teken:"draw"})[a.how],
    authorities:a.codes,bounds:Object.values(a.bounds),area_file:a.file,area_layer:a.layer,drawing_saved:a.saved&&a.savedOutline===JSON.stringify(a.draw),
    layers:["afwateringseenheden"],run_id:r.name,workers:st.workers,extra_options:extra,offline:st.offline,refresh_sources:st.refresh,debug:st.debug,
    run_mode:S.ifExists==="overschrijven"?"overwrite":"resume",output_root:r.outputRoot||""};
  return {production,run:inputData(),when:S.ifExists};
}
function usesBrandConfig(brand){
  return brand.layers.some(layer=>layer.on)||brand.own.some(layer=>layer.on)
    ||brand.iso!==10||Boolean(brand.saved&&brand.loaded);
}
function willRunBasis(run){
  return !run.basis;
}
function pendingRunFiles(run){
  const area=run.area;
  const basis=willRunBasis(run);
  return {
    drawing:basis&&area.mode==="eigen"&&area.how==="teken"
      &&(!area.saved||area.savedOutline!==JSON.stringify(area.draw)),
    brand:basis&&!run.brand.saved&&usesBrandConfig(run.brand),
    water:!run.wvSaved,
  };
}
async function prepare(saveWaterAs=false){
  const files=pendingRunFiles(S.run);
  if(files.drawing&&!await ACT.drawsave())return false;
  if(files.brand&&!await ACT.savebrand())return false;
  if(files.water&&!await saveWaterverdeling(saveWaterAs))return false;
  return true;
}
function runSetup(){
  const {name,area,network,brand,settings,analyses,discharge,outputRoot}=S.run;
  const scenarios=S.run.scenarios.map(({code,calc,load,factor})=>({code,calc,load,factor}));
  return JSON.stringify({name,area,network,brand,settings,analyses,discharge,outputRoot,
    source:S.run.source,scenarios,mode:S.ifExists});
}
function rememberRunSetup(){
  S.savedSetup=runSetup();
}
function hasUnsavedScript(){
  return !!S.run && (!S.run.basis || hasAnalysis(S.run)) && S.savedSetup!==runSetup();
}
function hasUnsavedRunChanges(){
  return !!S.run && (!S.run.wvSaved || hasUnsavedScript());
}
function changeRun(open){
  if(S.saving||$("openrun").disabled)return;
  const setupChanged=hasUnsavedScript();
  const waterChanged=S.run&&!S.run.wvSaved;
  const proceed=attempt(async save=>{
    $("openrun").disabled=true;
    const workspace=document.querySelector("main");
    workspace.inert=true;
    try{
      if(save&&setupChanged){
        const issues=runReviewErrors(S.run);
        if(issues.length){showErrors(issues.flatMap(issue=>issue.messages),"Controleer de runinstellingen");return;}
        if(!(await saveRunScript(false,true))?.path)return;
      }else if(save&&waterChanged&&!await saveWaterverdeling(true)){
        return;
      }
      await open();
    }finally{
      workspace.inert=false;
      $("openrun").disabled=false;
    }
  });
  if(!hasUnsavedRunChanges())return proceed(false);
  const files=[];
  if(waterChanged)files.push("de waterverdeling als een afzonderlijk GeoPackage");
  if(setupChanged)files.push("de runinstellingen in een runscript");
  dialog("<h2>Niet bewaarde wijzigingen</h2><p>Bewaar "+files.join(" en ")+" voordat je van run wisselt.</p>",[
    ["Annuleren",""],
    ["Doorgaan zonder bewaren","",()=>proceed(false)],
    ["Bewaren en doorgaan","primary",()=>proceed(true)],
  ]);
}
window.addEventListener("beforeunload",event=>{
  if(hasUnsavedRunChanges()){
    event.preventDefault();
    event.returnValue="";
  }
});

function missingGroupWaterways(run){
  const scenarios=run.scenarios.filter(s=>s.calc);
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
  const scenarioErrors=run.scenarios.flatMap(s=>scenErrors(s).map(message=>`Scenario ${s.code}: ${message}`));
  const distributionErrors=allErrors().filter(message=>!scenarioErrors.includes(message));
  distributionErrors.push(...missingGroupWaterways(run));
  if(scenarioErrors.length)issues.push({target:"scenarios",messages:scenarioErrors});
  if(distributionErrors.length)issues.push({target:"points",messages:distributionErrors});
  if(willRunBasis(run)){
    const area=run.area;
    const distance=Number(run.settings.snapafstand??1);
    if(!Number.isFinite(distance)||distance<0)
      issues.push({target:"settings",messages:["Kies een snapafstand van minimaal 0 m."]});
    if(area.mode==="eigen"&&area.how==="teken"&&!area.closed)
      issues.push({target:"area",messages:["Sluit de getekende polygoon."]});
    if(run.network.source==="eigen"&&!run.network.hydamo)
      issues.push({target:"network",messages:["Kies de eigen HyDAMO-levering."]});
  }
  if(run.analyses.upstream&&run.analyses.upstreamTargets==="punten"&&!run.analyses.goals.length)
    issues.push({target:"upstream",messages:["Kies minstens één punt voor Afstroomgebieden."]});
  return issues;
}

function reviewFooter(disabled,note){
  const files=pendingRunFiles(S.run);
  const waiting=disabled||S.saving;
  foot(`<button class="btn" data-act="save" ${waiting?"disabled":""}>Alleen opslaan</button>
    <button class="btn primary" data-act="start" ${waiting?"disabled":""}>${files.water||files.drawing||files.brand?"Bewaren en starten":"Starten"}</button>`,note);
}

V.script=()=>{
  const r=S.run, selected=r.scenarios.filter(s=>s.calc), items=[];
  if(willRunBasis(r)){
    items.push(["Basisrun",r.area.label+" · "+(r.network.source==="eigen"?"Eigen HyDAMO":"GKW + rijkswateren")]);
  }
  if(selected.length){
    items.push(["Afvoerkaarten",selected.map(s=>s.code).join(", ")+" + één QGIS-kaart"]);
  }
  if(r.discharge.replay.length)items.push(["Afvoerkaarten opnieuw",r.discharge.replay.join(", ")]);
  if(r.analyses.upstream)items.push(["Afstroomgebieden",upstreamSummary(r)]);
  const summaries=items.map(([label,value])=>`<div class="run-check-item"><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join("");
  $("body").innerHTML=`<section class="run-check">${screenHeader("script","Controleren",{back:"home"})}
    <h3>Dit gaat er draaien</h3><dl class="run-check-items">${summaries}</dl>
    <ul class="run-check-list" id="run-checks" aria-live="polite"></ul>
    <div class="field"><label class="l" for="rn">Runnaam</label>
      <input id="rn" type="text" value="${esc(r.name)}" ${r.basis?"disabled":""}></div>
    ${r.basis?"":`<div class="field" id="run-existing" ${r.status==="mislukt"?"":"hidden"}><label class="l" for="ie">Als de run al bestaat</label>
      <select id="ie"><option value="hervatten">Hervatten</option><option value="overschrijven">Overschrijven</option></select>
    </div>`}
    <details><summary>Script bekijken</summary><pre id="scriptText"></pre>
      <details id="full-script" hidden><summary>Afzonderlijke opdrachten</summary><pre></pre></details>
    </details></section>`;
  const checks=$("run-checks"), pre=$("scriptText"), full=$("full-script"), name=$("rn");
  const mode=$("ie"), existing=$("run-existing");
  if(mode){
    mode.value=S.ifExists;
    mode.onchange=()=>{S.ifExists=mode.value;render();};
  }
  let revision=0;
  async function checkScript(){
    const current=++revision;
    const issues=runReviewErrors(r);
    const warnings=[];
    const files=pendingRunFiles(r);
    if(files.water)warnings.push(r.wvOwned
      ?`Waterverdeling heeft niet bewaarde wijzigingen. Starten bewaart ze eerst in <code>${esc(rasterName(r.wvFile))}</code>.`
      :"Waterverdeling heeft niet bewaarde wijzigingen. Starten laat je eerst een bestand kiezen.");
    if(files.drawing)warnings.push("De getekende polygoon krijgt een definitief pad bij het bewaren.");
    if(files.brand)warnings.push("De brandlagen krijgen een definitief pad bij het bewaren.");
    checks.innerHTML=issues.map(({target,messages})=>`<li class="bad">${esc(messages.join(" · "))}
      <button class="vp-link" data-go="${target}">Bekijken</button></li>`).join("")
      +warnings.map(message=>`<li class="warn">${message}</li>`).join("");
    full.hidden=true;
    if(issues.length){
      pre.textContent="Los eerst de fouten op.";
      reviewFooter(true,"Los eerst de fouten op.");
      return;
    }
    pre.textContent="Script controleren…";
    reviewFooter(true);
    try{
      const data=await command("preview",{
        ...payload(),
        previewDrawing:files.drawing?r.area.draw.map(p=>sch2ll(...p)):null,
        previewBrand:files.brand?brandToml():null,
      });
      if(current!==revision||!pre.isConnected)return;
      if(existing)existing.hidden=!(r.status==="mislukt"||data.existing);
      pre.textContent=data.script;
      if(data.steps&&data.steps!==data.script){full.querySelector("pre").textContent=data.steps;full.hidden=false;}
      if(!warnings.length)checks.innerHTML='<li class="ok">Alles is bewaard en klopt.</li>';
      reviewFooter(false);
    }catch(error){
      if(current!==revision||!pre.isConnected)return;
      checks.insertAdjacentHTML("afterbegin",`<li class="bad">${esc(error.message)} <button class="vp-link" data-go="home">Bekijken</button></li>`);
      pre.textContent=error.message;
      reviewFooter(true,"Los eerst de fouten op.");
    }
  }
  let nameTimer;
  name.oninput=name.onchange=()=>{
    if(r.name===name.value.trim())return;
    r.name=name.value.trim();
    ++revision;
    reviewFooter(true);
    clearTimeout(nameTimer);
    nameTimer=setTimeout(()=>{if(pre.isConnected)checkScript();},250);
  };
  checkScript();
};
ACT.script=()=>{if(!S.run.basis||hasAnalysis(S.run))go("script");};
async function saveRunScript(start,saveWaterAs=false){
  if(!await prepare(saveWaterAs))return;
  const result=await command("save",{...payload(),start});
  if(result.path)rememberRunSetup();
  return result;
}
async function doSave(start){
  if(S.saving||S.view!=="script")return;
  const issues=runReviewErrors(S.run);
  if(issues.length){render();return;}
  S.saving=true;
  $("openrun").disabled=true;
  reviewFooter(true,"Bezig met opslaan…");
  try{
    const d=await saveRunScript(start);
    if(d?.path){
      dialog("<h2>"+(d.started?"Run gestart":"Runscript opgeslagen")+"</h2><p>"+esc(d.path)+"</p>",[["Sluiten","primary"]]);
    }
  }finally{
    S.saving=false;
    $("openrun").disabled=false;
    render();
  }
}
ACT.save=attempt(()=>doSave(false));ACT.start=attempt(()=>doSave(true));
async function refreshStoredRuns(){
  const data=await command("listed-runs");
  const list=$("stored-runs");
  list.replaceChildren();
  for(const run of data.runs||[]){
    const option=document.createElement("option");
    option.value="basis:"+run.path;
    option.textContent=(run.recent?"Laatst geopend · ":"")+run.name+" · "+run.scope;
    list.append(option);
  }
  list.hidden=!list.children.length;
}
$("openrun").onfocus=()=>refreshStoredRuns().catch(e=>toast(e.message));
$("openrun").onchange=attempt(async e=>{
  const value=e.target.value;
  e.target.value="";
  if(value==="new")return ACT.new();
  if(value==="done")return ACT.opendone();
  if(value.startsWith("basis:"))return ACT.opendone(value.slice(6));
  if(value==="file")return changeRun(openScript);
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
  $("dsname").dataset.resultsRoot=d.results_root||"";
  await refreshStoredRuns();
  defaults=await call("bootstrap");
  if(!S.run)fitCountry();
  if(S.run){regionKey="";areaLabel();await refreshArea();}
  render();
}
attempt(loadDesign)();
