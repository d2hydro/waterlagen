import { initializePoints } from "./distribution_points.js";
import { addFileIcon } from "./file_icon.js";

const { extent, geoMercator, geoPath } = window.d3;
const root = document.getElementById("run-map-preview");
const q = (s) => root.querySelector(s);
const productionPanel = q("#production-panel");
const data = await loadApplication();
let outputRoot = "";
let downloadRoot = "";
let filePath = "",
  fileLayer = "",
  fileFeature = null,
  boundsFeature = null,
  savedDrawing = "";
for (const icon of root.querySelectorAll("[data-icon]")) {
  const source = `url("${data.icons[icon.dataset.icon]}")`;
  icon.style.maskImage = source;
  icon.style.webkitMaskImage = source;
}
q("#rm-logo").src = "data:image/png;base64," + data.logo;
const features = data.authorities.features.sort((a, b) =>
  a.properties.name.localeCompare(b.properties.name, "nl"),
);
const projection = geoMercator().fitExtent(
  [
    [12, 35],
    [388, 491],
  ],
  data.country,
);
q("#rm-map").setAttribute("viewBox", "0 0 400 530");
const path = geoPath(projection).digits(8),
  ns = "http://www.w3.org/2000/svg";
let selected = new Set(["12"]),
  mode = "authorities",
  drawingShape = "polygon",
  points = [],
  finished = false,
  fileLoaded = false,
  zoom = 1;
let suppressMapClick = false,
  panStart = null,
  rectangleStart = null;
function svgElement(tag, attrs, parent) {
  const el = document.createElementNS(ns, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  parent.append(el);
  return el;
}
const geo = q("#rm-geography"),
  drawing = q("#rm-drawing");
const country = svgElement("path", { d: path(data.country), class: "country" }, geo);
const boundaryCasings = svgElement("g", { "aria-hidden": "true", "pointer-events": "none" }, geo);
const paths = new Map();
for (const f of features) {
  const outline = path(f);
  svgElement("path", { d: outline, class: "authority-casing" }, boundaryCasings);
  const el = svgElement(
    "path",
    { d: outline, class: "authority", "data-code": f.properties.code },
    geo,
  );
  const title = svgElement("title", {}, el);
  title.textContent = f.properties.name;
  el.addEventListener("click", () => {
    if (mode === "authorities") {
      toggle(f.properties.code);
    }
  });
  el.addEventListener("mouseenter", () => {
    if (mode === "authorities") {
      q("#rm-map-hint").textContent = f.properties.name;
    }
  });
  paths.set(f.properties.code, el);
  const row = document.createElement("label");
  row.className = "authority-row";
  const input = document.createElement("input");
  input.type = "checkbox";
  input.value = f.properties.code;
  input.addEventListener("change", () => toggle(f.properties.code));
  row.append(input, document.createTextNode(f.properties.name));
  q("#rm-list").append(row);
}
function addInfoIcon(link) {
  const icon = svgElement("svg", {
    viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.7", "stroke-linecap": "round", "aria-hidden": "true",
  }, link);
  svgElement("circle", { cx: 12, cy: 12, r: 9 }, icon);
  svgElement("path", { d: "M12 11v6m0-10v.5" }, icon);
}
for (const button of root.querySelectorAll(".run-field .info")) {
  addInfoIcon(button);
  const help = document.getElementById(button.getAttribute("aria-controls"));
  button.onclick = () => {
    help.hidden = !help.hidden;
    button.setAttribute("aria-expanded", String(!help.hidden));
  };
}
addFileIcon(q("#rm-file-demo"), "Bestand openen");
const layers = data.layers;
for (const [key, name] of layers) {
  const row = document.createElement("div");
  row.className = "layer";
  const label = document.createElement("label");
  const check = document.createElement("input");
  check.type = "checkbox";
  check.value = key;
  check.checked = key === "dem" || (key === "afwateringseenheden" && layers.length === 1);
  check.addEventListener("change", render);
  const layerTitle = document.createElement("span");
  layerTitle.className = "layer-title";
  layerTitle.textContent = name;
  label.append(check, layerTitle);
  const info = document.createElement("a");
  info.href = data.layer_help[key].url;
  info.target = "_blank";
  info.rel = "noopener";
  info.className = "info";
  addInfoIcon(info);
  info.title = "Open de handleiding: " + name;
  info.setAttribute("aria-label", "Handleiding: " + name);
  const layerName = document.createElement("div");
  layerName.className = "layer-name";
  layerName.append(label, info);
  row.append(layerName);
  const extra = document.createElement("button");
  extra.className = "extra";
  const settingsIcon = svgElement("svg", {
    viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.7", "stroke-linecap": "round", "aria-hidden": "true",
  }, extra);
  svgElement("path", { d: "M4 7h3m6 0h7M4 17h7m6 0h3" }, settingsIcon);
  svgElement("circle", { cx: 10, cy: 7, r: 3 }, settingsIcon);
  svgElement("circle", { cx: 14, cy: 17, r: 3 }, settingsIcon);
  extra.append(document.createTextNode("Laagopties"));
  extra.title = "Laagopties voor " + name;
  extra.setAttribute("aria-label", extra.title);
  row.append(extra);
  q("#rm-layers").append(row);
}
function toggle(code) {
  if (selected.has(code)) {
    selected.delete(code);
  } else {
    selected.add(code);
  }
  render();
  remember();
}
let messageTimer;
let messageAnchor;
function positionMessage() {
  const notice = q("#rm-message");
  if (notice.hidden || !messageAnchor) {
    return;
  }
  const frame = root.getBoundingClientRect();
  const button = messageAnchor.getBoundingClientRect();
  const group = messageAnchor.closest(".footer, .top")?.getBoundingClientRect() ?? button;
  const width = notice.offsetWidth;
  const height = notice.offsetHeight;
  const left = Math.max(12, Math.min(button.right - frame.left - width, frame.width - width - 12));
  const above = group.top - frame.top - height - 8;
  const below = group.bottom - frame.top + 8;
  const top = above >= 12 ? above : Math.max(12, Math.min(below, frame.height - height - 12));
  notice.style.left = `${left}px`;
  notice.style.top = `${top}px`;
}
function message(text, { anchor = null, detail = "", success = false } = {}) {
  const notice = q("#rm-message");
  clearTimeout(messageTimer);
  messageAnchor = anchor;
  notice.classList.toggle("toast-anchored", Boolean(anchor));
  notice.classList.toggle("toast-success", success);
  notice.style.removeProperty("left");
  notice.style.removeProperty("top");
  const heading = document.createElement(detail ? "strong" : "span");
  heading.textContent = text;
  notice.replaceChildren(heading);
  if (detail) {
    const description = document.createElement("span");
    description.className = "toast-detail";
    description.textContent = detail;
    notice.append(description);
  }
  if (success) {
    messageTimer = setTimeout(() => (notice.hidden = true), 6000);
  } else {
    const close = document.createElement("button");
    close.className = "toast-close";
    close.textContent = "\u00d7";
    close.setAttribute("aria-label", "Melding sluiten");
    close.onclick = () => (notice.hidden = true);
    notice.append(close);
  }
  notice.hidden = false;
  positionMessage();
}
window.addEventListener("resize", positionMessage);
root.addEventListener("scroll", positionMessage, true);

function showRunNotice(text, path, anchor) {
  message(text, { anchor, detail: path.split(/[\\/]/).pop(), success: true });
}
function remember() {}
let viewCenter = [200, 265];
let countryOverview = true;
const maximumZoom = 16384;
function setZoom(value, center = viewCenter) {
  countryOverview = false;
  zoom = Math.min(maximumZoom, Math.max(0.7, value));
  viewCenter = center;
  const transform = `translate(${200 - center[0] * zoom} ${265 - center[1] * zoom}) scale(${zoom})`;
  geo.setAttribute("transform", transform);
  drawing.setAttribute("transform", transform);
  renderDrawingControls();
  for (const marker of geo.querySelectorAll(".distribution-point")) marker.setAttribute("r", 5 / zoom);
}
// Gebruik de volledige kaartbreedte en -hoogte, met een kleine rand.
function fitCountry() {
  const rectangle = q("#rm-map").getBoundingClientRect();
  const width = rectangle.width || 400;
  const height = rectangle.height || 530;
  const screenScale = Math.min(width / 400, height / 530);
  const [[left, top], [right, bottom]] = path.bounds(data.country);
  const factor = Math.min(
    Math.max(1, width - 16) / (screenScale * (right - left)),
    Math.max(1, height - 84) / (screenScale * (bottom - top)),
  );
  setZoom(factor, [(left + right) / 2, (top + bottom) / 2 - 22 / (screenScale * factor)]);
  countryOverview = true;
}
q("#rm-zoom-in").onclick = () => setZoom(zoom * 1.4);
q("#rm-zoom-out").onclick = () => setZoom(zoom / 1.4);
q("#rm-reset").onclick = () => fitCountry();
q(".map").addEventListener(
  "wheel",
  (event) => {
    if (event.target.closest(".area-popover, .selection-popup")) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const svg = q("#rm-map"),
      pointer = svg.createSVGPoint();
    pointer.x = event.clientX;
    pointer.y = event.clientY;
    const position = pointer.matrixTransform(svg.getScreenCTM().inverse());
    const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1);
    const nextZoom = Math.min(
      maximumZoom,
      Math.max(0.7, zoom * Math.exp(-Math.max(-160, Math.min(160, delta)) * 0.0015)),
    );
    const worldX = (position.x - 200) / zoom + viewCenter[0],
      worldY = (position.y - 265) / zoom + viewCenter[1];
    setZoom(nextZoom, [
      worldX - (position.x - 200) / nextZoom,
      worldY - (position.y - 265) / nextZoom,
    ]);
  },
  { passive: false },
);
function mapPosition(event, element = geo) {
  const point = q("#rm-map").createSVGPoint();
  point.x = event.clientX;
  point.y = event.clientY;
  return point.matrixTransform(element.getScreenCTM().inverse());
}
function nearFirstPoint(event) {
  if (points.length < 3) {
    return false;
  }
  const point = q("#rm-map").createSVGPoint();
  [point.x, point.y] = points[0];
  const screen = point.matrixTransform(geo.getScreenCTM());
  return Math.hypot(event.clientX - screen.x, event.clientY - screen.y) <= 13;
}
function finishPolygon() {
  if (points.length < 3) {
    return;
  }
  finished = true;
  render();
  q("#rm-message").hidden = true;
  remember();
}
function rectanglePoints(first, last) {
  return [first, [last[0], first[1]], last, [first[0], last[1]]];
}
function finishRectangle(first, last) {
  if (first[0] === last[0] || first[1] === last[1]) {
    return;
  }
  points = rectanglePoints(first, last);
  finishPolygon();
}
function previewRectangle(first, last) {
  let preview = q("#rm-rectangle-preview");
  if (!preview) {
    preview = svgElement(
      "polygon",
      { id: "rm-rectangle-preview", class: "drawing-guide" },
      drawing,
    );
  }
  preview.setAttribute(
    "points",
    rectanglePoints(first, last)
      .map((point) => point.join(","))
      .join(" "),
  );
}
q("#rm-map").addEventListener("click", (event) => {
  if (suppressMapClick || !root.classList.contains("is-drawing") || finished || event.detail > 1) {
    return;
  }
  if (drawingShape === "rectangle") {
    const position = mapPosition(event);
    const corner = [position.x, position.y];
    if (points.length) {
      finishRectangle(points[0], corner);
    } else {
      points = [corner];
      render();
    }
    return;
  }
  if (nearFirstPoint(event)) {
    finishPolygon();
    return;
  }
  const pos = mapPosition(event);
  points.push([+pos.x.toFixed(8), +pos.y.toFixed(8)]);
  render();
  remember();
});
q("#rm-map").addEventListener("dblclick", (event) => {
  if (root.classList.contains("is-drawing") && drawingShape === "polygon" && !finished) {
    event.preventDefault();
    finishPolygon();
  }
});
q("#rm-map").addEventListener("pointerdown", (event) => {
  if (event.button !== 0 && event.button !== 1) {
    return;
  }
  suppressMapClick = false;
  if (root.classList.contains("is-drawing") && drawingShape === "rectangle" && !finished && event.button === 0) {
    const position = mapPosition(event);
    rectangleStart = {
      id: event.pointerId,
      x: event.clientX,
      y: event.clientY,
      corner: points[0] || [position.x, position.y],
    };
    q("#rm-map").setPointerCapture(event.pointerId);
    return;
  }
  const position = mapPosition(event, q("#rm-map"));
  panStart = {
    id: event.pointerId,
    x: event.clientX,
    y: event.clientY,
    position,
    center: [...viewCenter],
    zoom,
  };
});
q("#rm-map").addEventListener("pointermove", (event) => {
  if (root.classList.contains("is-drawing") && drawingShape === "rectangle" && !finished && !panStart) {
    const first = rectangleStart?.corner || points[0];
    if (first) {
      const position = mapPosition(event);
      previewRectangle(first, [position.x, position.y]);
    }
    return;
  }
  if (panStart && panStart.id === event.pointerId) {
    if (
      !suppressMapClick &&
      Math.hypot(event.clientX - panStart.x, event.clientY - panStart.y) < 5
    ) {
      return;
    }
    suppressMapClick = true;
    root.classList.add("is-panning");
    q("#rm-map").setPointerCapture(event.pointerId);
    const position = mapPosition(event, q("#rm-map"));
    setZoom(panStart.zoom, [
      panStart.center[0] - (position.x - panStart.position.x) / panStart.zoom,
      panStart.center[1] - (position.y - panStart.position.y) / panStart.zoom,
    ]);
    return;
  }
  if (mode === "draw" && !finished && points.length) {
    const guide = q("#rm-drawing-guide"),
      position = nearFirstPoint(event) ? { x: points[0][0], y: points[0][1] } : mapPosition(event),
      last = points[points.length - 1];
    if (guide) {
      guide.setAttribute("points", `${last[0]},${last[1]} ${position.x},${position.y}`);
    }
  }
});
q("#rm-map").addEventListener("pointerup", (event) => {
  if (rectangleStart?.id !== event.pointerId) {
    return;
  }
  const start = rectangleStart;
  rectangleStart = null;
  if (Math.hypot(event.clientX - start.x, event.clientY - start.y) > 5) {
    const position = mapPosition(event);
    suppressMapClick = true;
    finishRectangle(start.corner, [position.x, position.y]);
  }
  if (q("#rm-map").hasPointerCapture(event.pointerId)) {
    q("#rm-map").releasePointerCapture(event.pointerId);
  }
});
q("#rm-map").addEventListener("pointercancel", () => {
  rectangleStart = null;
  q("#rm-rectangle-preview")?.remove();
});
function stopPanning(event) {
  if (panStart?.id !== event.pointerId) {
    return;
  }
  panStart = null;
  root.classList.remove("is-panning");
  if (q("#rm-map").hasPointerCapture(event.pointerId)) {
    q("#rm-map").releasePointerCapture(event.pointerId);
  }
}
q("#rm-map").addEventListener("pointerup", stopPanning);
q("#rm-map").addEventListener("pointercancel", stopPanning);
q("#rm-map").addEventListener("lostpointercapture", stopPanning);
q("#rm-map").addEventListener("pointerleave", () => {
  if (!panStart) {
    q("#rm-drawing-guide")?.setAttribute("points", "");
  }
});
q("#rm-map").addEventListener(
  "click",
  (event) => {
    if (suppressMapClick) {
      event.stopImmediatePropagation();
      event.preventDefault();
    }
  },
  true,
);
q("#rm-undo").onclick = () => {
  if (finished) {
    finished = false;
  } else {
    points.pop();
  }
  q("#rm-message").hidden = true;
  render();
  remember();
};
q("#rm-finish").onclick = finishPolygon;
const optionPanels = new Map([["run", q("#rm-run-details")]]),
  optionButtons = new Map([["run", q("#rm-run-options")]]);
function addOptionGroup(fields, title, flags) {
  const details = document.createElement("details");
  details.className = "option-group";
  const summary = document.createElement("summary");
  summary.textContent = title;
  const grid = document.createElement("div");
  grid.className = "option-grid";
  for (const flag of flags) {
    const field = fields.querySelector(`[data-flag="${flag}"]`);
    grid.append(field.closest("label"));
  }
  details.append(summary, grid);
  fields.append(details);
  return details;
}

function closeOptions() {
  for (const [key, panel] of optionPanels) {
    panel.hidden = true;
    optionButtons.get(key).setAttribute("aria-expanded", "false");
  }
}
function toggleOptions(key) {
  const panel = optionPanels.get(key),
    show = panel.hidden;
  closeOptions();
  if (show) {
    closeAreaPopovers();
    closeSelectionPopup();
    panel.hidden = false;
    if (key === "dem") updateCoverage();
    optionButtons.get(key).setAttribute("aria-expanded", "true");
    panel.querySelector("header button").focus();
  }
}
q("#rm-run-options").onclick = () => toggleOptions("run");
q("#rm-run-details-close").onclick = () => {
  closeOptions();
  q("#rm-run-options").focus();
};
for (const [index, [key, name]] of layers.entries()) {
  const row = q("#rm-layers").children[index];
  const button = row.querySelector(".extra");
  const panel = document.createElement("section");
  panel.id = "rm-extra-" + key;
  panel.className = "extra-panel";
  panel.hidden = true;
  panel.setAttribute("role", "dialog");
  panel.setAttribute("aria-label", "Extra opties " + name);
  const header = document.createElement("header"),
    title = document.createElement("h3"),
    close = document.createElement("button"),
    fields = document.createElement("div");
  title.textContent = name;
  title.id = panel.id + "-title";
  panel.setAttribute("aria-labelledby", title.id);
  close.textContent = "×";
  close.setAttribute("aria-label", "Extra opties sluiten");
  fields.className = "extra-fields";
  close.onclick = () => {
    closeOptions();
    button.focus();
  };
  header.append(title, close);
  panel.append(header, fields);
  for (const option of data.options[key] || []) {
    const label = document.createElement("label");
    label.className = option.kind === "boolean" ? "boolean" : "field";
    if (["file", "directory", "toml", "text", "boolean"].includes(option.kind)) {
      label.classList.add("option-wide");
    }
    const caption = document.createElement("span");
    const ownDtm = key === "dem" && option.flag === "ahn-vrt";
    caption.textContent = ownDtm ? "VRT-bestand" : option.label;
    const help = document.createElement("a");
    help.className = "info";
    addInfoIcon(help);
    help.href = option.url;
    help.target = "_blank";
    help.rel = "noopener";
    help.title = option.help.summary;
    help.setAttribute("aria-label", "Uitleg: " + option.label);
    caption.append(help);
    let input;
    if (option.kind === "choice") {
      input = document.createElement("select");
      for (const value of option.choices) {
        const choice = document.createElement("option");
        choice.value = value;
        if (option.flag === "ahn-version") {
          if (!value && key === "afwateringseenheden") {
            choice.textContent = "Standaard (nieuwste bij nieuwe run)";
          } else {
            choice.textContent = !value || value === "latest" ? "Nieuwste beschikbare AHN" : "AHN" + value;
          }
        } else {
          choice.textContent = value;
        }
        input.append(choice);
      }
    } else {
      input = document.createElement("input");
      input.type =
        option.kind === "boolean"
          ? "checkbox"
          : ["number", "integer"].includes(option.kind)
            ? "number"
            : "text";
    }
    input.dataset.flag = option.flag;
    input.dataset.layer = key;
    input.dataset.kind = option.kind;
    input.dataset.authority = String(option.authority_only);
    input.dataset.default = String(option.default);
    if (option.kind === "boolean") {
      input.checked = !!option.default;
      label.append(input, caption);
    } else {
      input.value = option.default;
      input.step = option.kind === "integer" ? "1" : "any";
      if (option.minimum !== null) {
        input.min = option.minimum;
      }
      if (option.maximum !== null) {
        input.max = option.maximum;
      }
      label.append(caption, input);
    }
    fields.append(label);
    addOptionActions(label, input, option, key);
    if (key === "dem" && option.flag === "ahn-version") {
      const custom = document.createElement("option");
      custom.value = "vrt";
      custom.textContent = "Eigen DTM (.vrt)";
      input.append(custom);
      input.id = "rm-ahn-source";
      label.classList.add("option-wide");
      const status = document.createElement("div");
      status.className = "option-wide ahn-status";
      status.innerHTML = '<button type="button">Controleer dekking</button> <span role="status"></span>';
      status.querySelector("button").onclick = checkCoverage;
      const hint = document.createElement("div");
      hint.className = "hint option-wide";
      hint.textContent = "Open na de run dem_bron.tif voor de herkomst van de hoogte per cel.";
      fields.append(status, hint);
      input.onchange = () => { updateDtmField(); updateCoverage(); };
    }
    if (ownDtm) label.hidden = true;
    if (option.hint) {
      const hint = document.createElement("div");
      hint.className = "hint";
      hint.textContent = option.hint;
      hint.id = `rm-hint-${key}-${option.flag}`;
      input.setAttribute("aria-describedby", hint.id);
      label.append(hint);
    }
  }
  if (key === "dem") {
    fields.append(q("#rm-ahn-result-controls").content.cloneNode(true));
    const floor = addOptionGroup(fields, "Vloerpeil van gebouwen", [
      "building-initial-buffer-m", "building-buffer-step-m", "building-max-search-distance-m",
      "building-percentile", "building-offset-m", "building-workers",
    ]);
    floor.classList.add("floor-settings");
    addOptionGroup(fields, "Ontbrekende terreinhoogtes aanvullen", ["interpolation-max-distance-m"]);
  }
  if (key === "afwateringseenheden") {
    addOptionGroup(fields, "HyDAMO en Rijkswateren", ["eigen-hydamo", "met-rijkswateren", "rijkswateren-url"]);
    addOptionGroup(fields, "Afstroming en duikers", [
      "dem-resampling", "duiker-tolerance", "waterloop-snapafstand", "max-aansluitlengte",
      "max-complex-routelengte", "overige-waterschappen",
    ]);
    q(".form-content").append(q("#rm-drainage-analysis-control").content.cloneNode(true));
    if (layers.length === 1) {
      q("#rm-layers-title").textContent = "Nieuwe basisrun";
      q("#rm-run-settings-title").parentElement.append(q(".results-folder"));
      q("#rm-workspace-title").textContent = "Runmaker afwateringseenheden";
    }
  }
  productionPanel.append(panel);
  button.setAttribute("aria-expanded", "false");
  button.setAttribute("aria-controls", panel.id);
  button.onclick = () => toggleOptions(key);
  optionPanels.set(key, panel);
  optionButtons.set(key, button);
}
productionPanel.addEventListener("runmaker:leave-production", closeOptions);
document.addEventListener("pointerdown", (event) => {
  if (
    ![...optionPanels.values(), ...optionButtons.values()].some((element) =>
      element.contains(event.target),
    )
  ) {
    closeOptions();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !event.defaultPrevented) {
    for (const [key, panel] of optionPanels) {
      if (!panel.hidden) {
        event.preventDefault();
        closeOptions();
        optionButtons.get(key).focus();
        break;
      }
    }
  }
});
function render() {
  renderForm();
  renderSelectionOutline();
  renderDrawingControls();
  updateSelectionDetails();
  scheduleLandusePreview();
  updateCoverage();
}

const selectionOutline = svgElement("g", { "pointer-events": "none", "aria-hidden": "true" }, geo);
function renderSelectionOutline() {
  selectionOutline.replaceChildren();
  const chosen =
    mode === "country"
      ? [data.country]
      : mode === "authorities"
        ? features.filter((feature) => selected.has(feature.properties.code))
        : mode === "file" && fileFeature
          ? [fileFeature]
          : mode === "bounds" && boundsFeature
            ? [boundsFeature]
            : [];
  const parent = mode === "file" || mode === "bounds" ? drawing : selectionOutline;
  for (const feature of chosen)
    svgElement("path", { d: path(feature), class: "selection-outline selection-halo" }, parent);
  for (const feature of chosen)
    svgElement("path", { d: path(feature), class: "selection-outline selection-color" }, parent);
}
function setBackground(kind) {
  const switchLabel = kind === "satellite" ? "Stratenkaart tonen" : "Luchtfoto tonen";
  backgroundButton.title = switchLabel;
  backgroundButton.setAttribute("aria-label", switchLabel);
  root.classList.toggle("with-basemap", kind !== "plain");
  root.classList.toggle("satellite-map", kind === "satellite");
  const label = q("#rm-attribution");
  label.replaceChildren();
  if (kind === "plain") {
    label.textContent = "Achtergrond zonder straten";
    return;
  }
  const link = document.createElement("a");
  link.target = "_blank";
  link.rel = "noopener";
  link.href =
    kind === "streets"
      ? "https://www.openstreetmap.org/copyright"
      : "https://www.pdok.nl/introductie/-/article/pdok-luchtfoto-rgb-open-";
  link.textContent =
    kind === "streets" ? "© OpenStreetMap contributors" : "PDOK · Beeldmateriaal Nederland";
  label.append(link, document.createTextNode(" · overzichtsbeeld"));
}
const backgroundButton = q("#rm-background");
backgroundButton.onclick = () => setBackground(tileProvider === "satellite" ? "streets" : "satellite");
const areaPopovers = new Map([
  ["choose", q("#rm-area-menu")],
  ["custom", q("#rm-custom-editor")],
]);
const coordinateHint = document.createElement("p");
coordinateHint.className = "muted";
coordinateHint.textContent = data.crs + " · coördinaten in meters";
q("#rm-bounds-panel").append(coordinateHint);
const chooseAuthorities = q("#rm-choose-authorities");
chooseAuthorities.onclick = () => {
  if (areaPopovers.get("choose").hidden) {
    openAreaPopover("choose");
    q("#rm-area-menu header button").focus({ preventScroll: true });
  } else {
    closeAreaPopovers();
  }
};
function closeAreaPopovers() {
  chooseAuthorities.setAttribute("aria-expanded", "false");
  for (const panel of areaPopovers.values()) {
    panel.hidden = true;
  }
  renderDrawingControls();
}
function openAreaPopover(key) {
  closeAreaPopovers();
  closeOptions();
  closeSelectionPopup();
  areaPopovers.get(key).hidden = false;
  chooseAuthorities.setAttribute("aria-expanded", String(key === "choose"));
  renderDrawingControls();
}
function closeAreaAndFocusChoice() {
  closeAreaPopovers();
  q('[name="area-kind"]:checked').focus({ preventScroll: true });
}
for (const button of root.querySelectorAll("[data-close-area]")) {
  button.onclick = closeAreaAndFocusChoice;
}
function chooseAreaMode(value) {
  mode = value;
  q("#rm-methods").hidden = mode !== "custom";
  rectangleStart = null;
  q("#rm-message").hidden = true;
  closeAreaPopovers();
  closeSelectionPopup();
  if (mode === "country") {
    fitCountry();
  }
  render();
  if (mode !== "country" && mode !== "authorities") {
    openAreaPopover("custom");
  }
  remember();
}
function showMethodList() {
  q("#rm-methods").hidden = false;
  openAreaPopover("custom");
  render();
  q("#rm-methods button").focus({ preventScroll: true });
}
for (const radio of root.querySelectorAll('[name="area-kind"]')) {
  radio.onclick = () => {
    if (radio.value === "custom" && mode !== "country" && mode !== "authorities") {
      if (q("#rm-custom-editor").hidden) {
        showMethodList();
      } else {
        closeAreaPopovers();
      }
    } else {
      chooseAreaMode(radio.value);
      if (mode === "custom") {
        q("#rm-methods button").focus({ preventScroll: true });
      }
    }
  };
}
q("#rm-change-method").onclick = showMethodList;
for (const button of root.querySelectorAll("[data-method]")) {
  button.onclick = () => {
    chooseAreaMode(button.dataset.method);
    q("#rm-change-method").focus({ preventScroll: true });
  };
}
document.addEventListener("pointerdown", (event) => {
  if ((mode === "draw" || mode === "authorities") && event.target.closest(".map")) {
    return;
  }
  if (!event.target.closest('.area-popover, .area-choices')) {
    closeAreaPopovers();
  }
});
root.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    if ([...areaPopovers.values()].some((panel) => !panel.hidden)) {
      closeAreaAndFocusChoice();
    }
  }
});
const useBounds = document.createElement("button");
useBounds.textContent = "Gebied gebruiken";
useBounds.className = "primary";
useBounds.onclick = readBounds;
q("#rm-bounds-panel").append(useBounds);
const drawingToolbar = document.createElement("div");
drawingToolbar.id = "rm-drawing-toolbar";
drawingToolbar.className = "drawing-toolbar";
drawingToolbar.hidden = true;
drawingToolbar.setAttribute("role", "region");
drawingToolbar.setAttribute("aria-label", "Gebied tekenen");
const drawingHeader = document.createElement("header");
const drawingStatus = document.createElement("span");
drawingStatus.className = "drawing-status";
drawingStatus.setAttribute("aria-live", "polite");
drawingHeader.append(drawingStatus);
const drawingActions = document.createElement("div");
drawingActions.className = "drawing-actions";
const undoDrawing = document.createElement("button");
undoDrawing.textContent = "Punt terug";
undoDrawing.onclick = () => q("#rm-undo").click();
const closeDrawing = document.createElement("button");
closeDrawing.textContent = "Polygoon sluiten";
closeDrawing.className = "primary";
closeDrawing.onclick = finishPolygon;
const saveDrawing = document.createElement("button");
saveDrawing.textContent = "Opslaan als GeoPackage…";
saveDrawing.className = "primary save-drawing";
saveDrawing.onclick = saveDrawnArea;
const restartDrawing = document.createElement("button");
restartDrawing.textContent = "Opnieuw tekenen";
restartDrawing.onclick = () => {
  points = [];
  finished = false;
  render();
  remember();
};
drawingActions.append(undoDrawing, closeDrawing, saveDrawing, restartDrawing);
const drawingHint = document.createElement("p");
drawingHint.textContent = "Klik voor punten · sleep om te verschuiven · muiswiel om te zoomen";
drawingToolbar.append(drawingHeader, drawingHint, drawingActions);
q("#rm-custom-editor").append(drawingToolbar);
function renderDrawingControls() {
  const editing = q("#point-editor").hidden && mode === "draw" && !q("#rm-custom-editor").hidden && q("#rm-methods").hidden;
  const active = editing && !finished;
  root.classList.toggle("is-drawing", active);
  const saved = drawingIsSaved();
  drawingToolbar.hidden = !editing;
  undoDrawing.hidden = drawingShape === "rectangle";
  closeDrawing.hidden = finished || drawingShape === "rectangle";
  saveDrawing.hidden = !finished;
  restartDrawing.hidden = !finished && drawingShape !== "rectangle";
  undoDrawing.disabled = !points.length;
  closeDrawing.disabled = points.length < 3;
  undoDrawing.title = finished ? "Sluiting ongedaan maken" : "Laatste punt verwijderen";
  drawingStatus.textContent = finished
    ? saved ? "Opgeslagen" : "Gesloten"
    : points.length + (points.length === 1 ? " punt" : " punten");
  drawingStatus.classList.toggle("is-complete", !!saved);
  if (finished) {
    drawingHint.textContent = saved
      ? "Je gebied is klaar voor de run."
      : "Bewaar je gebied als GeoPackage om het voor de run te gebruiken.";
  } else if (drawingShape === "rectangle") {
    drawingHint.textContent = "Sleep op de kaart of klik twee tegenoverliggende hoeken.";
  } else {
    drawingHint.textContent = points.length < 3
      ? "Klik op de kaart om minstens drie hoekpunten te plaatsen."
      : "Voeg punten toe of sluit het gebied met de knop hieronder.";
  }
  drawing.querySelector(".first-point")?.remove();
  q("#rm-drawing-guide")?.remove();
  const matrix = geo.getScreenCTM();
  if (!matrix) {
    return;
  }
  const scale = Math.hypot(matrix.a, matrix.b);
  for (const point of drawing.querySelectorAll(".point")) point.setAttribute("r", 3.5 / scale);
  if (active && points.length && drawingShape === "polygon") {
    svgElement(
      "circle",
      { cx: points[0][0], cy: points[0][1], r: 6 / scale, class: "first-point" },
      drawing,
    );
    svgElement("polyline", { id: "rm-drawing-guide", points: "", class: "drawing-guide" }, drawing);
  }
}
let selectionExpanded = false;
const selectionSummary = q(".area-summary");
const selectionToggle = document.createElement("button");
selectionToggle.className = "selection-toggle";
selectionToggle.setAttribute("aria-controls", "rm-selection-popup");
selectionSummary.append(selectionToggle);
const selectionPopup = document.createElement("section");
selectionPopup.id = "rm-selection-popup";
selectionPopup.className = "selection-popup";
selectionPopup.hidden = true;
selectionPopup.setAttribute("role", "dialog");
selectionPopup.setAttribute("aria-label", "Volledige gebiedsselectie");
const popupHeader = document.createElement("header"),
  popupTitle = document.createElement("h3"),
  popupClose = document.createElement("button"),
  popupList = document.createElement("ul");
popupClose.textContent = "×";
popupClose.setAttribute("aria-label", "Selectie sluiten");
popupHeader.append(popupTitle, popupClose);
selectionPopup.append(popupHeader, popupList);
q(".map").append(selectionPopup);
function updateSelectionDetails() {
  const detail = q("#rm-selection-detail");
  const custom = mode !== "country" && mode !== "authorities";
  q(".summary-line").hidden = custom;
  const hasCustomSelection = (mode === "draw" && finished) ||
    (mode === "file" && fileFeature !== null) || (mode === "bounds" && boundsFeature !== null);
  const hasMore = selected.size > 1 || detail.scrollWidth > detail.clientWidth + 1;
  selectionToggle.hidden = !selectionExpanded && !(custom ? hasCustomSelection : mode === "authorities" && hasMore);
  selectionSummary.hidden = custom && selectionToggle.hidden;
  selectionToggle.textContent = selectionExpanded ? "Selectie sluiten" : "Bekijk selectie";
  selectionToggle.setAttribute("aria-expanded", String(selectionExpanded));
  selectionPopup.hidden = !selectionExpanded;
  popupTitle.textContent = q("#rm-selection-title").textContent;
  popupList.replaceChildren();
  const names =
    mode === "authorities"
      ? features
          .filter((feature) => selected.has(feature.properties.code))
          .map((feature) => feature.properties.name)
      : [detail.textContent];
  for (const name of names) {
    const item = document.createElement("li");
    item.textContent = name;
    popupList.append(item);
  }
}
function closeSelectionPopup() {
  selectionExpanded = false;
  updateSelectionDetails();
}
popupClose.onclick = closeSelectionPopup;
document.addEventListener("pointerdown", (event) => {
  if (
    selectionExpanded &&
    !selectionPopup.contains(event.target) &&
    !selectionToggle.contains(event.target)
  ) {
    closeSelectionPopup();
  }
});
root.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && selectionExpanded) {
    closeSelectionPopup();
    selectionToggle.focus();
  }
});
selectionToggle.onclick = () => {
  const show = !selectionExpanded;
  closeAreaPopovers();
  closeOptions();
  selectionExpanded = show;
  if (show && mode === "draw" && finished) {
    const [left, right] = extent(points, ([x]) => x);
    const [top, bottom] = extent(points, ([, y]) => y);
    fitProjectedBounds([[left, top], [right, bottom]]);
  }
  updateSelectionDetails();
};
new ResizeObserver(updateSelectionDetails).observe(selectionSummary);

// Haal alleen tegels op voor het zichtbare kaartgebied.
const liveTiles = svgElement("g", { class: "map-tiles", "pointer-events": "none" }, geo);
geo.insertBefore(liveTiles, country);
let tileProvider = "streets",
  tileTimer,
  tileVersion = 0,
  tileSignature = "";
const tileNotice = document.createElement("button");
tileNotice.type = "button";
tileNotice.className = "live-map-status";
tileNotice.hidden = true;
q(".map").append(tileNotice);

function tileXY(longitude, latitude, level) {
  const count = 2 ** level;
  const radians = (Math.max(-85.05112878, Math.min(85.05112878, latitude)) * Math.PI) / 180;
  return [
    ((longitude + 180) / 360) * count,
    ((1 - Math.asinh(Math.tan(radians)) / Math.PI) / 2) * count,
  ];
}
function tileCorner(x, y, level) {
  const count = 2 ** level;
  return projection([
    (x / count) * 360 - 180,
    (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / count))) * 180) / Math.PI,
  ]);
}
function scheduleTiles() {
  clearTimeout(tileTimer);
  const matrix = geo.getScreenCTM();
  if (!matrix) {
    return;
  }
  const screenScale = Math.hypot(matrix.a, matrix.b);
  // De zichtbare schaal bepaalt het contrast, ook op een scherm met hoge pixeldichtheid.
  const displayLevel = Math.log2((2 * Math.PI * projection.scale() * screenScale) / 256);
  const detail = Math.max(0, Math.min(1, (displayLevel - 8) / 6));
  liveTiles.style.opacity = String(0.30 + 0.70 * detail);
  tileTimer = setTimeout(() => updateTiles(displayLevel), 160);
}
function updateTiles(displayLevel) {
  const matrix = geo.getScreenCTM(),
    rectangle = q("#rm-map").getBoundingClientRect();
  if (!matrix || rectangle.width === 0 || rectangle.height === 0) {
    return;
  }
  const maximumLevel = tileProvider === "satellite" ? 21 : 19;
  const level = Math.max(
    0,
    Math.min(maximumLevel, Math.ceil(displayLevel + Math.log2(window.devicePixelRatio))),
  );
  const point = q("#rm-map").createSVGPoint();
  point.x = rectangle.left;
  point.y = rectangle.top;
  const northwest = point.matrixTransform(matrix.inverse());
  point.x = rectangle.right;
  point.y = rectangle.bottom;
  const southeast = point.matrixTransform(matrix.inverse());
  const [west, north] = projection.invert([northwest.x, northwest.y]);
  const [east, south] = projection.invert([southeast.x, southeast.y]);
  const first = tileXY(west, north, level),
    last = tileXY(east, south, level);
  const count = 2 ** level;
  const xmin = Math.max(0, Math.floor(first[0])),
    xmax = Math.min(count - 1, Math.floor(last[0]));
  const ymin = Math.max(0, Math.floor(first[1])),
    ymax = Math.min(count - 1, Math.floor(last[1]));
  const signature = [tileProvider, level, xmin, ymin, xmax, ymax].join("/");
  if (signature === tileSignature) {
    return;
  }
  tileSignature = signature;
  const version = ++tileVersion;
  const group = svgElement("g", { "data-level": level, "data-provider": tileProvider }, liveTiles);
  const total = (xmax - xmin + 1) * (ymax - ymin + 1);
  let completed = 0,
    failed = 0;
  tileNotice.hidden = true;
  function tileDone(success) {
    completed += 1;
    if (!success) {
      failed += 1;
    }
    if (version !== tileVersion) {
      group.remove();
      return;
    }
    if (completed !== total) {
      return;
    }
    if (failed) {
      tileNotice.textContent = "Kaartdetail opnieuw laden";
      tileNotice.hidden = false;
    } else {
      for (const older of [...liveTiles.children])
        if (older !== group) {
          older.remove();
        }
    }
  }
  for (let y = ymin; y <= ymax; y++) {
    for (let x = xmin; x <= xmax; x++) {
      const upperLeft = tileCorner(x, y, level),
        lowerRight = tileCorner(x + 1, y + 1, level);
      const image = svgElement(
        "image",
        {
          x: upperLeft[0],
          y: upperLeft[1],
          width: lowerRight[0] - upperLeft[0],
          height: lowerRight[1] - upperLeft[1],
          preserveAspectRatio: "none",
        },
        group,
      );
      image.addEventListener("load", () => tileDone(true), { once: true });
      image.addEventListener("error", () => tileDone(false), { once: true });
      const source = tileProvider === "satellite" ? "aerial" : "streets";
      image.setAttribute("href", `tiles/${source}/${level}/${x}/${y}`);
    }
  }
}
tileNotice.onclick = () => {
  tileSignature = "";
  scheduleTiles();
};
const staticSetZoom = setZoom;
setZoom = function (value, center = viewCenter) {
  staticSetZoom(value, center);
  scheduleTiles();
};
const staticSetBackground = setBackground;
setBackground = function (kind) {
  staticSetBackground(kind);
  tileProvider = kind;
  tileVersion += 1;
  tileSignature = "";
  liveTiles.replaceChildren();
  q("#rm-attribution").lastChild.textContent =
    kind === "satellite" ? " · actueel · 5–8 cm" : " · detail per zoomniveau";
  scheduleTiles();
};
new ResizeObserver(() => {
  if (countryOverview) {
    fitCountry();
  }
  scheduleTiles();
}).observe(q("#rm-map"));
setBackground("streets");

// Dezelfde keuzes maken zowel het voorbeeldcommando als het opgeslagen BAT-bestand.
let actionPending = false,
  drawingPath = "",
  boundsSignature = "";

async function api(action, values = {}) {
  let response;
  try {
    response = await fetch("api/" + action, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(values),
    });
  } catch {
    throw new Error("Run maken is niet bereikbaar. Open run-maken.bat opnieuw.");
  }
  const result = await response.json();
  if (!response.ok) {
    throw new Error(result.error || "De opdracht kon niet worden uitgevoerd.");
  }
  return result;
}

async function loadApplication() {
  setInterval(() => api("heartbeat").catch(() => {}), 15000);
  const label = document.getElementById("rm-startup-message");
  const elapsed = document.getElementById("rm-startup-time");
  const start = performance.now();
  let pending = false;
  const clock = setInterval(async () => {
    elapsed.textContent = Math.floor((performance.now() - start) / 1000) + " s";
    if (pending) return;
    pending = true;
    try {
      const status = await api("startup_status");
      if (status.message && label.textContent !== status.message) label.textContent = status.message;
    } catch {
      // Bootstrap reports connection failures and offers a retry.
    } finally {
      pending = false;
    }
  }, 1000);
  try {
    const [settings, appearance] = await Promise.all([
      api("bootstrap"),
      fetch("appearance.json").then((response) => response.json()),
    ]);
    return { ...settings, ...appearance };
  } catch (error) {
    const loading = document.getElementById("loading");
    loading.textContent = error.message + " ";
    const retry = document.createElement("button");
    retry.textContent = "Opnieuw proberen";
    retry.onclick = () => location.reload();
    loading.append(retry);
    throw error;
  } finally {
    clearInterval(clock);
  }
}

async function act(button, operation, onError = error => message(error.message, { anchor: button })) {
  const runAction = button && ["rm-save", "rm-start", "rm-load", "rm-update"].includes(button.id);
  if (runAction && actionPending) {
    message("Rond de huidige run-opdracht eerst af.", { anchor: button });
    return;
  }
  if (runAction) {
    actionPending = true;
  }
  q("#rm-message").hidden = true;
  if (button) {
    button.disabled = true;
  }
  try {
    await operation();
  } catch (error) {
    onError(error);
  } finally {
    if (runAction) {
      actionPending = false;
    }
    if (button) {
      button.disabled = false;
    }
  }
}

function drawingIsSaved() {
  return finished && drawingPath && savedDrawing === JSON.stringify(points);
}

function collectArea() {
  if (mode === "custom") {
    throw new Error("Kies hoe je het eigen gebied wilt opgeven.");
  }
  if (mode === "draw" && !drawingIsSaved()) {
    throw new Error("Sluit de polygoon en sla hem eerst op als GeoPackage.");
  }
  const bounds = [...q(".bounds-fields").querySelectorAll("input")].map((input) => input.value);
  if (mode === "bounds" && boundsSignature !== JSON.stringify(bounds)) {
    throw new Error("Klik eerst op Gebied gebruiken om de rechthoek te controleren.");
  }
  if (mode === "file" && !fileFeature) {
    throw new Error("Kies een polygoonbestand en een laag.");
  }
  return {
    mode, authorities: [...selected], bounds, area_file: mode === "draw" ? drawingPath : filePath,
    area_layer: mode === "draw" ? "gebied" : fileLayer, drawing_saved: !!drawingIsSaved(),
  };
}

function collectValues() {
  const area = collectArea();
  const extra_options = [];
  for (const input of root.querySelectorAll("[data-flag]")) {
    if (input.dataset.flag === "ahn-version" && input.value === "vrt") continue;
    if (input.dataset.flag === "ahn-vrt" && q("#rm-ahn-source")?.value !== "vrt") continue;
    if (!input.disabled) {
      extra_options.push({
        layer: input.dataset.layer,
        flag: input.dataset.flag,
        value: input.type === "checkbox" ? input.checked : input.value,
      });
    }
  }
  return {
    ...area,
    layers: [...q("#rm-layers").querySelectorAll("input:checked")].map((input) => input.value),
    run_id: q("#rm-run-name").value,
    output_root: outputRoot,
    download_root: downloadRoot,
    workers: q("#rm-workers").value,
    run_mode: q("#rm-run-mode").value,
    refresh_sources: q("#rm-refresh").checked,
    offline: q("#rm-offline").checked,
    debug: q("#rm-debug").checked,
    extra_options,
  };
}

function renderForm() {
  chooseAuthorities.hidden = mode !== "authorities";
  const custom = mode !== "country" && mode !== "authorities";
  const editing = q("#rm-methods").hidden;
  q("#rm-file-panel").hidden = !editing || mode !== "file";
  q("#rm-bounds-panel").hidden = !editing || mode !== "bounds";
  q("#rm-change-method").hidden = !editing;
  q("#rm-method-title").textContent = editing && custom && mode !== "custom"
    ? q(`[data-method="${mode}"]`).textContent : "Eigen gebied";
  for (const radio of root.querySelectorAll('[name="area-kind"]')) {
    radio.checked = radio.value === (custom ? "custom" : mode);
  }
  for (const [code, element] of paths) {
    element.classList.toggle("selected", mode === "authorities" && selected.has(code));
  }
  country.classList.toggle("selected", mode === "country");
  for (const input of q("#rm-list").querySelectorAll("input")) {
    input.checked = selected.has(input.value);
  }
  drawing.replaceChildren();
  let title = "",
    detail = "";
  if (mode === "authorities") {
    title = selected.size + " waterschap" + (selected.size === 1 ? "" : "pen") + " geselecteerd";
    detail =
      features
        .filter((feature) => selected.has(feature.properties.code))
        .map((feature) => feature.properties.name)
        .join(" · ") || "Kies minstens één waterschap.";
  } else if (mode === "country") {
    title = "Heel Nederland geselecteerd";
    detail = "Eén landelijk productiegebied";
  } else if (mode === "draw") {
    title = finished ? "Getekend gebied" : "Gebied tekenen";
    detail = drawingIsSaved() ? drawingPath + " → gebied" : "Nog niet opgeslagen";
    if (points.length) {
      svgElement(
        finished ? "polygon" : "polyline",
        { points: points.map((point) => point.join(",")).join(" "), class: "overlay" },
        drawing,
      );
      for (const [cx, cy] of points) {
        svgElement("circle", { cx, cy, r: 3 / zoom, class: "point" }, drawing);
      }
    }
  } else if (mode === "file") {
    title = fileFeature ? "Polygoonbestand geselecteerd" : "Polygoonbestand kiezen";
    detail = fileFeature
      ? filePath +
        " → " +
        fileLayer +
        " · Alle polygonen samen vormen één gebied; alleen de buitenrand wordt getoond."
      : "Kies een bestand en de gewenste laag.";
  } else if (mode === "bounds") {
    title = "Eigen rechthoek";
    detail =
      [...q(".bounds-fields").querySelectorAll("input")].map((input) => input.value).join(", ") +
      " · " +
      data.crs;
  }
  q("#rm-selection-title").textContent = title;
  q("#rm-selection-detail").textContent = detail;
  q("#rm-draw-status").textContent =
    points.length + " punten" + (finished ? " · gesloten" : " · nog niet gesloten");
  q("#rm-finish").disabled = points.length < 3 || finished;
  q("#rm-undo").disabled = !points.length;
  q("#rm-file-prompt").hidden = !!filePath;
  q("#rm-file-location").hidden = !filePath;
  q("#rm-file-name").textContent = filePath.split(/[\\/]/).pop();
  q("#rm-file-name").title = filePath;
  q("#rm-file-path").textContent = filePath;
  const fileAction = "Polygoonbestand openen (.gpkg, .geojson, .json)";
  q("#rm-file-demo").setAttribute("aria-label", fileAction);
  q("#rm-file-demo").dataset.tooltip = fileAction;
  q("#rm-file-status").textContent = "";
  q("#rm-file-layer").closest("label").hidden = !filePath;
  q("#rm-file-layer").disabled = !filePath;
  for (const input of root.querySelectorAll("[data-flag]")) {
    // Opties mogen vooraf worden ingevuld, ook als de basislaag nog uit staat.
    input.disabled = input.dataset.authority === "true" && mode !== "authorities";
    for (const button of input.closest("label").querySelectorAll(".option-actions button")) {
      button.disabled = input.disabled;
    }
  }
}

if (q("#rm-open-points")) {
  initializePoints({root, geo, projection, api, fitProjectedBounds, mapPosition, svgElement,
    zoom: () => zoom, dragged: () => suppressMapClick, closeOptions, renderDrawingControls,
    scenarios: data.distribution_scenarios});
}

function fitFeature(feature) {
  fitProjectedBounds(path.bounds(feature));
}

function fitProjectedBounds([[left, top], [right, bottom]]) {
  const factor = Math.min(
    350 / Math.max(right - left, 0.0001),
    450 / Math.max(bottom - top, 0.0001),
  );
  setZoom(factor, [(left + right) / 2, (top + bottom) / 2]);
}

let fileRequestVersion = 0;

function showLayerChoices(names, selectedLayer = "") {
  const select = q("#rm-file-layer");
  select.replaceChildren();
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "Kies een laag…";
  placeholder.disabled = true;
  select.append(placeholder);
  for (const name of names) {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.append(option);
  }
  select.value = selectedLayer;
}

async function showFileLayer(layer) {
  const version = ++fileRequestVersion;
  const chosenPath = filePath;
  fileFeature = null;
  fileLoaded = false;
  fileLayer = layer;
  render();
  if (!layer) {
    return;
  }
  q("#rm-file-status").textContent = "Laag laden…";
  try {
    const result = await api("polygon_layer", { path: chosenPath, layer });
    // Een later gekozen bestand of laag heeft voorrang op dit resultaat.
    if (version !== fileRequestVersion) {
      return;
    }
    fileFeature = result.feature;
    fileLoaded = true;
    showLayerChoices(result.layers, layer);
    render();
    if (mode === "file") {
      fitFeature(fileFeature);
      closeAreaPopovers();
    }
  } catch (error) {
    if (version === fileRequestVersion) {
      render();
      if (mode === "file") {
        openAreaPopover("custom");
      }
      message(error.message);
    }
  }
}

async function choosePolygon() {
  q("#rm-message").hidden = true;
  const result = await api("polygon_file");
  if (result.cancelled) {
    return;
  }
  fileRequestVersion += 1;
  filePath = result.path;
  q("#rm-file-location").open = false;
  fileLayer = "";
  fileFeature = null;
  fileLoaded = false;
  // Eerst alleen de lagenlijst tonen; pas na een keuze de geometrie lezen.
  showLayerChoices(result.layers);
  render();
  if (mode === "file") {
    openAreaPopover("custom");
  }
}

async function readBounds() {
  await act(useBounds, async () => {
    const bounds = [...q(".bounds-fields").querySelectorAll("input")].map((input) => input.value);
    const result = await api("bounds", { bounds });
    boundsFeature = result.feature;
    boundsSignature = JSON.stringify(bounds);
    render();
    fitFeature(boundsFeature);
    closeAreaPopovers();
  });
}

async function saveDrawnArea() {
  await act(saveDrawing, async () => {
    if (!finished) {
      throw new Error("Sluit eerst de polygoon.");
    }
    const result = await api("draw_save", {
      coordinates: points.map((point) => projection.invert(point)),
    });
    if (result.cancelled) {
      return;
    }
    drawingPath = result.path;
    savedDrawing = JSON.stringify(points);
    closeAreaPopovers();
    render();
    q('[name="area-kind"][value="custom"]').focus();
  });
}

function addOptionActions(label, input, option, layer) {
  if (!["file", "directory", "toml"].includes(option.kind)) {
    return;
  }
  const actions = document.createElement("div");
  actions.className = "option-actions file-control";
  const choose = document.createElement("button");
  choose.type = "button";
  const actionName = option.kind === "directory" ? "Map openen" : option.kind === "toml" ? "TOML laden" : "Bestand openen";
  addFileIcon(choose, actionName + ": " + option.label);
  const feedback = document.createElement("div");
  feedback.className = "file-error";
  feedback.id = `rm-error-${layer}-${option.flag}`;
  feedback.setAttribute("aria-live", "polite");
  input.setAttribute("aria-describedby", feedback.id);
  const showError = (text = "") => {
    feedback.textContent = text;
    input.setAttribute("aria-invalid", String(Boolean(text)));
  };
  actions.append(input, choose);
  label.append(actions, feedback);
  input.addEventListener("input", () => showError());
  input.addEventListener("change", () => {
    const value = input.value;
    if (!value.trim()) {
      return;
    }
    act(null, async () => {
      const result = await api("validate_path", { layer, flag: option.flag, path: value.trim() });
      if (input.value === value) {
        showError(result.error);
      }
    });
  });
  choose.onclick = () =>
    act(choose, async () => {
      const result = await api("browse", { layer, flag: option.flag });
      if (!result.cancelled) {
        input.value = result.path;
        showError(result.error);
        scheduleLandusePreview();
      }
    });
  if (option.kind === "toml") {
    addBrandlagenControls(label, input, choose, actions);
  }
  if (layer === "dem" && option.flag === "landuse-run") {
    input.placeholder = "Automatisch";
    const status = document.createElement("div");
    status.id = "rm-dem-landuse-status";
    status.className = "dem-landuse-status";
    status.hidden = true;
    status.setAttribute("aria-live", "polite");
    label.after(status);
  }
}

function updateDtmField() {
  const select = q("#rm-ahn-source");
  const path = q('[data-flag="ahn-vrt"]');
  if (!select || !path) return;
  path.closest("label").hidden = select.value !== "vrt";
}

let coverageKey = null;
let coverageRevision = 0;
let coverageResult = "";
let coverageReport = "";

function shownCoverage(result) {
  const status = q(".ahn-status span");
  if (result.state === "unknown") {
    status.textContent = "Dekking onbekend. " + result.error;
    return;
  }
  const state = {
    complete: "volledig", partial: "gedeeltelijk", none: "geen gepubliceerde bladen",
  }[result.state];
  const when = new Date(result.checked * 1000).toLocaleString("nl-NL");
  const version = q("#rm-ahn-source").value;
  const area = result.complete_area ? " (incl. zoekruimte)" : "";
  const missing = result.missing.length ? " Ontbreekt: " + result.missing.join(", ") + "." : "";
  const error = result.error ? " Nieuwe controle mislukt. " + result.error : "";
  status.textContent = `AHN${version} ${state}${area}. ${result.available} van ${result.total} bladen. Gecontroleerd ${when}.${missing}${error}`;
}

function updateCoverage() {
  const select = q("#rm-ahn-source");
  if (!select) return;
  const status = q(".ahn-status");
  const fixed = ["4", "5", "6"].includes(select.value)
    && q('#rm-layers input[value="dem"]').checked;
  status.hidden = !fixed;
  let key = null;
  if (fixed) {
    try {
      const values = collectValues();
      const hasArea = values.mode !== "authorities" || values.authorities.length;
      if (hasArea) {
        key = JSON.stringify([
          collectArea(), values.run_id, values.output_root, values.offline,
          values.extra_options.filter(option => option.layer === "dem"),
        ]);
      }
    } catch {
      // Leave the check disabled until the area can be read.
    }
  }
  if (key !== coverageKey) {
    coverageKey = key;
    coverageRevision++;
    coverageResult = "";
    coverageReport = "";
    status.querySelector("span").textContent = "";
    status.classList.remove("checking");
  }
  status.querySelector("button").disabled = !key || status.classList.contains("checking");
}

async function checkCoverage() {
  updateCoverage();
  if (!coverageKey) return;
  const status = q(".ahn-status");
  const revision = ++coverageRevision;
  coverageResult = "";
  status.classList.add("checking");
  status.querySelector("button").disabled = true;
  status.querySelector("span").textContent = "Dekking controleren?";
  try {
    const result = await api("ahn_coverage", collectValues());
    updateCoverage();
    if (revision !== coverageRevision) return;
    shownCoverage(result);
    coverageResult = result.result_id || "";
  } catch (error) {
    if (revision === coverageRevision) shownCoverage({ state: "unknown", error: error.message });
  } finally {
    if (revision === coverageRevision) {
      status.classList.remove("checking");
      status.querySelector("button").disabled = false;
    }
  }
}

let landuseTimer;
let landuseRequest = 0;
let landuseSignature = "";
let landuseBusy = false;
let landusePending = null;

function scheduleLandusePreview(force = false) {
  const status = q("#rm-dem-landuse-status");
  if (!status) {
    return;
  }
  const enabled = q('#rm-layers input[value="dem"]').checked;
  if (!enabled) {
    status.hidden = true;
    landuseRequest += 1;
    landuseSignature = "";
    landusePending = null;
    clearTimeout(landuseTimer);
    return;
  }
  let values;
  try {
    values = collectValues();
  } catch (error) {
    landuseRequest += 1;
    landuseSignature = "";
    landusePending = null;
    clearTimeout(landuseTimer);
    status.hidden = true;
    status.textContent = "";
    status.removeAttribute("title");
    return;
  }
  const signature = JSON.stringify(values);
  if (!force && signature === landuseSignature) {
    return;
  }
  landuseSignature = signature;
  landusePending = { values, version: ++landuseRequest };
  status.hidden = true;
  status.replaceChildren();
  status.removeAttribute("title");
  clearTimeout(landuseTimer);
  landuseTimer = setTimeout(updateLandusePreview, 350);
}

async function updateLandusePreview() {
  if (landuseBusy || !landusePending) {
    return;
  }
  landuseBusy = true;
  const { values, version } = landusePending;
  landusePending = null;
  const status = q("#rm-dem-landuse-status");
  try {
    const result = await api("dem_landuse", values);
    if (version === landuseRequest) {
      if (!["recorded", "chosen", "reuse"].includes(result.state)) {
        return;
      }
      status.hidden = false;
      if (result.state === "recorded") {
        const location = document.createElement("details");
        const label = document.createElement("summary");
        label.textContent = "Gekoppelde landgebruikrun";
        label.title = "Voor dit hoogtemodel worden de gebouwen en de tegelindeling uit deze landgebruikrun gebruikt.";
        const name = document.createElement("div");
        name.textContent = result.message;
        name.title = result.path;
        location.append(label, name);
        status.replaceChildren(location);
        return;
      }
      status.textContent = result.message;
      status.title = [result.path, "Bij uitvoering wordt de keuze opnieuw gecontroleerd."].filter(Boolean).join("\n");
    }
  } catch {
    // Een mislukte voorvertoning zegt niets over de uitvoerbaarheid van de run.
    if (version === landuseRequest) {
      status.hidden = true;
    }
  } finally {
    landuseBusy = false;
    if (landusePending) {
      updateLandusePreview();
    }
  }
}

function addBrandlagenControls(label, input, choose, actions) {
  const group = document.createElement("div");
  group.className = "brandlagen-group option-wide";
  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "brandlagen-toggle";
  toggle.textContent = "Brandlagen instellen";
  toggle.setAttribute("aria-expanded", "false");
  const content = document.createElement("div");
  content.id = `rm-brandlagen-${input.dataset.layer}`;
  content.className = "brandlagen-content";
  content.hidden = true;
  toggle.setAttribute("aria-controls", content.id);
  toggle.onclick = () => {
    content.hidden = !content.hidden;
    toggle.setAttribute("aria-expanded", String(!content.hidden));
  };
  label.replaceWith(group);
  const create = document.createElement("button");
  create.type = "button";
  create.textContent = "Nieuw maken";
  const createActions = document.createElement("div");
  createActions.className = "brandlagen-choices";
  createActions.append(create, choose);
  label.querySelector("span").remove();
  input.setAttribute("aria-label", "Brandlagenbestand (.toml)");
  actions.classList.remove("file-control");
  actions.classList.add("brandlagen-file");
  choose.className = "";
  choose.removeAttribute("aria-label");
  choose.textContent = "TOML kiezen";
  input.placeholder = "Geen extra brandlagen gekozen";
  const edit = document.createElement("button");
  edit.type = "button";
  edit.textContent = "Bewerken";
  edit.setAttribute("aria-label", "Gekozen brandlagen bewerken");
  const selectedFile = document.createElement("div");
  selectedFile.className = "brandlagen-selected";
  const update = () => {
    const selected = Boolean(input.value.trim());
    selectedFile.hidden = !selected;
    edit.hidden = !selected;
  };
  input.addEventListener("input", update);
  input.addEventListener("change", update);
  const openEditor = (button, path) => act(button, async () => {
    const result = await api("brand_edit", { path });
    if (result.path) {
      input.value = result.path;
      input.dispatchEvent(new Event("input"));
      input.dispatchEvent(new Event("change"));
    }
  });
  create.onclick = () => openEditor(create, "");
  edit.onclick = () => openEditor(edit, input.value);
  const browse = choose.onclick;
  choose.onclick = async () => {
    await browse();
    update();
  };
  const editorActions = document.createElement("div");
  editorActions.className = "option-actions";
  editorActions.append(edit);
  selectedFile.append(label, editorActions);
  content.append(createActions, selectedFile);
  group.append(toggle, content);
  update();
}

async function loadRun() {
  const run = await api("run_load");
  if (run.cancelled) {
    return;
  }
  if (run.upstream) {
    productionPanel.dispatchEvent(new CustomEvent("runmaker:load-upstream", {detail: run.upstream}));
    return;
  }
  mode = run.mode;
  q("#rm-methods").hidden = true;
  selected = new Set(run.authorities);
  q("#rm-run-name").value = run.run_id;
  setOutputRoot(run.output_root || "");
  downloadRoot = run.download_root || "";
  q("#rm-workers").value = run.workers;
  q("#rm-run-mode").value = run.run_mode;
  q("#rm-refresh").checked = run.refresh_sources;
  q("#rm-offline").checked = Boolean(run.offline);
  q("#rm-debug").checked = run.debug;
  for (const input of q("#rm-layers").querySelectorAll("input")) {
    input.checked = run.layers.includes(input.value);
  }
  for (const input of root.querySelectorAll("[data-flag]")) {
    const saved = run.extra_options.find(
      (option) => option.layer === input.dataset.layer && option.flag === input.dataset.flag,
    );
    if (input.type === "checkbox") {
      input.checked = saved ? saved.value : input.dataset.default === "true";
    } else {
      input.value = saved ? saved.value : input.dataset.default;
      input.dispatchEvent(new Event("input"));
    }
  }
  if (run.extra_options.some((field) => field.flag === "ahn-vrt" && field.value)) {
    q("#rm-ahn-source").value = "vrt";
  }
  updateDtmField();
  for (const group of root.querySelectorAll("details.option-group")) {
    group.open = [...group.querySelectorAll("[data-flag]")].some((input) => {
      const value = input.type === "checkbox" ? String(input.checked) : input.value;
      return value !== input.dataset.default;
    });
  }
  if (mode === "file") {
    filePath = run.area_file;
    await showFileLayer(run.area_layer);
  } else if (mode === "bounds") {
    [...q(".bounds-fields").querySelectorAll("input")].forEach(
      (input, index) => (input.value = run.bounds[index]),
    );
    const result = await api("bounds", { bounds: run.bounds });
    boundsFeature = result.feature;
    boundsSignature = JSON.stringify(run.bounds);
    fitFeature(boundsFeature);
  } else {
    fitCountry();
  }
  closeAreaPopovers();
  closeOptions();
  render();
  updateCoverage();
  coverageReport = run.ahn_coverage_report || "";
  if (run.ahn_coverage) shownCoverage(run.ahn_coverage);
  if (run.output_root || run.offline || run.refresh_sources || run.debug) {
    toggleOptions("run");
  }
}

function runValues() {
  updateCoverage();
  const values = collectValues();
  if (values.layers.includes("afwateringseenheden")) {
  }
  if (values.layers.includes("dem") && q("#rm-ahn-source").value === "vrt" && !q('[data-flag="ahn-vrt"]').value.trim()) {
    throw new Error("Kies een VRT-bestand voor de eigen DTM.");
  }
  return { ...values, ahn_coverage_result: coverageResult, ahn_coverage_report: coverageReport };
}

async function saveRun(start) {
  const result = await api("save", { ...runValues(), start });
  if (!result.cancelled) {
    if (result.ahn_coverage_report) {
      coverageReport = result.ahn_coverage_report;
      coverageResult = "";
    }
    showRunNotice(
      result.started ? "Opgeslagen en gestart" : "Opgeslagen",
      [result.path, ...(result.logs || []).map(path => "Log: " + path)].join("\n"),
      q(start ? "#rm-start" : "#rm-save"),
    );
  }
}

function setOutputRoot(path) {
  outputRoot = path;
  q("#rm-output-path").textContent = path || data.default_output_root || "";
  q("#rm-output-reset").hidden = !path;
  updateCoverage();
}

function initializeForm() {
  const offline = q("#rm-offline");
  const refresh = q("#rm-refresh");
  for (const [choice, other] of [[offline, refresh], [refresh, offline]]) {
    choice.addEventListener("input", () => {
      if (choice.checked) other.checked = false;
    });
  }
  root.addEventListener("input", () => { scheduleLandusePreview(); updateCoverage(); });
  root.addEventListener("change", () => scheduleLandusePreview());
  root.addEventListener("change", () => updateCoverage());
  window.addEventListener("focus", () => { scheduleLandusePreview(true); updateCoverage(); });
  q("#rm-run-name").value = data.run_id;
  setOutputRoot("");
  const browseOutput = q("#rm-output-browse");
  const browseLabel = browseOutput.textContent;
  addFileIcon(browseOutput, browseLabel);
  browseOutput.append(browseLabel);
  browseOutput.onclick = () => act(browseOutput, async () => {
    const result = await api("choose_output_root", { current: outputRoot });
    if (!result.cancelled) {
      setOutputRoot(result.path);
      scheduleLandusePreview();
    }
  });
  const ahnNotice = q("#rm-ahn-result-notice");
  const ahnResultButton = q("#rm-ahn-result");
  if (ahnResultButton) {
    q("#rm-ahn-result-dismiss").onclick = () => {
      ahnNotice.hidden = true;
      ahnResultButton.focus();
    };
    ahnResultButton.onclick = () => {
      ahnNotice.hidden = true;
      act(ahnResultButton, () => api("ahn_result", runValues()), error => {
        ahnNotice.hidden = false;
        q("#rm-ahn-result-error").textContent = error.message;
      });
    };
  }
  q("#rm-output-reset").onclick = () => {
    setOutputRoot("");
    scheduleLandusePreview();
  };
  q("#rm-file-demo").onclick = () => act(q("#rm-file-demo"), choosePolygon);
  q("#rm-file-layer").onchange = () => act(null, () => showFileLayer(q("#rm-file-layer").value));
  q("#rm-load").onclick = () => act(q("#rm-load"), loadRun);
  q("#rm-save").onclick = () => act(q("#rm-save"), () => saveRun(false));
  q("#rm-start").onclick = () => act(q("#rm-start"), () => saveRun(true));
  const preview = q("#rm-script-preview");
  const previewButton = q("#rm-preview");
  q("#rm-script-close").onclick = () => preview.close();
  preview.addEventListener("close", () => previewButton.focus());
  preview.addEventListener("click", (event) => {
    if (event.target === preview) {
      preview.close();
    }
  });
  previewButton.onclick = () =>
    act(previewButton, async () => {
      const result = await api("preview", runValues());
      q("#rm-message").hidden = true;
      preview.querySelector("pre").textContent = result.commands.join("\n\n");
      preview.showModal();
    });
  q("#rm-update").onclick = () =>
    act(q("#rm-update"), async () => {
      const result = await api("update", { output_root: outputRoot });
      message(result.message || "Code bijwerken is gestart", {
        anchor: q("#rm-update"),
        detail: result.detail || (result.closing ? "Open de Runmaker opnieuw na het bijwerken." : ""),
      });
      if (result.closing) {
        q("#rm-load").disabled = true;
        for (const button of productionPanel.querySelectorAll("button:not(.toast-close)")) {
          button.disabled = true;
        }
      }
    });

  for (const input of q(".bounds-fields").querySelectorAll("input")) {
    input.addEventListener("input", () => {
      boundsFeature = null;
      render();
    });
  }
  document.getElementById("loading").remove();
  root.hidden = false;
  render();
  fitCountry();
  scheduleTiles();
}

initializeForm();
