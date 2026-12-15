const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.RUNMAKER_PLAYWRIGHT || "playwright-core");

const web = path.resolve(__dirname, "../../tools/runscript_maken/web");
const origin = "http://runmaker.test";
const runfile = "D:/data/afwateringseenheden/test/run.toml";

async function checkSets() {
  const fixture = JSON.parse(await fs.readFile(process.argv[2], "utf8"));
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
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
    await page.waitForFunction(() => S.run);
    await page.evaluate(() => {
      S.run.basis = "D:/data/afwateringseenheden/test";
      S.run.status = "voltooid";
      go("upstream");
    });
    const sets = page.locator("[data-area-set]");
    const add = page.getByRole("button", { name: "Set toevoegen" });
    assert.equal(await sets.count(), 0);
    await add.click();
    assert.equal(await sets.first().getByLabel("Scenario").inputValue(), "alles_open");
    assert.equal(await sets.first().getByLabel("Setnaam").inputValue(), "alle_stuwen-alles_open");
    await sets.first().getByText("Extra kaartlagen in GeoPackage").click();
    assert.equal(await sets.first().getByLabel("Bijdragende waterlopen").isChecked(), false);
    assert.equal(await sets.first().getByLabel("Afwateringseenheden per doel").isChecked(), false);
    await sets.first().getByLabel("Bijdragende waterlopen").check();
    await sets.first().getByRole("button", { name: "Dupliceren" }).click();
    assert.equal(await sets.nth(1).getByLabel("Setnaam").inputValue(), "alle_stuwen-alles_open-2");
    await sets.nth(1).getByRole("button", { name: "Verwijderen" }).click();

    await page.evaluate(() => {
      S.run.scenarios.find(s=>s.code==="alles_open").available=false;
      S.run.scenarios.find(s=>s.code==="winter").available=true;
      render();
    });
    await add.click();
    const own = sets.nth(1);
    assert.equal(await own.getByLabel("Scenario").inputValue(), "");
    await own.getByLabel("Scenario").selectOption("winter");
    await own.getByLabel("Afwateringsdoelen").selectOption("puntenbestand");
    await own.getByRole("button", { name: "GeoPackage kiezen…" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "uitlaten" }).click();
    await own.getByText("D:/data/gemalen.gpkg · uitlaten").waitFor();
    assert.equal(await own.getByLabel("Setnaam").inputValue(), "gemalen-winter");
    await own.getByLabel("Setnaam").fill("winterproef");
    await page.evaluate(async () => {
      await saveDraft();
      await openRun({ path: "D:/data/afwateringseenheden/test/run.toml" });
      go("upstream");
    });
    assert.equal(await sets.first().getByLabel("Scenario").inputValue(), "");
    assert.equal(await sets.first().getByLabel("Setnaam").inputValue(), "alle_stuwen-alles_open");
    assert.equal(await own.getByLabel("Setnaam").inputValue(), "winterproef");
    assert.equal(await own.getByLabel("Scenario").inputValue(), "winter");
    await own.getByText("D:/data/gemalen.gpkg · uitlaten").waitFor();
    assert.equal(saved.run.analyses.sets[0].scenario, "alles_open");
    assert.equal(saved.run.analyses.sets[0].withLines, true);
    assert.equal(saved.run.analyses.sets[1].layer, "uitlaten");
    assert.equal(await page.getByText("Punten op de kaart kiezen").count(), 0);
  } finally {
    await browser.close();
  }
}

checkSets().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
