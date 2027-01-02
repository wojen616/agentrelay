// Wynik zadania: artefakty z podglądem i działania na nim. Wspólne dla karty w rozmowie i Task Center.
// Pokazujemy tylko to, co aplikacja ma jako plik; przycisk działania istnieje tylko wtedy, gdy ma co zrobić.
import { tr } from "./i18n.js";
import { act, ask, bytes, dialog, h, icon, menu, toast } from "./dom.js";
import { render } from "./markdown.js";
import { call, emit } from "./rpc.js";
import { openDiff } from "./codexTasks.js";
import { providerName, workers } from "./providers.js";

const button = (label, run, cls = "") => h("button.button.small", { type: "button", class: cls, onclick: run.length ? run : act(run) }, label);
// Miniatury: karta rysuje się po każdej zmianie zadania, więc plik czytamy raz. Pamiętamy tylko ostatnio używane;
// dużego podglądu wcale, żyje tyle co jego okno.
export const THUMBNAILS = 40;
export const previews = new Map();

export async function preview(artifact, large = false) {
  const read = () => call("artifacts.preview", { id: artifact.id, large });
  if (large) return read();
  const found = previews.get(artifact.id) ?? read();
  previews.delete(artifact.id); // na koniec kolejki: Map pamięta kolejność wstawiania
  previews.set(artifact.id, found);
  if (previews.size > THUMBNAILS) previews.delete(previews.keys().next().value);
  return found;
}

async function enlarge(artifact) {
  const data = await preview(artifact, true);
  const d = dialog(artifact.name, { wide: true });
  d.el.classList.add("artifact-view");
  if (data.image) d.body.append(h("img.artifact-full", { src: data.image, alt: artifact.name }));
  else if (data.text !== undefined) {
    if (artifact.name.toLowerCase().endsWith(".md")) { const box = h("div.markdown"); render(box, data.text); d.body.append(box); }
    else d.body.append(artifact.kind === "diff" ? diffText(data.text) : h("pre.sent", { tabindex: 0 }, data.text));
    if (data.truncated) d.body.append(h("p.muted", tr("result.truncated")));
  } else d.body.append(h("p.muted", tr("result.no_preview")));
  d.body.append(h("div.actions", button(tr("result.folder"), () => call("artifacts.open", { id: artifact.id, folder: true })),
    button(tr("result.open"), () => call("artifacts.open", { id: artifact.id }), "primary")));
}

const diffText = (text) => h("pre.diff", { tabindex: 0 }, text.split("\n").map((line) => h("span", { class: line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff ") ? "head"
  : line.startsWith("+") ? "add" : line.startsWith("-") ? "del" : line.startsWith("@@") ? "hunk" : "" }, `${line}\n`)));

export function gallery(task) {
  if (!task.artifacts?.length) return null;
  return h("ul.artifacts", { "aria-label": tr("result.artifacts") }, task.artifacts.map((a) => {
    const thumb = h("button.artifact-thumb", { type: "button", title: tr("result.preview"), "aria-label": `${tr("result.preview")}: ${a.name}`, onclick: act(() => enlarge(a)) }, icon("file"));
    if (a.kind === "image") preview(a).then((d) => { if (d.image) thumb.replaceChildren(h("img", { src: d.image, alt: a.name })); }).catch(() => {});
    return h("li.artifact", { class: a.kind }, thumb, h("span.grow", h("b", a.name), h("small", [tr(`result.kind_${a.kind}`), bytes(a.size), a.attempt !== task.current_attempt && tr("result.attempt", { attempt: a.attempt })].filter(Boolean).join(" · "))),
      a.kind === "build" ? null : button(tr("result.open"), () => call("artifacts.open", { id: a.id })),
      button(tr("result.folder"), () => call("artifacts.open", { id: a.id, folder: true })),
      a.durable === false && h("small.problem", tr("result.not_durable")));
  }));
}

/** Raport wykonawcy w rozwijanym bloku; stan otwarcia przeżywa przerysowanie karty. */
const opened = new Set();
export function report(task) {
  const r = task.result;
  if (!r) return null;
  const parts = [r.report && r.report !== r.summary ? r.report : "",
    ...["findings", "tests", "errors", "next_steps"].filter((k) => r[k]?.length).map((k) => `**${tr(`codex.result_${k}`)}**\n${r[k].map((i) => `- ${i}`).join("\n")}`),
    r.files_changed?.length ? `**${tr("codex.work_files")}**\n${r.files_changed.map((f) => `- \`${f}\``).join("\n")}` : ""].filter(Boolean);
  if (!parts.length) return null;
  const body = h("div.markdown");
  const box = h("details.thinking.result-report", { open: opened.has(task.id) }, h("summary", icon("right"), tr("result.details")), body);
  const fill = () => { if (box.open && !body.childElementCount) render(body, parts.join("\n\n")); };
  box.addEventListener("toggle", () => { box.open ? opened.add(task.id) : opened.delete(task.id); fill(); });
  fill();
  return box;
}

/** Raporty wcześniejszych prób: ponowienie ich nie kasuje. */
export function attemptHistory(task) {
  if (!task.history?.length) return null;
  const key = `history:${task.id}`;
  const box = h("details.thinking.attempt-history", { open: opened.has(key) }, h("summary", icon("right"), tr("result.history_full")),
    task.history.map((past) => {
      const body = h("div.markdown");
      const r = past.result ?? {};
      render(body, [r.summary, r.report !== r.summary ? r.report : "", past.error?.message,
        ...["findings", "tests", "errors"].filter((k) => r[k]?.length).map((k) => `**${tr(`codex.result_${k}`)}**\n${r[k].map((i) => `- ${i}`).join("\n")}`)].filter(Boolean).join("\n\n"));
      return h("section", h("b", `${tr("result.attempt_n", { attempt: past.attempt })} · ${providerName(past.provider)} · ${tr(`status.${past.status}`)}`), body);
    }));
  box.addEventListener("toggle", () => { box.open ? opened.add(key) : opened.delete(key); });
  return box;
}

/** Wybór innego wykonawcy; `run` dostaje jego identyfikator. */
export function chooseProvider(anchor, current, run) {
  const found = workers();
  if (!found.length) return toast(tr("result.no_workers"), "error");
  menu(anchor, found.map((p) => ({ label: p.name, checked: p.id === current, run: () => run(p.id) })));
}

export async function askFix(task) {
  const review = task.kind === "review" && task.parent_id;
  const note = await ask(tr("result.fix_title"), { text: tr(review ? "result.fix_review_text" : "result.fix_text"), value: "", multiline: true, ok: tr("result.fix") });
  if (note === null || !review && !note.trim()) return;
  await call("tasks.fix", { id: task.id, note, verify: !!review });
  toast(tr("codex.task_added"));
}

/** Przekazanie dopiero po pokazaniu, kto i jak będzie pracował oraz które niezastosowane zmiany przejmie. */
export async function handoffTo(id, provider) {
  const plan = await call("tasks.handoff_preview", { id, provider });
  const lines = [tr("handoff.who", { name: plan.provider, operation: tr(`operation.${plan.operation}`) }), tr(`handoff.${plan.isolation}`),
    plan.count ? tr("handoff.takes", { count: plan.count, files: plan.files.join(", ") }) : tr("handoff.takes_none"),
    plan.running ? tr("handoff.stops") : ""].filter(Boolean);
  if (!await ask(tr("result.handoff"), { text: lines.join("\n"), ok: tr("result.handoff") })) return;
  await call("tasks.handoff", { id, provider });
  toast(tr("result.handed", { provider: plan.provider }));
}

/** Działania zależne od stanu zadania. */
export function actions(task) {
  const open = ["queued", "paused", "starting", "running", "approval", "input", "rate_limited"].includes(task.status);
  const retry = ["failed", "cancelled", "blocked", "rate_limited", "interrupted", "disconnected"].includes(task.status)
    || task.status === "completed" && ["partial", "unknown"].includes(task.outcome);
  const done = !open;
  return [
    task.status === "queued" && button(tr("result.pause"), () => call("tasks.hold", { id: task.id, on: true })),
    task.status === "paused" && button(tr("result.resume"), () => call("tasks.hold", { id: task.id, on: false })),
    open && button(tr("common.cancel"), () => call("codex.task_cancel", { id: task.id }), "danger"),
    task.can_resume && button(tr("result.resume_session"), () => call("tasks.resume", { id: task.id }), "resume-session"),
    retry && button(tr("chat.retry"), () => call("codex.task_retry", { id: task.id }), "retry"),
    retry && task.integration === "pending" && button(tr("result.fresh"), async () => {
      if (await ask(tr("result.fresh"), { text: tr("result.fresh_confirm"), ok: tr("result.fresh"), danger: true })) await call("codex.task_retry", { id: task.id, fresh: true });
    }, "danger"),
    task.can_open && button(tr("result.open_session"), async () => {
      const done = await call("tasks.open_session", { id: task.id });
      if (!done.opened) toast(tr("result.session_command", { command: done.command }), "error");
    }),
    task.integration === "pending" && !["running", "queued", "starting"].includes(task.status) && button(tr("codex.review_changes"), () => openDiff(task.id), "primary"),
    done && task.result && button(tr("result.discuss"), () => { call("tasks.seen", { id: task.id }); emit("discuss-task", task); }, "discuss"),
    done && task.status !== "cancelled" && button(tr("result.fix"), () => askFix(task), "fix"),
    done && task.result && button(tr("result.second"), (e) => chooseProvider(e.currentTarget, task.provider,
      act(async (provider) => { await call("tasks.review", { id: task.id, provider }); toast(tr("codex.task_added")); })), "review"),
    !["completed", "cancelled"].includes(task.status) && button(tr("result.handoff"), (e) => chooseProvider(e.currentTarget, task.provider,
      act((provider) => handoffTo(task.id, provider))), "handoff"),
  ].filter(Boolean);
}

/** Pytanie zadania do użytkownika z polem odpowiedzi; tekst przeżywa przerysowanie. */
const answers = new Map();
export function question(task) {
  if (task.status !== "input") return null;
  let box = answers.get(task.id);
  if (!box) {
    const input = h("textarea", { rows: 2, "aria-label": tr("result.answer"), placeholder: tr("result.answer") });
    const send = act(async () => { if (!input.value.trim()) return; await call("tasks.answer", { id: task.id, text: input.value }); answers.delete(task.id); });
    box = h("div.approval.task-question", { role: "alert" }, h("b"), input, h("div.actions", button(tr("result.answer_send"), send, "primary")));
    answers.set(task.id, box);
  }
  box.querySelector("b").textContent = task.question;
  return box;
}
