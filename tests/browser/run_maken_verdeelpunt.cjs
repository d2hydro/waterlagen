
const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { launchOfflineEdge } = require("./offline_edge.cjs");

const web = path.resolve(__dirname, "../../tools/runscript_maken/web");
const origin = "http://runmaker.test";
const fixture = {
  run_id: "Peelkanaal",
  // De losse CI-proef start zonder de Python-bootstrap.
  authorities: {type: "FeatureCollection", features: [{
    type: "Feature",
    properties: {code: "38", name: "Aa en Maas"},
    geometry: {type: "Polygon", coordinates: [[[5.1,51.3],[5.85,51.3],[5.85,51.85],[5.1,51.85],[5.1,51.3]]]},
  }]},
  country: null,
  options: {
    afwateringseenheden: [
      {flag: "ahn-version", choices: ["", "latest", "6", "5", "4"]},
    ],
  },
};

async function run() {
  if(process.argv[2])Object.assign(fixture,JSON.parse(await fs.readFile(process.argv[2],"utf8")));
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 640},hasTouch:true});
    page.setDefaultTimeout(5000);
    const errors = [];
    const saves = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route(origin + "/**", async route => {
      const file = new URL(route.request().url()).pathname.slice(1);
      if (file.startsWith("api/")) {
        const name = file.slice(4);
        const response = {
          bootstrap: fixture,
          "drainage-design-settings": {datastore: "D:/data"},
          "drainage-design-listed-runs": {runs: []},
          "drainage-design-confirm-area": {confirmed: true},
          "drainage-design-save-run": {
            run_file:"D:/data/Peelkanaal/run.toml",run_directory:"D:/data/Peelkanaal",
            waterverdeling:"D:/data/Peelkanaal/waterverdeling.gpkg",
          },
        }[name] || {};
        if (name === "drainage-design-save-run") saves.push(route.request().postDataJSON());
        await route.fulfill({json: response});
        return;
      }
      if (file.startsWith("tiles/")) {
        await route.fulfill({status: 204});
        return;
      }
      await route.fulfill({path: path.join(web, file)});
    });
    await page.goto(origin + "/drainage_design.html");
    await page.waitForFunction(() => defaults);
    const saveDraft=page.locator("#run-toolbar").getByRole("button",{name:"Opslaan",exact:true});
    const distributionOnly=process.argv.includes("--waterverdeling");
    const newRun=page.getByRole("button",{name:"Nieuwe run",exact:true});
    if(distributionOnly){
      await newRun.click();
    }else{
      await page.getByText("Geen opgeslagen runs gevonden.").waitFor();
      assert.equal(await newRun.count(),1);
      assert.equal(await page.getByRole("button",{name:"Runnen"}).count(),0);
      const startHelp=page.getByRole("link",{name:"Handleiding · Runs",exact:true});
      assert.match(await startHelp.getAttribute("href"), /afwateringseenheden\/#starten$/);
      await page.context().route("https://d2hydro.github.io/waterlagen/**", route=>
        route.fulfill({contentType:"text/html",body:'<h1 id="starten">Afwateringseenheden produceren</h1>'}));
      const [manual] = await Promise.all([page.waitForEvent("popup"), startHelp.click()]);
      assert.match(manual.url(), /afwateringseenheden\/#starten$/);
      await manual.close();
      await newRun.click();
      for (const tiles of ["streets", "aerial"]) {
        for (const zoom of [8, 11, 15]) {
          await page.evaluate(z => zoomAt(z, M.w / 2, M.h / 2), zoom);
          assert.equal(await page.locator("#tiles").evaluate(el => getComputedStyle(el).opacity), "0.45");
          assert.equal(await page.locator("#map").evaluate(el => getComputedStyle(el).backgroundColor), "rgb(255, 255, 255)");
          assert.ok((await page.locator("#tiles img").first().getAttribute("src")).startsWith("tiles/" + tiles + "/"));
        }
        await page.locator("#map-background").click();
      }
      const runButton=page.getByRole("button",{name:"Runnen",exact:true});
      assert.equal(await runButton.count(),1);
      await page.locator("#rename-run").click();
      await page.locator("#run-label").fill("kaartproef");
      await page.locator("#run-label").press("Enter");
      await page.locator('[data-open=area]').click();
      await page.locator('[data-act=wsdrop]').click();
      await page.locator('#authorities input').first().click();
      await page.waitForFunction(()=>!document.querySelector('[data-act="saverun"]').disabled);
      assert.ok(await saveDraft.isEnabled());
      const firstStep=await page.locator("[data-step]").first().boundingBox();
      const runBounds=await runButton.boundingBox();
      assert.ok(runBounds.y+runBounds.height<firstStep.y);
      assert.ok(await page.locator("#foot").isHidden());
      await runButton.click();
      const transfer=page.getByRole("checkbox",{name:"Overdrachts-ZIP maken"});
      assert.ok(await transfer.isVisible() && !await transfer.isChecked());
      await transfer.check();
      assert.ok(await page.evaluate(()=>payload().run.discharge.zip && draftRun().discharge.zip));
      await page.locator("#foot [data-go=home]").click();
      await runButton.click();
      assert.ok(await transfer.isChecked());
      await transfer.uncheck();
      await page.locator("#foot [data-go=home]").click();
      await page.evaluate(()=>{
        Object.assign(S.run.area,{mode:"eigen",how:"teken",draw:[]});
        go("area");
      });
      const drawingTools=page.locator("#map #draw-actions");
      for(const width of [760,1280]){
        await page.setViewportSize({width,height:640});
        const mapBox=await page.locator("#map").boundingBox();
        const x=mapBox.x+mapBox.width/2,y=mapBox.y+mapBox.height/2;
        assert.ok(await drawingTools.isHidden());
        await page.touchscreen.tap(x-50,y+90);
        assert.ok(await drawingTools.isVisible());
        assert.equal(await drawingTools.getByRole("button").count(),3);
        const closePolygon=drawingTools.getByRole("button",{name:"Polygoon sluiten"});
        const confirmArea=saveDraft;
        assert.ok(await closePolygon.isDisabled() && await confirmArea.isDisabled());
        await page.mouse.click(x+50,y+90);
        await page.mouse.click(x,y);
        const tools=await drawingTools.boundingBox();
        assert.ok(tools.x>=mapBox.x && tools.x+tools.width<=mapBox.x+mapBox.width);
        assert.ok(tools.y>=mapBox.y && tools.y+tools.height<=mapBox.y+mapBox.height);
        assert.ok(Math.abs(tools.x+tools.width/2-x)<2 && tools.y+tools.height<y,
          JSON.stringify({ width, mapBox, tools, lastPoint: [x,y] }));
        await page.mouse.move(x+50,y+120);
        assert.deepEqual(await drawingTools.boundingBox(),tools);
        for(const button of await drawingTools.getByRole("button").all()){
          const bounds=await button.boundingBox();
          assert.ok(bounds.width>=36 && bounds.width<=40 && bounds.height>=36 && bounds.height<=40);
        }
        assert.ok(await closePolygon.isEnabled() && await confirmArea.isDisabled());
        await closePolygon.tap();
        assert.equal(await page.evaluate(()=>S.run.area.draw.length),3);
        assert.deepEqual(await drawingTools.boundingBox(),tools);
        await page.waitForFunction(()=>areaConfirmed(S.run));
        assert.ok(await closePolygon.isDisabled() && await confirmArea.isEnabled());
        assert.ok(await page.locator("#drawbar").isHidden());
        await drawingTools.getByRole("button",{name:"Sluiting ongedaan maken"}).press("Enter");
        assert.equal(await page.evaluate(()=>S.run.area.closed),false);
        await drawingTools.getByRole("button",{name:"Opnieuw tekenen"}).click();
        assert.ok(await drawingTools.isHidden());
      }
    }
    await page.evaluate(()=>{S.run=freshRun("new");go("home");});
    for (const [preview, firstField] of [
      [{format:"aa-en-maas",name:"Bron.gdb",count:1,columns:["ZOMER"],
        classification_examples:{RIBASIM:["Inlaat"],FUNCTIE:["Verdelen"]}}, "#import-classification"],
      [{format:"points",name:"Punten.shp",layers:[{name:"punten",count:1,columns:["code"],
        examples:{code:["P1"]},sample:[{code:"P1"}]}]}, "#import-layer"],
    ]) {
      await page.evaluate(preview=>importWaterverdeling(preview),preview);
      assert.equal(await page.locator(firstField).count(),1);
      assert.ok(await page.locator(".import-form").evaluate(form=>{
        const fields=[...form.querySelectorAll("label.field select")].filter(el=>el.offsetWidth).map(el=>el.getBoundingClientRect());
        const submit=document.querySelector("#dlgfoot .primary").getBoundingClientRect();
        return fields.length>0&&fields.every((r,i)=>Math.abs(r.left-fields[0].left)<1&&(!i||r.top>=fields[i-1].bottom))&&submit.bottom<=innerHeight;
      }));
      assert.equal(await page.locator(":focus").getAttribute("id"),firstField.slice(1));
      await page.getByRole("button",{name:"Annuleren",exact:true}).click();
    }
    await page.evaluate(() => {
      S.run = freshRun("new");
      S.run.status = "voltooid";
      S.run.source = "D:/data/Peelkanaal.gpkg";
      S.run.wvOwned = true;
      for (const code of ["zomer", "winter", "zomer_droog"]){
        const scenario=S.run.scenarios.find(s=>s.code===code);
        if(scenario)scenario.available=true;
        else addRunScenario(code);
      }
      const points = [
        ["INL-Peelkanaal", 350, 295],
        ["INL-Sluis", 445, 295],
        ["INL-Zijtak", 345, 395],
        ["DRL-Kanaal", 455, 310],
        ["DRL-Beek", 425, 390],
      ];
      S.run.points = points.map(([code, x, y]) =>
        pt(code, code, "doorlaat", "verdelen", "m3/s", "", "", "", x, y)
      );
      S.run.groups = [{
        id: "G", kind: "koppeling", name: "Peelkanaal", spot: true, x: 400, y: 350,
        ins: ["INL-Peelkanaal", "INL-Sluis", "INL-Zijtak"], outs: ["DRL-Kanaal", "DRL-Beek", "RWS"],
        pos: {RWS: [355, 410]},
        rules: {
          zomer: {active: true, r: {
            "DRL-Kanaal": {regel: "m3/s", v: 0.5},
            "DRL-Beek": {regel: "restant"},
            RWS: {regel: "dicht"},
          }},
          winter: {active: false, r: {}},
          zomer_droog: {active: true, r: {
            "DRL-Kanaal": {regel: "m3/s", v: 1.5, prio: 1},
            "DRL-Beek": {regel: "restant"},
            RWS: {regel: "m3/s", v: 2, prio: 2},
          }},
        },
      }];
      S.run.wvSaved = true;
      openGroup("G");
    });
    const panel = page.locator("#body");
    const table = panel.getByRole("table", {name: "Verdeelregels"});
    const scenarioSelect = page.locator("#map-scenario");
    assert.equal(await page.locator("#foot [data-act=savewv]").count(), 0);
    const saved = () => page.evaluate(() => S.run.wvSaved);
    const heading = panel.getByRole("heading", {level: 2});
    assert.ok(await page.locator("#map-scenario").isVisible());
    const row = destination => table.locator('tr[data-connection="' + destination + '"]');
    const cell = (destination, scenario = "zomer") =>
      row(destination).locator('[data-vp-cell][data-scenario="' + scenario + '"]');
    const field = (name, scenario) => cell(name, scenario).locator(".vp-value");
    const kind = (name, scenario) => cell(name, scenario).locator("select");
    const assertCell = async (name, value, rule) => {
      if (value !== null) assert.equal(await field(name).inputValue(), value);
      assert.equal(await kind(name).inputValue(), rule);
    };
    const focused = locator => locator.evaluate(element => element === document.activeElement);
    const groupState = () => page.evaluate(() => JSON.parse(JSON.stringify(S.run.groups[0])));
    async function assertTableInView() {
      const [tableRect, panelRect] = await Promise.all([table.boundingBox(), panel.boundingBox()]);
      assert.ok(tableRect.x >= panelRect.x && tableRect.x + tableRect.width <= panelRect.x + panelRect.width + 1);
      const viewport=page.locator("#step-water");
      assert.ok(await viewport.evaluate(el=>el.clientWidth>=el.scrollWidth));
      for(const row of [table.locator("thead"), table.locator("tbody tr").last()]){
        await row.scrollIntoViewIfNeeded();
        const box=await row.boundingBox(), bounds=await viewport.boundingBox();
        assert.ok(box.y>=bounds.y-1 && box.y+box.height<=bounds.y+bounds.height+1);
      }
      assert.equal(await panel.locator("[data-step]").count(),5);
      assert.equal(await page.evaluate(()=>window.scrollY),0);
    }

    await assertTableInView();
    const removeGroup = panel.getByRole("button", {name: "Verdeelregel verwijderen", exact: true});
    assert.equal(await removeGroup.count(), 1);
    assert.equal(await panel.locator(".vrtop").getByRole("button", {name: "Verdeelregel verwijderen"}).count(), 1);
    assert.ok((await removeGroup.boundingBox()).x > (await heading.boundingBox()).x);
    await removeGroup.click();
    await page.getByRole("dialog").getByRole("button",{name:"Annuleren"}).click();
    assert.equal(await heading.innerText(), "Peelkanaal");
    const layout = await table.evaluate(t => ({
      width:t.getBoundingClientRect().width, pane:document.querySelector("#body").clientWidth,
      border:getComputedStyle(t.querySelector("tbody tr[data-connection] td")).borderBottomWidth,
    }));
    assert.ok(layout.width >= layout.pane * 0.85);
    assert.ok(parseFloat(layout.border)<=1);
    const placement=panel.locator(".vp-overview .bar").first();
    assert.deepEqual((await placement.getByRole("button").allTextContents()).map(s=>s.trim()),["Aanvoer kiezen","Bestemming kiezen"]);
    assert.deepEqual((await table.getByRole("columnheader").allTextContents()).slice(0,2), ["Punt","Rol"]);
    const column = (name,index) => row(name).locator(":scope > :is(td,th)").nth(index);
    assert.equal(await column("INL-Peelkanaal",0).locator("input").inputValue(), "INL-Peelkanaal");
    assert.equal(await column("INL-Peelkanaal",1).innerText(), "aanvoer");
    assert.equal(await column("DRL-Kanaal",1).innerText(), "bestemming");
    assert.equal(await column("DRL-Kanaal",0).locator("input").inputValue(), "DRL-Kanaal");
    const inButton = await panel.locator("[data-linkstep=in]").boundingBox();
    const outButton = await panel.locator("[data-linkstep=out]").boundingBox();
    assert.ok(inButton.height >= 28 && outButton.height >= 28);
    assert.ok(outButton.x >= inButton.x + inButton.width);
    assert.equal(inButton.y, outButton.y);
    const [panelBox, mapBox] = await Promise.all([
      page.locator("#panel").boundingBox(), page.locator("#mapwrap").boundingBox(),
    ]);
    assert.ok(mapBox.x + mapBox.width <= panelBox.x + 1, "De kaart blijft links van het formulier.");
    assert.ok(Math.abs(panelBox.y - mapBox.y) < 1, "Het formulier en de kaart beginnen op dezelfde hoogte.");
    assert.ok(await panel.locator(".vrname h2").isVisible());
    assert.equal(await column("INL-Peelkanaal",0).locator("input").evaluate(
      el => getComputedStyle(el).fontWeight
    ), "600", "Een bewerkbare puntnaam blijft halfvet.");
    assert.ok(await page.locator("#panel").evaluate(p => (p.compareDocumentPosition(document.querySelector("#mapwrap")) & Node.DOCUMENT_POSITION_PRECEDING) !== 0));
    assert.equal(await panel.getByRole("table").count(), 1);
    assert.equal(await table.locator("thead").count(), 1);
    assert.equal(await table.locator("tbody").count(), 1);
    assert.equal(await table.getByRole("columnheader",{name:"Rol"}).count(),1);
    assert.deepEqual(await table.locator("td.rol").allTextContents(),
      ["aanvoer","aanvoer","aanvoer","bestemming","bestemming","bestemming"]);
    for (const side of ["in", "out"]) {
      const connections = table.locator('tr[data-group-side="' + side + '"][data-connection]');
      assert.equal(await connections.count(), 3);
      assert.equal(await connections.locator('[data-gdel]').count(), 3);
      await connections.last().scrollIntoViewIfNeeded();
      const last = await connections.last().boundingBox();
      assert.ok(last.y + last.height <= panelBox.y + panelBox.height);
    }
    assert.doesNotMatch(await table.innerText(), /in gebruik/i);
    for (const scenario of ["zomer", "winter", "zomer_droog"]) {
      const toggle = table.getByRole("checkbox", {name: scenario + ": verdeelregel gebruiken", exact: true});
      assert.equal(await toggle.isChecked(), scenario !== "winter");
      assert.equal(await toggle.locator("..").innerText(), await page.evaluate(k=>scenarioLabel(k),scenario));
    }
    for (const label of ["Aanvoer kiezen", "Bestemming kiezen"]) {
      assert.match(await panel.innerText(), new RegExp(label));
    }
    assert.equal(await panel.getByRole("button", {name: /^(⋯|Plek verplaatsen|Regels)$/}).count(), 0);
    assert.equal(await table.getByRole("button", {name: "Toepassen", exact: true}).count(), 0);
    assert.equal(await cell("DRL-Kanaal", "winter").count(), 0);
    await assertCell("DRL-Kanaal", "0,5", "m3/s");
    await assertCell("DRL-Beek", null, "restant");
    await assertCell("RWS", "0", "m3/s");
    const priority = row("DRL-Kanaal").locator('[data-priority-scenario="zomer_droog"] input');
    const priorityHeader = table.locator('th[data-priority-scenario="zomer_droog"]');
    assert.equal(await priorityHeader.innerText(), "Volgorde");
    assert.equal(await priority.inputValue(), "1");
    assert.equal(await table.getByRole("columnheader",{name:"Volgorde",exact:true}).count(),1);
    const [ruleBox, priorityBox] = await Promise.all([
      kind("DRL-Kanaal", "zomer_droog").boundingBox(), priority.boundingBox(),
    ]);
    assert.ok(priorityBox.x >= ruleBox.x + ruleBox.width);
    assert.ok(Math.abs(ruleBox.y-priorityBox.y) <= 1);
    assert.equal(await scenarioSelect.inputValue(), "");
    assert.equal(await page.locator(".vp-map-rule").count(), 0);
    assert.equal(await saved(), true);

    await panel.locator("#vp-rename").click();
    const name = panel.locator("#vp-name");
    assert.equal(await focused(name), true);
    await name.fill("Onbewaard");
    await name.press("Escape");
    assert.equal(await name.count(), 0);
    assert.equal(await heading.innerText(), "Peelkanaal");
    assert.equal(await saved(), true);
    await panel.locator("#vp-rename").click();
    await name.fill("Peelkanaal benedenstrooms");
    await name.press("Enter");
    assert.equal(await name.count(), 0);
    assert.equal(await heading.innerText(), "Peelkanaal benedenstrooms");
    assert.equal((await groupState()).name, "Peelkanaal benedenstrooms");
    assert.equal(await saved(), false);
    assert.equal(saves.length, 0);

    const rulesBefore = (await groupState()).rules;
    await field("DRL-Kanaal").fill("1,5");
    await field("DRL-Kanaal").press("Tab");
    await assertCell("DRL-Kanaal", "1,5", "m3/s");
    const updated = (await groupState()).rules;
    assert.equal(updated.zomer.r["DRL-Kanaal"].v, 1.5);
    assert.deepEqual(updated.zomer.r["DRL-Beek"], rulesBefore.zomer.r["DRL-Beek"]);
    assert.deepEqual(updated.zomer.r.RWS, rulesBefore.zomer.r.RWS);
    assert.deepEqual(updated.winter, rulesBefore.winter);
    assert.deepEqual(updated.zomer_droog, rulesBefore.zomer_droog);
    assert.equal(await saved(), false);
    assert.ok(await saveDraft.evaluate(el=>el.classList.contains("dirty")));
    assert.equal(saves.length, 0);

    const example = panel.locator("#vp-example");
    await example.getByText("Rekenvoorbeeld", {exact: true}).click();
    assert.equal(await example.evaluate(element => element.open), true);
    assert.equal(await example.locator("[data-example-inlet]").count(), 3);
    assert.match(await example.innerText(), /8,5 m³\/s/);
    await assertCell("DRL-Kanaal", "1,5", "m3/s");
    const scenarioExample=example.getByLabel("Scenario",{exact:true});
    await scenarioExample.selectOption("winter");
    assert.match(await example.innerText(), /staat uit in dit scenario/);
    await scenarioExample.selectOption("zomer");
    const finalExampleRow = example.getByRole("list").getByRole("listitem").last();
    await finalExampleRow.scrollIntoViewIfNeeded();
    const exampleRowBox = await finalExampleRow.boundingBox();
    assert.ok(exampleRowBox.y >= 0 && exampleRowBox.y + exampleRowBox.height <= 640);
    assert.deepEqual(await page.locator("#mapwrap").boundingBox(), mapBox);
    assert.equal(await page.evaluate(() => window.scrollY), 0);
    assert.equal(await panel.evaluate(element => element.scrollWidth <= element.clientWidth), true);
    await table.scrollIntoViewIfNeeded();

    await field("DRL-Kanaal").fill("");
    await field("DRL-Kanaal").press("Tab");
    assert.equal(await cell("DRL-Kanaal").getByRole("alert").innerText(), "Vul een waarde in.");
    await kind("DRL-Kanaal").selectOption("%");
    await field("DRL-Kanaal").fill("120");
    await field("DRL-Kanaal").press("Tab");
    assert.equal(await cell("DRL-Kanaal").getByRole("alert").innerText(), "Een percentage is hoogstens 100.");
    assert.ok(await page.evaluate(()=>distributionErrors(S.run,new Set(["zomer"])).length));
    await kind("DRL-Kanaal").selectOption("m3/s");
    await field("DRL-Kanaal").fill("1,5");
    await field("DRL-Kanaal").press("Enter");
    await assertCell("DRL-Kanaal", "1,5", "m3/s");
    await kind("DRL-Beek").selectOption("%");
    await field("DRL-Beek").fill("20");
    await field("DRL-Beek").press("Enter");
    assert.match(await example.innerText(), /6,5 m³\/s/);
    await example.getByText("Rekenvoorbeeld", {exact: true}).click();
    await table.scrollIntoViewIfNeeded();
    await assertTableInView();

    const before = await page.evaluate(() => ({rules: JSON.stringify(S.run.groups[0].rules), saved: S.run.wvSaved}));
    await scenarioSelect.selectOption("zomer");
    assert.ok(await page.locator(".vp-map-rule").count() >= 3);
    await scenarioSelect.selectOption("winter");
    assert.equal(await page.locator('[data-flow=out][opacity="0.4"][stroke-dasharray="9 6"]').count(), 3);
    await scenarioSelect.selectOption("");
    assert.equal(await page.locator(".vp-map-rule").count(), 0);
    assert.deepEqual(await page.evaluate(() => ({
      rules: JSON.stringify(S.run.groups[0].rules), saved: S.run.wvSaved,
    })), before);

    const connectionRow = row("DRL-Kanaal");
    const connectionName = connectionRow.getByRole("textbox", {name: "Naam aansluiting DRL-Kanaal", exact: true});
    assert.equal(await connectionRow.locator(".vp-connection").count(), 1);
    assert.equal(await connectionName.inputValue(), "DRL-Kanaal");
    const originalHeight = (await connectionRow.boundingBox()).height;
    await connectionName.click();
    assert.equal(await connectionRow.evaluate(element => element.classList.contains("vp-selected")), true);
    assert.equal((await connectionRow.boundingBox()).height, originalHeight);
    assert.equal(await connectionRow.locator(".vp-connection").count(), 1);
    assert.equal(await panel.locator("#pf-van, #pf-naar, #pf-code").count(), 0);
    await connectionName.fill("Kanaal west");
    await connectionName.press("Tab");
    assert.equal(await connectionName.inputValue(), "Kanaal west");
    assert.equal((await groupState()).bindings["DRL-Kanaal"].label, "Kanaal west");
    await connectionName.fill("DRL-Beek");
    await connectionName.press("Enter");
    assert.equal(await connectionName.inputValue(), "Kanaal west");
    assert.equal((await groupState()).bindings["DRL-Kanaal"].label, "Kanaal west");
    await connectionName.fill("DRL-Kanaal");
    await connectionName.press("Tab");
    assert.equal(await page.locator('[data-map-destination="DRL-Kanaal"][stroke-width="5"]').count(), 1);
    await page.evaluate(() => {
      const arrow = document.querySelector('[data-map-destination="DRL-Beek"][stroke="transparent"]');
      mapClick({target: arrow});
    });
    assert.equal(await row("DRL-Beek").evaluate(element => element.classList.contains("vp-selected")), true);

    await page.evaluate(() => { M.z = 13; drawMap(); });
    const mapView = () => page.evaluate(() => [M.z, M.c]);
    for (const [label, step] of [["Aanvoer kiezen", "in"], ["Bestemming kiezen", "out"]]) {
      const previous = await mapView();
      await panel.getByRole("button", {name: label, exact: true}).click();
      assert.equal(await page.evaluate(() => S.linkStep), step);
      if (step === "out") {
        assert.match(await page.locator("#drawbar").innerText(), /Klik buiten het netwerk voor RWS of ander water/);
      }
      await page.locator("#drawbar [data-act=linkstop]").click();
      assert.equal(await page.evaluate(() => S.linkStep), null);
      assert.deepEqual(await mapView(), previous);
    }

    await kind("DRL-Beek").selectOption("max");
    await field("DRL-Beek").fill("2");
    await field("DRL-Beek").press("Tab");
    await assertCell("DRL-Beek", "2", "max");
    await page.evaluate(()=>{S.run.area.confirmed=areaSelection(S.run.area);go("home");});
    await saveDraft.click();
    await page.waitForFunction(() => S.run.wvSaved);
    assert.equal(saves.length, 1);
    assert.equal(saves[0].run.groups[0].rules.zomer.r["DRL-Beek"].regel, "max");
    assert.ok(await saveDraft.isDisabled());
    await page.evaluate(()=>openGroup("G"));
    assert.ok(await page.locator("[data-step=water][aria-expanded=true]").isVisible());
    assert.equal(await saved(), true);
    assert.ok(await saveDraft.isDisabled());
    if(distributionOnly){
      assert.deepEqual(errors,[]);
      return;
    }

    await page.evaluate(() => {
      S.run.points.push(
        pt("nieuwe-aanvoer", "INL-Nieuw", "doorlaat", "verdelen", "m3/s", "", "", "", 380, 330),
        pt("nieuwe-afvoer", "DRL-Bestaand", "doorlaat", "verdelen", "%", "", "", "", 400, 380, {
          zomer: {v: 10, status: ""},
        })
      );
      M.z = 13;
      drawMap();
    });
    const newPoint = page.locator('[data-pt="nieuwe-aanvoer"]');
    assert.ok(await newPoint.evaluate(el=>Number(getComputedStyle(el).opacity)<0.5));
    const pickPoint = id => page.evaluate(id => {
      const target = document.querySelector('[data-pt="' + id + '"]');
      const box = target.getBoundingClientRect();
      mapClick({target, clientX: box.x + box.width / 2, clientY: box.y + box.height / 2});
    }, id);
    await panel.getByRole("button", {name: "Aanvoer kiezen", exact: true}).click();
    await pickPoint("nieuwe-aanvoer");
    assert.equal(await newPoint.evaluate(el=>getComputedStyle(el).opacity),"1");
    assert.equal(await table.locator('tr[data-group-side="in"][data-connection="INL-Nieuw"]').count(), 1);
    assert.equal(await page.evaluate(() => S.linkStep), null);
    await panel.getByRole("button", {name: "Bestemming kiezen", exact: true}).click();
    await pickPoint("nieuwe-afvoer");
    assert.match(await page.locator("#dlgbody").innerText(), /De onderstaande regels verdwijnen uit de puntenlijst/);
    await page.getByRole("button", {name: "Verdeelregel gebruiken"}).click();
    assert.equal(await table.locator('tr[data-group-side="out"][data-connection="DRL-Bestaand"]').count(), 1);
    assert.equal(await page.evaluate(() => S.linkStep), null);
    assert.deepEqual(await page.evaluate(() => ({
      value: S.run.groups[0].rules.zomer.r["DRL-Bestaand"],
      ownRule: S.run.points.at(-1).vals.zomer,
      skipped: skipped(S.run.groups[0], "zomer", "DRL-Bestaand"),
    })), {value: {regel: "%", v: 10}, ownRule: undefined, skipped: false});

    await page.evaluate(() => {
      const group = S.run.groups[0];
      group.rules.winter.r.RWS = {regel: "%", v: 30};
      group.rules.winter.members = ["RWS"];
      group.skip = {winter: ["RWS"]};
      group.bindings = {RWS: {code: "RWS", bestemming: "rws", label: "Rijkswater (RWS)"}};
      render();
    });
    await page.evaluate(() => {
      const group = S.run.groups[0];
      group.rules.zomer.in = {"INL-Sluis": {regel: "%", v: 55}};
      group.rules.winter.in = {"INL-Sluis": {regel: "m3/s", v: 1.25}};
      group.rules.zomer_droog.in = {"INL-Sluis": {regel: "%", v: 40}};
      render();
    });
    const undo = panel.getByRole("button", {name: "Ongedaan maken", exact: true});
    const beforeRemove = await groupState();
    await row("INL-Sluis").getByRole("button", {name: "INL-Sluis uit de inlaten verwijderen"}).click();
    assert.equal(await row("INL-Sluis").count(), 0);
    for (const rules of Object.values((await groupState()).rules)) assert.equal(rules.in?.["INL-Sluis"], undefined);
    await undo.click();
    assert.deepEqual(await groupState(), beforeRemove);
    const removeRws = row("RWS").getByRole("button", {name: "RWS uit de uitlaten verwijderen"});
    await removeRws.click();
    assert.equal(await page.locator("#dlg").evaluate(dialog => dialog.open), false);
    assert.equal(await row("RWS").count(), 0);
    const removed = await groupState();
    assert.ok(!removed.outs.includes("RWS") && !removed.pos.RWS && !removed.bindings.RWS);
    for (const rules of Object.values(removed.rules)) assert.equal(rules.r?.RWS, undefined);
    assert.ok(!removed.rules.winter.members.includes("RWS"));
    assert.ok(!removed.skip.winter.includes("RWS"));
    await undo.click();
    assert.deepEqual(await groupState(), beforeRemove);
    assert.equal(await row("RWS").count(), 1);

    for (const destination of ["DRL-Bestaand", "RWS"]) {
      await row(destination).locator("[data-gdel]").click();
    }
    const beforeSole = await groupState();
    const removeLastButOne = row("DRL-Beek").locator("[data-gdel]");
    await removeLastButOne.click();
    const soleRule = beforeSole.rules.zomer.r["DRL-Kanaal"];
    assert.equal(await kind("DRL-Kanaal").inputValue(), soleRule.regel);
    await undo.click();
    assert.deepEqual(await groupState(), beforeSole);
    await removeLastButOne.click();
    for (const [rule, amount] of [["m3/s", 2], ["m3/s", 0], ["%", 40], ["max", 1.5]]) {
      const expected = await page.evaluate(([regel, v]) => {
        S.run.groups[0].rules.zomer.r["DRL-Kanaal"] = {regel, v};
        render();
        return inputData().groups[0].rules.zomer.r["DRL-Kanaal"];
      }, [rule, amount]);
      assert.deepEqual(expected, {regel: rule, v: amount});
      await assertCell("DRL-Kanaal", String(amount).replace(".", ","), rule);
    }
    await page.evaluate(() => { delete S.run.groups[0].rules.zomer.r["DRL-Kanaal"]; render(); });
    assert.equal(await kind("DRL-Kanaal").inputValue(), "restant");
    assert.deepEqual(await page.evaluate(() => inputData().groups[0].rules.zomer.r["DRL-Kanaal"]), {regel: "restant"});

    await page.evaluate(() => {
      const group = S.run.groups[0];
      for (let index = 1; index <= 45; index++) {
        const code = "Extra-" + index;
        S.run.points.push(pt(code, code, "doorlaat", "verdelen", "m3/s", "", "", "", 420, 355));
        group.outs.push(code);
      }
      render();
    });
    assert.equal(await table.locator('tr[data-group-side="out"][data-connection]').count(), 46);
    const last = row("Extra-45");
    await last.scrollIntoViewIfNeeded();
    const lastBox = await last.boundingBox();
    assert.ok(lastBox.y >= 0 && lastBox.y + lastBox.height <= 640);
    assert.equal(await page.evaluate(() => window.scrollY), 0);
    assert.ok(await page.locator("#foot").isHidden());
    const scrollLayout = await panel.evaluate(element => ({
      body: element.scrollTop > 0,
      nested: [...element.querySelectorAll("*")].some(child => child.scrollTop > 0),
      width: element.scrollWidth,
      client: element.clientWidth,
    }));
    assert.ok(scrollLayout.body || scrollLayout.nested, "De aansluitingen scrollen binnen het paneel.");
    assert.ok(scrollLayout.width <= scrollLayout.client, "De groepstabel past horizontaal.");
    await page.locator('#all-rules').click();
    const groupLink = panel.locator("[data-grpsel]",{hasText:"Peelkanaal benedenstrooms"});
    await page.evaluate(()=>{M.z=7; M.c=[5.3,52.1]; drawMap();});
    await groupLink.click();
    assert.equal(await heading.innerText(),"Peelkanaal benedenstrooms");
    assert.ok(await page.evaluate(()=>M.z>7));
    await page.locator('#all-rules').click();
    await page.locator("[data-wtab=pt]").click();
    const listMap = await page.locator("#mapwrap").boundingBox();
    assert.equal(listMap.x, mapBox.x, "De kaart blijft links bij teruggaan naar de puntenlijst.");
    const listPanel = await page.locator("#panel").boundingBox();
    assert.ok(await page.locator("#map-scenario").isVisible(), "Kies ook bij de punten het scenario op de kaart.");
    assert.ok(Math.abs(listPanel.width - panelBox.width) <= 1, "De puntenlijst en het verdeelpunt gebruiken dezelfde paneelbreedte.");
    await page.evaluate(() => {
      const scenario = S.run.scenarios.find(s=>s.code==="zomer");
      const point = S.run.points[0];
      point.vals[scenario.code] = {v: 2, eenheid: "%", functie: "verdelen"};
      S.run.scenarios = [scenario];
      S.run.points = [point];
      S.run.groups = [];
      render();
    });
    if(!await page.evaluate(()=>W().edit))await panel.locator('[data-wa=edit]').click();
    const pointList=panel.locator('#distribution-list table');
    const alignment = await pointList.evaluate(table => {
      const center = element => {
        const {y, height} = element.getBoundingClientRect();
        return y + height / 2;
      };
      const row = table.tBodies[0].rows[0];
      return {
        headers: [...table.tHead.rows[0].cells].map(center),
        labels: [...table.querySelectorAll("th button")].map(center),
        fields: [...row.querySelectorAll("[data-wf]")].map(center),
        overflow: table.parentElement.scrollWidth - table.parentElement.clientWidth,
      };
    });
    assert.ok(alignment.fields.length>=3);
    assert.ok(Math.max(...alignment.headers) - Math.min(...alignment.headers) <= 1);
    assert.ok(Math.max(...alignment.labels) - Math.min(...alignment.labels) <= 1);
    assert.ok(Math.max(...alignment.fields) - Math.min(...alignment.fields) <= 1);
    assert.equal(alignment.overflow, 0);
    await page.evaluate(() => {
      const group = {
        id: "alignment", name: "Verdeling", ins: [S.run.points[0].code], outs: [],
        rules: {[S.run.scenarios[0].code]: {active: true, r: {}}},
      };
      S.run.groups = [group];
      render();
    });
    const linkedAlignment = await pointList.locator("[data-grpsel]").first().evaluate(link => {
      const center = element => {
        const {y, height} = element.getBoundingClientRect();
        return y + height / 2;
      };
      return Math.abs(center(link) - center(link.closest("tr").querySelector("[data-wf=t]")));
    });
    assert.ok(linkedAlignment <= 1);
    await page.evaluate(() => {
      const [inlet, outletA, outletB]=["Bron","Uit A","Uit B"];
      const scenario=S.run.scenarios[0].code;
      S.run.groups=[{
        id:"balance",name:"Verdeelproef",spot:true,x:400,y:350,
        ins:[inlet],outs:[outletA,outletB],pos:{},rules:{[scenario]:{
          active:true,in:{[inlet]:{regel:"m3/s",v:5}},
          r:{[outletA]:{regel:"m3/s",v:1,prio:1},[outletB]:{regel:"m3/s",v:1,prio:2}},
        }},
      }];
      openGroup("balance");
    });
    await example.getByText("Rekenvoorbeeld", {exact: true}).click();
    const available=example.locator("[data-example-inlet]");
    assert.equal(await available.inputValue(), "10");
    const balance=async(label,value)=>{
      const result=await page.evaluate(()=>distributionExample(S.run.groups[0],S.run.scenarios[0].code));
      if(label==="Te verdelen na de inlaten"){assert.equal(result.supply,Number(value));return;}
      const text=await example.innerText();
      if(label==="Onverdeeld")assert.ok(text.includes(value+" m³/s krijgt geen bestemming"),text);
      else if(label==="Regionaal")assert.ok(text.includes(value+" m³/s gaat niet naar de verdeelregel"),text);
      else assert.ok(text.includes(label+" krijgt "+value+" m³/s"),text);
    };
    await balance("Te verdelen na de inlaten","5");
    await balance("Uit A","1");
    await balance("Uit B","1");
    await balance("Onverdeeld","3");
    await balance("Regionaal","5");
    await available.fill("4");
    await balance("Te verdelen na de inlaten","4");
    await balance("Onverdeeld","2");
    assert.doesNotMatch(await example.innerText(), /gaat niet naar de verdeelregel/);
    await kind("Bron").selectOption("%");
    await field("Bron").fill("50");
    await field("Bron").press("Enter");
    await balance("Te verdelen na de inlaten","2");
    await balance("Regionaal","2");
    await kind("Bron").selectOption("max");
    await field("Bron").fill("3");
    await field("Bron").press("Enter");
    await balance("Te verdelen na de inlaten","3");
    await balance("Onverdeeld","1");
    const screens = {
      home:"afwateringseenheden/#starten", area:"afwateringseenheden/#gebied-kiezen", network:"afwateringseenheden/#waternetwerk-kiezen",
      brand:"afwateringseenheden-instellen/#extra-duikers-en-waterlopen-inbranden", settings:"afwateringseenheden-instellen/#hoofdbestand-of-hoogtebron-kiezen",
      points:"waterverdeling/", scenarios:"afvoerkaarten/",terrain:"afwateringseenheden/#hoogtebron",
      upstream:"afstroomgebieden/", script:"afwateringseenheden/#run-controleren-en-starten",
    };
    for (const width of [1280,1600]) {
      await page.setViewportSize({width,height:640});
      const firstPanelX = (await panel.boundingBox()).x;
      for (const [view,topic] of Object.entries(screens)) {
        await page.evaluate(view=>{
          const r=S.run=freshRun("new");
          if(["points","scenarios","upstream"].includes(view))Object.assign(r,{basis:'test',status:'voltooid'});
          go(view);
        },view);
        const title=page.locator("#run-toolbar");
        const help=title.locator("#run-help a");
        assert.equal(await help.getAttribute("target"),"_blank");
        assert.ok((await help.getAttribute("href")).endsWith("/produceren/"+topic),view);
        assert.ok(Math.abs((await panel.boundingBox()).x-firstPanelX)<=1,view);
        const geometry = await title.evaluate(element=>{
          const h=element.querySelector(".rpath:not([hidden])"), a=element.querySelector("#run-help a");
          const r=h.getBoundingClientRect(), l=a.getBoundingClientRect();
          return {font:getComputedStyle(h).fontFamily,size:getComputedStyle(h).fontSize,
            y:r.y+r.height/2-(l.y+l.height/2), spread:l.right-element.getBoundingClientRect().right};
        });
        assert.match(geometry.font,/Segoe UI/);
        assert.ok(parseFloat(geometry.size)>=12);
        assert.ok(Math.abs(geometry.y)<=2,view);
        assert.ok(geometry.spread<=0,view);
        assert.ok(await panel.evaluate(el=>el.scrollWidth<=el.clientWidth),view);
        if(view==="terrain"){
          const heightSource = page.locator("[name=ahn]");
          assert.deepEqual(await heightSource.evaluateAll(items=>items.map(el=>el.value)),["latest","4","5","6"]);
          assert.ok(await heightSource.first().isChecked());
        }
        }
      }
    await page.setViewportSize({width:1280,height:640});
    await page.evaluate(()=>{go("home");S.run.wvSaved=false;});
    await page.getByRole("button",{name:"Wissel van run",exact:true}).click();
    await newRun.click();
    const dialog=page.getByRole("dialog");
    const box=await dialog.boundingBox();
    for(const action of await dialog.getByRole("button").all()){
      const bounds=await action.boundingBox();
      assert.ok(bounds.x>=box.x && bounds.x+bounds.width<=box.x+box.width,
        "Alle acties blijven volledig binnen de dialoog");
    }
    await dialog.getByRole("button",{name:"Annuleren",exact:true}).click();
    assert.equal(await dialog.count(),0);
    assert.equal(await page.evaluate(()=>S.run.wvSaved),false);
    // Een omschrijving is geen verwijzing. Controleer alleen actieve, expliciete codes.
    const pointChecks=await page.evaluate(()=>{
      const run=freshRun("new");
      run.basis="D:/testbasis";
      run.status="voltooid";
      run.scenarios=[{code:"zomer",calc:true},{code:"winter",calc:false}];
      LINES=[{source:"hydroobject:38.Hydroobject.34"}];
      const point={code:"P",waterloop:"RWZI Oijen",van:"",naar:"",aansl:"",
        vals:{zomer:{v:0.4},winter:{v:0}}};
      run.points=[point];
      const check=()=>waterwayLinks(run,run.scenarios.filter(s=>s.calc));
      const description=check();
      point.van="vervallen";
      const absent=check();
      point.vals.zomer.van_waterloop="38.Hydroobject.34";
      const override=check();
      point.vals.zomer.naar_waterloop="vervallen";
      const wrongTarget=check();
      point.vals.zomer.status="te beoordelen";
      const deferred=check();
      run.scenarios[1].calc=true;
      const zero=check();
      point.aansl="te beoordelen";
      const review=check();
      point.uit=true;
      const switchedOff=check();
      delete point.uit;
      point.aansl="";point.van="";
      run.groups=[{name:"Groep",ins:["P"],outs:[],rules:{zomer:{active:true}}}];
      const group=check();
      return {description,absent,override,wrongTarget,deferred,zero,review,switchedOff,group};
    });
    for(const key of ["description","override","switchedOff","group"])assert.deepEqual(pointChecks[key],[],key);
    for(const key of ["absent","wrongTarget","zero","deferred","review"])assert.equal(pointChecks[key].length,1,key);
    const sourceChange=await page.evaluate(()=>{
      const run=freshRun("new");
      run.basis="D:/testbasis";
      run.status="voltooid";
      run.scenarios=[{code:"zomer",calc:true}];
      run.points=[{code:"EX121",van:"hydroobject:38.Hydroobject.889",vals:{}}];
      const group={name:"Grote Pand",ins:["EX121"],outs:[],bindings:{EX121:{label:"Vossenbeemd"}},
        rules:{zomer:{active:true}}};
      run.groups=[group];
      LINES=[{source:" hydroobject:38.Hydroobject.2010450 "}];
      const checked=()=>waterwayLinks(run,run.scenarios.filter(s=>s.calc));
      const missing=checked();
      run.points[0].van="38.Hydroobject.889; 38.Hydroobject.2010450";
      const partial=checked();
      run.points[0].van="38.Hydroobject.2010450";
      const matched=checked();
      group.ins=[];
      group.outs=["EX121"];
      group.rules.zomer.r={EX121:{regel:"m3/s",v:0}};
      run.points[0].naar="hydroobject:38.Hydroobject.889";
      const closed=checked();
      group.skip={zomer:["EX121"]};
      const skipped=checked();
      group.skip={};
      group.bindings.EX121.bestemming="rws";
      const external=checked();
      group.outs=["RWS"];
      run.points[0].code="RWS";
      const physicalRws=checked();
      run.scenarios[0].calc=false;
      return {missing,partial,matched,closed,skipped,external,physicalRws,unchecked:checked()};
    });
    assert.equal(sourceChange.missing.length,1);
    assert.match(sourceChange.missing[0],/Grote Pand.*model/);
    assert.equal(sourceChange.partial.length,1);
    assert.deepEqual(sourceChange.matched,[]);
    assert.equal(sourceChange.closed.length,1);
    assert.deepEqual(sourceChange.skipped,[]);
    assert.deepEqual(sourceChange.external,[]);
    assert.equal(sourceChange.physicalRws.length,1);
    assert.deepEqual(sourceChange.unchecked,[]);
    assert.deepEqual(errors, []);
    console.log("Schermkoppen en hulplinks zijn gelijk uitgelijnd op 1280 en 1600 px.");
    console.log("Verdeelpunt: vernieuwde bediening, F6 en kaartselectie in Edge op 1280 × 640 geslaagd.");
  } finally {
    await browser.close();
  }
}

run().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
