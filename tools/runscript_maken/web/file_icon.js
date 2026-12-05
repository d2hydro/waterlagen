const iconPaths = {
  open: "M3 19V5h7l2 3h9v3M3 19h16l3-8H6Z",
  remove: "M3 6h18m-2 0-1 14H6L5 6m4 0V3h6v3m-5 4v6m4-6v6",
  add: "M12 5v14M5 12h14",
};

export function addFileIcon(button, description, variant = "open", { keepLabel = false } = {}) {
  if (!keepLabel) button.replaceChildren();
  button.classList.add("file-browse");
  button.setAttribute("aria-label", description);
  button.title = description;
  const namespace = "http://www.w3.org/2000/svg";
  const icon = document.createElementNS(namespace, "svg");
  for (const [name, value] of Object.entries({
    viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.7", "stroke-linecap": "round", "stroke-linejoin": "round",
    "aria-hidden": "true",
  })) icon.setAttribute(name, value);
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", iconPaths[variant]);
  icon.append(path);
  button.append(icon);
}
