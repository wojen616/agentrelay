// Panel ustawień. Zmiany zapisują się od razu.
import { tr } from "./i18n.js";
import { act, ask, bytes, dialog, h, icon, toast } from "./dom.js";
import { select } from "./context.js";
import { toQt } from "./keys.js";
import { call, on } from "./rpc.js";
import { usagePanel } from "./usage.js";
import { changeRole, loadDirectory } from "./providers.js";
import { editProject } from "./projects.js";
import { openTaskCenter } from "./taskCenter.js";
import { open, save, setting, state } from "./state.js";

const put = (key) => act((value) => save({ [key]: value }));
const row = (label, control, hint) => h("div.setting", h("div.grow", h("span", label), hint && h("small", hint)), control);
const toggle = (key, label, hint) => row(label, h("input.switch", { type: "checkbox", checked: setting(key), "aria-label": label, onchange: (e) => put(key)(e.target.checked) }), hint);
const pick = (key, label, options, hint) => row(label, select(setting(key), options, put(key)), hint);
function slider(key, label, min, max, step, format = String, hint) {
  const out = h("output", format(setting(key)));
  return row(label, h("span.slider", h("input", { type: "range", min, max, step, value: String(setting(key)), "aria-label": label,
    oninput: (e) => { out.textContent = format(Number(e.target.value)); }, onchange: (e) => put(key)(Number(e.target.value)) }), out), hint);
}
const numeric = (key, label, min, max, hint) => row(label, h("input", { type: "number", min, max, value: String(setting(key)), "aria-label": label,
  onchange: act(async (e) => { const v = Math.max(min, Math.min(max, Number(e.target.value) || min)); e.target.value = v; await save({ [key]: v }); }) }), hint);
const button = (label, run, cls = "") => h("button.button", { type: "button", class: cls, onclick: act(run) }, label);
const heading = (text) => h("h3", text);
// Domyślny model Claude wybiera się tylko spośród modeli Claude; cudzy, zapisany wcześniej, nie jest pokazywany jako wybór.
function claudeModels() {
  const found = state.models.filter((m) => (m.provider ?? "claude") === "claude");
  const current = setting("claude.model");
  return found.some((m) => m.id === current) || !/^(plan:|anthropic:|[^:]+$)/.test(current) ? found : [{ id: current, name: current }, ...found];
}

// Sekcje ustawień. Zaawansowane rzeczy są w swoich sekcjach, żeby główny widok ich nie niósł.
const pages = {
  general: [tr("set.general"), () => [
    pick("overlay.mode", tr("set.open_mode"), [["overlay", tr("set.overlay")], ["mini", "Mini"]]),
    toggle("overlay.always_on_top", tr("header.on_top"), tr("set.on_top_hint")),
    toggle("overlay.frameless", tr("set.frameless")),
    pick("overlay.on_blur", tr("set.on_blur"), [["stay", tr("set.stay")], ["hide", tr("header.hide")]]),
    pick("overlay.open_with", tr("set.open_with"), [["last", tr("set.open_last")], ["new", tr("set.open_new")]]),
    row(tr("set.geometry"), button(tr("set.restore_defaults"), async () => { await save({ "overlay.geometry": null, "overlay.mini_geometry": null }); toast(tr("set.geometry_reset")); }), tr("set.geometry_hint")),
    toggle("window.close_to_tray", tr("set.close_to_tray"), tr("set.close_to_tray_hint")),
    toggle("composer.enter_sends", tr("set.enter_sends"), tr("set.enter_sends_hint")),
    autostart(),
  ]],
  appearance: [tr("set.appearance"), () => [
    pick("appearance.theme", tr("set.theme"), [["dark", tr("set.theme_dark")], ["midnight", tr("set.theme_midnight")], ["light", tr("set.theme_light")], ["system", tr("set.theme_system")]]),
    slider("appearance.font_size", tr("set.font_size"), 11, 26, 1, (v) => `${v} px`),
    pick("appearance.density", tr("set.density"), [["compact", tr("set.compact")], ["comfortable", tr("set.comfortable")]]),
    slider("appearance.sidebar_width", tr("set.sidebar_width"), 200, 480, 4, (v) => `${v} px`),
    slider("appearance.context_width", tr("set.context_width"), 220, 520, 4, (v) => `${v} px`),
    toggle("appearance.animations", tr("set.animations")),
    slider("overlay.opacity", tr("set.opacity"), 0.3, 1, 0.02, (v) => `${Math.round(v * 100)}%`, tr("set.opacity_hint")),
  ]],
  providers: [tr("set.providers"), () => [
    providerList(),
    heading("Claude"), heading(tr("set.plan_heading")), plan(), heading(tr("set.key_heading")), apiKey(),
    row(tr("set.default_model"), select(setting("claude.model"), claudeModels().map((m) => [m.id, m.name]), put("claude.model")),
      tr("set.default_model_hint")),
    state.key.present && row(tr("set.api_models"), button(tr("set.fetch_models"), async () => { const models = await call("models.refresh"); toast(tr("set.models_count", { count: models.length })); draw(); })),
    pick("claude.effort", tr("set.default_effort"), [["low", tr("effort_title.low")], ["medium", tr("effort_title.medium")], ["high", tr("effort_title.high")], ["xhigh", tr("effort_title.xhigh")], ["max", tr("effort_title.max")]], tr("set.effort_hint")),
    heading("Codex"), ...codexProvider(),
    heading(tr("set.usage")), usagePanel(),
  ]],
  roles: [tr("set.roles"), () => [rolesPage()]],
  profiles: [tr("set.profiles"), () => [profilesPage()]],
  tasks: [tr("set.tasks"), () => [
    toggle("codex.delegation", tr("set.delegation"), tr("set.delegation_hint")),
    pick("tasks.delegated", tr("set.delegated"), [["tasks", tr("set.delegated_tasks")], ["threads", tr("set.delegated_threads")]], tr("set.delegated_hint")),
    pick("tasks.autonomy", tr("codex.autonomy"), [["manual", tr("codex.manual")], ["semi", tr("codex.semi")], ["autonomous", tr("codex.autonomous")]], tr(`codex.autonomy_hint_${setting("tasks.autonomy")}`)),
    numeric("tasks.workers", tr("codex.workers"), 1, 8),
    numeric("tasks.timeout", tr("codex.timeout"), 60, 14400),
    pick("tasks.fallback", tr("set.task_fallback"), [["", tr("set.off")], ["claude", "Claude"], ["codex", "Codex"]], tr("set.task_fallback_hint")),
    pick("tasks.context", tr("codex.context_policy"), [["minimal", tr("codex.context_minimal")], ["project", tr("codex.context_project")]], tr("codex.context_hint")),
    pick("tasks.isolation", tr("codex.isolation"), [["worktree", tr("codex.isolation_worktree")], ["shared", tr("codex.isolation_shared")]], tr("codex.isolation_hint")),
    toggle("tasks.git", tr("codex.git"), tr("codex.git_hint")),
    numeric("codex.reserve_percent", tr("codex.reserve"), 0, 90, tr("codex.reserve_hint")),
  ]],
  permissions: [tr("set.permissions"), () => [...access(), h("p.muted", tr("set.modes_note"))]],
  projects: [tr("set.projects"), () => [projectsPage()]],
  notifications: [tr("set.notifications"), () => [
    toggle("notify.system", tr("set.notify_system"), tr("set.notify_system_hint")),
    heading(tr("set.notify_types")), ...NOTICE_TYPES.map(muteRow),
    heading(tr("codex.limits")),
    toggle("codex.notify", tr("codex.notifications")),
    numeric("codex.warn_percent", tr("codex.warn_percent"), 10, 99),
  ]],
  shortcuts: [tr("set.shortcuts"), () => [h("p.muted", tr("set.shortcuts_help")), shortcuts()]],
  data: [tr("set.data"), () => [dataPage()]],
  advanced: [tr("set.advanced"), () => [
    numeric("claude.max_tokens", tr("set.max_tokens"), 256, 128000, tr("set.max_tokens_hint")),
    numeric("context.budget", tr("set.context_budget"), 4000, 600000, tr("set.context_budget_hint")),
    toggle("claude.show_thinking", tr("set.show_thinking")),
    toggle("claude.can_look", tr("set.can_look"), tr("set.can_look_hint")),
    toggle("claude.fallback", tr("set.fallback"), tr("set.fallback_hint")),
    systemPrompt(), heading(tr("set.limits_heading")),
    numeric("claude.timeout", tr("set.timeout"), 15, 3600, tr("set.timeout_hint")),
    numeric("claude.retries", tr("set.retries"), 0, 8),
    row(tr("set.api_url"), h("input", { type: "url", value: setting("claude.base_url"), placeholder: "https://api.anthropic.com", "aria-label": tr("set.api_url"),
      onchange: act((e) => save({ "claude.base_url": e.target.value.trim() })) }), tr("set.api_url_hint")),
    numeric("limits.file_mb", tr("set.file_mb"), 1, 32), numeric("limits.text_kb", tr("set.text_kb"), 16, 8192),
    numeric("limits.image_edge", tr("set.image_edge"), 512, 8000, tr("set.image_edge_hint")),
  ]],
  diagnostics: [tr("set.diagnostics"), () => [diagnostics()]],
};
const ALIASES = { claude: "providers", codex: "providers", overlay: "general", access: "permissions", about: "diagnostics", usage: "providers" };

const NOTICE_TYPES = ["completed", "failed", "approval", "input", "limit", "crash", "artifact"];
function muteRow(type) {
  const muted = setting("notify.muted");
  return row(tr(`notice.${type}`), h("input.switch", { type: "checkbox", checked: !muted.includes(type), "aria-label": tr(`notice.${type}`),
    onchange: act((e) => save({ "notify.muted": e.target.checked ? muted.filter((t) => t !== type) : [...muted, type] })) }));
}

const providerList = () => later(loadDirectory(), ({ providers }) => [
  ...providers.map((p) => row(p.name, h("span.badge", { class: p.status.ready ? "on" : "off" }, p.status.ready ? tr("set.ready") : tr("set.not_ready")),
    [p.status.version, p.status.detail, [p.capabilities.tasks && tr("cap.tasks"), p.capabilities.sandbox && tr("cap.sandbox"), p.capabilities.approvals && tr("cap.approvals"),
      p.capabilities.interject && tr("cap.interject"), p.capabilities.usage && tr("cap.usage")].filter(Boolean).join(", "), p.capabilities.tasks && !p.capabilities.sandbox && tr("cap.no_sandbox")].filter(Boolean).join(" · "))),
  row(tr("set.recheck"), button(tr("conn.check"), async () => { await call("providers.refresh"); draw(); })),
]);

function codexProvider() {
  const c = state.codex ?? {}, info = c.info ?? {};
  const version = info.installed ? `${info.version || "?"} · ${info.path}` : tr("codex.not_found");
  const auth = !info.installed ? tr("codex.na") : info.auth === "ready" ? tr(`codex.auth_${info.method === "api_key" ? "key" : "ready"}`) : info.auth === "logged_out" ? tr("codex.auth_out") : tr("codex.na");
  const models = [["", tr("codex.default")], ...(c.models ?? []).map((m) => [m.id, m.name])];
  if (setting("codex.model") && !models.some(([id]) => id === setting("codex.model"))) models.push([setting("codex.model"), setting("codex.model")]);
  const efforts = [...new Set((c.models ?? []).flatMap((m) => m.efforts))];
  const monitors = later(call("app.diagnostics"), (d) => pick("codex.monitor", tr("codex.monitor"),
    [["", tr("codex.active_monitor")], ...String(d[tr("diag.monitors")]).split(", ").map((x) => [x.split(" ")[0], x])]));
  const folder = (method) => h("span.inline", button(tr("access.choose"), async () => { await call(method); draw(); }),
    setting(method === "codex.pick_program" ? "codex.path" : "codex.workdir") && button(tr("set.restore_defaults"), async () => { await call(method, { reset: true }); draw(); }));
  return [
    toggle("codex.enabled", tr("codex.enable"), tr("codex.enable_hint")),
    row(c.active ? tr("codex.working") : tr("codex.unavailable"), button(tr("conn.check"), async () => { state.codex = await call("codex.refresh"); draw(); }),
      `${version} · ${auth}${info.missing?.length ? ` · ${tr("codex.missing", { list: info.missing.join(", ") })}` : ""}`),
    !info.installed && h("p.muted", tr("codex.install_hint")),
    info.installed && info.auth !== "ready" && h("p.muted", tr("codex.login_hint")),
    info.bad_path && h("p.problem", icon("info"), tr("codex.bad_path")),
    toggle("codex.autodetect", tr("codex.autodetect")),
    toggle("codex.can_look", tr("codex.can_look"), tr("codex.can_look_hint")),
    row(tr("codex.program"), folder("codex.pick_program"), setting("codex.path") || tr("codex.auto_path")),
    pick("codex.model", tr("set.default_model"), models),
    pick("codex.effort", tr("set.default_effort"), [["", tr("codex.default")], ...efforts.map((e) => [e, e])]),
    pick("codex.mode", tr("codex.default_mode"), [["chat", "Chat"], ["workshop", "Prompt Workshop"], ["worker", "Worker"]]),
    row(tr("codex.workdir"), folder("codex.pick_folder"), setting("codex.workdir") || tr("codex.no_workdir")),
    row(tr("codex.shortcut"), button(tr("set.shortcuts"), () => openSettings("shortcuts")), setting("shortcuts.keys").codex),
    monitors,
    toggle("codex.always_on_top", tr("header.on_top")),
    toggle("codex.docked", tr("codex.dock")),
    toggle("codex.refresh", tr("codex.auto_refresh")),
    numeric("codex.refresh_seconds", tr("codex.refresh_seconds"), 20, 3600),
  ];
}

/** Przypisania ról: dostawca, model, wysiłek i instrukcje. Puste pole znaczy „automatycznie”. */
let rolesScope = ""; // "" — ustawienia ogólne; id projektu — jego własne
function rolesPage() {
  const requested = rolesScope;
  const loaded = Promise.all([loadDirectory(), call("app.lists")]).then(async ([directory, lists]) => {
    const project = lists.projects.some((p) => p.id === requested) ? requested : "";
    if (rolesScope === requested) rolesScope = project;
    return { providers: directory.providers, roles: project ? await call("roles.get", { project_id: project }) : directory.roles, projects: lists.projects, project };
  });
  return later(loaded, ({ providers, roles, projects, project }) => {
    const set = (role, values) => act(async () => { await changeRole("roles.set", { role, values, project_id: project || null }); draw(); })();
    const scope = select(project, [["", tr("roles.scope_global")], ...projects.map((p) => [p.id, p.name])], (v) => { rolesScope = v; draw(); });
    scope.setAttribute("aria-label", tr("roles.scope"));
    const rows = roles.roles.map((r) => {
      const provider = providers.find((p) => p.id === r.provider);
      const model = provider?.models.find((m) => m.id === r.model);
      const choices = providers.map((p) => [p.id, p.status.ready ? p.name : tr("roles.offline", { name: p.name })]);
      if (project) choices.unshift(["@inherit", tr("roles.inherit")]);
      choices.unshift(["", tr("roles.auto")]);
      const providerSelect = select(r.inherited ? "@inherit" : r.provider, choices,
        (v) => set(r.id, v === "@inherit" ? { inherit: true } : { provider: v }));
      providerSelect.setAttribute("aria-label", r.label);
      const options = (provider?.models ?? []).map((m) => [m.id, m.name]);
      if (r.model && !model) options.unshift([r.model, tr("roles.unlisted", { name: r.model })]);
      const modelSelect = provider && select(r.model, [["", tr("roles.model_default")], ...options], (v) => set(r.id, { provider: r.provider, model: v }));
      modelSelect?.setAttribute("aria-label", `${r.label}: ${tr("roles.model")}`);
      const efforts = [...((model ?? provider?.models.find((m) => m.default) ?? provider?.models[0])?.efforts ?? [])];
      if (r.effort && !efforts.includes(r.effort)) efforts.push(r.effort);
      const effort = efforts.length ? select(r.effort, [["", tr("roles.effort_default")], ...efforts.map((e) => [e, e])], (v) => set(r.id, { provider: r.provider, effort: v })) : null;
      effort && effort.setAttribute("aria-label", `${r.label}: ${tr("roles.effort")}`);
      const instructions = h("textarea", { rows: 3, value: r.instructions, "aria-label": `${r.label}: ${tr("roles.instructions")}`, placeholder: tr("roles.instructions") });
      instructions.addEventListener("change", () => act(() => changeRole("roles.set", { role: r.id, values: { instructions: instructions.value }, project_id: project || null }))());
      return h("div.role-row", row(r.label, h("span.inline", providerSelect, modelSelect, effort,
        r.custom && !rolesScope && button(tr("common.delete"), async () => { await call("roles.remove", { id: r.id }); draw(); }, "danger")),
        r.problem || (r.resolved ? tr("roles.now", { name: [providers.find((p) => p.id === r.resolved.provider)?.name ?? r.resolved.provider, r.resolved.model].filter(Boolean).join(" · ") }) : "")),
        h("details.thinking", h("summary", icon("right"), tr("roles.instructions")), instructions));
    });
    return [
      h("p.muted", tr("roles.help")), projects.length ? row(tr("roles.scope"), scope) : null, ...rows,
      ...(rolesScope ? [] : [row(tr("roles.swap"), button("⇄", async () => { await changeRole("roles.swap", { first: "consultant", second: "worker" }); draw(); })),
      row(tr("roles.assign_all"), h("span.inline", providers.map((p) => button(p.name, async () => { await changeRole("roles.assign_all", { provider: p.id }); draw(); })))),
      row(tr("roles.add"), button(tr("common.add"), async () => {
        const name = await ask(tr("roles.add"), { value: "", ok: tr("common.add") });
        const id = (name ?? "").toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replaceAll("\u0142", "l").replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "");
        if (id) { await call("roles.add", { id, name: name.trim() }); draw(); }
      }))]),
    ].filter(Boolean);
  });
}

function profilesPage() {
  return later(loadDirectory(), ({ roles }) => [
    h("p.muted", tr("profiles.help")),
    ...roles.profiles.map((name) => row(name, h("span.inline",
      button(tr("profiles.load"), async () => { await call("profiles.load", { name }); toast(tr("profiles.loaded", { name })); draw(); }, roles.profile === name ? "primary" : ""),
      button(tr("common.delete"), async () => { await call("profiles.delete", { name }); draw(); }, "danger")), roles.profile === name ? tr("profiles.current") : "")),
    row(tr("profiles.save"), button(tr("profiles.save_button"), async () => {
      const name = await ask(tr("profiles.save"), { value: roles.profile, ok: tr("common.save") });
      if (name?.trim()) { await call("profiles.save", { name: name.trim() }); draw(); }
    })),
  ]);
}

/** Projekty: co w każdym skończone, trwa i czeka; stąd wraca się do pracy. */
function projectsPage() {
  const go = async (chat) => { current?.close(); if (chat.module === "codex") return call("codex.window", { action: "open" }); await open(chat.thread_of || chat.id); };
  const summary = (id) => later(call("projects.summary", { id }), (s) => {
    const list = (key, items) => items.length ? h("div.project-group", h("b", tr(`projects.${key}`)), h("ul", items.map((t) => h("li",
      h("button.linklike", { type: "button", onclick: () => { current?.close(); openTaskCenter({ task: t.id }); } }, t.title), t.summary ? ` — ${t.summary}` : "")))) : null;
    const talks = (key, items) => items.length ? h("div.project-group", h("b", tr(`projects.${key}`)), h("ul", items.map((c) => h("li",
      h("button.linklike", { type: "button", onclick: act(() => go(c)) }, c.title || tr("common.new_chat")))))) : null;
    const parts = [list("waiting", s.waiting), list("errors", s.errors), list("unseen", s.unseen), list("running", s.running), list("completed", s.completed), talks("threads", s.threads), talks("chats", s.chats)].filter(Boolean);
    return parts.length ? parts : h("p.muted", tr("projects.empty"));
  });
  return later(call("app.lists"), ({ projects }) => [
    h("p.muted", tr("projects.help")),
    ...projects.map((p) => {
      const box = h("details.thinking.project", h("summary", icon("right"), p.name));
      box.addEventListener("toggle", () => { if (box.open && box.childElementCount < 2) box.append(summary(p.id), h("div.actions", button(tr("project.title"), async () => { await editProject(p.id); draw(); }))); });
      return box;
    }),
    row(tr("common.new_project"), button(tr("common.add"), async () => { await editProject(); draw(); })),
  ]);
}

function later(promise, fill) {
  const box = h("div.stack");
  act(async () => box.replaceChildren(...[fill(await promise)].flat().filter(Boolean)))();
  return box;
}

const autostart = () => later(call("system.state"), (s) => [
  row(tr("system.autostart_label"), h("input.switch", { type: "checkbox", checked: s.autostart, disabled: !s.installed, "aria-label": tr("system.autostart"),
    onchange: act(async (e) => { e.target.checked = await call("system.autostart", { enabled: e.target.checked }); }) }), s.installed ? tr("system.starts_hidden") : tr("system.after_install")),
  s.steam && row(tr("system.steam_library"), button(tr("system.add_steam"), async () => { await call("system.add_to_steam"); toast(tr("system.sent_steam")); }), tr("system.steam_hint")),
]);

function shortcuts() {
  return later(call("shortcuts.status"), ({ backend, actions }) => [
    backend === "none" && h("p.problem", icon("info"), tr("keys.none")),
    backend === "portal" && h("p.muted", tr("keys.portal")),
    ...Object.entries(state.shortcuts).map(([id, { label, can_global }]) => {
      const keys = setting("shortcuts.keys")[id], global = setting("shortcuts.global")[id], live = actions[id];
      const status = !can_global ? tr("keys.in_window") : !global ? tr("keys.only_window") : live?.conflict ? tr("keys.conflict", { owner: live.conflict }) : live?.active ? tr("keys.active") : keys ? tr("keys.inactive") : tr("keys.off");
      const capture = h("button.keycap", { type: "button", "aria-label": tr("keys.change", { label }) }, keys.replace("Return", "Enter") || "—");
      capture.addEventListener("click", () => {
        capture.textContent = tr("keys.press");
        const done = () => { removeEventListener("keydown", listen, true); capture.removeEventListener("blur", done); capture.textContent = (setting("shortcuts.keys")[id] || "—").replace("Return", "Enter"); };
        const listen = act(async (e) => {
          e.preventDefault(); e.stopPropagation();
          const value = e.key === "Backspace" ? "" : toQt(e);
          if (value === null) return;
          if (value === "Escape" && id !== "hide") return done();
          const check = await call("shortcuts.check", { action: id, keys: value });
          done();
          if (!check.ok) return toast(check.problem, "error");
          await save({ "shortcuts.keys": { ...setting("shortcuts.keys"), [id]: check.keys } });
          draw();
        });
        addEventListener("keydown", listen, true);
        capture.addEventListener("blur", done);
      });
      return h("div.setting", h("div.grow", h("span", label), h("small", { class: live?.conflict ? "bad" : "" }, status)),
        can_global && h("label.inline", h("input", { type: "checkbox", checked: global, onchange: act(async (e) => { await save({ "shortcuts.global": { ...setting("shortcuts.global"), [id]: e.target.checked } }); draw(); }) }), tr("keys.global")), capture);
    }),
    row(tr("keys.defaults"), button(tr("keys.restore"), async () => {
      await save({ "shortcuts.keys": { toggle: "Ctrl+Space", new: "Ctrl+Shift+Space", screenshot: "Ctrl+Shift+S", look: "Ctrl+Alt+S", codex: "Ctrl+Alt+Space", clipboard: "Ctrl+Shift+V", search: "Ctrl+Shift+F", send: "Ctrl+Return", hide: "Escape" } });
      draw();
    })),
  ]);
}

function plan() {
  const p = state.key.plan ?? {}, name = p.type ? p.type[0].toUpperCase() + p.type.slice(1) : "";
  const text = p.ready ? tr("conn.ready", { name })
    : p.installed ? tr("conn.logged_out")
      : tr("conn.missing");
  return h("div.stack", row(p.ready ? tr("conn.working") : tr("conn.not_connected"), button(tr("conn.check"), async () => { const now = await call("plan.check"); toast(now.ready ? tr("conn.available") : tr("conn.unavailable"), now.ready ? "info" : "error"); draw(); }), text),
    h("p.muted", tr("conn.note")));
}

function apiKey() {
  const input = h("input", { type: "password", placeholder: "sk-ant-…", autocomplete: "off", "aria-label": tr("key.label") });
  const k = state.key;
  return h("div.stack",
    h("p", k.present ? [tr("key.saved_is"), h("code", k.hint)] : tr("key.none")),
    !k.persistent && h("p.problem", icon("info"), tr("key.no_vault")),
    h("form.inline-form", { onsubmit: act(async (e) => {
      e.preventDefault();
      state.key = await call("key.set", { key: input.value });
      input.value = "";
      toast(state.key.persistent ? tr("key.stored") : tr("key.session"));
      draw();
      try { state.models = await call("models.refresh"); toast(tr("key.works")); draw(); } catch (error) { toast(error.message, "error"); }
    }) }, input, h("button.button.primary", { type: "submit" }, tr("key.save")),
    k.present && button(tr("common.delete"), async () => { if (await ask(tr("key.delete_title"), { text: tr("key.delete_text"), ok: tr("common.delete"), danger: true })) { state.key = await call("key.delete"); draw(); } }, "danger")),
    h("p.muted", tr("key.create_in"), h("a", { href: "https://platform.claude.com/settings/keys" }, "Claude Console"), tr("key.billing")),
    h("p.muted", tr("key.env")));
}

const MODES = [["off", tr("access.off")], ["ask", tr("access.ask")], ["full", tr("access.full")]];
function access() {
  const mode = setting("tools.mode"), folder = setting("tools.folder");
  const change = act(async (value) => {
    if (value !== "full" || await ask(tr("access.confirm_title"), { text: tr("access.confirm_text"), ok: tr("access.allow"), danger: true })) await save({ "tools.mode": value });
    draw();
  });
  return [
    row(tr("access.label"), select(mode, MODES, change), tr("access.hint")),
    mode !== "off" && row(tr("access.folder"), h("span.inline", button(tr("access.choose"), async () => { await call("tools.folder"); draw(); }), folder && button(tr("access.home"), async () => { await call("tools.folder", { reset: true }); draw(); })), folder || tr("access.home_folder")),
    h("p.muted", tr("access.note")),
  ];
}

function systemPrompt() {
  const area = h("textarea", { rows: 4, value: setting("claude.system"), placeholder: tr("system_prompt.example"), "aria-label": tr("system_prompt.label") });
  area.addEventListener("change", () => put("claude.system")(area.value));
  return h("label.field", h("span", tr("system_prompt.label")), area);
}

function dataPage() {
  return later(call("data.info"), (d) => [
    row(tr("data.folder"), button(tr("data.move"), async () => {
      const choice = await call("data.move_pick");
      if (choice && await ask(tr("data.move_title"), { text: tr("data.move_text", { path: choice.path }), ok: tr("data.move_ok") })) { const old = await call("data.move", { token: choice.token }); toast(tr("data.moved", { path: old })); }
    }), `${d.dir} · ${bytes(d.size)}`),
    heading(tr("data.export_import")),
    row(tr("data.export_all"), button(tr("data.export_json"), async () => { const token = await call("data.export_pick", { format: "json" }); if (token) toast(tr("side.saved", { path: await call("data.export", { token, format: "json" }) })); }), tr("data.export_hint")),
    row(tr("data.import"), button(tr("data.import_button"), async () => { const token = await call("data.import_pick"); if (!token) return; const ids = await call("data.import", { token }); toast(tr("data.imported", { count: ids.length })); if (ids[0]) { current?.close(); await open(ids[0]); } }), tr("data.import_hint")),
    heading(tr("data.backups")),
    toggle("data.auto_backup", tr("data.auto_backup")), numeric("data.backup_keep", tr("data.keep"), 1, 60),
    row(tr("data.backup_now"), button(tr("data.create_backup"), async () => { toast(tr("side.saved", { path: await call("data.backup") })); draw(); }), d.backups.length ? tr("data.last_backup", { name: d.backups[0].name, size: bytes(d.backups[0].size), count: d.backups.length }) : tr("data.no_backups")),
    row(tr("data.restore"), button(tr("data.restore_button"), async () => { const token = await call("data.restore_pick"); if (token && await ask(tr("data.restore_title"), { text: tr("data.restore_text", { name: tr("backup.before_restore") }), ok: tr("keys.restore"), danger: true })) await call("data.restore", { token }); }, "danger")),
    heading(tr("data.cache")),
    row(tr("data.cache_label"), button(tr("data.clear"), async () => { const r = await call("data.clear_cache"); toast(tr("data.cleared", { size: bytes(r.bytes), count: r.attachments })); draw(); }), tr("data.cache_hint", { size: bytes(d.cache) })),
  ]);
}

const diagnostics = () => later(Promise.all([call("app.diagnostics"), call("data.info")]), ([d, info]) => [
  ...Object.entries(d).map(([k, v]) => h("div.pair", h("span", k), h("b", v))), h("div.pair", h("span", "Log"), h("b", info.log)),
  h("div.actions", button(tr("common.copy"), async () => { await call("clipboard.write", { text: Object.entries(d).map(([k, v]) => `${k}: ${v}`).join("\n") }); toast(tr("common.copied")); }), button(tr("about.quit_app"), () => call("app.quit"), "danger"))]);

let current = null, page = "general";
function draw() {
  if (!current) return;
  const top = current.pane.scrollTop;
  current.tabs.replaceChildren(...Object.entries(pages).map(([id, [label]]) => h("button.tab", { type: "button", role: "tab", "aria-selected": String(id === page), onclick: () => { page = id; draw(); current.tabs.querySelector("[aria-selected=true]").focus(); } }, label)));
  current.pane.replaceChildren(...pages[page][1]().filter(Boolean));
  if (current.shown === page) requestAnimationFrame(() => { current && (current.pane.scrollTop = top); });
  current.shown = page;
}

export function openSettings(target) {
  target = ALIASES[target] ?? target;
  if (target && pages[target]) page = target;
  if (!current) {
    const d = dialog(tr("common.settings"), { wide: true, onclose: () => { current = null; } });
    d.el.classList.add("settings");
    current = { close: d.close, tabs: h("div.settings-tabs", { role: "tablist" }), pane: h("div.settings-pane", { role: "tabpanel" }) };
    d.body.append(current.tabs, current.pane);
  }
  draw();
  current.tabs.querySelector("[aria-selected=true]").focus();
}
on("key-ready", () => { if (current && page === "providers" && document.activeElement?.type !== "password") draw(); });
on("codex-changed", () => { if (current && page === "providers" && !current.pane.contains(document.activeElement?.closest?.("input, textarea") ?? null)) draw(); });
on("settings-ready", () => { if (current && page === "providers") draw(); });
