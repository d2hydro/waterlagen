const one = id => document.getElementById(id);
const panel = one("discharge-panel");
const form = one("discharge-form");
const fields = one("discharge-fields");
const dialog = one("discharge-confirmation");
const resultArea = one("discharge-result");
let confirmation;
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
  const supply = sharedSupply ? form.elements.supply.value : mode;
  one("discharge-management").hidden = !managed;
  one("discharge-supply-row").hidden = !sharedSupply;
  one("discharge-constant-row").hidden = supply !== "constant";
  one("discharge-raster-row").hidden = supply !== "raster";
  one("discharge-percentage-row").hidden = supply !== "raster";
  form.elements.percentage.disabled = supply !== "raster";
}

panel.addEventListener("change", event => {
  if (event.target.name === "mode") {
    if (form.elements.mode.value !== "distribution" && form.elements.distribution.value) {
      setDistribution("", [], false);
    }
    supplyMode();
  } else if (event.target.name === "supply") {
    supplyMode();
  }
});

function setDistribution(path, choices, requiresSupply) {
  distributionNeedsSupply = requiresSupply;
  form.elements.distribution.value = path;
  const options = choices.map(choice => new Option(choice.label, choice.id));
  form.elements.selected.replaceChildren(...options);
}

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
        resultArea.hidden = true;
        setDistribution(selection.path, selection.choices, selection.requiresSupply);
        supplyMode();
      }
      if (kind === "basis") {
        resultArea.hidden = true;
        supplyMode();
      }
    }
    status(selection.choices && !selection.choices.length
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
  status("Stationaire afvoerkaart opgeslagen.");
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const values = Object.fromEntries(new FormData(form));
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
