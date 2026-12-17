// Tabelweergave en selectie blijven lokaal. De run bewaart alleen de invoer.
const tableStates = new WeakMap();
const migrationMessages = new WeakMap();
function migrateSupplyPoints(run){
  let converted=0,starts=0;
  const mixed=[];
  migrationMessages.delete(run);
  for(const point of run.points){
    if(point.aansl==="te beoordelen"){point.aansl="";}
    for(const [code,cell] of Object.entries(point.vals)){
      if(cell.status!=="te beoordelen"){continue;}
      point.bronnotities??={};
      point.bronnotities[code]=cell.reden||point.bronnotities[code]||"";
      cell.status="";
    }
    if(point.anker||point.klass==="lozing"){
      continue;
    }
    const cells=Object.values(point.vals);
    const external=cell=>["externe aanvoer","rwzi"].includes((cell.functie||point.functie||"").toLowerCase());
    const active=cells.filter(cell=>cell.v!=null||cell.status);
    if(!active.some(external)&&!(external({})&&!active.length)){
      continue;
    }
    // Bij gemengde oude regels blijft iedere scenariowaarde ongewijzigd.
    if(active.some(cell=>!external(cell))){
      mixed.push(point.code);
      continue;
    }
    const begin=point.aansl==="begin"&&point.klass==="inlaat"&&point.bronfunctie?.toLowerCase()!=="rwzi";
    if(!begin){
      point.bronclassificatie=point.klass;
    }
    point.klass=begin?"inlaat":"lozing";
    point.functie=begin?"aanvullen":"externe aanvoer";
    point.eenheid="m3/s";
    for(const cell of cells){
      if(cell.status==="dicht"&&begin){
        cell.functie="inlaten";
      }else{
        cell.functie=point.functie;
      }
      cell.eenheid="m3/s";
    }
    point.rulesChanged=true;
    if(begin){starts++;}else{converted++;}
  }
  const notes=[];
  if(converted){
    notes.push((converted===1?"1 punt met m³/s extern is":converted+" punten met m³/s extern zijn")+" omgezet naar Lozing. Kies voor een totaal m³/s altijd.");
  }
  if(starts){
    notes.push("Inlaten aan het begin van een waterloop gebruiken m³/s altijd ("+starts+").");
  }
  if(mixed.length){
    notes.push("Controleer verschillende functies per scenario bij "+mixed.join(", ")+". De regels zijn behouden.");
  }
  if(notes.length){
    migrationMessages.set(run,notes.join(" "));
  }
  if(converted||starts){
    run.wvSaved=false;
  }
}

function W() {
  const r=S.run;
  if(!tableStates.has(r))tableStates.set(r,{
    sel:[], tab:"pt", q:"", filter:"", edit:false, sort:["code",1], cols:{status:true},
  });
  const w=tableStates.get(r);
  w.pts=r.points;
  w.regels=r.groups;
  w.menu=S.waterMenu;
  return w;
}
  const TYPE = {inlaat: 'Inlaat', doorlaat: 'Doorlaat', uitlaat: 'Uitlaat', lozing: 'Lozing', anker: 'Ankerpunt'};
  const TDESC = {inlaat: 'water komt via dit kunstwerk binnen', doorlaat: 'water stroomt door naar een andere waterloop', uitlaat: 'water stroomt hier het gebied uit', lozing: 'water komt hier bij, bovenop wat er al stroomt (rwzi, overstort)'};
  // regels zoals in de Runmaker; dicht = waarde 0
  const KINDS=Object.keys(KLASS);
  const PLURAL={inlaat:"inlaten",doorlaat:"doorlaten",uitlaat:"uitlaten",lozing:"lozingen"};
  const RULES=[["","open"],["pct","%"],["max","m³/s max"],["debiet","m³/s gevraagd"],["altijd","m³/s altijd"],["extern","m³/s erbij"],["dicht","dicht"]];
  function rulesFor(kind,existing){
    if(kind==="lozing"){
      return RULES.filter(([key])=>key==="extern"||key==="dicht");
    }
    return RULES.filter(([key])=>(key!=="extern"||existing==="extern")&&(kind!=="uitlaat"||key!=="altijd"));
  }
  const IC = {
    plus: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
    folder: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/></svg>',
    pen: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>',
    cols: '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16M15 4v16"/></svg>',
    pin: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M19 9c0 5-7 12-7 12S5 14 5 9a7 7 0 1 1 14 0Z"/><circle cx="12" cy="9" r="2.2"/></svg>',
    target: '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="7"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/></svg>',
    down: (w = 18) => `<svg viewBox="0 0 24 24" width="${w}" height="${w}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>`,
  };
const rl = r => RULES.find(([k])=>k===r)?.[1]||"";
const wScen = () => ruleScenarios(S.run).map(s=>[s.code,scenarioLabel(s.code)]);
const pointReviews=new WeakMap();
function pointState(point){
  if(point.uit)return {status:"uit"};
  const review=pointReviews.get(S.run);
  if(review?.pending||review?.error)return {status:"…"};
  const states=Object.entries(review?.results||{}).filter(([,rows])=>rows[point.code])
    .map(([code,rows])=>({...rows[point.code],scenario:code}));
  const missing=states.find(s=>s.status==="kies waterloop")||states.find(s=>s.status==="geen waterloop");
  if(missing)return missing;
  if(states.some(s=>s.issue)){
    const reasons=new Map();
    for(const state of states){
      if(!state.issue)continue;
      for(const reason of state.reasons||[state.issue]){
        if(!reasons.has(reason))reasons.set(reason,new Set());
        reasons.get(reason).add(scenarioLabel(state.scenario));
      }
    }
    const grouped=new Map();
    for(const [reason,scenarios] of reasons){
      const label=[...scenarios].join(", ");
      grouped.set(label,[...(grouped.get(label)||[]),reason]);
    }
    const reden=[...grouped].map(([label,notes])=>label+" · "+notes.join(" ")).join("\n");
    return {status:"regelprobleem",reden};
  }
  return {status:"telt mee"};
}
function ruleProblem(point,code){
  if(point.uit)return "";
  const results=pointReviews.get(S.run)?.results;
  return results?.[code]?.[point.code]?.issue||"";
}
function pointNeedsReview(point){
  if(point.anker||point.uit)return false;
  return ["kies waterloop","geen waterloop","regelprobleem"].includes(pointState(point).status);
}
function sourceNote(point){
  const notes=new Map();
  for(const [code,reason] of Object.entries(point.bronnotities||{})){
    const text=reason||"Geen reden opgegeven.";
    notes.set(text,[...(notes.get(text)||[]),scenarioLabel(code)]);
  }
  if(!notes.size)return "";
  const summary=[...notes].map(([text,labels])=>labels.join(", ")+" · "+text).join("\n");
  return ' <span class="source-note" tabindex="0" title="'+esc("Bronnotitie ‘te beoordelen’\n"+summary+"\nDit telt niet als fout.")+'">ⓘ</span>';
}
const nRev=()=>W().pts.filter(pointNeedsReview).length;

function refreshPointReview(run){
  if(!run?.basis||!canUseBasis(run)||loadingBasis.has(run)||!run.basis_sha256||!run.points.length){
    if(run){pointReviews.delete(run);}
    return;
  }
  if(S.view==="script"||(S.view==="home"&&S.analysisProgress?.status==="controleren"))return;
  const scenarios=ruleScenarios(run).map(s=>s.code);
  if(!needsInlet(run,"inlaten_dicht"))scenarios.push("inlaten_dicht");
  const {points,groups}=inputData();
  const payload={path:run.basis,sha256:run.basis_sha256,scenarios,points,groups};
  const key=JSON.stringify(payload);
  const last=pointReviews.get(run);
  if(last?.key===key){
    return;
  }
  const review={key,pending:true};
  pointReviews.set(run,review);
  command("review-points",payload).then(results=>{
    review.results=results;
  }).catch(error=>{
    review.error=error.message;
  }).finally(()=>{
    review.pending=false;
    if(S.run!==run||pointReviews.get(run)!==review){
      return;
    }
    if(review.confirm){
      const point=review.confirm;
      const state=pointState(point);
      toast(state.status==="telt mee"?point.code+" is gekoppeld en telt mee.":state.reden||review.error||state.status);
    }
    // Werk alleen de statusvelden bij. Behoud de cursor en nog niet bevestigde tekst.
    updateWaterStatus();
    fitPointTable();
    drawMap();
  });
}

function fitPointTable(){
  const table=$("distribution-list"),body=$("body");
  if(!table||S.view!=="points")return;
  table.style.removeProperty("max-height");
  const extra=body.scrollHeight-body.clientHeight;
  if(extra>0)table.style.maxHeight=Math.max(100,table.offsetHeight-extra-1)+"px";
}
function verifiedTopups(){
  return S.analysisProgress?.status==="voltooid"&&!hasUnsavedRunChanges()?S.analysisProgress.opgeplust:null;
}
function updateWaterStatus(){
  const heading=document.querySelector('[data-step="water"].sh');
  if(heading){
    const [label,state]=summaryFor(S.run,"water");
    const summary=heading.querySelector(".su");
    summary.textContent=label;
    summary.title=label;
    summary.classList.toggle("wrn",state==="warn");
    heading.querySelector(".no").className="no "+state;
  }
  const editor=$("step-water");
  if(!editor||S.view!=="points"){return;}
  const w=W();
  w.topups=verifiedTopups();
  if(w.filter==="rev"){
    if(!w.edit||!editor.contains(document.activeElement)||!document.activeElement.matches("[data-wf]")) {
      render();
      return;
    }
  }
  const banner=editor.querySelector("[data-point-notice]");
  if(banner){banner.innerHTML=pointNotice();}
  const option=editor.querySelector('[data-wfilter] option[value="rev"]');
  if(option){option.textContent="Aandacht nodig ("+nRev()+")";}
  const points=new Map(S.run.points.map(p=>[p.id,p]));
  for(const row of editor.querySelectorAll("tr[data-sel]")){
    const cell=row.querySelector(".point-status");
    const point=points.get(row.dataset.sel);
    if(!point||point.anker)continue;
    if(cell&&!cell.contains(document.activeElement))cell.innerHTML=statusCell(point,w.edit);
    for(const column of row.querySelectorAll("td[data-check-rule]")){
      const k=column.dataset.checkRule;
      if(!w.edit)column.innerHTML=wCell({...point,t:point.klass},k+"_r",false);
      else markRule(column,ruleProblem(point,k));
    }
  }
}

function pointNotice(){
  const w=W(),review=pointReviews.get(S.run);
  if(review?.error){return `<div class="inote">${esc(review.error)}</div>`;}
  const missing=w.pts.filter(pointNeedsReview);
  if(!missing.length&&w.filter!=="rev")return "";
  const choose=missing.filter(p=>pointState(p).status==="kies waterloop").length;
  const absent=missing.filter(p=>pointState(p).status==="geen waterloop").length;
  const rules=missing.length-choose-absent;
  const summary=[choose?choose+" × kies waterloop":"",absent?absent+" × geen waterloop":"",rules?rules+" × regel werkt niet":""].filter(Boolean).join(", ");
  return `<div class="inote"><b class="notice-count">${missing.length===1?"1 punt vraagt aandacht":missing.length+" punten vragen aandacht"}</b><span class="notice-breakdown">${summary}</span><button type="button" class="btn" data-toggle-review>${w.filter==="rev"?"Alles tonen":"Toon"}</button></div>`;
}
function markRule(column,problem){
  column.classList.toggle("rule-problem",Boolean(problem));
  column.title=problem;
}
function statusCell(point,edit){
  const state=pointState(point),status=state.status;
  const failed=["kies waterloop","geen waterloop"].includes(status);
  if(point.anker)return '<span class="mut">–</span>';
  const issue=ruleProblem(point,"inlaten_dicht");
  if(!edit&&status==="regelprobleem"){
    return `<span class="status-blocked${issue?" rule-problem":""}" tabindex="0" title="${esc(state.reden)}">${status}${issue?" ⚠":""}</span>`;
  }
  const fixed=issue?` <span class="rule-problem" tabindex="0" title="Inlaten dicht · ${esc(issue)}">⚠</span>`:"";
  const reason=state.scenario?scenarioLabel(state.scenario)+" · "+state.reden:state.reden;
  if(edit){
    return `<select class="ci${failed||status==="regelprobleem"?" bad":""}" ${failed?`title="Telt nog niet mee: ${status}"`:status==="regelprobleem"?`title="${esc(reason)}"`:""} data-wf="st" data-id="${esc(point.code)}" aria-label="Status ${esc(point.code)}"><option value="">aan</option><option value="uit" ${status==="uit"?"selected":""}>uit</option></select>${fixed}`;
  }
  if(failed&&state.selectable===false){
    return `<span class="status-blocked" tabindex="0" title="${esc(reason)}">${status}</span>`+fixed;
  }
  return (failed?`<button class="status-pick" type="button" title="${esc(reason)}" data-waterpick="${esc(point.id)}">${status}</button>`:`<span class="mut">${status}</span>`)+fixed;
}
function changeSelector(point,field,value){
  point[field]=value;
  point.rulesChanged=true;
  delete point.passage;
  delete point.sluitroute;
  for(const cell of Object.values(point.vals))cell[field+"_waterloop"]="";
}
function passageOptions(point){
  const candidates=pointState(point).candidates||[];
  return S.passageStart==null?candidates:candidates.filter(pair=>pair.source===S.passageStart||pair.target===S.passageStart);
}
function choosePassage(point,line){
  const state=pointState(point);
  const candidates=passageOptions(point).filter(pair=>pair.source===line.segment||pair.target===line.segment);
  if(state.status==="kies waterloop"&&candidates.length!==1){
    if(candidates.length>1){
      S.passageStart=line.segment;
      drawMap();
    }else toast("Klik op een oranje lijn.");
    return;
  }
  const selected=candidates[0];
  const from=selected?.van||"",to=selected?.naar||line.source;
  const groupPoint=S.run.groups.some(g=>g.outs.includes(point.code)||g.ins.includes(point.code));
  if(state.scenario==="inlaten_dicht"&&(groupPoint||point.aansl==="begin")){
    // Een sluiting in de referentierun mag de uitlaat van een verdeelgroep niet verplaatsen.
    point.sluitroute={van:from,naar:to,...(selected?{passage:[selected.source,selected.target]}:{})};
  }else{
    delete point.sluitroute;
    const previous=pointReviews.get(S.run)?.results||{};
    // Behoud afwijkende geldige routes van andere scenario's.
    for(const [code,cell] of Object.entries(point.vals)){
      const status=previous[code]?.[point.code]?.status;
      if(["kies waterloop","geen waterloop"].includes(status)){
        delete cell.van_waterloop;
        delete cell.naar_waterloop;
      }else if(pointActive(point,code)){
        if(point.van&&!cell.van_waterloop)cell.van_waterloop=point.van;
        if(point.naar&&!cell.naar_waterloop)cell.naar_waterloop=point.naar;
      }
    }
    point.van=from;
    point.naar=to;
    if(selected)point.passage=[selected.source,selected.target];
    else delete point.passage;
    if(point.aansl==="begin"&&!S.run.groups.some(g=>g.outs.includes(point.code)))point.aansl="";
  }
  point.rulesChanged=true;
  S.run.wvSaved=false;
  S.pickWl=null;
  S.passageStart=null;
  render();
  const review=pointReviews.get(S.run);
  if(review?.pending){review.confirm=point;}
  else if(state.reden){toast(state.reden);}
}

const VR = (p,k) => S.run.groups.indexOf(linkOf(p,k));
const vrLink = i => `<button type="button" class="lk" data-grpsel="${esc(S.run.groups[i].id)}" title="Verdeelregel openen">via ${esc(S.run.groups[i].name)}</button>`;
function pv(p,k){
  const cell=p.vals[k];
  return {r:cell?.status==="dicht"?"dicht":pointRule(p,k),v:cell?.v};
}
  function wSortKey(p, col) {
    if (col === 'code') return p.code;
    if (col === 'type') return TYPE[p.t];
    if (col === 'status') return p.st || '';
    if (col === 'van' || col === 'naar') return p[col] || '';
    const k = col.replace(/_r$/, ''), x = pv(p, k), g = VR(p, k);
    if (col.endsWith('_r')) return g >= 0 ? 'via ' + W().regels[g].name : rl(x.r || '');
    return g >= 0 ? -2 : !x.r ? -3 : x.r === 'dicht' ? 0 : x.v;
  }
  function wRows() {
    const w = W();
    let list = w.pts.map(point=>({...point,t:point.anker?'anker':point.klass,st:pointState(point).status})).filter(p => matchesPoint(p,w.q.toLowerCase()));
    if (w.filter === 'rev') list = list.filter(pointNeedsReview);
    if (w.filter === 'sel') list = list.filter(p => w.sel.includes(p.code));
    if (TYPE[w.filter]) list = list.filter(p => p.t === w.filter);
    const [c, d] = w.sort;
    return list.sort((a, b) => { const x = wSortKey(a, c), y = wSortKey(b, c); return d * (typeof x === 'number' ? x - y : String(x).localeCompare(String(y), 'nl', {numeric: true})); });
  }
  const ruleSel = (p, k) => `<select class="ci" data-wf="r" data-k="${esc(k)}" data-id="${esc(p.code)}" title="${esc(rl(pv(p,k).r))}" aria-label="Regel ${esc(p.code)} ${esc(k)}">${rulesFor(p.t,pv(p,k).r).map(([r, t]) => `<option value="${r}" ${r === (pv(p, k).r || '') ? 'selected' : ''}>${t}</option>`).join('')}</select>`;
  const valIn = (p, k) => `<input class="ci n" data-wf="v" data-k="${esc(k)}" data-id="${esc(p.code)}" inputmode="decimal" value="${pv(p, k).v == null ? '' : nl(pv(p, k).v)}" aria-label="Waarde ${esc(p.code)} ${esc(k)}">`;
  const typeSel = p => p.t === 'anker' ? '<span class="mut">Ankerpunt</span>' : `<select class="ci" data-wf="t" data-id="${esc(p.code)}" aria-label="Type ${esc(p.code)}">${KINDS.map(t => `<option value="${t}" ${t === p.t ? 'selected' : ''}>${TYPE[t]}</option>`).join('')}</select>`;
  const codeIn = p => `<input class="ci" data-wf="code" data-id="${esc(p.code)}" value="${esc(p.code)}" aria-label="Code" style="font-weight:600;width:74px">`;
  const wwIn = (p, f) => `<span class="pair"><input class="ci" data-wf="${f}" data-id="${esc(p.code)}" value="${esc(p[f])}" placeholder="leeg = zelf zoeken" aria-label="${f} waterloop" style="width:120px"><button data-choose="${f}" data-ptcode="${esc(p.code)}" class="pk" type="button" title="Kies de ${f}-waterloop op de kaart">${IC.target}</button></span>`;
  function wColumns() {
    const w = W(), cs = [['code', 'Code'], ['type', 'Type']];
    wScen().forEach(([k, t]) => cs.push([k, esc(t), 'nr'], [k + '_r', `<span class="sub2" title="Regel in ${esc(t.toLowerCase())}">regel</span>`]));
    if (w.cols.status) cs.push(['status', 'Status','point-status']);
    if (w.cols.van) cs.push(['van', 'Van waterloop']);
    if (w.cols.naar) cs.push(['naar', 'Naar waterloop']);
    return cs;
  }
  function wCell(p, col, ed) {
    const k = col.replace(/_r$/, '');
    if (col === 'code') return ed ? codeIn(p) : `<span class="code">${esc(p.code)}</span>${sourceNote(p)}`;
    if (col === 'type') return ed ? typeSel(p) : (p.t === 'anker' ? '<span class="mut">Ankerpunt</span>' : TYPE[p.t]);
    if(p.anker&&['status','van','naar'].includes(col))return '<span class="mut">–</span>';
    if (col === 'status') return statusCell(p,ed);
    if (col === 'van' || col === 'naar') return ed ? wwIn(p, col) : (p[col] ? esc(p[col]) : '<span class="mut">–</span>');
    const g = VR(p, k), x = pv(p, k);
    if (g >= 0) return col.endsWith('_r') ? vrLink(g) : '';
    if(col.endsWith('_r')){
      const problem=ruleProblem(p,k);
      const rule=ed?null:mapRule(p,k);
      const icon=rule?`<svg class="point-rule-icon" width="18" height="18" viewBox="0 0 24 24" aria-hidden="true"><use href="#rule-${rule}" width="24" height="24"/></svg>`:"";
      const html=ed?ruleSel(p,k):`<span class="point-rule-text">${icon}${ruleText(p,k,x,rule)}</span>`;
      return problem&&!ed?`<span class="rule-problem" title="${esc(problem)}">${html} ⚠</span>`:html;
    }
    return ed ? valIn(p, k) : (x.r && x.r !== 'dicht' ? nl(x.v ?? '') : x.r === 'dicht' ? '0' : '');
  }
  const alwaysTip="Er gaat altijd dit debiet door. Wat van bovenstrooms tekortkomt, wordt opgeplust.";
  function ruleText(point,scenario,cell,rule){
    if(rule==="dicht")return "dicht";
    if(!cell.r)return '<span class="mut">open</span>';
    if(cell.r!=="altijd"){
      return rl(cell.r);
    }
    const result=W().topups?.[scenario]?.[point.code];
    if(!result||result.target!==cell.v){
      return `<span title="${alwaysTip}">m³/s altijd</span>`;
    }
    const {upstream,extra,target}=result;
    const format=value=>value.toLocaleString("nl-NL",{maximumFractionDigits:8,useGrouping:false});
    const over=upstream>target+1e-12;
    const detail=over
      ? `van bovenstrooms kwam al ${format(upstream)} m³/s, meer dan ${format(target)} m³/s. Er is niets opgeplust.`
      : `${format(upstream)} van bovenstrooms + ${format(extra)} opgeplust = ${format(target)} m³/s`;
    return `<span class="topup${over?" warn":""}" title="${alwaysTip}&#10;Laatste run: ${detail}">altijd · ${format(extra)} opgeplust</span>`;
  }
  function wTable() {
    const w = W(), cs = wColumns(), list = wRows();
    w.visibleCodes=list.length===w.pts.length?null:new Set(list.map(point=>point.code));
    const scenario=pointMapScenario();
    const highlight=code=>scenario&&(code===scenario||code===scenario+"_r")?" map-scenario-column":"";
    w.topups=verifiedTopups();
    const hasAlways=w.pts.some(p=>wScen().some(([code])=>pointRule(p,code)==="altijd"));
    const head = `<tr><th class="ck"><input type="checkbox" data-wa="selall" ${list.length && list.every(p => w.sel.includes(p.code)) ? 'checked' : ''} aria-label="Alles selecteren"></th>${cs.map(([c, t, cls]) => `<th class="${cls || ''} ${w.sort[0] === c ? 'on' : ''}${highlight(c)}"><button type="button" data-wsort="${esc(c)}" title="Sorteren op ${t.replace(/<[^>]+>/g, '')}">${t}<span class="ar">${w.sort[0] === c ? (w.sort[1] > 0 ? '▲' : '▼') : '↕'}</span></button></th>`).join('')}</tr>`;
    const body = list.map(p => {
      const sel = w.sel.includes(p.code);
      return `<tr tabindex="0" data-sel="${esc(p.id)}" class="editable-row ${sel ? 'issel' : ''} ${w.flash === p.code ? 'flash' : ''}"><td class="ck"><input type="checkbox" data-wsel="${esc(p.code)}" ${sel ? 'checked' : ''} aria-label="${esc(p.code)} selecteren"></td>${cs.map(([c, , cls]) => `<td class="${cls || ''}${highlight(c)}"${c.endsWith("_r")?' data-check-rule="'+esc(c.slice(0,-2))+'"':""}>${wCell(p, c, w.edit)}</td>`).join('')}</tr>`;
    }).join('') || `<tr><td colspan="${cs.length + 1}" class="mut" style="padding:8px">Geen punten gevonden.</td></tr>`;
    const sortName = (cs.find(c => c[0] === w.sort[0]) || ['', 'code'])[1].replace(/<[^>]+>/g, '');
    const mh = (big() ? 508 : 252) - (w.sel.length ? 38 : 0) - (w.edit ? 38 : 0) - (inletPending() ? 39 : 0);
    return `<div id="distribution-list" class="tw" style="--mh:${mh}px;--scenario-count:${wScen().length}"><table class="at ${w.edit ? 'wedit' : ''}"><thead>${head}</thead><tbody>${body}</tbody></table></div>
      <div class="tfoot"><span>${list.length} van ${w.pts.length} punten${w.sel.length ? ` · ${w.sel.length} geselecteerd` : ''} · gesorteerd op ${sortName}</span>${hasAlways?'<span>altijd = tekort van bovenstrooms wordt opgeplust</span>':""}</div>`;
  }
  function wAddMenu() {
    return W().menu === 'add' ? `<div class="menu point-add-menu" role="menu"><div class="mh">Zet een punt op de kaart</div>${KINDS.map(t => `<button type="button" role="menuitem" data-place="${t}">${TYPE[t]}<small>${TDESC[t]}</small></button>`).join('')}<div class="sep"></div><button type="button" role="menuitem" data-wa="newvr">Verdeelregel (geavanceerd)<small>water dat op één plek binnenkomt verdelen over meerdere bestemmingen</small></button></div>` : '';
  }
  function wAddButtons() {
    return `<button class="btn prim" type="button" data-wa="file" title="Haalt alle punten uit een GeoPackage, Shapefile of FileGDB en vervangt wat er nu staat">${IC.folder} Uit bestand…</button><div class="point-add"><button class="btn quiet" type="button" data-wa="add" aria-expanded="${W().menu === 'add'}" aria-haspopup="menu">${IC.plus} Toevoegen ${IC.down(12)}</button>${wAddMenu()}</div>`;
  }
  function wTableBar() {
    const w = W();
    const cols = w.menu === 'cols' ? `<div class="menu" style="right:0;width:220px"><div class="mh">Kolommen tonen</div>${[['status', 'Status'], ['van', 'Van waterloop'], ['naar', 'Naar waterloop']].map(([k, t]) => `<label><input type="checkbox" data-colt="${k}" ${w.cols[k] ? 'checked' : ''}> ${t}</label>`).join('')}</div>` : '';
    return `<div class="tbox"><div class="bar">
      <input class="search" placeholder="Zoek op code" value="${esc(w.q)}" data-wq aria-label="Zoek op code">
      <select class="tsel" data-wfilter aria-label="Welke punten tonen"><option value="">Alle punten</option><option value="sel" ${w.filter === 'sel' ? 'selected' : ''}>Geselecteerde</option><option value="rev" ${w.filter === 'rev' ? 'selected' : ''}>Aandacht nodig (${nRev()})</option>${KINDS.map(t => `<option value="${t}" ${w.filter === t ? 'selected' : ''}>Alleen ${PLURAL[t]}</option>`).join('')}</select>
      <button class="btn edit" type="button" data-wa="edit" aria-pressed="${w.edit}" title="Bewerken aan of uit">${IC.pen} Bewerken</button>
      <button class="btn ico" type="button" data-wa="cols" aria-expanded="${w.menu === 'cols'}" title="Kolommen tonen of verbergen">${IC.cols}</button>${cols}</div>${wSelbar()}${wCalcbar()}</div>`;
  }
  const wSelbar = () => { const w = W(); return w.sel.length ? `<div class="selbar"><b>${w.sel.length} geselecteerd</b><button class="btn" type="button" data-wa="zoom">Zoom naar selectie</button>${removeFileButton('data-wa="del"',w.sel.length===1?"Punt "+w.sel[0]:w.sel.length+" geselecteerde punten")}<span class="sp"></span><button class="btn" type="button" data-wa="clearsel" style="border:0;background:none">Selectie opheffen</button></div>` : ''; };
  function wCalcbar() {
    const w = W(), sc = wScen();
    if (!w.edit || !sc.length) return '';
    return `<div class="wcalc"><span>Veld bijwerken</span><select data-calccol aria-label="Kolom">${sc.map(([k, t]) => `<option value="${esc(k)}" ${w.calcCol === k ? 'selected' : ''}>${esc(t)}</option>`).join('')}</select><span>=</span><input aria-label="Waarde" placeholder="waarde"><select aria-label="Regel">${RULES.map(([v, t]) => `<option value="${v}">${t}</option>`).join('')}</select><span class="sp" style="flex:1"></span><button class="btn" type="button" data-wa="calcall">Alle</button><button class="btn" type="button" data-wa="calcsel" ${w.sel.length ? '' : 'disabled'}>Geselecteerde</button></div>`;
  }
  function wEmpty() {
    return `<div class="emptyc"><button class="big1 prim1" type="button" data-wa="file"><b>${IC.folder} Punten uit een bestand halen</b><small>Uit een GeoPackage, Shapefile of FileGDB, eventueel met de waarden per scenario. Meestal de snelste start.</small></button>
      <div class="point-add"><button class="big1" type="button" data-wa="add" aria-expanded="${W().menu === 'add'}" aria-haspopup="menu"><b>${IC.pin} Punten op de kaart zetten</b><small>Kies inlaat, doorlaat, uitlaat of lozing en klik op een kunstwerk of waterloop.</small></button>${wAddMenu()}</div></div>
      <p class="emptyn">Leeg laten mag ook: zonder regels verdeelt het water zich gelijk over de open takken.</p>`;
  }
  // Inlaten dicht staat aan in stap 2, maar er is nog geen inlaat: hier meteen oplossen
  const inletNote = () => inletPending() ? `<div class="inote"><span><b>Inlaten dicht</b> staat aan, maar er is nog geen inlaat.</span><span class="sp"></span><button class="btn" type="button" data-place="inlaat">${IC.plus} Inlaat op de kaart zetten</button></div>` : '';
function distributionIssues(group){
  return groupSteps(group).concat(ruleScenarios(S.run).flatMap(s=>groupErrors(group,s.code).map(e=>scenarioLabel(s.code)+": "+e)));
}
function vrList(){
  const sc=wScen(), n=S.run.groups.length;
  const body=S.run.groups.map(g=>{
    const issues=distributionIssues(g);
    const status=groupSteps(g).length?"nog niet af":issues.length?"klopt niet":"klopt";
    return `<tr class="vrrow editable-row" tabindex="0" data-grpsel="${esc(g.id)}">
      <td class="code">${esc(g.name)}</td><td>${esc(g.ins.join(", ")||"–")}</td>
      <td>${esc(g.outs.join(", ")||"–")}</td>${sc.map(([k])=>`<td>${g.rules[k]?.active?"geldt":"–"}</td>`).join("")}
      <td class="${issues.length?"warn":"mut"}" title="${esc(issues.join(" "))}">${status}</td></tr>`;
  }).join("");
    return `<p class="vrintro">Een verdeelregel verdeelt het water dat op één plek binnenkomt over meerdere bestemmingen, zoals bij het Grote Pand. Alleen nodig waar het water zich niet vanzelf goed verdeelt.</p>
      <div class="tw"><table class="at"><tr><th class="pl">Naam</th><th class="pl">Aanvoer</th><th class="pl">Bestemmingen</th>${sc.map(([, t]) => `<th class="pl">${esc(t)}</th>`).join('')}<th class="pl">Controle</th></tr><tbody>${body}</tbody></table></div>
      <div class="tfoot"><span>${n} verdeelregel${n === 1 ? '' : 's'} · klik op een regel om hem te openen</span></div>`;
  }
function applyValue(p,k,kind,amount){
  if(kind==="dicht"){
    setPointRule(p,k,p.klass==="lozing"?"extern":"debiet",0);
    p.vals[k].status="dicht";
  }
  else setPointRule(p,k,kind,amount);
}
function bulkChange(editor,selected){
  const [col,rule]=editor.querySelectorAll(".wcalc select");
  const field=editor.querySelector(".wcalc input"),num=readPointNumber(field.value);
  const items=S.run.points.filter(p=>!selected||W().sel.includes(p.code));
  const eligible=items.filter(p=>!p.anker&&!linkOf(p,col.value)&&rulesFor(p.klass).some(([key])=>key===rule.value));
  if(!eligible.length){toast("Er zijn geen geschikte punten voor deze regel.");return;}
  const error=rule.value&&rule.value!=="dicht"&&pointNumberError(rule.value,num);
  if(error){field.focus();toast(error);return;}
  const apply=()=>{
    for(const point of eligible)applyValue(point,col.value,rule.value,num);
    S.run.wvSaved=false;
    render();
  };
  const skipped=items.length-eligible.length;
  dialog(`<h2>Veld bijwerken?</h2><p>${esc(scenarioLabel(col.value))} · ${eligible.length} punten krijgen ${esc(rl(rule.value))}${rule.value&&rule.value!=="dicht"?" "+nl(num):""}.</p>${skipped?`<p>${skipped} punten blijven gelijk vanwege hun functie of verdeelregel.</p>`:""}`,
    [["Annuleren",""],["Bijwerken","primary",apply]]);
}
function deleteSelection(){
  const r=S.run,w=W(),chosen=r.points.filter(p=>w.sel.includes(p.code));
  dialog(`<h2>${chosen.length===1?"1 punt":chosen.length+" punten"} verwijderen?</h2><p>Ook de koppelingen met verdeelregels vervallen.</p>`,[["Annuleren",""],["Verwijderen","primary",()=>{
    for(const point of chosen){
      for(const g of r.groups)if(g.ins.includes(point.code)||g.outs.includes(point.code))removeConnection(g,point.code,false);
    }
    removedPoints.set(r,[...(removedPoints.get(r)||[]),...chosen.map(point=>({point}))]);
    r.points=r.points.filter(p=>!chosen.includes(p));
    r.wvSaved=false;w.sel=[];S.selected=null;S.listSelection=null;render();
  }]]);
}
function changeWaterField(el){
  const {id,wf,k}=el.dataset,point=pointWithCode(id),value=el.value.trim(),w=W();
  if(!point)return;
  if(wf==="t"){changePointKind(point,value);return;}
  if(wf==="code"){
    if(!renamePoint(point,value)){el.value=id;return;}
    w.sel=w.sel.map(code=>code===id?value:code);
    if(!matchesPoint(point,w.q.toLowerCase()))w.q="";
  }else if(wf==="st"){
    if(value&&ruleScenarios(S.run).some(sc=>linkOf(point,sc.code))){
      el.value="";
      toast("Verwijder dit punt eerst uit de actieve verdeelregel.");
      return;
    }
    if(value)point.uit=true;
    else delete point.uit;
  }else if(wf==="van"||wf==="naar")changeSelector(point,wf,value);
  else{
    const previous=pv(point,k);
    const kind=wf==="r"?value:!value?"":point.klass==="lozing"?"extern":!previous.r||previous.r==="dicht"?"debiet":previous.r;
    const amount=wf==="v"?readPointNumber(value):previous.r==="dicht"?null:previous.v;
    if(kind&&kind!=="dicht"&&amount==null){
      point.vals[k]={...point.vals[k],status:"",editing:true,v:null,functie:kind==="max"?"begrenzen":kind==="altijd"?"aanvullen":kind==="extern"?"externe aanvoer":point.klass==="inlaat"?"inlaten":"verdelen",eenheid:kind==="pct"?"%":"m3/s"};
    }else{
      const problem=kind&&kind!=="dicht"&&pointNumberError(kind,amount);
      if(problem){toast(problem);el.value=previous.v==null?"":nl(previous.v);el.focus();return;}
      applyValue(point,k,kind,amount);
    }
  }
  S.run.wvSaved=false;render();
  if(wf==="r"&&value&&value!=="dicht")focusListCell(point.id,k);
}
function focusListCell(id,k){
  const row=Array.from(document.querySelectorAll("[data-sel]")).find(el=>el.dataset.sel===id);
  Array.from(row?.querySelectorAll('[data-wf="v"]')||[]).find(el=>el.dataset.k===k)?.focus();
}
function selectPoints(codes){
  W().sel=codes;
  S.selected=codes.length ? pointWithCode(codes.at(-1))?.id||null : null;
  $("lyPts").checked=true;
  render();
}
function bindWaterActions(editor){
  const w=W(),find=sel=>editor.querySelector(sel);
  editor.onmouseover=event=>hoverListRow(event,true);
  editor.onmouseout=event=>hoverListRow(event,false);
  const actions={
    file:ACT.pickwv,add:()=>menu("add"),cols:()=>menu("cols"),
    edit:()=>{w.edit=!w.edit;render();},
    newvr:()=>{S.waterMenu=null;S.placing="groep";S.linkStep=null;w.tab="pt";render();},
    del:deleteSelection,clearsel:()=>selectPoints([]),
    zoom:()=>{
      const sel=S.run.points.filter(p=>w.sel.includes(p.code));
      if(!sel.length)return;
      if(sel.length===1){M.c=sch2ll(sel[0].x,sel[0].y);M.z=Math.max(14,M.z);}
      else fitBox(sel.map(p=>p.x),sel.map(p=>p.y),48);
      drawMap();
    },
    selall:()=>selectPoints(find("[data-wa=selall]").checked?wRows().map(p=>p.code):[]),
    calcsel:()=>bulkChange(editor,true),calcall:()=>bulkChange(editor,false),
  };
  function menu(key){S.waterMenu=S.waterMenu===key?null:key;render();}
  const bind=(sel,event,fn)=>editor.querySelectorAll(sel).forEach(el=>el.addEventListener(event,()=>fn(el)));
  bind("[data-wa]","click",b=>actions[b.dataset.wa]());
  bind("[data-wtab]","click",b=>{w.tab=b.dataset.wtab;S.waterMenu=null;S.placing=null;render();});
  bind("[data-wsort]","click",b=>{const key=b.dataset.wsort;w.sort=[key,key===w.sort[0]?-w.sort[1]:1];render();});
  bind("[data-colt]","change",el=>{w.cols[el.dataset.colt]=el.checked;render();});
  bind("[data-wsel]","change",el=>selectPoints(el.checked?[...w.sel,el.dataset.wsel]:w.sel.filter(c=>c!==el.dataset.wsel)));
  bind("[data-wfilter]","change",el=>{w.filter=el.value;render();});
  bind("[data-wq]","input",el=>{
    w.q=el.value;const cursor=el.selectionStart;render();
    const search=document.querySelector("[data-wq]");search.focus();search.setSelectionRange(cursor,cursor);
  });
  bind("[data-calccol]","change",el=>w.calcCol=el.value);
  editor.onchange=event=>{
    if(event.target.matches("[data-wf]")){changeWaterField(event.target);}
  };
  editor.onclick=event=>{
    const pick=event.target.closest("[data-waterpick]");
    if(pick){
      event.stopPropagation();
      const p=S.run.points.find(p=>p.id===pick.dataset.waterpick);
      S.selected=p.id;
      w.sel=[p.code];
      S.passageStart=null;
      S.pickWl="passage";
      $("lyLines").checked=true;
      $("lyPts").checked=true;
      M.c=sch2ll(p.x,p.y);
      M.z=BG[M.bg].max;
      render();
    }else if(event.target.closest("[data-toggle-review]")){
      w.filter=w.filter==="rev"?"":"rev";
      w.q="";
      render();
    }
  };
  bind("[data-choose]","click",el=>{
    S.selected=pointWithCode(el.dataset.ptcode).id;
    S.pickWl=el.dataset.choose;$("lyLines").checked=true;render();
  });
  editor.querySelectorAll("input[data-wf]").forEach(el=>el.onkeydown=e=>{if(e.key==="Enter")el.blur();});
}
V.points=editor=>{
  const w=W(),nr=w.regels.length;
  if(!nr)w.tab="pt";
  const tabs = `<div class="ttabs"><div class="point-tabs" role="tablist"><button type="button" role="tab" data-wtab="pt" aria-selected="${w.tab === 'pt'}">Punten <small>${w.pts.length}</small></button>${nr ? `<button type="button" role="tab" data-wtab="vr" aria-selected="${w.tab === 'vr'}">Verdeelregels <small>${nr}</small></button>` : ''}</div><span class="sp"></span><div class="point-tab-actions">${w.tab==='vr'?`<button class="btn quiet" type="button" data-wa="newvr">${IC.plus} Nieuwe verdeelregel</button>`:wAddButtons()}</div></div>`;
  const note=migrationMessages.get(S.run);
  editor.innerHTML=(note?`<p class="smsg" role="status">${esc(note)}</p>`:"")+inletNote()+(!w.pts.length&&!nr?wEmpty():w.tab==="vr"?tabs+vrList():tabs+`<div data-point-notice>${pointNotice()}</div>`+wTableBar()+wTable());
  bindWaterActions(editor);
};
document.addEventListener("pointerdown",e=>{
  if(S.waterMenu&&!e.target.closest(".menu,[data-wa=add],[data-wa=cols]")){
    S.waterMenu=null;document.querySelectorAll("#step-water .menu").forEach(el=>el.remove());
  }
});

function matchesPoint(point, query) {
  return [point.code, point.naam].some(value => value?.toLowerCase().includes(query));
}

function readPointNumber(text) {
  const value = text.trim().replace(",", ".");
  return /^-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)$/.test(value) ? Number(value) : NaN;
}

function pointNumberError(rule, value) {
  if (!Number.isFinite(value)) return "Vul een getal in.";
  if (value < 0) return "Gebruik 0 of meer.";
  if (rule === "pct" && value > 100) return "Een percentage is hoogstens 100.";
  return "";
}

function setPointRule(point, scenario, rule, value) {
  const prior = point.vals[scenario];
  if (!rule || value === null) {
    if (prior && (prior.v != null || prior.status || prior.functie || prior.eenheid)) {
      delete point.vals[scenario];
      point.rulesChanged = true;
    }
    return;
  }
  if (pointRule(point, scenario) === rule && ((prior?.status === "dicht" && value === 0) ||
      (prior?.v === value && !prior.status && value !== 0))) return;
  let functie = point.klass === "inlaat" ? "inlaten" : "verdelen";
  if (rule === "max") functie = "begrenzen";
  if (rule === "altijd") {
    functie = "aanvullen";
  }
  if (rule === "extern") functie = "externe aanvoer";
  point.vals[scenario] = {...prior,editing:false,functie, eenheid: rule === "pct" ? "%" : "m3/s", v: value,
    status: value === 0 && !["altijd","extern"].includes(rule) ? "dicht" : ""};
  point.rulesChanged = true;
}

function pointWaterwayName(source) {
  const name = waterwayName(source);
  if (name === source && source.includes(":")) {
    const number = source.split(".").at(-1);
    return /^\d+$/.test(number) ? "Waterloop " + number : "waterloop zonder naam";
  }
  return /^[{]?[0-9a-f]{8}(?:-?[0-9a-f]{4}){3}-?[0-9a-f]{12}[}]?$/i.test(name)
    ? "waterloop zonder naam" : name;
}

function updatePointSaveState() {
  markWaterverdelingDirty();
}
