const assert = require("node:assert/strict");
const fs = require("node:fs/promises");
const path = require("node:path");
const {launchOfflineEdge} = require("./offline_edge.cjs");

async function checkDiskSpace() {
  const [, , , url, config, freeMarker] = process.argv;
  const browser = await launchOfflineEdge();
  try {
    const page = await browser.newPage({viewport:{width:1280,height:640}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.setDefaultTimeout(7500);
    const open = async () => {
      await page.goto(url);
      await page.waitForFunction(() => typeof openRun === "function" && !document.querySelector("#startup-screen"));
      await page.evaluate(path => openRun({path}),config);
      await page.locator(".analysis-error [data-act=retryanalysis]").waitFor();
    };
    const screenshot = async name => {
      const directory = process.env.RUNMAKER_SCREENSHOTS;
      if (!directory) return;
      await fs.mkdir(directory,{recursive:true});
      await page.screenshot({path:path.join(directory,name+".png"),animations:"disabled"});
    };
    const failure = page.locator(".analysis-error");
    await open();
    assert.match(await failure.innerText(),/Mislukt om \d\d:\d\d/);
    await page.getByRole("button",{name:"Opnieuw starten",exact:true}).click();
    const warning = page.locator("#run-disk-space");
    await warning.waitFor();
    assert.match(await warning.innerText(),/100 MB vrij/);
    await page.getByRole("button",{name:"Starten",exact:true}).waitFor();
    assert.ok(await page.getByRole("button",{name:"Starten",exact:true}).isEnabled());
    await screenshot("schijfruimte-vóór-starten");
    await fs.writeFile(freeMarker,"vrij");
    // Open een nieuwe pagina met hetzelfde opgeslagen run.toml en kaartselectiebestand.
    await open();
    assert.match(await failure.innerText(),/Er is nu 30 GB vrij/);
    assert.ok(await failure.getByRole("button",{name:"Log openen",exact:true}).isVisible());
    assert.ok(await failure.evaluate(element=>element.classList.contains("disk-recovered")));
    await screenshot("schijf-vol-na-herstart");
    await page.getByRole("button",{name:"Analyse starten",exact:true}).click();
    try {
      await page.getByRole("heading",{name:"Run gestart",exact:true}).waitFor();
    } catch (error) {
      const messages = await page.locator("#run-checks").allTextContents();
      const dialog = await page.getByRole("dialog").allTextContents();
      throw new Error(JSON.stringify({messages,dialog,errors}),{cause:error});
    }
    assert.equal(await page.evaluate(()=>S.analysisProgress.status),"bezig");
    assert.equal(await failure.count(),0);
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
  }
}

checkDiskSpace().catch(error=>{
  console.error(error);
  process.exitCode=1;
});
