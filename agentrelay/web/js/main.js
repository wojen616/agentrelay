import { tr } from "./i18n.js";
import { act, h, iconButton, menu, toast, topLayer } from "./dom.js";
import { Chat } from "./chat.js";
import { Composer } from "./composer.js";
import { Context } from "./context.js";
import { Dock } from "./dock.js";
import { insertIntoClaude } from "./handoff.js";
import { headerButtons, menuItems as codexMenu } from "./codexLink.js";
import { matches } from "./keys.js";
import { back, setup } from "./nav.js";
import { call, connect, emit, on } from "./rpc.js";
import { openSearch } from "./search.js";
import { openSettings } from "./settings.js";
import { activity, chatSlot, liveFirst, othersSlot, refresh as refreshActivity, repaint, slot } from "./activity.js";
import { addShot } from "./shots.js";
import { chatMark, hasReview, otherDot, refresh as refreshReviews } from "./reviewStatus.js";
import { newThreadColumn, panels, threadsButton } from "./layout.js";
import { ProjectPicker } from "./projectPicker.js";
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
const dock = new Dock(composer);
// Ikona wątków jest w nagłówku czatu, a w nakładce także w nagłówku wątku, który czat zasłania.
// Przy pytaniu o projekt fokus jest na wyborze, chyba że coś już jest wpisane.
const focusInput = () => start.visible && !composer.input.value ? start.focus() : composer.focus();
const start = new Start(composer, () => { chat.draw(); composer.focus(); });
const picker = view === "overlay" ? new ProjectPicker({ start, dock, done: () => focusInput() }) : null;
const threads = threadsButton(() => layout.toggleThreads()), sideThreads = view === "overlay" ? threadsButton(() => layout.toggleThreads()) : null;
const panel = new SidePanel((e) => view === "overlay" && drag(e), sideThreads);
let lastUsed = composer; // skróty, pad, zrzuty i upuszczone pliki trafiają do edytora, w którym ostatnio pracowano
const writer = () => lastUsed === dock.composer && dock.isOpen ? lastUsed : lastUsed === panel.composer && panel.isOpen ? lastUsed : composer;
addEventListener("focusin", (e) => {
  if (dock.el.contains(e.target)) lastUsed = dock.composer;
  else if (panel.el.contains(e.target)) lastUsed = panel.composer;
  else if (e.target.closest?.("main")) lastUsed = composer;
});
const column = newThreadColumn(ThreadList, { picked: () => layout.dismissFloating(), onheader: (e) => view === "overlay" && drag(e) });
const layout = panels({ app, view, panel, column, buttons: [threads, sideThreads].filter(Boolean), redraw: () => context.draw(),
  keys: { sidebar: "appearance.sidebar_open", context: "appearance.context_open", threads: "appearance.threads_open" },
  beforeThread: async () => { if (view === "overlay" && setting("overlay.mode") === "mini") await windowAction("mode", "overlay"); } });
const { togglePanel, divider, fitThreads, markThreads, watchSize, dismissFloating } = layout;
const title = h("button.title", { type: "button", title: tr("header.chat_options"), onclick: (e) => state.conversation && chatMenu(e.currentTarget, state.conversation) });

const titleMark = slot(() => activity.chats[state.id]);
/** Przycisk prowadzący do listy czatów dostaje znak, że w którymś z pozostałych coś się dzieje. */
const badged = (button) => { button.classList.add("badged"); button.append(othersSlot(), otherDot()); return button; };
/** Nakładka nie ma panelu historii: najpierw aktywne czaty, potem ostatnie i pozostałe oznaczone. */
const menuChats = () => {
  const all = state.lists.conversations, live = liveFirst(all);
  return [...live, ...all.filter((c, i) => !live.includes(c) && (i < 6 || activity.chats[c.id] || hasReview(c.id, "live") || hasReview(c.id, "attention")))];
};

// ---- układ ---------------------------------------------------------------------
function drag(e) {
  if (e.button === 0 && !e.target.closest("button, input, select")) windowAction("move");
}

function buildFull() {
  app.replaceChildren(sidebar.el, divider("sidebar", 1),
    h("main", h("header.bar", badged(iconButton("sidebar", tr("header.history"), togglePanel("sidebar"))), title, titleMark, h("span.grow"), headerButtons(false), threads,
      !boot.game_mode && iconButton("shrink", tr("header.to_overlay"), act(() => windowAction("overlay"))),
      iconButton("expand", tr("header.fullscreen"), act(() => windowAction("fullscreen"))), iconButton("panel", tr("common.context"), togglePanel("context"))),
    chat.el, dock.el, composer.el), divider("context", -1), context.el, panel.el, column.el);
  watchSize(sidebar.el, context.el, panel.el);
}

const pin = iconButton("pin", tr("header.on_top"), act(() => save({ "overlay.always_on_top": !setting("overlay.always_on_top") })), "pin");
function buildOverlay() {
  const mini = setting("overlay.mode") === "mini";
  root.dataset.mode = mini ? "mini" : "overlay";
  const grips = ["n", "s", "e", "w", "ne", "nw", "se", "sw"].map((edge) => h("div.grip", { class: edge, onpointerdown: (e) => { e.preventDefault(); windowAction("resize", edge); } }));
  const header = h("header.bar", { onpointerdown: drag },
    mini && picker.el, title, titleMark, h("span.grow"), !mini && headerButtons(true), threads, iconButton("plus", tr("common.new_chat"), act(async () => { await fresh(); focusInput(); })),
    iconButton("search", tr("common.search_history"), () => emit("search", {}), "find"), pin,
    iconButton(mini ? "down" : "mini", mini ? tr("header.expand") : tr("header.mini"), act(() => windowAction("mode", mini ? "overlay" : "mini"))),
    iconButton("expand", tr("header.full"), act(() => windowAction("full"))),
    badged(iconButton("more", tr("common.more"), (e) => menu(e.currentTarget, [
      ...menuChats().map((c) => ({ label: c.title, mark: [chatMark(c.id), chatSlot(c.id)], checked: c.id === state.id, run: () => open(c.id) })), "-",
      ...codexMenu(), { icon: "settings", label: tr("common.settings"), run: () => openSettings() }]))),
    iconButton("close", tr("header.hide"), act(() => windowAction("hide"))));
  if (mini) panel.close(); // w trybie mini nie ma miejsca na wątek
  app.replaceChildren(h("div.stage", h("main", header, ...(mini ? [start.el, dock.el, composer.el, chat.el] : [chat.el, dock.el, composer.el])), panel.el), column.el, ...grips);
  start.draw();
  fitThreads();
  markThreads();
  fitMini();
}

watchSize();

/** Tryb mini: okno rośnie razem z treścią ostatniej odpowiedzi. */
let lastHeight = 0;
function fitMini() {
  if (view !== "overlay" || setting("overlay.mode") !== "mini") { lastHeight = 0; return; }
  requestAnimationFrame(() => {
    const main = app.querySelector("main"), last = chat.list.querySelector(".message.assistant:last-child");
    const layer = topLayer() ? 460 : 0;
    const height = Math.max(layer, main.querySelector(".bar").offsetHeight + start.el.offsetHeight + dock.el.offsetHeight + composer.el.offsetHeight + (last ? Math.min(last.offsetHeight + 16, 420) : 0) + 18);
    if (Math.abs(height - lastHeight) > 1) { lastHeight = height; windowAction("height", height); }
  });
}
new ResizeObserver(fitMini).observe(chat.list);
new ResizeObserver(fitMini).observe(start.el);
new ResizeObserver(fitMini).observe(dock.el);
new MutationObserver(fitMini).observe(document.getElementById("layers"), { childList: true });
on("resized", () => { fitMini(); fitThreads(); column.draw(); });
// Rozwinięty panel „Ask Codex” ma stałą wysokość: gdy okno mini dostanie po nas swój zapamiętany rozmiar, prosimy o miejsce jeszcze raz.
addEventListener("resize", () => { if (dock.isOpen && innerHeight < lastHeight - 1) { lastHeight = 0; fitMini(); } });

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

// ---- zdarzenia ---------------------------------------------------------------------
const drawTitle = () => {
  title.textContent = state.conversation?.title || tr("common.new_chat");
  title.classList.toggle("blank", !state.conversation); // w mini pusta rozmowa oddaje miejsce selektorowi projektu
  repaint();
};
on("settings-ready", applySettings);
on("chat", drawTitle);
on("options", drawTitle);
on("key-ready", () => { if (!state.messages.length) chat.draw(); });
on("picked", () => root.classList.remove("show-sidebar"));
on("open-settings", openSettings);
on("search", () => openSearch(chat));
on("toast", ({ text, kind }) => toast(text, kind));
on("mode", () => { if (view === "overlay") { buildOverlay(); chat.toBottom(); focusInput(); if (!side.target) act(() => panel.follow())(); } });
on("new_chat", act(async () => { await fresh(); focusInput(); }));
on("shot", (a) => addShot(a, writer(), composer));
on("panel_shot", act(async (a) => { await settled; dock.setOpen(true); addShot(a, dock.composer, composer); }));
// Z Codexa: tekst ląduje w edytorze do sprawdzenia; wysyłamy tylko, gdy użytkownik wybrał uruchomienie.
on("claude_prefill", act(async (p) => {
  await settled;
  if (p.settings) return openSettings(p.settings);
  if (p.open) return open(p.open);
  if (p.target) return insertIntoClaude(p); // gotowy prompt: do wskazanego czatu, bez nadpisywania szkicu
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
  const pending = id ? null : await call("app.pending"); // albo wybrać inny projekt dla niezapisanej nowej
  if (navigation() === before) {
    if (id !== state.id) await (id ? open(id) : fresh(pending ?? {}));
    else if (!id && !state.target && pending && pending.project_id !== state.pending.project_id) await fresh(pending);
  }
  if (!topLayer()) writer() === composer ? focusInput() : writer().focus();
})(); });

const goBack = () => back() || start.back() || dock.dismiss() || dismissFloating() || panel.dismiss();
const hide = () => { composer.saveDraft.flush(); panel.composer.saveDraft.flush(); dock.composer.saveDraft.flush(); if (view === "overlay") windowAction("hide"); };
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
  else if (matches(e, "send") && !e.target.closest?.(".composer, .panel-composer, .dialog, .start")) { e.preventDefault(); act(() => writer().submit())(); }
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
try { await (boot.current ? open(boot.current) : fresh(boot.unsent ?? {})); } catch { await fresh(); }
focusInput();
act(() => dock.follow())();
root.classList.add("ready");
await windowAction("ready");
refreshActivity(); // zdarzenia sprzed gotowości okna do niego nie dotarły
refreshReviews().catch(() => {});

// Pierwsze uruchomienie: bez klucza nic nie zadziała, więc od razu pokazujemy, gdzie go wpisać.
const firstRun = () => { if (view === "full" && state.key.loaded && !ready() && !state.lists.conversations.length) openSettings("claude"); };
state.key.loaded ? firstRun() : on("key-ready", () => { if (!welcomed) { welcomed = true; firstRun(); } });
