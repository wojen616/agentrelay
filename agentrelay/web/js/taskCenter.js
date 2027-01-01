// Task Center: wszystkie zlecenia obok rozmowy — filtry, wyszukiwanie, szczegóły, logi, wyniki i działania.
import { locale, tr } from "./i18n.js";
import { act, debounce, h, icon, iconButton } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { approval, consent, instructions, keepFocus, opList, opinionForm, statusLine, taskForm, taskInput } from "./codexTasks.js";
import { actions, gallery, question, report } from "./results.js";
import { directory, loadDirectory, providerColor, providerName } from "./providers.js";
import { OPEN_STATUSES } from "./modes.js";
import { state } from "./state.js";

const FILTERS = ["all", "active", "waiting", "attention", "completed", "failed"];
const view = { filter: "all", project: "", provider: "", query: "", open: null };
let panel = null, list, detail, tabs, projects, providers, total, search, ticket = 0;
const time = (t) => new Date(t * 1000).toLocaleString(locale, { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });

const options = (select, values, current) => {
  select.replaceChildren(...values.map(([value, label]) => h("option", { value }, label)));
  select.value = current;
};

function row(t) {
  return h("button.task-row", { type: "button", "data-task": t.id, class: `${t.status}${view.open === t.id ? " current" : ""}${t.seen ? "" : " unread"}`, style: { "--provider": providerColor(t.provider) },
    onclick: act(async () => { view.open = view.open === t.id ? null : t.id; await draw(); }) },
    h("span.name", t.title),
    h("span.meta", h("span.status-dot"), h("span.grow", `${providerName(t.provider)} · ${statusLine(t)}`), h("small", time(t.created_at))),
    t.summary && h("span.meta.summary", t.summary));
}

const section = (title, body, open = false) => h("details.thinking", { open }, h("summary", icon("right"), title), body);

async function detailView(id) {
  const t = await call("codex.task", { id }).catch(() => null);
  if (!t) return null;
  const events = await call("tasks.events", { id });
  if (!t.seen && !OPEN_STATUSES.includes(t.status)) call("tasks.seen", { id });
  const log = h("ol.events", events.map((e) => h("li", h("small", time(e.at)), h("span", [tr(`event.${e.kind.replace(".", "_")}`), e.data.text, e.data.name, e.data.stage, e.data.error].filter(Boolean).join(" · ")))));
  return h("div.task-detail", { "data-task": t.id },
    h("h3", t.title),
    h("p.muted", `${providerName(t.provider)}${t.model ? ` · ${t.model}` : ""} · ${tr(`role.${t.role}`)} · ${tr(`operation.${t.operation}`)} · ID ${t.id}`),
    h("p", statusLine(t), t.outcome && t.status === "completed" ? ` · ${tr(`result.outcome_${t.outcome}`)}` : ""),
    t.cwd && h("p.muted", t.cwd),
    consent(t), approval(t), question(t), instructions(t),
    t.error && h("p.problem", { role: "alert" }, t.error.message),
    t.result?.summary && h("p.summary", t.result.summary),
    gallery(t), report(t),
    OPEN_STATUSES.includes(t.status) && !["input", "paused"].includes(t.status) ? taskInput(t, "center") : null,
    h("div.actions", ...actions(t),
      t.output?.text && h("button.button.small", { type: "button", onclick: act(() => call("clipboard.write", { text: t.output.text })) }, tr("common.copy"))),
    section(tr("center.history", { count: events.length }), log),
    t.output?.ops?.length ? section(tr("codex.operations", { count: t.output.ops.length }), h("div.ops", opList(t.output.ops))) : null,
    t.output?.text ? section(tr("center.output"), h("pre.sent", { tabindex: 0 }, t.output.text)) : null,
    section(tr("center.sent"), h("pre.sent", { tabindex: 0 }, t.sent)));
}

async function draw() {
  if (!panel) return;
  const mine = ++ticket;
  const [found, lists] = await Promise.all([call("tasks.list", { filter: view.filter, project: view.project, provider: view.provider, query: view.query }), call("app.lists")]);
  const opened = view.open ? await detailView(view.open) : null;
  if (mine !== ticket || !panel) return;
  for (const tab of tabs.children) tab.setAttribute("aria-selected", String(tab.dataset.filter === view.filter));
  options(projects, [["", tr("center.all_projects")], ["none", tr("center.no_project")], ...lists.projects.map((p) => [p.id, p.name])], view.project);
  options(providers, [["", tr("center.all_providers")], ...directory.providers.map((p) => [p.id, p.name])], view.provider);
  total.textContent = tr("center.total", { count: found.total });
  const top = panel.querySelector(".center-scroll").scrollTop;
  keepFocus(() => {
    list.replaceChildren(...found.tasks.map(row), ...(found.tasks.length ? [] : [h("p.muted", tr("codex.no_tasks"))]));
    detail.replaceChildren(...(opened ? [opened] : []));
    detail.hidden = !opened;
  });
  panel.querySelector(".center-scroll").scrollTop = top;
}
const redraw = debounce(() => act(draw)(), 120); // seria zmian zadania to jedno rysowanie

function build() {
  tabs = h("div.tabs", { role: "tablist" }, FILTERS.map((f) => h("button.tab", { type: "button", role: "tab", "data-filter": f, onclick: act(async () => { view.filter = f; view.open = null; await draw(); }) }, tr(`center.${f}`))));
  search = h("input.center-search", { type: "search", value: view.query, placeholder: tr("center.search"), "aria-label": tr("center.search"), oninput: () => { view.query = search.value; redraw(); } });
  projects = h("select", { "aria-label": tr("common.project"), onchange: () => { view.project = projects.value; redraw(); } });
  providers = h("select", { "aria-label": tr("center.provider"), onchange: () => { view.provider = providers.value; redraw(); } });
  total = h("small.muted"); list = h("div.center-list"); detail = h("div.center-detail", { hidden: true });
  return h("aside.task-center", { "aria-label": tr("center.title") },
    h("header.bar", h("h2.grow", tr("center.title")),
      h("button.button.small", { type: "button", onclick: () => taskForm({ project_id: state.conversation?.project_id ?? state.pending?.project_id ?? null, conversation_id: state.id }) }, tr("codex.new_task")),
      h("button.button.small", { type: "button", onclick: () => opinionForm({ project_id: state.conversation?.project_id ?? state.pending?.project_id ?? null, conversation_id: state.id }) }, tr("opinion.open")),
      iconButton("close", tr("common.close"), () => closeTaskCenter())),
    tabs, h("div.center-filters", search, projects, providers),
    h("div.center-scroll", detail, list,
      h("div.actions", total, h("button.button.small", { type: "button", onclick: act(() => call("tasks.seen")) }, tr("center.mark_seen")))));
}

export function openTaskCenter({ filter, task } = {}) {
  if (filter) { view.filter = filter; view.open = null; }
  if (task) { view.open = task; view.filter = "all"; view.project = view.provider = view.query = ""; }
  if (!panel) {
    panel = build();
    document.body.append(panel);
    document.documentElement.classList.add("with-tasks");
    loadDirectory().catch(() => {});
    emit("resized");
  }
  return act(draw)();
}

export function closeTaskCenter() {
  if (!panel) return false;
  panel.remove();
  panel = null;
  document.documentElement.classList.remove("with-tasks");
  emit("resized");
  return true;
}
export const toggleTaskCenter = () => panel ? closeTaskCenter() : openTaskCenter();

on("codex_tasks", () => panel && redraw());
on("open_task", ({ task }) => openTaskCenter({ task }));
