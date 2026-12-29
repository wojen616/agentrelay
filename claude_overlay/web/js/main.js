import { tr } from "./i18n.js";
import { act, h, iconButton, menu, toast, topLayer } from "./dom.js";
import { Chat } from "./chat.js";
import { Composer } from "./composer.js";
import { Context } from "./context.js";
import { headerButtons, menuItems as codexMenu } from "./codexLink.js";
import { matches } from "./keys.js";
import { back, setup } from "./nav.js";
import { call, connect, emit, on } from "./rpc.js";
import { openSearch } from "./search.js";
import { openSettings } from "./settings.js";
import { addShot } from "./shots.js";
import { chatMenu, Sidebar } from "./sidebar.js";
import { SidePanel } from "./side.js";
import { Start } from "./start.js";
import { ThreadList } from "./threadlist.js";
import { fresh, open, save, setting, side, state, navigation, ready } from "./state.js";

const view = new URLSearchParams(location.search).get("view");
const app = document.getElementById("app");
const root = document.documentElement;
const windowAction = (action, value = null) => call("window.action", { view, action, value });

await connect();
const boot = await call("app.boot", { view });
Object.assign(state, boot, { active: new Set(boot.active) });
root.dataset.view = view;

const chat = new Chat(state), composer = new Composer(state), sidebar = new Sidebar(), context = new Context();
// Ikona wątków jest w nagłówku czatu, a w nakładce także w nagłówku wątku, który czat zasłania.
// Przy pytaniu o projekt fokus jest na wyborze, chyba że coś już jest wpisane.
const focusInput = () => start.visible && !composer.input.value ? start.focus() : composer.focus();
const start = new Start(composer, () => { chat.draw(); composer.focus(); });
const threadsButton = () => iconButton("thread", tr("header.threads"), act(() => toggleThreads()), "threads");
const threads = threadsButton(), sideThreads = view === "overlay" ? threadsButton() : null;
const panel = new SidePanel((e) => view === "overlay" && drag(e), sideThreads);
let lastUsed = composer; // skróty, pad, zrzuty i upuszczone pliki trafiają do edytora, w którym ostatnio pracowano
const writer = () => panel.isOpen ? lastUsed : composer;
addEventListener("focusin", (e) => { if (panel.el.contains(e.target)) lastUsed = panel.composer; else if (e.target.closest?.("main")) lastUsed = composer; });
const column = new ThreadList({
  create: () => {
    const anchor = state.messages.findLast((x) => x.kind !== "continue")?.id;
    if (!anchor) return toast(tr("header.no_thread_yet"));
    emit("new-thread", anchor);
    dismissFloating();
  },
  picked: () => dismissFloating(),
  onheader: (e) => view === "overlay" && drag(e),
});
const columnOpen = () => root.classList.contains("with-threads") && root.dataset.mode !== "mini";
async function toggleThreads() {
  const mini = view === "overlay" && setting("overlay.mode") === "mini"; // w mini nie ma miejsca na kolumnę
  if (mini) await windowAction("mode", "overlay");
  await save({ "appearance.threads_open": mini || !setting("appearance.threads_open") });
}
/** Kolumna nałożona na czat (wąskie okno) zasłania to, co właśnie wybrano, więc się chowa. */
function dismissFloating() {
  if (!columnOpen() || !root.classList.contains("threads-float")) return false;
  save({ "appearance.threads_open": false });
  return true;
}
/** Kolumna zajmuje własne miejsce tylko wtedy, gdy czatowi zostaje używalna szerokość; inaczej nakłada się na niego. */
function fitThreads() {
  const narrow = view === "full" && innerWidth < 900; // historia i kontekst są wtedy wysuwane i nie zajmują miejsca
  const beside = view === "full" && !narrow ? [...app.querySelectorAll(":scope > .sidebar, :scope > .divider, :scope > .context")]
    .reduce((sum, el) => sum + el.offsetWidth, panel.isOpen ? 320 : 0) : 0;
  const width = view === "full" ? 240 : Math.max(180, Math.min(240, app.clientWidth * .38));
  root.classList.toggle("threads-float", (narrow && panel.isOpen) || app.clientWidth - beside - width < (view === "full" ? 320 : 270));
}
/** Kropki na ikonie widać także przy schowanej kolumnie. */
function markThreads() {
  const waiting = state.threads.some((t) => t.attention);
  for (const button of [threads, sideThreads].filter(Boolean)) {
    button.classList.toggle("on", columnOpen());
    button.classList.toggle("busy", state.threads.some((t) => t.active));
    button.classList.toggle("attention", waiting);
    button.classList.toggle("unread", !waiting && state.threads.some((t) => t.unread));
    button.setAttribute("aria-pressed", String(columnOpen()));
  }
}
const title = h("button.title", { type: "button", title: tr("header.chat_options"), onclick: (e) => state.conversation && chatMenu(e.currentTarget, state.conversation) });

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
    h("main", h("header.bar", iconButton("sidebar", tr("header.history"), togglePanel("sidebar")), title, h("span.grow"), headerButtons(false), threads,
      !boot.game_mode && iconButton("shrink", tr("header.to_overlay"), act(() => windowAction("overlay"))),
      iconButton("expand", tr("header.fullscreen"), act(() => windowAction("fullscreen"))), iconButton("panel", tr("common.context"), togglePanel("context"))),
    chat.el, composer.el), divider("context", -1), context.el, panel.el, column.el);
  watchSize(sidebar.el, context.el, panel.el);
}

const pin = iconButton("pin", tr("header.on_top"), act(() => save({ "overlay.always_on_top": !setting("overlay.always_on_top") })), "pin");
function buildOverlay() {
  const mini = setting("overlay.mode") === "mini";
  root.dataset.mode = mini ? "mini" : "overlay";
  const grips = ["n", "s", "e", "w", "ne", "nw", "se", "sw"].map((edge) => h("div.grip", { class: edge, onpointerdown: (e) => { e.preventDefault(); windowAction("resize", edge); } }));
  const header = h("header.bar", { onpointerdown: drag },
    title, h("span.grow"), !mini && headerButtons(true), threads, iconButton("plus", tr("common.new_chat"), act(async () => { await fresh(); focusInput(); })),
    iconButton("search", tr("common.search_history"), () => emit("search", {}), "find"), pin,
    iconButton(mini ? "down" : "mini", mini ? tr("header.expand") : tr("header.mini"), act(() => windowAction("mode", mini ? "overlay" : "mini"))),
    iconButton("expand", tr("header.full"), act(() => windowAction("full"))),
    iconButton("more", tr("common.more"), (e) => menu(e.currentTarget, [
      ...state.lists.conversations.slice(0, 6).map((c) => ({ label: c.title, checked: c.id === state.id, run: () => open(c.id) })), "-",
      ...codexMenu(), { icon: "settings", label: tr("common.settings"), run: () => openSettings() }])),
    iconButton("close", tr("header.hide"), act(() => windowAction("hide"))));
  if (mini) panel.close(); // w trybie mini nie ma miejsca na wątek
  app.replaceChildren(h("div.stage", h("main", header, ...(mini ? [start.el, composer.el, chat.el] : [chat.el, composer.el])), panel.el), column.el, ...grips);
  start.draw();
  fitThreads();
  markThreads();
  fitMini();
}

const sizes = new ResizeObserver(() => fitThreads());
function watchSize(...elements) { for (const el of [app, ...elements]) sizes.observe(el); }
watchSize();

/** Tryb mini: okno rośnie razem z treścią ostatniej odpowiedzi. */
let lastHeight = 0;
function fitMini() {
  if (view !== "overlay" || setting("overlay.mode") !== "mini") { lastHeight = 0; return; }
  requestAnimationFrame(() => {
    const main = app.querySelector("main"), last = chat.list.querySelector(".message.assistant:last-child");
    const layer = topLayer() ? 460 : 0;
    const height = Math.max(layer, main.querySelector(".bar").offsetHeight + start.el.offsetHeight + composer.el.offsetHeight + (last ? Math.min(last.offsetHeight + 16, 420) : 0) + 18);
    if (Math.abs(height - lastHeight) > 1) { lastHeight = height; windowAction("height", height); }
  });
}
new ResizeObserver(fitMini).observe(chat.list);
new ResizeObserver(fitMini).observe(start.el);
new MutationObserver(fitMini).observe(document.getElementById("layers"), { childList: true });
on("resized", () => { fitMini(); fitThreads(); column.draw(); });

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
  root.classList.toggle("with-threads", !!setting("appearance.threads_open"));
  fitThreads();
  markThreads();
  context.visible && context.draw();
}
light.addEventListener("change", applySettings);

// ---- wątki ----------------------------------------------------------------------
const roomForThread = async () => { if (view === "overlay" && setting("overlay.mode") === "mini") await windowAction("mode", "overlay"); };
on("new-thread", act(async (anchor) => { await roomForThread(); await panel.start(anchor); }));
on("open-thread", act(async ({ id, message }) => { await roomForThread(); await panel.open(id, message); }));
on("close-thread", () => panel.close());
on("chat", () => markThreads()); // otwarty wątek zostaje przy przejściu do innego czatu; zamyka go tylko użytkownik
side.on("chat", ({ changed }) => { if (changed && side.id) act(() => state.reload())(); }); // pierwsza wiadomość tworzy wątek
const goToThread = act(async ({ thread, parent }) => { if (parent !== state.id) await open(parent); emit("open-thread", { id: thread }); });
on("thread_note", (n) => toast(n.text, "info", () => goToThread(n)));
on("goto_thread", goToThread);

// ---- zdarzenia ---------------------------------------------------------------------
const drawTitle = () => { title.textContent = state.conversation?.title || tr("common.new_chat"); };
on("settings-ready", applySettings);
on("chat", drawTitle);
on("options", drawTitle);
on("key-ready", () => { if (!state.messages.length) chat.draw(); });
on("picked", () => root.classList.remove("show-sidebar"));
on("open-settings", openSettings);
on("search", () => openSearch(chat));
on("toast", ({ text, kind }) => toast(text, kind));
on("mode", () => { if (view === "overlay") { buildOverlay(); chat.toBottom(); focusInput(); } });
on("new_chat", act(async () => { await fresh(); focusInput(); }));
on("shot", (a) => addShot(a, writer(), composer));
// Z Codexa: tekst ląduje w edytorze do sprawdzenia; wysyłamy tylko, gdy użytkownik wybrał uruchomienie.
on("claude_prefill", act(async (p) => {
  await settled;
  if (p.settings) return openSettings(p.settings);
  if (p.new) await fresh();
  const to = p.new ? composer : writer();
  if (p.text) to.insert(to.input.value ? `\n\n${p.text}` : p.text);
  if (p.attachments?.length) to.add(p.attachments);
  to.focus();
  if (p.run) await to.submit();
}));
on("harvest", (data) => act(() => writer().harvest(data))());
on("look", act(async (a) => { await settled; writer().add([a]); writer().focus(); }));
on("drag", ({ on }) => root.classList.toggle("dropping", on));
let settled = null; // pokazanie okna może zmienić rozmowę, a z nią szkic
on("shown", () => { settled = act(async () => {
  const before = navigation(), id = await call("app.current"); // drugi widok mógł w międzyczasie zmienić rozmowę
  if (navigation() === before && id !== state.id) await (id ? open(id) : fresh());
  if (!topLayer()) writer() === composer ? focusInput() : writer().focus();
})(); });

const goBack = () => back() || start.back() || dismissFloating() || panel.close();
const hide = () => { composer.saveDraft.flush(); panel.composer.saveDraft.flush(); if (view === "overlay") windowAction("hide"); };
addEventListener("keydown", (e) => {
  if (matches(e, "hide") || e.key === "Escape") {
    e.preventDefault();
    if (e.key === "Escape" && goBack()) return;
    if (matches(e, "hide")) hide();
  } else if (matches(e, "search")) { e.preventDefault(); openSearch(chat); }
  else if (matches(e, "new")) { e.preventDefault(); act(() => fresh())().then(focusInput); }
  else if (matches(e, "clipboard")) { e.preventDefault(); act(async () => writer().harvest(await call("clipboard.read")))(); }
  else if (matches(e, "screenshot")) { e.preventDefault(); act(() => writer().shot("region"))(); }
  else if (matches(e, "look")) { e.preventDefault(); call("screen.look"); }
  else if (matches(e, "send") && !e.target.closest?.(".composer, .dialog, .start")) { e.preventDefault(); act(() => writer().submit())(); }
});


setup({
  keyboard: () => setting("gamepad.auto_keyboard") && call("keyboard.show"), back: () => { if (goBack()) return; if (root.classList.contains("show-sidebar")) root.classList.remove("show-sidebar"); else if (view === "overlay") hide(); else chat.scroller.querySelector(".message:last-child")?.focus(); },
  send: act(() => writer().submit()), stop: act(() => writer().pane.busy() && writer().stop()), new: act(async () => { await fresh(); focusInput(); }),
  screenshot: act(() => writer().shot("region")), look: () => call("screen.look"), sidebar: () => view === "full" ? togglePanel("sidebar")() : openSearch(chat), context: () => view === "full" && togglePanel("context")(),
  settings: () => openSettings(), prev_chat: act(() => sidebar.step(-1)), next_chat: act(() => sidebar.step(1)), compose: () => { writer().focus(); if (setting("gamepad.auto_keyboard")) call("keyboard.show"); },
});

let welcomed = false;

// ---- start -------------------------------------------------------------------------
view === "full" ? buildFull() : buildOverlay();
applySettings();
sidebar.draw();
try { await (boot.current ? open(boot.current) : fresh()); } catch { await fresh(); }
focusInput();
root.classList.add("ready");
await windowAction("ready");

// Pierwsze uruchomienie: bez klucza nic nie zadziała, więc od razu pokazujemy, gdzie go wpisać.
const firstRun = () => { if (view === "full" && state.key.loaded && !ready() && !state.lists.conversations.length) openSettings("claude"); };
state.key.loaded ? firstRun() : on("key-ready", () => { if (!welcomed) { welcomed = true; firstRun(); } });
