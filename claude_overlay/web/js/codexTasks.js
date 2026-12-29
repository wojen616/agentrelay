// Zadania delegowane i panel agentów. Używany w obu oknach.
import { locale, tr } from "./i18n.js";
import { act, ask, dialog, h, number, toast } from "./dom.js";
import { render } from "./markdown.js";
import { call, on } from "./rpc.js";
import { openUsage, tightest, windowName } from "./codexUsage.js";

export const OPERATIONS = ["read", "test", "write"];
export const KINDS = ["analyze", "review", "implement", "test", "docs", "debug", "consult", "plan"];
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

const statusLine = (t) => [tr(`status.${t.status}`), stageText(t.stage), t.started_at ? duration(t.started_at, t.finished_at) : "",
  t.status === "rate_limited" && t.resume_at ? tr("codex.until", { when: clock(t.resume_at) }) : "", t.integration ? tr(`integration.${t.integration}`) : ""]
  .filter(Boolean).join(" · ");

export function taskRow(t, onclick, current = false) {
  return h("button.task-row", { type: "button", class: `${t.status}${current ? " current" : ""}`, onclick },
    h("span.name", t.title),
    h("span.meta", h("span.status-dot"), h("span", `${t.source === "claude" ? "Claude → Codex" : "Codex"} · ${tr(`operation.${t.operation}`)}`)),
    h("span.meta", h("span.grow", statusLine(t))),
    t.cwd && h("span.meta.path", t.cwd),
    t.error && h("span.meta.bad", t.error.message));
}

/** Zgoda w trakcie pracy lub przed startem. */
function approval(t) {
  if (t.status !== "approval") return null;
  return h("div.approval", { role: "alert" },
    h("b", t.ask ? tr(`ask.${t.ask.tool}`) : tr("codex.approve_start", { operation: tr(`operation.${t.operation}`) })),
    h("pre", { tabindex: 0 }, t.ask ? t.ask.detail : t.cwd || tr("codex.no_folder_needed")),
    h("div.actions",
      button(tr("ask.deny"), () => call("codex.task_reject", { id: t.id })),
      !t.ask && t.cwd && button(tr("codex.allow_folder"), () => call("codex.task_approve", { id: t.id, remember: true })),
      button(tr("ask.allow"), () => call("codex.task_approve", { id: t.id }), "primary")));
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
export function taskDetail(t, handoff) {
  const output = h("div.markdown");
  if (t.output?.text) render(output, t.output.text);
  const section = (title, body, open = false) => h("details.thinking", { open }, h("summary", title), body);
  return h("div.task-detail",
    h("h2", t.title),
    h("p.muted", `${t.source === "claude" ? tr("codex.from_claude_task") : tr("codex.from_you")} · ${tr(`kind.${t.kind}`)} · ${tr(`operation.${t.operation}`)} · ID ${t.id}`),
    h("p", statusLine(t)),
    t.cwd && h("p.muted", t.worktree ? tr("codex.worktree_at", { path: t.cwd, branch: t.branch }) : t.cwd),
    t.files.length > 0 && h("p.muted", tr("codex.scope", { files: t.files.join(", ") })),
    approval(t),
    t.error && h("p.problem", { role: "alert" }, t.error.message),
    h("div.actions",
      ["queued", "running", "approval", "rate_limited"].includes(t.status) && button(tr("common.cancel"), () => call("codex.task_cancel", { id: t.id }), "danger"),
      ["failed", "cancelled", "blocked", "rate_limited"].includes(t.status) && button(tr("chat.retry"), () => call("codex.task_retry", { id: t.id })),
      t.integration === "pending" && !["running", "queued"].includes(t.status) && button(tr("codex.review_changes"), () => openDiff(t.id), "primary"),
      t.output?.text && button(tr("common.copy"), () => call("clipboard.write", { text: t.output.text })),
      t.output?.text && handoff && button(tr("codex.send_to_claude"), () => handoff(`${tr("codex.result_of", { title: t.title })}\n\n${t.output.text}`))),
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
  const criteria = h("textarea", { rows: 2, "aria-label": tr("codex.criteria") });
  const files = h("input", { type: "text", "aria-label": tr("codex.files"), placeholder: "src/, tests/test_x.py" });
  const operation = h("select", { "aria-label": tr("codex.operation") }, OPERATIONS.map((o) => h("option", { value: o }, tr(`operation.${o}`))));
  const kind = h("select", { "aria-label": tr("codex.kind") }, KINDS.map((k) => h("option", { value: k }, tr(`kind.${k}`))));
  operation.value = defaults.operation ?? "read";
  kind.value = defaults.kind ?? "analyze";
  const where = h("span.muted", defaults.project_id ? tr("codex.project_folder") : tr("codex.default_folder"));
  const preview = h("pre.sent", { hidden: true, tabindex: 0 });
  const spec = () => ({ goal: goal.value, context: context.value, criteria: criteria.value, operation: operation.value, kind: kind.value,
    files: files.value.split(",").map((f) => f.trim()).filter(Boolean) });
  const field = (label, el) => h("label.field", h("span", label), el);
  d.body.append(field(tr("codex.task_title_label"), title), field(tr("codex.goal"), goal), field(tr("codex.context_label"), context),
    field(tr("codex.criteria"), criteria), field(tr("codex.files"), files),
    h("div.inline-form", field(tr("codex.kind"), kind), field(tr("codex.operation"), operation)),
    h("div.actions", h("span.grow", where), button(tr("access.choose"), async () => { const c = await call("codex.task_folder"); if (c) { folder = c.token; where.textContent = c.path; } })),
    preview,
    h("div.actions",
      button(tr("codex.preview"), async () => { preview.textContent = await call("codex.task_preview", { spec: spec(), title: title.value, project_id: defaults.project_id ?? null }); preview.hidden = false; }),
      button(tr("codex.delegate"), async () => {
        const token = folder;
        folder = null;
        await call("codex.task_create", { spec: spec(), title: title.value, folder: token ?? "", project_id: defaults.project_id ?? null, conversation_id: defaults.conversation_id ?? null });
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
    d.body.replaceChildren(...[
      h("div.actions",
        h("span.grow", w ? tr("codex.limit_line", { name: windowName(w), left: Math.round(w.left) }) : tr("codex.no_limits")),
        button(tr("codex.limits"), () => openUsage(() => data.usage)),
        button(data.paused ? tr("codex.resume") : tr("codex.pause"), async () => { await call("codex.pause", { on: !data.paused }); await draw(); }),
        data.active && button(tr("codex.new_task"), () => taskForm())),
      h("h3", tr("codex.claude_now")),
      ...(data.claude.length ? data.claude.map((c) => h("div.task-row.running", h("span.name", c.title || tr("common.new_chat")),
        h("span.meta", h("span.status-dot"), h("span", [c.thread_of ? tr("common.thread") : "Claude", c.asking ? tr("thread.asking") : stageText(c.stage), duration(c.since)].filter(Boolean).join(" · ")))))
        : [h("p.muted", tr("codex.claude_idle"))]),
      ...group(tr("codex.waiting_approval"), ["approval"]),
      ...group(tr("codex.running"), ["running"]),
      ...group(tr("codex.queue"), ["queued", "rate_limited"]),
      ...group(tr("codex.finished"), ["completed", "failed", "blocked", "cancelled"]),
      !data.tasks.length && h("p.muted", tr("codex.no_tasks")),
      detail ? h("hr") : null,
      detail ? taskDetail(detail, openTask) : null].filter(Boolean));
    d.body.scrollTop = top;
  };
  dashboard = act(draw);
  const timer = setInterval(() => data && (data.claude.length || data.tasks.some((t) => t.status === "running")) && dashboard(), 5000);
  dashboard();
}
on("codex_tasks", () => dashboard?.());
on("generation", () => dashboard?.());
