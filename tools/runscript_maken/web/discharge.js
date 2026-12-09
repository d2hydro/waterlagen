const one = id => document.getElementById(id);
const panel = one("discharge-panel");
const form = one("discharge-form");
const fields = one("discharge-fields");
const dialog = one("discharge-confirmation");
const resultArea = one("discharge-result");
let confirmation;
let savedScenario = "";
let distributionNeedsSupply = false;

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
  const mode = form.elements.mode.value;
  const managed = mode === "distribution";
  const sharedSupply = managed && distributionNeedsSupply;
  const edition = sharedSupply && Boolean(savedScenario);
  const supply = sharedSupply ? form.elements.supply.value : mode;
  one("discharge-management").hidden = !managed;
  one("discharge-supply-row").hidden = !sharedSupply;
  one("discharge-constant-row").hidden = supply !== "constant";
  one("discharge-raster-row").hidden = supply !== "raster";
  one("discharge-percentage-row").hidden = mode !== "raster";
  form.elements.percentage.disabled = mode !== "raster";
  for (const id of ["season", "rules", "classes"]) {
    one("discharge-legacy-" + id).hidden = managed;
  }
  for (const name of ["supply", "constant", "raster"]) {
    form.elements[name].disabled = edition;
  }
  one("discharge-raster-row").querySelector("button").disabled = edition;
}

panel.addEventListener("change", event => {
  if (event.target.name === "mode") {
    if (form.elements.mode.value !== "distribution" && form.elements.distribution.value) {
      savedScenario = "";
      setDistribution("", []);
    }
    supplyMode();
  } else if (event.target.name === "supply") {
    supplyMode();
  }
});

function setDistribution(path, choices, selected, requiresSupply = false) {
  distributionNeedsSupply = requiresSupply;
  form.elements.distribution.value = path;
  const options = choices.map(choice => new Option(choice.label, choice.id));
  form.elements.selected.replaceChildren(...options);
  form.elements.selected.disabled = false;
  if (selected) form.elements.selected.value = selected;
}

one("discharge-new-distribution").addEventListener("click", async () => {
  try {
    const selection = await api("new-distribution");
    if (!selection.path) return;
    savedScenario = "";
    resultArea.hidden = true;
    setDistribution(selection.path, selection.choices, null, selection.requiresSupply);
    form.elements.mode.value = "distribution";
    supplyMode();
    status("Beheerbestand gemaakt.");
  } catch (error) {
    status(error.message, true);
  }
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
      if (kind === "distribution") {
        savedScenario = "";
        resultArea.hidden = true;
        setDistribution(selection.path, selection.choices, null, selection.requiresSupply);
        supplyMode();
      }
      if (kind === "basis") {
        if (savedScenario && form.elements.distribution.value) {
          setDistribution("", []);
        }
        savedScenario = "";
        resultArea.hidden = true;
        supplyMode();
      }
    }
    if (selection.scenario) {
      savedScenario = selection.scenario;
      for (const field of ["basis", "raster", "percentage", "constant", "season", "rules", "classes", "name"]) {
        form.elements[field].value = selection[field] ?? "";
      }
      setDistribution(selection.distribution, selection.choices, selection.selected, selection.requiresSupply);
      form.elements.supply.value = selection.raster ? "raster" : "constant";
      form.elements.selected.disabled = Boolean(selection.distribution);
      form.elements.mode.value = selection.distribution ? "distribution" :
        (selection.raster ? "raster" : "constant");
      form.elements.qgis.checked = selection.qgis;
      supplyMode();
      showResult(selection);
    }
    status(selection.choices && !selection.choices.length && !selection.scenario
      ? "Voeg een scenario toe in QGIS en kies het bestand opnieuw."
      : "");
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
  values.selected = form.elements.selected.value;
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

