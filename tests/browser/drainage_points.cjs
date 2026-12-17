const assert = require('node:assert/strict');

function change(win, field, value) {
  field.value=value;
  field.dispatchEvent(new win.Event("change",{bubbles:true}));
}
function scenarioRule({win, $, scenario, kind, value}) {
  const field=key=>$('.issel [data-k="'+scenario+'"][data-wf='+key+']');
  change(win,field("r"),kind);
  if(kind)change(win,field("v"),value);
}

async function firstPoints({win, $, run, source}) {
  assert.equal($("[data-step=water] .ti").textContent, "Waterverdeling");
  assert.match($("[data-wa=file]").textContent,/GeoPackage.*Shapefile.*FileGDB/);
  assert.match($(".emptyc").textContent,/Punten op de kaart zetten/);
  $("[data-wa=add]").click();
  assert.deepEqual([...win.document.querySelectorAll("[data-place]")].map(b=>b.dataset.place),
    ["inlaat","doorlaat","uitlaat","lozing"]);
  assert.ok($("[data-wa=newvr]"));
  $("[data-place=inlaat]").click();
  run('M.c=[5.49,51.57]; M.z=15; drawMap(); var [px,py]=sp(...ll2sch(5.4875,51.57)); mapClick({target:$("ov"),clientX:px,clientY:py+8})');
  assert.equal(run("S.view"), "points");
  assert.equal(run("S.run.points[0].waterloop"), source);
  assert.equal(run("S.run.points[0].klass"), "inlaat");
  assert.equal(run("S.run.points[0].aansl"), "");
  assert.ok($("[data-wa=edit]"));
  $("[data-wa=add]").click();
  $("[data-place=doorlaat]").click();
  run('var [firstWorkX,firstWorkY]=sp(...WORKS[0].slice(1,3)); mapClick({target:$("ov"),clientX:firstWorkX,clientY:firstWorkY})');
  assert.equal($(".issel [data-wf=code]").value,"211EHP");
  assert.equal($(".issel [data-wf=t]").value,"doorlaat");
  assert.doesNotMatch($("#body").textContent,/Waar komt het water vandaan|Functie bij verdelen/);
  run('S.run.scenarios.find(s=>s.code==="winter").available=true; render()');
  const rule=()=>$(".issel [data-wf=r][data-k=winter]");
  assert.deepEqual([...rule().options].map(option=>option.text),["open","%","m³/s max","m³/s gevraagd","m³/s altijd","dicht"]);
  scenarioRule({win,$,scenario:"winter",kind:"pct",value:"140"});
  assert.match($("#toast").textContent,/hoogstens 100/);
  scenarioRule({win,$,scenario:"winter",kind:"pct",value:"40"});
  assert.equal(rule().value,"pct");
  assert.equal(run("S.run.wvSaved"),false);
  const payload=()=>JSON.parse(run("JSON.stringify(inputData())"));
  const firstPointValues=[payload()];
  scenarioRule({win,$,scenario:"winter",kind:"debiet",value:"0,5"});
  assert.equal($(".issel [data-wf=v]").value,"0,5");
  firstPointValues.push(payload());
  scenarioRule({win,$,scenario:"winter",kind:"pct",value:"0"});
  firstPointValues.push(payload());
  assert.equal(rule().value,"dicht");
  return firstPointValues;
}

async function additionalPoints({win, $, run, settle, source, target}) {
  const add=()=>{$("[data-wa=add]").click();$("[data-place=doorlaat]").click();};
  add();
  run('M.z=10; M.c=[5.49,51.57]; drawMap(); mapClick({target:$("ov"),clientX:-1000,clientY:-1000})');
  assert.match($("#drawbar").textContent, /Doorlaat toevoegen/);
  assert.equal(run("S.run.points.length"), 2);
  assert.ok($("#mappop").hidden);
  run('M.z=10; drawMap(); var [wx,wy]=sp(...WORKS[0].slice(1,3)); mapClick({target:$("ov"),clientX:wx+12,clientY:wy})');
  assert.equal($(".issel [data-wf=code]").value,"211EHP");
  assert.equal(run("S.run.points.at(-1).klass"), "doorlaat");
  const count = run("S.run.points.length");
  add();
  run('mapClick({target:$("ov"),clientX:wx,clientY:wy})');
  assert.equal(run("S.run.points.length"), count);
  run('S.run.points.at(-1).aansl="begin"; render()');
  assert.equal(run('S.run.points.at(-1).aansl'), 'begin');
  assert.equal($('#pf-aansl'), null);
  change(win,$(".issel [data-wf=st]"),"uit");
  assert.equal(run("S.run.points.at(-1).uit"),true);
  assert.equal($(".issel [data-wf=st]").value,"uit");
  change(win,$(".issel [data-wf=st]"),"");
  assert.equal(run('S.run.points.at(-1).aansl'), 'begin');
  run('S.run.points.at(-1).vals.scenario_1={v:null,status:"onbekend"}; render()');
  assert.equal(run("S.run.points.at(-1).vals.scenario_1.status"),"onbekend");
  scenarioRule({win, $, scenario:"scenario_1", kind:"pct", value:"12,5"});
  assert.equal(run('S.run.points.at(-1).vals.scenario_1.status'), '');
  scenarioRule({win, $, scenario:"scenario_1", kind:"altijd", value:"0"});
  assert.equal(run('S.run.points.at(-1).vals.scenario_1.status'), '');
  scenarioRule({win, $, scenario:"scenario_1", kind:"dicht"});
  assert.equal(run('S.run.points.at(-1).vals.scenario_1.status'), 'dicht');
  scenarioRule({win, $, scenario:"scenario_1", kind:""});
  assert.equal(run("S.run.points.at(-1).vals.scenario_1"), undefined);

  add();
  run('M.z=15; drawMap(); var [sx,sy]=sp(...ll2sch(5.4875,51.57)); mapClick({target:$("ov"),clientX:sx,clientY:sy+9})');
  assert.equal(run("S.view"), "points");
  assert.equal(run('S.run.points.at(-1).waterloop'),source);
  const position = JSON.parse(run("JSON.stringify(sch2ll(S.run.points.at(-1).x,S.run.points.at(-1).y))"));
  assert.ok(Math.abs(position[0]-5.4875)<0.000001 && Math.abs(position[1]-51.57)<0.000001);
  for(const column of ["van","naar"]){
    $("[data-wa=cols]").click();
    $("[data-colt="+column+"]").click();
    if($("[data-colt="+column+"]"))$("[data-wa=cols]").click();
  }
  $(".issel [data-choose=van]").click();
  $('[data-wl="'+source+'"]').dispatchEvent(new win.MouseEvent("pointerup", {bubbles:true}));
  $('[data-wl="'+target+'"]').dispatchEvent(new win.MouseEvent("pointerup", {bubbles:true}));
  assert.equal($(".issel [data-wf=van]").value, source);
  assert.equal($(".issel [data-wf=naar]").value, target);

}

function verifyRuleIcons({win,$}){
  assert.equal(win.document.querySelectorAll(".point-rule-icon").length,0,"Bewerken gebruikt alleen keuzelijsten");
  $("[data-wa=edit]").click();
  const current=()=>$("#map-scenarios [aria-pressed=true]").dataset.mapScenario;
  const previous=current();
  const choose=code=>$('[data-map-scenario="'+code+'"]').click();
  for(const scenario of Array.from(win.document.querySelectorAll("[data-map-scenario]"),button=>button.dataset.mapScenario)){
    choose(scenario);
    const headers=Array.from(win.document.querySelectorAll("th.map-scenario-column button"),button=>button.dataset.wsort);
    assert.deepEqual(headers,[scenario,scenario+"_r"]);
    for(const row of win.document.querySelectorAll("#distribution-list tr[data-sel]")){
      const cell=row.querySelector('td[data-check-rule="'+scenario+'"]');
      const tableIcon=cell.querySelector(".point-rule-icon use")?.getAttribute("href");
      const mapIcon=$('#overlay [data-pt="'+row.dataset.sel+'"] .rule-symbol')?.getAttribute("href");
      assert.equal(tableIcon,mapIcon,row.dataset.sel+" "+scenario);
    }
  }
  choose("zomer");
  assert.equal($('[data-sel=test0] [data-check-rule=zomer] use').getAttribute("href"),"#rule-dicht");
  assert.equal($('[data-map-scenario=""]'),null);
  choose(previous);
  $("[data-wa=edit]").click();
}

function largePointList({win, $, run}) {
  run('for(let i=0;i<55;i++){const kind=["inlaat","doorlaat","uitlaat"][i%3];S.run.points.push(pt("test"+i,"EX-"+String(i).padStart(2,"0"),kind,"verdelen","%", "", "", "",...ll2sch(5.49+i/300000,51.57),{}));}S.listSelection=null;render()');
  assert.equal(run("S.run.points.length"), 59);
  const filter = value => {
    const input = $("[data-wq]");
    input.value = value;
    input.dispatchEvent(new win.Event("input", {bubbles:true}));
  };
  filter("EX-0");
  assert.match($(".tfoot").textContent,/10 van 59/);
  assert.ok($("[data-pt=test10]").classList.contains("outside-rule"));
  const filterType=value=>change(win,$("[data-wfilter]"),value);
  filterType("inlaat");
  assert.match($(".tfoot").textContent,/4 van 59/);
  assert.ok($("[data-pt=test1]").classList.contains("outside-rule"));
  assert.ok(!$("[data-pt=test0]").classList.contains("outside-rule"));
  filterType("");
  $("[data-wsort=type]").click();
  assert.equal(run("W().sort.join()"),"type,1");
  change(win,$("[data-sel=test0] [data-wf=t]"),"uitlaat");
  assert.equal(run('S.run.points.find(p=>p.id==="test0").klass'),"uitlaat");
  change(win,$("[data-sel=test0] [data-wf=t]"),"inlaat");
  const row=$("[data-sel=test0]");
  row.dispatchEvent(new win.MouseEvent("mouseover",{bubbles:true}));
  assert.ok($("[data-pt=test0]").classList.contains("list-hover"));
  row.dispatchEvent(new win.MouseEvent("mouseout",{bubbles:true}));
  row.click();
  assert.equal($(".issel [data-wf=code]").value,"EX-00");
  run('S.run.scenarios.push(...["zomer_droog","zomer","winter"].map(code=>({...S.run.scenarios[0],code})));render()');
  scenarioRule({win, $, scenario:"zomer_droog", kind:"pct", value:"40"});
  scenarioRule({win, $, scenario:"zomer", kind:"debiet", value:"0"});
  scenarioRule({win, $, scenario:"winter", kind:"max", value:"0,5"});
  verifyRuleIcons({win,$});
  const named = JSON.parse(run('JSON.stringify({points:[inputData().points.find(p=>p.id==="test0")], groups:[], scenarios:S.run.scenarios.slice(1)})'));
  change(win,$(".issel [data-wf=code]"),"Gewijzigd");
  assert.equal($(".issel [data-wf=code]").value,"Gewijzigd");
  filter("geen");
  assert.match($("#distribution-list").textContent,/Geen punten gevonden/);
  assert.ok(!$("[data-pt=test0]").classList.contains("outside-rule"),"selectie blijft zichtbaar");
  $("[data-pt=test1]").dispatchEvent(new win.MouseEvent("pointerup",{bubbles:true}));
  assert.equal($("[data-wq]").value,"");
  assert.ok($("[data-sel=test1]").classList.contains("issel"));
  run('S.run.points.find(p=>p.id==="test0").aansl="te beoordelen"; S.run.points.find(p=>p.id==="test1").vals.winter={status:"te beoordelen",v:null};');
  filterType("rev");
  assert.match($(".tfoot").textContent,/0 van 59/);
  filter("EX-01");
  assert.match($(".tfoot").textContent,/0 van 59/);
  filterType("inlaat");
  assert.match($(".tfoot").textContent,/0 van 59/);
  filterType("");
  filter("");
  $("[data-wa=del]").click();
  assert.match($("#dlgbody").textContent,/1 punt verwijderen/);
  $("#dlgfoot button").click();
  assert.equal(run("S.run.points.length"), 59);
  run('const probe=pt("remove-probe","Wisproef","doorlaat","verdelen","%","","","",...ll2sch(5.49,51.57),{});S.run.points.push(probe);const probeGroups=["bron", "doel"].map((kind,i)=>({id:"probe"+i,name:kind,spot:true,x:probe.x,y:probe.y,ins:i?[]:[probe.code],outs:i?[probe.code]:[],rules:{},pos:{}}));S.run.groups.push(...probeGroups);openPoint(probe.id)');
  $("[data-wa=del]").click();
  [...win.document.querySelectorAll("#dlgfoot button")].find(button => button.textContent === "Verwijderen").click();
  assert.equal(run("S.run.points.length"), 59);
  assert.equal(run("probeGroups.every(group => !group.ins.length && !group.outs.length)"), true);
  run('S.run.groups=S.run.groups.filter(group=>!probeGroups.includes(group));render()');
  return named;
}

module.exports = {firstPoints, additionalPoints, largePointList};
