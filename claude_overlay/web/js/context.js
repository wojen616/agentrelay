// Prawy panel: ustawienia rozmowy, projekt, załączniki, zużycie.
import { act, debounce, h, number } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { on } from "./rpc.js";
import { change, model, modelInfo, params, projectId, setting, state } from "./state.js";
import { editProject } from "./projects.js";

const EFFORT = { low: "Niski — szybko i tanio", medium: "Średni", high: "Wysoki", xhigh: "Bardzo wysoki", max: "Maksymalny" };
export const select = (value, options, onchange) => h("select", { onchange: (e) => onchange(e.target.value) }, options.map(([v, label]) => h("option", { value: v, selected: v === value }, label)));

export class Context {
  constructor() {
    this.el = h("aside.context", { "aria-label": "Kontekst rozmowy" });
    for (const e of ["chat", "options", "lists-ready", "settings-ready", "limits"]) on(e, () => { if (this.visible && !this.el.contains(document.activeElement?.closest?.("textarea,input"))) this.draw(); });
  }

  get visible() { return this.el.isConnected && this.el.offsetParent !== null; }

  draw() {
    const p = params(), info = modelInfo(), project = state.lists.projects.find((x) => x.id === projectId());
    const setParam = (key, value) => { const next = { ...params() }; value === null || value === "" ? delete next[key] : next[key] = value; return change({ params: next }); };
    const system = h("textarea", { rows: 4, value: p.system ?? "", placeholder: "Dodatkowe instrukcje tylko dla tej rozmowy" });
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
      h("section", h("h3", "Rozmowa"),
        field("Model", select(model(), models.map((m) => [m.id, m.name]), act((v) => change({ model: v })))),
        info.efforts.length ? field("Wysiłek", select(p.effort ?? "", [["", `Domyślny (${EFFORT[setting("claude.effort")].split(" —")[0].toLowerCase()})`], ...info.efforts.map((e) => [e, EFFORT[e]])], act((v) => setParam("effort", v)))) : null,
        field("Limit odpowiedzi (tokeny)", tokens), field("Instrukcje rozmowy", system, "Zmiana działa od następnej wiadomości.")),
      h("section", h("h3", "Projekt"),
        select(projectId() ?? "", [["", "Bez projektu"], ...state.lists.projects.map((x) => [x.id, x.name])], act((v) => change({ project_id: v || null }))),
        project && h("div.project-card", project.description && h("p", project.description), h("p.clamp", project.instructions || "Brak instrukcji"), h("small", `Pliki: ${project.files}`),
          h("button.button.small", { type: "button", onclick: act(() => editProject(project.id)) }, "Edytuj projekt"))),
      files.length ? h("section", h("h3", `Załączniki (${files.length})`), h("div.attachments.stack", files.map((a) => attachmentCard(a)))) : "",
      h("section", h("h3", "Zużycie"),
        state.usage ? [row("Wejście", number(state.usage.input + state.usage.cache_write)), row("Z pamięci podręcznej", number(state.usage.cache_read)), row("Wyjście", number(state.usage.output))] : h("p.muted", "Brak danych"),
        used && info.context ? h("div", { title: "Zajętość okna kontekstu po ostatniej odpowiedzi" }, h("div.meter", h("i", { style: { width: `${Math.min(100, used / info.context * 100)}%` } })), h("small", `Kontekst: ${number(used)} z ${number(info.context)} tokenów`)) : null,
        this.limits()));
  }

  limits() {
    const names = { requests: "Żądania", "input-tokens": "Tokeny wejścia", "output-tokens": "Tokeny wyjścia", tokens: "Tokeny" };
    const rows = Object.entries(names).filter(([k]) => state.limits[`${k}-limit`]).map(([k, label]) => h("div.pair", h("span", label), h("b", `${number(Number(state.limits[`${k}-remaining`]))} / ${number(Number(state.limits[`${k}-limit`]))}`)));
    const windows = { five_hour: "5 godzin", seven_day: "7 dni" };
    const plan = (state.limits.plan ?? []).filter((w) => windows[w.window]).map((w) => h("div", { title: w.resets ? `Odnowi się ${new Date(w.resets * 1000).toLocaleString("pl", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}` : "" },
      h("div.pair", h("span", windows[w.window]), h("b", `${Math.round(w.used * 100)}%`)), h("div.meter", h("i", { style: { width: `${Math.min(100, w.used * 100)}%` } }))));
    return h("div", plan.length ? [h("h4", "Wykorzystany limit planu"), plan] : null, rows.length ? [h("h4", "Pozostałe limity API (na minutę)"), rows] : null);
  }
}
