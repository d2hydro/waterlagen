const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { launchOfflineEdge } = require("./offline_edge.cjs");

const web = path.resolve(__dirname, "../../tools/runscript_maken/web");
const origin = "http://runmaker.test";
const runfile = "D:/data/afwateringseenheden/test/run.toml";
const single = { path: "D:/data/enkel.gpkg", layers: ["gemalen"], requires_layer: false };
const multiple = { path: "D:/data/meerdere.gpkg", layers: ["gemalen", "uitlaten"], requires_layer: true };

async function checkExtraGoals() {
  const fixture = JSON.parse(await fs.readFile(process.argv[2], "utf8"));
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    page.setDefaultTimeout(5000);
    let choice = single;
    let saved;
    let finishPreview;
    const ready = new Promise(resolve=>{finishPreview=resolve});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.route(origin + "/**", async route => {
      const file = new URL(route.request().url()).pathname.slice(1);
      if (file.startsWith("api/")) {
        const action = file.slice(4);
        if(action==="drainage-design-preview"){
          await ready;
          return route.fulfill({json:{steps:"test",extra_goal_count:8315342,large_goal_layer:true}});
        }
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
          return route.fulfill({ json: {...route.request().postDataJSON(),coordinates:[[5.41,51.8],[5.43,51.81]]} });
        }
        return route.fulfill({ json: responses[action] || {} });
      }
      if (file.startsWith("tiles/")) return route.fulfill({ status: 204 });
      return route.fulfill({ path: path.join(web, file) });
    });

    await page.goto(origin + "/drainage_design.html");
    await page.getByRole("button", { name: "Nieuwe run", exact: true }).click();
    await page.evaluate(() => {
      S.run.name = S.run.label = "doelen-test";
      S.run.area.mode = "waterschap";
      S.run.area.codes = ["38"];
      S.run.area.confirmed = areaSelection(S.run.area);
      go("home");
    });
    const network = () => page.locator('#body [data-open="network"]').click();
    const choose = page.locator('[data-act="pick-extra-goals"]');
    const modal = page.getByRole("dialog");
    await network();
    await page.getByText("Extra afwateringsdoelen").waitFor();
    await choose.click();
    await page.getByText(/· gemalen/).waitFor();
    assert.equal(await page.locator(".map-area-goal").count(),2);
    assert.ok(await page.locator("[data-act=clear-extra-goals].remove-file").isVisible());
    assert.ok(!(await modal.isVisible()));

    choice = multiple;
    await choose.click();
    await modal.getByRole("heading", { name: "Kies een puntenlaag" }).waitFor();
    await modal.getByRole("button", { name: "Annuleren" }).click();
    assert.ok(await page.locator(`[title="${single.path}"]`).isVisible());
    await choose.click();
    await modal.getByRole("button", { name: "uitlaten" }).click();
    await page.getByText(/· uitlaten/).waitFor();
    await network();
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
    await page.getByText(/· uitlaten/).waitFor();
    await page.waitForFunction(()=>document.querySelectorAll(".map-area-goal").length===2);
    await page.setViewportSize({width:1280,height:640});
    await page.evaluate(()=>go("script"));
    const progress=page.locator("#run-progress");
    assert.equal(await page.locator("#run-checks .bad").count(),0,await page.locator("#run-checks").innerText());
    await progress.waitFor();
    assert.match(await progress.innerText(),/Wacht tot Starten blauw wordt/);
    assert.ok((await progress.boundingBox()).y<210);
    assert.ok(await page.locator("[data-act=start]").isDisabled());
    finishPreview();
    await page.getByText(/8\.315\.342 punten/).waitFor();
    assert.ok(await progress.isHidden());
    assert.ok(await page.locator("[data-act=start]").isEnabled());
    await page.getByRole("button",{name:"Waternetwerk openen"}).click();
    await page.locator('[data-act="clear-extra-goals"]').click();
    assert.equal(await page.locator(".map-area-goal").count(),0);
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
