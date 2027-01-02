// Pasek pod nagłówkiem: kto pełni główne role, co biegnie i co czeka na uwagę. Zwinięty nie zabiera miejsca rozmowie.
import { tr } from "./i18n.js";
import { act, debounce, h, iconButton, toast } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { duration, stageText } from "./codexTasks.js";
import { openTaskCenter, toggleTaskCenter } from "./taskCenter.js";
import { directory, loadDirectory, onDirectory, providerColor, providerName } from "./providers.js";
import { save, setting, state } from "./state.js";

const MAIN_ROLES = ["consultant", "worker", "reviewer"];
let overview = null;
// Role projektu otwartej rozmowy; poza projektami obowiązują ogólne.
let own = { project: null, rows: null };

export function statusBar() {
  const roles = h("div.roles"), chips = h("div.chips"), active = h("ul.active-tasks", { "aria-label": tr("center.active") });
  const el = h("section.statusbar", { "aria-label": tr("center.title") }, roles, chips, active);

  const roleSelect = (row) => {
    const select = h("select", { "aria-label": row.label, title: row.problem || row.label, onchange: act(async () => {
      const project = state.projectId();
      const done = await call("roles.set", { role: row.id, values: { provider: select.value }, project_id: project, chat: state.id, follow: true });
      await loadRoles();
      if (row.id === "consultant") await switchConsultant(project, done.held);
    }) }, h("option", { value: "" }, row.resolved && !row.provider ? tr("roles.auto_is", { name: providerName(row.resolved.provider) }) : tr("roles.auto")),
      directory.providers.map((p) => h("option", { value: p.id, disabled: !p.status.ready }, p.status.ready ? p.name : tr("roles.offline", { name: p.name }))));
    select.value = row.provider;
    return h("label.role", { style: { "--provider": providerColor(row.provider || row.resolved?.provider) } }, h("small", row.label), select);
  };

  const draw = () => {
    const rows = (own.project && own.project === state.projectId() ? own.rows : directory.roles?.roles) ?? [];
    const main = MAIN_ROLES.map((id) => rows.find((r) => r.id === id)).filter(Boolean);
    roles.hidden = !main.length;
    roles.replaceChildren(...(main.length ? [roleSelect(main[0]),
      iconButton("retry", tr("roles.swap"), act(async () => {
        const project = state.projectId();
        const done = await call("roles.swap", { first: "consultant", second: "worker", project_id: project, chat: state.id, follow: true });
        await loadDirectory();
        await loadRoles();
        await switchConsultant(project, done.held);
      }), "swap"), ...main.slice(1).map(roleSelect)] : []));
    const o = overview ?? { active: [], running: 0, attention: 0, unseen: 0, queued: 0 };
    const chip = (count, label, filter, cls) => count ? h("button.chip", { type: "button", class: cls, onclick: () => openTaskCenter({ filter }) }, h("b", String(count)), ` ${label}`) : null;
    const open = setting("appearance.tasks_open");
    chips.replaceChildren(...[chip(o.running, tr("center.chip_running"), "active", "running"), chip(o.queued, tr("center.chip_queued"), "waiting", "queued"),
      chip(o.unseen, tr("center.chip_done"), "completed", "done"), chip(o.attention, tr("center.chip_attention"), "attention", "attention"),
      h("span.grow"), o.active.length ? iconButton(open ? "down" : "right", tr("center.toggle_active"), act(async () => { await save({ "appearance.tasks_open": !open }); draw(); }), "fold") : null,
      h("button.chip.center-open", { type: "button", onclick: () => toggleTaskCenter() }, tr("center.title"))].filter(Boolean));
    active.hidden = !open || !o.active.length;
    // W nakładce pusty pasek nie zabiera miejsca rozmowie; Task Center jest tam w menu.
    el.hidden = document.documentElement.dataset.view === "overlay" && !(o.running || o.queued || o.unseen || o.attention || o.active.length);
    active.replaceChildren(...o.active.slice(0, 4).map((t) => h("li", h("button", { type: "button", class: t.status, style: { "--provider": providerColor(t.provider) }, onclick: () => openTaskCenter({ task: t.id }) },
      h("span.status-dot"), h("b", providerName(t.provider)), h("span.grow", t.title),
      h("small", t.status === "approval" ? tr("status.approval") : t.status === "input" ? tr("status.input") : stageText(t.stage)),
      h("small.clock", { "data-since": t.started_at ?? "" }, duration(t.started_at))))));
    emit("resized");
  };

  async function loadRoles() {
    const project = state.projectId();
    own = { project, rows: project ? (await call("roles.get", { project_id: project })).roles : null };
    draw();
  }

  /** Zmiana konsultanta dotyczy też bieżącej rozmowy: historia zostaje, odpowiada model i wysiłek przypisane roli. */
  async function switchConsultant(project, held) {
    if (project !== state.projectId()) return; // w międzyczasie otwarto inny projekt
    const { model, effort } = await call("roles.consultant", { project_id: project });
    if (!model) return;
    if (!state.id) { // zapisaną rozmowę przestawiła już sama zmiana roli, razem z zachowaniem dostępu
      const params = { ...state.params() };
      if (effort) params.effort = effort; else delete params.effort;
      const access = held?.[project ?? ""];
      if (access && !params.access) params.access = access;
      await state.change({ model, params });
    }
    const provider = directory.providers.find((p) => p.models.some((m) => m.id === model));
    toast(tr("roles.consultant_now", { name: provider?.name ?? model }));
  }

  // Inna rozmowa może należeć do innego projektu.
  const follow = () => { if (state.projectId() !== own.project) act(loadRoles)(); };

  const load = debounce(() => act(async () => { overview = await call("tasks.overview"); draw(); })(), 150);
  onDirectory(() => { draw(); if (state.projectId()) act(loadRoles)(); });
  for (const name of ["chat", "options", "moved"]) on(name, follow);
  on("codex_tasks", load);
  on("settings-ready", draw);
  // Zegar biegnie tylko w tekście; bez aktywnych zadań nic się nie budzi do pracy.
  setInterval(() => { if (!document.hidden) for (const c of active.querySelectorAll(".clock[data-since]")) if (c.dataset.since) c.textContent = duration(Number(c.dataset.since)); }, 1000);
  act(loadDirectory)();
  load();
  return el;
}
