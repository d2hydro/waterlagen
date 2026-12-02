export const classificationFlags = ["inlaten-doorlaten", "classificatielaag", "classificatieveld"];

function setChoices(select, placeholder, names, selection = "") {
  select.replaceChildren(new Option(placeholder, ""));
  select.options[0].disabled = true;
  for (const name of names) {
    select.append(new Option(name, name));
  }
  select.value = names.includes(selection) ? selection : "";
  select.closest("label").hidden = !names.length;
}

export function addClassificationControls(group, api) {
  const [file, layer, field] = classificationFlags.map((flag) =>
    group.querySelector(`[data-flag="${flag}"]`),
  );
  const choose = group.querySelector(".file-control button");
  const fileError = group.querySelector(".file-error");
  const summary = document.createElement("div");
  summary.className = "option-wide";
  summary.setAttribute("role", "status");
  group.querySelector(".option-grid").append(summary);

  const fileOption = { layer: "afwateringseenheden", flag: "inlaten-doorlaten" };
  let layers = [];
  let fileRevision = 0;
  let summaryRevision = 0;
  let ready = false;

  function setFileError(message = "") {
    fileError.textContent = message;
    file.setAttribute("aria-invalid", String(Boolean(message)));
  }

  function clearSummary() {
    summaryRevision++;
    ready = false;
    summary.replaceChildren();
  }

  function setFields(selection = "") {
    clearSummary();
    const available = layers.find((item) => item.name === layer.value);
    setChoices(field, "Kies een attribuut…", available?.fields || [], selection);
    if (available && !available.fields.length) {
      summary.textContent = "Deze puntlaag heeft geen attributen.";
    }
  }

  function reset() {
    layers = [];
    setFileError();
    setChoices(layer, "Kies een puntlaag…", []);
    setFields();
  }

  async function showSummary() {
    clearSummary();
    if (!layer.value || !field.value) return;
    const revision = summaryRevision;
    summary.textContent = "Classificaties controleren…";
    try {
      const result = await api("classification_summary", {
        path: file.value.trim(), layer: layer.value, field: field.value,
      });
      if (revision !== summaryRevision) return;
      ready = Object.values(result.counts).some((amount) => amount > 0);
      const invalid = result.invalid.reduce((total, item) => total + item.count, 0);
      const totals = Object.entries(result.counts).map(([name, amount]) => `${amount} ${name}`);
      summary.textContent = [...totals, `${invalid} ongeldig`].join(" · ");
      if (result.invalid.length) {
        const reasons = document.createElement("ul");
        for (const item of result.invalid) {
          const reason = document.createElement("li");
          reason.textContent = `${item.count} × ${item.reason}`;
          reasons.append(reason);
        }
        summary.append(reasons);
      }
      if (!ready) {
        summary.append(" Kies een attribuut met minstens één waarde Inlaat, Doorlaat of Uitlaat.");
      }
    } catch (error) {
      if (revision === summaryRevision) summary.textContent = error.message;
    }
  }

  async function showFile(result, selectedLayer = "", selectedField = "") {
    file.value = result.path;
    reset();
    if (result.error) {
      setFileError(result.error);
      return;
    }
    layers = result.layers;
    const names = layers.map((item) => item.name);
    setChoices(layer, "Kies een puntlaag…", names, selectedLayer || (names.length === 1 ? names[0] : ""));
    setFields(selectedField);
    await showSummary();
  }

  async function readFile(selectedLayer = "", selectedField = "") {
    const revision = ++fileRevision;
    const path = file.value.trim();
    reset();
    if (!path) return;
    summary.textContent = "Puntlagen laden…";
    try {
      const result = await api("validate_path", { ...fileOption, path });
      if (revision === fileRevision) await showFile(result, selectedLayer, selectedField);
    } catch (error) {
      if (revision === fileRevision) {
        clearSummary();
        setFileError(error.message);
      }
    }
  }

  file.addEventListener("input", () => {
    fileRevision++;
    reset();
  });
  file.addEventListener("change", () => readFile());
  choose.onclick = async () => {
    const revision = fileRevision;
    choose.disabled = true;
    try {
      const result = await api("browse", fileOption);
      if (!result.cancelled && revision === fileRevision) {
        fileRevision++;
        await showFile(result);
      }
    } catch (error) {
      if (revision === fileRevision) setFileError(error.message);
    } finally {
      choose.disabled = false;
    }
  };
  layer.onchange = () => setFields();
  field.onchange = showSummary;
  reset();

  return {
    async restore(options) {
      const [path, selectedLayer, selectedField] = classificationFlags.map((flag) =>
        options.find((option) => option.layer === fileOption.layer && option.flag === flag)?.value || "",
      );
      file.value = path;
      await readFile(selectedLayer, selectedField);
    },
    validate() {
      if (!file.value.trim() || ready) return;
      if (fileError.textContent) {
        throw new Error(fileError.textContent);
      }
      if (!layer.value || !field.value) {
        throw new Error("Kies bij Inlaten en doorlaten een GeoPackage, puntlaag en attribuut.");
      }
      throw new Error("Controleer bij Inlaten en doorlaten of het attribuut geldige classificaties bevat.");
    },
  };
}
