// Prawy panel: ustawienia rozmowy, projekt, załączniki, zużycie.
import { tr } from "./i18n.js";
import { act, debounce, h, number } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { on } from "./rpc.js";
import { change, model, modelInfo, params, projectId, setting, state } from "./state.js";
import { editProject } from "./projects.js";
import { usagePanel } from "./usage.js";

const EFFORT = { low: tr("effort.low_long"), medium: tr("effort_title.medium"), high: tr("effort_title.high"), xhigh: tr("effort_title.xhigh"), max: tr("effort_title.max") };
export const select = (value, options, onchange) => h("select", { onchange: (e) => onchange(e.target.value) }, options.map(([v, label]) => h("option", { value: v, selected: v === value }, label)));

export class Context {
  constructor() {
    this.el = h("aside.context", { "aria-label": tr("common.context") });
    for (const e of ["chat", "options", "lists-ready", "settings-ready", "limits"]) on(e, () => { if (this.visible && !this.el.contains(document.activeElement?.closest?.("textarea,input"))) this.draw(); });
  }

  get visible() { return this.el.isConnected && this.el.offsetParent !== null; }

  draw() {
    const p = params(), info = modelInfo(), project = state.lists.projects.find((x) => x.id === projectId());
    const setParam = (key, value) => { const next = { ...params() }; value === null || value === "" ? delete next[key] : next[key] = value; return change({ params: next }); };
    const system = h("textarea", { rows: 4, value: p.system ?? "", placeholder: tr("ctx.extra_instructions") });
    system.addEventListener("input", debounce(() => act(() => setParam("system", system.value))(), 500));
    const tokens = h("input", { type: "number", min: 256, max: info.max_output || 128000, step: 256, value: String(p.max_tokens ?? ""), placeholder: String(setting("claude.max_tokens")) });
    tokens.addEventListener("change", act(() => setParam("max_tokens", tokens.value ? Math.max(256, Math.min(128000, Number(tokens.value))) : null)));
    const models = state.models.some((m) => m.id === model()) ? state.models : [info, ...state.models];
    const files = state.messages.flatMap((m) => m.attachments);
    const last = state.messages.findLast((m) => m.usage)?.usage;
    const used = last ? (last.input_tokens ?? 0) + (last.cache_read_input_tokens ?? 0) + (last.cache_creation_input_tokens ?? 0) + (last.output_tokens ?? 0) : 0;
    const row = (label, value) => h("div.pair", h("span", label), h("b", value));
    const field = (label, el, hint) => h("label.field", h("span", label), el, hint && h("small", hint));
    this.el.replaceChildren(
      h("section", h("h3", tr("chat.label")),
        field(tr("ctx.model"), select(model(), models.map((m) => [m.id, m.name]), act((v) => change({ model: v })))),
        info.efforts.length ? field(tr("ctx.effort"), select(p.effort ?? "", [["", tr("ctx.default_effort", { name: EFFORT[setting("claude.effort")].split(" —")[0].toLowerCase() })], ...info.efforts.map((e) => [e, EFFORT[e]])], act((v) => setParam("effort", v)))) : null,
        field(tr("set.max_tokens"), tokens), field(tr("ctx.chat_instructions"), system, tr("ctx.next_message"))),
      h("section", h("h3", tr("project.title")),
        select(projectId() ?? "", [["", tr("ctx.no_project")], ...state.lists.projects.map((x) => [x.id, x.name])], act((v) => change({ project_id: v || null }))),
        project && h("div.project-card", project.description && h("p", project.description), h("p.clamp", project.instructions || tr("ctx.no_instructions")), h("small", tr("ctx.files", { count: project.files })), project.folder && h("small.folder-path", tr("ctx.folder", { path: project.folder })),
          h("button.button.small", { type: "button", onclick: act(() => editProject(project.id)) }, tr("common.edit_project")))),
      files.length ? h("section", h("h3", tr("ctx.attachments", { count: files.length })), h("div.attachments.stack", files.map((a) => attachmentCard(a)))) : "",
      h("section", h("h3", tr("ctx.usage")),
        state.usage ? [row(tr("ctx.input"), number(state.usage.input + state.usage.cache_write)), row(tr("ctx.cached"), number(state.usage.cache_read)), row(tr("ctx.output"), number(state.usage.output))] : h("p.muted", tr("ctx.no_data")),
        used && info.context ? h("div", { title: tr("ctx.window_title") }, h("div.meter", h("i", { style: { width: `${Math.min(100, used / info.context * 100)}%` } })), h("small", tr("ctx.window", { used: number(used), total: number(info.context) }))) : null,
        this.limits()),
      state.key.plan?.ready ? h("section", this.usage ??= usagePanel()) : "");
  }

  limits() {
    const names = { requests: tr("ctx.requests"), "input-tokens": tr("ctx.input_tokens"), "output-tokens": tr("ctx.output_tokens"), tokens: tr("ctx.tokens") };
    const rows = Object.entries(names).filter(([k]) => state.limits[`${k}-limit`]).map(([k, label]) => h("div.pair", h("span", label), h("b", `${number(Number(state.limits[`${k}-remaining`]))} / ${number(Number(state.limits[`${k}-limit`]))}`)));
    return h("div", rows.length ? [h("h4", tr("ctx.api_limits")), rows] : null);
  }
}
