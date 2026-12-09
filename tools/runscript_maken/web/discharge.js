const one = id => document.getElementById(id);
const panel = one("discharge-panel");
const form = one("discharge-form");
const fields = one("discharge-fields");
const dialog = one("discharge-confirmation");
const resultArea = one("discharge-result");
let confirmation;
let savedScenario = "";

async function api(action, values = {}) {
  const response = await fetch("api/discharge-" + action, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(values),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function status(message, error = false) {
  const output = one("discharge-status");
  output.textContent = message;
  output.toggleAttribute("data-error", error);
}

function showResult(result) {
  one("discharge-output").textContent = result.output;
  one("discharge-open-result").textContent =
    result.qgisProject ? "Openen in QGIS" : "Scenariomap openen";
  resultArea.hidden = false;
}

function showNetwork(selection) {
  const label = one("discharge-network");
  label.hidden = !selection;
  label.textContent = selection || "";
}

form.elements.basis.addEventListener("input", () => showNetwork(""));

function supplyMode() {
  const raster = form.elements.mode.value === "raster";
  one("discharge-constant-row").hidden = raster;
  one("discharge-raster-row").hidden = !raster;
  one("discharge-percentage-row").hidden = !raster;
  form.elements.percentage.disabled = !raster;
}

panel.addEventListener("change", event => {
  if (event.target.name === "mode") supplyMode();
});

panel.addEventListener("click", async event => {
  const browse = event.target.closest("[data-discharge-choose]");
  if (!browse) return;
  const kind = browse.dataset.dischargeChoose;
  try {
    const selection = await api("choose", { kind });
    if (selection.networkSelection) showNetwork(selection.networkSelection);
    if (selection.path) {
      form.elements[kind].value = selection.path;
      if (kind === "basis") {
        savedScenario = "";
        resultArea.hidden = true;
      }
    }
    if (selection.scenario) {
      savedScenario = selection.scenario;
      for (const field of ["basis", "raster", "percentage", "constant", "season", "rules", "classes", "name"]) {
        form.elements[field].value = selection[field] ?? "";
      }
      form.elements.mode.value = selection.raster ? "raster" : "constant";
      form.elements.qgis.checked = selection.qgis;
      supplyMode();
      showResult(selection);
    }
    status("");
  } catch (error) {
    status(error.message, true);
  }
});

async function save(token, confirmed) {
  status("Afvoerkaart en controlelagen opslaan…");
  const result = await api("save", { token, confirmed });
  showResult(result);
  status(form.elements.qgis.checked && !result.qgisProject ? "Afvoerkaart opgeslagen. QGIS-project ontbreekt. Zie analyse.log." : "Stationaire afvoerkaart opgeslagen.");
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(form));
  values.qgis = form.elements.qgis.checked;
  values.scenario = savedScenario;
  fields.disabled = true;
  status("Stationaire afvoerkaart berekenen…");
  try {
    const result = await api("prepare", values);
    showNetwork(result.networkSelection);
    if (!result.warnings.length) {
      await save(result.token, false);
      return;
    }
    confirmation = result.token;
    const items = result.warnings.map(message => {
      const row = document.createElement("li");
      row.textContent = message;
      return row;
    });
    one("discharge-warning-list").replaceChildren(...items);
    status("Beoordeel de meldingen voordat je de afvoerkaart opslaat.");
    dialog.showModal();
  } catch (error) {
    status(error.message, true);
  } finally {
    if (!dialog.open) fields.disabled = false;
  }
});

dialog.addEventListener("close", async () => {
  try {
    if (dialog.returnValue === "confirm") {
      await save(confirmation, true);
    } else {
      await api("cancel", { token: confirmation });
      status("Afvoerkaart geannuleerd.");
    }
  } catch (error) {
    status(error.message, true);
  } finally {
    confirmation = undefined;
    fields.disabled = false;
  }
});
dialog.addEventListener("cancel", () => { dialog.returnValue = "cancel"; });
one("discharge-open-result").addEventListener("click", async () => {
  try {
    await api("open-result");
  } catch (error) {
    status(error.message, true);
  }
});

