// Okno Codexa: te same komponenty co w oknie Claude (historia, rozmowa, wątki, kontekst, edytor), a do tego
// Prompt Workshop, Worker i zadania. Stan trzyma backend, więc przypięcie nic nie gubi.
import { tr } from "./i18n.js";
import { act, dialog, h, icon, iconButton, toast, topLayer } from "./dom.js";
import { Chat } from "./chat.js";
import { matches } from "./keys.js";
import { newThreadColumn, panels, threadsButton } from "./layout.js";
import { back, setup } from "./nav.js";
import { call, connect, emit, on } from "./rpc.js";
import { openSearch } from "./search.js";
import { addShot } from "./shots.js";
import { chatMenu } from "./sidebar.js";
import { SidePanel } from "./side.js";
import { ThreadList } from "./threadlist.js";
import { fresh, open, save, setting, state } from "./state.js";
import { openUsage, usageBadge } from "./codexUsage.js";
import { toClaude } from "./codexLink.js";
import { keepFocus, openDashboard, taskDetail, taskInput } from "./codexTasks.js";
import { CodexComposer } from "./codexComposer.js";
import { CodexContext } from "./codexContext.js";
import { CodexSidebar } from "./codexSidebar.js";
import { offered } from "./workerOffer.js";
import { refreshCards } from "./taskCard.js";
import { workshop } from "./codexWorkshop.js";
import { openMemory } from "./memoryView.js";
import { activity as chats, othersSlot, refresh as refreshActivity, repaint, slot } from "./activity.js";

const app = document.getElementById("app");
const root = document.documentElement;
const windowAction = (action) => call("codex.window", { action });
const models = (status) => (status.models ?? []).map((m) => ({ ...m, context: 0, max_output: 0 }));

await connect();
const boot = await call("codex.boot", { view: "codex" });
Object.assign(state, { view: "codex", settings: boot.settings, pad_actions: boot.pad_actions, lists: boot.lists, eye: boot.eye,
  active: new Set(boot.active), codex: boot.state, models: models(boot.state) });
root.dataset.view = "full"; // układ i wysuwanie paneli jak w pełnym oknie Claude

const chat = new Chat(state), composer = new CodexComposer(state), sidebar = new CodexSidebar(), context = new CodexContext(composer);
const editor = workshop(composer);
let columns = null, task = null;

// ---- wątki -----------------------------------------------------------------------
const threads = threadsButton(() => layout.toggleThreads());
const panel = new SidePanel(() => {}, null, CodexComposer);
let lastUsed = composer;
const writer = () => panel.isOpen ? lastUsed : composer;
addEventListener("focusin", (e) => { if (panel.el.contains(e.target)) lastUsed = panel.composer; else if (e.target.closest?.("main")) lastUsed = composer; });
const column = newThreadColumn(ThreadList, { picked: () => layout.dismissFloating(), onheader: () => {} });
const layout = panels({ app, view: "codex", panel, column, buttons: [threads], frame: () => columns, narrow: { sidebar: 700, context: 900 },
  redraw: () => context.draw(), keys: { sidebar: "codex.sidebar", context: "codex.panel", threads: "codex.threads_open" } });

// ---- nagłówek --------------------------------------------------------------------
const titleMark = slot(() => task ? null : chats.chats[state.id]);
const historyButton = iconButton("sidebar", tr("header.history"), layout.togglePanel("sidebar"));
historyButton.classList.add("badged");
historyButton.append(othersSlot());
const dot = h("span.dot");
const title = h("button.title", { type: "button", title: tr("header.chat_options"), onclick: (e) => state.conversation && !task && chatMenu(e.currentTarget, state.conversation) });
const badge = h("button.usage-badge", { type: "button", onclick: () => openUsage(() => state.codex.usage, () => state.conversation?.tokens) });
const counter = h("span.counter", { hidden: true });
const activity = h("button.icon-button.with-counter", { type: "button", title: tr("codex.dashboard"), "aria-label": tr("codex.dashboard"), onclick: () => openDashboard(toClaude) }, icon("activity"), counter);
const pin = iconButton("pin", tr("header.on_top"), act(() => windowAction("pin")));
const dock = iconButton("dock", tr("codex.dock"), act(() => windowAction("dock")));
const header = h("header.bar",
  historyButton,
  h("span.brand", h("img", { src: "co://app/codex.svg", alt: "" }), h("b", "Codex"), dot), title, titleMark, h("span.grow"), badge,
  iconButton("plus", tr("common.new_chat"), act(() => newChat())), activity, threads,
  iconButton("info", tr("memory.title"), act(() => openMemory(task ? null : state.id)), "memory-button"),
  iconButton("panel", tr("common.context"), layout.togglePanel("context")),
  iconButton("shrink", tr("codex.compact"), act(() => windowAction("compact"))), pin, dock,
  iconButton("settings", tr("common.settings"), act(() => call("codex.open_settings"))),
  iconButton("mini", tr("codex.minimize"), act(() => windowAction("minimize"))),
  iconButton("close", tr("common.close"), act(() => windowAction("close"))));

// ---- układ -----------------------------------------------------------------------
const taskBody = h("div.messages");
const taskView = h("section.chat.task-view", { hidden: true }, h("div.scroller", { tabindex: -1 }, taskBody));
const taskFoot = h("div.task-foot", { hidden: true }); // instrukcje dla zadania: poza przewijaniem, jak edytor rozmowy
const main = h("main", chat.el, taskView, taskFoot, composer.el);
const notice = h("div.codex-notice", { hidden: true });
columns = h("div.codex-columns", sidebar.el, layout.divider("sidebar", 1), main, editor.el, layout.divider("context", -1), context.el, panel.el, column.el);
app.replaceChildren(h("div.codex-shell", header, notice, columns));
layout.watchSize(sidebar.el, context.el, panel.el, editor.el);

// ---- rysowanie ------------------------------------------------------------------
function drawMode() {
  root.dataset.mode = composer.mode;
  editor.el.hidden = composer.mode !== "workshop" || !!task;
}

function drawTitle() { title.textContent = task ? "" : state.conversation?.title || tr("common.new_chat"); repaint(); }

function drawStatus() {
  const s = state.codex, i = s.info;
  dot.className = `dot ${s.active ? "on" : "off"}`;
  dot.title = s.active ? tr("codex.connected", { version: i.version }) : tr("codex.unavailable");
  const why = !s.enabled ? tr("codex.disabled") : !i.checked && i.checked !== undefined ? tr("codex.checking") : !i.installed ? tr("codex.err_missing")
    : i.auth !== "ready" ? tr("codex.err_auth") : !i.app_server ? tr("codex.err_no_server") : "";
  notice.hidden = !why;
  notice.replaceChildren(...(why ? [h("p", why), !i.installed && h("p.muted", tr("codex.install_hint")),
    h("div.actions", h("button.button", { type: "button", onclick: act(async () => { state.codex = await call("codex.refresh"); refresh(); }) }, tr("conn.check")),
      h("button.button", { type: "button", onclick: act(() => call("codex.open_settings")) }, tr("common.settings")))].filter(Boolean) : []));
  usageBadge(badge, s.usage);
  const busy = s.running + s.approval;
  counter.hidden = !busy && !s.review;
  counter.textContent = String(busy || s.review);
  counter.classList.toggle("attention", s.approval > 0);
}

/** Stan modułu się zmienił: modele, dostępność, limity. */
function refresh() {
  state.models = models(state.codex);
  drawStatus();
  emit("codex-changed");
}

// ---- zadania --------------------------------------------------------------------
let ticket = 0;
async function openTask(id) {
  const mine = ++ticket;
  const data = await call("codex.task", { id });
  if (mine !== ticket) return;
  const scroller = taskView.firstChild, top = task === id ? scroller.scrollTop : 0;
  task = sidebar.task = id;
  taskBody.replaceChildren(taskDetail(data, (text) => toClaude(text, [])));
  chat.el.hidden = composer.el.hidden = true;
  taskView.hidden = false;
  const box = taskInput(data, "view");
  keepFocus(() => {
    const old = taskFoot.querySelector(".task-composer");
    if (old !== box) { old?.remove(); if (box) taskFoot.prepend(box); }
    if (!taskNext.isConnected) taskFoot.append(taskNext);
  });
  taskFoot.hidden = false;
  scroller.scrollTop = top;
  drawMode(); drawTitle(); sidebar.draw();
}

function closeTask() {
  if (!task) return false;
  ticket++;
  task = sidebar.task = null;
  taskView.hidden = taskFoot.hidden = true;
  taskFoot.replaceChildren();
  chat.el.hidden = composer.el.hidden = false;
  drawMode(); drawTitle(); sidebar.draw();
  refreshCards();
  return true;
}

/** Pole instrukcji otwartego zadania; wtedy to ono, a nie ukryty edytor, przyjmuje „wyślij”. */
const taskBox = () => task ? taskFoot.querySelector(".task-composer") : null;

/** Przełączenie na życzenie (z karty lub widoku zadania): rozmowa zostaje ta sama. */
async function goMode(mode) {
  closeTask();
  composer.setCollapsed(false);
  await composer.setMode(mode);
}

/** Widok zadania nie jest ślepym zaułkiem: stąd wraca się do jego rozmowy (zadanie spoza rozmów dostaje nową). */
async function continueTask(mode) {
  const id = task;
  if (!id) return;
  const cid = await call("codex.task_adopt", { id });
  if (task !== id) return;
  closeTask();
  await (state.id === cid ? state.reload() : open(cid));
  if (mode) await goMode(mode);
  showCard(id);
}

const showCard = (id) => requestAnimationFrame(() => chat.el.querySelector(`.task-card[data-task="${id}"]`)?.scrollIntoView({ block: "nearest" }));

const nextButton = (label, cls, mode) => h("button.button.small", { type: "button", class: cls, onclick: act(() => continueTask(mode)) }, label);
const taskNext = h("div.actions.task-next", nextButton(tr("codex.open_conversation"), "open-conversation", null),
  nextButton(tr("codex.discuss"), "discuss", "chat"), nextButton(tr("codex.continue_worker"), "continue-worker", "worker"));

const loadTasks = act(async () => { sidebar.tasks = (await call("codex.tasks")).tasks; composer.setTasks(sidebar.tasks); await sidebar.draw(); if (task) await openTask(task); });

async function newChat(pending) {
  closeTask();
  await fresh(pending ?? { project_id: sidebar.project });
  composer.focus();
}

async function importDialog() {
  const d = dialog(tr("codex.import"), { wide: true });
  const rows = h("div.stack", h("span.pulse"));
  d.body.append(h("p.muted", tr("codex.import_hint")), rows);
  const items = await call("codex.sessions").catch((error) => { rows.replaceChildren(h("p.problem", error.message)); return null; });
  if (!items) return;
  // Sesja z otwartego projektu trafia do niego.
  rows.replaceChildren(...items.map((s) => h("button.task-row", { type: "button", onclick: act(async () => { const c = await call("codex.import", { thread: s.id, project_id: sidebar.project }); d.close(); closeTask(); await open(c.id); }) },
    h("span.name", s.title), h("span.meta", h("span.grow", `${s.cwd}${s.imported ? ` · ${tr("codex.imported")}` : ""}`)))), ...(items.length ? [] : [h("p.muted", tr("codex.no_sessions"))]));
}

// ---- wygląd i zdarzenia ------------------------------------------------------------
const light = matchMedia("(prefers-color-scheme: light)");
function applySettings() {
  const theme = setting("appearance.theme");
  root.dataset.theme = theme === "system" ? (light.matches ? "light" : "dark") : theme;
  root.dataset.density = boot.game_mode ? "touch" : setting("appearance.density");
  root.classList.toggle("still", !setting("appearance.animations"));
  root.classList.toggle("no-sidebar", !setting("codex.sidebar"));
  root.classList.toggle("no-context", !setting("codex.panel"));
  root.classList.toggle("with-threads", !!setting("codex.threads_open"));
  root.classList.toggle("compact", setting("codex.compact"));
  root.style.fontSize = `${setting("appearance.font_size")}px`;
  root.style.setProperty("--sidebar", `${setting("appearance.sidebar_width")}px`);
  root.style.setProperty("--context", `${setting("appearance.context_width")}px`);
  const docked = setting("codex.docked") && !boot.game_mode;
  pin.classList.toggle("on", setting("codex.always_on_top"));
  pin.hidden = docked;
  dock.classList.toggle("on", docked);
  dock.title = docked ? tr("codex.undock") : tr("codex.dock");
  layout.fitThreads();
  layout.markThreads();
  context.visible && context.draw();
}
light.addEventListener("change", applySettings);

on("settings-ready", () => { applySettings(); refresh(); drawMode(); });
on("codex_state", () => { // `state.codex` ustawił już codexLink.js
  const was = sidebar.wasActive;
  sidebar.wasActive = state.codex.active;
  refresh();
  if (!was && state.codex.active) { emit("lists"); loadTasks(); }
});
on("codex_usage", (u) => usageBadge(badge, u));
on("codex_tasks", (counts) => {
  Object.assign(state.codex, { running: counts.running, queued: counts.queued, approval: counts.approval, review: counts.review, paused: counts.paused });
  drawStatus();
  loadTasks();
});
on("codex_note", (n) => toast(n.text, "info", n.task ? act(() => openTask(n.task)) : undefined));
on("codex-task", (id) => { emit("picked"); act(async () => { await openTask(id); taskBox()?.input.focus(); })(); });
on("codex-import", act(importDialog));
on("codex-mode", () => { drawMode(); chat.draw(); });
on("mode-request", act(async (mode) => { await goMode(mode); composer.focus(); }));
on("task-details", act(async (id) => { emit("picked"); await openTask(id); }));
on("show-card", showCard);
on("worker-accept", act(async ({ pane, message }) => {
  const messages = pane.messages.slice(0, pane.messages.findIndex((m) => m.id === message.id));
  const source = messages.findLast((m) => m.role === "user" && m.kind === "normal");
  if (!source || !pane.id) return;
  const context = await call("codex.handover_context", { id: pane.id, message: source.id });
  closeTask();
  if (pane !== state) panel.dismiss(); // Worker jest trybem głównego edytora; wątek zostaje w historii
  composer.setCollapsed(false);
  await composer.accept({ text: source.text, attachments: source.attachments, context, operation: offered(message.text) ?? "write", source: source.id });
}));
on("chat", ({ changed }) => { if (changed) closeTask(); drawTitle(); drawMode(); editor.sync(); });
on("options", () => { drawTitle(); drawMode(); editor.sync(); if (!state.messages.length) chat.draw(); });
on("lists-ready", () => { if (!state.messages.length) chat.draw(); });
on("picked", () => { root.classList.remove("show-sidebar"); closeTask(); });
on("open-settings", act(() => call("codex.open_settings")));
on("search", () => openSearch(chat));
on("toast", ({ text, kind }) => toast(text, kind));
on("resized", () => { layout.fitThreads(); column.draw(); });
on("shot", (a) => addShot(a, writer(), composer));
on("harvest", (data) => act(() => writer().harvest(data))());
on("look", act(async (a) => { writer().add([a]); writer().focus(); }));
on("drag", ({ on: over }) => root.classList.toggle("dropping", over));
on("shown", () => { if (!topLayer() && !task) writer().focus(); });
on("codex_prefill", act(async (p) => {
  await started;
  if (p.task) return openTask(p.task);
  if (p.open) { closeTask(); return open(p.open); }
  composer.worker = false;
  await newChat({ project_id: p.project_id ?? null, mode: p.kind === "workshop" ? "workshop" : "chat" });
  composer.fill(p.text ?? "", []);
  composer.add(p.attachments ?? []);
  drawMode();
  composer.focus();
}));

const goBack = () => back() || closeTask() || layout.dismissFloating() || panel.dismiss();
addEventListener("keydown", (e) => {
  if (e.key === "Escape") { e.preventDefault(); goBack(); }
  else if (matches(e, "search")) { e.preventDefault(); openSearch(chat); }
  else if (matches(e, "new")) { e.preventDefault(); act(() => newChat({}))(); }
  else if (matches(e, "clipboard")) { e.preventDefault(); act(async () => writer().harvest(await call("clipboard.read")))(); }
  else if (matches(e, "screenshot")) { e.preventDefault(); act(() => writer().shot("region"))(); }
  else if (matches(e, "look")) { e.preventDefault(); call("screen.look"); }
  else if (matches(e, "send") && !e.target.closest?.(".composer, .task-composer, .dialog, .workshop")) { e.preventDefault(); if (taskBox()) taskBox().submit(); else act(() => writer().submit())(); }
});
setup({
  keyboard: () => setting("gamepad.auto_keyboard") && call("keyboard.show"),
  back: () => { if (goBack()) return; if (root.classList.contains("show-sidebar")) root.classList.remove("show-sidebar"); else windowAction("close"); },
  send: act(() => taskBox() ? taskBox().submit() : writer().submit()), stop: act(() => writer().pane.busy() && writer().stop()), new: act(() => newChat({})),
  screenshot: act(() => writer().shot("region")), look: () => call("screen.look"), sidebar: () => layout.togglePanel("sidebar")(), context: () => layout.togglePanel("context")(),
  settings: () => call("codex.open_settings"), prev_chat: act(() => sidebar.step(-1)), next_chat: act(() => sidebar.step(1)),
  compose: () => { writer().focus(); if (setting("gamepad.auto_keyboard")) call("keyboard.show"); },
});

sidebar.wasActive = state.codex.active;
applySettings();
drawStatus();
sidebar.draw();
const started = (async () => {
  await loadTasks();
  try { await (boot.current ? open(boot.current) : fresh()); } catch { await fresh(); }
})();
await started;
drawMode();
composer.focus();
root.classList.add("ready");
await call("window.action", { view: "codex", action: "ready" });
refreshActivity();
