const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require(process.env.RUNMAKER_PLAYWRIGHT || "playwright-core");

async function checkWorkspace() {
  const {default_output_root: outputRoot} = JSON.parse(await fs.readFile(process.argv[2], "utf8"));
  const browser = await chromium.launch({channel: "msedge", headless: true});
  try {
    const height = 460;
    const page = await browser.newPage({viewport: {width: 1280, height}});
    page.setDefaultTimeout(7500);
    const tile = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNgYAAAAAMAASsJTYQAAAAASUVORK5CYII=", "base64");
    await page.route("**/tiles/**", route => route.fulfill({contentType: "image/png", body: tile}));
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const screenshot = async file => {
      const directory = process.env.RUNMAKER_SCREENSHOTS;
      if (directory) {
        await fs.mkdir(directory, {recursive: true});
        await page.screenshot({path: path.join(directory, file + ".png"), animations: "disabled"});
      }
    };
    const button = name => page.getByRole("button", {name, exact: true});
    const section = name => page.locator(".step-heading").filter({has: page.getByText(name, {exact: true})});
    const modal = page.getByRole("dialog");
    const modalButton = name => modal.getByRole("button", {name, exact: true});
    const overview = () => button("Terug naar overzicht").click();
    const toolbar = page.locator("#run-toolbar");
    const actions = page.locator("#top-actions");
    const save = toolbar.getByRole("button", {name: "Opslaan", exact: true});
    const copy = button("Opslaan als…");
    const ready = actions.getByRole("button", {name: "Gereed", exact: true});
    const start = actions.getByRole("button", {name: "Starten", exact: true});
    const exportRun = actions.getByRole("button", {name: "Runscript exporteren…", exact: true});
    const run = button("Runnen");
    const fitActions = async () => {
      for (const control of [button("Nieuwe run"), button("Bestaande run"), page.getByLabel("Naam", {exact: true}), save, copy, run, ...await actions.getByRole("button").all()]) {
        const bounds = await control.boundingBox();
        assert.ok(bounds && bounds.y >= 0 && bounds.y + bounds.height <= height);
      }
      assert.equal(await page.evaluate(() => window.scrollY), 0);
    };
    await page.goto(process.argv[3]);
    await toolbar.waitFor();
    assert.deepEqual(await page.locator(".step-title").allTextContents(), [
      "Afwateringseenheden", "Scenario’s", "Waterverdeling", "Afwateringsgebieden", "Stationaire afvoer",
    ]);
    assert.ok((await page.locator("#map").boundingBox()).x < (await toolbar.boundingBox()).x);
    assert.ok(await save.isDisabled() && await copy.isDisabled());
    await section("Waterverdeling").focus();
    await page.keyboard.press("Enter");
    assert.equal(await page.locator("button[data-step][aria-expanded=true]").count(), 1);
    assert.match(await section("Waterverdeling").innerText(), /Geblokkeerd.*Bereken of kies afwateringseenheden/);
    await screenshot("A1-A5-geblokkeerd-overzicht");
    await page.keyboard.press("Space");
    assert.equal(await page.locator(".step-content:visible").count(), 0);
    await run.click();
    assert.ok(await start.isDisabled() && await exportRun.isDisabled());
    await page.getByText("Bevestig het gebied eerst met Gereed.").waitFor();
    await overview();
    await section("Afwateringseenheden").click();

    await page.locator('[data-go="area"]').click();
    await fitActions();
    for (const select of ["nl", "waterschap", "eigen"]) {
      await page.locator(`[name="am"][value="${select}"]`).check();
    }
    await button("Rechthoek").click();
    assert.ok(await page.locator("[data-bnd]").first().isVisible());
    await button("Gebied uit bestand").click();
    await button("Kiezen…").click();
    await page.getByText(/Eigen gebied.gpkg/).first().waitFor();
    await button("Tekenen op de kaart").click();
    assert.ok(await ready.isDisabled());
    const map = await page.locator("#map").boundingBox();
    const x = map.x + map.width/2, y = map.y + map.height/2;
    for (const [dx, dy] of [[-60, 75], [65, 75], [0, -30]]) {
      await page.mouse.click(x + dx, y + dy);
    }
    assert.ok(await ready.isDisabled());
    await button("Polygoon sluiten").press("Enter");
    assert.ok(await ready.isEnabled() && await save.isDisabled());
    await screenshot("A2-A4-gebied-bevestigen");
    await fs.access(path.join(outputRoot,"afwateringseenheden")).then(
      () => assert.fail("Er is al een resultatenmap vóór Gereed"),
      error => assert.equal(error.code,"ENOENT"),
    );
    await ready.click();
    await save.waitFor();
    await page.waitForFunction(() => !document.querySelector('[data-act="saverun"]').disabled);

    await page.locator('[data-go="brand"]').click();
    await page.getByRole("button", {name: /Eigen laag uit GeoPackage/}).click();
    await modalButton("Toevoegen").click();
    await page.getByText(/grens ·/).waitFor();
    await fitActions();
    await overview();
    assert.match(await page.locator('[data-go="brand"]').innerText(), /1 eigen/);
    const heightSource = page.getByLabel("Hoogtebron", {exact: true});
    await page.locator('[data-go="settings"]').click();
    assert.deepEqual(await heightSource.locator("option").evaluateAll(options => options.map(option => option.value)), ["", "latest", "6", "5", "4"]);
    assert.equal(await heightSource.inputValue(), "");
    assert.ok(!(await page.evaluate(() => productionOptions(S.run).extra_options.some(option => option.flag === "ahn-version"))));
    await heightSource.selectOption("4");
    await overview();
    const name = page.getByLabel("Naam", {exact: true});
    await name.fill("Getekende proef");
    await save.click();
    await page.getByText("Run opgeslagen.").waitFor();
    assert.match(await section("Afwateringseenheden").innerText(), /Nog te berekenen/);
    await name.fill("Onbewaarde naam");
    await button("Nieuwe run").press("Enter");
    await modal.getByRole("heading", {name: "Niet bewaarde wijzigingen"}).waitFor();
    await screenshot("A6-onbewaarde-wijzigingen");
    await modalButton("Annuleren").click();
    assert.equal(await name.inputValue(), "Onbewaarde naam");
    await button("Nieuwe run").click();
    await modalButton("Doorgaan zonder bewaren").click();
    assert.equal(await name.inputValue(), "");
    await button("Bestaande run").click();
    await button("Runbestand openen…").click();
    await page.waitForFunction(() => document.getElementById("run-label").value === "Getekende proef");
    assert.match(await page.locator('[data-go="brand"]').innerText(), /1 eigen/);
    await page.locator('[data-go="settings"]').click();
    assert.equal(await heightSource.inputValue(), "4");
    assert.deepEqual(await page.evaluate(() => productionOptions(S.run).extra_options.filter(option => option.flag === "ahn-version")), [
      {layer: "afwateringseenheden", flag: "ahn-version", value: "4"},
    ]);
    await overview();
    await page.locator('[data-go="area"]').click();
    assert.match(await page.locator("#body").innerText(), /Opgeslagen in de runmap als/);
    await overview();
    await run.click();
    await fitActions();
    await page.getByText("Geen fouten gevonden.").waitFor();
    assert.equal(await page.locator(".run-check-item").filter({hasText: "Hoogtebron"}).locator("dd").innerText(), "AHN4");
    assert.match(await page.locator("#scriptText").textContent(), /--ahn-version 4/);
    await screenshot("A2-runcontrole-460px");
    await exportRun.click();
    await modal.getByRole("heading", {name: "Runscript geëxporteerd"}).waitFor();
    await modalButton("Sluiten").click();
    await start.click();
    await modal.getByRole("heading", {name: "Run gestart"}).waitFor();
    await modalButton("Sluiten").click();
    await overview();
    await section("Afwateringseenheden").getByText(/Mislukt/).waitFor();
    assert.ok(await page.getByText(/Synthetische rekenfout/).isVisible());
    await screenshot("A5-mislukte-basisberekening");

    await button("Nieuwe run").click();
    await page.getByLabel("Bestaande afwateringseenheden gebruiken").check();
    await button("Model kiezen…").click();
    await modal.getByText(/geldig zelfstandig model of bereken opnieuw/).waitFor();
    assert.ok(await save.isDisabled());
    await screenshot("A6-oud-model-opnieuw-berekenen");
    await modalButton("Sluiten").click();
    await button("Model kiezen…").click();
    await section("Afwateringseenheden").getByText(/Berekend/).waitFor();
    assert.ok(await save.isEnabled());
    assert.equal(await page.locator('[data-go="area"],[data-go="network"],[data-go="brand"],[data-go="settings"]').count(), 0);
    assert.match(await page.locator("#maptitle").innerText(), /testgebied/i);
    await page.locator("#map [data-work]").first().waitFor({state: "attached"});
    await page.setViewportSize({width:1280, height:800});
    await screenshot("A3-zelfstandig-model");
    await page.setViewportSize({width:1280, height});
    await section("Afwateringsgebieden").click();
    await page.locator('[data-go="upstream"]').click();
    await button("Set toevoegen").click();
    await overview();
    assert.match(await section("Afwateringsgebieden").innerText(), /Alle stuwen/);
    await section("Stationaire afvoer").click();
    await page.getByRole("checkbox", {name:"Bereken Alles open"}).check();
    assert.equal(await page.locator("#map-scenario").inputValue(), "alles_open");
    await run.click();
    await page.getByText("Geen fouten gevonden.").waitFor();
    await fitActions();
    const areaSummary = page.locator(".run-check-item").filter({has: page.getByText("Afwateringsgebieden", {exact: true})});
    assert.ok(await areaSummary.evaluate(row => {
      const label = document.createRange();
      label.selectNodeContents(row.querySelector("dt"));
      return label.getBoundingClientRect().right < row.querySelector("dd").getBoundingClientRect().left;
    }));
    const zip = page.getByLabel("Overdrachts-ZIP maken");
    await zip.scrollIntoViewIfNeeded();
    const zipBounds = await zip.boundingBox();
    assert.ok(zipBounds.y >= 0 && zipBounds.y + zipBounds.height <= height);
    await fitActions();
    await screenshot("A1-A3-analysecontrole");
    await overview();
    await section("Afwateringsgebieden").click();
    await page.locator('[data-go="upstream"]').click();
    await button("Set toevoegen").click();
    await page.getByLabel("Afwateringsdoelen").last().selectOption("puntenbestand");
    await button("GeoPackage kiezen…").click();
    await page.getByText(/Doelen buiten het model.gpkg/).waitFor();
    await page.locator("#map .map-area-goal").waitFor();
    await screenshot("A1-doelen-op-de-kaart");
    await overview();
    await section("Afwateringseenheden").click();
    await button("Ander model kiezen…").click();
    await page.getByText(/Ander model.gpkg/).waitFor();
    await section("Afwateringsgebieden").click();
    await page.getByText(/1 van 1 doelen zonder eenduidige koppeling/).waitFor();
    await screenshot("A3-doelen-opnieuw-gecontroleerd");
    await section("Afwateringseenheden").click();
    await page.getByLabel("Nieuwe afwateringseenheden berekenen").click();
    await modalButton("Doorgaan met een nieuwe run").click();
    await section("Afwateringseenheden").getByText(/Gewijzigd/).waitFor();
    assert.ok(await save.isDisabled());
    assert.match(await section("Afwateringsgebieden").innerText(), /Alle stuwen/);
    await screenshot("A3-A5-gewijzigde-basis");
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
}

checkWorkspace().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
