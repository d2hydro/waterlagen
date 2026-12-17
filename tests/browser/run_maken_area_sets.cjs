const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { launchOfflineEdge } = require("./offline_edge.cjs");

const web = path.resolve(__dirname, "../../tools/runscript_maken/web");
const origin = "http://runmaker.test";
const runfile = "D:/data/afwateringseenheden/test/run.toml";

async function checkSets() {
  const fixture = JSON.parse(await fs.readFile(process.argv[2], "utf8"));
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 640 } });
    page.setDefaultTimeout(5000);
    let saved;
    await page.route(origin + "/**", async route => {
      const file = new URL(route.request().url()).pathname.slice(1);
      if (file.startsWith("api/")) {
        const action = file.slice(4);
        const responses = {
          bootstrap: fixture,
          "drainage-design-settings": { datastore: "D:/data" },
          "drainage-design-listed-runs": { runs: [] },
          "drainage-design-choose": {
            path: "D:/data/gemalen.gpkg", layers: ["gemalen", "uitlaten"], requires_layer: true,
          },
          "drainage-design-open-run": saved,
          "drainage-design-network": {
            name: "test", scope: "waterschap_38", lines: { features: [] }, works: [], previous: [],
          },
        };
        if (action === "drainage-design-save-run") {
          saved = route.request().postDataJSON();
          return route.fulfill({ json: { run_file: runfile } });
        }
        if (action === "drainage-design-area-goal-layer") {
          return route.fulfill({ json: route.request().postDataJSON() });
        }
        return route.fulfill({ json: responses[action] || {} });
      }
      if (file.startsWith("tiles/")) return route.fulfill({ status: 204 });
      return route.fulfill({ path: path.join(web, file) });
    });

    await page.goto(origin + "/drainage_design.html");
    await page.getByRole("button", { name: "Nieuwe run", exact: true }).click();
    await page.locator("#rename-run").click();
    await page.locator("#run-label").fill("gebiedsproef");
    await page.locator("#run-label").press("Enter");
    await page.evaluate(() => {
      S.run.basis = "D:/data/afwateringseenheden/test";
      S.run.status = "voltooid";
      for(const row of S.run.scenarios){
        if(["winter","zomer"].includes(row.code))row.available=true;
      }
      go("upstream");
    });
    const sets = page.locator("[data-area-set]");
    const add = page.getByRole("button", { name: "Set toevoegen" });
    assert.equal(await sets.count(), 0);
    const full = page.getByRole("checkbox", {name: "Volledige afwateringsgebieden"});
    const parts = page.getByRole("checkbox", {name: "Afwateringsdeelgebieden"});
    const choices = page.locator(".sc.prod");
    assert.equal(await choices.count(), 2);
    assert.ok(!await full.isChecked() && !await parts.isChecked());
    assert.equal(await add.count(), 0);
    await page.getByText("alles wat naar een stuw of eigen punt afwatert").click();
    assert.ok(await full.isChecked());
    const bounds = await choices.last().boundingBox();
    assert.ok(bounds.y > 0 && bounds.y + bounds.height <= 640);
    const fullBlock = page.getByRole("region", {name: "Volledige afwateringsgebieden"});
    const partsBlock = page.getByRole("region", {name: "Afwateringsdeelgebieden"});
    const firstSet = await sets.first().boundingBox();
    assert.ok(firstSet.y + firstSet.height <= bounds.y);
    await page.getByText("het gebied tussen opeenvolgende stuwen of punten").click();
    assert.ok(await full.isChecked() && await parts.isChecked());
    assert.doesNotMatch(await partsBlock.innerText(), /scenario/i);
    await full.uncheck();
    assert.ok(await parts.isChecked());
    assert.doesNotMatch(await page.locator("#step-3A").innerText(), /scenario|alles open/i);
    await full.check();
    for(const block of [fullBlock,partsBlock]){
      const source=block.locator("[data-set-source]");
      assert.equal(await block.locator("[data-set-source]:checked").inputValue(),"alle-stuwen");
      assert.deepEqual(await source.evaluateAll(items=>items.map(el=>el.parentElement.innerText.trim())),["Alle stuwen","Eigen punten"]);
    }
    assert.ok(await fullBlock.locator("[data-set-scenario]").first().isVisible());
    assert.equal(await fullBlock.getByLabel("Setnaam").count(),0);
    const autoName = () => page.evaluate(() => inputData().analyses.sets[0].name);
    assert.ok(await page.locator("#step-3A").isVisible());
    for(const input of ["[data-set-source]", "[data-set-scenario]", "#subareas [data-set-source]"]){
      const field = await page.locator(input).first().boundingBox();
      assert.ok(field.y>0 && field.y+field.height<=640, input+" buiten beeld");
    }
    const sources = partsBlock.locator("[data-set-source]:checked");
    assert.ok(await partsBlock.getByText("Afwateringsdoelen",{exact:true}).evaluate(el=>el.scrollWidth<=el.clientWidth));
    await page.evaluate(() => {
      S.run.analyses.subareas = {source: "aanvullen", path: "oud.gpkg"};
      render();
    });
    assert.equal(await sources.count(), 0);
    assert.match(await page.evaluate(() => JSON.stringify(runReviewErrors(S.run))), /Alle stuwen of Eigen punten/);
    await partsBlock.locator("[data-set-source][value=puntenbestand]").check();
    await partsBlock.getByText("oud.gpkg",{exact:true}).waitFor();
    await partsBlock.getByRole("button",{name:"Ander bestand…"}).click();
    await page.getByRole("dialog").getByRole("button", {name: "gemalen"}).click();
    await page.locator("#subareas").getByText(/gemalen.gpkg/).waitFor();
    await parts.uncheck();
    assert.ok(await parts.evaluate(element => element === document.activeElement));
    assert.equal(await page.evaluate(() => inputData().analyses.subareas), undefined);
    await parts.press("Space");
    assert.equal(await sources.inputValue(), "puntenbestand");
    await page.locator("#subareas").getByText(/gemalen.gpkg/).waitFor();
    await parts.uncheck();
    const allScenarios=sets.first().getByRole("checkbox",{name:"Alle scenario’s",exact:true});
    const areaScenario=code=>sets.first().locator(`[data-set-scenario][value="${code}"]`);
    const selectedScenarios=()=>sets.first().locator("[data-set-scenario]:checked").evaluateAll(items=>items.map(el=>el.value));
    assert.ok(await allScenarios.isChecked());
    assert.ok(await areaScenario("winter").isChecked());
    assert.ok(await areaScenario("zomer").isChecked());
    assert.equal(await autoName(), "alle_stuwen");
    const id=await page.evaluate(()=>inputData().analyses.sets[0].id);
    assert.ok(id);
    await full.uncheck();
    await page.evaluate(async () => {
      await saveDraft();
      await openRun({ path: "D:/data/afwateringseenheden/test/run.toml" });
      go("upstream");
    });
    assert.ok(!await full.isChecked());
    await full.check();
    assert.equal(await page.evaluate(()=>inputData().analyses.sets[0].id),id);
    await allScenarios.uncheck();
    assert.deepEqual(await selectedScenarios(),[]);
    assert.match(await page.evaluate(()=>JSON.stringify(runReviewErrors(S.run))),/minstens één scenario/);
    await areaScenario("winter").check();
    await areaScenario("zomer").press("Space");
    assert.deepEqual(new Set(await selectedScenarios()),new Set(["winter","zomer"]));
    assert.ok(await areaScenario("zomer").evaluate(el=>el===document.activeElement));
    await page.evaluate(async () => {
      await saveDraft();
      await openRun({ path: "D:/data/afwateringseenheden/test/run.toml" });
      go("upstream");
    });
    assert.deepEqual(saved.run.analyses.sets[0].scenario,["winter","zomer"]);
    assert.deepEqual(new Set(await selectedScenarios()),new Set(["winter","zomer"]));
    const selectedSummary=await page.evaluate(()=>upstreamSummary(S.run,true));
    assert.match(selectedSummary,/Winter/);
    assert.match(selectedSummary,/Zomer/);
    assert.doesNotMatch(selectedSummary,/Alles open|Inlaten dicht/);
    await areaScenario("winter").uncheck();
    await areaScenario("zomer").uncheck();
    await areaScenario("alles_open").check();
    assert.equal(await autoName(), "alle_stuwen-alles_open");
    assert.ok(await fullBlock.getByText("Volgt het netwerk zonder inlaten te blokkeren.").isVisible());
    assert.ok(await fullBlock.getByText("Toon de waterlopen die naar de gekozen stuw of het gekozen punt afwateren.").isVisible());
    assert.equal(await sets.first().getByLabel("Bijbehorende waterlopen").isChecked(), true);
    assert.equal(await sets.first().getByLabel("Afwateringseenheden per doel").count(), 0);
    assert.equal(await fullBlock.getByRole("button", {name: "Dupliceren"}).count(), 0);
    assert.equal(await add.count(),0);
    assert.equal(await fullBlock.getByRole("button", {name: "Verwijderen"}).count(),0);
    assert.equal(await sets.count(),1);
    const own=sets.first();
    await own.locator('[data-set-scenario][value="*"]').check();
    await page.evaluate(() => {
      for(const row of S.run.scenarios)row.available=false;
      render();
    });
    assert.match(await page.evaluate(()=>JSON.stringify(runReviewErrors(S.run))),/Maak eerst een scenario beschikbaar/);
    await page.evaluate(async () => {
      for(const row of S.run.scenarios)row.available=["winter","zomer"].includes(row.code);
      await saveDraft();
      await openRun({ path: "D:/data/afwateringseenheden/test/run.toml" });
      go("upstream");
    });
    assert.deepEqual(new Set(await selectedScenarios()),new Set(["*","winter","zomer"]));
    const summary=await page.evaluate(()=>upstreamSummary(S.run,true));
    assert.match(summary,/Winter/);
    assert.match(summary,/Zomer/);
    assert.doesNotMatch(summary,/Alles open/);
    assert.deepEqual(await page.evaluate(()=>runReviewErrors(S.run)),[]);
    await areaScenario("zomer").uncheck();
    await own.locator("[data-set-source][value=puntenbestand]").check();
    await own.getByRole("button", { name: "Kies bestand…" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "uitlaten" }).click();
    await own.getByText(/· uitlaten/).waitFor();
    assert.equal(await own.locator(".fname").getAttribute("title"),"D:/data/gemalen.gpkg");
    assert.ok(await own.getByRole("button",{name:"Ander bestand…"}).isVisible());
    assert.ok(!(await own.innerText()).includes("D:/data/"));
    assert.equal(await autoName(), "gemalen-winter");
    assert.ok(await own.getByLabel("Bijbehorende waterlopen").isChecked());
    await own.getByLabel("Bijbehorende waterlopen").uncheck();
    await parts.check();
    await partsBlock.locator("[data-set-source][value=puntenbestand]").check();
    await partsBlock.getByRole("button",{name:"Kies bestand…"}).click();
    await page.getByRole("dialog").getByRole("button",{name:"gemalen"}).click();
    await partsBlock.getByText(/· gemalen/).waitFor();
    await own.getByRole("button",{name:"Ander bestand…"}).click();
    await page.getByRole("dialog").getByRole("button",{name:"Annuleren"}).click();
    await own.getByText(/· uitlaten/).waitFor();
    assert.ok(await page.locator("#body").evaluate(el=>el.scrollWidth<=el.clientWidth));
    assert.ok(await page.locator("#step-3A").evaluate(el=>el.clientHeight<=el.closest("#body").clientHeight));
    for(const block of [fullBlock,partsBlock]){
      const row = block.locator(".file");
      assert.ok(await row.evaluate(el=>el.scrollWidth<=el.clientWidth));
      assert.ok(await row.getByRole("button",{name:"Ander bestand…"}).isVisible());
    }
    await parts.uncheck();
    await full.uncheck();
    assert.equal(await sets.count(), 0);
    assert.deepEqual(await page.evaluate(() => inputData().analyses.sets), []);
    await page.evaluate(() => saveDraft());
    assert.deepEqual(saved.run.analyses.sets, []);
    assert.equal(saved.run.analyses.subareas, undefined);
    await full.check();
    assert.equal(await sets.count(), 1);
    assert.equal(await autoName(), "gemalen-winter");
    await page.evaluate(async () => {
      await saveDraft();
      await openRun({ path: "D:/data/afwateringseenheden/test/run.toml" });
      go("upstream");
    });
    assert.equal(await autoName(), "gemalen-winter");
    assert.equal(await own.locator("[data-set-scenario]:checked").inputValue(), "winter");
    await own.getByText(/· uitlaten/).waitFor();
    assert.equal(await own.locator(".fname").getAttribute("title"),"D:/data/gemalen.gpkg");
    assert.ok(await own.getByRole("button",{name:"Ander bestand…"}).isVisible());
    assert.ok(!(await own.innerText()).includes("D:/data/"));
    assert.equal(saved.run.analyses.sets.length,1);
    assert.ok(!saved.run.analyses.sets[0].withSub);
    assert.equal(saved.run.analyses.sets[0].withLines, false);
    assert.equal(await own.getByLabel("Bijbehorende waterlopen").isChecked(), false);
    assert.equal(saved.run.analyses.sets[0].layer, "uitlaten");
    // Open een oudere run met twee afzonderlijke puntenkeuzes.
    saved.run.analyses.sets.push({name:"stuwen-zomer", scenario:"zomer", source:"alle-stuwen"});
    await page.evaluate(async () => {
      await openRun({ path: "D:/data/afwateringseenheden/test/run.toml" });
      go("upstream");
    });
    assert.equal(await sets.count(),2);
    assert.equal(await sets.nth(1).locator("[data-set-scenario]:checked").inputValue(),"zomer");
    await sets.nth(1).locator("[data-set-scenario][value=zomer]").uncheck();
    await sets.nth(1).locator("[data-set-scenario][value=winter]").check();
    await page.evaluate(()=>saveDraft());
    assert.equal(saved.run.analyses.sets[1].scenario,"winter");
    assert.equal(saved.run.analyses.sets[0].layer,"uitlaten");
    assert.equal(await page.getByText("Punten op de kaart kiezen").count(), 0);
  } finally {
    await browser.close();
  }
}

checkSets().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
