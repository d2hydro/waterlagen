const one = id => document.getElementById(id);
const production = one("production-panel");
const title = one("rm-workspace-title");
let returnButton;
let productionTitle;

production.addEventListener("click", event => {
  const button = event.target.closest("#rm-open-upstream, #rm-open-discharge");
  if (!button) return;
  returnButton = button;
  productionTitle = title.textContent;
  production.dispatchEvent(new Event("runmaker:leave-production"));
  production.hidden = one("rm-header-tools").hidden = true;
  one("rm-analysis-tools").hidden = false;
  one(button.getAttribute("aria-controls")).hidden = false;
  title.textContent = button.textContent;
  title.focus();
});

one("rm-back-to-layer-options").onclick = () => {
  one("upstream-panel").hidden = one("discharge-panel").hidden = true;
  one("rm-analysis-tools").hidden = true;
  production.hidden = one("rm-header-tools").hidden = false;
  title.textContent = productionTitle;
  returnButton.focus();
};

const form = one("up-run-form");
const fields = form.elements;
const status = one("up-run-status");
const preview = one("up-command");

form.addEventListener("input", () => {
  preview.hidden = true;
  status.textContent = "";
});
form.addEventListener("change", () => {
  const ownGoals = fields.targets.value === "file";
  const ownClasses = fields.inlets.value === "file";
  for (const row of form.querySelectorAll("[data-up-target-file]")) row.hidden = !ownGoals;
  fields.goals.required = ownGoals;
  for (const row of form.querySelectorAll("[data-up-classes]")) row.hidden = !ownClasses;
  fields.classes.required = ownClasses;
});

async function request(action, values) {
  const response = await fetch("api/upstream-run-" + action, {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(values),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

form.addEventListener("click", async event => {
  const button = event.target.closest("[data-up-file]");
  if (!button) return;
  button.disabled = true;
  try {
    const kind = button.dataset.upFile;
    const result = await request("choose", {kind});
    if (result.path) {
      if (kind === "goals" && result.path !== fields.goals.value) fields.goalLayer.value = "";
      fields[kind].value = result.path;
      fields[kind].dispatchEvent(new Event("input", {bubbles: true}));
    }
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  const action = event.submitter?.value || "preview";
  const values = Object.fromEntries(new FormData(form));
  values.start = action === "start";
  const controls = form.querySelector("fieldset");
  controls.disabled = true;
  preview.hidden = true;
  status.textContent = "Invoer controleren…";
  try {
    const result = await request(action === "preview" ? "preview" : "save", values);
    if (result.cancelled) status.textContent = "Opslaan geannuleerd.";
    else if (result.command) {
      preview.textContent = result.command;
      preview.hidden = false;
      status.textContent = "";
    } else {
      status.textContent = (result.started ? "Run gestart met " : "Runscript opgeslagen in ") + result.path;
    }
  } catch (error) {
    status.textContent = error.message;
  } finally {
    controls.disabled = false;
  }
});

production.addEventListener("runmaker:load-upstream", event => {
  form.reset();
  for (const [key, value] of Object.entries(event.detail)) {
    const field = fields.namedItem(key);
    if (!field) continue;
    if (field.type === "checkbox") field.checked = value;
    else field.value = value;
  }
  form.dispatchEvent(new Event("change"));
  preview.hidden = true;
  status.textContent = "";
  one("rm-open-upstream").click();
});
