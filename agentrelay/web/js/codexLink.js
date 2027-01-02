// Codex w oknie Claude: przyciski w nagłówku, akcje przy wiadomościach, przekazywanie treści i ustawienia.
import { tr } from "./i18n.js";
import { authorOf, reviewer } from "./review.js";
import { act, h, icon, toast } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { openDashboard, taskForm } from "./codexTasks.js";
import { openUsage, tightest, usageBadge } from "./codexUsage.js";
import { state } from "./state.js";
import { codex } from "./flavor.js";
import { openReview } from "./reviewStatus.js";

const enabled = () => !!state.codex?.enabled;
const active = () => !!state.codex?.active;
const openWindow = act(() => call("codex.window", { action: "open" }));
const limits = () => openUsage(() => state.codex.usage);
const dashboard = () => openDashboard();

/** Pozycje menu „⋯” nakładki: w wąskim nagłówku nie ma miejsca na stałe przyciski. */
export function menuItems() {
  if (!enabled() || !state.codex.info.installed) return [];
  const w = tightest(state.codex.usage);
  return [{ icon: "codex", label: tr("codex.open"), note: w ? tr("codex.left", { value: Math.round(w.left) }) : tr("codex.na"), run: openWindow },
    { icon: "activity", label: tr("codex.dashboard"), run: dashboard }, { icon: "info", label: tr("codex.limits"), run: limits }];
}

/** Przyciski nagłówka. W nakładce przycisk pojawia się tylko, gdy coś wymaga uwagi. */
export function headerButtons(compact) {
  const dot = h("span.dot"), counter = h("span.counter", { hidden: true });
  const main = h("button.icon-button.with-counter.codex-button", { type: "button", onclick: openWindow }, icon("codex"), h("span.state", dot), counter);
  const badge = h("button.usage-badge", { type: "button", onclick: limits });
  const panel = h("button.icon-button", { type: "button", title: tr("codex.dashboard"), "aria-label": tr("codex.dashboard"), onclick: dashboard }, icon("activity"));
  const el = h("span.codex-header", main, ...(compact ? [] : [badge, panel]));
  const draw = () => {
    const c = state.codex;
    el.hidden = !enabled();
    if (!c) return;
    const busy = c.running + c.approval;
    if (compact) el.hidden ||= !(busy || c.review || active() && ["orange", "red"].includes(c.usage.level));
    dot.className = `dot ${active() ? "on" : "off"}`;
    main.title = active() ? tr("codex.open") : tr("codex.unavailable");
    main.setAttribute("aria-label", main.title);
    counter.hidden = !busy && !c.review;
    counter.textContent = String(busy || c.review);
    counter.classList.toggle("attention", c.approval > 0);
    badge.hidden = !active();
    usageBadge(badge, c.usage);
  };
  draws.add(draw);
  draw();
  return el;
}
const draws = new Set();
const redraw = () => draws.forEach((draw) => draw());

/** Zaznaczony tekst, jeśli należy do tej wiadomości. */
export function selected(id) {
  const selection = getSelection();
  const node = selection.anchorNode?.parentElement?.closest(".message");
  return node?.dataset.id === id ? String(selection).trim() : "";
}

export function messageActions(cid, m, projectId, pane) {
  if (m.status === "streaming" || !m.text && !m.attachments.length) return [];
  // Prośba o review idzie do roli Recenzenta, więc nie zależy od tego, czy działa Codex.
  const askReview = !pane.isCodex && m.role === "assistant" && reviewer(projectId, authorOf(m.model)).ready &&
    { icon: "check", label: tr("codex.ask_review"), run: async () => { await call("codex.review_message", { conversation: cid, message: m.id }); toast(tr("codex.task_added"), "info", dashboard); } };
  if (!active()) return askReview ? [askReview] : [];
  const delegate = { icon: "activity", label: tr("codex.delegate_to"), run: () => taskForm({ goal: m.role === "user" ? m.text : "", context: m.role === "user" ? "" : m.text, project_id: projectId,
    conversation_id: pane.isCodex ? null : cid, source_chat: pane.isCodex && !pane.panel ? cid : null }) };
  if (pane.isCodex) return [delegate]; // w oknie Codexa „wyślij do Codexa” i przegląd przez Codexa nie mają sensu
  const fragment = selected(m.id);
  const send = { icon: "codex", label: tr(fragment ? "codex.send_fragment" : "codex.send_to_codex"), run: () => call("codex.from_claude", { conversation: cid, message: m.id, fragment }) };
  return [send,
    askReview,
    delegate,
  ];
}

export const showTask = act((id) => call("codex.show_task", { id }));

/** Z okna Codexa: domyślnie tekst trafia tylko do edytora Claude; `run` wysyła od razu. */
export async function toClaude(text, attachments = [], options = {}) {
  if (!text.trim() && !attachments.length) return toast(tr("common.empty_message"), "error");
  await call("codex.to_claude", { text, attachments, ...options });
}

on("codex_state", (s) => { state.codex = s; redraw(); emit("codex-changed"); });
on("codex_usage", (usage) => { if (state.codex) { state.codex.usage = usage; redraw(); } });
on("codex_tasks", (c) => { if (state.codex) { Object.assign(state.codex, { running: c.running, queued: c.queued, approval: c.approval, review: c.review, paused: c.paused }); redraw(); } });
// Okno Codexa korzysta z części modułów czatu i ma własne powiadomienia; bez tego warunku szłyby podwójnie.
if (new URLSearchParams(location.search).get("view") !== "codex") on("codex_note", (n) => toast(n.text, "info", n.review ? act(() => openReview(n.review)) : n.task ? dashboard : undefined));
