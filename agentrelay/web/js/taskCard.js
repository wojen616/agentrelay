// Karta zadania w rozmowie: stan, zgody i instrukcje na żywo, a po zakończeniu wynik i dalsze kroki.
// Raport jest zwykłą treścią wiadomości, pod którą karta stoi.
import { tr } from "./i18n.js";
import { act, h } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { approval, consent, instructions, keepFocus, statusLine, taskInput } from "./codexTasks.js";
import { OPEN_STATUSES } from "./modes.js";
import { actions, attemptHistory, gallery, question, report } from "./results.js";
import { directory, loadDirectory, providerColor, providerName } from "./providers.js";

const cards = new Set();
const button = (label, run, cls = "") => h("button.button.small", { type: "button", class: cls, onclick: act(run) }, label);

async function fill(el) {
  const ticket = el.ticket = (el.ticket ?? 0) + 1;
  if (!directory.providers.length) await loadDirectory().catch(() => {});
  const t = await call("codex.task", { id: el.dataset.task }).catch(() => null);
  if (!t || ticket !== el.ticket || el.closest("[hidden]")) return; // ukryta karta nie zabiera pola widokowi zadania
  const open = OPEN_STATUSES.includes(t.status);
  el.className = `task-card ${t.status}`;
  el.style.setProperty("--provider", providerColor(t.provider));
  keepFocus(() => el.replaceChildren(...[
    h("div.task-card-head", h("span.status-dot"), h("b", `${providerName(t.provider)} · ${t.title}`), h("small", { role: "status" }, statusLine(t))),
    consent(t), approval(t), question(t), instructions(t),
    gallery(t),
    el.report ? report(t) : null,
    attemptHistory(t),
    open && !["input", "paused"].includes(t.status) ? taskInput(t, "view") : null,
    h("div.actions",
      button(tr("codex.task_details"), () => emit("task-details", t.id)),
      ...actions(t).filter((b) => !el.choices || !b.classList.contains("discuss")),
      // Nic nie przełącza się samo: po zadaniu to użytkownik wybiera, z kim rozmawia dalej.
      !open && el.choices && h("span.choose",
        button(tr("codex.discuss"), () => emit("mode-request", "chat"), "discuss"),
        button(tr("codex.continue_worker"), () => emit("mode-request", "worker"), "continue-worker")))].filter(Boolean)));
}

/** `choices`: w głównym oknie Codexa karta proponuje, co dalej. `withReport`: tam, gdzie raportu nie ma w treści. */
export function taskCard(id, { choices = false, withReport = false } = {}) {
  const el = h("div.task-card", { "data-task": id });
  el.choices = choices;
  el.report = withReport;
  cards.add(el);
  fill(el);
  return el;
}

/** Po zmianie zadania albo powrocie do rozmowy. */
export function refreshCards(id) {
  for (const el of cards) {
    if (!el.isConnected) cards.delete(el);
    else if (!id || el.dataset.task === id) fill(el);
  }
}
on("codex_tasks", ({ task }) => refreshCards(task));
