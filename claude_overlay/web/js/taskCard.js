// Karta zadania Workera w rozmowie: stan, zgody i instrukcje na żywo, a po zakończeniu dalsze kroki.
// Raport jest zwykłą treścią wiadomości pod którą karta stoi.
import { tr } from "./i18n.js";
import { act, h } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { approval, consent, instructions, keepFocus, openDiff, statusLine, taskInput } from "./codexTasks.js";
import { OPEN_STATUSES } from "./modes.js";

const cards = new Set();
const button = (label, run, cls = "") => h("button.button.small", { type: "button", class: cls, onclick: act(run) }, label);

async function fill(el) {
  const ticket = el.ticket = (el.ticket ?? 0) + 1;
  const t = await call("codex.task", { id: el.dataset.task }).catch(() => null);
  if (!t || ticket !== el.ticket || el.closest("[hidden]")) return; // ukryta karta nie zabiera pola widokowi zadania
  const open = OPEN_STATUSES.includes(t.status);
  el.className = `task-card ${t.status}`;
  keepFocus(() => el.replaceChildren(...[
    h("div.task-card-head", h("span.status-dot"), h("b", `Worker · ${t.title}`), h("small", { role: "status" }, statusLine(t))),
    consent(t), approval(t), instructions(t),
    open ? taskInput(t, "view") : null,
    h("div.actions",
      ["failed", "cancelled", "blocked", "rate_limited"].includes(t.status) && button(tr("chat.retry"), () => call("codex.task_retry", { id: t.id })),
      t.integration === "pending" && !["running", "queued"].includes(t.status) && button(tr("codex.review_changes"), () => openDiff(t.id), "primary"),
      button(tr("codex.task_details"), () => emit("task-details", t.id)),
      // Nic nie przełącza się samo: po zadaniu to użytkownik wybiera, z kim rozmawia dalej.
      !open && el.choices && h("span.choose",
        button(tr("codex.discuss"), () => emit("mode-request", "chat"), "discuss"),
        button(tr("codex.continue_worker"), () => emit("mode-request", "worker"), "continue-worker")))].filter(Boolean)));
}

/** `choices`: w głównym oknie Codexa karta proponuje, co dalej. */
export function taskCard(id, { choices = false } = {}) {
  const el = h("div.task-card", { "data-task": id });
  el.choices = choices;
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
