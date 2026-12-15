
// ---------- toestand ----------
// Het model volgt management_input.py (#117): één GeoPackage met de lagen
// scenario, inlaten_doorlaten en verdeelgroepen.
const KLASS={inlaat:"Inlaat",doorlaat:"Doorlaat",uitlaat:"Uitlaat"};
const FUNCTIE={"verdelen":"Verdelen","inlaten":"Inlaten","externe aanvoer":"Externe aanvoer","rijkswaterinlaat":"Rijkswaterinlaat","begrenzen":"Begrenzen (maximum)"};
const POINT_RULES={debiet:"Vast debiet",pct:"Percentage",max:"Maximaal debiet",extern:"Aanvoer van buiten"};
function pointRule(p,scenario){
  const cell=p.vals[scenario];
  if(!cell||(!cell.editing&&cell.v==null&&!cell.status))return "";
  const fn=cell.functie||p.functie;
  if(fn==="externe aanvoer")return "extern";
  if(fn==="begrenzen")return "max";
  return (cell.eenheid||p.eenheid)==="%"?"pct":"debiet";
}
const GROUP_RULES=[["%","Percentage (%)"],["m3/s","Vast debiet (m³/s)"],["max","Maximaal debiet (m³/s)"]];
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
  return code==="inlaten_dicht"&&!run.points.some(p=>p.klass==="inlaat");
}
function availableScenarios(run){
  return run?.scenarios.filter(s=>s.available!==false&&!needsInlet(run,s.code))||[];
}
function ruleScenarios(run){
  return availableScenarios(run).filter(s=>!["alles_open","inlaten_dicht"].includes(s.code));
}
function selectedDischarge(run){
  return availableScenarios(run).filter(s=>s.calc&&!scenErrors(s).length);
}
function selectedUpstream(run){
  const active=new Set(availableScenarios(run).map(s=>s.code));
  return (run.analyses.sets||[]).some(set=>active.has(set.scenario));
}
function freshRun(kind){
  const base={
    kind, name:"aa-en-maas-basis", status:"nieuw", area:{mode:"waterschap",codes:["38"],label:"Aa en Maas",how:"teken",draw:[],closed:false,bounds:{xmin:150000,ymin:375000,xmax:175000,ymax:395000},file:null,layer:"gebied"},
    network:{source:"gkw",hydamo:null,extraGoals:null}, brand:{iso:10,layers:brandDefaults().map(l=>({...l,on:false})),own:[]},
    settings:{workers:4,offline:false,refresh:false,debug:false,ahn:"",dem:"min",duiker:"0.5",snapafstand:null,aansluit:"",complex:"100",rws:"",metRws:false,overige:false},
    analyses:{sets:[]},
    discharge:{accept:false,zip:false},
    wvFile:"waterverdeling.gpkg", wvLayer:"inlaten_doorlaten", wvField:"classificatie", wvSaved:true, points:[], groups:[], scenarios:allScenarios(),
  };
  return base;
}
// ---------- controle, gelijk aan management_input.py ----------
function pointErrors(p,s){const e=[], it=p.vals[s]; if(!it) return e;
  const has=it.v!==null&&it.v!==undefined&&it.v!=="";
  if(has&&!(+it.v>=0)) e.push("vul een getal van minimaal 0 in");
  if(it.editing&&!has&&!it.status)e.push("vul een waarde in");
  if(pointRule(p,s)==="pct"&&has&&+it.v>100) e.push("percentage tussen 0 en 100");
  if(it.status==="onbekend"&&has) e.push("laat de waarde leeg bij onbekend");
  if(it.status==="dicht"&&has&&+it.v!==0) e.push("gebruik 0 of leeg bij dicht");
  return e;}
function pointActive(p,s){const it=p.vals[s];return !!it&&((it.v!==null&&it.v!==undefined&&it.v!=="")||it.status==="dicht"||it.status==="onbekend");}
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
  if(g.spot===false)messages.push("kies bij 1 waar het water wordt verdeeld");
  if(!g.ins.length)messages.push("kies bij 2 wat hierop afwatert");
  if(!g.outs.length)messages.push("kies bij 3 waar het water heen gaat");
  return messages;
}
function groupErrors(g,s){const e=[], gs=g.rules[s]; if(!gs||!gs.active) return e;
  const ins=g.ins.filter(c=>!skipped(g,s,c)), outs=groupDestinations(g,s);
  if(g.ins.length&&!ins.length)e.push("Kies aanvoer voor dit scenario.");
  if(g.outs.length&&!outs.length)e.push("Kies een bestemming voor dit scenario.");
  const rows=outs.map(c=>groupRule(g,s,c));
  const pct=rows.filter(r=>r.regel==="%").reduce((a,r)=>a+(+r.v||0),0);
  if(pct>100+1e-9) e.push(`percentages tellen op tot ${pct}%`);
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
  [...ins,...outs].forEach(c=>{const p=S.run.points.find(x=>x.code===c);if(p&&pointActive(p,s))e.push(`${c} heeft in ${s} ook een eigen waarde in de lijst bij Waterverdeling; laat die leeg of zet het verdeelpunt in ${s} uit`);});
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
const M={z:9.6,c:sch2ll(400,350),bg:"osm",pop:null,w:800,h:700,drag:null,moved:false,hover:null,fitted:false};
function sp(x,y){const [lon,lat]=sch2ll(x,y),[wx,wy]=ll2w(lon,lat,M.z),[cx,cy]=ll2w(M.c[0],M.c[1],M.z);return [wx-cx+M.w/2,wy-cy+M.h/2];}
function ps(sx,sy){const [cx,cy]=ll2w(M.c[0],M.c[1],M.z),[lon,lat]=w2ll(sx-M.w/2+cx,sy-M.h/2+cy,M.z);return ll2sch(lon,lat);}
function projPath(d){return d.replace(/(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)/g,(_,x,y)=>sp(+x,+y).map(v=>v.toFixed(1)).join(","));}
function local(e){const b=$("map").getBoundingClientRect();return [e.clientX-b.left,e.clientY-b.top];}
function zoomAt(z,sx,sy){z=Math.max(5,Math.min(BG[M.bg].max,z));const at=ps(sx,sy);M.z=z;const [a,b]=sp(...at);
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
  S.mapScen=null;S.balanceScen=null;S.vpExampleOpen=false;S.vpExampleScenario=null;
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
  const [detail,overview]=({G:[5.6,2.5],S:[5,2.15],D:[4.1,.65]})[kind]||[5,1.24];
  let mm=detail+(overview-detail)*fraction;
  if(symbol.endsWith("-in")){
    const relative=Math.max(0,Math.min(1,(scale-26000)/(250000-26000)));
    mm=7.7+((kind==="G"?5.1:4.65)-7.7)*relative**.42;
  }
  const size=mm*CSS_PX_PER_MM;
  const opacity=kind==="D"?1-.6*fraction:1;
  return `<use class="mk" href="#work-${symbol}" x="${x-size/2}" y="${y-size/2}" width="${size}" height="${size}" opacity="${opacity}" pointer-events="none"/>`;
}
const KCOL={inlaat:"#1d6b3a",doorlaat:"#115d59",uitlaat:"#a3262a"};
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
function drawTiles(){const el=$("tiles"),bg=BG[M.bg];
  const tz=Math.min(bg.max,Math.floor(M.z+0.3)),sc=2**(M.z-tz),[cx,cy]=ll2w(M.c[0],M.c[1],tz);
  const x0=Math.floor((cx-M.w/2/sc)/TS),x1=Math.floor((cx+M.w/2/sc)/TS),y0=Math.floor((cy-M.h/2/sc)/TS),y1=Math.floor((cy+M.h/2/sc)/TS),out=[];
  for(let x=x0;x<=x1;x++)for(let y=y0;y<=y1;y++){const l=(x*TS-cx)*sc+M.w/2,t=(y*TS-cy)*sc+M.h/2,s=TS*sc;
    out.push(`<img alt="" draggable="false" src="${bg.url.replace("{z}",tz).replace("{x}",x).replace("{y}",y)}" style="left:${l.toFixed(1)}px;top:${t.toFixed(1)}px;width:${(s+0.5).toFixed(1)}px;height:${(s+0.5).toFixed(1)}px">`);}
  el.innerHTML=out.join("");}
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
  const activeSet=S.view==="upstream"?S.areaSet:null;
  const goalPoints=activeSet?.source==="puntenbestand"?areaGoalPreviews.get(activeSet)?.coordinates:null;
  const p=[`<svg id="ov" width="${M.w}" height="${M.h}" xmlns="http://www.w3.org/2000/svg"><defs>
    ${Object.entries(FLOW_COLORS).map(([direction,color])=>`<marker id="flow-${direction}" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="10" markerHeight="10" markerUnits="userSpaceOnUse" orient="auto"><path d="M0,0 L10,5 L0,10 z" fill="${color}"/></marker>`).join("")}
    </defs>`];
  const ar=r&&r.area, own=ar&&ar.mode==="eigen"&&!r.basis;
  if(r) p.push(`<path d="${projPath(AREA)}" fill="${own||S.view!=="area"?"none":"rgba(17,93,89,.10)"}" stroke="${sat?"#fff":"#115d59"}" stroke-width="${own?1.5:3}" ${own?'stroke-dasharray="6 5"':""}/>`);
  if(r&&S.view==="area"&&ar.mode==="waterschap"&&defaults) for(const f of defaults.authorities.features){
    const c=f.properties.code, d=projPath(pathFor(f.geometry));
    p.push('<path d="'+d+'" data-authority="'+esc(c)+'" fill="transparent" stroke="#718685" stroke-width="1" style="cursor:pointer"/>');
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
    const showDirection=$("lyDirection").checked;
    for(const line of visibleLines(bounds)){
      const from = selP?.van && selP.van.toLowerCase()===line.source.toLowerCase();
      const to = selP?.naar && selP.naar.toLowerCase()===line.source.toLowerCase();
      const highlighted = from || to;
      const d=line.parts.map(part=>{
        const pixels=part.map(([x,y])=>sp(x,y));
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
        p.push(`<path d="${d}" data-wl="${esc(line.source)}" data-line-key="${line.key}" data-tip="${esc(line.label)}" class="hit wl" fill="none" stroke="transparent" stroke-width="10"/>`);
      }
      p.push(`<path d="${d}" fill="none" stroke="${highlighted?"#d06d00":lineColor}" stroke-width="${highlighted?5:lineWidth}" stroke-linecap="square" stroke-linejoin="bevel" pointer-events="none"/>`);
    }
    if(paths.length)p.push(`<path d="${paths.join(" ")}" fill="none" stroke="${lineColor}" stroke-width="${lineWidth}" stroke-linecap="square" stroke-linejoin="bevel" pointer-events="none"/>`);
    if(arrows.length)p.push(`<path id="waterway-directions" d="${arrows.join(" ")}" fill="${sat?"#e0f6ff":"#15375c"}" pointer-events="none"/>`);
  }
  p.push('<path id="waterway-hover" fill="none" stroke="#d06d00" stroke-width="5" pointer-events="none"/>');
  const workSymbols=[], groupMarkers=[];
  const pointCodes=new Set(r&&showInput&&$("lyPts").checked?r.points.map(q=>q.code):[]);

  if(showNet&&(pickingNetwork||M.z>=MIN_WORKS_ZOOM-1e-6)&&$("lyWorks").checked){
    const inletSymbols=[];
    WORKS.forEach(([t,x,y,classification],i)=>{
      if(x<bounds.west||x>bounds.east||y<bounds.north||y>bounds.south||(!S.placing&&pointCodes.has(WCODE[i])))return;
      const [a,b]=sp(x,y);
      const inlet=classification==="inlaat";
      const symbols=inlet?inletSymbols:workSymbols;
      const target=activeSet?.source==="alle-stuwen"&&t==="S";
      symbols.push(`<g data-work="${i}" data-tip="${WTYPE[t]} ${esc(WCODE[i])}" class="${pickingNetwork?"hit":"tipo"}"><circle class="halo" cx="${a}" cy="${b}" r="11"/>${target?`<circle class="map-area-goal" cx="${a}" cy="${b}" r="9"/>`:""}${structureMarkup(t,inlet,a,b,scale)}</g>`);
    });
    workSymbols.push(...inletSymbols);
  }
  if(r&&showInput&&$("lyPts").checked&&r.groups) r.groups.forEach(g=>{if(g.spot===false)return;
    const sel=editingGroup()&&S.group===g.id, sc=S.mapScen, gs=g.rules[sc], full=sel||!editingGroup();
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
  if(r&&showInput&&$("lyPts").checked) r.points.forEach(q=>{const sel=S.selected===q.id,[x,y]=sp(q.x,q.y);
    const role=gSel&&(gSel.ins.includes(q.code)?"IN":gSel.outs.includes(q.code)?"UIT":"");
    if(role&&S.destination===q.code)p.push(`<circle cx="${x}" cy="${y}" r="20" fill="none" stroke="#1469a5" stroke-width="3" pointer-events="none"/>`);
    if(role)p.push(`<g><circle cx="${x}" cy="${y}" r="15" fill="none" stroke="${role==="IN"?"#1d6b3a":"#b05a00"}" stroke-width="3"/><rect x="${x-17}" y="${y-31}" width="34" height="15" rx="7" fill="${role==="IN"?"#1d6b3a":"#b05a00"}"/><text x="${x}" y="${y-20}" text-anchor="middle" font-size="10" font-weight="700" fill="#fff">${role}</text></g>`);
    if(sel)p.push(`<circle cx="${x}" cy="${y}" r="20" fill="rgba(208,109,0,.16)" stroke="#d06d00" stroke-width="3"/>${M.justSel===q.id?`<circle cx="${x}" cy="${y}" r="14" fill="none" stroke="#d06d00" stroke-width="3"><animate attributeName="r" from="14" to="34" dur=".6s" fill="freeze"/><animate attributeName="opacity" from="1" to="0" dur=".6s" fill="freeze"/></circle>`:""}`);
    const work=WORK_BY_CODE.get(q.code)?.[0]||Object.keys(WTYPE).find(kind=>WTYPE[kind]===q.workType?.toLowerCase());
    const mapScenario=S.mapScen||curScen();
    const externalMark=mapScenario&&pointRule(q,mapScenario)==="extern"
      ? `<path d="M${x-19},${y-4} l8,4 -8,4 z" fill="#6525a5" stroke="white" pointer-events="none"><title>Aanvoer van buiten het model</title></path>`:"";
    const icon=work&&!q.anker?structureMarkup(work,q.klass==="inlaat",x,y,scale):"";
    p.push(`<g data-pt="${q.id}" data-tip="${esc(q.code)} · ${q.anker?"ankerpunt op "+esc(q.naam||"waterloop"):(KLASS[q.klass]||"Punt").toLowerCase()}" class="hit${sel?" sel":""}"><circle class="halo" cx="${x}" cy="${y}" r="18"/>${q.anker?`<rect class="mk" x="${x-7}" y="${y-7}" width="14" height="14" transform="rotate(45 ${x} ${y})" fill="#fff" stroke="#142e38" stroke-width="2.5"/>`:icon||`<circle class="mk" cx="${x}" cy="${y}" r="${sel?12:9}" fill="${KCOL[q.klass]||"#647880"}" stroke="#fff" stroke-width="3"/>`}
      ${externalMark}${sel?`<rect x="${x+13}" y="${y-10}" width="${q.code.length*7.4+12}" height="20" rx="10" fill="#d06d00"/><text x="${x+19}" y="${y+4}" font-size="12" fill="#fff" font-weight="700">${esc(q.code)}</text>`
           :`<text class="lb" x="${x+14}" y="${y+4}" font-size="12" fill="#142e38" font-weight="600" paint-order="stroke" stroke="#fff" stroke-width="3">${esc(q.code)}</text>`}</g>`);});
  M.justSel=null;
  if(M.pop?.candidate){
    const [x,y]=sp(M.pop.x,M.pop.y);
    p.push(`<circle cx="${x}" cy="${y}" r="9" fill="#fff" stroke="#d06d00" stroke-width="3" pointer-events="none"/>`);
  }
  if(!r) p.push(`<text x="${M.w/2}" y="${M.h/2}" text-anchor="middle" fill="#142e38" font-size="18" paint-order="stroke" stroke="#fff" stroke-width="4">Kies of open een run</text>`);
  p.push(`</svg>`);
  $("overlay").innerHTML=p.join("");
  M.hoverSource=null;
  drawPop();
  positionDrawingActions();
  const tb=$("drawbar"), a=r&&r.area;
  if(pickText()){tb.hidden=false;tb.className="drawbar pick";tb.innerHTML=`<b>${pickText()[0]}</b><span class="hint">${pickText()[1]}</span><span class="acts"><button class="btn small" data-act="${S.linkStep&&!S.exitPick?"linkstop":"pickcancel"}">${S.linkStep&&!S.exitPick?"Klaar":"Annuleren"}</button></span>`;}
  else if(rectMode()){tb.hidden=false;tb.innerHTML=`<b>Rechthoek</b><span class="hint">Sleep met de muis een rechthoek op de kaart, of vul rechts de coördinaten in. Houd Shift ingedrukt om te verschuiven.</span>`;}
  else tb.hidden=true;
  if(!pickText())tb.className="drawbar";
  $("map").style.cursor=drawing()&&!a.closed||rectMode()||S.placing||S.pickFor||S.exitPick||S.linkStep==="spot"?"crosshair":M.drag&&M.moved?"grabbing":"grab";
  const mapTitle=$("maptitle");
  mapTitle.title=mapTitle.textContent=!r?"Gebied":r.area.label;
  const h=$("maphint");
  h.hidden=drawing()||rectMode()||!!pickText();
  h.className="maphint"+(S.placing||S.pickFor?" act":"");
  h.className="maphint"+(S.placing||S.pickFor||S.pickWl?" act":"");
  h.textContent=S.pickWl?`Klik op de waterloop ${S.pickWl==="van"?"waar het water vandaan komt":"waar het water naartoe gaat"}. Esc stopt.`
   : editingGroup()&&S.newKind?(S.newKind==="splitsing"?"Klik op een splitsing (○). Esc stopt.":"Klik op een pand. Esc stopt.")
   : editingGroup()&&S.linkStep==="spot"?"Klik waar het water wordt verdeeld."
   : editingGroup()&&S.linkStep==="in"?"Klik de punten die hierop afwateren."
   : editingGroup()&&S.linkStep==="out"?"Klik de punten waar het water heen gaat."
   : S.view==="groups"&&!S.group?"Kies een verdeelpunt of maak er een."
   : editingGroup()&&r?"Klik op een verbinding om deze te selecteren."
   : S.pickFor?`Klik een punt op de kaart om het als ${S.pickFor==="in"?"aanvoer":"bestemming"} toe te voegen. Esc stopt.`
   : S.placing?"Klik op de kaart om de locatie te kiezen. Esc annuleert."
   : !r?"Sleep om te verschuiven · muiswiel of +/− om te zoomen."
   : activeSet?`Afwateringsdoelen · ${activeSet.name||"Set"}`
   : canUseBasis(r)?showInput&&(r.points.length||r.groups.length)?"● punt · ◆ verdeelpunt · groene pijl: aanvoer · oranje pijl: naar bestemming.":"Waterlopen en kunstwerken uit het afwateringsmodel."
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
  if(S.placing&&!S.run.basis)return ["Open een voltooide basisrun","Het netwerk is nodig om de locatie te kiezen."];
  if(S.placing==="groep")return ["Plaats het verdeelpunt","Klik op de kaart waar het water wordt verdeeld."];
  if(S.placing)return [`${KLASS[S.placing]} toevoegen`,"Klik op een kunstwerk of waterloop. Esc annuleert."];
  if(S.pickWl)return [`Waterloop kiezen (${S.pickWl})`,"Klik op een waterloop. Esc annuleert."];
  if(editingGroup()&&S.exitPick)return ["Plek van bestemming verplaatsen","Klik op de nieuwe plek op de kaart. Esc annuleert."];
  if(editingGroup()&&S.linkStep==="spot")return ["Plaats het verdeelpunt","Klik op de kaart waar het water wordt verdeeld."];
  if(editingGroup()&&S.linkStep==="in")return ["Wat watert hierop af?","Kies een punt, kunstwerk of waterloop. De gekozen aansluiting verschijnt als inlaat in de tabel."];
  if(editingGroup()&&S.linkStep==="out")return ["Waar gaat het water heen?","Klik op een kunstwerk of waterloop. Klik buiten het netwerk voor RWS of ander water."];
  return null;}
// Wat een klik doet, voor de tooltip bij hover.
function tipAction(el){const r=S.run;if(!r)return "";if(S.exitPick)return "Klik: plek hier";
  if(S.placing)return S.placing==="groep"?"Klik: plaats het verdeelpunt":el.dataset.pt?"Klik: punt openen":`Klik: ${KLASS[S.placing].toLowerCase()} toevoegen`;
  if(el.dataset.wl)return S.pickWl?`Klik: kies als ${S.pickWl==="van"?"van":"naar"}-waterloop`:S.linkStep==="in"?"Klik om deze waterloop als inlaat toe te voegen":S.linkStep==="out"?"Klik om deze waterloop als uitlaat toe te voegen":"";
  if(el.dataset.grp)return "Klik: verdeelpunt openen";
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
  const paths=source?visibleLines().filter(line=>line.source===source).map(line=>projPath(line.d)):[];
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
  const hit=e.target.closest("[data-wl]");
  const line=waterwayAt(hit,...local(e));
  if(S.pickWl){const p=r.points.find(x=>x.id===S.selected);
    if(line&&p){p[S.pickWl]=line.source;r.wvSaved=false;S.pickWl=S.pickWl==="van"&&!p.naar?"naar":null;render();}return;}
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
    toast("Open een voltooide basisrun om een locatie te kiezen.");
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
  const r=S.run, {x,y,workIndex,snapped}=location;
  if(kind==="groep"){
    ensurePointScenario();
    let n=r.groups.length+1, name;
    do{name="Verdeelpunt "+n++;}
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
    toast(`${KLASS[kind]} toegevoegd bij ${point.code}.`);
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
  toast(`${KLASS[kind]} toegevoegd op ${pointWaterwayName(point.waterloop)}.`);
}
function ensurePointScenario(){
  if(!S.run.scenarios.length)addRunScenario("scenario1");
  curScen();
}
function openNewPoint(id){
  ensurePointScenario();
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
  selectAttributeRow(id);
  M.justSel=id;
  if(centre)M.c=sch2ll(point.x,point.y);
  S.view="points";
  render();
}
function setupMap(){
  const m=$("map");
  const controls=".mapctl,.background-toggle,.map-layers,.drawbar,.mappop,#draw-actions";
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
    M.z=Math.min(M.z,BG[M.bg].max);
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
  brand:"afwateringseenheden-instellen/#extra-duikers-en-waterlopen-inbranden",settings:"afwateringseenheden-instellen/#hoofdbestand-of-hoogtebron-kiezen",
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
function screenHeader(view,title,{back, badge=""}={}){
  return `<div class="screen-heading">
    ${back?`<button type="button" class="btn small back" data-go="${back}"><span aria-hidden="true">‹</span> ${back==="home"?"Terug naar overzicht":"Terug naar waterverdeling"}</button>`:""}
    <h2 tabindex="-1">${esc(title)}</h2>${badge}
    ${screenHelp(view,title)}</div>`;
}
const $=id=>document.getElementById(id);
function toast(t){const e=$("toast");e.textContent=t;e.classList.add("on");clearTimeout(e._t);e._t=setTimeout(()=>e.classList.remove("on"),3200);}
function esc(s){return String(s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));}
function go2(v){S.view=v;S.placing=null;S.pickFor=null;S.pickWl=null;S.newKind=null;render();$("body").scrollTop=0;}
function go(v){
  const returning=v==="points"&&S.view==="groups";
  const previous=S.view;
  const section={area:"1",network:"1",brand:"1",settings:"1",points:"water",point:"water",groups:"water",upstream:"3A"}[v];
  if(section)S.step=section;
  if(returning){
    S.listReturn=true;
  }
  if(v==="points"&&!returning)S.selected=null;
  if(v==="points"||v==="groups"){S.group=null;S.linkStep=null;}
  S.exitPick=null;M.pop=null;S.newKind=null;S.view=v;S.placing=null;S.pickFor=null;S.pickWl=null;
  $("body").scrollTop=0;render();
  if(previous!==v){
    const panel=$("body");
    const focus=v==="home"
      ?panel.querySelector(`.step-heading[data-go="${previous}"]`)||panel.querySelector('[aria-expanded="true"][data-step]')
      :panel.querySelector("h2");
    focus?.focus({preventScroll:true});
  }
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
function waterverdelingFooter(back,label){
  foot(back?`<button class="btn primary" data-go="${back}">${label}</button>`:"",esc(waterverdelingNote()));
}
function foot(html,note=""){$("foot").innerHTML=(note?`<span class="note">${note}</span>`:"")+html;}
function topActions(html,note=""){$("top-actions").innerHTML=html+(note?`<span class="note">${esc(note)}</span>`:"");}
function row(t,v,act,dis,chip=""){return `<button class="row${dis?" disabled":""}" ${dis?"disabled":""} data-go="${act}"><span class="t">${t}${chip}</span><span class="v">${v}</span></button>`;}
function wvChip(r){return r.wvSaved?"":'<span class="chip warn">niet bewaard</span>';}

function dialog(html,buttons){$("dlgbody").innerHTML=html;$("dlgfoot").innerHTML="";buttons.forEach(([t,cls,fn])=>{const b=document.createElement("button");b.className="btn "+cls;b.textContent=t;b.onclick=()=>{$("dlg").close();fn&&fn();};$("dlgfoot").appendChild(b);});$("dlg").showModal();}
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
  const active=new Set(availableScenarios(run).map(s=>s.code));
  const sets=(run.analyses.sets||[]).filter(set=>!activeOnly||active.has(set.scenario));
  return sets.map(set=>[
    set.name,
    set.source==="alle-stuwen"?"Alle stuwen":set.path?rasterName(set.path):"Punten uit een GeoPackage",
    set.scenario?scenarioLabel(set.scenario):"Kies een scenario",
  ].join(" · ")).join(", ")||"Geen sets";
}
function drainageAhnLabel(version){
  if(!version)return "Standaard (nieuwste bij nieuwe run)";
  return version==="latest"?"Nieuwste beschikbare AHN":"AHN"+version;
}
function basisSummary(run){
  const settings=run.basisSettings||{};
  const unknown="Niet vastgelegd in de basisrun";
  const network=[];
  if(Object.hasOwn(settings,"eigen_hydamo")){
    network.push(settings.eigen_hydamo?"Eigen HyDAMO · "+rasterName(settings.eigen_hydamo):"GKW");
  }
  if(settings.met_rijkswateren)network.push("Rijkswateren in het rekennetwerk");
  if(settings.overige_waterschappen)network.push("Ook doelen bij andere waterschappen");
  if(settings.extra_afwateringsdoelen)network.push("Extra afwateringsdoelen · "+settings.extra_afwateringsdoelen.layer);
  const brands=settings.brandlagen?.lagen;
  const brand=brands?.length?brands.map(layer=>layer.layer||layer.bron).filter(Boolean).join(", "):brands?"Geen aanvullende lagen":unknown;
  const calculation=[];
  if(settings.ahn_version)calculation.push(drainageAhnLabel(settings.ahn_version));
  if(settings.dem_resampling)calculation.push("DEM "+settings.dem_resampling);
  if(settings.resolution_m!=null)calculation.push(nl(settings.resolution_m)+" m resolutie");
  if(settings.duiker_tolerance!=null)calculation.push(nl(settings.duiker_tolerance)+" m duikertolerantie");
  if(settings.waterloop_snapafstand!=null)calculation.push(nl(settings.waterloop_snapafstand)+" m snapafstand voor waterlopen");
  return {network:network.join(" · ")||unknown,brand:brand||unknown,calculation:calculation.join(" · ")||unknown};
}
function canUseBasis(run){
  return run?.status==="voltooid"&&!run.basisError;
}
function stepStatus(kind,text){
  return {kind,text};
}
function runStep(title,status,summary,{step,view,content,calculation=""}){
  const symbol={available:"○",complete:"✓",blocked:"⊘",warning:"⚠"}[status.kind];
  const expanded=S.step===step;
  const control=view
    ?`data-go="${view}"`
    :`data-step="${step}" aria-expanded="${expanded}" aria-controls="step-${step}"`;
  return `<section class="run-step" data-status="${status.kind}">
    <h3><button type="button" class="step-heading" ${control}>
      <span class="step-title">${title}</span>
      <span class="step-status"><span aria-hidden="true">${symbol}</span> ${status.kind==="blocked"?"Geblokkeerd · ":""}${esc(status.text)}</span>
      ${summary||calculation?`<span class="step-detail">
        <span class="step-summary">${esc(summary)}</span>
        ${calculation?`<span class="calculation-state">${esc(calculation)}</span>`:""}
      </span>`:""}
    </button></h3>
    ${view?"":`<div id="step-${step}" class="step-content" ${expanded?"":"hidden"}>${content}</div>`}
  </section>`;
}
function expandStep(id){
  S.step=S.step===id?null:id;
  for(const button of $("body").querySelectorAll("[data-step]")){
    const expanded=button.dataset.step===S.step;
    button.setAttribute("aria-expanded",String(expanded));
    $(button.getAttribute("aria-controls")).hidden=!expanded;
  }
  updateMapScenario();
  drawMap();
}
function runTime(value){
  const date=new Date(value);
  if(!value||Number.isNaN(date.getTime()))return "";
  return date.toLocaleString("nl-NL",{day:"2-digit",month:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"});
}
function runDescription(r){
  return [r.area.label,runTime(r.saved_at||S.createdAt)].filter(Boolean).join(" · ");
}
function bindRunChooser(){
  $("runs-help").innerHTML=screenHelp("home","Runs");
  const label=$("run-label"), button=$("existing-runs"),panel=$("stored-runs");
  label.oninput=()=>{
    S.run.label=label.value.trim();
    if(S.view==="script")updateReviewDescription(S.run);
  };
  function close(){
    panel.hidden=true;
    button.setAttribute("aria-expanded","false");
  }
  button.onclick=()=>{
    if(!panel.hidden){close();return;}
    panel.hidden=false;
    button.setAttribute("aria-expanded","true");
    showStoredRuns($("run-list"));
  };
  panel.addEventListener("click",event=>{
    if(event.target.closest("button")){
      close();
      button.focus();
    }
  });
  document.addEventListener("click",event=>{
    if(!panel.hidden&&!panel.contains(event.target)&&!button.contains(event.target))close();
  });
  panel.parentElement.addEventListener("keydown",event=>{
    if(event.key==="Escape"&&!panel.hidden){close();button.focus();}
  });
}
function updateRunToolbar(run){
  $("run-toolbar").hidden=!run;
  if(!run)return;
  const label=$("run-label");
  if(document.activeElement!==label||label.value.trim()!==run.label)label.value=run.label||"";
  const confirmed=areaConfirmed(run);
  for(const button of $("run-toolbar").querySelectorAll("[data-act=saverun], [data-act=saverunas]")){
    button.disabled=!confirmed;
  }
  $("run-toolbar").querySelector("[data-act=script]").disabled=Boolean(run.basis&&!canUseBasis(run));
  const analysis=[];
  if(selectedUpstream(run))analysis.push("Afwateringsgebieden");
  const count=selectedDischarge(run).length;
  if(count)analysis.push(`${count} afvoerkaart${count===1?"":"en"}`);
  const note=run.basisError?"Kies een bruikbaar afwateringsmodel."
    :S.basisChoice==="existing"&&!run.basis?"Kies een zelfstandig afwateringsmodel."
    :!confirmed?"Bevestig het gebied met Gereed."
    :[runDescription(run),...analysis].join(" · ");
  if($("run-note").textContent!==note)$("run-note").textContent=note;
}
function basisRows(run){
  const existing=Boolean(run.basis)||S.basisChoice==="existing";
  const choice=`<fieldset class="basis-mode">
    <legend>Basis voor deze run</legend>
    <label><input type="radio" name="basis-mode" value="new" ${existing?"":"checked"}> Nieuwe afwateringseenheden berekenen</label>
    <label><input type="radio" name="basis-mode" value="existing" ${existing?"checked":""}> Bestaande afwateringseenheden gebruiken</label>
  </fieldset>`;
  if(existing){
    const recorded=run.basisSettings?basisSummary(run):null;
    return choice+`<div class="basis-selection">
      ${run.basis?`<p class="sub" title="${esc(run.basis)}">${esc(rasterName(run.basis))}</p>`:"<p>Kies een zelfstandig model in een GeoPackage.</p>"}
      <button class="btn small" type="button" data-act="pickbasis">${run.basis?"Ander model kiezen…":"Model kiezen…"}</button>
      ${run.run_directory?'<button class="btn small" type="button" data-act="openfolder">Runmap openen</button>':""}
      ${recorded?`<details><summary>Gegevens van het model</summary><p>${esc([recorded.network,recorded.brand,recorded.calculation].join(" · "))}</p></details>`:""}
    </div>`;
  }
  return choice+`<div class="rows">
    ${row("Gebied",esc(run.area.label),"area")}
    ${row("Waternetwerk",esc(run.network.source==="eigen"?"Eigen HyDAMO":"GKW + rijkswateren"),"network")}
    ${row("Extra waterlopen en duikers",esc(brandSummary(run.brand)),"brand")}
    ${row("Bronnen en rekeninstellingen",esc((run.settings.ahn?drainageAhnLabel(run.settings.ahn):"Standaard")+(run.settings.workers!==4?" · "+run.settings.workers+" workers":"")),"settings")}
  </div>${run.run_directory?'<button class="btn small" type="button" data-act="openfolder">Runmap openen</button>':""}`;
}
V.home=()=>{
  const run=S.run;
  foot("");
  if(!run){$("body").innerHTML="";return;}
  if(S.step===undefined)S.step="1";
  const done=canUseBasis(run), scenarios=availableScenarios(run);
  const scenarioLabels=scenarios.map(s=>scenarioLabel(s.code)).join(", ");
  const {points,groups}=run, counts=[
    points.length?points.length+(points.length===1?" punt":" punten"):"",
    groups.length?groups.length+(groups.length===1?" verdeelpunt":" verdeelpunten"):"",
  ].filter(Boolean).join(" · ");
  const sets=run.analyses.sets||[];
  const enabledDischarge=scenarios.filter(s=>s.calc);
  const dischargeLabels=enabledDischarge.map(s=>scenarioLabel(s.code)).join(", ");
  const missingBasis=run.basisError?"Kies opnieuw een geldig model.":"Bereken of kies afwateringseenheden.";
  const analysisBlock=!done?missingBasis:!scenarios.length?"Maak een scenario beschikbaar.":"";
  const basisStatus=run.basisError?stepStatus("warning","Opnieuw berekenen of ander model kiezen")
    :run.status==="mislukt"?stepStatus("warning","Bekijk de foutmelding")
    :stepStatus(areaConfirmed(run)?"complete":"available",areaConfirmed(run)?"Invoer compleet":"Beschikbaar");
  const basisCalculation=done?"Berekend":run.status==="mislukt"?"Mislukt":
    run.status==="gewijzigd"?"Gewijzigd":"Nog te berekenen";
  const analysis=S.analysisProgress;
  const analysisNote=analysis?.status==="mislukt"
    ? `<p class="box bad" role="status">Analyse mislukt. ${esc(analysis.fout)} Bekijk ${esc(analysis.log||"analyse.log")} in de runmap en start opnieuw.</p>`
    : analysis?.status==="bezig"?'<p role="status">Analyses worden uitgevoerd.</p>'
    : analysis?.status==="gewijzigd"?'<p class="box warn" role="status">De opgeslagen invoer en de uitvoering komen niet meer overeen. Start de analyse opnieuw.</p>'
    : analysis?.status==="voltooid"?'<p role="status">Analyse voltooid voor de opgeslagen invoer.</p>':"";
  const previous=analysis?.eerdere_resultaten||[];
  const earlierResults=previous.length?`<details><summary>Eerdere resultaten in de runmap</summary>
    <ul>${previous.map(name=>`<li>${esc(name)}</li>`).join("")}</ul></details>`:"";
  const calculation=directory=>!hasUnsavedRunChanges() && analysis?.status==="voltooid" &&
    analysis.resultaten?.some(name=>name.startsWith(directory+"/"))?"Berekend":"Nog te berekenen";
  const scenarioStatus=scenarios.length?stepStatus("complete","Invoer compleet"):stepStatus("available","Beschikbaar");
  const modelChecks=currentModelChecks();
  const connectionErrors=done?[...waterwayLinks(run),...(modelChecks.water||[])]:[];
  const goalWarnings=modelChecks.sets||[];
  const waterStatus=!done?stepStatus("blocked",missingBasis)
    :connectionErrors.length?stepStatus("warning","Controleer koppelingen")
    :counts?stepStatus("complete","Invoer compleet"):stepStatus("available","Optioneel");
  const setsStatus=analysisBlock?stepStatus("blocked",analysisBlock)
    :goalWarnings.length||sets.some(set=>!scenarios.some(s=>s.code===set.scenario)||set.source==="puntenbestand"&&!set.path)?
      stepStatus("warning","Controleer de sets")
    :stepStatus(sets.length?"complete":"available",sets.length?"Invoer compleet":"Beschikbaar");
  const dischargeStatus=analysisBlock?stepStatus("blocked",analysisBlock)
    :enabledDischarge.some(s=>scenErrors(s).length)?stepStatus("warning","Controleer de belasting")
    :stepStatus(enabledDischarge.length?"complete":"available",enabledDischarge.length?"Invoer compleet":"Beschikbaar");
  $("body").innerHTML=`<div class="run-summary">
    ${run.reopenWarning?`<p class="box warn" role="status">${esc(run.reopenWarning)}</p>`:""}
    ${analysisNote}
    ${earlierResults}
    ${run.basisError?`<p class="box warn" role="status">${esc(run.basisError)}</p>`:""}
    ${run.status==="mislukt"?`<p class="box bad" role="status"><b>Run gestopt.</b> ${esc(run.error||"Bekijk het productielog in de runmap.")}</p>`:""}
    ${runStep("Afwateringseenheden",basisStatus,run.area.label,{step:"1",content:basisRows(run),calculation:basisCalculation})}
    ${runStep("Scenario’s",scenarioStatus,scenarioLabels,{view:"scenarios"})}
    ${runStep("Waterverdeling",waterStatus,counts,{
      step:"water",
      content:done?`${connectionErrors.length?`<p class="box warn">${esc(connectionErrors.join(" "))}</p>`:""}${row("Waterverdeling instellen",esc(counts||"Geen invoerpunten"),"points",false,wvChip(run))}`:`<p class="sub">${missingBasis}</p>`,
    })}
    ${runStep("Afwateringsgebieden",setsStatus,sets.length?upstreamSummary(run):"",{
      step:"3A",
      content:analysisBlock?`<p class="sub">${analysisBlock}</p>`:
        (goalWarnings.length?`<p class="box warn">${esc(goalWarnings.join(" "))}</p>`:"")+row("Sets instellen",esc(upstreamSummary(run)),"upstream"),
      calculation:sets.length&&!analysisBlock?calculation("afwateringsgebieden"):"",
    })}
    ${runStep("Stationaire afvoer",dischargeStatus,dischargeLabels,{
      step:"3B",
      content:analysisBlock?`<p class="sub">${analysisBlock}</p>`:dischargeChoices(run),
      calculation:enabledDischarge.length&&!analysisBlock?calculation("stationaire_afvoer"):"",
    })}
  </div>`;
  for(const button of $("body").querySelectorAll("[data-step]")){
    button.onclick=()=>expandStep(button.dataset.step);
  }
  for(const radio of $("body").querySelectorAll('[name="basis-mode"]')){
    radio.onchange=()=>ACT.basisMode(radio.value);
  }
  if(!analysisBlock)bindDischargeChoices(run);
  $("body").querySelectorAll(".run-summary .row .v").forEach(value=>{value.title=value.textContent;});
}
V.area=()=>{
  const a=S.run.area;
  $("body").innerHTML=`${screenHeader("area","Gebied",{back:"home"})}
  <label class="radio"><input type="radio" name="am" value="waterschap" ${a.mode==="waterschap"?"checked":""}><span><b>Waterschappen</b><br><span class="sub">Klik op de kaart of kies uit de lijst. Geselecteerd: ${esc(a.label)}</span></span></label>
  <label class="radio"><input type="radio" name="am" value="nl" ${a.mode==="nl"?"checked":""}><span><b>Heel Nederland</b><br><span class="sub">Lange rekentijd; reken eerst een waterschap door.</span></span></label>
  <label class="radio"><input type="radio" name="am" value="eigen" ${a.mode==="eigen"?"checked":""}><span><b>Eigen gebied</b><br><span class="sub">Teken op de kaart, geef een rechthoek op of kies een bestand.</span></span></label>
  ${a.mode==="waterschap"?authorityChoices(a.codes):""}
  ${a.mode==="eigen"?`<div style="margin:8px 0 0 26px">
   <div class="seg" style="margin-bottom:10px">${[["teken","Tekenen op de kaart"],["rechthoek","Rechthoek"],["bestand","Gebied uit bestand"]].map(([k,t])=>`<button class="${a.how===k?"on":""}" data-how="${k}">${t}</button>`).join("")}</div>
   ${a.how==="teken"?`<div class="box ${a.closed?"info":"warn"}" role="status">${drawingSaved(a)?`Opgeslagen in de runmap als <b>${esc(rasterName(a.file))}</b>.`:a.closed?`Polygoon gesloten met ${a.draw.length} hoekpunten. Klik op <b>Gereed</b> om het gebied te bevestigen.`:`${a.draw.length} ${a.draw.length===1?"hoekpunt":"hoekpunten"}. Klik op de kaart om punten toe te voegen. Sluit de polygoon via het eerste punt, een dubbelklik of de knop <b>Polygoon sluiten</b> bij het laatste hoekpunt. Sleep om de kaart te verschuiven en zoom met het muiswiel.`}</div>
      `:""}
   ${a.how==="rechthoek"?`<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px">${["xmin","ymin","xmax","ymax"].map(k=>`<div class="field" style="margin:0"><label class="l">${k.replace("min"," min").replace("max"," max").toUpperCase()}</label><input type="number" data-bnd="${k}" value="${a.bounds[k]}" style="width:100%"></div>`).join("")}</div>
      <div class="h" style="font-size:12.5px;color:var(--muted);margin-top:4px">RD New (EPSG:28992), in meters. ${(a.bounds.xmax>a.bounds.xmin&&a.bounds.ymax>a.bounds.ymin)?"Oppervlak "+Math.round((a.bounds.xmax-a.bounds.xmin)*(a.bounds.ymax-a.bounds.ymin)/1e6)+" km².":'<b style="color:var(--bad)">Max moet groter zijn dan min.</b>'}</div>`:""}
   ${a.how==="bestand"?`<div class="file"><code>${esc(a.file||"Geen bestand gekozen")}</code><button class="btn small" data-act="pickarea">Kiezen…</button></div>
      ${a.file?`<div class="field"><label class="l">Laag</label><select id="alay">${(a.layers||[a.layer]).map(l=>`<option ${a.layer===l?"selected":""}>${esc(l)}</option>`).join("")}</select><div class="h" style="font-size:12.5px;color:var(--muted)">Alleen polygoonlagen. Meerdere polygonen worden samengevoegd.</div></div>`:'<div class="h" style="font-size:12.5px;color:var(--muted);margin-top:4px">GeoPackage of GeoJSON met polygonen.</div>'}`:""}
  </div>`:""}`;
  $("body").querySelectorAll('[name=am]').forEach(i=>i.onchange=()=>{a.mode=i.value;areaLabel();render();});
  $("body").querySelectorAll('[data-bnd]').forEach(i=>i.onchange=()=>{a.bounds[i.dataset.bnd]=+i.value;areaLabel();render();});
  if($("alay")) $("alay").onchange=e=>{a.layer=e.target.value;refreshArea();};
  refreshArea();
  const ok=a.mode==="nl"||(a.mode==="waterschap"?a.codes.length:
    a.how==="teken"?a.closed:a.how==="bestand"?a.file:
      a.bounds.xmax>a.bounds.xmin&&a.bounds.ymax>a.bounds.ymin);
  foot("");
  topActions(`<button class="btn small primary" data-act="confirmarea" ${ok?"":"disabled"}>Gereed</button>`,ok?"":"Maak het gebied eerst af.");
};
function areaLabel(){const a=S.run.area;
  a.label=a.mode==="waterschap"?(authorityNames(a.codes)||"Kies een waterschap"):a.mode==="nl"?"Heel Nederland":
   a.how==="teken"?(a.closed?"Getekend gebied":"Eigen gebied (tekenen)"):a.how==="rechthoek"?"Rechthoek "+Math.round((a.bounds.xmax-a.bounds.xmin)/1000)+" × "+Math.round((a.bounds.ymax-a.bounds.ymin)/1000)+" km":(a.file?"Eigen gebied · "+rasterName(a.file):"Eigen gebied (geen bestand)");}
// schematische kaart (0–800 × 0–700) ↔ RD: x = 120000 + 100·px, y = 430000 − 100·py

V.network=()=>{
  const n=S.run.network;
  $("body").innerHTML=`${screenHeader("network","Waternetwerk",{back:"home"})}
  <label class="radio"><input type="radio" name="nw" value="gkw" ${n.source==="gkw"?"checked":""}><span><b>GKW en rijkswateren</b><br><span class="sub">Landelijke HyDAMO-levering, automatisch opgehaald.</span></span></label>
  <label class="radio"><input type="radio" name="nw" value="eigen" ${n.source==="eigen"?"checked":""}><span><b>Eigen HyDAMO-levering</b><br><span class="sub">Vervangt de GKW-objecten van dit waterschap.</span></span></label>
  <div class="field" ${n.source==="eigen"?"":"hidden"}><div class="file"><code>${esc(n.hydamo||"Geen bestand gekozen")}</code><button class="btn small" data-act="pickhydamo">Kiezen…</button></div>
  ${S.run.status==="mislukt"?'<div class="box bad">Dit bestand mist de categorie oppervlaktewater. Voeg die toe of kies GKW.</div>':'<div class="h">Bij kiezen controleert de Runmaker direct de verplichte lagen en velden.</div>'}</div>
  <h3>Extra afwateringsdoelen</h3>
  <div class="field">
    <div class="file"><code>${esc(n.extraGoals?.path||"Geen GeoPackage gekozen")}</code>
      <button class="btn small" data-act="pick-extra-goals">GeoPackage kiezen…</button>
      ${n.extraGoals?'<button class="btn small" data-act="clear-extra-goals">Verwijderen</button>':""}
    </div>
    ${n.extraGoals?`<div class="h">Puntenlaag ${esc(n.extraGoals.layer)}</div>`:""}
    <div class="h">Optioneel. Elk punt splitst de dichtstbijzijnde primaire waterloop binnen 2 m.</div>
  </div>`;
  $("body").querySelectorAll('[name=nw]').forEach(i=>i.onchange=()=>{n.source=i.value;render();});
  foot("");
};
V.brand=()=>{
  const b=S.run.brand;
  const layerRow=(l,i,own)=>`<tr${l.on?"":' style="opacity:.55"'}>
    <td><label><input type="checkbox" data-bon="${own?"o":"p"}${i}" ${l.on?"checked":""}> ${esc(own?l.layer+" · "+l.path.split("\\").pop():l.label)}</label>${own?"":`<div class="h" style="font-size:12px;color:var(--muted)">${l.note}</div>`}</td>
    <td style="white-space:nowrap"><input type="number" step="0.5" style="width:70px" data-bval="${own?"o":"p"}${i}" value="${l.value??""}"> m</td>
    <td><input type="number" min="0" max="9" style="width:52px" data-bprio="${own?"o":"p"}${i}" value="${l.prio??""}"></td>
    ${own?`<td><button class="btn small" data-bdel="${i}">✕</button></td>`:"<td></td>"}</tr>`;
  const groups=[["Basisregistratie (BGT)","bgt"],["TOP10NL","top10"],["OpenStreetMap","osm"]];
  const n=b.layers.filter(l=>l.on).length+b.own.filter(l=>l.on).length;
  $("body").innerHTML=`${screenHeader("brand","Extra waterlopen en duikers",{back:"home"})}
  <p class="sub">Brandlagen verlagen (negatief) of verhogen (positief) de hoogtekaart, zodat water de juiste route volgt. HyDAMO en rijkswateren gaan altijd voor; daarna wint de hoogste prioriteit.</p>
  <div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:6px">
    <button class="btn small" data-act="brandstd">Standaardset</button>
    <button class="btn small" data-act="brandnone">Alles uit</button>
  </div>
  <table class="pts">
   <tr><th>Openbare bron</th><th>Brandwaarde</th><th>Prioriteit</th><th></th></tr>
   ${groups.map(([g,k])=>`<tr><th colspan="4" style="padding-top:12px;color:var(--ink)">${g}</th></tr>`+b.layers.map((l,i)=>l.group===k?layerRow(l,i,false):"").join("")).join("")}
   <tr><th colspan="4" style="padding-top:12px;color:var(--ink)">Eigen lagen</th></tr>
   ${b.own.map((l,i)=>layerRow(l,i,true)).join("")||'<tr><td colspan="4" class="sub" style="font-size:13px">Geen eigen GeoPackage-lagen.</td></tr>'}
  </table>
  <button class="btn small" style="margin-top:8px" data-act="addownbrand">＋ Eigen laag uit GeoPackage…</button>
  <div class="field"><label class="l">Verlaging geïsoleerde HyDAMO-waterlopen (m)</label><input type="number" step="0.5" id="iso" value="${b.iso}"></div>
  `;
  $("iso").onchange=e=>{b.iso=+e.target.value;render();};
  foot("",
       n?`${n} lagen gekozen. Bronnen worden bij de run opgehaald.`:"Geen brandlagen: alleen HyDAMO en rijkswateren.");
};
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
V.settings=()=>{
  const s=S.run.settings;
  const terrain=defaults.options.afwateringseenheden.find(option=>option.flag==="ahn-version");
  $("body").innerHTML=`${screenHeader("settings","Bronnen en rekeninstellingen",{back:"home"})}
  <div class="field"><label class="l" for="drainage-ahn-version">Hoogtebron</label>
  <select id="drainage-ahn-version">${terrain.choices.map(value=>`<option value="${value}" ${value===s.ahn?"selected":""}>${drainageAhnLabel(value)}</option>`).join("")}</select>
  ${hlp("afwateringseenheden/#hoogtebron","Handleiding · Hoogtebron",true)}</div>
  <div class="field"><label class="l">Workers</label><input type="number" min="1" max="32" id="w" value="${s.workers}"><div class="h">Aantal tegels tegelijk. Meer workers vraagt meer geheugen.</div></div>
  <div class="field"><label><input type="checkbox" id="off" ${s.offline?"checked":""}> Offline werken</label><div class="h">Alleen bronnen uit de datastore gebruiken.</div></div>
  <div class="field"><label><input type="checkbox" id="ref" ${s.refresh?"checked":""}> Bronnen opnieuw ophalen</label></div>
  <div class="field"><label><input type="checkbox" id="dbg" ${s.debug?"checked":""}> Debug-informatie in het log</label></div>
  <details ${s.dem!=="min"||s.duiker!=="0.5"||Number(s.snapafstand??2)!==2||s.aansluit||s.complex!=="100"||s.rws||s.metRws||s.overige?"open":""}><summary style="cursor:pointer;font-weight:600;margin-top:16px">Geavanceerd ${hlp(SCREEN_HELP.settings,"Handleiding · Geavanceerde instellingen",true)}</summary>
  <div class="field"><label class="l">DEM-resampling ${hlp("afwateringseenheden-instellen/#dem-resampling-kiezen","Handleiding · DEM-resampling",true)}</label><select id="dem">${["min","average","nearest","bilinear","cubic","cubic_spline","lanczos","max","med","q1","q3"].map(v=>`<option ${v===s.dem?"selected":""}>${v}</option>`).join("")}</select><div class="h">Standaard min: smalle watergangen blijven zichtbaar in de grovere hoogtekaart.</div></div>
  <div class="field"><label class="l">Duikertolerantie (m)</label><input type="number" step="any" id="dk" value="${s.duiker}"><div class="h">Afstand waarbinnen een duiker aan een waterloop wordt gekoppeld. Standaard 0,5.</div></div>
  <div class="field"><label class="l" for="snapafstand">Waterlopen verbinden tot (m) ${hlp("afwateringseenheden-instellen/#waterlopen-verbinden","Handleiding · Waterlopen verbinden",true)}</label><input type="number" min="0" step="any" id="snapafstand" value="${esc(s.snapafstand??"2")}"><div class="h">Standaard 2 m. Kies 0 om het automatisch verbinden van vrije uiteinden uit te zetten. Verbindingen via kunstwerken blijven gelden.</div></div>
  <div class="field"><label class="l">Maximale aansluitlengte (m)</label><input type="number" id="al" value="${s.aansluit}" placeholder="geen maximum"></div>
  <div class="field"><label class="l">Maximale complexroute (m)</label><input type="number" id="cx" value="${s.complex}"><div class="h">Parallelle route met een eigen kunstwerk; 0 schakelt de controle uit. Standaard 100.</div></div>
  <div class="field"><label class="l">Rijkswateren-URL</label><input type="text" id="rws" value="${esc(s.rws)}" placeholder="standaardbron" style="width:100%"></div>
  ${S.run.area.mode==="waterschap"||s.metRws?`<div class="field"><label><input type="checkbox" id="metrws" ${s.metRws?"checked":""}> Rijkswateren meenemen in het rekennetwerk</label>
    ${S.run.area.mode!=="waterschap"?'<div class="h">Geldt alleen bij een gekozen waterschap.</div>':""}</div>`:""}
  ${S.run.area.mode==="waterschap"?`<div class="field"><label><input type="checkbox" id="ow" ${s.overige?"checked":""}> Ook afwateren naar waterlopen van andere waterschappen</label></div>`:""}
  </details>`;
  const bind=(id,k,f)=>$(id).onchange=e=>{s[k]=f(e.target);};
  bind("drainage-ahn-version","ahn",t=>t.value);
  bind("snapafstand","snapafstand",t=>t.value);
  bind("w","workers",t=>Math.max(1,+t.value||4));bind("off","offline",t=>t.checked);bind("ref","refresh",t=>t.checked);bind("dbg","debug",t=>t.checked);bind("dk","duiker",t=>t.value);bind("al","aansluit",t=>t.value);bind("dem","dem",t=>t.value);bind("cx","complex",t=>t.value);bind("rws","rws",t=>t.value.trim());if($("metrws"))bind("metrws","metRws",t=>t.checked);if($("ow"))bind("ow","overige",t=>t.checked);
  foot(`<button class="btn" data-act="resetsettings">Standaard herstellen</button>`);
};
function changePointKind(point,kind){
  if(!Object.hasOwn(KLASS,kind)||point.klass===kind)return;
  const next=kind==="inlaat"?"inlaten":"verdelen";
  for(const [scenario,cell] of Object.entries(point.vals)){
    if(["debiet","pct"].includes(pointRule(point,scenario)))cell.functie=next;
  }
  if(["verdelen","inlaten"].includes(point.functie))point.functie=next;
  point.klass=kind;
  point.rulesChanged=true;
  S.run.wvSaved=false;
  render();
}

function scenarioNameError(code){
  if(!code)return "Vul een scenarionaam in om de waarde op te slaan.";
  if(S.run.scenarios.some(s=>s.code===code))return "Deze scenarionaam bestaat al. Kies een andere naam of wis de invoer.";
  if(!/^[a-z][a-z0-9_]*$/.test(code)){
    return "Begin de scenarionaam met een kleine letter. Gebruik kleine letters, cijfers en underscores.";
  }
  if(["code","kunstwerktype","waterloop","functie","classificatie","eenheid","opmerkingen","bronfunctie",
    "aansluiting","van_waterloop","naar_waterloop","fid","geom","geometry"].includes(code)){
    return "Deze naam is al in gebruik als veldnaam. Kies een andere scenarionaam.";
  }
  const suffixes=["functie","eenheid","status","van_waterloop","naar_waterloop"];
  if(S.run.scenarios.some(s=>suffixes.some(suffix=>
    `${s.code}_${suffix}`===code||`${code}_${suffix}`===s.code))){
    return "Deze naam botst met een veld van een ander scenario.";
  }
  return "";
}


function markWaterverdelingDirty(){
  S.run.wvSaved=false;
  refreshWaterverdelingNote();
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
    if(set.scenario===old)set.scenario=name;
  }
  if(S.scen===old)S.scen=name;
  if(S.mapScen===old)S.mapScen=name;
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
  const t=g.ins.includes(p.code)?"verdeeld":ruleLabel(groupRule(g,s,p.code));return `<a href="#" data-grpsel="${g.id}" data-scenario="${esc(s)}" class="lk" title="${g.ins.includes(p.code)?"Het water van dit punt wordt verdeeld over "+esc(g.outs.join(", ")):"Krijgt water van "+esc(g.ins.join(", "))} (verdeelpunt ${esc(g.name)})">◆ ${esc(t)}</a>`;}
const detachedConnections=new WeakMap();
const deleteGroupButton=`<button id="vp-delete-group" class="vp-link vp-delete-group" type="button" data-act="delgroup"
  aria-label="Verdeelpunt verwijderen" title="Verdeelpunt verwijderen">
  <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
    <path d="M4 7h16M9 7V4h6v3m3 0-1 13H7L6 7m4 4v5m4-5v5"/>
  </svg></button>`;

V.groups=()=>{
  const g=S.run.groups.find(item=>item.id===S.group);
  if(!g){
    go("points");
    return;
  }
  const hasTable=g.spot!==false&&ruleScenarios(S.run).length;
  const detached=detachedConnections.get(g);
  $("body").innerHTML=`<div id="attribute-group">
      <div class="screen-heading vp-heading">
        <button type="button" class="back" data-go="points" aria-label="Terug naar Waterverdeling" title="Terug naar Waterverdeling">‹</button>
        <h2>${esc(g.name)}</h2>
        <button type="button" class="vp-link" id="vp-rename" title="Naam wijzigen" aria-label="Naam wijzigen">✎</button>
        ${screenHelp("groups","Verdeelpunt")}${deleteGroupButton}
      </div>
      ${detached?`<div class="vp-undo"><span role="status">${esc(detached.name)} is losgekoppeld.</span>
        <button type="button" class="vp-link" id="vp-undo">Ongedaan maken</button></div>`:""}
      ${hasTable?distributionOverview(g):groupSetup(g)}
    </div>`;
  $("vp-rename").onclick=()=>renameGroup(g);
  if(detached){
    $("vp-undo").onclick=()=>restoreConnection(g,detached);
  }
  if(hasTable){
    bindDistributionOverview(g);
  }else{
    bindFirstScenario();
  }
  waterverdelingFooter("points","Klaar");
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
  form.innerHTML=`<input type="text" id="vp-name" aria-label="Naam verdeelpunt" value="${esc(g.name)}"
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
function connectionRow(g,code,cells){
  const selected=S.destination===code, name=connectionName(g,code), source=g.ins.includes(code);
  const point=pointWithCode(code);
  const external=externalDestination(g,code);
  const accessibleName=external?.label||name;
  const tag=external?`<button class="vp-link vp-tag" data-destination="${esc(code)}"
    aria-label="Wijzig soort, naam of plek van ${esc(accessibleName)}">▾</button>`:"";
  const endpoint=point&&!external
    ?`<input type="text" class="vp-connection vp-connection-name" aria-label="Naam aansluiting ${esc(code)}" title="${esc(name)}" value="${esc(name)}">
      ${point.aansl==="te beoordelen"?'<button type="button" class="vp-include btn small">Toch meenemen</button>':""}`
    :`<button type="button" class="vp-link vp-connection" aria-pressed="${selected}" title="${esc(name)}">${esc(name)}</button>${tag}`;
  const groupCell=`<td class="vp-route-group" title="${esc(g.name)}">${esc(g.name)}</td>`;
  const pointCell=`<th scope="row" class="vp-route-point">${endpoint}</th>`;
  return `<tr data-connection="${esc(code)}" data-group-side="${source?"in":"out"}" class="${selected?"vp-selected":""}${source?" vp-source":""}">
    ${source?pointCell+groupCell:groupCell+pointCell}
    <td class="vp-function">${source?"Inlaat":"Uitlaat"}</td>${cells}
    <td class="vp-remove-cell"><button type="button" class="vp-link vp-remove-connection"
      data-gdel="${esc(code)}" aria-label="${esc(accessibleName)} uit de ${source?"inlaten":"uitlaten"} verwijderen" title="Loskoppelen">×</button></td></tr>`;
}
function groupCell(g,code,scenario,side){
  const priorityCell=`<td class="vp-priority-col" data-priority-scenario="${esc(scenario)}"
    ${showPriorityColumn(g,scenario)?"":"hidden"}>`;
  const emptyPriority=priorityCell+"</td>";
  if(!g.rules[scenario]?.active)return '<td class="vp-inactive"></td>'+emptyPriority;
  if(skipped(g,scenario,code))return '<td class="vp-number vp-muted">Eigen regel</td>'+emptyPriority;
  const rule=groupRule(g,scenario,code,side);
  if(side==="r"&&rule.default)return '<td class="vp-number" title="Krijgt al het water">Alles</td>'+emptyPriority;
  const label=esc(connectionName(g,code)+", "+scenario);
  const number=GROUP_RULES.some(([kind])=>kind===rule.regel);
  const priority=competingDebits(g,scenario,code,rule,side);
  const error=distributionRuleError(rule);
  const choices={"%":"%","m3/s":"m³/s vast",max:"m³/s max"};
  return `<td class="vp-number" data-vp-cell data-scenario="${esc(scenario)}" data-connection-code="${esc(code)}" data-rule-side="${side}">
    <div class="vp-rule-fields">
      <input class="vp-value" type="text" inputmode="decimal" aria-label="Waarde ${label}" value="${rule.v==null?"":esc(nl(rule.v))}" ${number?"":"hidden"}>
      <select class="vp-rule-kind" aria-label="Regel ${label}">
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
    aria-label="${esc(scenario)}: verdeelpunt gebruiken"><span title="${esc(scenario)}">${esc(scenario)}</span></label>`;
}
function showPriorityColumn(g,scenario){
  return g.rules[scenario]?.active&&groupDestinations(g,scenario).some(code=>
    competingDebits(g,scenario,code,groupRule(g,scenario,code)));
}
function groupTableHeader(scenarios,g){
  return `<thead><tr><th scope="col" class="vp-route-column">Van</th><th scope="col" class="vp-route-column">Naar</th><th scope="col" class="vp-function">Functie</th>${scenarios.map(s=>
    `<th scope="col" class="${g.rules[s.code].active?"":"vp-off-heading"}">${groupScenarioToggle(g,s.code)}</th>
    <th scope="col" class="vp-priority-col" data-priority-scenario="${esc(s.code)}" ${showPriorityColumn(g,s.code)?"":"hidden"}>Volgorde</th>`
  ).join("")}<th scope="col" class="vp-remove-cell" aria-label="Loskoppelen"></th></tr></thead>`;
}
function distributionOverview(g){
  const scenarios=ruleScenarios(S.run);
  const rows=[...g.ins,...g.outs].map(code=>{
    const side=g.ins.includes(code)?"in":"r";
    return connectionRow(g,code,scenarios.map(s=>groupCell(g,code,s.code,side)).join(""));
  });
  return `<div class="vp-overview" style="--vp-scenarios:${scenarios.length};--vp-priorities:${scenarios.filter(s=>showPriorityColumn(g,s.code)).length}">
    <div class="vp-placement" role="group" aria-labelledby="placement-title">
      ${placementLabel()}
      ${groupPickButton("in","＋ Inlaat")}
      ${groupPickButton("out","＋ Uitlaat")}
    </div><div class="vp-table-scroll">
    <table class="vp-table" aria-label="Verdeelregels">
      ${groupTableHeader(scenarios,g)}
      <tbody>${rows.join("")||`<tr><td class="vp-empty" colspan="${scenarios.length+4}">Nog geen inlaten of uitlaten.</td></tr>`}</tbody>
    </table></div>
    <div id="vp-validation" aria-live="polite">${distributionValidation(g)}</div>
    ${g.ins.length&&g.outs.length?distributionExampleDetails(g,scenarios):""}</div>`;
}
function distributionValidation(g){
  if(!g.ins.length||!g.outs.length)return "";
  const issues=[], connections=[...g.ins,...g.outs];
  let invalidCells=false;
  for(const {code} of ruleScenarios(S.run)){
    for(const error of groupErrors(g,code)){
      if(connections.some(point=>error.startsWith(point+": ")))invalidCells=true;
      else issues.push(esc(code+": "+error));
    }
  }
  if(issues.length)return `<div class="box bad vp-issues">${issues.join("<br>")}</div>`;
  return invalidCells?'<span class="vp-bad">Controleer de gemarkeerde waarden.</span>':"<span class='vp-ok'>✓ Klopt in alle scenario's</span>";
}
function exampleScenario(g){
  return ruleScenarios(S.run).some(({code})=>code===S.vpExampleScenario)
    ?S.vpExampleScenario:groupBalanceScenario(g);
}
function distributionExampleDiagram(g,scenario){
  const result=distributionExample(g,scenario);
  if(!result){
    return '<p class="sub">Het verdeelpunt staat uit in dit scenario.</p>';
  }
  const arrow='<span class="vp-flow-arrow" aria-hidden="true"></span>';
  const branch=(label,value,side)=>`<li class="vp-flow-branch">
    ${side==="out"?arrow:""}
    <span class="vp-flow-card"><span>${esc(label)}</span><strong>${exampleValue(value)}</strong></span>
    ${side==="in"?arrow:""}
  </li>`;
  return `<div class="vp-flow-diagram" role="group" aria-label="Rekenvoorbeeld voor ${esc(scenario)}">
    <ul class="vp-flow-list vp-flow-in" aria-label="Via inlaten">
      ${g.ins.map(code=>branch(connectionName(g,code),result.admitted.get(code),"in")).join("")}
    </ul>
    <div class="vp-flow-hub" data-example-result>
      <span>${esc(g.name)}</span><strong>${exampleValue(result.supply)}</strong><small>Te verdelen na de inlaten</small>
    </div>
    <ul class="vp-flow-list vp-flow-out" aria-label="Via uitlaten">
      ${g.outs.map(code=>branch(connectionName(g,code),result.out.get(code)??0,"out")).join("")}
    </ul>
  </div>
  ${result.beforeInlets-result.supply>1e-9||result.left>1e-9?`<ul class="vp-flow-balance">
    ${result.beforeInlets-result.supply>1e-9?`<li>Gaat niet naar het verdeelpunt <strong>${exampleValue(result.beforeInlets-result.supply)}</strong></li>`:""}
    ${result.left>1e-9?`<li>Onverdeeld <strong>${exampleValue(result.left)}</strong></li>`:""}
  </ul>`:""}`;
}
function distributionExampleDetails(g,scenarios){
  const scenario=exampleScenario(g);
  return `<details id="vp-example" ${S.vpExampleOpen?"open":""}>
    <summary>Bekijk rekenvoorbeeld</summary>
    ${scenarios.length>1?`<label class="vp-example-scenario">Scenario
      <select id="vp-example-scenario" aria-label="Scenario">${scenarios.map(({code})=>`<option value="${esc(code)}" ${code===scenario?"selected":""}>${esc(code)}</option>`).join("")}</select></label>`:""}
    <fieldset class="vp-example-inlets">
      <legend>Beschikbaar vóór de inlaten</legend>
      ${g.ins.map(code=>`<label class="vp-supply" data-example-code="${esc(code)}"><span>${esc(connectionName(g,code))}</span>
        <input type="number" min="0" step="any" data-example-inlet="${esc(code)}" value="${exampleAvailable(g,code)}"> m³/s</label>`).join("")}
    </fieldset>
    <div id="vp-example-diagram">${distributionExampleDiagram(g,scenario)}</div>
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
      pointWithCode(code).aansl="";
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
  if(first&&/^Verdeelpunt \d+$/.test(g.name))g.name=label?"Verdeling bij "+label:g.name;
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
  if(duplicate){drawMap();toast("Deze bestemming staat al in het verdeelpunt of gebruikt een bestaande puntcode.");return;}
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
    toast("Deze aansluiting zit al in het verdeelpunt.");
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
    [["Annuleren",""],["Verdeelpunt gebruiken","primary",()=>{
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
V.scenarios=()=>{
  const r=S.run;
  const builtIn=new Set(standardScenarios().map(s=>s.code));
  $("body").innerHTML=`${screenHeader("scenarios","Scenario’s",{back:"home"})}
  ${r.scenarios.map((s,i)=>{
    const fixed=builtIn.has(s.code), label=esc(scenarioLabel(s.code)), blocked=needsInlet(r,s.code);
    return `<div class="field">
      <label class="checkrow">
        <input type="checkbox" data-available="${i}" aria-label="${label} beschikbaar"
          ${s.available&&!blocked?"checked":""} ${blocked?"disabled":""}>
        ${label}
      </label>
      ${blocked?'<p class="sub">Voeg een inlaat toe in Waterverdeling.</p>':""}
      ${fixed?"":`<input type="text" data-sc="${i}" value="${esc(s.code)}" aria-label="Naam ${label}">
        <button class="btn small" data-remove-scenario="${i}" aria-label="Scenario ${label} verwijderen">Verwijderen</button>`}
    </div>`;
  }).join("")}
  <button class="btn small" data-act="addscen">Scenario toevoegen</button>`;
  const B=$("body");
  B.querySelectorAll("[data-remove-scenario]").forEach(button=>button.onclick=()=>removeScenario(r.scenarios[+button.dataset.removeScenario]));
  foot("");
};
function dischargeChoices(r){
  const d=r.discharge;
  const scenarios=availableScenarios(r);
  return `${scenarios.map(s=>{
    const i=r.scenarios.indexOf(s), label=esc(scenarioLabel(s.code));
    const constant=s.load.type==="vast", errors=scenErrors(s);
    return `<fieldset class="field">
      <label class="checkrow"><input type="checkbox" data-calc="${i}" ${s.calc?"checked":""}> Bereken ${label}</label>
      <label>Belasting <select data-load="${i}" aria-label="Belasting voor ${label}">
        <option value="vast" ${constant?"selected":""}>Vaste waarde</option>
        <option value="kaart" ${constant?"":"selected"}>Eigen GeoTIFF</option>
      </select></label>
      ${constant?`<label>mm/dag <input type="number" step="any" min="0"
        data-qmmd="${i}" value="${s.load.mmd??""}" aria-label="mm/dag voor ${label}"></label>`:
        `<button class="btn small" data-qfile="${i}">${s.load.file?esc(rasterName(s.load.file)):"GeoTIFF kiezen…"}</button>
         <label>Rasterfactor (%) <input type="number" step="any" min="0"
           data-qfac="${i}" value="${s.factor??""}" aria-label="Rasterfactor voor ${label}"></label>`}
      ${errors.length?`<p class="sub" role="status">${esc(errors.join(" "))}</p>`:""}
    </fieldset>`;
  }).join("")}
  <details ${!scenarios.length?"open":""}><summary style="cursor:pointer;font-weight:600">Meer opties</summary>
   <div class="field"><label><input type="checkbox" id="shortestLoop" ${d.shortestLoopRoute!==false?"checked":""}> Bij een onbesliste lus de kortste route gebruiken</label></div>
   <div class="field"><label><input type="checkbox" id="da" ${d.accept?"checked":""}> Waarschuwingen vooraf accepteren</label><div class="h">Uit: het script vraagt bij een waarschuwing om bevestiging.</div></div>
  </details>`;

}
function bindDischargeChoices(r){
  const B=$("step-3B"), d=r.discharge;
  $("shortestLoop").onchange=e=>d.shortestLoopRoute=e.target.checked;
  B.querySelectorAll("[data-qfile]").forEach(b=>b.onclick=()=>pickRaster(r.scenarios[+b.dataset.qfile]));
  $("da").onchange=e=>d.accept=e.target.checked;
}
function removeScenario(scenario){
  const r=S.run, code=scenario.code;
  const points=[...r.points,...(removedPoints.get(r)||[]).map(item=>item.point)];
  const count=points.filter(p=>Object.hasOwn(p.vals,code)).length+r.groups.filter(g=>Object.hasOwn(g.rules,code)).length;
  dialog(`<h2>Scenario ${esc(code)} verwijderen?</h2><p>Ook de regels van dit scenario bij ${count} punten en verdeelpunten gaan weg. Kies Opslaan als… om de wijziging vast te leggen.</p>`,[
    ["Annuleren",""],["Verwijderen","primary",()=>{
      r.scenarios=r.scenarios.filter(s=>s!==scenario);
      for(const point of points)delete point.vals[code];
      for(const group of r.groups){delete group.rules[code];if(group.skip)delete group.skip[code];}
      if(r.analyses.scenario===code)r.analyses.scenario=null;
      for(const set of r.analyses.sets||[]){
        if(set.scenario===code)set.scenario=null;
      }
      if(S.mapScen===code)S.mapScen=null;
      if(S.scen===code)S.scen=null;
      if(S.balanceScen===code)S.balanceScen=null;
      if(r.source||count)r.wvSaved=false;
      render();
    }]
  ]);
}

function suggestSetName(set, sets, preferred=null){
  const source=set?.source==="alle-stuwen"?"alle_stuwen":set?.path?rasterName(set.path).replace(/\.gpkg$/i,""):"punten";
  const base=(preferred||[source,set.scenario].filter(Boolean).join("-"))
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
function renderAreaSet(set, index, scenarios){
  const hasScenario=scenarios.some(s=>s.code===set.scenario);
  return `<fieldset data-area-set="${index}"><legend>${esc(set.name||"Set")}</legend>
    <label class="field">Setnaam<input data-set-name value="${esc(set.name)}" maxlength="100"></label>
    <label class="field">Scenario
      <select data-set-scenario aria-label="Scenario">
        <option value="" ${hasScenario?"":"selected"}>${set.scenario&&!hasScenario?esc(scenarioLabel(set.scenario))+" is niet beschikbaar":"Kies een scenario"}</option>
        ${scenarios.map(s=>`<option value="${esc(s.code)}" ${set.scenario===s.code?"selected":""}>${esc(scenarioLabel(s.code))}</option>`).join("")}
      </select>
    </label>
    <label class="field">Afwateringsdoelen
      <select data-set-source>
        <optgroup label="Kunstwerken"><option value="alle-stuwen" ${set.source==="alle-stuwen"?"selected":""}>Alle stuwen</option></optgroup>
        <option value="puntenbestand" ${set.source==="puntenbestand"?"selected":""}>Punten uit een GeoPackage</option>
      </select>
    </label>
    ${set.source==="puntenbestand"?`
      ${set.path?`<p class="sub">${esc(set.path)} · ${esc(set.layer||"")}</p>`:""}
      <button type="button" class="btn small" data-set-file>GeoPackage kiezen…</button>`:""}
    <details><summary>Extra kaartlagen in GeoPackage</summary>
      <label class="field"><input type="checkbox" data-set-lines ${set.withLines?"checked":""}> Bijdragende waterlopen</label>
      <label class="field"><input type="checkbox" data-set-parts ${set.withSub?"checked":""}> Afwateringseenheden per doel</label>
    </details>
    <button type="button" class="btn small" data-set-copy>Dupliceren</button>
    <button type="button" class="btn small" data-set-remove>Verwijderen</button>
  </fieldset>`;
}
V.upstream=()=>{
  const run=S.run, sets=run.analyses.sets??=[], scenarios=availableScenarios(run);
  const body=$("body");
  body.innerHTML=`${screenHeader("upstream","Afwateringsgebieden",{back:"home"})}
    ${run.analyses.legacyGoals?'<p class="box warn" role="status">Oude kaartpunten kunnen niet worden gebruikt. Maak een set met een puntenlaag uit een GeoPackage.</p>':""}
    ${sets.map((set,index)=>renderAreaSet(set,index,scenarios)).join("")}
    <button type="button" class="btn small" id="add-area-set">Set toevoegen</button>`;
  $("add-area-set").onclick=()=>{
    const scenario=availableScenarios(run).some(s=>s.code==="alles_open")?"alles_open":null;
    const set={scenario,source:"alle-stuwen",withLines:false,withSub:false,id:newRunId()};
    set.name=suggestSetName(set,sets);
    sets.push(set);
    S.areaSet=set;
    render();
  };
  body.querySelectorAll("[data-area-set]").forEach((section,index)=>{
    const set=sets[index];
    section.addEventListener("focusin",()=>{if(S.areaSet!==set)showAreaSetOnMap(set);});
    section.querySelector("[data-set-name]").oninput=e=>{
      set.name=e.target.value.trim();
      section.querySelector("legend").textContent=set.name||"Set";
    };
    section.querySelector("[data-set-scenario]").onchange=e=>
      changeAreaSet(set,{scenario:e.target.value||null},sets);
    section.querySelector("[data-set-source]").onchange=e=>changeAreaSet(set,{source:e.target.value},sets);
    const file=section.querySelector("[data-set-file]");
    if(file)file.onclick=()=>pickAreaSetSource(run,set);
    section.querySelector("[data-set-lines]").onchange=e=>{set.withLines=e.target.checked;};
    section.querySelector("[data-set-parts]").onchange=e=>{set.withSub=e.target.checked;};
    section.querySelector("[data-set-copy]").onclick=()=>{
      sets.splice(index+1,0,{...set,id:newRunId(),name:suggestSetName(null,sets,set.name||"set")});
      render();
    };
    section.querySelector("[data-set-remove]").onclick=()=>{sets.splice(index,1);render();};
  });
  showAreaSetOnMap(sets.includes(S.areaSet)?S.areaSet:sets[0]);
  foot("");
};
// ---------- acties ----------
function newRunId(){
  return "run-"+(crypto.randomUUID?.()||Date.now()+"-"+Math.random().toString(36).slice(2));
}
const ACT={
  new:()=>{
    S.run=freshRun("new");
    S.run.name=newRunId();
    S.run.label="";
    S.createdAt=new Date().toISOString();
    areaLabel();S.ifExists="hervatten";go("home");
  },

  script:()=>go("script"),

  drawundo:()=>{const a=S.run.area;if(a.closed)a.closed=false;else a.draw.pop();a.saved=false;areaLabel();render();},

  drawclose:()=>{S.run.area.closed=true;areaLabel();render();},
  drawclear:()=>{const a=S.run.area;a.draw=[];a.closed=false;a.saved=false;areaLabel();render();},


  brandstd:()=>{const b=S.run.brand;b.layers=brandDefaults();render();},
  brandnone:()=>{const b=S.run.brand;b.layers.forEach(l=>l.on=false);b.own.forEach(l=>l.on=false);render();},





  delgroup:()=>{const r=S.run;if(!confirm("Dit verdeelpunt verwijderen?"))return;r.groups=r.groups.filter(g=>g.id!==S.group);S.group=null;r.wvSaved=false;go("points");},

  pickcancel:()=>{if(S.exitPick){S.exitPick=null;render();return;}if(S.linkStep){ACT.linkstop();return;}S.placing=null;S.pickWl=null;S.pickFor=null;render();},
  linkstop:()=>{M.pop=null;S.linkStep=null;render();},
  addscen:()=>{const r=S.run;let number=r.scenarios.length+1,n;do{n="scenario"+number++;}while(r.scenarios.some(s=>s.code===n));addRunScenario(n);render();},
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
  if((x=c("[data-go]"))&&!x.disabled){e.preventDefault();go(x.dataset.go);return;}
  if((x=c("[data-act]"))&&!x.disabled){e.preventDefault();ACT[x.dataset.act]();return;}
  if((x=c("[data-how]"))){S.run.area.how=x.dataset.how;areaLabel();render();return;}
  if((x=c("[data-place]"))){M.pop=null;S.placing=S.placing===x.dataset.place?null:x.dataset.place;S.linkStep=null;render();return;}
  if(c("input,select,textarea,label")&&(c("tr[data-sel]")||c("tr[data-grpsel]")))return;
  if((x=c("[data-sel]"))&&!c("[data-grpsel]")){e.preventDefault();openPoint(x.dataset.sel,true);return;}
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
    if(t.checked)S.mapScen=sc("calc").code;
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
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&(M.pop?.candidate||M.pop?.exit)){M.pop=null;drawMap();e.stopImmediatePropagation();return;}if(e.key==="Escape"&&S.exitPick){S.exitPick=null;render();e.stopImmediatePropagation();return;}},true);
document.addEventListener("keydown",e=>{if(e.key==="Escape"&&(S.placing||S.pickFor||S.pickWl||S.newKind||S.linkStep)){S.placing=null;S.pickFor=null;S.pickWl=null;S.newKind=null;if(S.linkStep){const g=S.run.groups.find(x=>x.id===S.group);S.linkStep=g&&g.outs.length?null:S.linkStep;}render();}});
document.addEventListener("keydown",e=>{if(/INPUT|SELECT|TEXTAREA/.test(e.target.tagName))return;if(e.key==="+"||e.key==="=")zoomAt(M.z+0.5,M.w/2,M.h/2);if(e.key==="-")zoomAt(M.z-0.5,M.w/2,M.h/2);});
document.addEventListener("click",e=>{const k=e.target.closest("[data-newkind]");if(k){M.pop=null;S.newKind=S.newKind===k.dataset.newkind?null:k.dataset.newkind;render();}});
document.addEventListener("click",e=>{const b=e.target.closest("[data-linkstep]");if(b&&!b.disabled){S.linkStep=b.dataset.linkstep;S.pickWl=null;$("lyPts").checked=true;if(["in","out"].includes(S.linkStep))$("lyLines").checked=true;M.pop=null;render();}});
document.addEventListener("click",e=>{const b=e.target.closest("[data-pickwl]");if(!b)return;S.pickWl=S.pickWl===b.dataset.pickwl?null:b.dataset.pickwl;render();});
$("map-scenario").onchange=e=>{S.mapScen=e.target.value||null;drawMap();};
["lyLines","lyDirection","lyWorks","lyPts"].forEach(id=>$(id).onchange=drawMap);
function ensureRules(r){
  for(const g of r.groups)for(const scenario of r.scenarios){
    if(!Object.hasOwn(g.rules,scenario.code))g.rules[scenario.code]={active:false,r:{}};
    const rules=g.rules[scenario.code];
    rules.r??={};
  }
}
function updateMapScenario(){
  const mapScenario=$("map-scenario");
  const discharge=S.view==="home"&&S.step==="3B";
  const scenarios=!S.run?[]:discharge?availableScenarios(S.run):ruleScenarios(S.run);
  if((discharge||editingGroup())&&!scenarios.some(s=>s.code===S.mapScen))S.mapScen=null;
  mapScenario.parentElement.hidden=!(discharge||editingGroup())||!scenarios.length;
  mapScenario.innerHTML='<option value="">Geen scenario</option>'+scenarios.map(s=>`<option value="${esc(s.code)}">${esc(scenarioLabel(s.code))}</option>`).join("");
  mapScenario.value=S.mapScen||"";
}
function render(){
  const grouped=Boolean(editingGroup());
  const listScroll=$("distribution-list")?.scrollTop;
  const rulesScroll=$("body").querySelector(".vp-table-scroll")?.scrollLeft??0;
  const layout=$("panel").parentElement;
  layout.classList.toggle("group-layout",grouped);
  layout.classList.toggle("distribution-layout",S.view==="points");
  updateMapScenario();
  if(S.run)ensureRules(S.run);
  topActions("");
  (V[S.view]||V.home)();
  updateRunToolbar(S.run);
  updateDrawingActions();
  const ruleTable=$("body").querySelector(".vp-table-scroll");
  if(ruleTable){
    ruleTable.scrollLeft=rulesScroll;
  }
  if(listScroll!=null&&$("distribution-list"))$("distribution-list").scrollTop=listScroll;
  drawMap();
}
