const assert = require('node:assert/strict');

function scenarioRule({win, $, scenario, kind, value}) {
  const cell = $(".list-selected [data-scenario=" + scenario + "][data-point-cell]");
  const selector = cell.querySelector("select"), amount = cell.querySelector("input");
  amount.value = value ?? "";
  selector.value = kind;
  selector.dispatchEvent(new win.Event("change", {bubbles:true}));
}

async function firstPoints({win, $, run, settle, source}) {
  assert.equal($(".screen-heading h2").textContent, "Waterverdeling");
  const files = [...win.document.querySelectorAll(".point-files button")];
  assert.deepEqual(files.map(button => button.textContent), ["Bestand openen…", "Opslaan als…"]);
  assert.equal($(".point-files").firstElementChild.id, "distribution-file");
  assert.ok(files[0].classList.contains('primary'));
  assert.match(files[0].title, /\.shp.*\.gdb.*\.gpkg/);
  assert.equal($(".point-screen .point-menu"), null);
  assert.ok(files[1].disabled);
  assert.match($("#" + files[1].getAttribute("aria-describedby")).textContent, /voeg invoer toe om op te slaan/i);
  assert.deepEqual([...win.document.querySelectorAll("[data-place]")].map(b => b.textContent),
    ["＋ Inlaat", "＋ Doorlaat", "＋ Uitlaat", "＋ Verdeelpunt"]);
  assert.match($("#distribution-list").textContent, /Nog geen punten/);
  assert.equal($("#pf-code"), null);

  $("[data-place=inlaat]").click();
  run('M.c=[5.49,51.57]; M.z=15; drawMap(); var [px,py]=sp(...ll2sch(5.4875,51.57)); mapClick({target:$("ov"),clientX:px,clientY:py+8})');
  assert.equal(run("S.view"), "points");
  assert.equal(run("S.run.points[0].waterloop"), source);
  assert.equal(run("S.run.points[0].klass"), "inlaat");
  assert.equal(run("S.run.points[0].aansl"), "");
  assert.equal($(".point-location").open, false);
  assert.equal($("#pf-bron").value, source);
  $("[data-place=doorlaat]").click();
  run('var [firstWorkX,firstWorkY]=sp(...WORKS[0].slice(1,3)); mapClick({target:$("ov"),clientX:firstWorkX,clientY:firstWorkY})');
  assert.match($(".list-selected").textContent, /211EHP/);
  assert.equal($("[data-point-kind]"), null);
  assert.equal($(".list-selected select").value, "doorlaat");
  assert.ok(win.document.activeElement.matches("[data-point-cell=W0] input"));
  assert.equal($("[data-pv=scenario1]"), null);
  assert.doesNotMatch($("#body").textContent, /Waar komt het water vandaan|Functie bij verdelen|Netwerk \(classificatie\)/);

  run('renameScenario(S.run.scenarios[0], "winter"); render()');
  assert.equal($("[data-list-kind=W0]").value, "doorlaat");
  assert.equal($("[data-sel=W0]").getAttribute("aria-selected"), "true");
  const cell = $("[data-point-cell=W0][data-scenario=winter]");
  const amount = cell.querySelector("input"), rule = cell.querySelector("select");
  assert.equal(amount.nextElementSibling, rule);
  assert.deepEqual([...rule.options].map(option => option.text), ["Geen regel", "%", "m³/s vast", "m³/s max", "m³/s extern"]);
  scenarioRule({win, $, scenario:"winter", kind:"pct", value:"140"});
  assert.match(cell.querySelector("[role=alert]").textContent, /hoogstens 100/);
  amount.value = "40";
  amount.dispatchEvent(new win.Event("change", {bubbles:true}));
  assert.equal(amount.value, "40");
  assert.equal(rule.value, "pct");
  assert.equal(cell.querySelector("[role=alert]").textContent, "");
  assert.ok(!$("[data-act=savewvas]").disabled);
  assert.ok(!$("#foot [data-act=savewv]").disabled);
  const payload = () => JSON.parse(run("JSON.stringify(inputData())"));
  const firstPointValues = [payload()];

  assert.equal($("[data-rule-more]"), null);
  scenarioRule({win, $, scenario:"winter", kind:"debiet", value:"0,5"});
  assert.equal(amount.value, "0,5");
  assert.equal(rule.value, "debiet");
  firstPointValues.push(payload());
  scenarioRule({win, $, scenario:"winter", kind:"pct", value:"0"});
  firstPointValues.push(payload());
  assert.equal(cell.querySelector(".point-value-status").textContent, "dicht");
  assert.equal(cell.querySelector("input"), amount);
  $("#foot [data-act=savewv]").click();
  await settle();
  return firstPointValues;
}

async function additionalPoints({win, $, run, settle, source, target}) {
  const add = () => $("[data-place=doorlaat]").click();
  add();
  run('M.z=10; M.c=[5.49,51.57]; drawMap(); mapClick({target:$("ov"),clientX:-1000,clientY:-1000})');
  assert.match($("#drawbar").textContent, /Doorlaat toevoegen/);
  assert.equal(run("S.run.points.length"), 2);
  assert.ok($("#mappop").hidden);
  run('M.z=10; drawMap(); var [wx,wy]=sp(...WORKS[0].slice(1,3)); mapClick({target:$("ov"),clientX:wx+12,clientY:wy})');
  assert.match($(".list-selected").textContent, /211EHP/);
  assert.equal(run("S.run.points.at(-1).klass"), "doorlaat");
  const count = run("S.run.points.length");
  add();
  run('mapClick({target:$("ov"),clientX:wx,clientY:wy})');
  assert.equal(run("S.run.points.length"), count);
  run('S.run.points.at(-1).aansl="begin"; render()');
  assert.equal(run('S.run.points.at(-1).aansl'), 'begin');
  assert.equal($('#pf-aansl'), null);
  run('S.run.points.at(-1).aansl="te beoordelen"; render()');
  assert.match($("#pf-include").title, /Dit punt telt niet mee/);
  $("#pf-include").click();
  assert.equal(run('S.run.points.at(-1).aansl'), '');
  run('S.run.points.at(-1).vals.scenario_1={v:null,status:"onbekend"}; render()');
  assert.match($(".list-selected").textContent, /onbekend/);
  scenarioRule({win, $, scenario:"scenario_1", kind:"pct", value:"12,5"});
  assert.equal(run('S.run.points.at(-1).vals.scenario_1.status'), '');
  scenarioRule({win, $, scenario:"scenario_1", kind:"extern", value:"0"});
  assert.equal(run('S.run.points.at(-1).vals.scenario_1.status'), 'dicht');
  scenarioRule({win, $, scenario:"scenario_1", kind:""});
  assert.equal(run("S.run.points.at(-1).vals.scenario_1"), undefined);

  add();
  run('M.z=15; drawMap(); var [sx,sy]=sp(...ll2sch(5.4875,51.57)); mapClick({target:$("ov"),clientX:sx,clientY:sy+9})');
  assert.equal(run("S.view"), "points");
  assert.equal($(".point-location").open, false);
  const position = JSON.parse(run("JSON.stringify(sch2ll(S.run.points.at(-1).x,S.run.points.at(-1).y))"));
  assert.ok(Math.abs(position[0]-5.4875)<0.000001 && Math.abs(position[1]-51.57)<0.000001);
  assert.equal($("#pf-bron").value, source);
  $(".point-location").open = true;
  $("[data-pickwl=van]").click();
  $('[data-wl="'+source+'"]').dispatchEvent(new win.MouseEvent("pointerup", {bubbles:true}));
  $('[data-wl="'+target+'"]').dispatchEvent(new win.MouseEvent("pointerup", {bubbles:true}));
  assert.equal($("#pf-van").value, source);
  assert.equal($("#pf-naar").value, target);

  $("#foot [data-act=savewv]").click();
  await settle();
}

function largePointList({win, $, run}) {
  run('for(let i=0;i<55;i++){const kind=["inlaat","doorlaat","uitlaat"][i%3];S.run.points.push(pt("test"+i,"EX-"+String(i).padStart(2,"0"),kind,"verdelen","%", "", "", "",...ll2sch(5.49+i/300000,51.57),{}));}S.listSelection=null;render()');
  assert.equal(run("S.run.points.length"), 59);
  const filter = value => {
    const input = $("#distribution-search");
    input.value = value;
    input.dispatchEvent(new win.Event("input", {bubbles:true}));
  };
  filter("EX-0");
  assert.equal($("#distribution-count").textContent, "10 resultaten");
  const type = $("#distribution-type");
  type.value = "inlaat";
  type.dispatchEvent(new win.Event("change", {bubbles:true}));
  assert.equal($("#distribution-count").textContent, "4 resultaten");
  type.value = "";
  type.dispatchEvent(new win.Event("change", {bubbles:true}));
  $("[data-point-sort=type]").click();
  assert.equal($("[data-point-sort=type]").parentElement.getAttribute("aria-sort"), "ascending");
  const rowType = $("[data-list-kind=test0]");
  rowType.value = "uitlaat";
  rowType.dispatchEvent(new win.Event("change", {bubbles:true}));
  assert.equal(run('S.run.points.find(p=>p.id==="test0").klass'), "uitlaat");
  const updatedType = $("[data-list-kind=test0]");
  updatedType.value = "inlaat";
  updatedType.dispatchEvent(new win.Event("change", {bubbles:true}));
  const row = $("[data-sel=test0]");
  row.dispatchEvent(new win.MouseEvent("mouseover", {bubbles:true}));
  assert.equal($("[data-pt=test0]").classList.contains("list-hover"), true);
  row.dispatchEvent(new win.MouseEvent("mouseout", {bubbles:true}));
  row.click();
  assert.match($(".list-selected").textContent, /EX-00/);
  run('S.run.scenarios.push(...["zomer_droog","zomer","winter"].map(code=>({...S.run.scenarios[0],code})));render()');
  scenarioRule({win, $, scenario:"zomer_droog", kind:"pct", value:"40"});
  scenarioRule({win, $, scenario:"zomer", kind:"debiet", value:"0"});
  scenarioRule({win, $, scenario:"winter", kind:"max", value:"0,5"});
  const named = JSON.parse(run('JSON.stringify({points:[inputData().points.find(p=>p.id==="test0")], groups:[], scenarios:S.run.scenarios.slice(1)})'));
  $(".point-location").open = true;
  $("#pf-code").value = "Gewijzigd";
  $("#pf-code").dispatchEvent(new win.Event("change", {bubbles:true}));
  assert.match($(".list-selected").textContent, /Gewijzigd/);
  filter("geen");
  assert.match($("#distribution-list").textContent, /Geen resultaten/);
  $("[data-pt=test1]").dispatchEvent(new win.MouseEvent("pointerup", {bubbles:true}));
  assert.match($(".list-selected").textContent, /EX-01/);
  assert.equal($("#distribution-search").value, "");
  assert.ok($("[data-sel=test1]").classList.contains("list-selected"));

  run('S.run.points.find(p=>p.id==="test0").aansl="te beoordelen"; S.run.points.find(p=>p.id==="test1").vals.winter={status:"te beoordelen",v:null};');
  $("#distribution-review").click();
  assert.equal($("#distribution-count").textContent, "2 resultaten");
  filter("EX-01");
  assert.equal($("#distribution-count").textContent, "1 resultaat");
  const kindFilter = $("#distribution-type");
  kindFilter.value = "inlaat";
  kindFilter.dispatchEvent(new win.Event("change", {bubbles:true}));
  assert.equal($("#distribution-count").textContent, "0 resultaten");
  kindFilter.value = "";
  kindFilter.dispatchEvent(new win.Event("change", {bubbles:true}));
  filter("");
  $("#distribution-review").click();
  assert.equal($("[data-point-sort=waterway]"), null);
  assert.equal(win.document.querySelectorAll("[data-remove-point]").length, 59);
  $("[data-remove-point=test1]").click();
  assert.match($("#dlgbody").textContent, /EX-01 verwijderen/);
  $("#dlgfoot button").click();
  assert.equal(run("S.run.points.length"), 59);
  run('const probe=pt("remove-probe","Wisproef","doorlaat","verdelen","%","","","",...ll2sch(5.49,51.57),{});S.run.points.push(probe);const probeGroups=["bron", "doel"].map((kind,i)=>({id:"probe"+i,name:kind,spot:true,x:probe.x,y:probe.y,ins:i?[]:[probe.code],outs:i?[probe.code]:[],rules:{},pos:{}}));S.run.groups.push(...probeGroups);openPoint(probe.id)');
  $("[data-remove-point=remove-probe]").click();
  [...win.document.querySelectorAll("#dlgfoot button")].find(button => button.textContent === "Verwijderen").click();
  assert.equal(run("S.run.points.length"), 59);
  assert.equal(run("probeGroups.every(group => !group.ins.length && !group.outs.length)"), true);
  run('S.run.groups=S.run.groups.filter(group=>!probeGroups.includes(group));render()');
  return named;
}

module.exports = {firstPoints, additionalPoints, largePointList};