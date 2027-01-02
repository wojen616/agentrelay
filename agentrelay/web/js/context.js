// Prawy panel: ustawienia rozmowy, projekt, załączniki, zużycie.
import { tr } from "./i18n.js";
import { act, debounce, h, number } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { on } from "./rpc.js";
import { change, defaultEffort, model, modelInfo, params, projectId, setting, state } from "./state.js";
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

  field(label, el, hint) { return h("label.field", h("span", label), el, hint && h("small", hint)); }
  row(label, value) { return h("div.pair", h("span", label), h("b", value)); }
  setParam(key, value) { const next = { ...params() }; value === null || value === "" ? delete next[key] : next[key] = value; return change({ params: next }); }

  draw() {
    this.el.replaceChildren(...[this.chatSection(), this.projectSection(), this.attachmentSection(), this.usageSection()].flat().filter(Boolean));
  }

  modelFields() {
    const info = modelInfo(), models = state.models.some((m) => m.id === model()) ? state.models : [info, ...state.models];
    return this.field(tr("ctx.model"), select(model(), models.map((m) => [m.id, m.name]), act((v) => change({ model: v }))));
  }

  instructions() {
    const system = h("textarea", { rows: 4, value: params().system ?? "", placeholder: tr("ctx.extra_instructions") });
    system.addEventListener("input", debounce(() => act(() => this.setParam("system", system.value))(), 500));
    return this.field(tr("ctx.chat_instructions"), system, tr("ctx.next_message"));
  }

  chatSection() {
    const p = params(), info = modelInfo();
    const tokens = h("input", { type: "number", min: 256, max: info.max_output || 128000, step: 256, value: String(p.max_tokens ?? ""), placeholder: String(setting("claude.max_tokens")) });
    tokens.addEventListener("change", act(() => this.setParam("max_tokens", tokens.value ? Math.max(256, Math.min(128000, Number(tokens.value))) : null)));
    return h("section", h("h3", tr("chat.label")), this.modelFields(),
      info.efforts.length ? this.field(tr("ctx.effort"), select(p.effort ?? "", [["", tr("ctx.default_effort", { name: EFFORT[defaultEffort(state)]?.split(" —")[0].toLowerCase() || defaultEffort(state) || tr("roles.model_default") })], ...info.efforts.map((e) => [e, EFFORT[e] ?? e])], act((v) => this.setParam("effort", v)))) : null,
      this.field(tr("set.max_tokens"), tokens), this.instructions());
  }

  projectSection() {
    const project = state.lists.projects.find((x) => x.id === projectId());
    return h("section", h("h3", tr("project.title")),
      select(projectId() ?? "", [["", tr("ctx.no_project")], ...state.lists.projects.map((x) => [x.id, x.name])], act((v) => change({ project_id: v || null }))),
      project && h("div.project-card", project.description && h("p", project.description), h("p.clamp", project.instructions || tr("ctx.no_instructions")), h("small", tr("ctx.files", { count: project.files })), project.folder && h("small.folder-path", tr("ctx.folder", { path: project.folder })),
        h("button.button.small", { type: "button", onclick: act(() => editProject(project.id)) }, tr("common.edit_project"))));
  }

  attachmentSection() {
    const files = state.messages.flatMap((m) => m.attachments);
    return files.length ? h("section", h("h3", tr("ctx.attachments", { count: files.length })), h("div.attachments.stack", files.map((a) => attachmentCard(a)))) : null;
  }

  tokenRows() {
    return state.usage ? [this.row(tr("ctx.input"), number(state.usage.input + state.usage.cache_write)), this.row(tr("ctx.cached"), number(state.usage.cache_read)), this.row(tr("ctx.output"), number(state.usage.output))] : h("p.muted", tr("ctx.no_data"));
  }

  windowMeter(used, size) {
    return used && size ? h("div", { title: tr("ctx.window_title") }, h("div.meter", h("i", { style: { width: `${Math.min(100, used / size * 100)}%` } })), h("small", tr("ctx.window", { used: number(used), total: number(size) }))) : null;
  }

  usageSection() {
    const last = state.messages.findLast((m) => m.usage)?.usage;
    const used = last ? (last.input_tokens ?? 0) + (last.cache_read_input_tokens ?? 0) + (last.cache_creation_input_tokens ?? 0) + (last.output_tokens ?? 0) : 0;
    return [h("section", h("h3", tr("ctx.usage")), this.tokenRows(), this.windowMeter(used, modelInfo().context), this.limits()),
      state.key.plan?.ready ? h("section", this.usage ??= usagePanel()) : null];
  }

  limits() {
    const names = { requests: tr("ctx.requests"), "input-tokens": tr("ctx.input_tokens"), "output-tokens": tr("ctx.output_tokens"), tokens: tr("ctx.tokens") };
    const rows = Object.entries(names).filter(([k]) => state.limits[`${k}-limit`]).map(([k, label]) => h("div.pair", h("span", label), h("b", `${number(Number(state.limits[`${k}-remaining`]))} / ${number(Number(state.limits[`${k}-limit`]))}`)));
    return h("div", rows.length ? [h("h4", tr("ctx.api_limits")), rows] : null);
  }
}
