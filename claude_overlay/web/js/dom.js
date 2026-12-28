// Budowanie DOM, ikony, powiadomienia, menu i okna dialogowe.
import { locale, tr } from "./i18n.js";
const PATHS = {
  plus: "M12 5v14M5 12h14", search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14ZM20 20l-4-4", close: "M6 6l12 12M18 6L6 18",
  send: "M12 19V5M5.5 11.5 12 5l6.5 6.5", stop: "M7 7h10v10H7z", clip: "M20 11.5l-8 8a5 5 0 0 1-7-7l8.5-8.5a3.3 3.3 0 0 1 4.7 4.7L9.7 17.2a1.7 1.7 0 0 1-2.4-2.4L15 7",
  eye: "M2.5 12s3.5-6.5 9.5-6.5 9.5 6.5 9.5 6.5-3.5 6.5-9.5 6.5S2.5 12 2.5 12ZM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z",
  camera: "M4 8h3l1.5-2.5h7L17 8h3v11H4zM12 10.5a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z", paste: "M9 4h6v3H9zM9 5.5H6V20h12V5.5h-3M9 12h6M9 16h4",
  keyboard: "M3 7h18v10H3zM7 10.5h.01M10.3 10.5h.01M13.6 10.5h.01M17 10.5h.01M8 14h8", settings: "M4 7h9M17 7h3M15 5v4M4 17h3M11 17h9M9 15v4M4 12h16",
  sidebar: "M4 5h16v14H4zM9.5 5v14", panel: "M4 5h16v14H4zM14.5 5v14", more: "M6 12h.01M12 12h.01M18 12h.01", star: "M12 4.5l2.3 4.8 5.2.7-3.8 3.6.9 5.2L12 16.3l-4.6 2.5.9-5.2L4.5 10l5.2-.7z",
  pin: "M9 4h6l-1 6 3 3H7l3-3zM12 13v7", folder: "M4 6h5l2 2.5h9V18H4z", box: "M4 5h16v4H4zM5.5 9v10h13V9M10 13h4", trash: "M5 7h14M10 7V4.5h4V7M7 7l1 12.5h8L17 7", edit: "M5 19l1-4L16 5l3 3L9 18z",
  copy: "M9 9h10v10H9zM5 15V5h10", retry: "M19 12a7 7 0 1 1-2-5M19 4v4h-4", expand: "M9 4H4v5M15 4h5v5M9 20H4v-5M15 20h5v-5", mini: "M4 9h16v6H4zM7 12h6",
  shrink: "M4 5h16v14H4zM12 12h8", left: "M14.5 6l-6 6 6 6", right: "M9.5 6l6 6-6 6", down: "M6 9.5l6 6 6-6", check: "M5 12.5l4.5 4.5L19 7.5", file: "M7 4h7l4 4v12H7zM14 4v4h4", play: "M8 5.5l10 6.5-10 6.5z",
  thread: "M4 5h16v11H10l-5 4v-4H4zM8 9h8M8 12h5",
  branch: "M7 4v10M7 14a3 3 0 0 0 3 3h4M7 4h.01M17 17h.01", project: "M5 5h6v6H5zM13 5h6v6h-6zM5 13h6v6H5zM13 13h6v6h-6z", download: "M12 4v11M7 11l5 5 5-5M5 20h14", info: "M12 11v6M12 7.5h.01M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17Z",
};

export function icon(name) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  svg.classList.add("icon");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", PATHS[name]);
  svg.append(path);
  return svg;
}

/** h("button.primary", {onclick, title}, ...dzieci) */
export function h(spec, props, ...children) {
  if (props instanceof Node || typeof props === "string" || Array.isArray(props)) { children.unshift(props); props = null; }
  const [tag, ...classes] = spec.split(".");
  const el = document.createElement(tag || "div");
  if (classes.length) el.className = classes.join(" ");
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "style") Object.assign(el.style, value);
    else if (key === "class") el.classList.add(...String(value).split(" ").filter(Boolean));
    else if (key in el && key !== "list" && typeof value !== "string") el[key] = value;
    else if (key === "value") el.value = value;
    else el.setAttribute(key, value === true ? "" : value);
  }
  el.append(...children.flat(2).filter((c) => c !== null && c !== undefined && c !== false));
  return el;
}

export function iconButton(name, title, onclick, cls = "") {
  return h("button.icon-button", { type: "button", title, "aria-label": title, onclick, class: cls }, icon(name));
}

export function toast(text, kind = "info", onclick) {
  const el = onclick ? h("button.toast.link", { type: "button", class: kind, onclick: () => { el.remove(); onclick(); } }, text) : h("div.toast", { class: kind }, text);
  document.getElementById("toasts").append(el);
  setTimeout(() => { el.classList.add("leaving"); setTimeout(() => el.remove(), 200); }, kind === "error" || onclick ? 7000 : 3000);
}

/** Opakowuje akcję użytkownika: błąd zawsze trafia na ekran. */
export const act = (fn) => async (...args) => {
  try { return await fn(...args); } catch (error) { toast(error.message, "error"); return undefined; }
};

// ---- warstwy (menu i dialogi) --------------------------------------------------
const layers = [];
const root = () => document.getElementById("layers");
export const topLayer = () => layers.at(-1)?.el ?? null;

function push(el, onclose) {
  const layer = { el, back: document.activeElement, onclose };
  layers.push(layer);
  root().append(el);
  return () => {
    const at = layers.indexOf(layer);
    if (at < 0) return;
    for (const above of layers.splice(at).reverse()) { above.el.remove(); above.onclose?.(); }
    if (layer.back?.isConnected) layer.back.focus();
  };
}

export function closeTop() {
  const layer = layers.at(-1);
  if (!layer) return false;
  layer.close();
  return true;
}

export function menu(anchor, items) {
  const el = h("div.menu", { role: "menu" });
  const shade = h("div.menu-shade", { onpointerdown: (e) => { if (e.target === shade) close(); } }, el);
  const entry = (item) => h("button.menu-item", {
    type: "button", role: "menuitem", class: item.danger ? "danger" : "", disabled: !!item.disabled,
    onclick: () => { close(); act(item.run)(); },
  }, item.icon ? icon(item.icon) : h("span.icon"), h("span.grow", item.label), item.checked ? icon("check") : null, item.note ? h("small", item.note) : null);
  // {label, fold: [pozycje]} to zwinięta grupa rozwijana w tym samym menu.
  const group = (item) => {
    const inner = h("div", { hidden: true }, item.fold.map(entry));
    const head = h("button.menu-item.fold", { type: "button", role: "menuitem", "aria-expanded": "false", onclick: () => {
      inner.hidden = !inner.hidden;
      head.setAttribute("aria-expanded", String(!inner.hidden));
      head.firstChild.replaceWith(icon(inner.hidden ? "right" : "down"));
      place();
    } }, icon("right"), h("span.grow", item.label));
    return [head, inner];
  };
  for (const item of items.filter(Boolean)) {
    if (item === "-") el.append(h("hr"));
    else if (item.fold) el.append(...group(item));
    else el.append(entry(item));
  }
  const close = push(shade);
  layers.at(-1).close = close;
  function place() {
    const a = anchor.getBoundingClientRect(), m = el.getBoundingClientRect();
    el.style.left = `${Math.max(8, Math.min(a.left, innerWidth - m.width - 8))}px`;
    const below = a.bottom + 4;
    el.style.top = `${below + m.height > innerHeight - 8 ? Math.max(8, a.top - m.height - 4) : below}px`;
  }
  place();
  el.querySelector("button:not(:disabled)")?.focus();
}

/** Zwraca {el, body, close}. */
export function dialog(title, { wide = false, onclose } = {}) {
  const body = h("div.dialog-body");
  const el = h("div.dialog", { role: "dialog", "aria-modal": "true", "aria-label": title, class: wide ? "wide" : "" },
    h("header", h("h2", title), iconButton("close", tr("common.close"), () => close())), body);
  const shade = h("div.shade", { onpointerdown: (e) => { if (e.target === shade) close(); } }, el);
  const close = push(shade, onclose);
  layers.at(-1).close = close;
  return { el, body, close };
}

export function ask(title, { text = "", value, multiline = false, ok = "OK", danger = false } = {}) {
  return new Promise((resolve) => {
    let result = value === undefined ? false : null;
    const d = dialog(title, { onclose: () => resolve(result) });
    const field = value === undefined ? null : multiline ? h("textarea", { rows: 6, value }) : h("input", { type: "text", value });
    const submit = () => { result = field ? field.value : true; d.close(); };
    d.body.append(h("form.ask", { onsubmit: (e) => { e.preventDefault(); submit(); } },
      text && h("p", text), field,
      h("div.actions", h("button.button", { type: "button", onclick: d.close }, tr("common.cancel")), h("button.button", { type: "submit", class: danger ? "danger" : "primary" }, ok))));
    if (field) { field.focus(); field.select(); } else d.body.querySelector("[type=submit]").focus();
  });
}

export const bytes = (n) => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(0)} KB` : `${(n / 1048576).toLocaleString(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} MB`;
export const number = (n) => new Intl.NumberFormat(locale).format(n);
export function debounce(fn, ms) {
  let timer;
  const run = (...args) => { clearTimeout(timer); timer = setTimeout(() => { timer = 0; fn(...args); }, ms); };
  run.flush = (...args) => { if (timer) { clearTimeout(timer); timer = 0; fn(...args); } };
  return run;
}
