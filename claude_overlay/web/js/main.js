import { act, h, iconButton, menu, toast, topLayer } from "./dom.js";
import { Chat } from "./chat.js";
import { Composer } from "./composer.js";
import { Context } from "./context.js";
import { matches } from "./keys.js";
import { back, setup } from "./nav.js";
import { call, connect, emit, on } from "./rpc.js";
import { openSearch } from "./search.js";
import { openSettings } from "./settings.js";
import { addShot } from "./shots.js";
import { chatMenu, Sidebar } from "./sidebar.js";
import { busy, fresh, open, save, setting, state, navigation, ready } from "./state.js";

const view = new URLSearchParams(location.search).get("view");
const app = document.getElementById("app");
const root = document.documentElement;
const windowAction = (action, value = null) => call("window.action", { view, action, value });

await connect();
const boot = await call("app.boot", { view });
Object.assign(state, boot, { active: new Set(boot.active) });
root.dataset.view = view;

const chat = new Chat(), composer = new Composer(), sidebar = new Sidebar(), context = new Context();
const title = h("button.title", { type: "button", title: "Opcje rozmowy", onclick: (e) => state.conversation && chatMenu(e.currentTarget, state.conversation) });

// ---- układ ---------------------------------------------------------------------
const togglePanel = (key) => act(() => {
  const narrow = innerWidth < 900;
  if (narrow) { const cls = key === "sidebar" ? "show-sidebar" : "show-context"; const on = root.classList.toggle(cls); if (on) root.classList.remove(cls === "show-sidebar" ? "show-context" : "show-sidebar"); context.draw(); return; }
  return save({ [`appearance.${key}_open`]: !setting(`appearance.${key}_open`) });
});

function drag(e) {
  if (e.button === 0 && !e.target.closest("button, input, select")) windowAction("move");
}

function buildFull() {
  const divider = (key, sign) => h("div.divider", { onpointerdown: (e) => {
    const start = e.clientX, width = setting(`appearance.${key}_width`), name = `--${key}`;
    const size = (x) => Math.max(200, Math.min(480, Math.round(width + sign * (x - start))));
    e.target.setPointerCapture(e.pointerId);
    const go = (m) => root.style.setProperty(name, `${size(m.clientX)}px`);
    e.target.addEventListener("pointermove", go);
    e.target.addEventListener("pointerup", (u) => { e.target.removeEventListener("pointermove", go); save({ [`appearance.${key}_width`]: size(u.clientX) }); }, { once: true });
  } });
  app.replaceChildren(sidebar.el, divider("sidebar", 1),
    h("main", h("header.bar", iconButton("sidebar", "Historia", togglePanel("sidebar")), title, h("span.grow"),
      !boot.game_mode && iconButton("shrink", "Przełącz na nakładkę", act(() => windowAction("overlay"))),
      iconButton("expand", "Pełny ekran", act(() => windowAction("fullscreen"))), iconButton("panel", "Kontekst rozmowy", togglePanel("context"))),
    chat.el, composer.el), divider("context", -1), context.el);
}

const pin = iconButton("pin", "Zawsze na wierzchu", act(() => save({ "overlay.always_on_top": !setting("overlay.always_on_top") })));
function buildOverlay() {
  const mini = setting("overlay.mode") === "mini";
  root.dataset.mode = mini ? "mini" : "overlay";
  const grips = ["n", "s", "e", "w", "ne", "nw", "se", "sw"].map((edge) => h("div.grip", { class: edge, onpointerdown: (e) => { e.preventDefault(); windowAction("resize", edge); } }));
  const header = h("header.bar", { onpointerdown: drag },
    title, h("span.grow"), iconButton("plus", "Nowa rozmowa", act(() => fresh())),
    iconButton("search", "Szukaj w historii", () => emit("search", {})), pin,
    iconButton(mini ? "down" : "mini", mini ? "Rozwiń nakładkę" : "Tryb mini", act(() => windowAction("mode", mini ? "overlay" : "mini"))),
    iconButton("expand", "Pełny interfejs", act(() => windowAction("full"))),
    iconButton("more", "Więcej", (e) => menu(e.currentTarget, [
      ...state.lists.conversations.slice(0, 6).map((c) => ({ label: c.title, checked: c.id === state.id, run: () => open(c.id) })), "-",
      { icon: "settings", label: "Ustawienia", run: () => openSettings() }])),
    iconButton("close", "Ukryj", act(() => windowAction("hide"))));
  app.replaceChildren(h("main", header, ...(mini ? [composer.el, chat.el] : [chat.el, composer.el])), ...grips);
  fitMini();
}

/** Tryb mini: okno rośnie razem z treścią ostatniej odpowiedzi. */
let lastHeight = 0;
function fitMini() {
  if (view !== "overlay" || setting("overlay.mode") !== "mini") { lastHeight = 0; return; }
  requestAnimationFrame(() => {
    const main = app.querySelector("main"), last = chat.list.querySelector(".message.assistant:last-child");
    const layer = topLayer() ? 460 : 0;
    const height = Math.max(layer, main.querySelector(".bar").offsetHeight + composer.el.offsetHeight + (last ? Math.min(last.offsetHeight + 16, 420) : 0) + 18);
    if (Math.abs(height - lastHeight) > 1) { lastHeight = height; windowAction("height", height); }
  });
}
new ResizeObserver(fitMini).observe(chat.list);
new MutationObserver(fitMini).observe(document.getElementById("layers"), { childList: true });
on("resized", fitMini);

// ---- ustawienia wyglądu ----------------------------------------------------------
const light = matchMedia("(prefers-color-scheme: light)");
function applySettings() {
  const theme = setting("appearance.theme");
  root.dataset.theme = theme === "system" ? (light.matches ? "light" : "dark") : theme;
  root.dataset.density = boot.game_mode ? "touch" : setting("appearance.density");
  root.classList.toggle("still", !setting("appearance.animations"));
  root.classList.toggle("no-sidebar", !setting("appearance.sidebar_open"));
  root.classList.toggle("no-context", !setting("appearance.context_open"));
  root.classList.toggle("framed", !setting("overlay.frameless"));
  root.style.fontSize = `${setting("appearance.font_size")}px`;
  root.style.setProperty("--sidebar", `${setting("appearance.sidebar_width")}px`);
  root.style.setProperty("--context", `${setting("appearance.context_width")}px`);
  root.style.setProperty("--opacity", view === "overlay" ? setting("overlay.opacity") : 1);
  pin.classList.toggle("on", setting("overlay.always_on_top"));
  context.visible && context.draw();
}
light.addEventListener("change", applySettings);

// ---- zdarzenia ---------------------------------------------------------------------
const drawTitle = () => { title.textContent = state.conversation?.title || "Nowa rozmowa"; };
on("settings-ready", applySettings);
on("chat", drawTitle);
on("options", drawTitle);
on("key-ready", () => { if (!state.messages.length) chat.draw(); });
on("picked", () => root.classList.remove("show-sidebar"));
on("open-settings", openSettings);
on("search", () => openSearch(chat));
on("toast", ({ text, kind }) => toast(text, kind));
on("mode", () => { if (view === "overlay") { buildOverlay(); chat.toBottom(); composer.focus(); } });
on("new_chat", act(async () => { await fresh(); composer.focus(); }));
on("shot", (a) => addShot(a, composer));
on("look", act(async (a) => { await settled; composer.add([a]); composer.focus(); }));
on("drag", ({ on }) => root.classList.toggle("dropping", on));
let settled = null; // pokazanie okna może zmienić rozmowę, a z nią szkic
on("shown", () => { settled = act(async () => {
  const before = navigation(), id = await call("app.current"); // drugi widok mógł w międzyczasie zmienić rozmowę
  if (navigation() === before && id !== state.id) await (id ? open(id) : fresh());
  if (!topLayer()) composer.focus();
})(); });

const hide = () => { composer.saveDraft.flush(); if (view === "overlay") windowAction("hide"); };
addEventListener("keydown", (e) => {
  if (matches(e, "hide") || e.key === "Escape") {
    e.preventDefault();
    if (e.key === "Escape" && back()) return;
    if (matches(e, "hide")) hide();
  } else if (matches(e, "search")) { e.preventDefault(); openSearch(chat); }
  else if (matches(e, "new")) { e.preventDefault(); act(() => fresh())().then(() => composer.focus()); }
  else if (matches(e, "clipboard")) { e.preventDefault(); act(async () => composer.harvest(await call("clipboard.read")))(); }
  else if (matches(e, "screenshot")) { e.preventDefault(); act(() => composer.shot("region"))(); }
  else if (matches(e, "look")) { e.preventDefault(); call("screen.look"); }
  else if (matches(e, "send") && !e.target.closest?.(".composer, .dialog")) { e.preventDefault(); act(() => composer.submit())(); }
});


setup({
  keyboard: () => setting("gamepad.auto_keyboard") && call("keyboard.show"), back: () => { if (back()) return; if (root.classList.contains("show-sidebar")) root.classList.remove("show-sidebar"); else if (view === "overlay") hide(); else chat.scroller.querySelector(".message:last-child")?.focus(); },
  send: act(() => composer.submit()), stop: act(() => busy() && composer.stop()), new: act(async () => { await fresh(); composer.focus(); }),
  screenshot: act(() => composer.shot("region")), look: () => call("screen.look"), sidebar: () => view === "full" ? togglePanel("sidebar")() : openSearch(chat), context: () => view === "full" && togglePanel("context")(),
  settings: () => openSettings(), prev_chat: act(() => sidebar.step(-1)), next_chat: act(() => sidebar.step(1)), compose: () => { composer.focus(); if (setting("gamepad.auto_keyboard")) call("keyboard.show"); },
});

let welcomed = false;

// ---- start -------------------------------------------------------------------------
view === "full" ? buildFull() : buildOverlay();
applySettings();
sidebar.draw();
try { await (boot.current ? open(boot.current) : fresh()); } catch { await fresh(); }
composer.focus();
root.classList.add("ready");
await windowAction("ready");

// Pierwsze uruchomienie: bez klucza nic nie zadziała, więc od razu pokazujemy, gdzie go wpisać.
const firstRun = () => { if (view === "full" && state.key.loaded && !ready() && !state.lists.conversations.length) openSettings("claude"); };
state.key.loaded ? firstRun() : on("key-ready", () => { if (!welcomed) { welcomed = true; firstRun(); } });
