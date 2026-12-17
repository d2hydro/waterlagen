const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { launchOfflineEdge } = require("./offline_edge.cjs");

const web = path.resolve(__dirname, "../../tools/runscript_maken/web");
const origin = "http://runmaker.test";
const runfile = "D:/data/afwateringseenheden/test/run.toml";
const basis = "D:/data/afwateringseenheden/test";

async function checkScenarios() {
  const fixture = JSON.parse(await fs.readFile(process.argv[2], "utf8"));
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    page.setDefaultTimeout(5000);
    const errors = [];
    let saved, imported;
    page.on("pageerror", error => errors.push(error.message));
    await page.route(origin + "/**", async route => {
      const file = new URL(route.request().url()).pathname.slice(1);
      if (file.startsWith("api/")) {
        const action = file.slice(4);
        if (action === "drainage-design-save-run") saved = route.request().postDataJSON().run;
        if (action === "drainage-design-import-input") imported = route.request().postDataJSON();
        const responses = {
          bootstrap: fixture,
          "drainage-design-settings": { datastore: "D:/data" },
          "drainage-design-listed-runs": { runs: [] },
          "drainage-design-save-run": { run_file: runfile },
          "drainage-design-open-run": { run: saved, completed_basis: basis },
          "drainage-design-network": {
            lines: { features: [] }, works: [], previous: [], scope: "waterschap_38",
          },
          "drainage-design-choose": { path: "D:/data/afvoer.tif" },
          "drainage-design-raster-preview": {
            bounds:[5.44,51.58,5.75,51.81],
            png:"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNgYAAAAAMAASsJTYQAAAAASUVORK5CYII=",
          },
          "drainage-design-open-input": {
            format:"points", name:"Bron.gpkg", source:"D:/data/Bron.gpkg",
            layers:[{name:"punten",count:1,columns:["code","soort","unit","ZOMER","Hoogwater"],
              examples:{code:["P1"],soort:["Doorlaat"],unit:["m3/s"],ZOMER:["1.5"],Hoogwater:["2"]}}],
          },
          "drainage-design-import-input": {
            points:[{id:"P1",code:"P1",xy:[5.5,51.5],klass:"doorlaat",functie:"verdelen",eenheid:"m3/s",
              aansl:"",van:"",naar:"",vals:{zomer:{v:1.5},eigen:{v:1.5}}}],
            groups:[],
          },
        };
        return route.fulfill({ json: responses[action] || {} });
      }
      if (file.startsWith("tiles/")) return route.fulfill({ status: 204 });
      return route.fulfill({ path: path.join(web, file) });
    });

    await page.goto(origin + "/drainage_design.html");
    await page.getByRole("button", { name: "Nieuwe run", exact: true }).click();
    await page.evaluate(() => {
      S.run.status = "voltooid";
      S.run.basis = "D:/data/afwateringseenheden/test";
      render();
    });
    const panel = page.locator("#body");
    const scenarioButton = panel.locator('[data-step="2"]');
    const settings = () => scenarioButton.click();
    const done = () => scenarioButton.click();
    const available = label => page.getByRole("checkbox", { name: label + " beschikbaar", exact: true });
    await settings();
    const expected = ["Alles open", "Inlaten dicht", "Winter", "Zomer", "Zomer droog"];
    assert.deepEqual(await page.locator("[data-available]").evaluateAll(nodes =>
      nodes.map(node => node.getAttribute("aria-label"))), expected.map(label => label + " beschikbaar"));
    assert.deepEqual(await page.evaluate(() => S.run.scenarios.map(s =>
      [s.load.mmd, s.factor, s.available, s.calc])),
    [[6, 100, true, false], [6, 100, false, false], [6, 100, false, false],
      [1, 16.67, false, false], [0.1, 5, false, false]]);
    await available("Inlaten dicht").check();
    assert.ok(await panel.locator('[data-act=addinlet]').isVisible());
    await available("Inlaten dicht").uncheck();
    await available("Alles open").uncheck();
    assert.deepEqual(await page.evaluate(() => availableScenarios(S.run)), []);
    await available("Alles open").check();
    await available("Zomer droog").check();

    await page.getByRole("button", {name: "Eigen scenario"}).click();
    const name = page.locator("[data-sc]");
    await name.fill("proef");
    await name.press("Tab");
    await page.evaluate(() => {
      S.run.points = [pt("I", "I1", "inlaat", "inlaten", "m3/s", "", "", "", 1, 2, {proef:{v:1}})];
      S.run.groups = [{
        id:"groep",name:"Pand",x:1,y:2,ins:["I1"],outs:[],pos:{},
        rules:{proef:{active:false,r:{}}},skip:{proef:["I1"]},
      }];
      S.run.analyses.scenario = "proef";
      S.run.analyses.sets = [{name:"set",scenario:"proef",source:"alle-stuwen"}];
      render();
    });
    assert.ok(await available("Inlaten dicht").isEnabled());
    await name.fill("winter");
    await name.press("Tab");
    assert.equal(await name.inputValue(), "proef");
    await name.fill("peil");
    await name.press("Tab");
    assert.deepEqual(await page.evaluate(() => [
      S.run.points[0].vals.peil.v, S.run.groups[0].rules.peil.active,
      S.run.groups[0].skip.peil, S.run.analyses.scenario, S.run.analyses.sets[0].scenario,
    ]), [1, false, ["I1"], "peil", "peil"]);
    await available("peil").uncheck();
    await done();
    assert.ok(await scenarioButton.evaluate(button => button === document.activeElement));
    await panel.locator('[data-step="3B"]').click();
    await page.locator("[data-more=moreDis]").click();
    const shortest = page.getByRole("checkbox", {name: "Bij een onbesliste lus de kortste route nemen"});
    const warnings = page.getByRole("checkbox", {name: "Waarschuwingen vooraf accepteren"});
    assert.ok(await shortest.isChecked());
    assert.equal(await warnings.count(), 0);
    await shortest.uncheck();
    assert.ok(!(await shortest.isChecked()));
    assert.equal(await panel.getByText(/Vergelijk stuwgebieden|QGIS-project per scenario|Resultatenmap/).count(), 0);
    assert.equal(await page.getByRole("checkbox", {name: "Bereken peil"}).count(), 0);
    assert.ok(!(await page.getByRole("checkbox", {name: "Bereken Alles open"}).isChecked()));
    assert.ok(!(await page.getByRole("checkbox", {name: "Bereken Zomer droog"}).isChecked()));
    await page.getByRole("checkbox", {name: "Bereken Alles open"}).check();
    await page.getByRole("checkbox", {name: "Bereken Zomer droog"}).check();
    assert.ok(!(await page.evaluate(() => pendingRunFiles({
      ...S.run, wvSaved:false, points:[], groups:[],
    }).water)));
    const load = type=>page.locator(`[name=load4][value="${type}"]`).check();
    assert.equal(await page.getByLabel("Specifieke afvoer Zomer droog in mm/dag").inputValue(), "0.1");
    assert.equal(await page.getByLabel("Rasterfactor Zomer droog in procent").count(), 0);
    await load("kaart");
    assert.equal(await page.getByLabel("Rasterfactor Zomer droog in procent").inputValue(), "5");
    assert.ok(await page.getByText("Kies een GeoTIFF.", {exact:true}).isVisible());
    assert.deepEqual(await page.evaluate(() => selectedDischarge(S.run).map(s=>s.code)), ["alles_open"]);
    await page.getByRole("button", {name: "GeoTIFF kiezen…"}).click();
    await page.getByRole("button", {name: "afvoer.tif",exact:true}).waitFor();
    await page.locator(".raster-preview").waitFor();
    assert.ok(await panel.locator("#step-3B").evaluate(el=>el.scrollWidth<=el.clientWidth));
    await page.locator('[data-clear-raster].remove-file').click();
    assert.equal(await page.locator(".raster-preview").count(),0);
    assert.ok(await page.getByText("Kies een GeoTIFF.", {exact:true}).isVisible());
    await page.getByRole("button", {name: "GeoTIFF kiezen…"}).click();
    await page.getByLabel("Rasterfactor Zomer droog in procent").fill("9");
    await page.getByLabel("Rasterfactor Zomer droog in procent").press("Tab");
    await load("vast");
    assert.equal(await page.getByLabel("Specifieke afvoer Zomer droog in mm/dag").inputValue(), "0.1");
    await load("kaart");
    assert.equal(await page.getByLabel("Rasterfactor Zomer droog in procent").inputValue(), "9");
    assert.ok(await page.getByRole("button", {name:"afvoer.tif",exact:true}).isVisible());

    await panel.locator('[data-step="3A"]').click();
    assert.ok(await panel.locator("#step-3A").isVisible());
    assert.equal(await panel.locator("[data-set-source]:checked").inputValue(), "alle-stuwen");
    assert.equal(await panel.locator("[data-set-scenario]:checked").count(), 0);
    assert.equal(await panel.locator('[data-set-scenario][value="peil"]').count(), 0);
    assert.ok(await panel.getByText("peil is niet beschikbaar.").isVisible());
    await page.evaluate(() => go("home"));

    await page.evaluate(() => saveDraft());
    saved.discharge.replay=["afvoerkaart/oud"];
    await page.evaluate(path => openRun({path}), runfile);
    assert.ok(await page.getByText(/afvoerkaart --opnieuw/).isVisible());
    assert.equal(await page.evaluate(() => S.run.discharge.replay), undefined);
    assert.equal(await page.evaluate(() => S.run.discharge.shortestLoopRoute), false);
    assert.deepEqual(await page.evaluate(() => [
      S.run.scenarios.find(s=>s.code==="peil").available,
      S.run.scenarios.find(s=>s.code==="zomer_droog").load.mmd,
      S.run.scenarios.find(s=>s.code==="zomer_droog").factor,
      S.run.analyses.scenario,
      S.run.analyses.sets[0].scenario,
    ]), [false, 0.1, 9, "peil", "peil"]);
    await settings();
    assert.ok(!(await available("peil").isChecked()));
    await available("peil").check();
    assert.deepEqual(await page.evaluate(() => [
      S.run.points[0].vals.peil.v, S.run.groups[0].rules.peil.active,
      S.run.groups[0].skip.peil, selectedUpstream(S.run),
    ]), [1, false, ["I1"], true]);
    await page.getByRole("button", {name:"Scenario peil verwijderen"}).click();
    await page.getByRole("button", {name:"Annuleren", exact:true}).click();
    assert.equal(await available("peil").count(), 1);
    await page.getByRole("button", {name:"Scenario peil verwijderen"}).click();
    await page.getByRole("button", {name:"Verwijderen", exact:true}).click();
    assert.equal(await available("peil").count(), 0);
    assert.deepEqual(await page.evaluate(() => [
      Object.hasOwn(S.run.points[0].vals,"peil"), Object.hasOwn(S.run.groups[0].rules,"peil"),
      S.run.analyses.scenario, S.run.analyses.sets[0].scenario,
    ]), [false, false, null, null]);
    await page.evaluate(()=>{
      addRunScenario("eigen");
      for(const scenario of S.run.scenarios)scenario.available=scenario.code==="alles_open";
      go("points");
    });
    const openImport=async()=>{
      await panel.locator("[data-wa=file]").click();
      await page.getByRole("heading",{name:"Waterverdeling importeren",exact:true}).waitFor();
    };
    const importButton=page.getByRole("button",{name:"Importeren",exact:true});
    const before=await page.evaluate(()=>JSON.stringify(draftRun()));
    assert.equal(await panel.locator("[data-wsort=winter], [data-wsort=eigen]").count(),0);
    await openImport();
    const mapping=page.locator("#scenario-fields select");
    assert.deepEqual(await mapping.evaluateAll(nodes=>nodes.map(node=>node.dataset.scenario)),
      ["winter","zomer","zomer_droog","eigen"]);
    assert.equal(await page.getByLabel("Zomer",{exact:true}).inputValue(),"ZOMER");
    assert.equal(await page.getByLabel("Winter",{exact:true}).inputValue(),"");
    await page.getByLabel("eigen",{exact:true}).selectOption("ZOMER");
    await importButton.click();
    assert.ok(await page.getByText(/1 punt en 1 verdeelregel/).isVisible());
    await page.getByRole("button",{name:"Annuleren",exact:true}).click();
    assert.equal(await page.evaluate(()=>JSON.stringify(draftRun())),before);
    assert.equal(imported,undefined);
    await openImport();
    await page.getByLabel("eigen",{exact:true}).selectOption("ZOMER");
    await importButton.click();
    await page.getByRole("button",{name:"Vervangen",exact:true}).click();
    await page.waitForFunction(()=>S.run.points[0].code==="P1");
    assert.deepEqual(imported.mapping,[{field:"ZOMER",scenario:"zomer"},{field:"ZOMER",scenario:"eigen"}]);
    assert.equal(await page.evaluate(()=>S.run.scenarios.some(s=>s.code==="hoogwater")),false);
    assert.equal(await page.evaluate(()=>S.run.scenarios.find(s=>s.code==="zomer_droog").factor),9);
    assert.equal(await panel.locator("[data-wsort=winter]").count(),0);
    assert.ok(await panel.locator("[data-wsort=eigen]").count());
    assert.ok(await page.evaluate(()=>!availableScenarios(S.run).some(s=>s.code==="eigen")));
    await page.evaluate(()=>{S.run.scenarios.find(s=>s.code==="eigen").available=true;render();});
    assert.ok(await panel.locator("[data-wsort=eigen]").count());
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

checkScenarios().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
