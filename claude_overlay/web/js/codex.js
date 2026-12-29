// Okno Codexa: historia, rozmowa, Prompt Workshop i zadania. Stan trzyma backend, więc przypięcie nic nie gubi.
import { locale, tr } from "./i18n.js";
import { act, ask, debounce, dialog, h, icon, iconButton, menu, toast, topLayer } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { matches } from "./keys.js";
import { render } from "./markdown.js";
import { back, setup } from "./nav.js";
import { call, connect, on } from "./rpc.js";
import { state as shared } from "./state.js";
import { openUsage, usageBadge } from "./codexUsage.js";
import { selected } from "./codexLink.js";
import { opList, openDashboard, stageText, taskDetail, taskForm, taskRow, KINDS, OPERATIONS } from "./codexTasks.js";

const app = document.getElementById("app");
const root = document.documentElement;
await connect();
const boot = await call("codex.boot", { view: "codex" });
Object.assign(shared, { settings: boot.settings, pad_actions: boot.pad_actions });
const setting = (key) => shared.settings[key];
const save = (values) => call("settings.set", { values });

const S = { status: boot.state, projects: boot.projects, chats: boot.chats, tasks: [], id: null, chat: null, messages: [], busy: false, mode: setting("codex.mode"),
  task: null, attachments: [], stages: new Map(), editing: null, docked: boot.docked, search: "" };

// ---- nagłówek ------------------------------------------------------------------
const dot = h("span.dot");
const title = h("button.title", { type: "button", onclick: (e) => S.chat && chatMenu(e.currentTarget, S.chat) });
const modelButton = h("button.model", { type: "button", title: tr("composer.model_effort"), onclick: (e) => modelMenu(e.currentTarget) });
const badge = h("button.usage-badge", { type: "button", onclick: () => openUsage(() => S.status.usage, () => S.chat?.tokens) });
const counter = h("span.counter", { hidden: true });
const activity = h("button.icon-button.with-counter", { type: "button", title: tr("codex.dashboard"), "aria-label": tr("codex.dashboard"), onclick: () => openDashboard(toClaude) }, icon("activity"), counter);
const pin = iconButton("pin", tr("header.on_top"), act(() => call("codex.window", { action: "pin" })));
const dock = iconButton("dock", tr("codex.dock"), act(() => call("codex.window", { action: "dock" })));
const header = h("header.bar",
  iconButton("sidebar", tr("header.history"), act(() => save({ "codex.sidebar": !setting("codex.sidebar") }))),
  h("span.brand", h("img", { src: "co://app/codex.svg", alt: "" }), h("b", "Codex"), dot), title, h("span.grow"), modelButton, badge,
  iconButton("plus", tr("common.new_chat"), act(() => fresh())), activity,
  iconButton("shrink", tr("codex.compact"), act(() => call("codex.window", { action: "compact" }))), pin, dock,
  iconButton("settings", tr("common.settings"), act(() => call("codex.open_settings"))),
  iconButton("mini", tr("codex.minimize"), act(() => call("codex.window", { action: "minimize" }))),
  iconButton("close", tr("common.close"), act(() => call("codex.window", { action: "close" }))));

// ---- lewy panel -----------------------------------------------------------------
const search = h("input", { type: "search", placeholder: tr("common.search_history"), "aria-label": tr("common.search_history"), oninput: debounce(() => { S.search = search.value; loadChats(); }, 200) });
const list = h("div.history");
const aside = h("aside.sidebar", h("div.sidebar-top", search), list,
  h("div.sidebar-bottom", h("button.ghost", { type: "button", onclick: act(() => importDialog()) }, icon("download"), tr("codex.import"))));

// ---- środek ---------------------------------------------------------------------
const messages = h("div.messages");
const scroller = h("div.scroller", { tabindex: -1, onscroll: () => { follow = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 48; } }, messages);
let follow = true;
const nodes = new Map();
const toBottom = () => { if (follow) scroller.scrollTop = scroller.scrollHeight; };
new ResizeObserver(toBottom).observe(messages);

const input = h("textarea", { rows: 1, "aria-label": tr("composer.message"), spellcheck: "false" });
const tray = h("div.attachments");
const banner = h("div.banner", { hidden: true }, icon("edit"), h("span.grow", tr("composer.editing")), h("button.button.small", { type: "button", onclick: () => cancelEdit() }, tr("common.cancel")));
const sendButton = h("button.send", { type: "button", onclick: act(() => S.busy ? call("codex.stop", { id: S.id }) : submit()) });
const modes = h("div.tabs.modes", { role: "tablist" });
const operation = h("select", { "aria-label": tr("codex.operation") }, OPERATIONS.map((o) => h("option", { value: o }, tr(`operation.${o}`))));
const kind = h("select", { "aria-label": tr("codex.kind") }, KINDS.map((k) => h("option", { value: k }, tr(`kind.${k}`))));
const folder = h("button.button.small.folder", { type: "button", title: tr("codex.folder_hint"), onclick: act(async () => { await ensure(); await call("codex.pick_folder", { id: S.id }); }) });
const workerBar = h("div.worker-bar", kind, operation, h("button.button.small", { type: "button", onclick: () => taskForm({ goal: input.value, operation: operation.value, kind: kind.value, project_id: S.chat?.project_id }) }, tr("codex.details")));
const composerBody = h("div.composer-body", banner, tray, workerBar, input,
  h("div.composer-bar",
    iconButton("clip", tr("common.add_files"), act(() => pick())),
    iconButton("camera", tr("pad.screenshot"), (e) => menu(e.currentTarget, [
      { icon: "camera", label: tr("composer.region"), run: () => call("codex.shot", { mode: "region" }) },
      { icon: "expand", label: tr("composer.screen"), run: () => call("codex.shot", { mode: "screen" }) },
      { icon: "panel", label: tr("composer.all_screens"), run: () => call("codex.shot", { mode: "all" }) }])),
    iconButton("paste", tr("composer.paste"), act(async () => harvest(await call("clipboard.read")))),
    iconButton("keyboard", tr("composer.keyboard"), act(async () => { input.focus(); if (!await call("keyboard.show")) toast(tr("composer.keyboard_needs_steam"), "error"); })),
    folder, h("span.grow"),
    h("button.button.small", { type: "button", onclick: act(() => toClaude(input.value, S.attachments.map((a) => a.id))) }, tr("codex.send_to_claude")),
    h("button.button.small", { type: "button", onclick: act(() => setMode("workshop")) }, "Prompt Workshop"),
    sendButton));
const collapse = iconButton("down", tr("codex.collapse"), () => { composer.classList.toggle("collapsed"); }, "collapse");
const composer = h("form.composer", { onsubmit: (e) => e.preventDefault() }, h("div.composer-head", modes, h("span.grow"), collapse), composerBody);
const center = h("section.chat", scroller);

// ---- Prompt Workshop: edytor gotowego promptu --------------------------------------
const prompt = h("textarea.prompt-editor", { "aria-label": tr("codex.final_prompt"), placeholder: tr("codex.prompt_placeholder"), spellcheck: "false" });
const savePrompt = debounce(() => S.id && call("codex.prompt_save", { id: S.id, text: prompt.value }).catch(() => {}), 500);
prompt.addEventListener("input", savePrompt);
const promptButton = (label, run, cls = "") => h("button.button.small", { type: "button", class: cls, onclick: act(async () => {
  if (!prompt.value.trim()) return toast(tr("codex.empty_prompt"), "error");
  await run();
}) }, label);
const refine = (action) => async () => { await ensure(); await call("codex.refine", { id: S.id, action, prompt: prompt.value }); };
const handPrompt = (options) => async () => { await ensure(); await call("codex.version_add", { id: S.id, text: prompt.value }); await toClaude(prompt.value, [], options); };
const workshop = h("aside.workshop",
  h("div.composer-head", h("b.grow", tr("codex.final_prompt")), iconButton("close", tr("common.close"), () => setMode("chat"))),
  prompt,
  h("div.actions",
    promptButton("Copy Prompt", async () => { await call("clipboard.write", { text: prompt.value }); toast(tr("common.copied")); }),
    promptButton("Improve Prompt", refine("improve")), promptButton("Shorten Prompt", refine("shorten")), promptButton("Expand Prompt", refine("expand"))),
  h("div.actions",
    promptButton("Send to Claude", handPrompt({}), "primary"), promptButton("Send to Claude — New Session", handPrompt({ new_session: true })),
    promptButton(tr("codex.run_now"), async () => { if (await ask(tr("codex.run_now"), { text: tr("codex.run_now_text"), ok: tr("codex.run_now") })) await handPrompt({ new_session: true, run: true })(); })),
  h("div.actions",
    promptButton("Save as Template", async () => { const name = await ask("Save as Template", { value: S.chat?.title ?? "", ok: tr("common.save") }); if (name) { await call("codex.template_save", { title: name, text: prompt.value }); toast(tr("codex.template_saved")); } }),
    h("button.button.small", { type: "button", onclick: act((e) => templateMenu(e.target)) }, tr("codex.templates")),
    h("button.button.small", { type: "button", onclick: act(() => versions()) }, tr("codex.versions"))));

async function templateMenu(anchor) {
  const items = await call("codex.templates");
  if (!items.length) return toast(tr("codex.no_templates"));
  menu(anchor, [...items.map((t) => ({ label: t.title, run: () => { prompt.value = t.text; savePrompt(); } })), "-",
    ...items.map((t) => ({ label: tr("codex.delete_template", { name: t.title }), danger: true, run: () => call("codex.prompt_delete", { id: t.id }) }))]);
}

/** Różnice linia po linii (najdłuższy wspólny podciąg). */
function lineDiff(before, after) {
  const a = before.split("\n"), b = after.split("\n");
  const table = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--) table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
  const out = [];
  for (let i = 0, j = 0; i < a.length || j < b.length;) {
    if (i < a.length && j < b.length && a[i] === b[j]) { out.push(["", `  ${a[i]}`]); i++; j++; }
    else if (j < b.length && (i === a.length || table[i][j + 1] >= table[i + 1][j])) out.push(["add", `+ ${b[j++]}`]);
    else out.push(["del", `- ${a[i++]}`]);
  }
  return out;
}

async function versions() {
  if (!S.id) return toast(tr("codex.no_versions"));
  const items = await call("codex.versions", { id: S.id });
  if (!items.length) return toast(tr("codex.no_versions"));
  const d = dialog(tr("codex.versions"), { wide: true });
  const view = h("pre.diff", { tabindex: 0 });
  const show = (v) => view.replaceChildren(...lineDiff(v.text.slice(0, 40000), prompt.value.slice(0, 40000)).map(([cls, line]) => h("span", { class: cls }, `${line}\n`)));
  d.body.append(h("p.muted", tr("codex.compare_hint")), h("div.actions.versions", items.map((v, i) => h("button.button.small", { type: "button", onclick: () => show(v) },
    `${items.length - i} · ${new Date(v.created_at * 1000).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })}`))), view,
  h("div.actions", h("button.button", { type: "button", onclick: () => { const v = items.find((x) => view.dataset.id === x.id); if (v) { prompt.value = v.text; savePrompt(); d.close(); } } }, tr("codex.restore_version"))));
  const pickVersion = (v) => { view.dataset.id = v.id; show(v); };
  d.body.querySelectorAll(".versions button").forEach((el, i) => el.addEventListener("click", () => pickVersion(items[i])));
  pickVersion(items[0]);
}

const main = h("main", center, composer);
const notice = h("div.codex-notice", { hidden: true });
app.replaceChildren(h("div.codex-shell", header, notice, h("div.codex-columns", aside, main, workshop)));

// ---- rysowanie -------------------------------------------------------------------
const current = () => S.status.models.find((m) => m.id === (S.chat?.model || setting("codex.model"))) ?? S.status.models.find((m) => m.default);

function drawStatus() {
  const s = S.status, i = s.info;
  dot.className = `dot ${s.active ? "on" : "off"}`;
  dot.title = s.active ? tr("codex.connected", { version: i.version }) : tr("codex.unavailable");
  const why = !s.enabled ? tr("codex.disabled") : !i.checked && i.checked !== undefined ? tr("codex.checking") : !i.installed ? tr("codex.err_missing")
    : i.auth !== "ready" ? tr("codex.err_auth") : !i.app_server ? tr("codex.err_no_server") : "";
  notice.hidden = !why;
  notice.replaceChildren(...(why ? [h("p", why), !i.installed && h("p.muted", tr("codex.install_hint")),
    h("div.actions", h("button.button", { type: "button", onclick: act(async () => { S.status = await call("codex.refresh"); drawAll(); }) }, tr("conn.check")),
      h("button.button", { type: "button", onclick: act(() => call("codex.open_settings")) }, tr("common.settings")))].filter(Boolean) : []));
  const model = current(), effort = S.chat?.effort || setting("codex.effort") || model?.default_effort;
  modelButton.textContent = model ? `${model.name}${effort ? ` · ${effort}` : ""}` : tr("codex.na");
  usageBadge(badge, s.usage);
  const busy = s.running + s.approval;
  counter.hidden = !busy && !s.review;
  counter.textContent = String(busy || s.review);
  counter.classList.toggle("attention", s.approval > 0);
  drawButtons();
}

function drawModes() {
  modes.replaceChildren(...[["chat", "Chat"], ["workshop", "Prompt Workshop"], ["worker", "Worker"]].map(([id, label]) =>
    h("button.tab", { type: "button", role: "tab", "aria-selected": String(S.mode === id), onclick: act(() => setMode(id)) }, label)));
  workshop.hidden = S.mode !== "workshop";
  workerBar.hidden = S.mode !== "worker";
  input.placeholder = tr(`codex.placeholder_${S.mode}`);
  root.dataset.mode = S.mode;
}

async function setMode(mode) {
  if (S.task) await fresh();
  S.mode = mode;
  if (S.id && mode !== "worker" && S.chat.kind !== mode) await call("codex.update", { id: S.id, changes: { kind: mode } });
  drawModes();
  drawButtons();
  input.focus();
}

function drawButtons() {
  sendButton.replaceChildren(icon(S.busy ? "stop" : "send"));
  sendButton.title = S.busy ? tr("composer.stop") : tr("composer.send");
  sendButton.setAttribute("aria-label", sendButton.title);
  sendButton.classList.toggle("stop", S.busy);
  sendButton.disabled = !S.status.active || !S.busy && !input.value.trim() && !S.attachments.length;
  folder.replaceChildren(icon("folder"), h("span", S.chat?.cwd ? S.chat.cwd.split("/").pop() : tr("codex.folder")));
  folder.title = S.chat?.cwd || tr("codex.folder_hint");
  title.textContent = S.task ? "" : S.chat?.title || tr("common.new_chat");
  composer.hidden = !!S.task;
}

function drawList() {
  const row = (c) => h("div.row-wrap", { class: c.id === S.id && !S.task ? "current" : "" },
    h("button.row.chat", { type: "button", onclick: act(() => open(c.id)) }, h("span.name", c.title || tr("common.new_chat")),
      h("span.meta", c.kind === "workshop" ? h("span", "Workshop") : null, c.active ? h("span.busy", tr("thread.writing")) : h("span", new Date(c.updated_at * 1000).toLocaleDateString(locale)))),
    iconButton("more", tr("common.more"), (e) => chatMenu(e.currentTarget, c)));
  const group = (label, rows) => rows.length ? [h("h3", label), ...rows] : [];
  const pinned = S.chats.filter((c) => c.pinned), rest = S.chats.filter((c) => !c.pinned);
  const taskButton = (t) => taskRow(t, act(() => openTask(t.id)), S.task === t.id);
  const live = S.tasks.filter((t) => ["running", "approval"].includes(t.status)), from = S.tasks.filter((t) => t.source === "claude" && !live.includes(t)).slice(0, 15);
  const mine = S.tasks.filter((t) => t.source !== "claude" && !live.includes(t)).slice(0, 10);
  list.replaceChildren(...group(tr("codex.pinned"), pinned.map(row)), ...group(tr("codex.active_sessions"), live.map(taskButton)),
    ...group(tr("codex.from_claude_list"), from.map(taskButton)), ...group(tr("codex.my_tasks"), mine.map(taskButton)),
    ...group(tr("codex.chats"), rest.map(row)));
}

function chatMenu(anchor, c) {
  menu(anchor, [
    { icon: "pin", label: c.pinned ? tr("codex.unpin") : tr("codex.pin"), run: () => call("codex.update", { id: c.id, changes: { pinned: !c.pinned } }) },
    { icon: "edit", label: tr("codex.rename"), run: async () => { const name = await ask(tr("codex.rename"), { value: c.title, ok: tr("common.save") }); if (name) await call("codex.update", { id: c.id, changes: { title: name } }); } },
    ...S.projects.map((p) => ({ icon: "project", label: p.name, checked: c.project_id === p.id, run: () => call("codex.update", { id: c.id, changes: { project_id: c.project_id === p.id ? null : p.id } }) })),
    { icon: "trash", label: tr("common.delete"), danger: true, run: async () => { if (await ask(tr("common.delete"), { text: tr("codex.delete_chat", { title: c.title }), ok: tr("common.delete"), danger: true })) await call("codex.delete", { id: c.id }); } },
  ]);
}

function modelMenu(anchor) {
  const model = current();
  const change = async (changes) => { await ensure(); await call("codex.update", { id: S.id, changes }); };
  menu(anchor, [
    ...S.status.models.map((m) => ({ label: m.name, checked: m.id === model?.id, run: () => change({ model: m.id }) })), "-",
    ...(model?.efforts ?? []).map((e) => ({ label: tr("composer.effort", { name: e }), checked: e === (S.chat?.effort || setting("codex.effort") || model.default_effort), run: () => change({ effort: e }) })),
  ]);
}

function messageNode(m) {
  const node = { body: h("div.markdown"), thought: h("pre.sent"), ops: h("div.ops"), status: h("div.status"), tools: h("footer.tools"), files: h("div.attachments"), text: null, signature: "" };
  node.think = h("details.thinking", h("summary", icon("right"), tr("codex.reasoning")), node.thought);
  node.el = h("article.message", { "data-id": m.id, class: m.role, tabindex: 0, "aria-label": m.role === "user" ? tr("chat.your_message") : tr("codex.reply") }, node.think, node.ops, node.files, node.body, node.status, node.tools);
  return node;
}

function update(node, m, last) {
  if (node.text !== m.text) {
    node.text = m.text;
    if (m.role === "user") node.body.textContent = m.text;
    else render(node.body, m.text);
  }
  node.thought.textContent = m.thinking;
  node.think.hidden = !m.thinking;
  const stage = S.stages.get(m.id) ?? "";
  const signature = JSON.stringify([m.status, m.error, m.ops, stage, last, S.busy, m.attachments.length, !!m.text]);
  if (signature === node.signature) return;
  node.signature = signature;
  node.el.classList.toggle("streaming", m.status === "streaming");
  const open = [...node.ops.children].map((el) => el.open);
  node.ops.replaceChildren(...opList(m.ops));
  open.forEach((value, i) => { if (node.ops.children[i]) node.ops.children[i].open = value; });
  node.files.replaceChildren(...m.attachments.map((a) => attachmentCard(a)));
  const status = [];
  if (m.status === "streaming") { if (!m.text || stage.startsWith("op:")) status.push(h("span.pulse"), h("span.activity", stageText(stage || "wait"))); }
  else if (m.error) status.push(h("div.problem", { role: "alert" }, icon("info"), h("div", m.error.message)));
  else if (m.status === "stopped") status.push(tr("chat.stopped"));
  else if (m.status === "interrupted") status.push(tr("chat.interrupted"));
  node.status.replaceChildren(...status);
  node.status.hidden = !status.length;
  const tools = [];
  if (m.status !== "streaming") {
    tools.push(iconButton("copy", tr("common.copy"), act(async () => { await call("clipboard.write", { text: m.text }); toast(tr("common.copied")); })));
    if (m.role === "user") tools.push(iconButton("edit", tr("common.edit"), () => startEdit(m)));
    else {
      if (last) tools.push(iconButton("retry", tr("chat.retry"), act(() => call("codex.retry", { id: S.id }))));
      // Zaznaczony kawałek odpowiedzi idzie zamiast całości.
      if (m.text) tools.push(h("button.button.small", { type: "button", onmousedown: (e) => e.preventDefault(), onclick: act(() => toClaude(selected(m.id) || m.text, [])) }, tr("codex.send_to_claude")));
    }
  }
  node.tools.replaceChildren(...tools);
}

function drawMessages() {
  if (S.task) return;
  if (!S.messages.length) {
    nodes.clear();
    messages.replaceChildren(h("div.empty", h("img", { src: "co://app/codex.svg", alt: "" }), h("h1", "Codex"), h("p", tr(`codex.intro_${S.mode}`))));
    return;
  }
  messages.querySelector(".empty, .task-detail")?.remove();
  const keep = new Set(S.messages.map((m) => m.id));
  for (const [id, node] of nodes) if (!keep.has(id)) { node.el.remove(); nodes.delete(id); }
  S.messages.forEach((m, i) => {
    let node = nodes.get(m.id);
    if (!node) nodes.set(m.id, node = messageNode(m));
    update(node, m, i === S.messages.length - 1);
    if (messages.children[i] !== node.el) messages.insertBefore(node.el, messages.children[i] ?? null);
  });
  toBottom();
}

function drawAll() { drawModes(); drawStatus(); drawList(); drawMessages(); }

// ---- rozmowy i zadania ------------------------------------------------------------
const loadChats = act(async () => { S.chats = await call("codex.chats", { query: S.search }); drawList(); });
const loadTasks = act(async () => { S.tasks = (await call("codex.tasks")).tasks; drawList(); if (S.task) await openTask(S.task); });
let ticket = 0;

function apply(data, keepInput = false) {
  const changed = S.id !== data.chat.id || S.task;
  S.task = null;
  S.id = data.chat.id;
  S.chat = data.chat;
  S.messages = data.messages;
  S.busy = data.busy;
  if (changed) {
    nodes.clear();
    messages.replaceChildren();
    follow = true;
    S.mode = data.chat.kind === "workshop" ? "workshop" : S.mode === "worker" ? "worker" : "chat";
    if (!keepInput) { input.value = data.draft.text; S.attachments = data.draft.attachments; }
    cancelEdit(false);
    drawTray();
  }
  if (document.activeElement !== prompt) prompt.value = data.chat.prompt;
  drawAll();
}

async function open(id) {
  const mine = ++ticket;
  saveDraft.flush();
  const data = await call("codex.open", { id });
  if (mine === ticket) apply(data);
}

async function fresh() {
  ticket++;
  saveDraft.flush();
  S.task = null; S.id = null; S.chat = null; S.messages = []; S.busy = false; S.attachments = [];
  input.value = ""; prompt.value = "";
  nodes.clear(); messages.replaceChildren();
  cancelEdit(false);
  drawTray(); drawAll();
  input.focus();
}

/** Rozmowa powstaje w bazie dopiero, gdy jest potrzebna. */
async function ensure() {
  if (S.id) return;
  ticket++;
  apply(await call("codex.new", { kind: S.mode === "workshop" ? "workshop" : "chat" }), true);
}

async function openTask(id) {
  const mine = ++ticket;
  const t = await call("codex.task", { id });
  if (mine !== ticket) return;
  const scroll = S.task === id ? scroller.scrollTop : 0;
  S.task = id;
  nodes.clear();
  follow = false;
  messages.replaceChildren(taskDetail(t, (text) => toClaude(text, [])));
  scroller.scrollTop = scroll;
  drawButtons();
  drawList();
}

// ---- edytor ---------------------------------------------------------------------
const saveDraft = debounce(() => { if (S.id && !S.editing) call("codex.draft", { id: S.id, text: input.value, attachments: S.attachments.map((a) => a.id) }).catch(() => {}); }, 400);
function resize() { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, Math.max(120, innerHeight * 0.35))}px`; }
function drawTray() {
  tray.replaceChildren(...S.attachments.map((a, i) => attachmentCard(a, () => { S.attachments.splice(i, 1); drawTray(); drawButtons(); saveDraft(); })));
  tray.hidden = !S.attachments.length;
}
function add(items) {
  const pdf = items.filter((a) => a.kind === "pdf");
  if (pdf.length) toast(tr("codex.no_pdf"), "error");
  S.attachments.push(...items.filter((a) => a.kind !== "pdf"));
  if (current() && !current().images && S.attachments.some((a) => a.kind === "image")) toast(tr("composer.no_images"), "error");
  drawTray(); drawButtons(); saveDraft();
}
async function receive(promise) {
  const { attachments, errors } = await promise;
  add(attachments);
  errors.forEach((e) => toast(e, "error"));
}
async function pick() {
  const { token, count } = await call("files.pick");
  if (count) { await ensure(); await receive(call("files.add", { token })); }
  input.focus();
}
async function harvest({ text, token }) {
  if (text) { input.focus(); if (!document.execCommand("insertText", false, text)) input.value += text; input.dispatchEvent(new Event("input")); }
  if (token) { await ensure(); await receive(call("clipboard.add", { token })); }
  if (!text && !token) toast(tr("composer.clipboard_empty"));
}
function startEdit(m) {
  S.editing = m.id;
  banner.hidden = false;
  input.value = m.text; S.attachments = [...m.attachments];
  drawTray(); resize(); drawButtons(); input.focus();
}
function cancelEdit(clear = true) {
  if (clear && S.editing) { input.value = ""; S.attachments = []; drawTray(); }
  S.editing = null;
  banner.hidden = true;
}
let sending = false;
async function submit() {
  const text = input.value, ids = S.attachments.map((a) => a.id);
  if (sending || S.busy || !text.trim() && !ids.length) return;
  sending = true;
  try {
    if (S.mode === "worker") {
      if (ids.length) return toast(tr("codex.no_task_files"), "error");
      await call("codex.task_create", { spec: { goal: text, operation: operation.value, kind: kind.value }, project_id: S.chat?.project_id ?? null,
        folder: "" });
      input.value = "";
      toast(tr("codex.task_added"));
    } else {
      await ensure();
      if (S.editing) await call("codex.edit", { id: S.id, message: S.editing, text, attachments: ids });
      else await call("codex.send", { id: S.id, text, attachments: ids });
      cancelEdit(false);
      input.value = ""; S.attachments = [];
      drawTray();
      follow = true;
    }
  } finally { sending = false; resize(); drawButtons(); }
}
input.addEventListener("input", () => { resize(); drawButtons(); saveDraft(); });
input.addEventListener("paste", (e) => { e.preventDefault(); act(async () => harvest(await call("clipboard.read")))(); });
input.addEventListener("keydown", (e) => {
  if (e.isComposing) return;
  if (matches(e, "send") || e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.altKey && setting("composer.enter_sends")) { e.preventDefault(); act(submit)(); }
});

/** Domyślnie tekst trafia tylko do edytora Claude; `run` wysyła od razu. */
async function toClaude(text, attachments = [], options = {}) {
  if (!text.trim() && !attachments.length) return toast(tr("common.empty_message"), "error");
  await call("codex.to_claude", { text, attachments, ...options });
}

async function importDialog() {
  const d = dialog(tr("codex.import"), { wide: true });
  const rows = h("div.stack", h("span.pulse"));
  d.body.append(h("p.muted", tr("codex.import_hint")), rows);
  const items = await call("codex.sessions").catch((error) => { rows.replaceChildren(h("p.problem", error.message)); return null; });
  if (!items) return;
  rows.replaceChildren(...items.map((s) => h("button.task-row", { type: "button", onclick: act(async () => { const data = await call("codex.import", { thread: s.id }); d.close(); apply(data); }) },
    h("span.name", s.title), h("span.meta", h("span.grow", `${s.cwd}${s.imported ? ` · ${tr("codex.imported")}` : ""}`)))), ...(items.length ? [] : [h("p.muted", tr("codex.no_sessions"))]));
}

// ---- wygląd i zdarzenia -------------------------------------------------------------
const light = matchMedia("(prefers-color-scheme: light)");
function applySettings() {
  const theme = setting("appearance.theme");
  root.dataset.theme = theme === "system" ? (light.matches ? "light" : "dark") : theme;
  root.dataset.density = boot.game_mode ? "touch" : setting("appearance.density");
  root.classList.toggle("still", !setting("appearance.animations"));
  root.classList.toggle("no-sidebar", !setting("codex.sidebar"));
  root.classList.toggle("compact", setting("codex.compact"));
  root.style.fontSize = `${setting("appearance.font_size")}px`;
  S.docked = setting("codex.docked") && !boot.game_mode;
  pin.classList.toggle("on", setting("codex.always_on_top"));
  pin.hidden = S.docked;
  dock.classList.toggle("on", S.docked);
  dock.title = S.docked ? tr("codex.undock") : tr("codex.dock");
}
light.addEventListener("change", applySettings);
on("settings", () => { applySettings(); drawStatus(); });
on("codex_state", (s) => { const was = S.status.active; S.status = s; drawStatus(); if (!was && s.active) { loadChats(); loadTasks(); } });
on("codex_usage", (u) => { S.status.usage = u; usageBadge(badge, u); });
on("codex_stream", (d) => {
  if (d.chat !== S.id || S.task) return;
  const m = S.messages.find((x) => x.id === d.message);
  if (!m) return;
  Object.assign(m, { text: d.text, thinking: d.thinking, ops: d.ops });
  if (d.tokens) S.chat.tokens = d.tokens;
  S.stages.set(m.id, d.stage);
  drawMessages();
});
const reload = act(async () => { if (S.id && !S.task) { const mine = ++ticket; const data = await call("codex.open", { id: S.id }); if (mine === ticket) apply(data, true); } });
on("codex_chat", (d) => { if (d.chat === S.id) reload(); });
on("codex_lists", () => loadChats());
on("codex_deleted", (d) => { if (d.chat === S.id) fresh(); });
on("codex_tasks", (counts) => {
  Object.assign(S.status, { running: counts.running, queued: counts.queued, approval: counts.approval, review: counts.review, paused: counts.paused });
  drawStatus();
  loadTasks();
});
on("codex_note", (n) => toast(n.text, "info", n.task ? act(() => openTask(n.task)) : undefined));
on("toast", ({ text, kind: level }) => toast(text, level));
on("harvest", (data) => act(harvest)(data));
on("shot", act(async (a) => { await ensure(); add([a]); }));
on("drag", ({ on: over }) => root.classList.toggle("dropping", over));
on("shown", () => { if (!topLayer() && !composer.hidden) input.focus(); });
on("codex_prefill", act(async (p) => {
  if (p.task) return openTask(p.task);
  await fresh();
  S.mode = p.kind === "workshop" ? "workshop" : "chat";
  apply(await call("codex.new", { kind: S.mode, project_id: p.project_id ?? null }), true);
  input.value = p.text;
  add(p.attachments ?? []);
  resize(); drawAll(); input.focus();
}));

const goBack = () => back() || (S.task ? (fresh(), true) : S.editing ? (cancelEdit(), true) : false);
addEventListener("keydown", (e) => {
  if (e.key === "Escape") { e.preventDefault(); goBack(); }
  else if (matches(e, "new")) { e.preventDefault(); act(fresh)(); }
  else if (matches(e, "search")) { e.preventDefault(); search.focus(); }
  else if (matches(e, "clipboard")) { e.preventDefault(); act(async () => harvest(await call("clipboard.read")))(); }
  else if (matches(e, "screenshot")) { e.preventDefault(); call("codex.shot", { mode: "region" }); }
});
setup({
  keyboard: () => setting("gamepad.auto_keyboard") && call("keyboard.show"), back: () => { if (!goBack()) call("codex.window", { action: "close" }); },
  send: act(submit), stop: act(() => S.busy && call("codex.stop", { id: S.id })), new: act(fresh), screenshot: act(() => call("codex.shot", { mode: "region" })),
  look: () => {}, sidebar: () => save({ "codex.sidebar": !setting("codex.sidebar") }), context: () => openDashboard(toClaude), settings: () => call("codex.open_settings"),
  prev_chat: act(() => step(-1)), next_chat: act(() => step(1)), compose: () => input.focus(),
});
function step(delta) {
  if (!S.chats.length) return;
  const at = S.chats.findIndex((c) => c.id === S.id);
  return open(S.chats[Math.max(0, Math.min(S.chats.length - 1, at < 0 ? 0 : at + delta))].id);
}

applySettings();
drawAll();
await loadTasks();
if (S.chats.length) await open(S.chats[0].id).catch(() => fresh());
input.focus();
root.classList.add("ready");
await call("window.action", { view: "codex", action: "ready" });
