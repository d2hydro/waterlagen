import { addFileIcon } from "./file_icon.js";

const get = id => document.getElementById(id);
const analysisApp = get("upstream-app");
addFileIcon(get("open-goals"), "Bestand openen voor afwateringsdoelen", "open", { keepLabel: true });
addFileIcon(get("open-classes"), "Bestand openen voor inlaten, doorlaten en uitlaten", "open", { keepLabel: true });
addFileIcon(get("choose-goals-on-map"), "Kiezen op kaart voor afwateringsdoelen", "add", { keepLabel: true });
addFileIcon(get("choose-classes-on-map"), "Kiezen op kaart voor inlaten, doorlaten en uitlaten", "add", { keepLabel: true });
addFileIcon(get("scenario-folder"), "Andere scenariomap kiezen");
const canvas = get("map");
const ctx = canvas.getContext("2d");
const editor = get("editor");
let map, active, task, proposal, classDraft, editorLocation, highlight = [], drag;
let analysisArea, runningAnalysis, resultGoal;
let scenario, scenarioDialogState, scenarioPreviewRequest = 0;
const resultColors = ["#005ba9", "#a95c00", "#6e2bb8", "#00724e", "#b21874", "#4b5c00"];
const taskControls = analysisApp.querySelectorAll(".task-toggle");
const classOptions = get("class-options");
let scene = { goals: [], classes: [], lines: [], route: [] };
const maxMapScale = 100; // CSS pixels per metre
let view = { x: 0, y: 0, scale: 1 };
let editorPosition;
let width = 0, height = 0, pending = false, drawQueued = false;
let recentRunPath;
const pendingGoalNames = new Map();
let visibleStructures = [];
const backgroundToggle = get("map-background-toggle");
const showBackground = get("show-map-background");
const showUnits = get("show-units");
let unitOverlay, unitRequest, unitTimer;
let unitLoading = Promise.resolve();
let waterOverlay, waterRequest, waterTimer;
const mapImagePadding = 80;
const mapImageDelay = 240;
let backgroundProvider = "streets";
let backgroundTiles = [], backgroundSignature = "", backgroundTimer;
const backgroundImages = new Map();
const backgroundCredits = {
  streets: ["© OpenStreetMap contributors", "https://www.openstreetmap.org/copyright"],
  aerial: ["PDOK · Beeldmateriaal Nederland", "https://www.pdok.nl/introductie/-/article/pdok-luchtfoto-rgb-open-"],
};

fetch("appearance.json").then(response => response.json()).then(({ logo, icons }) => {
  const logoImage = get("analysis-logo");
  if (logoImage) logoImage.src = "data:image/png;base64," + logo;
  for (const icon of analysisApp.querySelectorAll(".analysis-map-controls [data-icon], #map-background-toggle [data-icon]")) {
    icon.src = icons[icon.dataset.icon];
  }
}).catch(() => {});

const mapStyle = getComputedStyle(analysisApp);
const inletColor = mapStyle.getPropertyValue("--inlaat-kleur").trim();
const structureSymbols = {
  stuw: { shape: "weir", color: mapStyle.getPropertyValue("--stuw-kleur").trim(), label: "Stuw" },
  gemaal: { shape: "pump", color: mapStyle.getPropertyValue("--gemaal-kleur").trim(), label: "Gemaal" },
};

async function api(action, values = {}, prefix = "upstream-") {
  const response = await fetch("api/" + prefix + action, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(values),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

setInterval(() => api("heartbeat", {}, "").catch(() => {}), 25000);

function mapInstruction(message = "") {
  const notice = get("map-instruction");
  notice.textContent = message;
  notice.hidden = !message;
}

function status(message, error = false) {
  get("status").textContent = message;
  get("status").toggleAttribute("data-error", error);
}

function classOpenStatus(message = "", error = false) {
  const notice = get("class-open-status");
  notice.textContent = message;
  notice.hidden = !message;
  notice.toggleAttribute("data-error", error);
}

function showClassFile(result) {
  const file = get("class-file");
  file.hidden = !result;
  file.textContent = result?.name
    ? [result.name, result.field].filter(Boolean).join(" · ")
    : "Bestand geopend";
  file.title = result?.path || "";
}

function describeAnalysisInputs() {
  const count = (value, singular, plural) => value + " " + (value === 1 ? singular : plural);
  const linked = scene.classes.filter(({ properties }) => properties.koppelstatus === "gekoppeld");
  const inlets = linked.filter(({ properties }) => properties.classificatie === "Inlaat").length;
  const through = linked.filter(({ properties }) => properties.classificatie === "Doorlaat").length;
  const outlets = linked.filter(({ properties }) => properties.classificatie === "Uitlaat").length;
  const unresolved = scene.classes.filter(({ properties }) => needsReview(properties)).length;
  const summary = [
    count(scene.goals.length, "afwateringsdoel", "afwateringsdoelen"),
    count(inlets, "inlaat", "inlaten"),
    count(through, "doorlaat", "doorlaten"),
  ];
  if (outlets) summary.push(count(outlets, "uitlaat", "uitlaten"));
  if (unresolved) summary.push(count(unresolved, "punt nog niet toegepast", "punten nog niet toegepast"));
  return "Mee in de analyse · " + summary.join(" · ");
}

function updateMainAction() {
  const hasGoals = scene.goals.length > 0;
  const hasClasses = scene.classes.length > 0;
  const editing = !editor.hidden || !get("class-import").hidden;
  get("analysis-actions").hidden = !hasGoals && !hasClasses && !runningAnalysis;
  get("analysis-run-actions").hidden = !hasGoals || Boolean(runningAnalysis);
  if (hasGoals) get("analysis-inputs").textContent = describeAnalysisInputs();
  get("export-goals").hidden = !hasGoals;
  get("export-classes").hidden = !hasClasses;
  get("open-run").classList.toggle("primary", !map);
  get("export-classes").classList.toggle("primary", hasClasses && !hasGoals && !editing);
  const start = get("start-script");
  start.classList.toggle("primary", hasGoals && !editing);
  start.disabled = Boolean(runningAnalysis);
  get("calculate-weirs").disabled = Boolean(runningAnalysis || map?.source_warning);
  start.textContent = runningAnalysis ? "Analyse loopt…" : "Analyse starten…";
}

function showRunPath(path) {
  const label = get("run-path");
  label.hidden = !path;
  label.textContent = path ? path.split(/[\\/]/).filter(Boolean).at(-1) : "";
  label.title = path || "";
}

function execute(action) {
  if (pending) return;
  pending = true;
  get("controls").inert = true;
  editor.inert = true;
  get("open-run").disabled = true;
  get("choose-run").disabled = true;
  get("open-scenario").disabled = true;
  status("Bezig…");
  Promise.all(pendingGoalNames.values()).then(action).then(message => status(message || "")).catch(error => {
    status(error.message, true);
  }).finally(() => {
    pending = false;
    get("controls").inert = false;
    editor.inert = false;
    get("open-run").disabled = false;
    get("choose-run").disabled = false;
    get("open-scenario").disabled = false;
  });
}

function create(tag, text, parent) {
  const el = document.createElement(tag);
  if (text) el.textContent = text;
  parent.append(el);
  return el;
}

function button(text, parent, click) {
  const el = create("button", text, parent);
  el.onclick = click;
  return el;
}

function editHeading(title, location, fromList = false) {
  editorLocation = location;
  editorPosition = undefined;
  const parent = get(location ? "map-panel" : "editor-home");
  if (editor.parentElement !== parent) parent.append(editor);
  editor.classList.toggle("map-editor", Boolean(location));
  editor.classList.remove("map-action-card");
  editor.classList.toggle("from-list", fromList);
  editor.replaceChildren();
  editor.hidden = false;
  const heading = create("h2", title, editor);
  heading.id = "editor-heading";
  updateMainAction();
  if (location) {
    const close = button("×", editor, closeEditor);
    close.className = "close-map-card quiet-action";
    close.setAttribute("aria-label", "Kaartje sluiten");
    enableEditorDrag(heading);
    requestAnimationFrame(() => { if (!editor.hidden) heading.focus({ preventScroll: true }); });
  }
}

function enableEditorDrag(heading) {
  heading.tabIndex = 0;
  heading.title = "Versleep dit venster of gebruik de pijltjestoetsen";
  let start;
  heading.onpointerdown = event => {
    if (event.button !== 0 || !event.isPrimary) return;
    heading.setPointerCapture(event.pointerId);
    start = { x: event.clientX, y: event.clientY, left: editor.offsetLeft, top: editor.offsetTop };
  };
  heading.onpointermove = event => {
    if (!start || !heading.hasPointerCapture(event.pointerId)) return;
    editorPosition = {
      left: start.left + event.clientX - start.x,
      top: start.top + event.clientY - start.y,
    };
    scheduleDraw();
  };
  heading.onlostpointercapture = () => { start = undefined; };
  heading.onkeydown = event => {
    const steps = { ArrowLeft: [-20, 0], ArrowRight: [20, 0], ArrowUp: [0, -20], ArrowDown: [0, 20] };
    const step = steps[event.key];
    if (!step) return;
    event.preventDefault();
    editorPosition = { left: editor.offsetLeft + step[0], top: editor.offsetTop + step[1] };
    scheduleDraw();
  };
}

function closeEditor() {
  if (!editor.hidden && editorLocation && editor.contains(document.activeElement)) {
    canvas.focus({ preventScroll: true });
  }
  editor.hidden = true;
  editorLocation = undefined;
  proposal = classDraft = undefined;
  highlight = [];
  updateMainAction();
  scheduleDraw();
}

function setTask(value) {
  task = value;
  classOptions.open = false;
  for (const control of taskControls) {
    const expanded = control.dataset.task === task;
    control.setAttribute("aria-expanded", String(expanded));
    get(control.getAttribute("aria-controls")).hidden = !expanded;
  }
  canvas.toggleAttribute("data-adding", Boolean(task));
  mapInstruction();
  closeEditor();
}

for (const control of taskControls) {
  control.onclick = () => setTask(task === control.dataset.task ? undefined : control.dataset.task);
}

function mapPosition([x, y]) {
  return [width / 2 + (x - view.x) * view.scale, height / 2 - (y - view.y) * view.scale];
}

function realPosition(x, y) {
  return [view.x + (x - width / 2) / view.scale, view.y - (y - height / 2) / view.scale];
}

function fitMap() {
  if (map) fitBounds(map.bounds);
}

function fitBounds(bounds) {
  if (!bounds || !width || !height) return;
  const [west, south, east, north] = bounds;
  view = {
    x: (west + east) / 2, y: (south + north) / 2,
    scale: .88 * Math.min(width / Math.max(50, east - west), height / Math.max(50, north - south)),
  };
  scheduleDraw();
}

function focusPoint([x, y]) {
  const [west, south, east, north] = map.bounds;
  const span = Math.min(280, Math.max(12, east - west, north - south));
  view = { x, y, scale: Math.min(maxMapScale, Math.max(view.scale, Math.min(width, height) / span)) };
  scheduleDraw();
}

function positionMapEditor() {
  if (!editorLocation || editor.hidden) return;
  const [x, y] = mapPosition(editorLocation);
  const fromList = editor.classList.contains("from-list");
  const margin = 12;
  const popupWidth = editor.offsetWidth;
  const sideRoom = Math.max(x, width - x) - popupWidth - margin;
  const gap = fromList ? Math.min(40, Math.max(24, sideRoom)) : 24;
  const clamp = (value, limit) => Math.max(margin, Math.min(value, limit - margin));
  const fitsRight = x + gap + popupWidth + margin <= width;
  const fitsLeft = x - gap - popupWidth >= margin;
  let left, top;
  if (editorPosition || fitsRight || fitsLeft) {
    editor.style.maxHeight = Math.min(440, height - 2 * margin) + "px";
    left = fitsRight ? x + gap : x - gap - popupWidth;
    top = y - Math.min(52, editor.offsetHeight / 2) - (fromList ? 20 : 0);
  } else {
    const below = fromList ? height - y > y : height - y >= y;
    const verticalGap = fromList ? 36 : gap;
    const space = (below ? height - y : y) - verticalGap - margin;
    editor.style.maxHeight = Math.max(100, Math.min(440, space)) + "px";
    left = x - popupWidth / 2;
    top = below ? y + verticalGap : y - verticalGap - editor.offsetHeight;
  }
  const popupHeight = editor.offsetHeight;
  left = clamp(editorPosition?.left ?? left, width - popupWidth);
  top = clamp(editorPosition?.top ?? top, height - popupHeight);
  editor.style.left = left + "px";
  editor.style.top = top + "px";

  if (!editor.classList.contains("map-action-card")) return;
  if (x < 0 || x > width || y < 0 || y > height) return;
  if (editorPosition) {
    marker(editorLocation, "#fff", "circle", 4, "#315d75", 1.5);
    return;
  }
  const corner = 12;
  const beside = fitsRight || fitsLeft;
  const edgeX = beside
    ? (fitsRight ? left : left + popupWidth)
    : Math.max(left + corner, Math.min(x, left + popupWidth - corner));
  const edgeY = beside
    ? Math.max(top + corner, Math.min(y, top + popupHeight - corner))
    : (y < top ? top : top + popupHeight);
  const dx = edgeX - x, dy = edgeY - y;
  const distance = Math.hypot(dx, dy);
  if (distance < 10) return;

  const halfWidthX = beside ? 0 : 6, halfWidthY = beside ? 6 : 0;
  ctx.save();
  ctx.fillStyle = "#fff";
  ctx.strokeStyle = "#9bb6c5";
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(edgeX - halfWidthX, edgeY - halfWidthY);
  ctx.lineTo(x + 6 * dx / distance, y + 6 * dy / distance);
  ctx.lineTo(edgeX + halfWidthX, edgeY + halfWidthY);
  ctx.fill();
  ctx.stroke();
  ctx.restore();
  marker(editorLocation, "#fff", "circle", 4, "#315d75", 1.5);
}

function zoom(multiplier, x = width / 2, y = height / 2) {
  if (!map) return;
  const [cx, cy] = realPosition(x, y);
  view.scale = Math.min(maxMapScale, Math.max(.00005, view.scale * multiplier));
  const [nx, ny] = realPosition(x, y);
  view.x += cx - nx;
  view.y += cy - ny;
  scheduleDraw();
}

function scheduleDraw() {
  if (drawQueued) return;
  drawQueued = true;
  requestAnimationFrame(() => { drawQueued = false; draw(); });
}

function withBounds(feature) {
  const coordinates = feature.geometry.coordinates;
  const bounds = [Infinity, Infinity, -Infinity, -Infinity];
  for (const [x, y] of coordinates) {
    bounds[0] = Math.min(bounds[0], x);
    bounds[1] = Math.min(bounds[1], y);
    bounds[2] = Math.max(bounds[2], x);
    bounds[3] = Math.max(bounds[3], y);
  }
  feature.bounds = bounds;
  return feature;
}

function intersects([west, south, east, north], [left, bottom, right, top]) {
  return west <= right && east >= left && south <= top && north >= bottom;
}

function aerialBackgroundVisible() {
  return showBackground.checked && backgroundProvider === "aerial";
}

function lines(features, color, size, bounds, casing, target = ctx, position = mapPosition) {
  target.beginPath();
  for (const feature of features) {
    if (!intersects(feature.bounds, bounds)) continue;
    const coordinates = feature.geometry.coordinates;
    target.moveTo(...position(coordinates[0]));
    for (let i = 1; i < coordinates.length; i++) target.lineTo(...position(coordinates[i]));
  }
  if (casing) {
    target.strokeStyle = casing;
    target.lineWidth = size + 1.5;
    target.stroke();
  }
  target.strokeStyle = color;
  target.lineWidth = size;
  target.stroke();
}

function marker(point, color, shape, size, outline = "#fff", strokeWidth = 1.2, halo) {
  const [x, y] = mapPosition(point);
  if (x < -size || x > width + size || y < -size || y > height + size) return;
  if (shape === "weir") {
    const halfWidth = size * .63;
    const halfHeight = size * .68;
    ctx.save();
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.roundRect(x - size, y - size, 2 * size, 2 * size, 2);
    ctx.fill();
    ctx.strokeStyle = outline;
    ctx.lineWidth = strokeWidth;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.moveTo(x - halfWidth, y - halfHeight);
    ctx.lineTo(x - halfWidth, y + halfHeight);
    ctx.moveTo(x + halfWidth, y - halfHeight);
    ctx.lineTo(x + halfWidth, y + halfHeight);
    ctx.moveTo(x - halfWidth, y);
    ctx.lineTo(x + halfWidth, y);
    ctx.stroke();
    ctx.restore();
    return;
  }
  ctx.fillStyle = color;
  ctx.strokeStyle = outline;
  ctx.lineWidth = strokeWidth;
  ctx.beginPath();
  if (shape === "square") {
    ctx.rect(x - size, y - size, 2 * size, 2 * size);
  } else if (shape === "diamond") {
    ctx.moveTo(x, y - size);
    ctx.lineTo(x + size, y);
    ctx.lineTo(x, y + size);
    ctx.lineTo(x - size, y);
    ctx.closePath();
  } else {
    ctx.arc(x, y, size, 0, 2 * Math.PI);
  }
  if (halo) {
    ctx.strokeStyle = halo;
    ctx.lineWidth = strokeWidth + 2;
    ctx.stroke();
    ctx.strokeStyle = outline;
    ctx.lineWidth = strokeWidth;
  }
  ctx.fill();
  ctx.stroke();

  if (shape === "pump" && size >= 5) {
    ctx.beginPath();
    for (let vane = 0; vane < 3; vane++) {
      const angle = vane * 2 * Math.PI / 3 - Math.PI / 2;
      ctx.moveTo(x, y);
      ctx.quadraticCurveTo(
        x + size * .29 * Math.cos(angle - .7), y + size * .29 * Math.sin(angle - .7),
        x + size * .58 * Math.cos(angle), y + size * .58 * Math.sin(angle),
      );
    }
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }
}

function ring(point, color, radius, lineWidth = 2) {
  const [x, y] = mapPosition(point);
  if (x < -radius || x > width + radius || y < -radius || y > height + radius) return;
  ctx.beginPath();
  ctx.strokeStyle = color;
  ctx.lineWidth = lineWidth;
  ctx.arc(x, y, radius, 0, 2 * Math.PI);
  ctx.stroke();
}

function structureSymbol(point) {
  const kind = point.kunstwerktype?.toLowerCase();
  if (kind === "stuw") return structureSymbols.stuw;
  if (kind === "gemaal" || kind === "gemaal beheerregister") return structureSymbols.gemaal;
  return { shape: "circle", color: "#4b5a65", label: kind ? kind[0].toUpperCase() + kind.slice(1) : "Punt" };
}

function structureMarker(location, properties, size) {
  const { shape, color } = structureSymbol(properties);
  const aerial = aerialBackgroundVisible();
  if (shape === "weir") {
    const fill = aerial ? "rgba(246,247,240,.79)" : "#f6f7f0";
    marker(location, fill, shape, size + 1, color, 1.65);
    return;
  }
  marker(location, "#fff", shape, shape === "pump" ? size + 1 : size, color, aerial ? 2.2 : 1.8, aerial ? "#fff" : undefined);
}

function drawStructures() {
  visibleStructures = [];
  if (!get("show-objects").checked) return;
  const overview = Math.max(width, height) / view.scale > 18000;
  const occupied = new Set();
  for (const feature of map.objects) {
    const location = feature.geometry.coordinates;
    const [x, y] = mapPosition(location);
    if (x < -6 || x > width + 6 || y < -6 || y > height + 6) continue;
    if (overview) {
      // Preserve the more unusual pumps when the map cannot show every object legibly.
      const key = Math.floor(x / 20) + "," + Math.floor(y / 20);
      if (occupied.has(key)) continue;
      occupied.add(key);
    }
    structureMarker(location, feature.properties, overview ? 3 : 5);
    visibleStructures.push(feature);
  }
}

function goalLocation(item) {
  const { cel_x, cel_y } = item.properties;
  return cel_x != null && cel_y != null ? [cel_x, cel_y] : item.geometry.coordinates;
}

function drawFlowDirections(bounds, color, casing) {
  const occupied = new Set();
  ctx.beginPath();
  for (const line of map.lines) {
    if (!intersects(line.bounds, bounds)) continue;
    const [west, south, east, north] = line.bounds;
    if (view.scale * Math.hypot(east - west, north - south) < 34) continue;

    const coordinates = line.geometry.coordinates;
    let [ax, ay] = mapPosition(coordinates[0]);
    let anchor;
    let longest = 8;
    for (const point of coordinates.slice(1)) {
      const [bx, by] = mapPosition(point);
      const dx = bx - ax, dy = by - ay;
      const length = Math.hypot(dx, dy);
      const x = (ax + bx) / 2, y = (ay + by) / 2;
      if (length > longest && x > 10 && x < width - 10 && y > 10 && y < height - 10) {
        anchor = { x, y, ux: dx / length, uy: dy / length };
        longest = length;
      }
      ax = bx;
      ay = by;
    }
    if (!anchor) continue;
    const { x, y, ux, uy } = anchor;
    const key = Math.floor(x / 86) + "," + Math.floor(y / 86);
    if (occupied.has(key)) continue;
    occupied.add(key);
    ctx.moveTo(x - 4 * ux + 4 * uy, y - 4 * uy - 4 * ux);
    ctx.lineTo(x + 5 * ux, y + 5 * uy);
    ctx.lineTo(x - 4 * ux - 4 * uy, y - 4 * uy + 4 * ux);
  }
  ctx.save();
  ctx.lineJoin = "round";
  ctx.strokeStyle = casing;
  ctx.lineWidth = 4;
  ctx.stroke();
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.restore();
}

function backgroundTile(provider, tile) {
  const url = `tiles/${provider}/${tile.z}/${tile.x}/${tile.y}`;
  if (!backgroundImages.has(url)) {
    const image = new Image();
    image.onload = scheduleDraw;
    image.onerror = () => {
      backgroundImages.delete(url);
      if (backgroundTiles.some(item => item.image === image)) get("background-error").hidden = false;
    };
    image.src = url;
    backgroundImages.set(url, image);
    if (backgroundImages.size > 128) backgroundImages.delete(backgroundImages.keys().next().value);
  }
  return { ...tile, image: backgroundImages.get(url) };
}

function drawBackground() {
  if (!showBackground.checked || !width || !height) return;
  const provider = backgroundProvider;
  const [left, top] = realPosition(0, 0);
  const [right, bottom] = realPosition(width, height);
  const bounds = [left, bottom, right, top];
  // Use device pixels for tile detail and CSS pixels for background opacity.
  const scale = Math.min(1, 8192 / Math.max(canvas.width, canvas.height));
  const size = [canvas.width, canvas.height].map(length => Math.max(1, Math.round(length * scale)));
  const signature = [provider, ...bounds, ...size].join("/");
  if (signature !== backgroundSignature) {
    backgroundSignature = signature;
    clearTimeout(backgroundTimer);
    backgroundTimer = setTimeout(async () => {
      try {
        const { tiles } = await api("tiles", {
          provider, bounds, size,
        });
        if (signature !== backgroundSignature) return;
        get("background-error").hidden = true;
        const nextTiles = tiles.map(tile => backgroundTile(provider, tile));
        if (backgroundTiles.length) {
          await Promise.allSettled(nextTiles.map(tile => tile.image.decode()));
          if (signature !== backgroundSignature) return;
        }
        backgroundTiles = nextTiles;
        get("background-error").hidden = !nextTiles.some(tile => tile.image.complete && !tile.image.naturalWidth);
        scheduleDraw();
      } catch {
        if (signature === backgroundSignature) get("background-error").hidden = false;
      }
    }, 140);
  }

  for (const { z, corners, image } of backgroundTiles) {
    if (!image.complete || !image.naturalWidth) continue;
    const [[x, y], [rightX, rightY], [downX, downY]] = corners.map(mapPosition);
    ctx.save();
    const displayLevel = z + Math.log2(Math.hypot(rightX - x, rightY - y) / 256);
    const detail = Math.max(0, Math.min(1, (displayLevel - 8) / 6));
    ctx.globalAlpha = .30 + .70 * detail;
    ctx.transform(
      (rightX - x) / image.naturalWidth, (rightY - y) / image.naturalWidth,
      (downX - x) / image.naturalHeight, (downY - y) / image.naturalHeight, x, y,
    );
    ctx.drawImage(image, 0, 0);
    ctx.restore();
  }
}

function resetUnitOverlay() {
  clearTimeout(unitTimer);
  unitRequest = undefined;
  unitOverlay = undefined;
  get("units-error").hidden = true;
}

function mapImageRequest(bounds, aerial) {
  const scale = view.scale;
  const dpr = devicePixelRatio || 1;
  const padding = mapImagePadding / scale;
  const [west, south, east, north] = bounds;
  return {
    signature: [...bounds, scale, dpr, aerial].join("/"), scale, dpr, aerial,
    bounds: [west - padding, south - padding, east + padding, north + padding],
  };
}

function coversMapView(overlay, [west, south, east, north], aerial) {
  return overlay?.scale === view.scale && overlay.dpr === (devicePixelRatio || 1)
    && overlay.aerial === aerial && west >= overlay.bounds[0] && south >= overlay.bounds[1]
    && east <= overlay.bounds[2] && north <= overlay.bounds[3];
}

function drawMapImage(overlay) {
  if (!overlay) return;
  const { bounds: [west, , , north], scale, dpr, image } = overlay;
  const [x, y] = mapPosition([west, north]);
  const pixelsToMap = view.scale / scale / dpr;
  ctx.drawImage(image, x, y, image.width * pixelsToMap, image.height * pixelsToMap);
}

function drawUnits(bounds) {
  if (!showUnits.checked || !width || !height) return;
  const aerial = aerialBackgroundVisible();
  if (coversMapView(unitOverlay, bounds, aerial)) {
    clearTimeout(unitTimer);
    unitRequest = undefined;
  } else {
    const request = mapImageRequest(bounds, aerial);
    if (request.signature !== unitRequest?.signature) {
      unitRequest = request;
      clearTimeout(unitTimer);
      unitTimer = setTimeout(() => {
        unitLoading = unitLoading.then(() => loadUnitOverlay(request));
      }, mapImageDelay);
    }
  }
  drawMapImage(unitOverlay);
}

async function loadUnitOverlay(request) {
  if (unitRequest !== request) return;
  try {
    const overlay = await api("unit-boundaries", {
      bounds: request.bounds, metres_per_pixel: 1 / request.scale,
    });
    if (unitRequest !== request) return;
    unitOverlay = { ...request, image: renderUnitOverlay(overlay, request) };
    get("units-error").hidden = true;
    scheduleDraw();
  } catch {
    if (unitRequest === request) get("units-error").hidden = false;
  }
}

function createMapImage({ bounds: [west, south, east, north], scale, dpr }) {
  const image = document.createElement("canvas");
  image.width = Math.ceil((east - west) * scale * dpr);
  image.height = Math.ceil((north - south) * scale * dpr);
  const target = image.getContext("2d");
  target.setTransform(dpr, 0, 0, dpr, 0, 0);
  const position = ([x, y]) => [(x - west) * scale, (north - y) * scale];
  return { image, target, position };
}

function renderUnitOverlay(overlay, request) {
  const { image, target, position } = createMapImage(request);
  const { aerial } = request;
  tracePolygons(target, overlay.polygons, position);
  target.fillStyle = aerial ? "rgba(110,188,234,.22)" : "rgba(110,188,234,.17)";
  target.fill("evenodd");

  target.beginPath();
  for (const vertices of overlay.lines) {
    target.moveTo(...position(vertices[0]));
    for (let i = 1; i < vertices.length; i++) target.lineTo(...position(vertices[i]));
  }
  if (aerial) {
    target.strokeStyle = "rgba(230,246,255,.55)";
    target.lineWidth = 3.2;
    target.stroke();
  }
  target.strokeStyle = aerial ? "rgba(21,46,65,.85)" : "rgba(32,66,89,.63)";
  target.lineWidth = 1.65;
  target.stroke();
  return image;
}

function drawWaterLines(bounds, aerial, color, casing) {
  if (coversMapView(waterOverlay, bounds, aerial)) {
    clearTimeout(waterTimer);
    waterRequest = undefined;
  } else {
    const request = mapImageRequest(bounds, aerial);
    if (request.signature !== waterRequest?.signature) {
      waterRequest = request;
      clearTimeout(waterTimer);
      const render = () => {
        const { image, target, position } = createMapImage(request);
        lines(map.lines, color, aerial ? 2 : 1.65, request.bounds, casing, target, position);
        waterOverlay = { ...request, image };
      };
      if (!waterOverlay) {
        render();
      } else {
        waterTimer = setTimeout(() => {
          render();
          scheduleDraw();
        }, mapImageDelay);
      }
    }
  }
  drawMapImage(waterOverlay);
}

function tracePolygons(target, polygons, position) {
  target.beginPath();
  for (const rings of polygons) {
    for (const ring of rings) {
      target.moveTo(...position(ring[0]));
      for (let i = 1; i < ring.length; i++) target.lineTo(...position(ring[i]));
      target.closePath();
    }
  }
}

function drawPolygons(polygons, fill, stroke, lineWidth = 1, casing = false) {
  tracePolygons(ctx, polygons, mapPosition);
  ctx.fillStyle = fill;
  ctx.fill("evenodd");
  if (casing) {
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = lineWidth + 2.5;
    ctx.stroke();
  }
  ctx.strokeStyle = stroke;
  ctx.lineWidth = lineWidth;
  ctx.stroke();
}

function drawResultAreas(bounds) {
  // Draw the selected goal last so a larger overlapping area cannot obscure it.
  const groups = [...analysisArea.groups.values()];
  if (resultGoal) groups.sort((a, b) => Number(a === resultGoal) - Number(b === resultGoal));
  ctx.save();
  for (const group of groups) {
    ctx.globalAlpha = resultGoal && group !== resultGoal ? .27 : 1;
    for (const area of group.areas) {
      if (!intersects(area.bounds, bounds)) continue;
      const { type, coordinates } = area.geometry;
      drawPolygons(
        type === "Polygon" ? [coordinates] : coordinates, group.fill, group.color,
        group === resultGoal ? 3.25 : 2.25, true,
      );
    }
  }
  ctx.restore();
}

function isAppliedInlet({ properties }) {
  return properties.classificatie === "Inlaat" && properties.koppelstatus === "gekoppeld";
}

function drawResultPoints() {
  for (const point of analysisArea.appliedInlets) {
    const location = point.geometry.coordinates;
    structureMarker(location, point.properties, 5);
    ring(location, "#fff", 10, 4);
    ring(location, inletColor, 10, 2.4);
  }
  ctx.save();
  const drawGroup = group => {
    ctx.globalAlpha = resultGoal && group !== resultGoal ? .28 : 1;
    for (const point of group.points) {
      const location = point.geometry.coordinates;
      if (group === resultGoal) ring(location, "#fff", 12, 3);
      marker(location, group.color, "diamond", group === resultGoal ? 10 : 8, "#fff", 2);
    }
  };
  for (const group of analysisArea.groups.values()) {
    if (group !== resultGoal) drawGroup(group);
  }
  if (resultGoal) drawGroup(resultGoal);
  ctx.restore();
}

function draw() {
  if (!map) return;
  ctx.clearRect(0, 0, width, height);
  const [left, top] = realPosition(-6, -6);
  const [right, bottom] = realPosition(width + 6, height + 6);
  const bounds = [left, bottom, right, top];
  drawBackground();
  drawUnits(bounds);
  const viewingResult = hasResultArea(analysisArea);
  if (viewingResult) drawResultAreas(bounds);
  const aerial = aerialBackgroundVisible();
  const waterBlue = aerial ? "#62ceff" : "#0067bf";
  const waterCasing = aerial ? "#103955" : "#fff";
  drawWaterLines(bounds, aerial, waterBlue, waterCasing);
  if (viewingResult) {
    drawFlowDirections(bounds, waterBlue, waterCasing);
    drawStructures();
    drawResultPoints();
    return;
  }
  const route = scene.route || [];
  lines(scene.lines, "#17384b", 4, bounds);
  lines(scene.lines, route.length ? "#bda84d" : "#ffd600", 2.5, bounds);
  lines(route, "#17384b", 6, bounds);
  lines(route, "#ffd600", 4, bounds);
  if (highlight.length) lines(highlight, "#ffd600", 4, bounds, "#17384b");
  drawFlowDirections(bounds, waterBlue, waterCasing);
  drawStructures();
  for (const item of scene.classes) {
    const point = item.properties;
    const location = item.geometry.coordinates;
    const inlet = point.classificatie === "Inlaat";
    const outline = point.classificatie ? (inlet ? inletColor : "#087954") : "#777";
    structureMarker(location, point, 5);
    if (inlet) ring(location, "#fff", 10, 4);
    ring(location, outline, inlet ? 10 : 9, inlet ? 2.4 : 2);
    if (needsReview(point)) {
      ctx.setLineDash([3, 3]);
      ring(location, "#a35400", 13);
      ctx.setLineDash([]);
    }
  }
  const selectedGoal = scene.goals.find(group => String(group[0].properties.doel_id) === active);
  for (const group of scene.goals) {
    if (group === selectedGoal) continue;
    for (const item of group) {
      marker(goalLocation(item), "#fff", "circle", 6, "#17384b", 2, "#fff");
    }
  }
  for (const item of selectedGoal || []) {
    marker(goalLocation(item), "#c01978", "circle", 9, "#fff", 2.5, "#17384b");
  }
  if (proposal) {
    marker(proposal.point, "#9d3d9b", "square", 6);
    for (const item of proposal.candidates) {
      if (!highlight.includes(map.bySegment.get(item.properties.segment_id))) continue;
      const { cel_x, cel_y } = item.properties;
      if (cel_x != null && cel_y != null) marker([cel_x, cel_y], "#9d3d9b", "diamond", 6);
    }
  }
  if (classDraft) {
    const { geometry, properties } = classDraft.point;
    structureMarker(geometry.coordinates, properties, 6);
    ring(geometry.coordinates, "#9d3d9b", 17, 3);
  }
  positionMapEditor();
}

new ResizeObserver(() => {
  const bounds = canvas.getBoundingClientRect();
  if (!bounds.width || !bounds.height) return;
  const first = !width || !height;
  width = bounds.width;
  height = bounds.height;
  const dpr = devicePixelRatio || 1;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  if (first) fitMap();
  scheduleDraw();
}).observe(canvas);

canvas.addEventListener("wheel", event => {
  event.preventDefault();
  zoom(Math.exp(-event.deltaY * .002), event.offsetX, event.offsetY);
}, { passive: false });

canvas.onpointerdown = event => {
  if (event.button !== 0 && event.button !== 1) return;
  canvas.setPointerCapture(event.pointerId);
  drag = { x: event.offsetX, y: event.offsetY, right: event.button !== 0, moved: false };
};

canvas.onpointermove = event => {
  if (!drag) return;
  const dx = event.offsetX - drag.x, dy = event.offsetY - drag.y;
  if (!drag.moved && Math.hypot(dx, dy) < 4) return;
  view.x -= dx / view.scale;
  view.y += dy / view.scale;
  drag = { ...drag, x: event.offsetX, y: event.offsetY, moved: true };
  scheduleDraw();
};

canvas.onpointerup = event => {
  if (drag && !drag.moved && !drag.right && map) {
    execute(() => mapClick(event.offsetX, event.offsetY));
  }
  drag = undefined;
};

canvas.onpointercancel = () => { drag = undefined; };
analysisApp.addEventListener("pointerdown", event => {
  if (!classOptions.contains(event.target)) classOptions.open = false;
});
analysisApp.addEventListener("keydown", event => {
  if (event.key !== "Escape" || pending || event.defaultPrevented) return;
  if (classOptions.open) {
    event.preventDefault();
    classOptions.open = false;
    classOptions.querySelector("summary").focus();
  } else if (!editor.hidden) {
    event.preventDefault();
    closeEditor();
  } else if (task) {
    event.preventDefault();
    setTask();
  }
});
canvas.onkeydown = event => {
  const shifts = { ArrowLeft: [-30, 0], ArrowRight: [30, 0], ArrowUp: [0, 30], ArrowDown: [0, -30] };
  if (event.key in shifts) {
    event.preventDefault();
    view.x += shifts[event.key][0] / view.scale;
    view.y += shifts[event.key][1] / view.scale;
    scheduleDraw();
  }
};

function closestMarker(features, x, y, location = item => item.geometry.coordinates, radius = 9) {
  let nearest, limit = radius;
  for (const item of features) {
    const [px, py] = mapPosition(location(item));
    const distance = Math.hypot(x - px, y - py);
    if (distance < limit) { nearest = item; limit = distance; }
  }
  return nearest;
}

function closestLine(x, y, precise = false, features = map.lines) {
  const [cx, cy] = realPosition(x, y);
  const radius = (precise ? 1.5 : 5) / view.scale;
  const box = [cx - radius, cy - radius, cx + radius, cy + radius];
  let nearest, limit = radius, tied = false;
  for (const line of features) {
    if (!intersects(line.bounds, box)) continue;
    const coords = line.geometry.coordinates;
    let distance = Infinity;
    for (let i = 1; i < coords.length; i++) {
      const [ax, ay] = coords[i - 1], [bx, by] = coords[i];
      const dx = bx - ax, dy = by - ay;
      const t = Math.max(0, Math.min(1, ((cx - ax) * dx + (cy - ay) * dy) / (dx * dx + dy * dy || 1)));
      distance = Math.min(distance, Math.hypot(cx - ax - t * dx, cy - ay - t * dy));
    }
    if (distance < limit - .5 / view.scale) {
      nearest = line;
      limit = distance;
      tied = false;
    } else if (Math.abs(distance - limit) < .5 / view.scale) {
      tied = true;
    }
  }
  return tied && precise ? undefined : nearest;
}

async function mapClick(px, py) {
  if (hasResultArea(analysisArea)) {
    const point = closestMarker(analysisArea.goals, px, py);
    if (point) selectResultGoal(analysisArea.groups.get(String(point.properties.doel_id)));
    return;
  }
  const classification = closestMarker(scene.classes, px, py);
  const [x, y] = classification?.geometry.coordinates ?? realPosition(px, py);
  const structure = get("show-objects").checked
    ? closestMarker(visibleStructures, px, py)
    : undefined;
  const location = structure ? { object_id: structure.properties.object_id } : { x, y };
  if (task === "classes") {
    const pick = classification ? { punt_id: classification.properties.punt_id } : location;
    await editClass(pick);
    return;
  }

  const goal = closestMarker(scene.goals.flat(), px, py, goalLocation);
  if (goal) {
    await selectGoal(String(goal.properties.doel_id));
    return;
  }

  const goalLine = closestLine(px, py, true);
  const goalPick = { ...location, clicked_line: goalLine?.properties.segment_id };
  if (task === "goals") {
    await editGoal(goalPick);
    return;
  }

  if (classification) {
    await editClass({ punt_id: classification.properties.punt_id }, { goalPick });
    return;
  }
  if (active) {
    const line = closestLine(px, py);
    if (line) await refresh(line.properties.segment_id);
  }
  closeEditor();
  mapInstruction();
  const point = structure?.properties;
  const title = point
    ? [structureSymbol(point).label, point.kunstwerkcode].filter(Boolean).join(" ")
    : "Gekozen locatie";
  editHeading(title, structure?.geometry.coordinates ?? [x, y]);
  editor.classList.add("map-action-card");
  const actions = create("div", "", editor);
  actions.className = "map-add-actions";
  mapAddAction(actions, "Afwateringsdoel toevoegen", () => editGoal(goalPick));
  if (!map.source_warning) {
    mapAddAction(actions, "Inlaat, doorlaat of uitlaat toevoegen", () => editClass(location));
  }
  scheduleDraw();
}

function mapAddAction(parent, label, action) {
  const control = button(label, parent, () => execute(action));
  addFileIcon(control, label, "add");
  control.append(label);
}

function suggestedGoalName() {
  const names = new Set(scene.goals.map(group => group[0].properties.naam));
  let number = 1;
  while (names.has("Doel " + number)) number++;
  return "Doel " + number;
}

async function addGoal(token, naam, segments) {
  const result = await api("goal-save", { token, naam, segments });
  active = result.active;
  setTask("goals");
  await refresh();
}

async function editGoal(pick) {
  const result = await api("goal-propose", pick);
  closeEditor();
  const title = result.object?.properties.naam || result.object?.properties.kunstwerkcode;
  const name = title || suggestedGoalName();
  const candidate = result.candidates.find(item => item.properties.segment_id === pick.clicked_line)
    ?? (result.candidates.length === 1 ? result.candidates[0] : undefined);
  const selected = result.attached
    ? result.candidates.map(item => item.properties.segment_id)
    : candidate ? [candidate.properties.segment_id] : [];
  if (selected.length && (!result.attached || !result.unavailable.length)) {
    await addGoal(result.token, name, selected);
    return;
  }
  if (!result.candidates.length && !result.attached) {
    mapInstruction("Klik dichter bij de waterloop of zoom verder in.");
    return;
  }
  proposal = result;
  editHeading(title ? "Doel bij " + title : "Kies de waterloop", proposal.point);
  if (!result.candidates.length) {
    create("p", "Kies een andere kaartlocatie.", editor);
  } else if (result.attached) {
    create("p", "Niet alle aanvoerende waterlopen zijn hier beschikbaar.", editor);
    highlight = selected.map(id => map.bySegment.get(id));
    button("Kies beschikbare waterlopen", editor, () => execute(
      () => addGoal(result.token, name, selected),
    )).classList.add("primary");
  } else {
    for (const [index, item] of result.candidates.entries()) {
      const id = item.properties.segment_id;
      const option = button("Waterloop " + (index + 1), editor, () => execute(
        () => addGoal(result.token, name, [id]),
      ));
      const mark = () => {
        highlight = [map.bySegment.get(id)];
        scheduleDraw();
      };
      const clear = () => {
        highlight = [];
        scheduleDraw();
      };
      option.onpointerenter = option.onfocus = mark;
      option.onpointerleave = option.onblur = clear;
    }
  }
  scheduleDraw();
}

function needsReview(point) {
  return ["te beoordelen", "overgeslagen", "ongekoppeld"].includes(point.koppelstatus);
}

async function editClass(pick, { goalPick, fromList = false } = {}) {
  const result = await api("class-edit", pick);
  closeEditor();
  mapInstruction();
  classDraft = result;
  const { properties: point, geometry } = classDraft.point;
  const { label: kind } = structureSymbol(point);
  focusPoint(geometry.coordinates);
  const title = [kind, point.kunstwerkcode].filter(Boolean).join(" ");
  editHeading(title, geometry.coordinates, fromList);
  const canEdit = !map.source_warning;
  const existing = scene.classes.some(item => item.properties.punt_id === point.punt_id);
  if (canEdit) {
    create("p", "Markeer deze locatie als", editor);
    const choice = create("div", "", editor);
    choice.className = "class-choice";
    choice.setAttribute("role", "group");
    choice.setAttribute("aria-label", "Classificatie kiezen");
    for (const classificatie of ["Inlaat", "Doorlaat", "Uitlaat"]) {
      const control = button(classificatie, choice, () => execute(async () => {
        await api("class-save", { token: result.token, classificatie });
        if (existing) closeEditor();
        else setTask("classes");
        await refresh();
      }));
      if (existing) control.setAttribute("aria-pressed", String(classificatie === point.classificatie));
    }
    const remove = button("Verwijderen", choice, () => execute(async () => {
      if (existing) await api("class-remove", { punt_id: point.punt_id });
      closeEditor();
      if (existing) await refresh();
    }));
    addFileIcon(remove, existing ? "Locatie verwijderen" : "Selectie verwijderen", "remove");
  } else {
    create("p", point.classificatie || "Geen klasse", editor);
  }
  if (point.classificatie === "Inlaat") {
    highlight = result.downstream_segments.map(id => map.bySegment.get(id));
  }
  if (point.koppelbron && point.bron_type) {
    create("p", ["In bronbestand:", point.bron_type, point.bron_kunstwerkcode].filter(Boolean).join(" "), editor);
  }
  if (point.bronmelding) create("p", point.bronmelding, editor);
  if (point.beoordelingsreden) {
    create("p", point.beoordelingsreden, editor);
  }
  if (point.nen3610id) create("p", "HyDAMO-ID: " + point.nen3610id, editor);
  if (point.bgt_id) create("p", "BGT-ID: " + point.bgt_id, editor);
  const source = point.hydamo_type_nabij ? "HyDAMO" : "BGT";
  const prefix = source.toLowerCase();
  const kindNearby = point[prefix + "_type_nabij"];
  const id = point[prefix + "_id_nabij"];
  const alreadyLinked = point.koppelbron === source
    && id === (source === "HyDAMO" ? point.nen3610id : point.bgt_id);
  if (kindNearby && !alreadyLinked) {
    const distance = point[prefix + "_afstand_m"].toLocaleString("nl-NL", { maximumFractionDigits: 2 });
    create("p", source + "-" + kindNearby + " op " + distance + " m" + (id ? " · ID: " + id : ""), editor);
    if (id && canEdit) {
      button("Koppel aan " + source + "-" + kindNearby, editor, () => execute(async () => {
        await api("class-save", {
          token: result.token, classificatie: point.classificatie, koppelbron: source, koppelid: id,
        });
        if (!existing) setTask("classes");
        await refresh();
        await editClass({ punt_id: point.punt_id }, { goalPick, fromList });
      }));
    }
  }
  if (point.bron_opmerking) create("p", point.bron_opmerking, editor);
  if (goalPick) {
    const actions = create("div", "", editor);
    actions.className = "map-add-actions";
    mapAddAction(actions, "Afwateringsdoel toevoegen", () => editGoal(goalPick));
  }
  scheduleDraw();
}

async function selectGoal(id) {
  active = id;
  setTask();
  await refresh();
}

function renderGoal(goals, group) {
  const goal = group[0].properties;
  const id = String(goal.doel_id);
  let savedName = goal.naam || id;
  const row = create("div", "", goals);
  row.className = "goal-row";

  const select = create("input", "", row);
  select.type = "radio";
  select.name = "active-drainage-goal";
  select.checked = id === active;
  select.setAttribute("aria-label", "Toon afvoer naar " + savedName);
  const choose = () => execute(() => selectGoal(id));
  select.onchange = choose;
  select.onclick = () => { if (id === active) choose(); };

  const name = create("input", "", row);
  name.type = "text";
  name.value = savedName;
  name.setAttribute("aria-label", "Naam van " + savedName);
  name.onchange = () => {
    const value = name.value.trim();
    name.value = value || savedName;
    if (!value || (value === savedName && !pendingGoalNames.has(id))) return;
    const previous = pendingGoalNames.get(id) || Promise.resolve();
    const update = previous.catch(() => {}).then(async () => {
      try {
        await api("goal-rename", { doel_id: id, naam: value });
      } catch (error) {
        name.value = savedName;
        status(error.message, true);
        throw error;
      }
      savedName = value;
      for (const item of group) item.properties.naam = savedName;
      select.setAttribute("aria-label", "Toon afvoer naar " + savedName);
      name.setAttribute("aria-label", "Naam van " + savedName);
      remove.title = savedName + " verwijderen";
      remove.setAttribute("aria-label", remove.title);
    });
    pendingGoalNames.set(id, update);
    const clearUpdate = () => {
      if (pendingGoalNames.get(id) === update) pendingGoalNames.delete(id);
    };
    update.then(clearUpdate, clearUpdate);
  };
  name.onkeydown = event => {
    if (event.key === "Enter") name.blur();
    if (event.key === "Escape") {
      event.preventDefault();
      name.value = savedName;
      name.blur();
    }
  };

  const remove = button("Verwijderen", row, () => execute(async () => {
    await api("goal-remove", { doel_id: id });
    if (active === id) active = undefined;
    closeEditor();
    await refresh();
  }));
  addFileIcon(remove, savedName + " verwijderen", "remove");
}

async function refresh(inspect) {
  scene = await api("selection", { active, inspect });
  if (!active && scene.goals.length) {
    active = String(scene.goals[0][0].properties.doel_id);
    scene = await api("selection", { active, inspect });
  }
  scene.lines.forEach(withBounds);
  scene.route?.forEach(withBounds);
  const goals = get("goals"), classes = get("classes");
  goals.replaceChildren();
  classes.replaceChildren();
  for (const group of scene.goals) renderGoal(goals, group);
  const unresolved = scene.classes.filter(({ properties }) => needsReview(properties));
  const ordered = [...unresolved, ...scene.classes.filter(({ properties }) => !needsReview(properties))];
  for (const { properties: point } of ordered) {
    const row = create("div", "", classes);
    row.className = "upstream-row";
    const title = [structureSymbol(point).label, point.kunstwerkcode].filter(Boolean).join(" ");
    button(title, row, () => execute(() => {
      if (task !== "classes") setTask();
      return editClass({ punt_id: point.punt_id }, { fromList: true });
    })).classList.add("quiet-action");
    create("span", point.classificatie || "Geen klasse", row);
    if (needsReview(point)) {
      const status = create("span", "Nog niet toegepast", row);
      status.className = "class-review";
      status.title = [point.bronmelding, point.beoordelingsreden].filter(Boolean).join(" ");
    }
  }
  const classSummary = get("class-summary");
  classSummary.hidden = !scene.classes.length;
  const classCount = scene.classes.length === 1 ? "1 locatie" : scene.classes.length + " locaties";
  classSummary.textContent = unresolved.length
    ? classCount + " · " + unresolved.length + " nog niet toegepast"
    : classCount;
  classOptions.hidden = !scene.classes.length || Boolean(map.source_warning);
  get("review-legend").hidden = !unresolved.length;
  get("class-legend").hidden = !scene.classes.length;
  get("goal-list").hidden = !scene.goals.length;
  const goalFeedback = get("goal-feedback");
  goalFeedback.hidden = scene.route !== null;
  goalFeedback.textContent = goalFeedback.hidden ? "" : "Vanaf deze waterloop is geen open route naar je doel gevonden.";
  mapInstruction();
  updateMainAction();
  scheduleDraw();
}

function openRun(useRecent = false) {
  execute(async () => {
    const result = await api("open", { use_recent: useRecent });
    if (!result.path) return;
    resetUnitOverlay();
    clearTimeout(waterTimer);
    waterOverlay = waterRequest = undefined;
    map = result;
    const sourceMissing = Boolean(result.source_warning);
    const warning = get("source-warning");
    warning.hidden = !sourceMissing;
    warning.title = result.source_warning || "";
    for (const id of ["show-objects", "open-classes", "choose-classes-on-map"]) {
      get(id).disabled = sourceMissing;
    }
    map.lines.forEach(withBounds);
    map.objects.sort((a, b) => Number(b.properties.kunstwerktype === "gemaal")
      - Number(a.properties.kunstwerktype === "gemaal"));
    map.bySegment = new Map(map.lines.map(item => [item.properties.segment_id, item]));
    showClassFile(result.basisclassificaties ? { name: "Uit de basisrun", path: result.basisclassificaties } : undefined);
    classOpenStatus();
    get("class-import").hidden = true;
    active = undefined;
    setScenario(undefined);
    setAnalysisArea(undefined);
    setTask();
    showRunPath(result.path);
    get("open-run").textContent = "Ander bestand kiezen…";
    get("choose-run").hidden = true;
    classOptions.open = false;
    get("map-options").open = false;
    get("empty").hidden = true;
    get("controls").hidden = false;
    get("map-panel").hidden = false;
    get("open-scenario").hidden = false;
    get("map-legend").hidden = false;
    get("command").hidden = true;
    updateBackground();
    fitMap();
    await refresh();
  });
}

get("open-run").onclick = () => openRun(!map && Boolean(recentRunPath));
get("choose-run").onclick = () => openRun();
api("recent").then(result => {
  if (!result.path || map || pending) return;
  recentRunPath = result.path;
  showRunPath(recentRunPath);
  get("open-run").textContent = "Vorige run openen";
  get("choose-run").hidden = false;
}).catch(() => {});

get("zoom-in").onclick = () => zoom(1.7);
get("zoom-out").onclick = () => zoom(1 / 1.7);
get("fit-map").onclick = fitMap;
get("show-objects").onchange = scheduleDraw;
showUnits.onchange = () => {
  if (!showUnits.checked) resetUnitOverlay();
  scheduleDraw();
};
function updateBackground() {
  const aerial = backgroundProvider === "aerial";
  const label = aerial ? "Stratenkaart tonen" : "Luchtfoto tonen";
  backgroundToggle.title = label;
  backgroundToggle.setAttribute("aria-label", label);
  backgroundToggle.querySelector('[data-icon="map"]').hidden = !aerial;
  backgroundToggle.querySelector('[data-icon="satellite"]').hidden = aerial;

  const credit = get("background-credit");
  credit.hidden = !showBackground.checked;
  [credit.textContent, credit.href] = backgroundCredits[backgroundProvider];
  get("background-error").hidden = true;
  clearTimeout(backgroundTimer);
  backgroundSignature = "";
  backgroundTiles = [];
  scheduleDraw();
}
backgroundToggle.onclick = () => {
  backgroundProvider = backgroundProvider === "aerial" ? "streets" : "aerial";
  showBackground.checked = true;
  updateBackground();
};
showBackground.onchange = updateBackground;

function selectResultGoal(group) {
  resultGoal = group;
  for (const row of get("result-goals").querySelectorAll("button")) {
    row.setAttribute("aria-pressed", String(row.dataset.goal === group?.id));
  }
  fitBounds(group?.bounds ?? analysisArea.bounds);
}

const resultWeirPicker = get("result-weir");

function hasResultArea(result) {
  return Boolean(result?.allWeirs || result?.areas.length);
}

resultWeirPicker.onchange = () => execute(async () => {
  const id = resultWeirPicker.value;
  const result = analysisArea;
  const { areas, bounds } = await api("analysis-goal", { path: result.path, doel_id: id });
  if (analysisArea !== result) return;
  result.groups.clear();
  if (!areas.length) {
    selectResultGoal(undefined);
    return "Voor deze stuw is geen afvoergebied gevonden.";
  }
  const points = result.goals.filter(point => String(point.properties.doel_id) === id).slice(0, 1);
  const group = { id, areas, bounds, points, color: resultColors[0], fill: resultColors[0] + "3d" };
  result.groups.set(id, group);
  selectResultGoal(group);
});

function renderReviewPoints(id, title, rows) {
  const section = get(id);
  const list = section.querySelector("div");
  section.open = false;
  list.replaceChildren();
  section.querySelector("summary").textContent = rows == null ? title : title + " (" + rows.length + ")";
  if (rows == null) {
    create("small", "De beoordeling ontbreekt bij dit resultaat. Open de volledige scenariomap.", list);
    return;
  }
  for (const point of rows) {
    const row = create("div", "", list);
    row.className = "review-point";
    create("strong", point.code, row);
    create("small", point.reason, row);
  }
  if (!rows.length) create("small", "Geen inlaten ter controle.", list);
}

function renderResultPanel() {
  const { groups, allWeirs } = analysisArea;
  get("result-title").textContent = analysisArea.title || "Resultaat voor";
  get("result-edit").hidden = !analysisArea.canEdit || !analysisArea.scenario;
  resultWeirPicker.hidden = !allWeirs;
  resultWeirPicker.replaceChildren();
  if (allWeirs) {
    const placeholder = create("option", "Kies een stuw…", resultWeirPicker);
    placeholder.value = "";
    placeholder.disabled = placeholder.selected = true;
    const weirs = new Map(analysisArea.goals.map(
      ({ properties }) => [String(properties.doel_id), properties.naam || properties.doel_id],
    ));
    for (const [id, name] of weirs) create("option", name, resultWeirPicker).value = id;
  }
  const goals = get("result-goals");
  goals.replaceChildren();
  if (groups.size > 1) {
    const all = button("Alle doelen", goals, () => selectResultGoal(undefined));
    all.className = "quiet-action result-row";
    all.setAttribute("aria-pressed", "true");
  }
  let number = 0;
  for (const group of groups.values()) {
    number++;
    const row = button("", goals, () => selectResultGoal(group));
    row.className = "quiet-action result-row";
    row.dataset.goal = group.id;
    row.setAttribute("aria-pressed", "false");
    const dot = create("span", "", row);
    dot.className = "result-dot";
    dot.style.backgroundColor = group.color;
    row.append(group.name || "Doel " + number);
    row.title = group.id;
  }
  get("result-class-details").open = false;
  const review = analysisArea.reviewPoints;
  renderReviewPoints("result-inlet-review", "Niet toegepaste inlaten",
    review?.filter(point => point.kind === "Inlaat"));
  const other = review?.filter(point => point.kind !== "Inlaat") ?? [];
  get("result-other-review").hidden = !other.length;
  if (other.length) renderReviewPoints("result-other-review", "Door- en uitlaten ter controle", other);
  const applied = analysisArea.appliedInlets;
  get("result-class-summary").textContent = analysisArea.inputsKnown
    ? (applied.length === 1 ? "1 inlaat" : applied.length + " inlaten") + " toegepast in deze analyse"
    : "Gebruikte inlaten onbekend";
  const list = get("result-classes");
  list.replaceChildren();
  if (!applied.length) {
    create("small", analysisArea.inputsKnown ? "Geen inlaten toegepast." : "Dit bestand bevat alleen de gebieden.", list);
  }
  for (const { properties: p } of applied) {
    const name = [structureSymbol(p).label, p.kunstwerkcode || p.naam].filter(Boolean).join(" ");
    const row = create("div", "", list);
    row.className = "result-row";
    const dot = create("span", "", row);
    dot.className = "result-dot result-inlet";
    const label = create("span", name, row);
    label.title = p.beoordelingsreden || p.bronmelding || name;
  }
}

get("close-result").onclick = () => {
  setAnalysisArea(undefined);
  canvas.focus();
};

function setAnalysisArea(result) {
  analysisArea = result;
  const visible = hasResultArea(result);
  resultGoal = undefined;
  if (visible) {
    result.groups = new Map();
    for (const [index, area] of result.areas.entries()) {
      const id = String(area.properties.doel_id ?? ("gebied-" + index));
      if (!result.groups.has(id)) {
        const i = result.groups.size;
        const hue = Math.round(i * 137.508) % 360;
        const color = resultColors[i] ?? `hsl(${hue} 55% 38%)`;
        const fill = i < resultColors.length ? color + "3d" : `hsl(${hue} 55% 38% / .24)`;
        result.groups.set(id, { id, color, fill, areas: [], points: [], bounds: [...area.bounds] });
      }
      const group = result.groups.get(id);
      group.areas.push(area);
      group.bounds = group.bounds.map((v, j) => (j < 2 ? Math.min : Math.max)(v, area.bounds[j]));
    }
    for (const point of result.goals) {
      const group = result.groups.get(String(point.properties.doel_id));
      if (!group) continue;
      group.points.push(point);
      group.name ||= point.properties.naam;
    }
    result.appliedInlets = result.classes.filter(isAppliedInlet);
    renderResultPanel();
    get("map-options").open = false;
    setTask();
    fitBounds(result.bounds);
  }
  analysisApp.classList.toggle("viewing-result", visible);
  get("result-panel").hidden = !visible;
  scheduleDraw();
}

get("open-scenario").onclick = () => execute(async () => {
  const { result, scenario: opened } = await api("scenario-open");
  if (result) {
    setAnalysisArea(result);
    return hasResultArea(result) ? "Scenario geopend." : "Dit resultaat bevat geen afvoergebied.";
  }
  if (opened) {
    await showScenarioInputs(opened);
    return "Scenario geopend. Deze uitvoering is nog niet berekend.";
  }
});

get("open-goals").onclick = () => execute(async () => {
  const result = await api("goals-open");
  if (!("active" in result)) return;
  await selectGoal(result.active);
});
get("new-classes").onclick = () => execute(async () => {
  classOptions.open = false;
  if (scene.classes.length && !confirm("De lijst met inlaten en doorlaten leegmaken?")) return;
  await api("classes-new");
  showClassFile();
  classOpenStatus();
  get("class-import").hidden = true;
  setTask("classes");
  await refresh();
});
async function showOpenedClasses(result) {
  get("class-import").hidden = true;
  setTask();
  await refresh();
  // Older running servers return an empty response after loading the layer.
  if (!result.loaded && !scene.classes.length) {
    classOpenStatus("Geen bestand geladen.");
    return;
  }
  showClassFile(result);
  if (!scene.classes.length) {
    classOpenStatus("Het bestand bevat geen locaties.");
    return;
  }
  classOpenStatus();
  return "Bestand geopend.";
}

function chooseClassAttribute(file) {
  const panel = get("class-import");
  panel.replaceChildren();
  panel.hidden = false;
  updateMainAction();
  create("p", file.name, panel);
  const layerLabel = create("label", "Laag ", panel);
  const layer = create("select", "", layerLabel);
  for (const { name } of file.layers) create("option", name, layer).value = name;
  if (file.layers.some(({ name }) => name === "kunstwerkclassificaties")) {
    layer.value = "kunstwerkclassificaties";
  }
  const fieldLabel = create("label", "Attribuut met Inlaat, Doorlaat of Uitlaat ", panel);
  const field = create("select", "", fieldLabel);
  const load = button("Laden", panel, () => execute(async () => {
    classOpenStatus("Inlaten en doorlaten laden…");
    let result;
    try {
      result = await api("classes-load", { token: file.token, layer: layer.value, field: field.value });
    } catch (error) {
      classOpenStatus("Laden mislukt. " + error.message, true);
      return;
    }
    return showOpenedClasses(result);
  }));
  load.classList.add("primary");
  button("Annuleren", panel, () => {
    panel.hidden = true;
    updateMainAction();
    classOpenStatus("Selectie geannuleerd.");
  });
  function updateFields() {
    const fields = file.layers.find(({ name }) => name === layer.value).fields;
    field.replaceChildren();
    create("option", "Kies een attribuut", field).value = "";
    for (const name of fields) create("option", name, field).value = name;
    field.value = fields.find(name => name.toLowerCase() === "classificatie")
      ?? fields.find(name => name.toLowerCase() === "ribasim") ?? "";
    load.disabled = !field.value;
  }
  layer.onchange = updateFields;
  field.onchange = () => { load.disabled = !field.value; };
  updateFields();
}

get("open-classes").onclick = () => execute(async () => {
  classOpenStatus("Kies een GeoPackage met inlaten en doorlaten.");
  get("class-import").hidden = true;
  updateMainAction();
  let result;
  try {
    result = await api("classes-open", { choose_attribute: true });
  } catch (error) {
    classOpenStatus("Bestand openen mislukt. " + error.message, true);
    return;
  }
  if (result.loaded === false) {
    classOpenStatus("Geen bestand gekozen.");
    return;
  }
  if (result.layers) {
    classOpenStatus();
    chooseClassAttribute(result);
    return;
  }
  return showOpenedClasses(result);
});
get("export-goals").onclick = () => execute(async () => {
  const result = await api("goals-export");
  if (!result.path) return;
  if (task === "goals") setTask();
  return "Afwateringsdoelen opgeslagen in " + result.path;
});
get("export-classes").onclick = () => execute(async () => {
  const result = await api("classes-export");
  if (!result.path) return;
  if (task === "classes") setTask();
  showClassFile({ name: result.path.split(/[\\/]/).at(-1), path: result.path });
  return "Inlaten en doorlaten opgeslagen in " + result.path;
});
function showAnalysisProgress(progress, preparationTime) {
  const bar = get("analysis-progress-bar");
  get("analysis-progress").hidden = !runningAnalysis;
  if (!progress) {
    bar.removeAttribute("value");
    get("analysis-progress-count").textContent = "Doelcellen voorbereiden…";
    get("analysis-progress-percent").textContent = "";
    get("analysis-progress-time").textContent = preparationTime
      ? preparationTime + " verstreken"
      : "";
    return;
  }
  bar.max = progress.total;
  bar.value = progress.done;
  get("analysis-progress-count").textContent = progress.done + " van " + progress.total + " doelen";
  get("analysis-progress-percent").textContent = Math.floor(100 * progress.done / progress.total) + "%";
  get("analysis-progress-time").textContent = progress.elapsed + " verstreken"
    + (progress.remaining ? " · Nog ca. " + progress.remaining : "");
}

function watchAnalysis(id) {
  const startedOn = map;
  runningAnalysis = id;
  updateMainAction();
  const startedAt = performance.now();
  showAnalysisProgress(undefined, "0:00:00");
  const poll = async () => {
    try {
      const result = await api("analysis-status", { analysis_id: id });
      if (result.state === "running") {
        const seconds = Math.floor((performance.now() - startedAt) / 1000);
        const hours = Math.floor(seconds / 3600);
        const minutes = String(Math.floor(seconds / 60) % 60).padStart(2, "0");
        const remainder = String(seconds % 60).padStart(2, "0");
        showAnalysisProgress(result.progress, hours + ":" + minutes + ":" + remainder);
        setTimeout(poll, 750);
        return;
      }
      if (result.state === "failed") {
        status("Analyse mislukt. " + result.error, true);
      } else if (map === startedOn) {
        setAnalysisArea(result);
        const message = result.allWeirs
          ? "Analyse klaar. Kies een stuw om het afvoergebied te zien."
          : "Analyse klaar. Het afvoergebied staat op de kaart.";
        const projectStatus = result.qgisCreated === true
          ? " QGIS-project opgeslagen in de scenariomap."
          : result.qgisCreated === false ? " QGIS-project overgeslagen. Zie analyse.log." : "";
        status((hasResultArea(result) ? message : "Analyse klaar. Er is geen afvoergebied gevonden.") + projectStatus);
      } else {
        status("Analyse klaar. Resultaat opgeslagen in " + result.path);
      }
    } catch (error) {
      status(error.message, true);
    }
    runningAnalysis = undefined;
    showAnalysisProgress();
    updateMainAction();
  };
  setTimeout(poll, 750);
}

const scenarioDialog = get("scenario-dialog");
const scenarioName = get("scenario-name");
const scenarioSubmit = get("scenario-submit");

function scenarioFeedback(error = "") {
  const notice = get("scenario-error");
  notice.textContent = error;
  notice.hidden = !error;
}

async function previewScenario() {
  const state = scenarioDialogState;
  const request = ++scenarioPreviewRequest;
  scenarioSubmit.disabled = true;
  get("scenario-path").textContent = "";
  scenarioFeedback();
  try {
    const preview = await api("scenario-preview", { name: scenarioName.value, root: state.root });
    if (request !== scenarioPreviewRequest || !scenarioDialog.open) return;
    get("scenario-path").textContent = preview.path;
    scenarioSubmit.disabled = state.weirs?.count === 0;
  } catch (error) {
    if (request === scenarioPreviewRequest && scenarioDialog.open) scenarioFeedback(error.message);
  }
}

async function openScenarioDialog(start, weirs) {
  const root = scenario?.root;
  const suggested = weirs ? { name: "Alle stuwen" } : scenario ?? await api("scenario-preview", { root });
  scenarioDialogState = { start, root, weirs };
  get("scenario-heading").textContent = weirs ? "Alle stuwen berekenen" : start ? "Analyse starten" : "Runscript opslaan";
  scenarioSubmit.textContent = start ? "Starten" : "Opslaan";
  get("scenario-default").hidden = !root;
  get("scenario-weirs").hidden = !weirs;
  if (weirs) {
    get("scenario-weir-count").textContent = weirs.count === 1
      ? "1 HyDAMO-stuw met berekenbaar afvoergebied"
      : weirs.count + " HyDAMO-stuwen met berekenbaar afvoergebied";
    const exclusions = get("scenario-weir-exclusions");
    exclusions.open = false;
    exclusions.hidden = !weirs.excluded.length;
    get("scenario-weir-summary").textContent = weirs.excluded.length + " overgeslagen";
    const list = get("scenario-weir-list");
    list.replaceChildren();
    for (const item of weirs.excluded) create("li", item.naam + " · " + item.reden, list);
  }
  scenarioName.value = suggested.name;
  get("scenario-waterways").checked = Boolean(suggested.includeWaterways);
  get("scenario-parts").checked = Boolean(suggested.includeParts);
  get("scenario-qgis").checked = Boolean(suggested.qgisProject);
  get("scenario-output-options").open = Boolean(suggested.includeWaterways || suggested.includeParts || suggested.qgisProject);
  scenarioDialog.showModal();
  scenarioName.select();
  await previewScenario();
}

scenarioName.oninput = previewScenario;
get("scenario-cancel").onclick = () => scenarioDialog.close();
get("scenario-default").onclick = () => {
  scenarioDialogState.root = undefined;
  get("scenario-default").hidden = true;
  previewScenario();
};
get("scenario-folder").onclick = () => execute(async () => {
  const { root } = await api("scenario-folder", { root: scenarioDialogState.root });
  if (!root || !scenarioDialog.open) return;
  scenarioDialogState.root = root;
  get("scenario-default").hidden = false;
  await previewScenario();
});

get("scenario-form").onsubmit = event => {
  event.preventDefault();
  const state = scenarioDialogState;
  const name = scenarioName.value.trim();
  execute(async () => {
    scenarioSubmit.disabled = true;
    try {
      const includeWaterways = get("scenario-waterways").checked;
      const includeParts = get("scenario-parts").checked;
      const qgisProject = get("scenario-qgis").checked;
      const result = await api("scenario-save", {
        name, root: state.root, start: state.start, all_weirs: Boolean(state.weirs),
        include_waterways: includeWaterways, include_parts: includeParts, qgis_project: qgisProject,
      });
      if (!state.weirs) setScenario({ name, root: state.root, edition: result.edition, includeWaterways, includeParts, qgisProject });
      scenarioDialog.close();
      get("command").textContent = result.command;
      get("command").hidden = false;
      if (result.analysis_id) {
        watchAnalysis(result.analysis_id);
        return "Analyse gestart…";
      }
      return "Runscript opgeslagen in " + result.output_directory;
    } catch (error) {
      scenarioFeedback(error.message);
    } finally {
      scenarioSubmit.disabled = false;
    }
  });
};

get("save-script").onclick = () => execute(() => openScenarioDialog(false));
get("start-script").onclick = () => execute(() => openScenarioDialog(true));
get("calculate-weirs").onclick = () => execute(async () => {
  const weirs = await api("weir-goals");
  await openScenarioDialog(true, weirs);
});
get("result-edit").onclick = () => execute(async () => {
  const result = await api("scenario-edit", { path: analysisArea.path });
  if (result.loaded) await showScenarioInputs(analysisArea.scenario);
});

function setScenario(value) {
  scenario = value;
  const label = get("scenario-current");
  label.hidden = !value;
  label.textContent = value ? value.name + " · uitvoering " + value.edition : "";
}

async function showScenarioInputs(nextScenario) {
  setScenario(nextScenario);
  setAnalysisArea(undefined);
  active = undefined;
  showClassFile();
  classOpenStatus();
  get("class-import").hidden = true;
  get("command").hidden = true;
  await refresh();
}
