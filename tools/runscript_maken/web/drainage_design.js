
// ---------- toestand ----------
// Het model volgt management_input.py (#117): één GeoPackage met de lagen
// scenario, inlaten_doorlaten en verdeelgroepen.
const KLASS={inlaat:"Inlaat",doorlaat:"Doorlaat",uitlaat:"Uitlaat",lozing:"Lozing"};
const FUNCTIE={"verdelen":"Verdelen","inlaten":"Inlaten","externe aanvoer":"Lozing","aanvullen":"m³/s altijd","rijkswaterinlaat":"Rijkswaterinlaat","begrenzen":"Begrenzen (maximum)"};
const POINT_RULES={debiet:"m³/s gevraagd",pct:"%",max:"m³/s max",altijd:"m³/s altijd",extern:"m³/s erbij"};
function pointRule(p,scenario){
  const cell=p.vals[scenario];
  if(!cell||(!cell.editing&&cell.v==null&&!cell.status))return "";
  const fn=cell.functie||p.functie;
  if(fn==="aanvullen"){
    return "altijd";
  }
  if(fn==="externe aanvoer"||fn==="rwzi")return "extern";
  if(fn==="begrenzen")return "max";
  return (cell.eenheid||p.eenheid)==="%"?"pct":"debiet";
}
const GROUP_RULES=[["%","Percentage (%)"],["m3/s","m³/s gevraagd"],["max","Maximaal debiet (m³/s)"]];
const S={view:"home",run:null,placing:null,selected:null,group:null,scen:null,ifExists:"hervatten"};
function pt(id,code,klass,functie,eenheid,aansl,van,naar,x,y,vals){return {id,code,klass,functie,eenheid,aansl,van,naar,x,y,vals:vals||{}};}
function standardScenarios(){return defaults?.scenario_defaults?.standard||[];}
function scenarioLabel(code){return standardScenarios().find(s=>s.code===code)?.label||code;}
function scenarioRow(code, saved, standard){
  const {mmd,factor}=standard||defaults?.scenario_defaults?.custom||{};
  return {
    code,original:null,factor,calc:false,
    ...saved,available:saved?.available??(!!saved||code==="alles_open"),
    load:{type:"vast",mmd,raster:"eigen",...saved?.load},
  };
}
function allScenarios(rows=[]){
  const saved=new Map(rows.map(s=>[s.code,s]));
  const standard=standardScenarios().map(definition=>{
    const row=scenarioRow(definition.code,saved.get(definition.code),definition);
    saved.delete(definition.code);
    return row;
  });
  return [...standard,...[...saved].map(([code,row])=>scenarioRow(code,row))];
}
function needsInlet(run, code){
  return code==="inlaten_dicht"&&!run.points.some(p=>p.klass==="inlaat"&&!p.uit);
}
function availableScenarios(run){
  return run?.scenarios.filter(s=>s.available!==false)||[];
}
function ruleScenarios(run){
  if(!run)return [];
  return run.scenarios.filter(s=>{
    if(["alles_open","inlaten_dicht"].includes(s.code))return false;
    return s.available!==false||run.points.some(point=>{
      const value=point.vals?.[s.code];
      return value?.v!=null||value?.status==="dicht";
    })||run.groups.some(group=>group.rules[s.code]?.active);
  });
}
function selectedDischarge(run){
  return availableScenarios(run).filter(s=>!needsInlet(run,s.code)&&s.calc&&!scenErrors(s).length);
}
const ALL_AREA_SCENARIOS="*";
function areaScenarioCodes(selection,scenarios){
  if(selection===ALL_AREA_SCENARIOS)return scenarios.map(s=>s.code);
  return Array.isArray(selection)?selection:selection?[selection]:[];
}
function areaScenarios(set,scenarios){
  const codes=areaScenarioCodes(set.scenario,scenarios);
  return scenarios.filter(s=>!needsInlet(S.run,s.code)&&codes.includes(s.code));
}
function selectedUpstream(run){
  const scenarios=availableScenarios(run);
  return (run.analyses.sets||[]).some(set=>areaScenarios(set,scenarios).length>0);
}
function freshRun(kind){
  const base={
    kind, name:"aa-en-maas-basis", status:"nieuw", area:{mode:"waterschap",codes:["38"],label:"Aa en Maas",how:"teken",draw:[],closed:false,bounds:{xmin:150000,ymin:375000,xmax:175000,ymax:395000},file:null,layer:"gebied"},
    network:{source:"gkw",hydamo:null,extraGoals:null}, brand:{iso:10,layers:brandDefaults().map(l=>({...l,on:false})),own:[]},
    settings:{workers:4,offline:false,refresh:false,debug:false,ahn:"",dem:"min",duiker:"0.5",snapafstand:null,aansluit:"",complex:"100",rws:"",metRws:false,overige:false},
    analyses:{sets:[]},
    discharge:{zip:false},
    wvFile:"waterverdeling.gpkg", wvLayer:"inlaten_doorlaten", wvField:"classificatie", wvSaved:true, points:[], groups:[], scenarios:allScenarios(),
  };
  return base;
}
// ---------- controle, gelijk aan management_input.py ----------
function pointErrors(p,s){if(p.uit)return [];const e=[], it=p.vals[s]; if(!it) return e;
  const has=it.v!==null&&it.v!==undefined&&it.v!=="";
  if(has&&!(+it.v>=0)) e.push("vul een getal van minimaal 0 in");
  if(it.editing&&!has&&!it.status)e.push("vul een waarde in");
  if(pointRule(p,s)==="pct"&&has&&+it.v>100) e.push("percentage tussen 0 en 100");
  if(it.status==="onbekend"&&has) e.push("laat de waarde leeg bij onbekend");
  if(it.status==="dicht"&&has&&+it.v!==0) e.push("gebruik 0 of leeg bij dicht");
  return e;}
function pointActive(p,s){if(p.uit)return false;const it=p.vals[s];return !!it&&((it.v!==null&&it.v!==undefined&&it.v!=="")||it.status==="dicht"||it.status==="onbekend");}
function skipped(g,s,c){return Boolean(g.skip&&Object.hasOwn(g.skip,s)&&g.skip[s].includes(c));}
function inLink(g,c,s){return (g.ins.includes(c)||g.outs.includes(c))&&g.rules[s]&&g.rules[s].active&&!skipped(g,s,c);}
function groupDestinations(g,s){return g.outs.filter(c=>!skipped(g,s,c));}
function groupRule(g,s,c,side="r"){
  const rule=g.rules[s]?.[side]?.[c];
  if(side==="r"&&!rule?.regel&&groupDestinations(g,s).length===1){
    return {regel:"restant",default:true};
  }
  if(rule?.regel==="dicht"){
    return {regel:"m3/s",v:0};
  }
  return rule||(side==="in"?{regel:"",default:true}:{regel:""});
}
function groupRuleChoices(g,scenario,side,rule){
  const options=side==="in"?[["","Alle aanvoer"]]:[["restant","Restant"]];
  if(!rule.regel&&side==="r"){
    options.unshift(["","Kies een regel"]);
  }
  return [...options,...GROUP_RULES];
}
function groupSteps(g){
  const messages=[];
  if(g.spot===false)messages.push("kies op de kaart waar het water wordt verdeeld");
  if(!g.ins.length)messages.push("kies een punt via Aanvoer kiezen");
  if(!g.outs.length)messages.push("kies een punt via Bestemming kiezen");
  return messages;
}
function groupErrors(g,s){const e=[], gs=g.rules[s]; if(!gs||!gs.active) return e;
  const ins=g.ins.filter(c=>!skipped(g,s,c)), outs=groupDestinations(g,s);
  if(g.ins.length&&!ins.length)e.push("Kies aanvoer voor dit scenario.");
  if(g.outs.length&&!outs.length)e.push("Kies een bestemming voor dit scenario.");
  const rows=outs.map(c=>groupRule(g,s,c));
  const pct=rows.filter(r=>r.regel==="%").reduce((a,r)=>a+(+r.v||0),0);
  if(pct>100+1e-9)e.push(`de percentages zijn samen ${nl(pct)} %, meer dan 100 %`);
  if(rows.filter(r=>r.regel==="restant").length>1) e.push("meerdere bestemmingen voor restant; houd één resttak");
  if(pct>=100-1e-9&&rows.some(r=>["m3/s","max"].includes(r.regel)&&+r.v>0)) e.push("100% en een positief debiet strijden om dezelfde aanvoer");
  for(const [codes,side] of [[ins,"in"],[outs,"r"]])for(const code of codes){
    const rule=groupRule(g,s,code,side);
    const error=distributionRuleError(rule);
    if(error)e.push(code+": "+error);
    if(rule.prio!=null&&(!["m3/s","max"].includes(rule.regel)||!(rule.v>0)||!Number.isInteger(rule.prio)||rule.prio<0)){
      e.push(code+": volgorde vereist een positief vast of maximaal debiet en een geheel getal");
    }
  }
  [...ins,...outs].forEach(c=>{const p=S.run.points.find(x=>x.code===c);if(p?.uit)e.push(c+" staat uit. Zet het punt aan of verwijder het uit deze verdeelregel.");
    else if(p&&pointActive(p,s))e.push(`${c} heeft in ${s} ook een eigen waarde in de lijst bij Waterverdeling; laat die leeg of zet de verdeelregel in ${s} uit`);});
  return e;}
function scenErrors(sc){
  const errors=[];
  if(sc.load.type==="vast"){
    if(!Number.isFinite(sc.load.mmd)||sc.load.mmd<0)errors.push("Vul een vaste afvoer van nul of hoger in.");
  }else{
    if(!Number.isFinite(sc.factor)||sc.factor<0)errors.push("Vul een rasterfactor van nul of hoger in.");
    if(!sc.load.file)errors.push("Kies een GeoTIFF.");
  }
  return errors;
}
function distributionErrors(r,codes){const out=[];
  const scenarios=ruleScenarios(r).filter(s=>codes.has(s.code));
  r.points.forEach(p=>scenarios.forEach(sc=>pointErrors(p,sc.code).forEach(m=>out.push(`${p.code}, ${sc.code}: ${m}`))));
  for(const g of r.groups){
    if(!scenarios.some(s=>g.rules[s.code]?.active))continue;
    const steps=groupSteps(g);
    steps.forEach(m=>out.push(`${g.name}: ${m}`));
    if(!steps.length)scenarios.forEach(sc=>groupErrors(g,sc.code).forEach(m=>out.push(`${g.name}, ${sc.code}: ${m}`)));
  }
  return out;}
// ---------- kaart: achtergrondtegels, zoomen, verschuiven ----------
// De kaart gebruikt een lokaal tekenvlak met omkeerbare omzetting naar WGS84.
const SCH={lon0:5.30,lat0:51.86,dlon:0.00088,dlat:0.00056};
const sch2ll=(x,y)=>[SCH.lon0+x*SCH.dlon,SCH.lat0-y*SCH.dlat], ll2sch=(lon,lat)=>[(lon-SCH.lon0)/SCH.dlon,(SCH.lat0-lat)/SCH.dlat];
const TS=256;
function ll2w(lon,lat,z){const n=TS*2**z,s=Math.sin(lat*Math.PI/180);return [n*(lon+180)/360,n*(0.5-Math.log((1+s)/(1-s))/(4*Math.PI))];}
function w2ll(x,y,z){const n=TS*2**z,k=Math.PI-2*Math.PI*y/n;return [x/n*360-180,180/Math.PI*Math.atan(Math.sinh(k))];}
const BG={
 osm:{label:"OpenStreetMap",url:"tiles/streets/{z}/{x}/{y}",max:19,attr:"© OpenStreetMap-bijdragers"},
 luchtfoto:{label:"Luchtfoto (PDOK)",url:"tiles/aerial/{z}/{x}/{y}",max:21,attr:"© Beeldmateriaal Nederland · actueel 8 cm"}};
// Vergroot de laatste beschikbare tegel zonder hogere tegelniveaus op te vragen.
const maxMapZoom=()=>BG[M.bg].max+2;
const M={z:9.6,c:sch2ll(400,350),bg:"osm",pop:null,w:800,h:700,drag:null,moved:false,hover:null,fitted:false};
function sp(x,y){const [lon,lat]=sch2ll(x,y),[wx,wy]=ll2w(lon,lat,M.z),[cx,cy]=ll2w(M.c[0],M.c[1],M.z);return [wx-cx+M.w/2,wy-cy+M.h/2];}
function ps(sx,sy){const [cx,cy]=ll2w(M.c[0],M.c[1],M.z),[lon,lat]=w2ll(sx-M.w/2+cx,sy-M.h/2+cy,M.z);return ll2sch(lon,lat);}
function projPath(d){return d.replace(/(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)/g,(_,x,y)=>sp(+x,+y).map(v=>v.toFixed(1)).join(","));}
function local(e){const b=$("map").getBoundingClientRect();return [e.clientX-b.left,e.clientY-b.top];}
function zoomAt(z,sx,sy){z=Math.max(5,Math.min(maxMapZoom(),z));const at=ps(sx,sy);M.z=z;const [a,b]=sp(...at);
  const [cx,cy]=ll2w(M.c[0],M.c[1],M.z);M.c=w2ll(cx+(a-sx),cy+(b-sy),M.z);drawMap();}
function fitBox(xs,ys,pad){const x0=minValue(xs)-pad,x1=maxValue(xs)+pad,y0=minValue(ys)-pad,y1=maxValue(ys)+pad;M.c=sch2ll((x0+x1)/2,(y0+y1)/2);
  for(let z=16;z>=5;z-=0.2){M.z=z;const a=sp(x0,y0),b=sp(x1,y1);if(b[0]-a[0]<M.w*0.8&&b[1]-a[1]<M.h*0.8)break;}drawMap();}
function fitCountry(){
  const ring=pathFor(defaults?.country?.geometry),xs=[],ys=[];
  ring.replace(/(-?[\d.]+),(-?[\d.]+)/g,(_,x,y)=>{xs.push(+x);ys.push(+y);});
  if(xs.length){fitBox(xs,ys,0);return;}
  if(AREA){fitArea();return;}
  M.c=[5.3,52.1];M.z=7;drawMap();
}
function groupXY(g){const r=S.run,xs=[g.x],ys=[g.y];[...g.ins,...g.outs].forEach(c=>{const q=r.points.find(x=>x.code===c),p=q?[q.x,q.y]:g.pos&&g.pos[c];if(p){xs.push(p[0]);ys.push(p[1]);}});return [xs,ys];}
function fitGroup(g){const [xs,ys]=groupXY(g);fitBox(xs,ys,40);}
function fitArea(){const xs=[],ys=[];AREA.replace(/(-?[\d.]+),(-?[\d.]+)/g,(_,x,y)=>{xs.push(+x);ys.push(+y);});
  M.c=sch2ll((minValue(xs)+maxValue(xs))/2,(minValue(ys)+maxValue(ys))/2);
  const maxZoom=S.run?.basis?BG[M.bg].max:15;
  for(let z=maxZoom;z>=7;z-=0.2){M.z=z;const a=sp(minValue(xs),minValue(ys)),b=sp(maxValue(xs),maxValue(ys));if(b[0]-a[0]<M.w*0.86&&b[1]-a[1]<M.h*0.86)break;}drawMap();}
let AREA="", areaPreview=null, LINES=[], WORKS=[], WCODE=[];
const MIN_WORKS_ZOOM=12;
const WORK_BY_CODE=new Map();

function editingGroup(){
  return S.view==="groups"&&S.group;
}
function openGroup(id, fromMap=false, scenario=null, editScenario=false){
  const group=S.run.groups.find(g=>g.id===id);
  if(!group)return;
  S.balanceScen=null;S.vpExampleOpen=false;S.vpExampleScenario=null;
  if(scenario)S.balanceScen=scenario;
  S.selected=null;S.group=id;S.destination=null;S.linkStep=null;
  if(group.spot===false)S.linkStep="spot";
  S.view="groups";S.pickWl=null;S.placing=null;S.exitPick=null;M.pop=null;
  S.listSelection={id};
  $("lyPts").checked=true;
  if(editScenario){
    if(group.spot!==false&&group.rules[scenario]?.active){
      const destinations=groupDestinations(group,scenario);
      if(destinations.length===1)S.destination=destinations[0];
      else if(!group.outs.length){
        S.linkStep=group.ins.length?"out":"in";
        $("lyLines").checked=true;
      }
    }
  }
  render();
  revealStep("water");
  if(editScenario&&S.destination)focusConnectionRule(S.destination,scenario,"r");
  else if(S.linkStep)document.querySelector(`[data-linkstep="${S.linkStep}"]`)?.focus();
  if(!fromMap&&group.spot!==false){
    fitGroup(group);
  }
}
const WTYPE={S:"stuw",G:"gemaal",D:"duiker",A:"afsluitmiddel",K:"kunstwerk"};
const CSS_PX_PER_MM=96/25.4;
function mapScale(){
  const metresPerPixel=40075016.686*Math.cos(M.c[1]*Math.PI/180)/(TS*2**M.z);
  return metresPerPixel*CSS_PX_PER_MM*1000;
}
function structureMarkup(kind,inlet,x,y,scale){
  const symbol=inlet&&["S","G","A"].includes(kind)?kind+"-in":(["G","S","D"].includes(kind)?kind:"K");
  const fraction=Math.max(0,Math.min(1,Math.log10(scale/20000)));
  const [detail,overview]=({G:[6,2.9],S:[5.4,2.5],D:[4.5,2.3]})[kind]||[5.4,1.5];
  let mm=detail+(overview-detail)*fraction;
  if(symbol.endsWith("-in")){
    const relative=Math.max(0,Math.min(1,(scale-26000)/(250000-26000)));
    mm=8+((kind==="G"?5.5:5)-8)*relative**.42;
  }
  const size=Math.max(12,mm*CSS_PX_PER_MM);
  const opacity=kind==="D"?1-.6*fraction:1;
  return `<use class="mk" href="#work-${symbol}" x="${x-size/2}" y="${y-size/2}" width="${size}" height="${size}" opacity="${opacity}" pointer-events="none"/>`;
}
const KCOL={inlaat:"#1d6b3a",doorlaat:"#115d59",uitlaat:"#a3262a",lozing:"#6525a5"};
// Houd de symbolen gelijk aan de QGIS-laag Verdeelregels. Een groepsregel
// vervangt de puntregel. Bij "Geen scenario" blijven de objecten zichtbaar.
function mapRule(point,scenario){
  if(!scenario||point.anker||point.uit||linkOf(point,scenario))return null;
  if(scenario==="alles_open")return "open";
  if(scenario==="inlaten_dicht")return point.klass==="inlaat"?"dicht":"open";
  const cell=point.vals[scenario];
  if(cell?.status==="dicht"||cell?.v===0)return "dicht";
  return cell?.v==null?"open":pointRule(point,scenario)||"open";
}
function mapRuleSymbol(rule,x,y,scale){
  // CSS-pixels blijven onafhankelijk van de pixeldichtheid van het scherm.
  const fraction=Math.max(0,Math.min(1,(scale-26000)/224000));
  const size=Math.max(16,(5.9-2.1*fraction)*CSS_PX_PER_MM);
  return `<use class="rule-symbol" href="#rule-${rule}" x="${x-size/2}" y="${y-size/2}" width="${size}" height="${size}"/>`;
}
function closedRule(r){return r?.regel==="dicht"||r?.v===0;}
function ruleLabel(r){return r?distributionRuleText(r):"Restant";}
function drawing(){const r=S.run;return r&&S.view==="area"&&r.area.mode==="eigen"&&r.area.how==="teken";}
function drawingSaved(area){
  return Boolean(area.closed&&area.saved&&area.file&&area.layer&&area.savedOutline===JSON.stringify(area.draw));
}
function updateDrawingActions(){
  const actions=$("draw-actions");
  actions.hidden=!drawing()||!S.run.area.draw.length;
  if(actions.hidden)return;
  const area=S.run.area;
  const undo=actions.querySelector("[data-act=drawundo]");
  undo.title=area.closed?"Sluiting ongedaan maken":"Punt terug";
  undo.setAttribute("aria-label",undo.title);
  actions.querySelector("[data-act=drawclose]").disabled=area.closed||area.draw.length<3;
}
function positionDrawingActions(){
  const actions=$("draw-actions"),points=S.run?.area.draw;
  if(actions.hidden||!points?.length)return;
  const [x,y]=sp(...points.at(-1)),[firstX,firstY]=sp(...points[0]);
  const width=actions.offsetWidth,height=actions.offsetHeight,edge=6,gap=18;
  const left=Math.max(edge,Math.min(x-width/2,M.w-width-edge));
  const above=y-gap-height,below=y+gap;
  const coversFirst=firstX>=left-gap&&firstX<=left+width+gap&&firstY>=above-gap&&firstY<y;
  const top=above<edge||(coversFirst&&below+height<=M.h-edge)?below:above;
  actions.style.left=left+"px";
  actions.style.top=Math.max(edge,Math.min(top,M.h-height-edge))+"px";
}
function rectMode(){const r=S.run;return r&&S.view==="area"&&r.area.mode==="eigen"&&r.area.how==="rechthoek";}
// De achtergrond en bestanden delen de lokale webserver. Reserveer verbindingen
// voor de invoer, ook als de tegelserver traag is. Behoud tegels bij hertekenen.
function loadVisibleTiles(){
  const tiles=$("tiles");
  let free=3-tiles.querySelectorAll("img[data-loading]").length;
  for(const image of tiles.querySelectorAll("img:not([src])")){
    if(free--<=0)break;
    image.dataset.loading="true";
    image.onload=image.onerror=()=>{
      delete image.dataset.loading;
      loadVisibleTiles();
    };
    image.src=image.dataset.tile;
  }
}
function drawTiles(){
  const el=$("tiles"),bg=BG[M.bg];
  const tz=Math.min(bg.max,Math.floor(M.z+0.3)),sc=2**(M.z-tz),[cx,cy]=ll2w(M.c[0],M.c[1],tz);
  const x0=Math.floor((cx-M.w/2/sc)/TS),x1=Math.floor((cx+M.w/2/sc)/TS);
  const y0=Math.floor((cy-M.h/2/sc)/TS),y1=Math.floor((cy+M.h/2/sc)/TS);
  const stale=new Map([...el.children].map(image=>[image.dataset.tile,image]));
  const size=(TS*sc+0.5).toFixed(1)+"px";
  for(let x=x0;x<=x1;x++)for(let y=y0;y<=y1;y++){
    const url=bg.url.replace("{z}",tz).replace("{x}",x).replace("{y}",y);
    let image=stale.get(url);
    if(image)stale.delete(url);
    else{
      image=document.createElement("img");
      image.alt="";image.draggable=false;image.dataset.tile=url;
      el.appendChild(image);
    }
    image.style.left=((x*TS-cx)*sc+M.w/2).toFixed(1)+"px";
    image.style.top=((y*TS-cy)*sc+M.h/2).toFixed(1)+"px";
    image.style.width=image.style.height=size;
  }
  for(const image of stale.values()){
    image.onload=image.onerror=null;
    image.removeAttribute("src");
    image.remove();
  }
  loadVisibleTiles();
}
// Teken de pijl op het langste zichtbare rechte stuk, ook als beide uiteinden buiten beeld liggen.
function waterwayArrow(points,width,height){
  let longest=0, midX, midY, unitX, unitY;
  for(let i=1;i<points.length;i++){
    const [x,y]=points[i-1], dx=points[i][0]-x, dy=points[i][1]-y;
    if((!dx&&(x<0||x>width))||(!dy&&(y<0||y>height)))continue;
    let start=0,end=1;
    if(dx){
      const a=-x/dx,b=(width-x)/dx;
      start=Math.max(start,Math.min(a,b));end=Math.min(end,Math.max(a,b));
    }
    if(dy){
      const a=-y/dy,b=(height-y)/dy;
      start=Math.max(start,Math.min(a,b));end=Math.min(end,Math.max(a,b));
    }
    const length=Math.hypot(dx,dy), visible=length*(end-start);
    if(visible<=longest)continue;
    longest=visible;
    midX=x+(start+end)*dx/2;midY=y+(start+end)*dy/2;
    unitX=dx/length;unitY=dy/length;
  }
  if(!longest)return "";
  const size=Math.max(1.5,Math.min(5,longest/3));
  const ux=unitX*size,uy=unitY*size;
  const xy=(x,y)=>x.toFixed(2)+","+y.toFixed(2);
  return "M"+xy(midX+ux,midY+uy)+"L"+xy(midX-ux-.65*uy,midY-uy+.65*ux)+"L"+xy(midX-ux+.65*uy,midY-uy-.65*ux)+"Z";
}
function drawMap(){
  const m=$("map"); M.w=m.clientWidth||800; M.h=m.clientHeight||700;
  const r=S.run;
  if(r!==M.runRef){M.runRef=r;M.fitted=false;}
  if(r&&AREA&&!M.fitted){M.fitted=true;fitArea();return;}
  if(r&&M.centerOn){const q=r.points.find(x=>x.id===M.centerOn);M.centerOn=null;if(q){const [x,y]=sp(q.x,q.y);if(x<M.w*.12||x>M.w*.88||y<M.h*.12||y>M.h*.88){M.c=sch2ll(q.x,q.y);}}}
  drawTiles(); $("attr").textContent=BG[M.bg].attr;
  const wvView=["points","point","groups","scenarios"].includes(S.view), showNet=r&&(canUseBasis(r)||wvView), sat=M.bg==="luchtfoto";
  const showInput=wvView||(S.view==="home"&&["water","3B"].includes(S.step));
  const targets=S.view==="upstream"?[...(r.analyses.sets||[]),r.analyses.subareas].filter(Boolean):[];
  refreshMapSources(r,targets);
  const stuwen=targets.some(set=>set.source==="alle-stuwen");
  const goalPoints=targets.flatMap(set=>{
    const preview=areaGoalPreviews.get(set);
    return set.source==="puntenbestand"&&set.path&&preview?.path===set.path&&preview.layer===set.layer?preview.coordinates||[]:[];
  });
  const extra=S.view==="network"&&r.network.extraGoals?areaGoalPreviews.get(r.network.extraGoals):null;
  if(extra?.coordinates)goalPoints.push(...extra.coordinates);
  const goalCount=goalPoints.length+(stuwen?WORKS.filter(([t])=>t==="S").length:0);
  const p=[`<svg id="ov" width="${M.w}" height="${M.h}" xmlns="http://www.w3.org/2000/svg"><defs>
    ${Object.entries(FLOW_COLORS).map(([direction,color])=>`<marker id="flow-${direction}" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="10" markerHeight="10" markerUnits="userSpaceOnUse" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="${color}"/></marker>`).join("")}
    </defs>`];
  const raster=selectedRaster(r);
  drawRasterPreview(p,raster);
  const ar=r&&r.area, own=ar&&ar.mode==="eigen"&&!r.basis;
  // De tegelomtrek van een berekend model dient alleen om de kaart te centreren.
  if(r&&!r.basis&&!(S.view==="area"&&ar.mode==="waterschap")) p.push(`<path class="area-preview" d="${projPath(AREA)}" fill="rgb(47 93 82 / .06)" stroke="${sat?"#fff":"#2f5d52"}" stroke-width="${own?1.5:3}" ${own?'stroke-dasharray="6 5"':""}/>`);
  if(r&&S.view==="area"&&ar.mode==="waterschap"&&defaults) for(const f of defaults.authorities.features){
    const c=f.properties.code, d=projPath(pathFor(f.geometry));
    p.push(`<path d="${d}" data-authority="${esc(c)}" class="authority-shape${ar.codes.includes(c)?" selected":""}"/>`);
  }
  if(own&&ar.how==="teken"&&ar.draw.length){const pts=ar.draw.map(q=>sp(...q).join(",")).join(" ");
    p.push(ar.closed?`<polygon points="${pts}" fill="rgba(208,109,0,.18)" stroke="#d06d00" stroke-width="3"/>`:`<polyline points="${pts}" fill="none" stroke="#d06d00" stroke-width="3"/>`);
    if(!ar.closed&&M.hover){const last=sp(...ar.draw[ar.draw.length-1]),near=nearFirst(M.hover);const to=near?sp(...ar.draw[0]):M.hover;p.push(`<line x1="${last[0]}" y1="${last[1]}" x2="${to[0]}" y2="${to[1]}" stroke="#d06d00" stroke-width="2" stroke-dasharray="6 4"/>`);}
    ar.draw.forEach((q,i)=>{const [x,y]=sp(...q),first=i===0&&!ar.closed&&ar.draw.length>=3;p.push(`<circle cx="${x}" cy="${y}" r="${first?8:5}" fill="${first?"#d06d00":"#fff"}" stroke="#d06d00" stroke-width="2.5"/>`);});}
  if(own&&ar.how==="rechthoek"&&areaPreview?.extent){const [[x1,y1],[x2,y2]]=areaPreview.extent;
    if(x2>x1&&y2>y1){const a=sp(x1,y1),b=sp(x2,y2);p.push(`<rect x="${a[0]}" y="${a[1]}" width="${b[0]-a[0]}" height="${b[1]-a[1]}" fill="rgba(208,109,0,.18)" stroke="#d06d00" stroke-width="3"/>`);}}
  if(own&&ar.how==="bestand"&&ar.file&&areaPreview) p.push(`<path d="${projPath(areaPreview.path)}" fill="rgba(208,109,0,.18)" stroke="#d06d00" stroke-width="3"/>`);
  const selP=r&&S.view==="points"&&r.points.find(x=>x.id===S.selected);
  const bounds = mapBounds();
  const pickingNetwork = S.placing || S.pickWl || (editingGroup() && !S.exitPick && S.linkStep);
  M.pickableLines=[];
  const lineColor=sat?"#9cdaef":"#658da1";
  const lineWidth=Math.max(1.6,Math.min(2.4,1.6+(M.z-10)*.15));
  const scale=mapScale();
  if(r&&$("lyLines").checked){
    const paths=[], arrows=[];
    const candidates=S.pickWl==="passage"&&selP?passageOptions(selP):[];
    const alternatives=new Set(candidates.flatMap(pair=>[pair.source,pair.target]).filter(segment=>
      segment!==S.passageStart&&candidates.filter(pair=>pair.source===segment||pair.target===segment).length===1));
    if(!alternatives.size)for(const pair of candidates)alternatives.add(pair.source);
    // Een geknipt stukje vlak bij een kunstwerk kan kleiner zijn dan het symbool.
    // Markeer ook het doorlopende deel van dezelfde bronlijn dat eraan vastzit.
    const options=new Map();
    const visible=visibleLines(bounds);
    for(const segment of alternatives){
      const base=visible.find(line=>line.segment===segment);
      if(!base)continue;
      options.set(base.key,base);
      for(const line of visible){
        if(line.source===base.source&&!alternatives.has(line.segment)&&
          [base.begin,base.einde].some(end=>[line.begin,line.einde].some(start=>
            Math.hypot(end[0]-start[0],end[1]-start[1])<.0002))){
          if(options.has(line.key))options.set(line.key,null);
          else options.set(line.key,base);
        }
      }
    }
    const showDirection=$("lyDirection").checked;
    const world=TS*2**M.z;
    const [centerX,centerY]=ll2w(M.c[0],M.c[1],M.z);
    const originX=(SCH.lon0+180)*world/360-centerX+M.w/2;
    const originY=world/2-centerY+M.h/2;
    const longitudeStep=SCH.dlon*world/360;
    const screenPoint=([x,y])=>{
      const sin=Math.sin((SCH.lat0-y*SCH.dlat)*Math.PI/180);
      return [originX+x*longitudeStep,originY-world*Math.log((1+sin)/(1-sin))/(4*Math.PI)];
    };
    for(const line of visible){
      const from = selP?.van && selP.van.toLowerCase()===line.source.toLowerCase();
      const to = selP?.naar && selP.naar.toLowerCase()===line.source.toLowerCase();
      const alternative=options.get(line.key);
      const highlighted = alternative || (!candidates.length&&(from || to));
      const d=line.parts.map(part=>{
        const pixels=part.map(screenPoint);
        if(showDirection){
          const arrow=waterwayArrow(pixels,M.w,M.h);
          if(arrow)arrows.push(arrow);
        }
        return "M"+pixels.map(([x,y])=>x.toFixed(1)+","+y.toFixed(1)).join("L");
      }).join(" ");
      if(pickingNetwork&&line.source){
        const [west,south,east,north]=line.box;
        const [left,top]=sp(...ll2sch(west,north)),[right,bottom]=sp(...ll2sch(east,south));
        M.pickableLines.push({line,left,top,right,bottom});
      }
      if(!highlighted && !(pickingNetwork&&line.source)){
        paths.push(d);
        continue;
      }
      if(pickingNetwork&&line.source){
        p.push(`<path d="${d}" data-wl="${esc(line.source)}" data-line-key="${line.key}" ${alternative?'data-choice="'+alternative.key+'"':""} data-tip="${esc(line.label)}" class="hit wl" fill="none" stroke="transparent" stroke-width="10"/>`);
      }
      p.push(`<path d="${d}" fill="none" stroke="${highlighted?"#d06d00":lineColor}" stroke-width="${alternative?7:highlighted?5:lineWidth}" ${alternative?'stroke-dasharray="7 7"':""} stroke-linecap="round" stroke-linejoin="bevel" pointer-events="none"/>`);
    }
    if(paths.length)p.push(`<path d="${paths.join(" ")}" fill="none" stroke="${lineColor}" stroke-width="${lineWidth}" stroke-linecap="square" stroke-linejoin="bevel" pointer-events="none"/>`);
    if(arrows.length)p.push(`<path id="waterway-directions" d="${arrows.join(" ")}" fill="${sat?"#e0f6ff":"#15375c"}" pointer-events="none"/>`);
  }
  const source=sourcePreviews.get(sourceForMap(r));
  const preview=Boolean(source?.pathData);
  const lines=showNet&&LINES.length;
  const works=showNet&&WORKS.length;
  const input=showInput&&r&&(r.points.length||r.groups.length);
  $("lyLines").parentElement.hidden=!lines&&!preview;
  $("lyWorks").parentElement.hidden=!works&&!(preview&&M.z>=MIN_WORKS_ZOOM);
  $("lyDirection").parentElement.hidden=!lines;
  $("lyPts").parentElement.hidden=!input;
  $("lyLines").closest("details").hidden=!(lines||works||input||preview);
  $("lyLines").parentElement.lastChild.textContent=preview?"Eigen HyDAMO · waterlopen":"Waterlopen";
  $("lyWorks").parentElement.lastChild.textContent=preview?"Eigen HyDAMO · kunstwerken":"Kunstwerken";
  drawSourceNetwork(p,source,bounds,scale);
  if(r&&S.view==="brand")drawBrandLayers(p,r.brand.own,bounds);
  p.push('<path id="waterway-hover" fill="none" stroke="#d06d00" stroke-width="5" pointer-events="none"/>');
  const workSymbols=[], groupMarkers=[];
  const pointCodes=new Set(r&&showInput&&$("lyPts").checked?r.points.map(q=>q.code):[]);

  if(showNet&&(stuwen||pickingNetwork||M.z>=MIN_WORKS_ZOOM-1e-6)&&$("lyWorks").checked){
    const inletSymbols=[];
    WORKS.forEach(([t,x,y,classification],i)=>{
      if(x<bounds.west||x>bounds.east||y<bounds.north||y>bounds.south||(!S.placing&&pointCodes.has(WCODE[i])))return;
      const [a,b]=sp(x,y);
      const inlet=classification==="inlaat";
      const symbols=inlet?inletSymbols:workSymbols;
      if(S.view==="upstream"){
        if(stuwen&&t==="S")symbols.push(`<path data-work="${i}" data-tip="Stuw ${esc(WCODE[i])}" class="map-area-goal" d="M${a} ${b-5}l5 9h-10Z"/>`);
        return;
      }
      symbols.push(`<g data-work="${i}" data-tip="${WTYPE[t]} ${esc(WCODE[i])}" class="${pickingNetwork?"hit":"tipo"} ${S.view==="points"?"work-muted":""}"><circle class="halo" cx="${a}" cy="${b}" r="11"/>${structureMarkup(t,inlet,a,b,scale)}</g>`);
    });
    workSymbols.push(...inletSymbols);
  }
  if(r&&showInput&&$("lyPts").checked&&r.groups) r.groups.forEach(g=>{if(g.spot===false)return;
    const sel=editingGroup()&&S.group===g.id, sc=mapScenarioCode(), gs=g.rules[sc], full=sel||!editingGroup();
    const pd=g.kind==="pand"&&sel&&PANDEN.find(x=>x.id===g.from); if(pd)p.push(`<path d="${projPath(pd.d)}" fill="rgba(208,109,0,.14)" stroke="#d06d00" stroke-width="2" stroke-dasharray="7 4"/>`);
    const at=c=>{
      const q=r.points.find(x=>x.code===c), anchor=g.pos[c];
      return sp(...(anchor&&externalDestination(g,c)?anchor:q?[q.x,q.y]:anchor));
    };
    const [gx,gy]=sp(g.x,g.y);g.pos=g.pos||{};const drawn=c=>r.points.some(x=>x.code===c)||!!g.pos[c];
    const center=[gx,gy], active=c=>!sc||(gs?.active&&!skipped(g,sc,c));
    const connection=c=>sel&&!S.linkStep?{code:c,name:connectionName(g,c)}:null;
    if(full)g.ins.filter(drawn).forEach(c=>{
      const start=at(c);
      p.push(flowArrow("in",start,center,14,18,sel&&S.destination===c,active(c),connection(c)));
      if(sel&&sc&&active(c)){
        p.push(mapGroupRule(start,center,"in",mapDistributionRuleText(groupRule(g,sc,c,"in"))));
      }
    });
    if(full)g.outs.filter(drawn).forEach(c=>{
      const end=at(c), [x,y]=end, destination=externalDestination(g,c);
      p.push(flowArrow("out",center,end,18,destination&&g.pos[c]?12:14,sel&&S.destination===c,active(c),connection(c)));
      if(sel&&sc&&active(c)){
        p.push(mapGroupRule(center,end,"out",mapDistributionRuleText(groupRule(g,sc,c))));
      }
      if(destination&&g.pos[c])groupMarkers.push(`<g data-exit-code="${esc(c)}" data-tip="${esc(destination.label)} · grens" class="hit"><rect x="${x-7}" y="${y-7}" width="14" height="14" rx="2" fill="#142e38" stroke="#fff" stroke-width="2"/><text x="${x}" y="${y+22}" text-anchor="middle" font-size="12" font-weight="700" fill="#142e38" paint-order="stroke" stroke="#fff" stroke-width="3">${esc(destination.name)}</text></g>`);});
    groupMarkers.push(`<g data-grp="${g.id}" data-tip="${esc(g.name)}" class="hit" opacity="${full?1:.4}"><rect x="${gx-11}" y="${gy-11}" width="22" height="22" transform="rotate(45 ${gx} ${gy})" rx="3" fill="${sel?"#115d59":"#fff"}" stroke="#115d59" stroke-width="2"/><path d="M-5 0H0L5 -5M0 0L5 5" transform="translate(${gx} ${gy})" fill="none" stroke="${sel?"white":"#115d59"}" stroke-width="2" stroke-linecap="round"/><text x="${gx-16}" y="${gy-16}" text-anchor="end" font-size="12" font-weight="700" fill="#7a3d00" paint-order="stroke" stroke="#fff" stroke-width="3">${esc(g.name)}</text></g>`);});
  for(const item of workSymbols)p.push(item);
  for(const item of groupMarkers)p.push(item);
  if(goalPoints){
    for(const point of goalPoints){
      const [x,y]=sp(...ll2sch(...point));
      if(x>=0&&x<=M.w&&y>=0&&y<=M.h)p.push(`<circle class="map-area-goal" cx="${x}" cy="${y}" r="6"/>`);
    }
  }
  if(r&&S.newKind==="splitsing") NODES.filter(n=>!r.groups.some(g=>g.from===n.id)).forEach(n=>{const [x,y]=sp(n.x,n.y);p.push(`<g data-node="${n.id}" style="cursor:pointer"><circle cx="${x}" cy="${y}" r="16" fill="rgba(208,109,0,.15)" stroke="#d06d00" stroke-width="3" stroke-dasharray="5 3"/><text x="${x}" y="${y+5}" text-anchor="middle" font-size="15" font-weight="700" fill="#d06d00">+</text><text x="${x+20}" y="${y-12}" font-size="12" font-weight="700" fill="#7a3d00" paint-order="stroke" stroke="#fff" stroke-width="3">${esc(n.name)}</text></g>`);});
  if(r&&S.newKind==="pand") PANDEN.filter(n=>!r.groups.some(g=>g.from===n.id)).forEach(n=>{const [x,y]=sp(n.x,n.y);p.push(`<g data-pand="${n.id}" style="cursor:pointer"><path d="${projPath(n.d)}" fill="rgba(208,109,0,.18)" stroke="#d06d00" stroke-width="3" stroke-dasharray="7 4"/><text x="${x}" y="${y-30}" text-anchor="middle" font-size="12" font-weight="700" fill="#7a3d00" paint-order="stroke" stroke="#fff" stroke-width="3">${esc(n.name)}</text></g>`);});
  const gSel=editingGroup()&&r&&r.groups.find(x=>x.id===S.group);
  const pointsView=S.view==="points"&&r?W():null;
  const mapScenario=mapScenarioCode();
  const ruleCounts={};
  const shown=pointsView?.tab==="pt"?pointsView.visibleCodes:null;
  const selection=pointsView?new Set(pointsView.sel):null;
  if(r&&showInput&&$("lyPts").checked) r.points.forEach(q=>{const sel=S.selected===q.id||selection?.has(q.code),[x,y]=sp(q.x,q.y);
    const role=gSel&&(gSel.ins.includes(q.code)?"IN":gSel.outs.includes(q.code)?"UIT":"");
    const faded=gSel&&!role||shown&&!shown.has(q.code)&&!sel;
    if(role&&S.destination===q.code)p.push(`<circle cx="${x}" cy="${y}" r="20" fill="none" stroke="#1469a5" stroke-width="3" pointer-events="none"/>`);
    if(role)p.push(`<g><circle cx="${x}" cy="${y}" r="15" fill="none" stroke="${role==="IN"?"#1d6b3a":"#b05a00"}" stroke-width="3"/><rect x="${x-17}" y="${y-31}" width="34" height="15" rx="7" fill="${role==="IN"?"#1d6b3a":"#b05a00"}"/><text x="${x}" y="${y-20}" text-anchor="middle" font-size="10" font-weight="700" fill="#fff">${role}</text></g>`);
    if(sel)p.push(`<circle cx="${x}" cy="${y}" r="20" fill="rgba(208,109,0,.16)" stroke="#d06d00" stroke-width="3"/>${M.justSel===q.id?`<circle cx="${x}" cy="${y}" r="14" fill="none" stroke="#d06d00" stroke-width="3"><animate attributeName="r" from="14" to="34" dur=".6s" fill="freeze"/><animate attributeName="opacity" from="1" to="0" dur=".6s" fill="freeze"/></circle>`:""}`);
    const work=WORK_BY_CODE.get(q.code)?.[0]||Object.keys(WTYPE).find(kind=>WTYPE[kind]===q.workType?.toLowerCase());
    const rule=mapRule(q,mapScenario);
    if(rule)ruleCounts[rule]=(ruleCounts[rule]||0)+1;
    const ruleName=rule?(POINT_RULES[rule]||rule):"";
    const detail=scale<=60000||sel;
    const showWork=work&&$("lyWorks").checked;
    const icon=q.klass==="lozing"
      ? (rule?"":`<rect class="mk lozing" x="${x-8}" y="${y-8}" width="16" height="16" transform="rotate(45 ${x} ${y})" fill="${KCOL.lozing}" stroke="#fff" stroke-width="2"/>`)
      : showWork&&!q.anker?structureMarkup(work,q.klass==="inlaat",x,y,scale):"";
    const paired=rule&&icon&&detail;
    const ruleIcon=rule?mapRuleSymbol(rule,paired?x+23:x,y,scale):"";
    const marker=rule?(paired?icon+ruleIcon:ruleIcon):icon;
    const tx=x+(paired?36:16);
    const state=pointState(q).status;
    const review=pointNeedsReview(q)?`<circle class="review-ring" cx="${x}" cy="${y}" r="17" stroke="#d06d00" stroke-width="3" stroke-dasharray="4 4" fill="none" pointer-events="none"/>`:"";
    p.push(`<g opacity="${state==="uit"&&!sel ? .38 : 1}" data-pt="${q.id}" data-tip="${esc(q.code)} · ${q.anker?"ankerpunt op "+esc(q.naam||"waterloop"):(KLASS[q.klass]||"Punt").toLowerCase()}${ruleName?" · "+ruleName:""}" class="hit${sel?" sel":""}${faded?" outside-rule":""}">${review}<circle class="halo" cx="${x}" cy="${y}" r="18"/>${q.anker?`<rect class="mk" x="${x-7}" y="${y-7}" width="14" height="14" transform="rotate(45 ${x} ${y})" fill="#fff" stroke="#142e38" stroke-width="2.5"/>`:marker||`<circle class="mk" cx="${x}" cy="${y}" r="${sel?12:9}" fill="${KCOL[q.klass]||"#647880"}" stroke="#fff" stroke-width="3"/>`}
      ${sel?`<rect x="${tx}" y="${y-10}" width="${q.code.length*7.4+12}" height="20" rx="10" fill="#d06d00"/><text x="${tx+6}" y="${y+4}" font-size="12" fill="#fff" font-weight="700">${esc(q.code)}</text>`
           :`<text class="lb${scale>25000?" overview-label":""}" pointer-events="none" x="${tx}" y="${y+4}" font-size="12" fill="#142e38" font-weight="600" paint-order="stroke" stroke="#fff" stroke-width="3">${esc(q.code)}</text>`}</g>`);});
  M.justSel=null;
  if(M.pop?.candidate){
    const [x,y]=sp(M.pop.x,M.pop.y);
    p.push(`<circle cx="${x}" cy="${y}" r="9" fill="#fff" stroke="#d06d00" stroke-width="3" pointer-events="none"/>`);
  }
  if(!r) p.push(`<text x="${M.w/2}" y="${M.h/2}" text-anchor="middle" fill="#142e38" font-size="18" paint-order="stroke" stroke="#fff" stroke-width="4">Kies of open een run</text>`);
  p.push(`</svg>`);
  $("overlay").innerHTML=p.join("");
  updateMapLegend(mapScenario,ruleCounts);
  $("map-scenario-panel").hidden=mapScenarioButtons.hidden&&!lines&&!works&&!input&&!preview;
  M.hoverSource=null;
  drawPop();
  positionDrawingActions();
  const tb=$("drawbar"), a=r&&r.area;
  if(pickText()){tb.hidden=false;tb.className="drawbar pick";tb.innerHTML=`<b>${pickText()[0]}</b><span class="hint">${pickText()[1]}</span><span class="acts"><button class="btn small" data-act="${S.linkStep&&!S.exitPick?"linkstop":"pickcancel"}">${S.linkStep&&!S.exitPick?"Klaar":"Annuleren"}</button></span>`;}
  else if(rectMode()){tb.hidden=false;tb.innerHTML=`<b>Rechthoek</b><span class="hint">Sleep met de muis een rechthoek op de kaart, of vul rechts de coördinaten in. Houd Shift ingedrukt om te verschuiven.</span>`;}
  else tb.hidden=true;
  if(!pickText())tb.className="drawbar";
  if(S.pickWl==="passage"){
    const selected=r.points.find(point=>point.id===S.selected);
    const reason=selected&&pointState(selected).reden;
    if(reason)tb.insertAdjacentHTML("beforeend",`<span class="passage-help">${esc(reason)}</span>`);
  }
  $("map").style.cursor=drawing()&&!a.closed||rectMode()||S.placing||S.pickFor||S.exitPick||S.linkStep==="spot"?"crosshair":M.drag&&M.moved?"grabbing":"grab";
  const mapTitle=$("maptitle");
  mapTitle.title=mapTitle.textContent=!r?"Gebied":r.area.label;
  const h=$("maphint");
  h.hidden=drawing()||rectMode()||!!pickText()||(S.view==="upstream"&&!goalCount);
  h.className="maphint"+(S.placing||S.pickFor||S.pickWl?" act":"");
  h.textContent=S.pickWl?`Klik op de waterloop ${S.pickWl==="van"?"waar het water vandaan komt":"waar het water naartoe gaat"}. Esc stopt.`
   : editingGroup()&&S.newKind?(S.newKind==="splitsing"?"Klik op een splitsing (○). Esc stopt.":"Klik op een pand. Esc stopt.")
   : editingGroup()&&S.linkStep==="spot"?"Klik waar het water wordt verdeeld."
   : editingGroup()&&S.linkStep==="in"?"Klik de punten die hierop afwateren."
   : editingGroup()&&S.linkStep==="out"?"Klik de punten waar het water heen gaat."
   : S.view==="groups"&&!S.group?"Kies een verdeelregel of maak er een."
   : editingGroup()&&r?"Klik op een verbinding om deze te selecteren."
   : S.pickFor?`Klik een punt op de kaart om het als ${S.pickFor==="in"?"aanvoer":"bestemming"} toe te voegen. Esc stopt.`
   : S.placing?"Klik op de kaart om de locatie te kiezen. Esc annuleert."
   : !r?"Sleep om te verschuiven · muiswiel of +/− om te zoomen."
   : extra?.total!=null?"Kaartvoorbeeld · eerste "+goalCount.toLocaleString("nl-NL")+" punten in beeld. Zoom in voor meer detail."
   : extra?.coordinates&&!goalCount?"Geen extra afwateringsdoelen in dit kaartbeeld."
   : goalCount?goalCount+(goalCount===1?" afwateringsdoel":" afwateringsdoelen")
   : S.view==="points"?"Kies Inlaat, Doorlaat, Uitlaat of Lozing en klik daarna op de kaart."
   : S.view==="upstream"?"Kies de stuwen of eigen punten waarvoor je gebieden wilt berekenen."
   : S.view==="brand"&&r.brand.own.some(l=>l.on&&!brandPreviews.get(l)?.parts&&!brandPreviews.get(l)?.error)?"Eigen lagen laden…"
   : S.view==="brand"&&r.brand.own.some(l=>l.on&&brandPreviews.get(l)?.parts?.length)?"Klik op een laagnaam om naar die laag te zoomen."
   : S.view==="brand"&&r.brand.own.some(l=>l.on&&brandPreviews.get(l)?.parts)?"Geen eigen waterlopen of duikers in dit kaartbeeld."
   : source?.error?"Kaartvoorbeeld niet beschikbaar. "+source.error
   : source?source.count===0?"Geen eigen waterlopen in dit kaartbeeld.":source.count?"Eigen HyDAMO · "+source.count.toLocaleString("nl-NL")+" waterlopen":"Waterlopen laden…"
   : S.view==="scenarios"?"Kies welke scenario’s beschikbaar zijn voor de analyses."
   : raster?.png?"Specifieke afvoer · "+scenarioLabel(raster.scenario.code)+" · donkerder is hoger"
   : S.step==="3B"?"Kies per scenario de specifieke afvoer voor de afvoerkaart."
   : canUseBasis(r)?showInput&&(r.points.length||r.groups.length)?"◆ verdeelpunt · groene pijl: aanvoer · oranje pijl: naar bestemming.":"Waterlopen en kunstwerken uit het afwateringsmodel."
   : "Het waternetwerk verschijnt zodra afwateringseenheden zijn berekend of gekozen.";
}
const FLOW_COLORS={in:"#1d6b3a",out:"#c25e00"};
function flowArrow(direction,start,end,startGap,endGap,selected,active,connection=null){
  const [x,y]=start, [ex,ey]=end, dx=ex-x, dy=ey-y, length=Math.hypot(dx,dy);
  if(length<=startGap+endGap)return "";
  const ux=dx/length, uy=dy/length;
  const position=`x1="${x+ux*startGap}" y1="${y+uy*startGap}" x2="${ex-ux*endGap}" y2="${ey-uy*endGap}"`;
  const target=connection?` data-map-destination="${esc(connection.code)}" data-tip="${esc(connection.name)}"`:"";
  const halo=selected?`<line ${position} stroke="${direction==="out"?"#f4c99c":"#a8d7b6"}" stroke-width="11" opacity="${active?1:.4}" pointer-events="none"/>`:"";
  const hit=target?`<line ${position}${target} class="hit" stroke="transparent" stroke-width="15" pointer-events="stroke"/>`:"";
  return `${halo}<line class="distribution-flow${(connection||selected)&&active?" flowing":""}" data-flow="${direction}"
    ${position}${target} stroke="${FLOW_COLORS[direction]}" stroke-width="${selected?(direction==="out"?5:3.5):2.5}"
    stroke-dasharray="9 6" opacity="${active?1:0.4}" marker-end="url(#flow-${direction})" pointer-events="none"/>${hit}`;
}
function mapGroupRule(start,end,direction,label){
  const mx=(start[0]+end[0])/2, my=(start[1]+end[1])/2;
  const width=Math.max(68,label.length*7+10), color=FLOW_COLORS[direction];
  return `<g class="vp-map-rule" pointer-events="none">
    <rect x="${mx-width/2}" y="${my-10}" width="${width}" height="18" rx="9" fill="#fff" stroke="${color}"/>
    <text x="${mx}" y="${my+3}" text-anchor="middle" font-size="11" fill="${color}" font-weight="700">${esc(label)}</text></g>`;
}
function drawPop(){const el=$("mappop"),P=M.pop,r=S.run;
  if(!P||!r||!editingGroup()){el.hidden=true;return;}
  const [x,y]=sp(P.x,P.y);el.hidden=false;el.style.left=Math.min(Math.max(x+14,8),M.w-268)+"px";el.style.top=Math.min(Math.max(y-20,8),M.h-150)+"px";
  if(P.exit){el.innerHTML=`<div class="pt">Wat is deze bestemming?</div>
    <div class="ps">Hier ligt geen waterloop. De plek is alleen voor de kaart.</div>
    <div class="pa"><button class="btn small primary" data-pop="exitrws">Rijkswater (RWS)</button><button class="btn small" data-pop="exitext">Ander water…</button><button class="btn small" data-pop="close" title="Sluiten">✕</button></div>`;return;}
  el.hidden=true;
}
function popAction(a){const r=S.run,P=M.pop,g=r.groups.find(q=>q.id===S.group);M.pop=null;
  if(a==="close"||!P){drawMap();return;}
  if(!g){drawMap();return;}
  if(a==="exitrws"){saveDestination(g,null,"rws","",[P.x,P.y]);return;}
  if(a==="exitext"){destinationDialog(g,null,[P.x,P.y]);drawMap();return;}
  drawMap();
}
function pickText(){
  if(S.placing&&!S.run.basis)return ["Open een run met berekende afwateringseenheden","Het netwerk is nodig om de locatie te kiezen."];
  if(S.placing==="groep")return ["Plaats de verdeelregel","Klik op de kaart waar het water wordt verdeeld."];
  if(S.placing)return [`${KLASS[S.placing]} toevoegen`,"klik op een kunstwerk of waterloop"];
  if(S.pickWl==="passage"){
    const point=S.run.points.find(p=>p.id===S.selected);
    if(point){return ["Waterloop voor "+esc(point.code),pointState(point).status==="kies waterloop"?"klik op een oranje lijn":"klik op de goede waterloop"];}
  }
  if(S.pickWl)return [`Waterloop kiezen (${S.pickWl})`,"Klik op een waterloop. Esc annuleert."];
  if(editingGroup()&&S.exitPick)return ["Plek van bestemming verplaatsen","Klik op de nieuwe plek op de kaart. Esc annuleert."];
  if(editingGroup()&&S.linkStep==="spot")return ["Plaats de verdeelregel","Klik op de kaart waar het water wordt verdeeld."];
  if(editingGroup()&&S.linkStep==="in")return ["Wat watert hierop af?","Kies een punt, kunstwerk of waterloop. De gekozen aansluiting verschijnt als inlaat in de tabel."];
  if(editingGroup()&&S.linkStep==="out")return ["Waar gaat het water heen?","Klik op een kunstwerk of waterloop. Klik buiten het netwerk voor RWS of ander water."];
  return null;}
// Wat een klik doet, voor de tooltip bij hover.
function tipAction(el){const r=S.run;if(!r)return "";if(S.exitPick)return "Klik: plek hier";
  if(S.placing)return S.placing==="groep"?"Klik: plaats de verdeelregel":el.dataset.pt?"Klik: punt openen":`Klik: ${KLASS[S.placing].toLowerCase()} toevoegen`;
  if(el.dataset.wl)return S.pickWl?`Klik: kies als ${S.pickWl==="van"?"van":"naar"}-waterloop`:S.linkStep==="in"?"Klik om deze waterloop als inlaat toe te voegen":S.linkStep==="out"?"Klik om deze waterloop als uitlaat toe te voegen":"";
  if(el.dataset.grp)return "Klik: verdeelregel openen";
  const code=el.dataset.pt?(r.points.find(x=>x.id===el.dataset.pt)||{}).code:WCODE[+el.dataset.work];
  const g=r.groups.find(x=>x.id===S.group);
  if(editingGroup()&&g&&S.linkStep==="spot")return "Klik: verdeling hier";
  if(editingGroup()&&g&&S.linkStep==="in")return g.ins.includes(code)?"Al gekoppeld":"Klik: watert af op ◆";
  if(editingGroup()&&g&&S.linkStep==="out")return g.outs.includes(code)?"Al gekoppeld":"Klik: water gaat hierheen";

  if(el.dataset.work)return "";
  return S.selected===el.dataset.pt?"Geselecteerd":"Klik: selecteren";}
function nearFirst(scr){const a=S.run.area;if(!a.draw.length||a.draw.length<3)return false;const f=sp(...a.draw[0]);return Math.hypot(f[0]-scr[0],f[1]-scr[1])<12;}
const POINT_SNAP_PX=22;
function closestWaterway(sx,sy,radius){
  let closest=null,best=radius**2;
  for(const {line,left,top,right,bottom} of M.pickableLines){
    if(sx<left-radius||sx>right+radius||sy<top-radius||sy>bottom+radius)continue;
    for(const part of line.parts){
      const pixels=part.map(point=>sp(...point));
      for(let j=1;j<pixels.length;j++){
        const [x,y]=pixels[j-1],[x2,y2]=pixels[j],dx=x2-x,dy=y2-y;
        const fraction=Math.max(0,Math.min(1,((sx-x)*dx+(sy-y)*dy)/(dx*dx+dy*dy||1)));
        const point=[x+fraction*dx,y+fraction*dy];
        const distance=(sx-point[0])**2+(sy-point[1])**2;
        if(distance<best){best=distance;closest={line,point};}
      }
    }
  }
  return closest;
}
function waterwayAt(hit,sx,sy){
  if(!hit)return null;
  if(hit.dataset.choice!=null)return LINES_BY_KEY.get(Number(hit.dataset.choice));
  return closestWaterway(sx,sy,5)?.line||LINES_BY_KEY.get(Number(hit.dataset.lineKey));
}
function nearWork(sx,sy){
  let closest=null,best=POINT_SNAP_PX**2;
  for(const marker of $("overlay").querySelectorAll("[data-work]")){
    const index=Number(marker.dataset.work);
    const [,x,y]=WORKS[index],[px,py]=sp(x,y);
    const distance=(px-sx)**2+(py-sy)**2;
    if(distance<=best){closest=index;best=distance;}
  }
  return closest;
}
function hoverWaterway(source){
  if(M.hoverSource===source)return;
  M.hoverSource=source;
  const paths=source?visibleLines().filter(line=>line.source===source).map(line=>
    line.parts.map(part=>"M"+part.map(point=>sp(...point).map(value=>value.toFixed(1)).join(",")).join("L")).join(" ")
  ):[];
  $("waterway-hover")?.setAttribute("d",paths.join(" "));
}
function pointWithCode(code){
  const key=code.trim().toLowerCase();
  return S.run.points.find(p=>p.code.trim().toLowerCase()===key);
}
function existingWorkPoint(index, selectedKind="doorlaat", useSelectedKind=false){
  const existing=pointWithCode(WCODE[index]);
  if(existing){
    return existing;
  }
  const [kind,x,y,classification]=WORKS[index];
  const code=WCODE[index], type=useSelectedKind?selectedKind:(classification||selectedKind);
  const point=pt("W"+index,code,type,type==="inlaat"?"inlaten":"verdelen",type==="inlaat"?"m3/s":"%","","","",x,y,{});
  point.workType=kind==="K"?"":WTYPE[kind];
  S.run.points.push(point);
  return point;
}
function mapClick(e){
  const r=S.run; if(!r) return;
  if(S.view==="area"&&r.area.mode==="waterschap"){
    const feature=e.target.closest("[data-authority]");
    if(feature){
      toggleAuthority(feature.dataset.authority,true);
    }
    return;
  }
  const hit=e.target.closest("[data-wl]");
  const line=waterwayAt(hit,...local(e));
  if(S.pickWl){const p=r.points.find(x=>x.id===S.selected);
    if(line&&p&&S.pickWl==="passage"){choosePassage(p,line);return;}
    if(line&&p){changeSelector(p,S.pickWl,line.source);r.wvSaved=false;S.pickWl=S.pickWl==="van"&&!p.naar?"naar":null;render();}return;}
  if(editingGroup()&&S.exitPick){
    const g=r.groups.find(q=>q.id===S.group);
    g.pos[S.exitPick]=ps(...local(e));
    S.exitPick=null;r.wvSaved=false;render();return;
  }
  if(S.placing){placePoint(e);return;}
  const arrow=e.target.closest("[data-map-destination]");
  if(arrow&&!S.linkStep){selectDestination(arrow.dataset.mapDestination);return;}
  const gg=e.target.closest("[data-grp]"); if(gg&&!S.linkStep){openGroup(gg.dataset.grp,true);return;}
  if(editingGroup()&&S.linkStep==="spot"){const g=e.target.closest("[data-pt]"),w=e.target.closest("[data-work]");
    if(g){const q=r.points.find(x=>x.id===g.dataset.pt);linkSpot(q.x,q.y,q.code);}
    else if(w){const i=+w.dataset.work,[t,x,y]=WORKS[i];linkSpot(x,y,WCODE[i]);}
    else{const [x,y]=ps(...local(e));linkSpot(x,y,"");}return;}
  if(editingGroup()&&S.linkStep){
    const point=e.target.closest("[data-pt]");
    if(point){M.pop=null;linkPick(r.points.find(p=>p.id===point.dataset.pt).code);return;}
    const work=e.target.closest("[data-work]");
    if(work){
      M.pop=null;
      linkPick(existingWorkPoint(Number(work.dataset.work)).code);
    }else if(line){
      const end=S.linkStep==="in"?"einde":"begin";
      if(line.ambiguous[end]){
        toast("Deze waterloop heeft hier meerdere segmenten met hetzelfde "+end+". Kies een ander segment.");
        return;
      }
      M.pop=null;
      addWaterwayConnection(line,end);
    }else{
      const [x,y]=ps(...local(e));
      M.pop=S.linkStep==="out"?{exit:true,x,y}:null;
      drawPop();
      if(S.linkStep==="in")toast("Klik op een waterloop, kunstwerk of invoerpunt.");
    }
    return;
  }
  if(S.view==="groups"&&!S.group)return;
  if(editingGroup()&&S.newKind){const n=e.target.closest("[data-node],[data-pand]");
    if(n)createGroup((n.dataset.node?NODES:PANDEN).find(x=>x.id===(n.dataset.node||n.dataset.pand)));
    else toast(S.newKind==="splitsing"?"Klik op een gemarkeerde splitsing (○).":"Klik op een gemarkeerd pand.");return;}
  if(editingGroup()){
    const group=r.groups.find(item=>item.id===S.group);
    const point=e.target.closest("[data-pt]"), work=e.target.closest("[data-work]");
    const code=e.target.closest("[data-exit-code]")?.dataset.exitCode||(point?r.points.find(item=>item.id===point.dataset.pt)?.code:work?WCODE[+work.dataset.work]:null);
    if(group?.ins.includes(code)||group?.outs.includes(code)){selectDestination(code);return;}
  }
  const g=e.target.closest("[data-pt]");
  if(g&&!drawing()){openPoint(g.dataset.pt);return;}
  const scr=local(e), A=r.area;
  if(drawing()&&!A.closed){ if(nearFirst(scr)){A.closed=true;areaLabel();render();return;}
    A.draw.push(ps(...scr));areaLabel();render();return;}
}

function placePoint(event){
  if(!S.run.basis){
    toast("Bereken eerst de afwateringseenheden om een locatie te kiezen.");
    return;
  }
  const existingMarker=event.target.closest("[data-pt]");
  if(existingMarker&&S.placing!=="groep"){
    openPoint(existingMarker.dataset.pt);
    return;
  }
  const screen=local(event);
  const directWork=event.target.closest("[data-work]");
  const workIndex=directWork?Number(directWork.dataset.work):nearWork(...screen);
  const work=workIndex!==null?WORKS[workIndex]:null;
  const snapped=work?null:closestWaterway(...screen,POINT_SNAP_PX);
  const [x,y]=work?work.slice(1,3):ps(...(snapped?.point||screen));
  const kind=S.placing;
  if(!work&&!snapped&&kind!=="groep"){
    toast("Klik op een kunstwerk of waterloop; het punt springt erheen.");
    return;
  }
  S.placing=null;
  createPointAt({x,y,workIndex,snapped,kind},kind);
}
function createPointAt(location,kind){
  const waiting=inletPending(), r=S.run, {x,y,workIndex,snapped}=location;
  if(kind==="groep"){
    ensurePointScenario();
    let n=r.groups.length+1, name;
    do{name="Verdeelregel "+n++;}
    while(r.groups.some(group=>group.name.toLowerCase()===name.toLowerCase()));
    const id="G"+Date.now(), rules={};
    for(const s of r.scenarios)rules[s.code]={active:true,r:{}};
    r.groups.push({id,kind:"koppeling",name,x,y,spot:true,ins:[],outs:[],pos:{},rules});
    r.wvSaved=false;
    openGroup(id,true);
    document.querySelector("#attribute-group [data-linkstep=in]")?.focus();
    return;
  }
  if(workIndex!==null){
    const existing=pointWithCode(WCODE[workIndex]);
    if(existing){openPoint(existing.id);toast(existing.code+" staat al in Waterverdeling.");return;}
    r.wvSaved=false;
    const point=existingWorkPoint(workIndex,kind,true);
    openNewPoint(point.id);
    toast(`${KLASS[kind]} toegevoegd bij ${point.code}.`+(waiting&&!inletPending()?" Inlaten dicht kan nu berekend worden.":""));
    return;
  }
  if(!snapped)return;
  const placed=r.points.find(p=>{
    if(p.anker||p.waterloop!==snapped.line.source)return false;
    const [px,py]=sp(p.x,p.y);
    return Math.hypot(px-snapped.point[0],py-snapped.point[1])<1;
  });
  if(placed){openPoint(placed.id);toast(placed.code+" staat al in Waterverdeling.");return;}
  let number=r.points.length+1,code;
  const prefix=KLASS[kind].slice(0,3).toUpperCase();
  do{code=prefix+"-"+number++;}
  while(pointWithCode(code));
  const point=pt("N"+Date.now(),code,kind,kind==="inlaat"?"inlaten":"verdelen",kind==="inlaat"?"m3/s":"%","","","",x,y,{});
  point.waterloop=snapped.line.source;
  r.points.push(point);
  r.wvSaved=false;
  openNewPoint(point.id);
  toast(waiting&&!inletPending()?`Inlaat toegevoegd bij ${point.code}. Inlaten dicht kan nu berekend worden.`:`${KLASS[kind]} toegevoegd op ${pointWaterwayName(point.waterloop)}.`);
}
function ensurePointScenario(){
  if(!S.run.scenarios.length)addRunScenario("scenario1");
  curScen();
}
function openNewPoint(id){
  const point=S.run.points.find(p=>p.id===id);
  if(point?.klass==="lozing"){
    point.functie="externe aanvoer";
    point.eenheid="m3/s";
  }
  W().edit=true;
  const scenario=ruleScenarios(S.run).find(s=>s.code===S.scen)||ruleScenarios(S.run)[0];
  openPoint(id);
  if(scenario)focusListCell(id,scenario.code);
}
function openPoint(id,centre=false){
  const point=S.run.points.find(p=>p.id===id);
  if(!point)return;
  $("lyPts").checked=true;
  S.selected=id;
  S.group=null;S.linkStep=null;S.destination=null;S.exitPick=null;S.pickWl=null;S.placing=null;M.pop=null;
  const w=W();
  w.tab="pt";w.sel=[point.code];S.waterMenu=null;
  if(!wRows().some(p=>p.id===id)){w.q="";w.filter="";}
  selectAttributeRow(id);
  M.justSel=id;
  if(centre)M.c=sch2ll(point.x,point.y);
  const entering=S.view!=="points";
  S.view="points";
  render();
  if(entering)revealStep("water");
}
function setupMap(){
  const m=$("map");
  const controls=".mapctl,.background-toggle,.map-scenario-panel,.drawbar,.mappop,#draw-actions";
  m.addEventListener("wheel",e=>{
    if(e.target.closest(controls))return;
    e.preventDefault();
    const [x,y]=local(e),delta=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?400:1);
    zoomAt(M.z-Math.max(-160,Math.min(160,delta))*.0015/Math.LN2,x,y);
  },{passive:false});
  m.addEventListener("pointerdown",e=>{if(e.button!==0||e.target.closest(controls))return;
    const scr=local(e);M.drag={x:e.clientX,y:e.clientY,c:[...M.c],scr,rect:rectMode()&&!e.shiftKey};M.moved=false;});
  m.addEventListener("pointermove",e=>{const scr=local(e);
    if(M.drag){if(!M.moved&&Math.hypot(e.clientX-M.drag.x,e.clientY-M.drag.y)<5)return;
      if(!M.moved){M.moved=true;m.setPointerCapture(e.pointerId);}
      if(M.drag.rect){updateRectangle(ps(...M.drag.scr), ps(...scr));return;}
      const [cx,cy]=ll2w(M.drag.c[0],M.drag.c[1],M.z);M.c=w2ll(cx-(e.clientX-M.drag.x),cy-(e.clientY-M.drag.y),M.z);drawMap();return;}
    if(e.target.closest("#draw-actions")){
      if(M.hover){M.hover=null;drawMap();}
      return;
    }
    const tip=$("maptip");
    let hit=e.target.closest("[data-tip]");
    if(S.placing&&!hit?.dataset.pt){
      const index=nearWork(...scr);
      const line=index===null?closestWaterway(...scr,POINT_SNAP_PX)?.line:null;
      hit=index===null?(line?$("overlay").querySelector('[data-line-key="'+line.key+'"]'):null)
        :$("overlay").querySelector('[data-work="'+index+'"]');
    }
    const workHover=hit?.closest("[data-work]");
    if(M.hoverWork!==workHover){
      M.hoverWork?.classList.remove("near-work");
      workHover?.classList.add("near-work");
      M.hoverWork=workHover;
    }
    if(hit){const a=tipAction(hit);tip.innerHTML=`<b>${esc(hit.dataset.tip)}</b>${a?`<span>${a}</span>`:""}`;tip.hidden=false;
      const tw=tip.offsetWidth;tip.style.left=(scr[0]+18+tw>M.w-6?scr[0]-18-tw:scr[0]+18)+"px";tip.style.top=Math.max(scr[1]-46,4)+"px";}else tip.hidden=true;
    if(drawing()&&!S.run.area.closed){M.hover=scr;drawMap();}
    else hoverWaterway(hit?.dataset.wl);});
  m.addEventListener("pointerup",e=>{const d=M.drag;M.drag=null;
    if(d&&M.moved){if(d.rect){areaLabel();render();}else drawMap();return;}
    if((d||!drawing())&&!e.target.closest(controls))mapClick(e);});
  m.addEventListener("pointerleave",()=>{$("maptip").hidden=true;hoverWaterway(null);M.hoverWork?.classList.remove("near-work");M.hoverWork=null;if(M.hover){M.hover=null;drawMap();}});
  m.addEventListener("dblclick",e=>{if(e.target.closest(controls))return;
    if(drawing()&&!S.run.area.closed){const a=S.run.area;a.draw.pop();if(a.draw.length>=3){a.closed=true;areaLabel();render();}return;}
    const [x,y]=local(e);zoomAt(M.z+1,x,y);});
  $("mappop").addEventListener("click",e=>{const b=e.target.closest("[data-pop]");if(b)popAction(b.dataset.pop);});
  m.querySelector(".mapctl").addEventListener("click",e=>{const b=e.target.closest("[data-zoom]");if(!b)return;
    if(b.dataset.zoom==="fit"){
      fitCountry();
    }else zoomAt(M.z+Number(b.dataset.zoom)*Math.log2(1.4),M.w/2,M.h/2);
  });
  const toggle=$("map-background");
  toggle.onclick=()=>{
    M.bg=M.bg==="osm"?"luchtfoto":"osm";
    M.z=Math.min(M.z,maxMapZoom());
    const aerial=M.bg==="luchtfoto";
    toggle.title=aerial?"Stratenkaart tonen":"Luchtfoto tonen";
    toggle.setAttribute("aria-label",toggle.title);
    toggle.querySelector('[data-map-icon="satellite"]').hidden=aerial;
    toggle.querySelector('[data-map-icon="map"]').hidden=!aerial;
    drawMap();
  };
  window.addEventListener("resize",()=>drawMap());
}

// ---------- hulpfuncties ----------
const MANUAL="https://d2hydro.github.io/waterlagen/";
const SCREEN_HELP={
  home:"starten",area:"gebied-kiezen",network:"waternetwerk-kiezen",
  terrain:"afwateringseenheden/#hoogtebron",brand:"afwateringseenheden-instellen/#extra-duikers-en-waterlopen-inbranden",settings:"afwateringseenheden-instellen/#hoofdbestand-of-hoogtebron-kiezen",
  points:"waterverdeling/",groups:"waterverdeling/#water-over-meerdere-bestemmingen-verdelen",
  scenarios:"afvoerkaarten/",upstream:"afstroomgebieden/",
  script:"run-controleren-en-starten",
};
function hlp(anchor,label="Open de handleiding",small=false){
  const topic=anchor.includes("/")?anchor:"afwateringseenheden/#"+anchor;
  return `<a class="hlp${small?" s":""}" href="${MANUAL}produceren/${topic}" target="_blank"
    rel="noopener" title="${esc(label)}" aria-label="${esc(label)}">
    <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round">
      <circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v.5"/>
    </svg></a>`;
}
function screenHelp(view,title){
  return hlp(SCREEN_HELP[view],"Handleiding · "+title);
}
function screenHeader(view,title,{badge="",close=false}={}){
  const action=close
    ? `<button class="mx" type="button" data-go="home" aria-label="${esc(title)} sluiten" title="Terug naar de run (Esc)">${closeIcon(true)}</button>`
    : screenHelp(view,title);
  return `<div class="screen-heading">
    <h2 tabindex="-1">${esc(title)}</h2>${badge}
    ${action}</div>`;
}
const $=id=>document.getElementById(id);
function toast(t){const e=$("toast");e.textContent=t;e.classList.add("on");clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("on"),3200);}
function esc(s){return String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
const inlineSteps={area:"1",network:"1",brand:"1",terrain:"1",settings:"1",scenarios:"2",points:"water",groups:"water",upstream:"3A"};
const stepViews={"2":"scenarios",water:"points","3A":"upstream"};
function go(v){
  if(v!=="script")retryAnalysis=null;
  pendingBrandFit=v==="brand"&&S.view!=="brand"?S.run:null;
  if(v==="home"&&stepViews[S.step])S.step=null;
  if(inlineSteps[v])S.step=inlineSteps[v];
  if(v==="points"||v==="groups")S.group=null;
  if(v!=="area")S.wsDrop=false;
  S.exitPick=null;M.pop=null;S.newKind=null;S.view=v;S.placing=null;S.pickFor=null;S.pickWl=null;S.linkStep=null;
  render();
}
function waterverdelingNote(){
  const r=S.run;
  if(!r.wvSaved)return "Niet bewaarde wijzigingen.";
  return r.source?`Opgeslagen in ${r.source.split(/[\\/]/).pop()}.`:"";
}
function refreshWaterverdelingNote(){
  const footer=$("foot"), text=waterverdelingNote();
  let note=footer.querySelector(".note");
  if(!text){note?.remove();return;}
  if(!note){
    note=document.createElement("span");
    note.className="note";
    footer.prepend(note);
  }
  note.textContent=text;
}
function waterverdelingFooter(){
  foot("",esc(waterverdelingNote()));
}
function foot(html,note=""){$("foot").innerHTML=(note?`<span class="note">${note}</span>`:"")+html;}
function row(t,v,act,dis,chip=""){return `<button class="row${dis?" disabled":""}" ${dis?"disabled":""} data-go="${act}"><span class="t">${t}${chip}</span><span class="v">${v}</span></button>`;}
function wvChip(r){return r.wvSaved?"":'<span class="chip warn">niet bewaard</span>';}

function dialog(html,buttons){$("dlgbody").innerHTML=html;$("dlgfoot").innerHTML="";buttons.forEach(([t,cls,fn])=>{const b=document.createElement("button");b.className="btn "+cls;b.textContent=t;b.onclick=()=>{$("dlg").close();fn&&fn();};$("dlgfoot").appendChild(b);});$("dlg").showModal();}
$("dlg").addEventListener("click",event=>{
  if(event.target!==$("dlg"))return;
  const r=event.target.getBoundingClientRect();
  if(event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom)event.target.close();
});
function nl(v){return String(v).replace(".",",");}
function curScen(){
  const scenarios=ruleScenarios(S.run);
  if(!scenarios.some(s=>s.code===S.scen))S.scen=scenarios[0]?.code??null;
  return S.scen;
}

// ---------- specifieke afvoer ----------
function rasterName(path){return path.split(/[\\/]/).pop();}
// ---------- commando's ----------
// ---------- schermen ----------
const V={};
function upstreamSummary(run, activeOnly=false){
  const scenarios=availableScenarios(run);
  const sets=(run.analyses.sets||[]).filter(set=>!activeOnly||areaScenarios(set,scenarios).length);
  return sets.map(set=>{
    const source=areaSourceSummary(set);
    const codes=activeOnly?areaScenarios(set,scenarios).map(s=>s.code):areaScenarioCodes(set.scenario,scenarios);
    const selection=codes.map(scenarioLabel).join(", ")||
      (set.scenario===ALL_AREA_SCENARIOS?"Geen scenario beschikbaar":"Kies een scenario");
    return [source,selection].filter(Boolean).join(" · ");
  }).join(" / ");
}
function drainageAhnLabel(version){
  if(!version)return "Standaard (nieuwste bij nieuwe run)";
  return version==="latest"?"Nieuwste beschikbare AHN":"AHN"+version;
}
function basisSummary(run){
  const settings=run.basisSettings||{};
  const unknown="Niet vastgelegd";
  const network=[];
  if(Object.hasOwn(settings,"eigen_hydamo")){
    network.push(settings.eigen_hydamo?"Eigen HyDAMO · "+rasterName(settings.eigen_hydamo):"GKW");
  }
  if(settings.met_rijkswateren)network.push("Rijkswateren in het rekennetwerk");
  if(settings.overige_waterschappen)network.push("Ook doelen bij andere waterschappen");
  if(settings.extra_afwateringsdoelen)network.push("Extra afwateringsdoelen · "+settings.extra_afwateringsdoelen.layer);
  const brands=settings.brandlagen?.lagen;
  const brand=brands?.length?brands.map(layer=>layer.layer||layer.bron).filter(Boolean).join(", "):brands?"Geen aanvullende lagen":unknown;
  const height=[];
  if(settings.ahn_version)height.push(drainageAhnLabel(settings.ahn_version));
  if(settings.dem_resampling)height.push("DEM "+settings.dem_resampling);
  if(settings.resolution_m!=null)height.push(nl(settings.resolution_m)+" m resolutie");
  const calculation=[];
  if(run.settings.workers)calculation.push(run.settings.workers+" workers");
  if(settings.duiker_tolerance!=null)calculation.push(nl(settings.duiker_tolerance)+" m duikertolerantie");
  if(settings.waterloop_snapafstand!=null)calculation.push(nl(settings.waterloop_snapafstand)+" m snapafstand voor waterlopen");
  return {network:network.join(" · ")||unknown,brand:brand||unknown,height:height.join(" · ")||unknown,calculation:calculation.join(" · ")||unknown};
}
function canUseBasis(run){
  return run?.status==="voltooid"&&!run.basisError;
}
function revealStep(id){
  $("body").querySelector(`[data-step="${id}"]`)?.focus({preventScroll:true});
}
function expandStep(id){
  const next=S.step===id?null:id;
  if(inlineSteps[S.view]){
    S.group=null;
    S.linkStep=null;
    S.pickWl=null;
    S.exitPick=null;
    S.placing=null;
    S.pickFor=null;
    S.newKind=null;
    M.pop=null;
  }
  S.wsDrop=false;
  S.step=next;
  S.view=stepViews[next]||"home";
  render();
  revealStep(id);
}
function runTime(value){
  const date=new Date(value);
  if(!value||Number.isNaN(date.getTime()))return "";
  return date.toLocaleString("nl-NL",{day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"});
}
function areaDisplayName(key,label){
  const area=[key,label].find(value=>/^waterschap(?:pen)?_\d+(?:_\d+)*$/.test(value));
  if(area){
    return authorityNames(area.split("_").slice(1));
  }
  return label||key||"Gebied onbekend";
}
function duplicateRunName(value){
  const run=S.run;
  if(!value||!run||run.name_locked)return "";
  const codes=run.area.codes||[];
  const sameSourceArea=S.importedFrom||(S.copyOf&&run.area.mode==="eigen");
  const originKey=sameSourceArea&&S.importedSelection===areaSelection(run.area)?S.importedAreaKey:null;
  const key=run.basis_scope||originKey||(run.area.mode==="waterschap"&&codes.length?
    (codes.length===1?"waterschap_":"waterschappen_")+[...codes].sort().join("_"):
    run.area.mode==="nl"?"nederland":"");
  if(!key)return "";
  const area=areaDisplayName(key,run.area.label);
  const duplicate=S.runChoices?.some(row=>{
    if(row.path===run.run_file)return false;
    const sameArea=row.area_key?key===row.area_key:
      area===areaDisplayName(row.area_key,row.scope);
    return sameArea&&[row.name,row.label].some(n=>n&&n.toLowerCase()===value.toLowerCase());
  });
  return duplicate?value+" bestaat al in "+area+" · kies een andere naam":"";
}
function shortRunPath(path){
  const parts=path.split(/[\\/]+/).filter(Boolean);
  return (parts.length>2?"..\\":"")+parts.slice(-2).join("\\");
}
function runPathTitle(path,date){
  const when=runTime(date);
  return when?path+"\nBerekend op "+when:path;
}
function parentDirectory(file){
  return file.replace(/[\\/][^\\/]+$/,"");
}
function resetCopy(button){
  clearTimeout(button.copyTimer);
  button.classList.remove("done");
}
async function copyRunPath(button,path){
  resetCopy(button);
  await navigator.clipboard.writeText(path);
  button.classList.add("done");
  button.copyTimer=setTimeout(()=>resetCopy(button),1400);
}
function calculationStatus(status,analysis,calculatedAt){
  if(status==="bezig")return "berekening bezig";
  if(status==="mislukt")return "berekening mislukt";
  if(status==="onderbroken")return "berekening onderbroken";
  if(analysis==="bezig")return "analyses bezig";
  if(analysis==="mislukt")return "analyses mislukt";
  if(analysis==="gewijzigd")return "analyses gewijzigd";
  if(status!=="voltooid"&&status!=="complete")return "nog niet berekend";
  const date=runTime(calculatedAt).split(",")[0];
  return date?"berekend "+date:"berekend";
}
function runDescription(r){
  return [r.area.label,runTime(r.saved_at||S.createdAt)].filter(Boolean).join(" · ");
}
function runNameError(name){
  if(!name)return "Vul bovenaan een runnaam in.";
  if(!/^[a-z0-9][a-z0-9_-]{0,99}$/i.test(name))return "Begin met een letter of cijfer. Gebruik maximaal 100 letters (a-z), cijfers, - of _.";
  return /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i.test(name)?"Deze naam is gereserveerd. Kies een andere naam.":"";
}
function bindRunChooser(){
  $("runs-help").innerHTML=screenHelp("home","Runs");
  const label=$("run-label"), copy=$("copy-path");
  function editName(){
    if(S.run.name_locked||S.saving)return;
    label.readOnly=false;
    label.focus();
    label.select();
  }
  $("rename-run").onclick=editName;
  label.onclick=()=>{if(label.readOnly)editName();};
  label.onkeydown=event=>{
    if(event.key==="Escape"||event.key==="Enter"){
      event.stopPropagation();
      if(event.key==="Escape"){
        label.value=S.run.label||"";
        label.readOnly=true;
        updateRunState(S.run);
      }
      label.blur();
    }
  };
  label.onblur=()=>{
    if(!S.run||label.readOnly)return;
    label.readOnly=true;
    const name=label.value.trim();
    label.value=name;
    if((name!==(S.run.label||"")||name&&name!==S.run.name)&&!S.run.name_locked){
      S.run.label=name;
      S.run.name=name;
      if(S.view==="script")V.script();
    }
    updateRunState(S.run);
  };
  label.oninput=()=>updateRunState(S.run);
  copy.onclick=attempt(()=>copyRunPath(copy,S.importedFrom?parentDirectory(S.importedFrom):S.run.run_directory));
  $("body").addEventListener("change",()=>updateRunState(S.run));
}
function updateRunToolbar(run){
  $("run-toolbar").hidden=!run;
  if(!run){$("stored-runs").hidden=!defaults;return;}
  const label=$("run-label");
  if(label.readOnly)label.value=run.label||"";
  $("rename-run").hidden=!!run.name_locked||run.status==="bezig"||S.analysisProgress?.status==="bezig";
  label.title=run.name_locked?"De naam staat vast sinds de eerste berekening.":"De runnaam wordt de mapnaam.";
  if(run.name_locked)label.value=run.label||run.name;
  label.placeholder=run.run_file?run.area.label||"Naamloze run":"Naamloze run";
  const source=S.importedFrom;
  const path=source?parentDirectory(source):run.run_directory;
  const complete=canUseBasis(run)&&!source&&(!run.basis_source_name||S.analysisProgress?.status==="voltooid");
  const short=path?shortRunPath(path):"";
  const end=short.lastIndexOf("\\")+1;
  const title=source||runPathTitle(path||"",complete?S.calculatedAt:null);
  if($("run-path").title!==title)resetCopy($("copy-path"));
  $("run-path").title=title;
  $("run-path").innerHTML=path?`<bdi>${source?"Uit ":""}${esc(short.slice(0,end))}<b>${esc(short.slice(end))}</b></bdi>`:
    S.copyOf?`<bdi>Gebaseerd op <b>${esc(S.copyOf)}</b></bdi>`:
    "<bdi>Nog geen runmap · Opslaan maakt de map aan</bdi>";
  $("copy-path").setAttribute("aria-label",source?"Pad van de oorspronkelijke map kopiëren":"Pad van de runmap kopiëren");
  const running=run.status==="bezig"||S.analysisProgress?.status==="bezig";
  $("run-status").textContent=loadingBasis.has(run)?"Waternetwerk laden…":
    S.analysisProgress?.status==="controleren"?"Resultaten controleren…":
    complete||running||run.basisError||basisStopped(run)?"":"nog niet berekend";
  $("run-help").innerHTML=screenHelp(S.view==="groups"?"points":S.view,"Runmaker");
  updateRunState(run);
}
function updateRunState(run){
  if(!run)return;
  const input=$("run-label");
  const pending=!input.readOnly&&input.value.trim()!==(run.label||"");
  const name=pending?input.value.trim():run.name;
  const duplicate=duplicateRunName(name);
  const error=duplicate||runNameError(name);
  const dirty=hasUnsavedRunChanges()||pending;
  const showError=!!error&&(!!duplicate||areaConfirmed(run)||!!input.value);
  input.setAttribute("aria-invalid",String(showError));
  $("run-name-error").textContent=showError?error:"";
  $("run-name-error").hidden=!showError;
  $("run-path").hidden=showError;
  $("copy-path").hidden=showError||!(S.importedFrom||run.run_directory);
  $("run-origin").hidden=showError||!(S.importedFrom||S.copyOf);
  $("run-origin").textContent=S.copyOf?"· nog niet opgeslagen":"· nog niet opgeslagen in deze datastore";
  $("run-status").hidden=showError;
  const save=$("run-toolbar").querySelector("[data-act=saverun]");
  save.disabled=loadingBasis.has(run)||run.status==="bezig"||S.analysisProgress?.status==="bezig"||!!error||!areaConfirmed(run)||!dirty;
  save.classList.toggle("dirty",dirty);
  save.title=duplicate?"Kies eerst een andere naam":dirty?"Er zijn wijzigingen die nog niet zijn opgeslagen":"Alles is opgeslagen";
  $("run-toolbar").querySelector("[data-act=script]").disabled=!!error||!areaConfirmed(run)||S.view==="script";
}
function modelDetails(run){
  const summary=basisSummary(run);
  const codes=run.area.codes||[];
  const area=run.area.label==="waterschap_"+codes.join("_")?authorityNames(codes):run.area.label;
  const fields=[
    ["Gebied",area],
    ["Waternetwerk",summary.network],
    ["Extra waterlopen + duikers",summary.brand],
    ["Hoogtedata",summary.height],
    ["Rekeninstellingen",summary.calculation],
  ];
  return `<dl class="model-details">
    ${fields.map(([name,value])=>`<dt>${name}</dt><dd>${esc(value)}</dd>`).join("")}
  </dl>`;
}
function reusedBasis(run){
  const path=/\.gpkg$/i.test(run.basis)?parentDirectory(run.basis):run.basis;
  const title=runPathTitle(path,S.calculatedAt);
  const source=run.basis_source_name+(S.basisSourceRemoved?" (run verwijderd)":"");
  return `<div class="bfrom">
    <div class="bft">
      <b title="Afwateringseenheden van ${esc(source)}">Afwateringseenheden van ${esc(source)}</b>
      <span class="rpath" title="${esc(title)}"><bdi>${esc(shortRunPath(path))}</bdi></span>
      <button class="rcopy" type="button" aria-label="Pad van de afwateringseenheden kopiëren" title="Pad kopiëren" data-act="copybasis">${$("copy-path").querySelector("svg").outerHTML}</button>
      <button class="btn" type="button" data-act="recalculate">Zelf opnieuw berekenen</button>
    </div>
    <p>Worden niet opnieuw berekend. Veranderen ze later in die map, dan stopt Runnen met een melding.</p>
  </div>`;
}
function basisRows(run){
  if(run.basis){
    const editable=Boolean(run.basisError);
    const file=rasterName(run.basis);
    const otherModel=/\.gpkg$/i.test(file)&&file!=="afwateringseenheden.gpkg";
    return `<div class="basis-selection">
      ${S.missingBasisPath?`<p class="smsg" role="alert" title="${esc(S.missingBasisPath)}">De afwateringseenheden komen uit run <b>${esc(run.basis_source_name)}</b>. Die map is niet gevonden.</p>`:
        run.basis_source_name?reusedBasis(run):""}
      ${!S.missingBasisPath&&(editable||otherModel)?`<p class="sub" title="${esc(run.basis)}">${esc(file)}</p>`:""}
      ${canUseBasis(run)&&!run.basis_source_name?`<div class="copy-run">
        <span>De afwateringseenheden liggen vast, want de deelgebieden en de afvoerkaart van deze run zijn erop gebaseerd. Wil je ze anders? Maak een nieuwe run. Deze run blijft bewaard.</span>
        <button class="btn" type="button" data-act="copyrun" title="Maakt een nieuwe run met dezelfde instellingen. Daarin pas je deze stap aan en worden de afwateringseenheden opnieuw berekend. Deze run blijft zoals hij is.">Aanpassen in een nieuwe run…</button>
      </div>`:""}
      ${canUseBasis(run)?modelDetails(run):""}
      ${editable?`<button class="btn small" type="button" data-act="pickbasis" title="Kies run.toml van de bronrun">Ander model kiezen…</button>
        <button class="btn small" type="button" data-act="detachbasis">Model loskoppelen…</button>`:""}
    </div>`;
  }
  const hint=S.copyOf?'<div class="bfrom copy-hint">Pas hieronder aan. Bij Runnen worden de afwateringseenheden opnieuw berekend.</div>':"";
  return hint+basisForm(run);
}

const stepTitles=["Gebied en afwateringseenheden","Scenario's","Waterverdeling","Afwateringsgebieden","Stationaire afvoer"];
const stepIds=["1","2","water","3A","3B"];
const big=()=>window.innerHeight>=820&&window.innerWidth>=1330;
const andList=items=>items.length<2?items.join(""):items.slice(0,-1).join(", ")+" en "+items.at(-1);
  const ICON = d => `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="${d}"/></svg>`;
const closeIcon=open=>open?ICON("M6 6l12 12M18 6L6 18"):ICON("M6 9l6 6 6-6");
function inletPending(run=S.run){
  return availableScenarios(run).some(s=>needsInlet(run,s.code));
}
function summaryFor(run,id){
  const done=canUseBasis(run), names=availableScenarios(run).map(s=>scenarioLabel(s.code));
  if(id==="1"){
    if(run.status==="onderbroken")return ["Onderbroken · Hervatten","warn"];
    if(run.status==="mislukt")return ["Mislukt · Bekijk de fout","warn"];
    if(run.basisError)return [S.missingBasisPath?"Bronrun ontbreekt":"Model niet beschikbaar","warn"];
    if(run.status==="bezig")return ["Berekening bezig",""];
    if(done&&run.basis_source_name)return ["van "+run.basis_source_name,"done"];
    if(done)return [S.calculatedAt?"Berekend op "+runTime(S.calculatedAt).split(",")[0]:"Berekend","done"];
    const ready=areaConfirmed(run)&&(run.network.source!=="eigen"||run.network.hydamo);
    return [basisOptions(run).slice(0,4).map(row=>row[2]).join(" · "),ready?"done":"warn"];
  }
  if(!done)return ["Bereken eerst stap 1","lock"];
  if(id==="2"){
    if(inletPending())return ["Inlaten dicht wacht op een inlaat in stap 3","warn"];
    return [names.join(", ")||"Geen scenario gekozen",names.length?"done":"warn"];
  }
  if(id==="water"){
    const errors=waterReviewErrors(run);
    if(errors.length){
      return [errors.length===1?"1 fout · starten geblokkeerd":errors.length+" fouten · starten geblokkeerd","warn"];
    }
    const review=pointReviews.get(run);
    const omitted=run.points.filter(pointNeedsReview).length;
    if(omitted){
      const count=run.points.length;
      return [count+(count===1?" punt":" punten")+" · "+omitted+(omitted===1?" vraagt aandacht":" vragen aandacht"),"warn"];
    }
    if(review?.error){return ["Controleer de waterverdeling","warn"];}
    if(inletPending())return ["Voeg een inlaat toe voor Inlaten dicht","warn"];
    const attention=currentModelChecks().water?.length||0;
    if(attention){
      return [attention===1?"1 aandachtspunt":attention+" aandachtspunten","warn"];
    }
    const n=run.points.length,m=run.groups.length;
    if(run.groups.some(g=>distributionIssues(g).length))return ["Een verdeelregel klopt niet","warn"];
    return [!n&&!m?"Geen punten":n+(n===1?" punt":" punten")+(m?" · "+m+" verdeelregel"+(m===1?"":"s"):""),n||m?"done":""];
  }
  const checking=S.analysisProgress?.status==="controleren"&&!hasUnsavedRunChanges();
  const resultLabel=ready=>checking?" · controle bezig":ready?" · berekend":" · nog te berekenen";
  const result=prefix=>!hasUnsavedRunChanges()&&S.analysisProgress?.status==="voltooid"&&
    S.analysisProgress.resultaten?.some(name=>name.startsWith(prefix+"/"));
  if(id==="3A"){
    const {sets=[],subareas:p}=run.analyses, all=p?[...sets,p]:sets;
    if(!all.length)return ["Geen gebieden gekozen",""];
    if(all.some(a=>a.source==="puntenbestand"&&!a.path))return ["Kies een puntenbestand","warn"];
    if(sets.some(a=>!names.length||a.scenario!=="*"&&!availableScenarios(run).some(s=>s.code===a.scenario)))return ["Kies een scenario","warn"];
    const label=area=>area.source==="alle-stuwen"?"alle stuwen":areaSourceSummary(area);
    const labels=sets.map(s=>"Gebieden · "+label(s));
    if(p)labels.push("Deelgebieden · "+label(p));
    const same=p&&sets.length===1&&p.source===sets[0].source&&(p.source==="alle-stuwen"||p.path===sets[0].path&&p.layer===sets[0].layer);
    const ready=(!sets.length||result("afwateringsgebieden"))&&(!p||result("afwateringsdeelgebieden"));
    return [(same?"Beide kaarten · "+label(p):labels.join(" · "))+resultLabel(ready),checking?"":"done"];
  }
  const selected=availableScenarios(run).filter(s=>s.calc);
  const missing=selected.filter(s=>dischargeError(s));
  if(!selected.length)return ["Geen afvoerkaart gekozen",""];
  if(missing.length===1)return [dischargeError(missing[0])[0]+" bij "+scenarioLabel(missing[0].code),"warn"];
  if(missing.length)return ["Specifieke afvoer ontbreekt bij "+andList(missing.map(s=>scenarioLabel(s.code))),"warn"];
  return [andList(selected.map(s=>scenarioLabel(s.code)))+resultLabel(result("stationaire_afvoer")),checking?"":"done"];
}
function stepMarkup(run,id){
  const i=stepIds.indexOf(id), open=id===S.step, first=i===0, title=stepTitles[i];
  const showSummary=!open||!first||
    basisStopped(run)||run.basisError;
  const [summary,state]=summaryFor(run,id), locked=state==="lock", card=open&&(!first||canUseBasis(run));
  const stopped=first&&basisStopped(run);
  const indicator=stopped?ICON(run.status==="onderbroken"?"M9 5l7 7-7 7":"M6 14l6-6 6 6"):closeIcon(open);
  const heading=`<button type="button" class="sh" data-step="${id}" ${stopped?"":`aria-expanded="${open}"`} ${locked?"disabled":""}>
    <span class="no ${state}">${i+1}</span><span class="ti">${title}</span>
    <span class="su ${state==="warn"?"wrn":first&&canUseBasis(run)?"ok":""}" title="${esc(summary)}">${showSummary?esc(summary):""}</span>
    ${locked?"":`<span class="chev2" aria-hidden="true">${indicator}</span>`}</button>`;
  const body=open?`<div id="step-${id}" class="step-content ${card?"sbody":""} ${id==="water"?"w3":""}">${first?basisRows(run):""}</div>`:"";
  return `<section class="step run-step ${locked?"lock":card?"sopen":open?"cur":""}">${card?'<div class="scard">':""}${heading}${body}${card?"</div>":""}</section>`;
}
function shortcuts(ids,title,disabled=false){
  return `<p class="later">${title}: ${ids.map(id=>{
    const i=stepIds.indexOf(id), label=(i+1)+" "+stepTitles[i];
    return disabled?label:`<button class="lj" data-step="${id}">${label}</button>`;
  }).join(" · ")}</p>`;
}
function basisStopped(run){
  return ["onderbroken","mislukt"].includes(run?.status);
}
function basisStopMarkup(run){
  if(!basisStopped(run))return "";
  const stop=S.basisStop||{}, interrupted=run.status==="onderbroken";
  const detail=interrupted?(stop.log_path?"Het productielog bevat geen fout. Hervatten gebruikt de opgeslagen voortgang.":
    "Hervatten gebruikt de opgeslagen voortgang.") :
    stop.error||run.error||"De berekening is met een fout gestopt.";
  return `<section class="basis-stop" id="basis-stop" tabindex="-1" aria-labelledby="basis-stop-title">
    <span class="basis-stop-icon" aria-hidden="true">${ICON("M12 3 2 21h20L12 3Zm0 6v5m0 3h.01")}</span>
    <div><h2 id="basis-stop-title">De berekening van de afwateringseenheden is ${interrupted?"onderbroken":"mislukt"}</h2>
      ${stop.stop_detail?`<p>${esc(stop.stop_detail)}</p>`:""}
      <p>${esc(detail)}</p>
      <div class="basis-stop-actions">
        <button type="button" class="btn primary" data-act="resumebasis">Hervatten</button>
        ${stop.log_path?`<button type="button" class="basis-stop-link" data-act="openbasislog">Log openen</button>
        <button type="button" class="basis-stop-link" data-act="copybasislog" aria-label="Pad van het productielog kopiëren">${$("copy-path").querySelector("svg").outerHTML} Pad kopiëren</button>`:""}
      </div>
    </div>
  </section>`;
}
function analysisEventTime(value){
  const time=new Date(value);
  if(!value||Number.isNaN(time.getTime()))return "";
  const hour=time.toLocaleTimeString("nl-NL",{hour:"2-digit",minute:"2-digit"});
  if(time.toDateString()===new Date().toDateString())return `om ${hour}`;
  const date=time.toLocaleDateString("nl-NL",{day:"numeric",month:"short",year:"numeric"});
  return `op ${date} om ${hour}`;
}
function analysisFailureNotice(progress){
  if(progress?.status!=="mislukt"||!progress.fout)return "";
  const when=analysisEventTime(progress.mislukt_om);
  const free=progress.schijfruimte_nu;
  const previous=analysisEventTime(progress.vorig_resultaat_om);
  const detail=free
    ?`${previous?`Laatste opgeslagen resultaat ${esc(previous)}. `:""}De vorige analyse stopte omdat de schijf vol was. Er is nu ${esc(free)} vrij.`
    :esc(progress.fout);
  const outdated=progress.vorig_model_sha256?" Eerdere resultaten horen bij het vorige afwateringsmodel.":"";
  const title=when?`Mislukt ${when}`:"Mislukt";
  return `<div class="previous-analysis analysis-error${free?" disk-recovered":""}" role="status">
    <span><strong>${esc(title)}</strong> · ${detail}${outdated}</span>
    <div class="analysis-error-actions"><button type="button" class="btn" data-act="retryanalysis">${free?"Analyse starten":"Opnieuw starten"}</button>
    <button type="button" class="btn" data-act="openanalysislog">Log openen</button></div></div>`;
}
function showRunWarnings(run){
  const steps=$("body").querySelector(".steps");
  if(!steps)return;
  steps.querySelectorAll(":scope > .previous-analysis, :scope > .smsg").forEach(el=>el.remove());
  const warning=S.analysisProgress?.status==="bezig"?"Analyses worden uitgevoerd.":"";
  const failure=analysisFailureNotice(S.analysisProgress);
  const previous=S.analysisProgress?.status==="gewijzigd";
  const files=S.analysisProgress?.bijwerken;
  let changed="";
  if(run.previous_model_sha256){
    changed='<div class="previous-analysis" role="status"><span>Het afwateringsmodel is gewijzigd. Eerdere resultaten horen bij het vorige model.</span><button type="button" id="recalculate-analysis">Opnieuw berekenen</button></div>';
  }else if(previous&&!S.analysisProgress.resultaat_gewijzigd&&Array.isArray(files)){
    if(!files.length)changed='<p class="previous-analysis analysis-update">De selectie is gewijzigd. Klik op Runnen om de kaart bij te werken.</p>';
  }else if(previous){
    changed='<div class="previous-analysis" role="status"><span>De invoer is gewijzigd na deze berekening. De resultaten horen bij de vorige invoer.</span><button type="button" id="recalculate-analysis">Opnieuw berekenen</button></div>';
  }
  const issues=[!S.missingBasisPath&&run.basisError,run.reopenWarning,warning].filter(Boolean);
  steps.insertAdjacentHTML("afterbegin",failure+changed+issues.map(note=>`<p class="smsg" role="status">${esc(note)}</p>`).join(""));
  $("recalculate-analysis")?.addEventListener("click",()=>ACT.script());
}

function refreshResultStatus(run){
  // Werk de koppen bij zonder de invoervelden, focus of kaart opnieuw op te bouwen.
  updateRunToolbar(run);
  showRunWarnings(run);
  if(S.view==="script")showReplacements(run);
  if(S.view==="points"&&S.analysisProgress?.opgeplust)updateWaterStatus();
  for(const id of ["3A","3B"]){
    const summary=$("body").querySelector(`[data-step="${id}"] .su`);
    if(!summary)continue;
    const [label,state]=summaryFor(run,id);
    summary.parentNode.querySelector(".no").className="no "+state;
    summary.textContent=label;
    summary.title=label;
  }
}

V.home=()=>{
  const run=S.run, body=$("body");
  if(!run){body.replaceChildren();return;}
  if(S.step===undefined){
    S.step=canUseBasis(run)?null:"1";
  }
  if(!canUseBasis(run)&&S.step!=="1"&&S.step){S.step="1";S.view="home";}
  const editing=S.step==="1"&&S.view!=="home", compact=!big()&&["water","2"].includes(S.step);
  const index=stepIds.indexOf(S.step);
  const first=compact&&index===2?shortcuts(stepIds.slice(0,2),"Ervoor"):stepMarkup(run,"1");
  const others=editing?shortcuts(stepIds.slice(1),"Daarna",!canUseBasis(run)):
    compact?stepMarkup(run,S.step)+shortcuts(stepIds.slice(index+1),"Daarna"):stepIds.slice(1).map(id=>stepMarkup(run,id)).join("");
  body.innerHTML=`<div class="steps ${editing?"editing":index>0?"sx":""}">
    ${basisStopMarkup(run)}${first}${others}</div>`;
  showRunWarnings(run);
  body.querySelectorAll("[data-step]").forEach(b=>b.onclick=()=>{
    if(b.dataset.step==="1"&&basisStopped(run)){
      if(run.status==="onderbroken")ACT.resumebasis();
      else $("basis-stop")?.focus();
      return;
    }
    expandStep(b.dataset.step);
  });
  const editor=$("step-"+S.step);
  if(!editor)return;
  if(S.step==="1")bindBasisForm(editor);
  else if(S.step==="3B"){editor.innerHTML=dischargeChoices(run);bindDischargeChoices(run);}
  else V[S.view](editor);
  const checks=currentModelChecks();
  if(S.step==="water"){
    showWaterChecks(editor);
    return;
  }
  const warnings=S.step==="3A"?checks.sets||[]:[];
  if(warnings.length){
    const messages=warnings.map(message=>`<li>${esc(message)}</li>`).join("");
    editor.insertAdjacentHTML("afterbegin",`<details class="smsg" ${warnings.length===1?"open":""}><summary>${warnings.length} ${warnings.length===1?"aandachtspunt":"aandachtspunten"}</summary><ul>${messages}</ul></details>`);
  }
};
const FOLDER='<svg class="fico" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" aria-hidden="true"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';
const fr=(label,control,cls="")=>`<div class="fl ${cls}">${label}</div><div class="fc ${cls}">${control}</div>`;
function radios(name,current,options,attr=""){
  return `<div class="seg">${options.map(([value,label,title])=>`<label title="${esc(title||label)}"><input type="radio" name="${name}" ${attr} value="${esc(value)}" ${current===value?"checked":""}> ${esc(label)}</label>`).join("")}</div>`;
}
function removeFileButton(action,name){
  const label=esc(name+" uit de run verwijderen");
  return `<button class="remove-file" type="button" ${action} aria-label="${label}" title="${label}"><svg aria-hidden="true" width="15" height="15" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2 5h16M7 5V2h6v3M4 5l1 13h10l1-13M8 8v7m4-7v7"/></svg></button>`;
}
function fileChoice(file,choose,reset,empty,layer){
  return `<div class="file"><button type="button" class="fbtn" ${choose}>${FOLDER}${file?"Ander bestand…":"Kies bestand…"}</button>
    <span class="fname ${file?"":"none"}" title="${esc(file||"")}">${file?esc(rasterName(file)+(layer?" · "+layer:"")):empty}</span>
    ${file?removeFileButton(reset,rasterName(file)+(layer?" · "+layer:"")):""}</div>`;
}
function moreControl(key){
  return `<button type="button" class="lnk more" data-more="${key}" aria-expanded="${!!S[key]}">Meer instellingen ${S[key]?"▴":"▾"}</button>`;
}
function areaValid(a){
  return a.mode==="nl"||(a.mode==="waterschap"?a.codes.length>0:
    a.how==="teken"?a.closed&&a.draw.length>=3:a.how==="bestand"?!!(a.file&&a.layer):
    a.bounds.xmax>a.bounds.xmin&&a.bounds.ymax>a.bounds.ymin);
}
let checkingArea;
function validateArea(){
  const run=S.run,area=run.area;
  if(run.basis||!areaValid(area)||areaConfirmed(run)||S.pendingRectangle)return;
  const selection=areaSelection(area);
  if(checkingArea?.area===area&&checkingArea.selection===selection)return;
  const check=checkingArea={area,selection};
  attempt(async()=>{
    try{
      const result=await command("confirm-area",{production:productionOptions(run),drawing:drawingForRun(run)});
      if(checkingArea!==check||S.run!==run||areaSelection(area)!==selection)return;
      if(result.confirmed){
        const clean=!hasUnsavedRunChanges();
        area.confirmed=selection;
        if(clean)rememberRunSetup();
        updateRunState(run);
      }
    }finally{
      if(checkingArea===check)checkingArea=null;
    }
  })();
}
function ownArea(a){
  const box=$("own-area");
  box.hidden=S.view!=="area"||a.mode!=="eigen";
  if(box.hidden){box.replaceChildren();return;}
  const icons={teken:"M4 20l4-1 11-11-3-3L5 16l-1 4zM14 6l3 3",rechthoek:"M4 6h16v12H4z",bestand:"M6 3h8l4 4v14H6zM14 3v4h4"};
  const tabs=[["teken","Tekenen"],["rechthoek","Rechthoek"],["bestand","Bestand"]].map(([key,title])=>
    `<button class="${key===a.how?"on":""}" data-how="${key}" aria-pressed="${key===a.how}">${ICON(icons[key])}${title}</button>`).join("");
  const draw=a.how==="teken",n=a.draw.length;
  const file=fileChoice(a.file,'data-act="pickarea"','data-act="cleararea"',"geen bestand gekozen");
  box.innerHTML=`<div class="mph">Eigen gebied<button class="mx" data-go="home" aria-label="Sluiten">${closeIcon(true)}</button></div>
    <div class="mtabs">${tabs}</div><div class="mpb">${a.how==="bestand"?file+
    (a.file?`<label class="mfield">Laag <select class="sel" id="alay">${(a.layers||[a.layer]).map(l=>`<option ${a.layer===l?"selected":""}>${esc(l)}</option>`).join("")}</select></label>`:"")+
    '<p class="mhint">GeoPackage of GeoJSON met vlakken. Meerdere vlakken worden samengevoegd.</p>':
    `<p class="mtxt">${draw?(a.closed?"Getekend gebied":n?n+" "+(n===1?"hoekpunt":"hoekpunten")+". Klik verder, of sluit af met Klaar of een dubbelklik.":"Klik op de kaart om de hoekpunten van het gebied te zetten."):"Houd de muis ingedrukt en sleep een rechthoek over het gebied."}</p>`}</div>
    ${draw&&n?`<div class="mpf">${a.closed?'<button class="mbtn" data-act="drawclear">Opnieuw tekenen</button>':
    '<button class="mbtn" data-act="drawundo">Laatste punt weg</button>'+(n>=3?'<button class="mbtn dark" data-act="drawclose">Klaar</button>':'')}</div>`:""}`;
  if($("alay"))$("alay").onchange=e=>{a.layer=e.target.value;render();};
}
function areaForm(a){
  let html=fr("Soort",radios("am",a.mode,[["waterschap","Waterschap"],["nl","Heel Nederland"],["eigen","Eigen gebied"]]));
  if(a.mode==="waterschap"){
    const label=a.codes.length?authorityNames(a.codes):"Kies een waterschap";
    html+=fr("Waterschap",`<div class="dd"><button class="ddbtn" data-act="wsdrop" aria-expanded="${!!S.wsDrop}"><span>${esc(label)}</span>${closeIcon(false)}</button>
    ${S.wsDrop?`<div class="ddpop">${authorityChoices(a.codes)}</div>`:""}</div>`);
  }else if(a.mode==="nl")html+=fr("","<span class='hint'>Lange rekentijd. Reken eerst één waterschap door.</span>");
  else {
    const detail=a.how==="bestand"&&areaValid(a)
      ?rasterName(a.file)+", laag "+a.layer
      :areaValid(a)?a.label:a.how==="bestand"?"Kies in de pop-up op de kaart een bestand.":"Teken het gebied op de kaart.";
    html+=fr("Op de kaart",`<span class="hint">${esc(detail)}</span>`);
  }
  return html;
}
function areaLabel(){const a=S.run.area;
  a.label=a.mode==="waterschap"?(authorityNames(a.codes)||"Kies een waterschap"):a.mode==="nl"?"Heel Nederland":
   a.how==="teken"?(a.closed?"Getekend gebied":"Eigen gebied, nog niet getekend"):a.how==="rechthoek"?"Rechthoek "+Math.round((a.bounds.xmax-a.bounds.xmin)/1000)+" × "+Math.round((a.bounds.ymax-a.bounds.ymin)/1000)+" km":(a.file?"Eigen gebied uit "+rasterName(a.file):"Eigen gebied, nog geen bestand");}
// schematische kaart (0–800 × 0–700) ↔ RD: x = 120000 + 100·px, y = 430000 − 100·py
function lengthField(key,value,title,ph=""){
  return `<span class="unit"><input class="num" type="number" min="0" step="any" id="${key}" data-setting="${key}" value="${esc(value)}" placeholder="${ph}" aria-label="${title}"> m</span>`;
}
function setting(key,title){
  return `<label class="chk"><input type="checkbox" data-setting="${key}" ${S.run.settings[key]?"checked":""}> ${title}</label>`;
}
function networkForm({network:n,settings:s,area}){
  const source=(value,title,text)=>`<label><input type="radio" name="nw" value="${value}" ${n.source===value?"checked":""}> ${title}<small>${text}</small></label>`;
  let html=fr("Bron",`<div class="vseg">${source("gkw","GKW en rijkswateren","wordt automatisch opgehaald")}${source("eigen","Eigen HyDAMO-levering","vervangt de GKW-gegevens")}
    ${n.source==="eigen"?`<div class="nest">${fileChoice(n.hydamo,'data-act="pickhydamo"','data-act="clearhydamo"',"nog geen HyDAMO-bestand gekozen")}</div>`:""}</div>`);
  html+='<div class="sepline"></div>'+fr("Extra afwateringsdoelen",fileChoice(n.extraGoals?.path,'data-act="pick-extra-goals"','data-act="clear-extra-goals"',"optioneel, punten om te splitsen",n.extraGoals?.layer));
  html+=area.mode==="waterschap"?fr("Ook meenemen",setting("overige","Waterlopen van andere waterschappen als afwateringsdoel")+
    `<div class="xrow">${setting("metRws","Rijkswateren in het rekennetwerk")}${moreControl("moreNet")}</div>`):fr("",moreControl("moreNet"));
  if(!S.moreNet)return html;
  const dist=(key,v,title,descr,ph)=>fr("",`<span class="dist">${lengthField(key,v,title,ph)}<span class="dh"><b>${title}</b> ${descr}</span></span>`,"wide");
  const snap=s.snapafstand??2;
  html+=dist("snapafstand",snap,"Gaten dichten.",+snap===0?"Staat uit: gaten tussen waterlopen blijven open.":
    `Zit er ${nl(snap)} m of minder tussen het eind van een primaire waterloop en het begin van de volgende, dan worden ze aan elkaar gekoppeld.`);
  html+=dist("aansluit",s.aansluit,"Korte stukken naast duikers.",!s.aansluit?
    "Staat uit. Vul een lengte in: kortere stukken waterloop naast een duiker krijgen dan geen eigen afwateringsgebied.":
    `Stukken waterloop van ${nl(s.aansluit)} m of korter naast een duiker krijgen geen eigen afwateringsgebied.`,"geen");
  return html+(S.urlOpen||s.rws?fr("Downloadadres rijkswateren",`<input class="url" type="text" data-setting="rws" value="${esc(s.rws)}" placeholder="standaard downloadadres">`):
    fr("",'<button class="lnk more" data-more="urlOpen">Ander downloadadres voor rijkswateren gebruiken</button>',"wide"));
}
function brandForm({brand}){
  const items=[...brand.layers,...brand.own].map((l,i)=>{
    const src={bgt:"BGT",top10:"TOP10NL",osm:"OSM"}[l.group]||"Eigen";
    const name=l.label?.split(" – ").at(-1)||l.layer||l.bron;
    return [{n:name[0].toUpperCase()+name.slice(1),src,b:l.value??"",p:l.prio??"",on:l.on,file:l.path?rasterName(l.path)+" · "+l.layer:""},
      i<brand.layers.length?"p"+i:"o"+(i-brand.layers.length)];
  });
      const line = ([l, i]) => `<div class="vr ${l.on ? '' : 'off'}"><label class="chk" title="${esc(l.n)} (${l.src})"><input type="checkbox" data-bon="${i}" ${l.on ? 'checked' : ''}> ${esc(l.n)}</label><input class="num" type="number" data-bval="${i}" value="${l.b}" ${l.on ? '' : 'disabled'} aria-label="Brandwaarde ${esc(l.n)} (${l.src})"><input class="num" type="number" data-bprio="${i}" value="${l.p}" ${l.on ? '' : 'disabled'} aria-label="Prioriteit ${esc(l.n)} (${l.src})"></div>`;
      const sourceTips = {
        BGT: 'Basisregistratie Grootschalige Topografie',
        TOP10NL: 'Basisregistratie Topografie op schaal 1:10.000',
        OSM: 'OpenStreetMap',
        Eigen: 'GeoPackage met lijnen of vlakken',
      };
      const COLS = '<h4 title="Hoogteverandering in meters: negatief verlaagt de hoogte, positief verhoogt">Brand</h4><h4 title="Welke laag voorgaat waar lagen overlappen: hoger gaat voor">Prio</h4>';
      const head = (g, name, cols) => `<div class="lhead" title="${sourceTips[g]}"><div class="vr vh"><b class="lname">${name}</b>${cols ? COLS : ''}</div></div>`;
      const group = g => items.filter(([l]) => l.src === g).map(line).join('');
      const card = (g, cols) => `<div class="lcard">${head(g, g, cols)}${group(g)}</div>`;
      // één klik: de knop opent meteen de bestandskiezer; daarna staat de laag er direct bij en pas je hem op de regel aan
      const own = items.filter(([l]) => l.src === 'Eigen');
      const ownLine = ([l, i]) => `<div class="vr own ${l.on ? '' : 'off'}"><div class="brand-name"><input type="checkbox" data-bon="${i}" aria-label="Gebruik ${esc(l.file)}" ${l.on ? 'checked' : ''}><button type="button" class="brand-zoom" data-bzoom="${i.slice(1)}" title="Zoom naar ${esc(l.file)}" style="--brand-color:${brandColor(+i.slice(1))}" ${l.on ? '' : 'disabled'}>${esc(l.file)}</button></div><input class="num" type="number" data-bval="${i}" value="${l.b}" ${l.on ? '' : 'disabled'} aria-label="Brandwaarde ${esc(l.file || '')}"><input class="num" type="number" data-bprio="${i}" value="${l.p}" ${l.on ? '' : 'disabled'} aria-label="Prioriteit ${esc(l.file || '')}">${removeFileButton('data-bdel="'+i.slice(1)+'"',l.file)}</div>`;
      const addOwn = `<button class="addbtn add2" data-act="addownbrand"><span aria-hidden="true">+</span> Eigen laag toevoegen</button>`;
      const ownCard = own.length
        ? `<div class="lcard own-layers">${head('Eigen', 'Eigen lagen', 1)}${own.map(ownLine).join('')}${addOwn}</div>`
        : `<div class="lcard lempty" title="${sourceTips.Eigen}">${addOwn}<div class="ldesc">Eigen ${sourceTips.Eigen}</div></div>`;
      // 'Meer instellingen' staat in de linkerkolom, waar onder TOP10NL nog ruimte is
      const more = `<div class="lmore">${moreControl('moreBrand')}</div>`;
      const table = `<div class="vt"><div class="lcol">${card('BGT', 1)}${card('TOP10NL', 0)}${more}</div><div class="lcol">${card('OSM', 1)}${ownCard}</div></div>`;
      return fr('', table, 'wide') + (S.moreBrand ? fr('', `<div class="lmrow"><label class="lm">Koppelafstand duikers ${lengthField("duiker",S.run.settings.duiker,"Koppelafstand duikers")}</label></div>`, 'wide') : '')
}
const BRAND_STD=[
 ["bgt_waterdelen","BGT – water","bgt",-10,2,"Watervlakken uit de BGT"],
 ["bgt_duikers","BGT – duikers","bgt",-10,2,"Kunstwerkdelen met functie duiker"],
 ["bgt_wegdelen","BGT – wegen","bgt",2,3,"Verhoogt wegen; standaard uit",false],
 ["top10nl_waterdeel_vlak","TOP10NL – watervlakken","top10",-5,0,""],
 ["top10nl_waterdeel_lijn","TOP10NL – waterlijnen","top10",-5,0,""],
 ["osm_duikers","OSM – duikers","osm",-10,1,""],
 ["osm_canals","OSM – kanalen","osm",-5,1,""],
 ["osm_ditches","OSM – sloten en greppels","osm",-5,1,""],
 ["osm_drains","OSM – afvoerwatergangen","osm",-5,1,""],
 ["osm_streams","OSM – beken","osm",-5,1,""]];
function brandDefaults(){return BRAND_STD.map(([bron,label,group,value,prio,note,on])=>({bron,label,group,value,prio,note,on:on!==false}));}
function brandSummary(b){const n=b.layers.filter(l=>l.on).length, o=b.own.filter(l=>l.on).length;
  if(!n&&!o) return "Geen";
  const std=JSON.stringify(b.layers.map(l=>[l.on,l.value,l.prio]))===JSON.stringify(brandDefaults().map(l=>[l.on,l.value,l.prio]));
  return (std?"Standaardset":n+" openbare lagen")+(o?" + "+o+" eigen":"");}
  const RESAMPLE = [['min', 'Laagste waarde (standaard)'], ['average', 'Gemiddelde'], ['nearest', 'Dichtstbijzijnde'], ['bilinear', 'Bilineair'], ['cubic', 'Kubisch'], ['cubic_spline', 'Kubische spline'], ['lanczos', 'Lanczos'], ['max', 'Hoogste waarde'], ['med', 'Mediaan'], ['q1', 'Eerste kwartiel'], ['q3', 'Derde kwartiel']];
function basisOptions(run){
  const {area,network,brand,settings:s}=run;
  const count=[Number(s.snapafstand??2)!==2,s.aansluit,s.rws,s.metRws,s.overige].filter(Boolean).length;
  const source=network.source==="gkw"?"GKW en rijkswateren":network.hydamo?"HyDAMO uit "+rasterName(network.hydamo):"Eigen HyDAMO, nog geen bestand";
  const height=s.ahn&&s.ahn!=="latest"?"AHN"+s.ahn:"Nieuwste AHN";
  const extra=[s.offline&&"offline",s.refresh&&"opnieuw downloaden",s.debug&&"tussenbestanden bewaren"].filter(Boolean);
  return [
    ["area","Gebied",area.mode==="waterschap"&&!area.codes.length?"Nog geen waterschap gekozen":area.label,()=>areaForm(area),!areaValid(area)],
    ["network","Waternetwerk",source+(count?" · "+count+" aangepast":""),()=>networkForm(run),network.source==="eigen"&&!network.hydamo],
    ["brand","Extra waterlopen + duikers",brandSummary(brand)+(+s.duiker!==0.5?" · duikers "+nl(s.duiker)+" m":""),()=>brandForm(run)],
    ["terrain","Hoogtedata",height+(s.dem!=="min"?", "+(RESAMPLE.find(row=>row[0]===s.dem)?.[1]||s.dem).toLowerCase():""),
      ()=>fr("Versie",radios("ahn",s.ahn||"latest",[["latest","Nieuwste AHN"],["4","AHN4"],["5","AHN5"],["6","AHN6"]],'data-setting="ahn"'))+
      fr("Hoogte per rekencel",`<select class="sel" id="dem" data-setting="dem">${RESAMPLE.map(([v,t])=>`<option value="${v}" ${s.dem===v?"selected":""}>${t}</option>`).join("")}</select>`)],
    ["settings","Rekeninstellingen",extra.join(", ")||"verder standaard",()=>fr("Downloaden",setting("offline","Alleen al gedownloade gegevens (offline)")+setting("refresh","Gegevens opnieuw downloaden"))+fr("Controle",setting("debug","Tussenbestanden bewaren"))]
  ];
}
function basisForm(run){
  return `<div class="dl">${basisOptions(run).map(([key,title,value,form,todo])=>{
    const open=S.view===key;
    const toggle=`data-open="${key}" aria-expanded="${open}"`;
    const arrow=`<span class="chev2">${closeIcon(open)}</span>`;
    const heading=key==="settings"?`<div class="rh rhc"><button class="rhk" ${toggle}><span class="k">${title}</span></button>
      <span class="vcell"><span class="wstep"><button data-workers="-1" aria-label="Minder workers">−</button><input id="w" type="number" min="1" max="32" data-setting="workers" value="${run.settings.workers}" aria-label="Aantal workers"><button data-workers="1" aria-label="Meer workers">+</button></span><span class="wlab">workers</span><span class="val2" data-open="${key}">${esc(value)}</span></span>
      <button class="chevbtn" ${toggle} aria-label="Overige rekeninstellingen ${open?"sluiten":"openen"}">${arrow}</button></div>`:
      `<button type="button" class="rh" ${toggle}><span class="k">${title}</span><span class="val ${todo?"todo":""}">${esc(value)}</span>${arrow}</button>`;
    return `<div class="row ${open?"open":""}">${heading}${open?`<div class="inrow"><div class="form">${form()}</div>${todo?`<p class="why2">${key==="area"?"Kies een gebied.":"Kies een HyDAMO-bestand."}</p>`:""}</div>`:""}</div>`;
  }).join("")}</div>`;
}
function bindBasisForm(editor){
  const {settings,area,network}=S.run;
  editor.querySelectorAll("[data-open]").forEach(b=>b.onclick=()=>go(b.dataset.open===S.view?"home":b.dataset.open));
  editor.querySelectorAll("[data-workers]").forEach(b=>b.onclick=()=>{
    settings.workers=Math.min(32,Math.max(1,+settings.workers+Number(b.dataset.workers)));
    render();
  });
  editor.querySelectorAll("[data-setting]").forEach(field=>field.onchange=()=>{
    const k=field.dataset.setting;
    settings[k]=k==="workers"?Math.min(32,Math.max(1,Math.round(+field.value))):field.type==="checkbox"?field.checked:field.value;
    if(k==="offline"&&field.checked)settings.refresh=false;
    if(k==="refresh"&&field.checked)settings.offline=false;
    render();
  });
  editor.querySelectorAll("[name=nw]").forEach(b=>b.onchange=()=>{network.source=b.value;render();});
  editor.querySelectorAll("[name=am]").forEach(b=>b.onchange=()=>{
    S.wsDrop=false;
    area.mode=b.value;
    areaLabel();render();
  });
  if($("authorities")){
    const query=$("authority-search");
    query.oninput=()=>{
      for(const row of $("authorities").children)row.hidden=!row.textContent.toLowerCase().includes(query.value.toLowerCase());
    };
    $("authorities").onchange=e=>toggleAuthority(e.target.dataset.code);
  }
  if(S.view==="area")refreshArea();
}
document.addEventListener("click",event=>{
  const button=event.target.closest("[data-more]");
  if(button){const key=button.dataset.more;S[key]=!S[key];render();}
  if(S.wsDrop&&!event.target.closest(".dd,[data-authority]")){S.wsDrop=false;render();}
});
document.addEventListener("keydown",event=>{
  if(event.defaultPrevented||event.key!=="Escape"||$("dlg").open||!S.run||S.saving||
     $("switch-run").getAttribute("aria-expanded")==="true"||S.placing||S.pickWl||S.linkStep||S.exitPick||M.pop)return;
  if(S.view==="script"){
    event.preventDefault();
    go("home");
    $("run-toolbar").querySelector("[data-act=script]").focus();
    return;
  }
  if(S.wsDrop){S.wsDrop=false;render();}
  else if(S.waterMenu){S.waterMenu=null;render();}
  else if(S.view==="groups")go("points");
  else if(S.step==="1"&&S.view!=="home")go("home");
  else if(S.step)expandStep(S.step);
});
function changePointKind(point,kind){
  if(!Object.hasOwn(KLASS,kind)||point.klass===kind)return;
  const waiting=inletPending();
  const next=kind==="lozing"?"externe aanvoer":kind==="inlaat"?"inlaten":"verdelen";
  for(const [scenario,cell] of Object.entries(point.vals)){
    const rule=pointRule(point,scenario);
    if(kind==="lozing"){
      cell.functie=next;
      cell.eenheid="m3/s";
    }else if(point.klass==="lozing"||rule==="extern"||(rule==="altijd"&&kind==="uitlaat")){
      if(cell.status==="dicht"){
        cell.functie=next;
      }else{
        delete point.vals[scenario];
      }
    }else if(["debiet","pct"].includes(rule)){
      cell.functie=next;
    }else if(rule==="altijd"||rule==="max"){
      cell.functie=rule==="altijd"?"aanvullen":"begrenzen";
    }
  }
  point.functie=next;
  delete point.bronclassificatie;
  point.klass=kind;
  if(kind==="lozing"){
    point.eenheid="m3/s";
  }
  point.rulesChanged=true;
  S.run.wvSaved=false;
  render();
  if(waiting&&!inletPending())toast(`${point.code} is nu een inlaat. Inlaten dicht kan nu berekend worden.`);
}
function scenarioNameError(code){
  if(!code)return "Vul een scenarionaam in om de waarde op te slaan.";
  if(S.run.scenarios.some(s=>s.code===code))return "Deze scenarionaam bestaat al. Kies een andere naam of wis de invoer.";
  if(!/^[a-z][a-z0-9_]*$/.test(code)){
    return "Begin de scenarionaam met een kleine letter. Gebruik kleine letters, cijfers en underscores.";
  }
  if(["code","kunstwerktype","waterloop","functie","classificatie","eenheid","opmerkingen","bronfunctie",
    "aansluiting","van_waterloop","naar_waterloop","fid","geom","geometry","uitgeschakeld","bronclassificatie","bronnotities","gekozen_passage","sluitroute","regel"].includes(code)){
    return "Deze naam is al in gebruik als veldnaam. Kies een andere scenarionaam.";
  }
  const suffixes=["functie","eenheid","status","van_waterloop","naar_waterloop","regel"];
  if(S.run.scenarios.some(s=>suffixes.some(suffix=>
    `${s.code}_${suffix}`===code||`${code}_${suffix}`===s.code))){
    return "Deze naam botst met een veld van een ander scenario.";
  }
  return "";
}


function showWaterChecks(editor){
  const previous=editor.querySelector(".water-checks");
  const errors=waterReviewErrors(S.run);
  const warnings=currentModelChecks().water||[];
  const messages=[...errors,...warnings];
  const expanded=previous?.open??(errors.length===1&&messages.length===1);
  previous?.remove();
  if(!messages.length){
    return;
  }
  const items=messages.map(message=>`<li>${esc(message)}</li>`).join("");
  const title=[
    errors.length===1?"1 fout":errors.length?errors.length+" fouten":"",
    warnings.length?warningCount(warnings.length):""
  ].filter(Boolean).join(" · ");
  editor.insertAdjacentHTML("afterbegin",`<details class="smsg water-checks" ${expanded?"open":""}>
    <summary>${title}</summary><ul>${items}</ul></details>`);
}

function markWaterverdelingDirty(){
  S.run.wvSaved=false;
  refreshPointReview(S.run);
  const step=document.querySelector('[data-step="water"] .su');
  if(step){
    const [label,state]=summaryFor(S.run,"water");
    step.textContent=label;step.title=label;
    step.classList.toggle("wrn",state==="warn");
    step.parentNode.querySelector(".no").className="no "+state;
    const editor=$("step-water");
    if(editor){
      showWaterChecks(editor);
    }
  }
  updateRunState(S.run);
}
const removedPoints=new WeakMap();

function hoverListRow(event,enabled){
  const row=event.target.closest(".editable-row[data-sel], .editable-row[data-grpsel]");
  if(!row||row.contains(event.relatedTarget))return;
  const id=row.dataset.sel||row.dataset.grpsel;
  const attribute=row.dataset.sel?"pt":"grp";
  const marker=[...$("overlay").querySelectorAll("[data-"+attribute+"]")]
    .find(el=>el.dataset[attribute]===id);
  marker?.classList.toggle("list-hover",enabled);
}

function firstScenarioControls(){
  return `<div id="table-scenario-start">
    <p class="sub">Maak een scenario om waarden in % of m³/s in te voeren.</p>
    <button class="btn small primary" type="button" id="table-new-scenario">+ Scenario toevoegen</button>
    <form id="table-scenario-form" hidden novalidate>
      <label>Scenarionaam <input id="table-scenario-name" type="text" autocomplete="off" required></label>
      <button class="btn small primary" type="submit">Scenario maken</button>
      <button class="btn small" type="button" id="table-scenario-cancel">Annuleren</button>
      <p class="err" role="status" id="table-scenario-error"></p>
    </form>
  </div>`;
}
function bindFirstScenario(){
  const form=$("table-scenario-form");
  if(!form)return;
  const button=$("table-new-scenario"), name=$("table-scenario-name");
  button.onclick=()=>{form.hidden=false;button.hidden=true;name.focus();};
  $("table-scenario-cancel").onclick=()=>{form.hidden=true;button.hidden=false;button.focus();};
  form.onsubmit=event=>{
    event.preventDefault();
    const code=name.value.trim(), error=$("table-scenario-error");
    const message=scenarioNameError(code);
    if(message){error.textContent=message;name.focus();return;}
    addRunScenario(code);
    const group=S.run.groups.find(g=>g.id===S.group);
    if(group){
      group.rules[code]={active:true,r:{}};
      openGroup(group.id,true,code,true);
    }else if(S.selected){
      openPoint(S.selected);
      focusListCell(S.selected,code);
    }else render();
  };
}
function renameScenario(scenario,name){
  const old=scenario.code;
  const move=values=>{
    if(values&&Object.hasOwn(values,old)){
      values[name]=values[old];
      delete values[old];
    }
  };
  const points=[...S.run.points,...(removedPoints.get(S.run)||[]).map(item=>item.point)];
  for(const point of points)move(point.vals);
  for(const group of S.run.groups){
    move(group.rules);
    move(group.skip);
  }
  if(S.run.analyses.scenario===old)S.run.analyses.scenario=name;
  for(const set of S.run.analyses.sets||[]){
    if(Array.isArray(set.scenario)){
      set.scenario=set.scenario.map(code=>code===old?name:code);
    }else if(set.scenario===old)set.scenario=name;
  }
  if(S.scen===old)S.scen=name;
  if(S.mapScen===old)S.mapScen=name;
  if(S.dischargeMapScen===old)S.dischargeMapScen=name;
  if(S.balanceScen===old)S.balanceScen=name;
  scenario.code=name;
}
function addRunScenario(code){
  S.run.scenarios.push(scenarioRow(code,{available:true}));
  if(S.run.source||S.run.points.length||S.run.groups.length)S.run.wvSaved=false;
}

function selectAttributeRow(id) {
  S.listSelection={id};
  S.listReturn=true;
  const point=S.run.points.find(item=>item.id===id);
  if(point&&!matchesPoint(point,(S.listQuery||"").trim().toLowerCase()))S.listQuery="";
  if(S.listType&&point&&S.listType!==point.klass)S.listType="";
  if(S.listReview&&point&&!pointNeedsReview(point))S.listReview=false;
}
function renamePoint(point, value) {
  const old=point.code, code=value.trim();
  if(!code){toast("Geef het punt een code.");return false;}
  const existing=pointWithCode(code);
  if(existing&&existing!==point){toast(existing.code+" staat al in Waterverdeling.");return false;}
  if(code===old)return false;
  const knownWork=WORK_BY_CODE.get(old)?.[0];
  if(!point.workType&&knownWork&&knownWork!=="K")point.workType=WTYPE[knownWork];
  point.code=code;
  for(const g of S.run.groups){
    if(!g.ins.includes(old)&&!g.outs.includes(old))continue;
    g.ins=g.ins.map(c=>c===old?code:c);
    g.outs=g.outs.map(c=>c===old?code:c);
    for(const section of Object.values(g.rules)){
      if(section.members) section.members=section.members.map(c=>c===old?code:c);
      for(const field of ["r","in"]){
        if(!section[field]||!Object.hasOwn(section[field],old))continue;
        section[field][code]=section[field][old];
        delete section[field][old];
      }
    }
    for(const skipped of Object.values(g.skip||{})){
      if(skipped.includes(old))skipped[skipped.indexOf(old)]=code;
    }
    if(Object.hasOwn(g.pos||{},old)){
      g.pos[code]=g.pos[old];
      delete g.pos[old];
    }
    if(Object.hasOwn(g.bindings||{},old)){
      const binding=g.bindings[old];
      g.bindings[code]={...binding,code,label:binding.label===old?code:binding.label};
      delete g.bindings[old];
    }
  }
  S.run.wvSaved=false;
  return true;
}
function issueMarker(issues){
  return issues.length?` <span class="chip bad" title="${esc(issues.join(". "))}">!</span>`:"";
}
function linkOf(p,s){return S.run.groups.find(g=>inLink(g,p.code,s));}
function memberOf(p){return S.run.groups.find(g=>g.ins.includes(p.code)||g.outs.includes(p.code));}
function linkCell(p,s){const g=linkOf(p,s);if(!g)return '<span style="color:#9aa">—</span>';
  const t=g.ins.includes(p.code)?"verdeeld":ruleLabel(groupRule(g,s,p.code));return `<a href="#" data-grpsel="${g.id}" data-scenario="${esc(s)}" class="lk" title="${g.ins.includes(p.code)?"Het water van dit punt wordt verdeeld over "+esc(g.outs.join(", ")):"Krijgt water van "+esc(g.ins.join(", "))} (verdeelregel ${esc(g.name)})">◆ ${esc(t)}</a>`;}
const detachedConnections=new WeakMap();
V.groups=editor=>{
  const g=S.run.groups.find(item=>item.id===S.group);
  if(!g)return go("points");
  const detached=detachedConnections.get(g),scenarios=ruleScenarios(S.run);
  const name=`<h2>${esc(g.name)}</h2><button class="vpen" type="button" id="vp-rename" title="Naam wijzigen" aria-label="Naam wijzigen">${IC.pen}</button>`;
  editor.innerHTML=`<div id="attribute-group">
    <div class="vrtop"><button class="vback" type="button" id="all-rules">‹ Alle verdeelregels</button><span class="sp"></span><button class="lkbtn" id="vp-delete-group" type="button" data-act="delgroup">Verdeelregel verwijderen</button></div>
    <div class="vrname">${name}</div>
    <p class="vrintro">Verdeelt het water van de aanvoer over de bestemmingen. Vink een scenario uit waar hij niet geldt.</p>
    ${detached?`<div class="vp-undo"><span role="status">${esc(detached.name)} is losgekoppeld.</span>
        <button type="button" class="vp-link" id="vp-undo">Ongedaan maken</button></div>`:""}
    ${g.spot===false||!scenarios.length?groupSetup(g):distributionOverview(g)}
    </div>`;
  $("all-rules").onclick=()=>{W().tab="vr";go("points");};
  $("vp-rename").onclick=()=>renameGroup(g);
  if(detached)$("vp-undo").onclick=()=>restoreConnection(g,detached);
  if(g.spot!==false&&scenarios.length)bindDistributionOverview(g);
  else bindFirstScenario();
};
function groupPickButton(step,label,done="Klaar met kiezen"){
  if(S.linkStep===step&&!S.exitPick){
    return `<button type="button" class="btn small primary" data-act="linkstop">${done}</button>`;
  }
  const disabled=step!=="spot"&&S.run.groups.find(g=>g.id===S.group)?.spot===false;
  return `<button type="button" class="btn small" data-linkstep="${step}" ${disabled?"disabled":""}>${label}</button>`;
}
function groupSetup(g){
  const place=g.spot===false?"Nog geen plek":esc(g.spotLabel||"◆ Gekozen plek op de kaart");
  const feeds=g.ins.map(c=>esc(connectionName(g,c))).join(" + ")||
    (g.outs.length?"<span class='vp-bad'>Nog niets gekozen; zonder aanvoer valt er niets te verdelen.</span>":"Nog geen aanvoer");
  const destinations=g.outs.map(c=>externalDestination(g,c)
    ?`<button class="vp-link vp-tag" data-destination="${esc(c)}" title="Wijzig soort, naam of plek">${esc(connectionName(g,c))} ▾</button>`
    :esc(connectionName(g,c))).join(" · ")||"Nog geen bestemming";
  return `<ol class="group-steps">
    <li><b>Waar wordt het water verdeeld?</b><p>${place}</p>${g.spot===false?groupPickButton("spot","Kies op de kaart"):""}</li>
    <li><b>Wat watert hierop af?</b><p>${feeds}</p>${groupPickButton("in","Kies op de kaart")}</li>
    <li><b>Waar gaat het water heen?</b><p>${destinations}</p>${groupPickButton("out","Kies op de kaart")}</li>
  </ol>${ruleScenarios(S.run).length?"":firstScenarioControls()}`;
}
function renameGroup(g){
  const heading=$("vp-rename").parentElement;
  const title=heading.querySelector("h2");
  const button=$("vp-rename");
  const form=document.createElement("form");
  form.noValidate=true;
  form.innerHTML=`<input type="text" id="vp-name" aria-label="Naam verdeelregel" value="${esc(g.name)}"
    required aria-describedby="vp-name-error"><small id="vp-name-error" role="alert" hidden></small>`;
  title.hidden=true;
  button.hidden=true;
  heading.insertBefore(form,heading.querySelector(".hlp"));
  const input=$("vp-name"), error=$("vp-name-error");
  form.onsubmit=event=>{
    event.preventDefault();
    const name=input.value.trim();
    const duplicate=S.run.groups.some(other=>other!==g&&other.name.toLowerCase()===name.toLowerCase());
    if(!name||duplicate){
      error.textContent=name?"Deze naam wordt al gebruikt.":"Vul een naam in.";
      error.hidden=false;
      input.setAttribute("aria-invalid","true");
      return;
    }
    if(name!==g.name){
      g.name=name;
      S.run.wvSaved=false;
      render();
    }else{
      cancel();
    }
    $("vp-rename").focus();
  };
  form.onkeydown=event=>{
    if(event.key==="Escape"){
      event.preventDefault();
      event.stopPropagation();
      cancel();
      button.focus();
    }
  };
  function cancel(){
    form.remove();
    title.hidden=false;
    button.hidden=false;
  }
  input.focus();
  input.select();
}
function connectionName(g,code){
  const external=externalDestination(g,code);
  if(external){
    return external.name;
  }
  const point=pointWithCode(code);
  const label=g.bindings?.[code]?.label;
  const name=(label&&label!==code?label:"")||(point?.anker&&point.naam)||code;
  const source=g.ins.includes(code);
  const raw=name.split(" · ")[0].trim();
  if(point?.anker&&(/^(?:Waterloop )?\d+$/i.test(raw)||/^(hydroobject:|ANK-)/i.test(raw))){
    return `${source?"Inlaat":"Uitlaat"} ${(source?g.ins:g.outs).indexOf(code)+1}`;
  }
  return name;
}
function connectionEndpoint(g,code){
  const selected=S.destination===code, name=connectionName(g,code), source=g.ins.includes(code);
  const point=pointWithCode(code);
  const external=externalDestination(g,code);
  const accessibleName=external?.label||name;
  const tag=external?`<button class="vp-link vp-tag" data-destination="${esc(code)}"
    aria-label="Wijzig soort, naam of plek van ${esc(accessibleName)}">▾</button>`:"";
  return point&&!external
    ?`<input type="text" class="vp-connection vp-connection-name code" aria-label="Naam aansluiting ${esc(code)}" title="${esc(name)}" value="${esc(name)}">
      ${point.uit?'<button type="button" class="vp-include btn small">Punt aanzetten</button>':""}`
    :`<button type="button" class="vp-link vp-connection" aria-pressed="${selected}" title="${esc(name)}">${esc(name)}</button>${tag}`;
}
function groupCell(g,code,scenario,side){
  const priorityCell=`<td class="vp-priority-col" data-priority-scenario="${esc(scenario)}"
    ${showPriorityColumn(g,scenario)?"":"hidden"}>`;
  const emptyPriority=priorityCell+"</td>";
  if(!g.rules[scenario]?.active)return '<td class="vp-inactive"></td>'+emptyPriority;
  if(skipped(g,scenario,code))return '<td class="vp-number vp-muted">Eigen regel</td>'+emptyPriority;
  const rule=groupRule(g,scenario,code,side);

  const label=esc(connectionName(g,code)+", "+scenario);
  const number=GROUP_RULES.some(([kind])=>kind===rule.regel);
  const priority=competingDebits(g,scenario,code,rule,side);
  const error=distributionRuleError(rule);
  const choices={"%":"%","m3/s":"m³/s gevraagd",max:"m³/s max",restant:"restant","":side==="in"?"alle aanvoer":"Kies een regel"};
  return `<td class="vp-number" data-vp-cell data-scenario="${esc(scenario)}" data-connection-code="${esc(code)}" data-rule-side="${side}">
    <div class="vp-rule-fields">
      <input class="vp-value ci n" type="text" inputmode="decimal" aria-label="Waarde ${label}" value="${rule.v==null?"":esc(nl(rule.v))}" ${number?"":"hidden"}>
      <select class="vp-rule-kind ci" aria-label="Regel ${label}">
        ${groupRuleChoices(g,scenario,side,rule).map(([kind,text])=>
          `<option value="${kind}" ${kind===rule.regel?"selected":""}>${choices[kind]||text}</option>`).join("")}</select>
    </div>
    <div class="vp-edit-feedback" role="alert" ${error?"":"hidden"}>${esc(error)}</div></td>
    ${priorityCell}<input class="vp-priority" type="number" min="0" step="1" value="${esc(rule.prio??"")}"
      aria-label="Volgorde ${label}" ${priority?"":"hidden"}></td>`;
}
function focusConnectionRule(code,scenario,side){
  const cell=[...$("body").querySelectorAll("[data-vp-cell]")].find(cell=>
    cell.dataset.connectionCode===code&&cell.dataset.scenario===scenario&&cell.dataset.ruleSide===side);
  (cell?.querySelector(".vp-value:not([hidden])")||cell?.querySelector("select"))?.focus({preventScroll:true});
}
function distributionRuleText(rule){
  if(!rule.regel&&rule.default)return "Alle aanvoer";
  if(rule.regel==="restant")return rule.default?"Alle afvoer": "Restant";
  if(closedRule(rule))return rule.regel==="%"?"0 %":"0 m³/s";
  if(rule.v==null||rule.v==="")return "Regel kiezen…";
  return `${rule.regel==="max"?"max. ":""}${nl(rule.v)} ${rule.regel==="%"?"%":"m³/s"}`;
}
function mapDistributionRuleText(rule){
  return closedRule(rule)?distributionRuleText(rule)+" · dicht":distributionRuleText(rule);
}
function distributionRuleError(rule){
  if(rule.default||["restant","dicht"].includes(rule.regel))return "";
  if(!rule.regel)return "Kies een regel.";
  if(rule.v==null||rule.v==="")return "Vul een waarde in.";
  if(!Number.isFinite(+rule.v)||+rule.v<0)return "Gebruik 0 of meer.";
  if(rule.regel==="%"&&+rule.v>100)return "Een percentage is hoogstens 100.";
  return "";
}
function competingDebits(g,scenario,destination,rule,side="r"){
  return side==="r"&&["m3/s","max"].includes(rule.regel)&&+rule.v>0&&groupDestinations(g,scenario).some(c=>{
    const other=groupRule(g,scenario,c);
    return c!==destination&&other.regel===rule.regel&&+other.v>0;
  });
}
const exampleInletFlows=new WeakMap();
function exampleAvailable(g,code){
  const count=g.ins.length;
  const share=Math.floor(10000/count);
  const initial=g.ins.at(-1)===code?10000-share*(count-1):share;
  return exampleInletFlows.get(g)?.get(code)??initial/1000;
}
function distributionExample(g,scenario){
  if(!g.rules[scenario].active)return null;
  const admitted=new Map();
  let supply=0;
  let beforeInlets=0;
  for(const code of g.ins){
    const available=exampleAvailable(g,code);
    beforeInlets+=available;
    const rule=groupRule(g,scenario,code,"in");
    let amount=available;
    if(skipped(g,scenario,code)||closedRule(rule)){
      amount=0;
    }else if(rule.regel==="%"){
      amount=available*(+rule.v||0)/100;
    }else if(["m3/s","max"].includes(rule.regel)){
      amount=Math.min(available,+rule.v||0);
    }
    admitted.set(code,amount);
    supply+=amount;
  }
  let left=supply;
  const out=new Map(), fixed=new Map(), maxima=new Map();
  for(const c of groupDestinations(g,scenario)){
    const rule=groupRule(g,scenario,c);
    if(rule.regel==="%"){
      const value=supply*(+rule.v||0)/100;
      out.set(c,value);left-=value;
    }
    const category=rule.regel==="m3/s"?fixed:rule.regel==="max"?maxima:null;
    if(category){
      const priority=+rule.prio||0;
      if(!category.has(priority))category.set(priority,[]);
      category.get(priority).push([c,+rule.v||0]);
    }
  }
  // Binnen vaste debieten en binnen maxima delen gelijke prioriteiten een tekort naar verhouding.
  for(const category of [fixed,maxima])for(const priority of [...category.keys()].sort((a,b)=>a-b)){
    const requests=category.get(priority), total=requests.reduce((sum,[,value])=>sum+value,0);
    const delivered=Math.max(0,Math.min(total,left));
    for(const [code,value] of requests)out.set(code,total?value*delivered/total:0);
    left-=delivered;
  }
  const remainder=groupDestinations(g,scenario).find(c=>groupRule(g,scenario,c).regel==="restant");
  if(remainder){out.set(remainder,Math.max(0,left));left=0;}
  return {out,admitted,supply,beforeInlets,left:Math.max(0,left)};
}


function groupBalanceScenario(g){
  const scenarios=ruleScenarios(S.run);
  if(S.group===g.id&&scenarios.some(s=>s.code===S.balanceScen))return S.balanceScen;
  return scenarios.find(s=>g.rules[s.code]?.active)?.code||scenarios[0]?.code;
}
function exampleValue(value){
  return `${nl(Number(value.toFixed(3)))} m³/s`;
}
function groupScenarioToggle(g,scenario){
  return `<label class="vp-toggle"><input type="checkbox" data-ca="${esc(scenario)}" ${g.rules[scenario].active?"checked":""}
    aria-label="${esc(scenario)}: verdeelregel gebruiken"><span title="${esc(scenario)}">${esc(scenarioLabel(scenario))}</span></label>`;
}
function showPriorityColumn(g,scenario){
  return g.rules[scenario]?.active&&groupDestinations(g,scenario).some(code=>
    competingDebits(g,scenario,code,groupRule(g,scenario,code)));
}
function distributionOverview(g){
  const scenarios=ruleScenarios(S.run);
  const headings=scenarios.map(({code})=>`<th class="pl">${groupScenarioToggle(g,code)}</th>
    <th class="vp-priority-col" data-priority-scenario="${esc(code)}" ${showPriorityColumn(g,code)?"":"hidden"}>Volgorde</th>`).join("");
  const row=(code,side)=>{
    const label=esc(connectionName(g,code)),source=side==="in";
    return `<tr data-connection="${esc(code)}" data-group-side="${source?"in":"out"}" class="${S.destination===code?"vp-selected":""}">
      <td>${connectionEndpoint(g,code)}</td>
      <td class="rol">${source?"aanvoer":"bestemming"}</td>
      ${scenarios.map(s=>groupCell(g,code,s.code,side)).join("")}
      <td><button class="xb" type="button" data-gdel="${esc(code)}" title="${label} uit deze regel halen" aria-label="${label} uit de ${source?"inlaten":"uitlaten"} verwijderen">×</button></td></tr>`;
  };
  const button=(side,title,tip)=>`<button type="button" class="btn quiet" data-linkstep="${side}" aria-pressed="${S.linkStep===side}" title="${tip}">${IC.target} ${title}</button>`;
  const inputs=g.ins.map(c=>row(c,"in")).join("")||`<tr><td class="mut" colspan="${3+scenarios.length}">Nog geen aanvoer. Kies <b>Aanvoer kiezen</b> en klik op de kaart.</td></tr>`;
  const outputs=g.outs.map(c=>row(c,"r")).join("")||(g.ins.length?`<tr><td class="mut" colspan="${3+scenarios.length}">Nog geen bestemming. Kies <b>Bestemming kiezen</b> en klik op de kaart.</td></tr>`:"");
  return `<div class="vp-overview">
    <div class="bar">${button("in","Aanvoer kiezen","Kies op de kaart het punt waar het water binnenkomt")}
      ${button("out","Bestemming kiezen","Kies op de kaart een punt waar het water naartoe gaat")}<span class="hint">op de kaart</span></div>
    <div class="tw vp-table-scroll"><table class="at vrt" aria-label="Verdeelregels">
    <thead><tr><th class="pl">Punt</th><th class="pl">Rol</th>${headings}<th class="pl" aria-label="Loskoppelen"></th></tr></thead>
    <tbody>${inputs}${outputs}</tbody></table></div>
    <div id="vp-validation" aria-live="polite">${distributionValidation(g)}</div>
    ${distributionExampleDetails(g,scenarios)}</div>`;
}
function distributionValidation(g){
  if(!g.ins.length||!g.outs.length){
    const todo=g.ins.length?"kies minstens één bestemming":"kies de aanvoer en daarna de bestemmingen";
    return `<div class="vrst todo">Nog niet af: ${todo}.</div>`;
  }
  const issues=new Map(), connections=[...g.ins,...g.outs];
  const active=ruleScenarios(S.run).filter(s=>g.rules[s.code]?.active);
  let invalidCells=false;
  for(const {code} of active){
    for(const error of groupErrors(g,code)){
      if(connections.some(point=>error.startsWith(point+": ")))invalidCells=true;
      else{
        if(!issues.has(error))issues.set(error,[]);
        issues.get(error).push(scenarioLabel(code));
      }
    }
  }
  if(issues.size){
    const messages=[...issues].map(([message,names])=>{
      const prefix=names.length===active.length&&names.length>1?"":andList(names)+": ";
      const text=prefix+message;
      return esc(text[0].toUpperCase()+text.slice(1)+(text.endsWith(".")?"":"."));
    });
    return `<div class="vrst bad">${messages.join("<br>")}</div>`;
  }
  if(invalidCells)return '<div class="vrst bad">Controleer de gemarkeerde waarden.</div>';
  const labels=active.map(s=>scenarioLabel(s.code));
  return `<div class="vrst ok">${labels.length?"Klopt in "+esc(andList(labels))+".":"Geldt in geen enkel scenario."}</div>`;
}
function exampleScenario(g){
  return ruleScenarios(S.run).some(({code})=>code===S.vpExampleScenario)
    ?S.vpExampleScenario:groupBalanceScenario(g);
}
function distributionExampleDiagram(g,scenario){
  if(!scenario||!g.ins.length||!g.outs.length)return "Kies eerst de aanvoer en de bestemmingen.";
  if(groupErrors(g,scenario).length)return "Los eerst de fout hierboven op.";
  const result=distributionExample(g,scenario);
  if(!result)return "De verdeelregel staat uit in dit scenario.";
  const why=rule=>{
    if(rule.regel==="%")return nl(rule.v)+" % van "+nl(Number(result.supply.toFixed(3)));
    if(rule.regel==="restant")return "wat overblijft";
    if(rule.regel==="max")return "hooguit "+nl(rule.v);
    return "vast";
  };
  return `<ul>${[...result.out].map(([code,amount])=>`<li><b>${esc(connectionName(g,code))}</b> krijgt ${exampleValue(amount)} <span class="mut">(${esc(why(groupRule(g,scenario,code)))})</span></li>`).join("")}
    ${result.left?`<li class="warn">${exampleValue(result.left)} krijgt geen bestemming. Geef één bestemming de regel restant.</li>`:""}
    ${result.beforeInlets>result.supply?`<li>${exampleValue(result.beforeInlets-result.supply)} gaat niet naar de verdeelregel en kan regionaal doorstromen.</li>`:""}</ul>`;
}
function distributionExampleDetails(g,scenarios){
  const scenario=exampleScenario(g);
  return `<details id="vp-example" ${S.vpExampleOpen?"open":""}>
    <summary class="vbt">${IC.down(14)} Rekenvoorbeeld</summary>
    <div class="vb"><div class="bar" ${!scenarios.length||!g.ins.length||!g.outs.length?"hidden":""}>In
    <select id="vp-example-scenario" aria-label="Scenario">${scenarios.map(({code})=>`<option value="${esc(code)}" ${code===scenario?"selected":""}>${esc(scenarioLabel(code))}</option>`).join("")}</select>
    komt via ${g.ins.map(code=>`<label class="vp-supply" data-example-code="${esc(code)}"><span>${esc(connectionName(g,code))}</span>
    <input type="number" min="0" step="any" data-example-inlet="${esc(code)}" value="${exampleAvailable(g,code)}"> m³/s</label>`).join(" en ")} binnen
    </div><div id="vp-example-diagram">${distributionExampleDiagram(g,scenario)}</div></div>
  </details>`;
}
function refreshDistributionExample(g){
  const diagram=$("vp-example-diagram");
  if(diagram){
    diagram.innerHTML=distributionExampleDiagram(g,exampleScenario(g));
  }
}
function selectDestination(code,fromTable=false){
  const group=S.run.groups.find(g=>g.id===S.group);
  S.destination=code;S.linkStep=null;S.pickWl=null;S.exitPick=null;M.pop=null;
  const body=$("body");
  if(fromTable){
    const point=pointWithCode(code), xy=group.pos?.[code]||(point&&[point.x,point.y]);
    if(xy){
      $("lyPts").checked=true;
      M.c=sch2ll(...xy);
    }
    for(const row of body.querySelectorAll("[data-connection]")){
      const selected=row.dataset.connection===code;
      row.classList.toggle("vp-selected",selected);
      row.querySelector("button.vp-connection")?.setAttribute("aria-pressed",String(selected));
    }
    drawMap();
    return;
  }
  render();
  const row=[...body.querySelectorAll("[data-connection]")].find(row=>row.dataset.connection===code);
  const control=row?.querySelector(".vp-connection");
  control?.focus({preventScroll:true});
  control?.scrollIntoView?.({block:"nearest",inline:"nearest"});
}
function bindDistributionOverview(g){
  const body=$("body"), example=$("vp-example");
  if(example){
    example.ontoggle=()=>{
      if(example.isConnected){
        S.vpExampleOpen=example.open;
      }
    };
    $("vp-example-scenario")?.addEventListener("change",event=>{
      S.vpExampleScenario=event.target.value;
      refreshDistributionExample(g);
    });
    for(const input of example.querySelectorAll("[data-example-inlet]")){
      input.oninput=()=>{
        let available=exampleInletFlows.get(g);
        if(!available){
          available=new Map();
          exampleInletFlows.set(g,available);
        }
        available.set(input.dataset.exampleInlet,Math.max(0,input.valueAsNumber||0));
        refreshDistributionExample(g);
      };
    }
  }
  for(const row of body.querySelectorAll("[data-connection]")){
    const code=row.dataset.connection;
    const nameInput=row.querySelector(".vp-connection-name");
    if(!nameInput){
      row.querySelector(".vp-connection").onclick=()=>selectDestination(code,true);
      continue;
    }
    nameInput.onfocus=()=>{
      if(S.destination!==code){
        selectDestination(code,true);
      }
    };
    nameInput.onkeydown=event=>{
      if(event.key==="Enter"){
        nameInput.blur();
      }
    };
    row.querySelector(".vp-include")?.addEventListener("click",()=>{
      delete pointWithCode(code).uit;
      markWaterverdelingDirty();
      render();
    });
    nameInput.onchange=()=>{
      const name=nameInput.value.trim();
      const previousName=connectionName(g,code);
      if(!name||[...g.ins,...g.outs].some(c=>c!==code&&connectionName(g,c).toLowerCase()===name.toLowerCase())){
        nameInput.value=previousName;
        toast("Kies een unieke naam voor deze aansluiting.");
        return;
      }
      nameInput.value=name;
      if(name===previousName){
        return;
      }
      g.bindings??={};
      g.bindings[code]={...g.bindings[code],code,label:name};
      const direction=g.ins.includes(code)?"inlaten":"uitlaten";
      row.querySelector("[data-gdel]").setAttribute("aria-label",`${name} uit de ${direction} verwijderen`);
      for(const cell of row.querySelectorAll("[data-vp-cell]")){
        const label=`${name}, ${cell.dataset.scenario}`;
        cell.querySelector(".vp-value").setAttribute("aria-label","Waarde "+label);
        cell.querySelector(".vp-rule-kind").setAttribute("aria-label","Regel "+label);
        cell.nextElementSibling.querySelector(".vp-priority").setAttribute("aria-label","Volgorde "+label);
      }
      const inletLabel=[...body.querySelectorAll("[data-example-code]")]
        .find(label=>label.dataset.exampleCode===code);
      if(inletLabel){
        inletLabel.querySelector("span").textContent=name;
      }
      refreshDistributionExample(g);
      updatePointSaveState();
      drawMap();
    };
  }
  const ruleCells=[...body.querySelectorAll("[data-vp-cell]")];
  ruleCells.forEach(cell=>bindDistributionCell(g,cell,ruleCells));
  body.querySelectorAll("[data-ca]").forEach(input=>input.onchange=()=>{
    const scenario=input.dataset.ca, rules=g.rules[scenario];
    const active=input.checked;
    const apply=()=>{
      rules.active=active;
      if(active&&g.outs.length>1){
        const missing=g.outs.filter(c=>!Object.hasOwn(rules.r,c));
        const hasRest=Object.values(rules.r).some(rule=>rule.regel==="restant");
        missing.forEach((c,i)=>rules.r[c]=!hasRest&&i===0?{regel:"restant"}:{regel:"%",v:null});
      }
      S.run.wvSaved=false;render();
      [...body.querySelectorAll("[data-ca]")].find(input=>input.dataset.ca===scenario)?.focus();
    };
    const conflicts=active?S.run.points.filter(p=>(g.ins.includes(p.code)||g.outs.includes(p.code))&&!skipped(g,scenario,p.code)&&pointActive(p,scenario)).map(point=>({point,scenario})):[];
    if(conflicts.length){input.checked=rules.active;confirmGroupRules(g,conflicts,apply);}
    else apply();
  });
}
function bindDistributionCell(group,cell,ruleCells){
  const {scenario,connectionCode:code,ruleSide:side}=cell.dataset;
  const kind=cell.querySelector("select"), amount=cell.querySelector(".vp-value");
  const priority=cell.nextElementSibling.querySelector(".vp-priority"), feedback=cell.querySelector("[role=alert]");
  function updateRule(event){
    const previous=groupRule(group,scenario,code,side);
    const numeric=GROUP_RULES.some(([key])=>key===kind.value);
    const text=amount.value.trim();
    const value=numeric&&text?readPointNumber(text):null;
    const rule={regel:kind.value,v:value,default:side==="in"&&!kind.value};
    const showPriority=competingDebits(group,scenario,code,rule,side);
    const keepPriority=rule.regel===previous.regel&&value>0;
    rule.prio=showPriority&&(priority.value!==""||priority.validity.badInput)?(priority.validity.badInput?NaN:Number(priority.value)):keepPriority?previous.prio??null:null;
    const error=distributionRuleError(rule);
    feedback.textContent=error||(rule.prio!==null&&(!Number.isInteger(rule.prio)||rule.prio<0)
      ?"Gebruik een gehele volgorde van 0 of meer.":"");
    feedback.hidden=!feedback.textContent;
    amount.setAttribute("aria-invalid",String(Boolean(error)));
    priority.setAttribute("aria-invalid",String(!error&&!feedback.hidden));
    amount.hidden=!numeric;
    if(!numeric)amount.value="";
    if(kind.value!==previous.regel&&!showPriority)priority.value="";
    const rules=group.rules[scenario][side]??={};
    if(rule.default)delete rules[code];
    else rules[code]={regel:rule.regel,v:rule.v,prio:rule.prio};
    if(side==="r"&&groupRule(group,scenario,code,side).default){
      markWaterverdelingDirty();
      render();
      return;
    }
    for(const item of ruleCells.filter(item=>item.dataset.scenario===scenario)){
      const {connectionCode,ruleSide}=item.dataset;
      item.nextElementSibling.querySelector(".vp-priority").hidden=
        !competingDebits(group,scenario,connectionCode,groupRule(group,scenario,connectionCode,ruleSide),ruleSide);
    }
    const showColumn=showPriorityColumn(group,scenario);
    for(const column of cell.closest("table").querySelectorAll("[data-priority-scenario]")){
      if(column.dataset.priorityScenario===scenario){
        column.hidden=!showColumn;
      }
    }
    const priorityColumns=cell.closest("table").querySelectorAll("th.vp-priority-col:not([hidden])");
    cell.closest(".vp-overview").style.setProperty("--vp-priorities",priorityColumns.length);
    $("vp-validation").innerHTML=distributionValidation(group);
    refreshDistributionExample(group);
    updatePointSaveState();
    drawMap();
    if(event.target===kind&&numeric&&!text)amount.focus();
  }
  kind.onchange=amount.onchange=priority.onchange=updateRule;
  for(const input of [amount,priority]){
    input.onkeydown=event=>{if(event.key==="Enter")input.blur();};
  }
}
function linkSpot(x,y,label){const r=S.run,g=r.groups.find(q=>q.id===S.group);if(!g)return;
  const first=g.spot===false;g.x=x;g.y=y;g.spot=true;g.hasAnchor=true;g.spotLabel=label||"";
  if(first&&/^Verdeelregel \d+$/.test(g.name))g.name=label?"Verdeling bij "+label:g.name;
  S.linkStep=null;S.destination=null;$("lyPts").checked=true;r.wvSaved=false;render();}
function addWaterwayConnection(line,end){
  const r=S.run, [x,y]=line[end];
  const existing=r.points.find(p=>p.anker&&p.x===x&&p.y===y&&p.aansl===end&&(p.van||p.naar)===line.source);
  if(existing){
    linkPick(existing.code);
    return;
  }
  const base="ANK-"+line.segment+"-"+end.toUpperCase();
  let code=base,suffix=2;
  while(pointWithCode(code))code=base+"-"+suffix++;
  const incoming=end==="einde";
  const point=pt("A"+code,code,"doorlaat","verdelen","%",end,incoming?line.source:"",incoming?"":line.source,x,y,{});
  point.anker=true;
  point.naam=line.label;
  r.points.push(point);
  linkPick(code);
}
function externalDestination(g,code){
  const binding=g.bindings?.[code], label=binding?.label||code;
  const kind=binding?.bestemming||(!binding?.code&&code==="RWS"?"rws":!binding?.code&&/^extern: /i.test(label)?"overig":"");
  if(kind==="rws")return {kind,name:"RWS",label:"Rijkswater (RWS)"};
  if(kind==="overig"){
    const name=label.replace(/^extern: /i,"");
    return {kind,name,label:name};
  }
  return null;
}
function saveDestination(g,old,kind,name,position){
  const label=kind==="rws"?"RWS":"extern: "+name;
  const binding=g.bindings?.[old];
  const code=binding?.code||label;
  const duplicate=[...g.ins,...g.outs,...S.run.points.map(p=>p.code)].some(c=>
    c!==old&&(c.toLowerCase()===code.toLowerCase()||
      (g.bindings?.[c]?.label||c).toLowerCase()===label.toLowerCase()));
  if(duplicate){drawMap();toast("Deze bestemming staat al in de verdeelregel of gebruikt een bestaande puntcode.");return;}
  g.pos=g.pos||{};
  g.bindings=g.bindings||{};
  if(old===null){
    S.linkStep="out";
    linkPick(code);
    g.pos[code]=position;
  }else if(old!==code){
    g.outs[g.outs.indexOf(old)]=code;
    if(g.pos[old])g.pos[code]=g.pos[old];
    Object.values(g.rules).forEach(({r,members})=>{
      if(Object.hasOwn(r,old)){r[code]=r[old];delete r[old];}
      if(members?.includes(old))members[members.indexOf(old)]=code;
    });
    for(const skipped of Object.values(g.skip||{})){
      if(skipped.includes(old))skipped[skipped.indexOf(old)]=code;
    }
    delete g.pos[old];
    delete g.bindings[old];
  }
  g.bindings[code]={label,code:binding?.code||"",bestemming:kind};
  S.destination=code;
  S.run.wvSaved=false;
  render();
}
function removeConnection(g,code,repaint=true){
  const side=g.ins.includes(code)?"ins":"outs";
  const index=g[side].indexOf(code);
  if(index<0){
    return;
  }
  const detached={
    code,side,index,name:connectionName(g,code),pointId:pointWithCode(code)?.id,
    position:g.pos?.[code],binding:g.bindings?.[code],scenarios:new Map(),
  };
  g[side].splice(index,1);
  if(S.group===g.id&&S.destination===code){
    S.destination=null;
  }
  delete g.pos?.[code];
  delete g.bindings?.[code];
  for(const [scenario,section] of Object.entries(g.rules)){
    const skip=g.skip?.[scenario];
    const state={
      incoming:section.in?.[code], outgoing:section.r?.[code],
      memberIndex:section.members?.indexOf(code)??-1, skipIndex:skip?.indexOf(code)??-1,
    };
    if(section.in){
      delete section.in[code];
    }
    delete section.r?.[code];
    if(state.memberIndex>=0){
      section.members.splice(state.memberIndex,1);
    }
    if(state.skipIndex>=0){
      skip.splice(state.skipIndex,1);
    }
    detached.scenarios.set(scenario,state);
  }
  S.run.wvSaved=false;
  if(repaint){
    detachedConnections.set(g,detached);
    render();
    $("vp-undo")?.focus();
  }
}
function restoreConnection(g,detached){
  const {code,side,index,position,binding,scenarios}=detached;
  detachedConnections.delete(g);
  if(g.ins.includes(code)||g.outs.includes(code)){
    render();
    toast("Deze aansluiting zit al in de verdeelregel.");
    return;
  }
  if(detached.pointId&&pointWithCode(code)?.id!==detached.pointId){
    render();
    toast("De puntcode is gewijzigd of het punt is verwijderd.");
    return;
  }
  g[side].splice(index,0,code);
  if(position){
    (g.pos??={})[code]=position;
  }
  if(binding){
    (g.bindings??={})[code]=binding;
  }
  for(const [scenario,state] of scenarios){
    const rules=g.rules[scenario];
    if(!rules){
      continue;
    }
    if(state.incoming!==undefined){
      (rules.in??={})[code]=state.incoming;
    }
    if(state.outgoing!==undefined){
      rules.r[code]=state.outgoing;
    }
    if(state.memberIndex>=0){
      (rules.members??=[]).splice(state.memberIndex,0,code);
    }
    if(state.skipIndex>=0){
      ((g.skip??={})[scenario]??=[]).splice(state.skipIndex,0,code);
    }

  }
  S.run.wvSaved=false;
  selectDestination(code);
}
function destinationDialog(g,code,position){
  const current=code===null?null:externalDestination(g,code);
  const fields=`<h2>Bestemming ${current?"wijzigen":"toevoegen"}</h2>
    ${current?'<label class="destination-field">Soort <select id="destination-kind"><option value="rws">Rijkswater (RWS)</option><option value="overig">Ander water</option></select></label>':""}
    <label class="destination-field" id="destination-name-row">Naam <input id="destination-name" value="${esc(current?.kind==="overig"?current.name:"")}" required></label>`;
  const buttons=[["Annuleren","",null]];
  if(current){
    buttons.push(["Verwijderen","",()=>removeConnection(g,code)],
      ["Plek verplaatsen","",()=>{S.linkStep=null;S.exitPick=code;render();}]);
  }
  buttons.push(["Opslaan","primary",()=>saveDestination(g,code,$("destination-kind")?.value||"overig",$("destination-name").value.trim(),position)]);
  dialog(fields,buttons);
  const kind=$("destination-kind"), name=$("destination-name"), row=$("destination-name-row"), save=$("dlgfoot").lastElementChild;
  const update=()=>{row.hidden=kind?.value==="rws";save.disabled=!row.hidden&&!name.value.trim();};
  if(kind){kind.value=current.kind;kind.onchange=update;}
  name.oninput=update;
  update();
}
function linkPick(code){const r=S.run,g=r.groups.find(x=>x.id===S.group);if(!g)return;
  const p=r.points.find(x=>x.code===code);
  const end=S.linkStep==="in"?"einde":"begin";
  if(p?.uit){
    toast("Zet "+code+" eerst aan bij Waterverdeling.");
    return;
  }
  if(p?.anker&&p.aansl!==end){
    toast("Kies voor deze richting het "+end+" van de waterloop.");
    return;
  }
  const incoming=S.linkStep==="in", same=incoming?g.ins:g.outs, opposite=incoming?g.outs:g.ins;
  if(opposite.includes(code)){toast(code+" is al gekoppeld bij "+(incoming?"Uit":"In")+".");return;}
  const conflicts=ruleScenarios(r).map(s=>s.code).filter(s=>g.rules[s]?.active&&p&&pointActive(p,s)).map(s=>({point:p,scenario:s}));
  const apply=()=>{
    if(!same.includes(code)){
      if(!incoming)for(const scenario of Object.keys(g.rules)){
        const section=g.rules[scenario], existing=groupDestinations(g,scenario);
        if(existing.length===1)section.r[existing[0]]??={regel:"restant"};
        section.r[code]??=existing.some(c=>section.r[c]?.regel==="restant")?{regel:"%",v:null}:{regel:"restant"};
      }
      same.push(code);
    }
    S.destination=code;S.linkStep=null;$("lyPts").checked=true;r.wvSaved=false;render();
    const scenario=groupBalanceScenario(g), side=incoming?"in":"r";
    focusConnectionRule(code,scenario,side);
  };
  if(conflicts.length)confirmGroupRules(g,conflicts,apply);
  else if(!same.includes(code))apply();
  else toast(code+" is al gekoppeld.");
}
function confirmGroupRules(group,conflicts,apply){
  const rows=conflicts.map(({point,scenario})=>{
    const entry=point.vals[scenario];
    const value=entry.v==null?entry.status:nl(entry.v)+" "+(pointRule(point,scenario)==="pct"?"%":"m³/s");
    return `<li>${esc(point.code)} · ${esc(scenario)} · ${esc(value)}</li>`;
  }).join("");
  dialog(`<h2>Eigen regels vervangen door ${esc(group.name)}?</h2>
    <p>De onderstaande regels verdwijnen uit de puntenlijst. Voor deze scenario’s stel je de verdeling voortaan in bij <strong>${esc(group.name)}</strong>.</p><ul>${rows}</ul>`,
    [["Annuleren",""],["Verdeelregel gebruiken","primary",()=>{
      for(const {point,scenario} of conflicts){
        const entry=point.vals[scenario], kind=pointRule(point,scenario);
        if(group.outs.includes(point.code)||S.linkStep==="out"){
          if(kind==="pct"||kind==="max"||kind==="debiet"||entry.status==="dicht"){
            group.rules[scenario].r[point.code]={
              regel:kind==="pct"?"%":kind==="max"?"max":"m3/s",
              v:entry.status==="dicht"?0:entry.v,
            };
          }
        }
        delete point.vals[scenario];
        point.rulesChanged=true;
        if(group.skip?.[scenario])group.skip[scenario]=group.skip[scenario].filter(c=>c!==point.code);
      }
      apply();
    }]]);
}
// Splitsingen en panden die de basisrun kent (in het voorbeeld vast; in de app uit het netwerk).
const NODES=[], PANDEN=[];
function createGroup(def){const r=S.run,id="G"+Date.now(),rules={},n=def.outs.length;
  r.scenarios.forEach(s=>{const rr={};def.outs.forEach((c,i)=>rr[c]=i<n-1?{regel:"%",v:Math.floor(100/n)}:{regel:"restant"});rules[s.code]={active:true,r:rr};});
  r.groups.push({id,from:def.id,kind:def.kind,name:def.name,x:def.x,y:def.y,ins:[...def.ins],outs:[...def.outs],pos:{...def.pos},rules});
  S.group=id;S.newKind=null;r.wvSaved=false;render();toast(`${def.name}: ${def.ins.length} aanvoer, ${def.outs.length} uitgangen gevonden. Pas de verdeling aan.`);}
function groupDiagram(g,gs){
  const H=Math.max(g.ins.length,g.outs.length,1)*34+16, cy=H/2;
  const yy=(n,i)=>H/(n+1)*(i+1);
  const box=(x,y,t,sub,col)=>`<rect x="${x}" y="${y-13}" width="150" height="26" rx="6" fill="#fff" stroke="${col}"/><text x="${x+8}" y="${y+4}" font-size="12" fill="#142e38">${esc(t.length>18?t.slice(0,17)+"…":t)}</text>${sub?`<text x="${x+142}" y="${y+4}" font-size="12" text-anchor="end" font-weight="700" fill="#7a3d00">${esc(sub)}</text>`:""}`;
  const p=[`<svg viewBox="0 0 560 ${H}" style="width:100%;background:#fbf7f2;border-radius:8px" xmlns="http://www.w3.org/2000/svg"><defs><marker id="arr2" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="#b05a00"/></marker></defs>`];
  g.ins.forEach((c,i)=>{const y=yy(g.ins.length,i);p.push(`<line x1="160" y1="${y}" x2="268" y2="${cy}" stroke="#b05a00" stroke-width="2" marker-end="url(#arr2)"/>`+box(10,y,c,"",KCOL.inlaat));});
  g.outs.forEach((c,i)=>{const y=yy(g.outs.length,i);p.push(`<line x1="292" y1="${cy}" x2="398" y2="${y}" stroke="#b05a00" stroke-width="2" stroke-dasharray="${gs.active?"":"5 4"}" marker-end="url(#arr2)"/>`+box(400,y,c,gs.active?ruleLabel(gs.r[c]):"",externalDestination(g,c)?"#2f7fa3":KCOL.doorlaat));});
  p.push(`<rect x="270" y="${cy-10}" width="20" height="20" transform="rotate(45 280 ${cy})" fill="#b05a00"/>`);
  p.push(`<text x="10" y="12" font-size="10.5" fill="#7a8f95">AANVOER</text><text x="400" y="12" font-size="10.5" fill="#7a8f95">BESTEMMING · REGEL</text></svg>`);
  return p.join("");}
function addToGroup(dir,code){const r=S.run,g=r.groups.find(x=>x.id===S.group);if(!g)return;
  const list=dir==="in"?g.ins:g.outs;if(!list.includes(code)){list.push(code);if(dir!=="in")Object.values(g.rules).forEach(gs=>gs.r[code]={regel:"%",v:null});}S.pickFor=null;r.wvSaved=false;render();}
V.scenarios=editor=>{
  const r=S.run;
  const builtIn=new Set(standardScenarios().map(s=>s.code));
  const rows=r.scenarios.map((s,i)=>{
    const label=esc(scenarioLabel(s.code));
    const own=!builtIn.has(s.code);
    const wait=s.available&&needsInlet(r,s.code);
    const desc=s.code==="alles_open"?"stuwen, inlaten en doorlaten open":s.code==="inlaten_dicht"?"alleen de inlaten dicht":"";
    const hint=wait?'<span class="ds need">nog geen inlaat · <button class="lnk need" type="button" data-act="addinlet">inlaat toevoegen in stap 3</button></span>':desc?`<span class="ds">${desc}</span>`:"";
    const check=`<input type="checkbox" data-available="${i}" aria-label="${label} beschikbaar" ${s.available?"checked":""}>`;
    if(!own)return `<label class="sc">${check}<span class="nm"><span>${label}</span>${hint}</span></label>`;
    return `<div class="sc own">${check}<span class="nm"><input type="text" data-sc="${i}" value="${esc(s.code)}" aria-label="Naam eigen scenario" placeholder="Naam, bijvoorbeeld Calamiteit"></span>
      <button class="xb" data-remove-scenario="${i}" aria-label="Scenario ${label} verwijderen" title="Verwijderen">×</button></div>`;
  });
  const fixed=s=>["alles_open","inlaten_dicht"].includes(s.code);
  editor.innerHTML=`<p class="sintro">Voor elk aangevinkt scenario maak je straks afwateringsgebieden en afvoerkaarten.</p>
    <div class="sgrp">Werkt meteen</div>${rows.filter((_,i)=>fixed(r.scenarios[i])).join("")}
    <div class="sgrp">Met regels uit stap 3 <small>– daar vul je per kunstwerk in hoeveel water het doorlaat</small></div>
    ${rows.filter((_,i)=>!fixed(r.scenarios[i])).join("")}
    <button class="addbtn add2 sadd" data-act="addscen"><span aria-hidden="true">+</span> Eigen scenario</button>
    ${availableScenarios(r).length?"":'<p class="smsg">Kies minstens één scenario.</p>'}`;
  editor.querySelectorAll("[data-remove-scenario]").forEach(b=>b.onclick=()=>removeScenario(r.scenarios[+b.dataset.removeScenario]));
};
function dischargeError(s){
  if(!scenErrors(s).length)return null;
  if(s.load.type==="vast")return ["Vul de specifieke afvoer in","Vul de specifieke afvoer in mm/dag in."];
  if(!s.load.file)return ["Kies een GeoTIFF","Kies een GeoTIFF."];
  return ["Vul de rasterfactor in","Vul de rasterfactor in."];
}
function dischargeChoices(r){
  const list=availableScenarios(r);
  if(!list.length)return '<p class="sintro">Kies eerst een scenario bij <button class="lnk" data-go="scenarios">stap 2</button>.</p>';
  const rows=list.map(s=>{
    const i=r.scenarios.indexOf(s),name=esc(scenarioLabel(s.code)),err=s.calc&&dischargeError(s),file=s.load.file;
    const source=radios("load"+i,s.load.type,[["vast","Vaste waarde"],["kaart","GeoTIFF"]],`data-load="${i}"`);
    const value=s.load.type==="vast"?
      `<span class="unit"><input class="num ${err?"bad":""}" type="number" min="0" step="any" data-qmmd="${i}" value="${s.load.mmd??""}" aria-label="Specifieke afvoer ${name} in mm/dag"> mm/dag</span>`:
      `<button class="fbtn sm ${err&&!file?"bad":""}" data-qfile="${i}" title="${file?esc(file):"Kies een GeoTIFF met de specifieke afvoer"}">${FOLDER}<span>${file?esc(rasterName(file)):"GeoTIFF kiezen…"}</span></button>
      ${file?removeFileButton('data-clear-raster="'+i+'"',rasterName(file)+" ("+scenarioLabel(s.code)+")"):""}
      <span class="unit" title="Rasterfactor: de waarden uit de GeoTIFF worden met dit percentage geschaald">× <input class="num ${err&&file?"bad":""}" type="number" min="0" step="any" data-qfac="${i}" value="${s.factor??""}" aria-label="Rasterfactor ${name} in procent"> %</span>`;
    return `<div class="drow ${s.calc?"":"off"}"><label class="chk"><input type="checkbox" aria-label="Bereken ${name}" data-calc="${i}" ${s.calc?"checked":""}> ${name}</label>${source}<div class="dv">${value}</div>${err?`<p class="derr">${err[1]}</p>`:""}</div>`;
  }).join("");
  const more=S.moreDis?`<div class="dmore"><label class="chk"><input id="shortestLoop" type="checkbox" ${r.discharge.shortestLoopRoute!==false?"checked":""}> Bij een onbesliste lus de kortste route nemen</label></div>`:"";
  return `<p class="sintro">Vink aan voor welke scenario’s je een afvoerkaart wilt, en hoeveel water er per dag van het land afstroomt.</p>
    <div class="dgrid"><div class="drow dhd"><span>Scenario</span><span>Specifieke afvoer</span><span></span></div>${rows}</div>
    <div class="xrow s5foot">${moreControl("moreDis")}</div>${more}`;
}
function bindDischargeChoices(r){
  if($("shortestLoop"))$("shortestLoop").onchange=e=>r.discharge.shortestLoopRoute=e.target.checked;
  $("step-3B").querySelectorAll("[data-clear-raster]").forEach(b=>b.onclick=()=>{
    r.scenarios[+b.dataset.clearRaster].load.file=null;
    render();
  });
  $("step-3B").querySelectorAll("[data-qfile]").forEach(b=>b.onclick=()=>pickRaster(r.scenarios[+b.dataset.qfile]));
}
function removeScenario(scenario){
  const r=S.run, code=scenario.code;
  const points=[...r.points,...(removedPoints.get(r)||[]).map(item=>item.point)];
  const count=points.filter(p=>Object.hasOwn(p.vals,code)).length+r.groups.filter(g=>Object.hasOwn(g.rules,code)).length;
  dialog(`<h2>Scenario ${esc(code)} verwijderen?</h2><p>Ook de regels van dit scenario bij ${count} punten en verdeelregels gaan weg. Kies Opslaan om de wijziging vast te leggen.</p>`,[
    ["Annuleren",""],["Verwijderen","primary",()=>{
      r.scenarios=r.scenarios.filter(s=>s!==scenario);
      for(const point of points)delete point.vals[code];
      for(const group of r.groups){delete group.rules[code];if(group.skip)delete group.skip[code];}
      if(r.analyses.scenario===code)r.analyses.scenario=null;
      for(const set of r.analyses.sets||[]){
        if(Array.isArray(set.scenario)){
          set.scenario=set.scenario.filter(selected=>selected!==code);
        }else if(set.scenario===code)set.scenario=null;
      }
      if(S.mapScen===code)S.mapScen=null;
      if(S.dischargeMapScen===code)S.dischargeMapScen=null;
      if(S.scen===code)S.scen=null;
      if(S.balanceScen===code)S.balanceScen=null;
      if(r.source||count)r.wvSaved=false;
      render();
    }]
  ]);
}

function suggestSetName(set, sets){
  const source=set.source==="alle-stuwen"?"alle_stuwen":set.path?rasterName(set.path).replace(/\.gpkg$/i,""):"punten";
  const scenario=typeof set.scenario==="string"&&set.scenario!==ALL_AREA_SCENARIOS?set.scenario:null;
  const base=[source,scenario].filter(Boolean).join("-")
    .normalize("NFD").replace(/[\u0300-\u036f]/g,"")
    .toLowerCase().replace(/[^a-z0-9_-]+/g,"_").replace(/^[^a-z0-9]+/,"")
    .slice(0,90)||"set";
  const reserved=/^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i;
  const taken=new Set(sets.filter(item=>item!==set).map(item=>item.name.toLowerCase()));
  let name=base;
  for(let i=2;taken.has(name)||reserved.test(name);i++)name=base+"-"+i;
  return name;
}
function changeAreaSet(set, changes, sets){
  const suggested=set.name===suggestSetName(set,sets);
  Object.assign(set,changes);
  if(suggested)set.name=suggestSetName(set,sets);
  render();
}
function renderAreaSet(set,index,scenarios){
  const codes=areaScenarioCodes(set.scenario,scenarios);
  const options=[[ALL_AREA_SCENARIOS,"Alle scenario’s"],...scenarios.map(s=>[s.code,scenarioLabel(s.code)])];
  const checks=options.map(([code,label])=>{
    const checked=code===ALL_AREA_SCENARIOS?set.scenario===code:codes.includes(code);
    return `<label><input type="checkbox" data-set-scenario value="${esc(code)}" ${checked?"checked":""}> ${esc(label)}</label>`;
  }).join("");
  const unavailable=codes.filter(code=>!scenarios.some(s=>s.code===code)).map(scenarioLabel);
  const hint=unavailable.length
    ?unavailable.join(", ")+(unavailable.length===1?" is niet beschikbaar.":" zijn niet beschikbaar.")
    :set.scenario==="alles_open"?"Volgt het netwerk zonder inlaten te blokkeren."
    :set.scenario==="inlaten_dicht"?"Blokkeert de inlaten.":"Eén kaart per gekozen scenario.";
  const choice=scenarios.length
    ?`<div class="seg" role="group" aria-label="Scenario’s">${checks}</div><span class="hint">${esc(hint)}</span>`
    :'<span class="hint">Kies eerst een scenario bij stap 2.</span>';
  return `<div class="form f4" data-area-set="${index}">${areaGoals(set,"goals"+index)}
    ${fr("Scenario’s",choice)}
    ${fr("Ook meenemen",`<label class="chk"><input type="checkbox" data-set-lines aria-describedby="area-lines-${index}" ${set.withLines?"checked":""}> Bijbehorende waterlopen</label><span class="hint" id="area-lines-${index}">Toon de waterlopen die naar de gekozen stuw of het gekozen punt afwateren.</span>`)}</div>`;
}
const pointSources={
  "alle-stuwen":"Alle stuwen",
  "puntenbestand":"Eigen punten",
};
function areaSourceSummary({source,path}){
  if(source==="puntenbestand"&&path){
    return rasterName(path);
  }
  return pointSources[source]||"Kies afwateringsdoelen";
}
function areaGoals(set,name){
  const parts=name==="parts", radio=radios(name,set.source,[["alle-stuwen","Alle stuwen","Alle stuwen uit het waternetwerk"],["puntenbestand","Eigen punten","Punten uit een eigen GeoPackage"]],"data-set-source");
  const file=set.source==="puntenbestand"?fileChoice(set.path,"data-set-file","data-set-clear","nog geen puntenbestand gekozen",set.layer)+
    (parts?'<span class="hint">Punten binnen 2 m van een waterloop worden eraan gekoppeld. Controleer dat na Runnen.</span>':""):"";
  return fr("Afwateringsdoelen",radio+file);
}
function areaChoice(id,title,description,checked){
  return `<label class="sc prod"><input type="checkbox" id="${id}" ${checked?"checked":""}><span class="nm"><span id="${id}-title">${title}</span><span class="ds">${description}</span></span></label>`;
}
function renderSubareas(parts){
  return `<div class="form f4" id="subareas">${areaGoals(parts,"parts")}</div>`;
}
function newAreaSet(id=newRunId()){
  const set={scenario:ALL_AREA_SCENARIOS,source:"alle-stuwen",withLines:true,id};
  set.name=suggestSetName(set,[]);
  return set;
}
// Bewaar tijdelijke keuzes buiten de run, zodat opslaan en rekenen ze overslaan.
const pausedAreas=new WeakMap();
V.upstream=(editor)=>{
  const run=S.run, analyses=run.analyses, scenarios=availableScenarios(run);
  const sets=analyses.sets??=[], parts=analyses.subareas;
  if(!pausedAreas.has(analyses))pausedAreas.set(analyses,{});
  const paused=pausedAreas.get(analyses);
  const body=editor;
  body.innerHTML=`<p class="sintro">Kies welke kaarten je wilt. Ze worden berekend bij Runnen.</p>
    <section class="area-product" aria-labelledby="areas-enabled-title">
      ${areaChoice("areas-enabled","Volledige afwateringsgebieden","alles wat naar een stuw of eigen punt afwatert",sets.length)}
      ${analyses.legacyGoals?'<p class="box warn" role="status">Oude kaartpunten kunnen niet worden gebruikt. Kies een puntenlaag uit een GeoPackage.</p>':""}
      ${sets.map((set,index)=>renderAreaSet(set,index,scenarios,sets.length)).join("")}
    </section>
    <section class="area-product" aria-labelledby="subareas-enabled-title">
      ${areaChoice("subareas-enabled","Afwateringsdeelgebieden","het gebied tussen opeenvolgende stuwen of punten",parts)}
      ${parts?renderSubareas(parts):""}
    </section>`;
  $("areas-enabled").onchange=event=>{
    if(event.target.checked){
      analyses.sets=paused.sets??[newAreaSet(analyses.pausedSetId)];
      delete analyses.pausedSetId;
      delete paused.sets;
    }else{
      // Bewaar alleen de identiteit om ook na heropenen eigen kaarten te herkennen.
      if(sets.length===1)analyses.pausedSetId=sets[0].id;
      paused.sets=sets;
      analyses.sets=[];
    }
    S.areaSet=analyses.sets[0]||parts;
    render();
    $("areas-enabled").focus({preventScroll:true});
  };
  $("subareas-enabled").onchange=event=>{
    if(event.target.checked){
      analyses.subareas=paused.subareas??{source:"alle-stuwen"};
      delete paused.subareas;
    }else{
      paused.subareas=parts;
      delete analyses.subareas;
    }
    S.areaSet=analyses.subareas||sets[0];
    render();
    $("subareas-enabled").focus({preventScroll:true});
  };
  function bindGoals(section,set){
    section.addEventListener("focusin",()=>{if(S.areaSet!==set)showAreaSetOnMap(set);});
    section.querySelectorAll("[data-set-scenario]").forEach(el=>el.onchange=()=>{
      let selection;
      if(el.value===ALL_AREA_SCENARIOS){
        selection=el.checked?ALL_AREA_SCENARIOS:[];
      }else{
        const chosen=new Set(areaScenarioCodes(set.scenario,scenarios));
        if(el.checked){
          chosen.add(el.value);
        }else{
          chosen.delete(el.value);
        }
        const codes=[...chosen];
        selection=codes.length===1?codes[0]:codes;
      }
      const index=sets.indexOf(set);
      changeAreaSet(set,{scenario:selection},sets);
      const inputs=$("body").querySelectorAll(`[data-area-set="${index}"] [data-set-scenario]`);
      [...inputs].find(input=>input.value===el.value)?.focus({preventScroll:true});
    });
    section.querySelectorAll("[data-set-source]").forEach(el=>el.onchange=()=>{
      if(set!==parts)return changeAreaSet(set,{source:el.value},sets);
      parts.source=el.value;
      S.areaSet=set;
      render();
    });
    const file=section.querySelector("[data-set-file]"),clear=section.querySelector("[data-set-clear]");
    if(file)file.onclick=()=>pickAreaSetSource(run,set);
    if(clear)clear.onclick=()=>{
      delete set.path;
      delete set.layer;
      S.areaSet=set;
      render();
    };
    const lines=section.querySelector("[data-set-lines]");
    if(lines)lines.onchange=()=>{set.withLines=lines.checked;render();};
  }
  if(parts)bindGoals($("subareas"),parts);
  body.querySelectorAll("[data-area-set]").forEach((section,index)=>bindGoals(section,sets[index]));
  const selected=sets.includes(S.areaSet)||parts&&S.areaSet===parts?S.areaSet:parts||sets[0];
  for(const set of [...sets,parts])if(set&&set!==selected)showAreaSetOnMap(set);
  showAreaSetOnMap(selected);
  foot("");
};
// ---------- acties ----------
function newRunId(){
  return "run-"+(crypto.randomUUID?.()||Date.now()+"-"+Math.random().toString(36).slice(2));
}
const ACT={
  new:()=>{
    S.run=freshRun("new");
    S.run.area.codes=[];
    S.run.name="";
    S.run.label="";
    S.createdAt=new Date().toISOString();
    areaLabel();S.ifExists="hervatten";rememberRunSetup();go("home");
  },

  script:()=>go("script"),
  cancelarea:()=>go("home"),

  drawundo:()=>{const a=S.run.area;if(a.closed)a.closed=false;else a.draw.pop();a.saved=false;areaLabel();render();},

  drawclose:()=>{S.run.area.closed=true;areaLabel();render();},
  drawclear:()=>{const a=S.run.area;a.draw=[];a.closed=false;a.saved=false;areaLabel();render();},


  brandstd:()=>{const b=S.run.brand;b.layers=brandDefaults();render();},
  brandnone:()=>{const b=S.run.brand;b.layers.forEach(l=>l.on=false);b.own.forEach(l=>l.on=false);render();},





  delgroup:()=>{
    const r=S.run, group=r.groups.find(g=>g.id===S.group);
    dialog(`<h2>${esc(group.name)} verwijderen?</h2><p>De punten blijven op de kaart.</p>`,[
      ["Annuleren",""],["Verwijderen","primary",()=>{
        r.groups=r.groups.filter(g=>g!==group);
        W().tab=r.groups.length?"vr":"pt";r.wvSaved=false;go("points");
      }]]);
  },

  pickcancel:()=>{if(S.exitPick){S.exitPick=null;render();return;}if(S.linkStep){ACT.linkstop();return;}S.placing=null;S.pickWl=null;S.pickFor=null;render();},
  linkstop:()=>{M.pop=null;S.linkStep=null;render();},
  addscen:()=>{const r=S.run;let number=r.scenarios.length+1,n;do{n="scenario"+number++;}while(r.scenarios.some(s=>s.code===n));addRunScenario(n);render();
    const input=[...document.querySelectorAll("[data-sc]")].at(-1);
    if(input){input.focus();input.select();}
  },
  copyscen:()=>{const r=S.run,src=curScen();if(!src)return;const s=r.scenarios.find(x=>x.code===src);
    let n=src+"_kopie", suffix=2;
    while(r.scenarios.some(item=>item.code===n))n=src+"_kopie_"+suffix++;
    r.scenarios.push({...s,code:n,original:null,calc:false,load:{...s.load}});r.points.forEach(p=>{if(p.vals[src])p.vals[n]={...p.vals[src]};});
    r.groups.forEach(g=>{if(g.rules[src])g.rules[n]=JSON.parse(JSON.stringify(g.rules[src]));});r.wvSaved=false;render();toast("Scenario gekopieerd met alle punt- en groepsregels.");},
  resetsettings:()=>{S.run.settings=freshRun("new").settings;render();},
};
function showErrors(bad,title){dialog(`<h2 style="font-size:20px">${title}</h2><p>Herstel eerst:</p><ul>${bad.map(b=>`<li>${esc(b)}</li>`).join("")}</ul>`,[["Sluiten","primary",null]]);}
document.addEventListener("click",e=>{
  const t=e.target, c=(sel)=>t.closest(sel);
  let x;
  if((x=c("[data-go]"))&&!x.disabled){
    e.preventDefault();
    go(x.dataset.go===S.view&&x.classList.contains("row")?"home":x.dataset.go);
    return;
  }
  if((x=c("[data-act]"))&&!x.disabled){e.preventDefault();ACT[x.dataset.act]();return;}
  if((x=c("[data-how]"))){S.run.area.how=x.dataset.how;areaLabel();render();return;}
  if((x=c("[data-place]"))){S.waterMenu=null;$("lyPts").checked=$("lyLines").checked=$("lyWorks").checked=true;M.pop=null;S.placing=S.placing===x.dataset.place?null:x.dataset.place;S.linkStep=null;render();return;}
  if(c("input,select,textarea,label,[data-choose]")&&(c("tr[data-sel]")||c("tr[data-grpsel]")))return;
  if((x=c("[data-sel]"))&&!c("[data-grpsel]")){e.preventDefault();openPoint(x.dataset.sel,true);return;}
  if((x=c("[data-bzoom]"))){showBrandLayer(S.run.brand.own[+x.dataset.bzoom],true);return;}
  if((x=c("[data-bdel]"))){S.run.brand.own.splice(+x.dataset.bdel,1);render();return;}
  if((x=c("[data-scentab]"))){S.scen=x.dataset.scentab;render();return;}
  if((x=c("[data-grpsel]"))){e.preventDefault();openGroup(x.dataset.grpsel,false,x.dataset.scenario||null);return;}
  if((x=c("[data-gpick]"))){S.pickFor=x.dataset.gpick;render();return;}

  if((x=c("[data-destination]:not([data-vp-cell])"))){destinationDialog(S.run.groups.find(g=>g.id===S.group),x.dataset.destination);return;}
  if((x=c("[data-gdel]"))){
    removeConnection(S.run.groups.find(g=>g.id===S.group),x.dataset.gdel);
    return;
  }
  if((x=c("[data-scgo]"))){const [v,s]=x.dataset.scgo.split("|");S.scen=s;go(v);return;}
});
document.addEventListener("keydown",event=>{
  if(event.target.matches("tr[data-sel],tr[data-grpsel]")&&["Enter"," "].includes(event.key)){
    event.preventDefault();
    event.target.click();
  }
});
document.addEventListener("change",e=>{
  const t=e.target, r=S.run, sc=k=>r.scenarios[+t.dataset[k]], dirty=()=>{r.wvSaved=false;render();};
  if(t.dataset.available!==undefined){
    const scenario=sc("available");
    scenario.available=t.checked;
    if(t.checked&&r.source&&scenario.code!=="alles_open"&&!scenario.original)r.wvSaved=false;
    return render();
  }
  if(t.dataset.load!==undefined){sc("load").load.type=t.value;return render();}
  if(t.dataset.qmmd!==undefined){sc("qmmd").load.mmd=t.value===""?null:+t.value;return render();}
  if(t.dataset.qfac!==undefined){
    sc("qfac").factor=t.value===""?null:+t.value;
    if(r.points.length||r.groups.length)r.wvSaved=false;
    return render();
  }
  if(t.dataset.calc!==undefined){
    sc("calc").calc=t.checked;
    if(t.checked)S.dischargeMapScen=sc("calc").code;
    return render();
  }
  if(t.dataset.sc!==undefined){
    const scenario=sc("sc"), name=t.value.trim(), old=scenario.code;
    if(name===old){t.value=old;return;}
    const error=scenarioNameError(name);
    if(error){t.value=old;toast(error);return;}
    renameScenario(scenario,name);
    if(r.source||r.points.length||r.groups.length)return dirty();
    return render();
  }
  const bl=k=>{const b=r.brand;return k[0]==="o"?b.own[+k.slice(1)]:b.layers[+k.slice(1)];};
  if(t.dataset.bon){bl(t.dataset.bon).on=t.checked;render();return;}
  if(t.dataset.bval){bl(t.dataset.bval).value=t.value===""?null:+t.value;render();return;}
  if(t.dataset.bprio){bl(t.dataset.bprio).prio=t.value===""?null:Math.max(0,Math.round(+t.value));render();return;}
});
document.addEventListener("keydown",e=>{if($("dlg").open)return;if(e.key==="Escape"&&(M.pop?.candidate||M.pop?.exit)){M.pop=null;drawMap();e.stopImmediatePropagation();return;}if(e.key==="Escape"&&S.exitPick){S.exitPick=null;render();e.stopImmediatePropagation();return;}},true);
document.addEventListener("keydown",e=>{if(!$("dlg").open&&e.key==="Escape"&&(S.placing||S.pickFor||S.pickWl||S.newKind||S.linkStep)){S.placing=null;S.pickFor=null;S.pickWl=null;S.newKind=null;if(S.linkStep){const g=S.run.groups.find(x=>x.id===S.group);S.linkStep=null;}render();}});
document.addEventListener("keydown",e=>{if(/INPUT|SELECT|TEXTAREA/.test(e.target.tagName))return;if(e.key==="+"||e.key==="=")zoomAt(M.z+0.5,M.w/2,M.h/2);if(e.key==="-")zoomAt(M.z-0.5,M.w/2,M.h/2);});
document.addEventListener("click",e=>{const k=e.target.closest("[data-newkind]");if(k){M.pop=null;S.newKind=S.newKind===k.dataset.newkind?null:k.dataset.newkind;render();}});
document.addEventListener("click",e=>{const b=e.target.closest("[data-linkstep]");if(b&&!b.disabled){S.linkStep=S.linkStep===b.dataset.linkstep?null:b.dataset.linkstep;S.pickWl=null;$("lyPts").checked=true;if(["in","out"].includes(S.linkStep))$("lyLines").checked=true;M.pop=null;render();}});
document.addEventListener("click",e=>{const b=e.target.closest("[data-pickwl]");if(!b)return;S.pickWl=S.pickWl===b.dataset.pickwl?null:b.dataset.pickwl;render();});
const mapScenarioButtons=$("map-scenarios");
mapScenarioButtons.addEventListener("click",event=>{
  const button=event.target.closest("[data-map-scenario]");
  if(!button)return;
  if(inDischargeMap())S.dischargeMapScen=button.dataset.mapScenario;
  else S.mapScen=button.dataset.mapScenario;
  render();
});
function inDischargeMap(){
  return S.view==="home"&&S.step==="3B";
}
function pointMapScenario(){
  const scenarios=ruleScenarios(S.run);
  return scenarios.find(s=>s.code===S.mapScen)?.code
    ||scenarios.find(s=>s.code==="zomer")?.code
    ||scenarios.find(s=>s.code===S.scen)?.code||scenarios[0]?.code||"";
}
function mapScenarioCode(){
  if(inDischargeMap())return availableScenarios(S.run).find(s=>s.code===S.dischargeMapScen)?.code||"";
  return S.view==="points"||editingGroup()?pointMapScenario():"";
}
// De volgorde en namen volgen de QGIS-legenda Verdeelregels.
const mapRuleLabels={
  open:"open",pct:"%",max:"m³/s max",debiet:"m³/s gevraagd",altijd:"m³/s altijd",extern:"m³/s erbij",dicht:"dicht",
};
function updateMapLegend(scenario, counts){
  const block=$("map-rule-legend");
  const legend=Object.entries(mapRuleLabels).filter(([rule])=>counts[rule]);
  block.hidden=mapScenarioButtons.hidden||!scenario||!legend.length;
  if(block.hidden)return;
  const title=scenarioLabel(scenario).toLocaleLowerCase("nl-NL");
  const label=["zomer","winter"].includes(scenario)?"In de "+title:"Scenario "+title;
  block.innerHTML=`<p>${esc(label)}:</p><ul>${legend.map(([rule,text])=>`
    <li data-legend-rule="${rule}"><svg width="20" height="20" aria-hidden="true"><use href="#rule-${rule}"/></svg>
    <span>${esc(text)}</span><span class="map-rule-count">${counts[rule].toLocaleString("nl-NL")}</span></li>`).join("")}</ul>`;
}
["lyLines","lyDirection","lyWorks","lyPts"].forEach(id=>$(id).onchange=drawMap);
function ensureRules(r){
  for(const g of r.groups)for(const scenario of r.scenarios){
    if(!Object.hasOwn(g.rules,scenario.code))g.rules[scenario.code]={active:false,r:{}};
    const rules=g.rules[scenario.code];
    rules.r??={};
  }
}
function updateMapScenario(){
  const discharge=inDischargeMap();
  const scenarios=discharge?[{code:""},...availableScenarios(S.run)]:ruleScenarios(S.run);
  mapScenarioButtons.hidden=!S.run||!(discharge||editingGroup()||S.view==="points")||!scenarios.length;
  if(mapScenarioButtons.hidden)return;
  const signature=JSON.stringify(scenarios.map(s=>s.code));
  if(mapScenarioButtons.dataset.scenarios!==signature){
    mapScenarioButtons.dataset.scenarios=signature;
    mapScenarioButtons.innerHTML=scenarios.map(({code})=>`<button type="button" data-map-scenario="${esc(code)}"><span class="map-scenario-label">${code==="zomer"?'<span aria-hidden="true">☀</span> ':code==="winter"?'<span aria-hidden="true">❄</span> ':""}${esc(code?scenarioLabel(code):"Geen")}</span></button>`).join("");
  }
  const value=mapScenarioCode();
  for(const button of mapScenarioButtons.children)button.setAttribute("aria-pressed",button.dataset.mapScenario===value);
}
function render(){
  document.body.classList.toggle("big",big());
  if(S.run&&!S.run.basis)validateArea();
  if(S.run)ownArea(S.run.area);
  else $("own-area").hidden=true;
  if(inlineSteps[S.view])S.step=inlineSteps[S.view];
  const source=sourceForMap(S.run);
  if(source)showSourceNetwork(source);
  if(S.view==="network")restoreExtraGoals(S.run.network.extraGoals);
  if(S.view==="brand"){
    S.run.brand.own.forEach(layer=>showBrandLayer(layer));
    fitSavedLayers();
  }
  const grouped=Boolean(editingGroup());
  const previousContent=$("body").querySelector(".step-content:not([hidden])");
  const contentScroll=previousContent?.dataset.view===S.view?previousContent?.scrollTop:0;
  const listScroll=$("distribution-list")?.scrollTop;
  const rulesScroll=$("body").querySelector(".vp-table-scroll")?.scrollLeft??0;
  const layout=$("panel").parentElement;
  layout.classList.toggle("group-layout",grouped);
  layout.classList.toggle("distribution-layout",S.view==="points");
  updateMapScenario();
  if(S.run)ensureRules(S.run);
  if(S.view!=="home")refreshPointReview(S.run);
  foot("");
  if(inlineSteps[S.view])V.home();
  else (V[S.view]||V.home)();
  updateRunToolbar(S.run);
  updateDrawingActions();
  const ruleTable=$("body").querySelector(".vp-table-scroll");
  if(ruleTable){
    ruleTable.scrollLeft=rulesScroll;
  }
  const content=$("step-"+S.step);
  if(content&&!content.hidden){
    content.dataset.view=S.view;
    if(previousContent?.id===content.id&&contentScroll)content.scrollTop=contentScroll;
  }
  fitPointTable();
  if(listScroll!=null&&$("distribution-list"))$("distribution-list").scrollTop=listScroll;
  drawMap();
  if(S.view==="home"){
    const drawnRun=S.run;
    requestAnimationFrame(()=>requestAnimationFrame(()=>{
      if(S.run===drawnRun&&S.view==="home")refreshPointReview(drawnRun);
    }));
  }
  queueAnalysisPreparation();
}

window.addEventListener("resize",()=>{if(document.body.classList.contains("big")!==big())render();else fitPointTable();});
