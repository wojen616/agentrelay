// Zadania delegowane i panel agentów. Używany w obu oknach.
import { locale, tr } from "./i18n.js";
import { act, ask, dialog, h, icon, number, toast } from "./dom.js";
import { render } from "./markdown.js";
import { call, on } from "./rpc.js";
import { openUsage, tightest, windowName } from "./codexUsage.js";
import { matches } from "./keys.js";
import { directory, loadDirectory, providerName, sameModel, workers } from "./providers.js";
import { setting } from "./state.js";
import { codex } from "./flavor.js";

const OPEN_ALL = ["queued", "paused", "starting", "running", "approval", "input", "rate_limited"];
export const OPERATIONS = ["read", "test", "write"];
export const KINDS = ["analyze", "review", "implement", "test", "docs", "debug", "consult", "plan"];
const OPEN = ["queued", "paused", "starting", "running", "approval", "rate_limited"]; // zadanie jeszcze przyjmuje instrukcje
const button = (label, run, cls = "") => h("button.button.small", { type: "button", class: cls, onclick: act(run) }, label);
const clock = (t) => new Date(t * 1000).toLocaleString(locale, { hour: "2-digit", minute: "2-digit" });

export function duration(from, to) {
  if (!from) return "";
  const s = Math.max(0, Math.round((to || Date.now() / 1000) - from));
  return s < 60 ? `${s} s` : s < 3600 ? `${Math.floor(s / 60)} min ${s % 60} s` : `${Math.floor(s / 3600)} h ${Math.floor(s % 3600 / 60)} min`;
}

/** Etap, nie wymyślony procent: tyle naprawdę wiadomo. */
export function stageText(stage) {
  if (!stage) return "";
  if (stage.startsWith("op:") || stage.startsWith("tool:")) return stage.slice(stage.indexOf(":") + 1);
  return tr(`stage.${stage}`);
}

export const statusLine = (t) => [tr(`status.${t.status}`), stageText(t.stage), t.started_at ? duration(t.started_at, t.finished_at) : "",
  t.status === "rate_limited" && t.resume_at ? tr("codex.until", { when: clock(t.resume_at) }) : "", t.integration ? tr(`integration.${t.integration}`) : ""]
  .filter(Boolean).join(" · ");

/** Kto zlecił i kto wykonuje: prawdziwi dostawcy, nie domyślna para. */
const route = (t) => t.initiator ? `${providerName(t.initiator)} → ${providerName(t.provider)}` : providerName(t.provider);

export function taskRow(t, onclick, current = false) {
  return h("button.task-row", { type: "button", class: `${t.status}${current ? " current" : ""}`, onclick },
    h("span.name", t.title),
    h("span.meta", h("span.status-dot"), h("span", `${route(t)} · ${tr(`operation.${t.operation}`)}`)),
    h("span.meta", h("span.grow", statusLine(t))),
    t.full_access && h("span.meta.consent-mark", icon("shield"), h("span", tr("codex.full_access"))),
    t.cwd && h("span.meta.path", t.cwd),
    t.error && h("span.meta.bad", t.error.message));
}

/** Zgoda w trakcie pracy lub przed startem. */
/** `shown`: widok pokazuje też treść zlecenia, więc zgoda dotyczy dokładnie jej. */
export function approval(t, { shown = false } = {}) {
  if (t.status !== "approval") return null;
  // Każda prośba ma numer: powtórzone albo spóźnione kliknięcie nie zatwierdzi następnej.
  const answer = (method, extra = {}) => () => call(method, { id: t.id, ask: t.ask ? t.ask.id : t.ask_id, ...extra });
  const seen = shown && !t.ask && t.context_seen ? { context_seen: t.context_seen } : {};
  // Test bez piaskownicy: pełna zgoda nie obejmie poleceń, więc jej nie proponujemy.
  return h("div.approval", { role: "alert" },
    h("b", t.ask ? tr(`ask.${t.ask.tool}`) : tr("codex.approve_start", { operation: tr(`operation.${t.operation}`) })),
    h("pre", { tabindex: 0 }, t.ask ? t.ask.detail : t.cwd || tr("codex.no_folder_needed")),
    h("div.actions",
      button(tr("codex.ask_deny"), answer("codex.task_reject"), "deny"),
      !t.ask && t.cwd && button(tr("codex.allow_folder"), answer("codex.task_approve", { remember: true, ...seen })),
      !t.asks_each_command && button(tr("codex.ask_all"), answer("codex.task_approve", { everything: true, ...seen }), "everything"),
      button(tr("codex.ask_once"), answer("codex.task_approve", seen), "primary once")),
    t.asks_each_command && h("small.muted", tr("task.asks_each_command")));
}

/** Dyskretny znak pełnej zgody z cofnięciem. */
export function consent(t) {
  return t.full_access ? h("div.consent", { role: "status" }, icon("shield"), h("span.grow", tr("codex.full_access_hint")),
    button(tr("codex.revoke"), () => call("codex.task_revoke", { id: t.id }), "revoke")) : null;
}

export function instructions(t) {
  return t.instructions?.length ? h("ol.instructions", { "aria-label": tr("codex.instructions") }, t.instructions.map((i) => h("li", { class: i.status },
    h("span.grow", i.text), h("small", tr(`codex.instruction_${i.status}`))))) : null;
}

// Pole żyje dłużej niż widok zadania, który rysuje się od nowa po każdej zmianie: tekst i kursor zostają.
const inputs = new Map();

/** Dodatkowe instrukcje dla działającego zadania i osobny przycisk zatrzymania. `place`: gdzie stoi to pole. */
export function taskInput(t, place) {
  const key = `${place}:${t.id}`, open = OPEN.includes(t.status);
  let box = inputs.get(key);
  if (!box) {
    if (!open) return null;
    const input = h("textarea", { rows: 2, placeholder: tr("codex.instruction_placeholder"), "aria-label": tr("codex.instruction_placeholder"), spellcheck: "false" });
    const note = h("p.muted", { hidden: true }, tr("codex.task_over"));
    const send = h("button.send", { type: "button", title: tr("codex.instruction_send"), "aria-label": tr("codex.instruction_send") }, icon("send"));
    const stop = h("button.button.small.danger.stop-task", { type: "button", onclick: act(() => call("codex.task_cancel", { id: t.id })) }, icon("stop"), h("span", tr("codex.stop_task")));
    // Ten sam przycisk: wysyła instrukcję, a gdy zadanie jeszcze jej nie uwzględniło, jest czerwonym FORCE.
    const forceState = () => {
      if (box.over || !["running", "approval"].includes(box.task.status)) return "";
      if (box.inflight) return "force";
      const open = (box.task.instructions ?? []).filter((i) => i.status === "waiting" || i.status === "sent");
      return open.some((i) => !i.forced) ? "force" : open.length ? "forcing" : "";
    };
    const draw = () => {
      const force = forceState();
      send.replaceChildren(force ? h("b", tr("composer.force")) : icon("send"));
      send.classList.toggle("force", !!force);
      send.title = tr(force ? "composer.force_hint" : "codex.instruction_send");
      send.setAttribute("aria-label", force ? tr("composer.force") : tr("codex.instruction_send"));
      send.disabled = force ? force === "forcing" : box.sending || box.over || !input.value.trim();
    };
    const force = act(async () => {
      await box.inflight;
      await call("codex.task_force", { id: t.id });
    });
    const submit = act(async () => {
      const text = input.value;
      if (box.sending || box.over || !text.trim()) return;
      box.sending = true;
      const sent = call("codex.task_interject", { id: t.id, text });
      box.inflight = sent.catch(() => {});
      draw();
      try {
        await sent;
        if (input.value === text) input.value = "";
      } finally { box.sending = false; box.inflight = null; draw(); }
    });
    send.onclick = () => forceState() === "force" ? force() : submit();
    input.addEventListener("input", draw);
    input.addEventListener("keydown", (e) => {
      if (e.isComposing) return;
      if (matches(e, "send") || (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.altKey && setting("composer.enter_sends"))) { e.preventDefault(); e.stopPropagation(); submit(); }
    });
    box = h("div.task-composer", note, input, h("div.composer-bar",
      h("span.grow"), stop, send));
    Object.assign(box, { input, note, stop, draw, submit });
    inputs.set(key, box);
  }
  box.task = t;
  box.over = !open;
  box.note.hidden = open;
  box.stop.hidden = !open;
  box.draw();
  // Skończone zadanie bez niewysłanego tekstu nie potrzebuje już pola.
  if (!open && !box.input.value.trim()) { inputs.delete(key); return null; }
  return box;
}

/** Przerysowanie nie może zabrać kursora z pola instrukcji. */
export function keepFocus(draw) {
  const focused = document.activeElement;
  draw();
  if (focused?.closest?.(".task-composer") && focused.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
}

function diffView(text) {
  return h("pre.diff", { tabindex: 0 }, text.split("\n").map((line) => h("span", { class: line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff ") ? "head"
    : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : line.startsWith("@@") ? "hunk" : "" }, `${line}\n`)));
}

export async function openDiff(id, done) {
  const state = await call("codex.task_diff", { id });
  const d = dialog(tr("codex.changes"), { wide: true });
  const problems = [state.conflicts.length && tr("codex.conflict_dirty", { files: state.conflicts.join(", ") }),
    state.outside.length && tr("codex.conflict_scope", { files: state.outside.join(", ") }), !state.applies && tr("codex.conflict_apply")].filter(Boolean);
  d.body.append(h("p.muted", state.stat),
    h("ul.files", state.files.map((f) => h("li", `${f.status}  ${f.path}`))),
    ...problems.map((p) => h("p.problem", p)),
    diffView(state.diff),
    h("div.actions",
      button(tr("codex.discard"), async () => { if (await ask(tr("codex.discard"), { text: tr("codex.discard_text"), ok: tr("codex.discard"), danger: true })) { await call("codex.task_discard", { id }); d.close(); done?.(); } }, "danger"),
      !state.conflicts.length && state.applies && button(tr("codex.apply"), async () => {
        if (state.outside.length && !await ask(tr("codex.apply"), { text: tr("codex.outside_text", { files: state.outside.join(", ") }), ok: tr("codex.apply"), danger: true })) return;
        const files = await call("codex.task_apply", { id, allow_outside: state.outside.length > 0 });
        toast(tr("codex.applied", { count: files.length })); d.close(); done?.();
      }, "primary")));
}

/** Szczegóły zadania: co poszło do OpenAI, przebieg, wynik i zmiany. */
export function taskDetail(t, handoff, input = null) {
  const output = h("div.markdown");
  if (t.output?.text) render(output, t.output.text);
  const section = (title, body, open = false) => h("details.thinking", { open }, h("summary", title), body);
  return h("div.task-detail", { "data-task": t.id },
    h("h2", t.title),
    h("p.muted", `${t.source === "user" ? tr("codex.from_you") : tr("codex.from_agent", { name: t.initiator ? providerName(t.initiator) : tr("roles.consultant_short") })} · ${tr(`kind.${t.kind}`)} · ${tr(`operation.${t.operation}`)} · ID ${t.id}`),
    h("p.muted", [providerName(t.provider), t.model, t.effort].filter(Boolean).join(" · ")),
    t.output?.model && !sameModel(t.output.model, t.model) && h("p.muted", tr("roles.actual", { requested: t.model || tr("roles.model_default"), actual: t.output.model })),
    h("p", statusLine(t)),
    t.cwd && h("p.muted", t.worktree ? tr("codex.worktree_at", { path: t.cwd, branch: t.branch }) : t.cwd),
    t.files.length > 0 && h("p.muted", tr("codex.scope", { files: t.files.join(", ") })),
    consent(t),
    approval(t, { shown: true }),
    instructions(t),
    input,
    t.error && h("p.problem", { role: "alert" }, t.error.message),
    h("div.actions",
      OPEN_ALL.includes(t.status) && button(tr("common.cancel"), () => call("codex.task_cancel", { id: t.id }), "danger"),
      ["failed", "cancelled", "blocked", "rate_limited", "interrupted", "disconnected"].includes(t.status) && button(tr("chat.retry"), () => call("codex.task_retry", { id: t.id })),
      t.integration === "pending" && !["running", "queued"].includes(t.status) && button(tr("codex.review_changes"), () => openDiff(t.id), "primary"),
      t.output?.text && button(tr("common.copy"), () => call("clipboard.write", { text: t.output.text })),
      t.output?.text && handoff && button(tr("codex.send_to_claude"), () => handoff(`${tr("codex.result_of", { title: t.title })}\n\n${t.output.text}`))),
    t.context_changed && h("p.muted", tr("task.context_changed")),
    section(tr("codex.sent"), h("pre.sent", { tabindex: 0 }, t.sent)),
    t.output?.ops?.length ? section(tr("codex.operations", { count: t.output.ops.length }), h("div.ops", opList(t.output.ops))) : null,
    t.output?.thinking ? section(tr("codex.reasoning"), h("pre.sent", { tabindex: 0 }, t.output.thinking)) : null,
    output,
    t.result?.not_visible_to_codex?.length ? h("p.muted", tr("codex.not_visible", { files: t.result.not_visible_to_codex.join(", ") })) : null,
    t.tokens?.total ? h("p.muted", tr("codex.task_tokens", { input: number(t.tokens.total.inputTokens ?? 0), output: number(t.tokens.total.outputTokens ?? 0), model: t.model || tr("codex.default") })) : null);
}

export function opList(ops) {
  return ops.map((op) => h("details.op", { class: op.status === "failed" || op.status === "declined" || op.exit ? "failed" : "" },
    h("summary", h("code", op.label.slice(0, 200) || op.type), h("small", [op.status ? tr(`op.${op.status}`) : "", op.exit !== undefined && op.exit !== null ? `exit ${op.exit}` : ""].filter(Boolean).join(" · "))),
    op.output && h("pre", { tabindex: 0 }, op.output)));
}

/** Formularz zlecenia. Pokazuje dokładnie to, co trafi do OpenAI. */
export function taskForm(defaults = {}) {
  const d = dialog(tr("codex.delegate"), { wide: true });
  let folder = null;
  const title = h("input", { type: "text", value: defaults.title ?? "", "aria-label": tr("codex.task_title_label") });
  const goal = h("textarea", { rows: 4, value: defaults.goal ?? "", "aria-label": tr("codex.goal") });
  const context = h("textarea", { rows: 4, value: defaults.context ?? "", "aria-label": tr("codex.context_label") });
  // Automatyczny skrót jest osobno: przy polityce „tylko treść zadania” nie trafia do wykonawcy.
  let brief = defaults.brief ?? "";
  const carried = brief && h("details.thinking.brief", h("summary", tr("codex.with_context")), h("pre.sent", { tabindex: 0 }, brief),
    button(tr("codex.drop_context"), () => { brief = ""; carried.remove(); preview.hidden = true; contextSeen = ""; }));
  const criteria = h("textarea", { rows: 2, "aria-label": tr("codex.criteria") });
  const files = h("input", { type: "text", "aria-label": tr("codex.files"), placeholder: "src/, tests/test_x.py" });
  const operation = h("select", { "aria-label": tr("codex.operation") }, OPERATIONS.map((o) => h("option", { value: o }, tr(`operation.${o}`))));
  const kind = h("select", { "aria-label": tr("codex.kind") }, KINDS.map((k) => h("option", { value: k }, tr(`kind.${k}`))));
  operation.value = defaults.operation ?? "read";
  kind.value = defaults.kind ?? "analyze";
  // Wykonawca: puste pola biorą to, co przypisano do roli.
  const role = h("select", { "aria-label": tr("roles.role") }), provider = h("select", { "aria-label": tr("center.provider") }), model = h("select", { "aria-label": tr("roles.model") });
  const models = () => model.replaceChildren(h("option", { value: "" }, tr("roles.model_default")), ...(directory.providers.find((p) => p.id === provider.value)?.models ?? []).map((m) => h("option", { value: m.id }, m.name)));
  provider.addEventListener("change", models);
  loadDirectory().then(() => {
    role.replaceChildren(...directory.roles.roles.map((r) => h("option", { value: r.id }, r.label)));
    role.value = defaults.role ?? "worker";
    provider.replaceChildren(h("option", { value: "" }, tr("roles.auto")), ...workers().map((p) => h("option", { value: p.id }, p.name)));
    models();
  }).catch(() => {});
  const executor = () => ({ role: role.value || "worker", provider: provider.value, model: model.value });
  const where = h("span.muted", defaults.folder || (defaults.project_id ? tr("codex.project_folder") : tr("codex.default_folder")));
  const preview = h("pre.sent", { hidden: true, tabindex: 0 });
  let contextSeen = ""; // odcisk tego, co jest w podglądzie
  const spec = () => ({ goal: goal.value, context: context.value, brief, criteria: criteria.value, operation: operation.value, kind: kind.value,
    files: files.value.split(",").map((f) => f.trim()).filter(Boolean), attachments: defaults.attachments ?? [] });
  const field = (label, el) => h("label.field", h("span", label), el);
  d.body.append(field(tr("codex.task_title_label"), title), field(tr("codex.goal"), goal), field(tr("codex.context_label"), context), ...(carried ? [carried] : []),
    field(tr("codex.criteria"), criteria), field(tr("codex.files"), files),
    h("div.inline-form", field(tr("codex.kind"), kind), field(tr("codex.operation"), operation)),
    h("div.inline-form", field(tr("roles.role"), role), field(tr("center.provider"), provider), field(tr("roles.model"), model)),
    h("div.actions", h("span.grow", where), button(tr("access.choose"), async () => { const c = await call("codex.task_folder"); if (c) { folder = c.token; where.textContent = c.path; } })),
    preview,
    h("div.actions",
      button(tr("codex.preview"), () => showPreview()),
      button(tr("codex.delegate"), async () => {
        const token = folder;
        folder = null;
        let task;
        try {
          task = await call("codex.task_create", { spec: spec(), title: title.value, folder: token ?? "", project_id: defaults.project_id ?? null, conversation_id: defaults.conversation_id ?? null, source_chat: defaults.source_chat ?? null, answer_to: defaults.answer_to ?? null, from_chat: defaults.from_chat ?? !!defaults.done, options: defaults.options ?? null, module: codex ? "codex" : "claude", context_seen: contextSeen, ...executor() });
        } catch (error) { // np. od obejrzenia podglądu doszła nowa treść: pokazujemy ją przed wysłaniem
          folder = token;
          if (!preview.hidden) await showPreview();
          throw error;
        }
        d.close();
        toast(tr("codex.task_added"));
        await defaults.done?.(task);
      }, "primary")));
  async function showPreview() {
    const found = await call("codex.task_preview", { spec: spec(), title: title.value, folder: folder ?? "", project_id: defaults.project_id ?? null, conversation_id: defaults.conversation_id ?? null, source_chat: defaults.source_chat ?? null, ...executor() });
    preview.textContent = found.text;
    contextSeen = found.context_seen;
    preview.hidden = false;
  }
  goal.focus();
}

/** Druga opinia (jeden wykonawca) albo porównanie (kilku) tego samego problemu; zadania tylko czytają. */
export function opinionForm({ question = "", context = "", conversation_id = null, project_id = null } = {}) {
  const d = dialog(tr("opinion.title"), { wide: true });
  const goal = h("textarea", { rows: 3, value: question, "aria-label": tr("opinion.question") });
  const material = h("textarea", { rows: 6, value: context, "aria-label": tr("opinion.context") });
  const who = h("div.inline-form.opinion-who");
  const summarize = h("input", { type: "checkbox", checked: true });
  loadDirectory().then(() => who.replaceChildren(...workers().map((p) => h("label.check", h("input", { type: "checkbox", value: p.id }), " ", p.name)))).catch(() => {});
  const field = (label, el) => h("label.field", h("span", label), el);
  d.body.append(h("p.muted", tr("opinion.help")), field(tr("opinion.question"), goal), field(tr("opinion.context"), material),
    h("div.field", h("span", tr("opinion.who")), who), h("label.check", summarize, " ", tr("opinion.summarize")),
    h("div.actions", button(tr("opinion.send"), async () => {
      const providers = [...who.querySelectorAll("input:checked")].map((box) => box.value);
      if (!providers.length) return toast(tr("opinion.none"));
      const place = { conversation_id, project_id };
      if (providers.length === 1) await call("tasks.opinion", { question: goal.value, context: material.value, provider: providers[0], ...place });
      else await call("tasks.compare", { goal: [goal.value, material.value].filter((x) => x.trim()).join("\n\n"), providers, summarize: summarize.checked, ...place });
      d.close();
      toast(tr("codex.task_added"));
    }, "primary")));
  goal.focus();
}

let dashboard = null;

/** Panel agentów: co robi Claude, co robi Codex, co czeka. */
export function openDashboard(openTask) {
  if (dashboard) return;
  const d = dialog(tr("codex.dashboard"), { wide: true, onclose: () => { dashboard = null; clearInterval(timer); } });
  d.el.classList.add("dashboard");
  let data = null, open = null;
  const draw = async () => {
    const fresh = await call("codex.tasks");
    const detail = open ? await call("codex.task", { id: open }) : null;
    data = fresh;
    const top = d.body.scrollTop;
    const group = (title, statuses) => {
      const rows = data.tasks.filter((t) => statuses.includes(t.status));
      return rows.length ? [h("h3", `${title} (${rows.length})`), ...rows.map((t) => taskRow(t, act(async () => { open = open === t.id ? null : t.id; await draw(); }), open === t.id))] : [];
    };
    const w = tightest(data.usage);
    keepFocus(() => d.body.replaceChildren(...[
      h("div.actions",
        h("span.grow", w ? tr("codex.limit_line", { name: windowName(w), left: Math.round(w.left) }) : tr("codex.no_limits")),
        button(tr("codex.limits"), () => openUsage(() => data.usage)),
        button(data.paused ? tr("codex.resume") : tr("codex.pause"), async () => { await call("codex.pause", { on: !data.paused }); await draw(); }),
        data.active && button(tr("codex.new_task"), () => taskForm())),
      h("h3", tr("codex.claude_now")),
      ...(data.claude.length ? data.claude.map((c) => h("div.task-row.running", h("span.name", c.title || tr("common.new_chat")),
        h("span.meta", h("span.status-dot"), h("span", [c.thread_of ? tr("common.thread") : providerName(c.provider), c.asking ? tr("thread.asking") : stageText(c.stage), duration(c.since)].filter(Boolean).join(" · ")))))
        : [h("p.muted", tr("codex.claude_idle"))]),
      ...group(tr("codex.waiting_approval"), ["approval", "input"]),
      ...group(tr("codex.running"), ["starting", "running"]),
      ...group(tr("codex.queue"), ["queued", "paused", "rate_limited"]),
      ...group(tr("codex.finished"), ["completed", "failed", "blocked", "cancelled", "interrupted", "disconnected"]),
      !data.tasks.length && h("p.muted", tr("codex.no_tasks")),
      detail ? h("hr") : null,
      detail ? taskDetail(detail, openTask, taskInput(detail, "dashboard")) : null].filter(Boolean)));
    d.body.scrollTop = top;
  };
  dashboard = act(draw);
  const timer = setInterval(() => data && (data.claude.length || data.tasks.some((t) => t.status === "running")) && dashboard(), 5000);
  dashboard();
}
on("codex_tasks", () => dashboard?.());
on("generation", () => dashboard?.());
