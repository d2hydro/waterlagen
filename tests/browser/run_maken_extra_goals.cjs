const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.RUNMAKER_PLAYWRIGHT || "playwright-core");

const web = path.resolve(__dirname, "../../tools/runscript_maken/web");
const origin = "http://runmaker.test";
const runfile = "D:/data/afwateringseenheden/test/run.toml";
const single = { path: "D:/data/enkel.gpkg", layers: ["gemalen"], requires_layer: false };
const multiple = { path: "D:/data/meerdere.gpkg", layers: ["gemalen", "uitlaten"], requires_layer: true };

async function checkExtraGoals() {
  const fixture = JSON.parse(await fs.readFile(process.argv[2], "utf8"));
  const browser = await chromium.launch({ channel: "msedge", headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    page.setDefaultTimeout(5000);
    let choice = single;
    let saved;
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route(origin + "/**", async route => {
      const file = new URL(route.request().url()).pathname.slice(1);
      if (file.startsWith("api/")) {
        const action = file.slice(4);
        const responses = {
          bootstrap: fixture,
          "drainage-design-settings": { datastore: "D:/data" },
          "drainage-design-listed-runs": { runs: [] },
          "drainage-design-choose": choice,
          "drainage-design-open-run": saved,
        };
        if (action === "drainage-design-save-run") {
          saved = route.request().postDataJSON();
          return route.fulfill({ json: { run_file: runfile } });
        }
        if (action === "drainage-design-extra-goal-layer") {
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
      S.run.area.mode = "waterschap";
      S.run.area.codes = ["38"];
      S.run.area.confirmed = areaSelection(S.run.area);
      go("home");
    });
    const network = () => page.locator('#body [data-go="network"]').click();
    const choose = page.getByRole("button", { name: "GeoPackage kiezen…" });
    const modal = page.getByRole("dialog");
    await network();
    await page.getByRole("heading", { name: "Extra afwateringsdoelen" }).waitFor();
    await choose.click();
    await page.getByText("Puntenlaag gemalen", { exact: true }).waitFor();
    assert.ok(!(await modal.isVisible()));

    choice = multiple;
    await choose.click();
    await modal.getByRole("heading", { name: "Kies een puntenlaag" }).waitFor();
    await modal.getByRole("button", { name: "Annuleren" }).click();
    assert.ok(await page.getByText(single.path, { exact: true }).isVisible());
    await choose.click();
    await modal.getByRole("button", { name: "uitlaten" }).click();
    await page.getByText("Puntenlaag uitlaten", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Terug naar overzicht", exact: true }).click();
    await page.evaluate(async () => {
      await saveDraft();
      await openRun({ path: "D:/data/afwateringseenheden/test/run.toml" });
    });
    assert.deepEqual(saved.run.network.extraGoals, { path: multiple.path, layer: "uitlaten" });
    assert.deepEqual(saved.production.extra_options.map(option => [option.flag, option.value]), [
      ["extra-afwateringsdoelen", multiple.path],
      ["extra-afwateringsdoelen-laag", "uitlaten"],
    ]);
    await network();
    await page.getByText("Puntenlaag uitlaten", { exact: true }).waitFor();
    await page.getByRole("button", { name: "Verwijderen", exact: true }).click();
    assert.deepEqual(await page.evaluate(() => productionOptions(S.run).extra_options), []);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

checkExtraGoals().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
