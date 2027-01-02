// Review pracy Claude przez Codexa: przycisk pod odpowiedzią i raport w rozmowie.
// Treść od modelu trafia do DOM wyłącznie jako tekst.
import { locale, tr } from "./i18n.js";
import { act, h, icon } from "./dom.js";
import { call, on } from "./rpc.js";
import { state } from "./state.js";

const PRIORITIES = ["critical", "high", "medium", "low"];
const chosen = new Map(); // review → numery zaznaczonych uwag; przetrwa przerysowanie
const opened = new Map(); // review → czy rozwinięty, gdy użytkownik sam to zmienił

// Raport jest przeczytany, gdy rozwinięty stoi na ekranie aktywnego okna.
const unseen = new Map(); // element raportu → {id, czy na ekranie}
const watcher = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    const found = unseen.get(entry.target);
    if (found) found.visible = entry.isIntersecting;
  }
  markSeen();
});
function markSeen() {
  for (const [el, { id, visible }] of unseen) {
    if (!el.isConnected) { unseen.delete(el); watcher.unobserve(el); }
    else if (visible && el.open && document.hasFocus() && document.visibilityState === "visible") {
      unseen.delete(el);
      watcher.unobserve(el);
      call("review.seen", { id }).catch(() => {});
    }
  }
}
window.addEventListener("focus", () => setTimeout(markSeen, 100));

/** Kliknięcie statusu na liście: rozwija raport, przewija do niego i go podświetla. */
on("show-review", (id) => {
  opened.set(id, true);
  let left = 150;
  const find = () => {
    const el = document.querySelector(`.review[data-review="${CSS.escape(id)}"]`);
    if (!el) { if (left--) setTimeout(find, 30); return; }
    el.open = true;
    setTimeout(() => {
      el.scrollIntoView({ block: "start" });
      el.classList.add("flash");
      setTimeout(() => el.classList.remove("flash"), 1500);
    }, 80);
  };
  find();
});

const time = (t) => new Date(t * 1000).toLocaleString(locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
// Bez zainstalowanego albo przy wyłączonym Codexie nie ma przycisków; zapisane raporty zostają.
// Recenzent projektu, a bez własnego przypisania ogólny; zawsze względem autora ocenianej pracy.
export const reviewer = (projectId, author = "claude") => {
  const key = author && author !== "claude" ? `@reviewer/${author}` : "@reviewer";
  return state.consultants?.[`${key}:${projectId ?? ""}`] ?? state.consultants?.[key] ?? { ready: false, name: "" };
};
// Przedrostki „plan:” i brak przedrostka to Claude; inny dostawca ma własny wpis z aplikacji.
export const authorOf = (model) => {
  const prefix = model?.includes(":") ? model.split(":")[0] : "";
  return state.consultants?.[`@reviewer/${prefix}`] ? prefix : "claude";
};
const available = (who) => who.ready || !!(state.codex?.enabled && state.codex.info.installed);
const mine = (pane, m) => (pane.review?.items ?? []).filter((r) => r.message_id === m.id);

/** Od czego zależy wygląd; zmiana oznacza, że wiadomość trzeba narysować od nowa. */
export function reviewKey(pane, m) {
  if (pane.isCodex || !pane.review) return null;
  const items = mine(pane, m), latest = pane.review.items.at(-1)?.id;
  const target = pane.review.target === m.id;
  const who = reviewer(pane.projectId(), pane.review.author);
  if (!items.length && !target) return null;
  return [target, target && pane.review.tracked, pane.busy(), available(who), who.ready, who.name,
    items.map((r) => [r.id, r.status, r.stage, r.sent, r.id === latest, r.seen]), pane.review.target];
}

export function reviewNodes(pane, m) {
  if (pane.isCodex || !pane.review) return [];
  const items = mine(pane, m), latest = pane.review.items.at(-1)?.id;
  const nodes = items.map((r) => card(pane, r, r.id === latest));
  if (pane.review.target === m.id && !items.length && available(reviewer(pane.projectId(), pane.review.author)) && !pane.busy()) nodes.push(offer(pane, m));
  return nodes;
}

const start = (pane, message) => act(() => call("review.start", { conversation: pane.id, message }));

function startButton(pane, message, label, cls = "") {
  const who = reviewer(pane.projectId(), authorOf(pane.messages.find((m) => m.id === message)?.model));
  return h("button.button.small.review-start", { type: "button", class: cls, disabled: !who.ready,
    title: who.ready ? tr("review.start_hint", { who: who.name }) : who.problem || tr("codex.unavailable"), onclick: start(pane, message) }, icon("codex"), label);
}

function offer(pane, m) {
  const fixed = pane.review.items.some((r) => r.sent?.length);
  return h("div.review-offer", startButton(pane, m.id, tr(fixed ? "review.start_fixes" : "review.start")),
    !reviewer(pane.projectId(), pane.review.author).ready && h("small", reviewer(pane.projectId(), pane.review.author).problem || tr("codex.unavailable")),
    !pane.review.tracked && h("small", tr("review.untracked")));
}

function stageText(stage) {
  if (!stage || stage === "prepare") return tr("review.stage_prepare");
  if (stage.startsWith("op:")) return stage.slice(3);
  return tr(stage === "text" ? "review.stage_writing" : "review.stage_reading");
}

function card(pane, r, latest) {
  const head = [icon("codex"), h("b", tr("review.title")), h("small", [time(r.created_at), r.model].filter(Boolean).join(" · "))];
  const count = r.report?.findings.length;
  if (r.status === "done" && r.report) head.push(h("small.review-count", count ? tr("review.count", { count }) : tr("review.clean")));
  const body = h("div.review-body");
  const el = h("details.review", { open: opened.get(r.id) ?? latest, "data-review": r.id, "data-status": r.status },
    h("summary", icon("right"), ...head), body);
  el.addEventListener("toggle", () => { opened.set(r.id, el.open); markSeen(); });
  if ((r.status === "done" || r.status === "failed") && !r.seen) {
    unseen.set(el, { id: r.id, visible: false });
    watcher.observe(el);
  }
  // Przy nowszej odpowiedzi jest osobny przycisk, więc stara karta go nie powtarza.
  const again = () => latest && pane.review.target === r.message_id && available(reviewer(pane.projectId(), pane.review.author)) && !pane.busy()
    && startButton(pane, r.message_id, tr("review.again"), "review-again");

  if (r.status === "running") {
    body.append(h("div.review-progress", { role: "status" }, h("span.pulse"), h("span.grow", stageText(r.stage)),
      h("button.button.small.review-cancel", { type: "button", onclick: act(() => call("review.cancel", { id: r.id })) }, tr("common.cancel"))));
    return el;
  }
  if (r.status === "failed") body.append(h("div.problem", { role: "alert" }, icon("info"), h("div", r.error?.message ?? tr("review.empty"))));
  if (r.status === "cancelled") body.append(h("p.muted", tr("review.cancelled")));
  if (r.report) body.append(...report(pane, r, again));
  else {
    const raw = r.raw.trim();
    if (raw) body.append(h("p.muted", tr(r.status === "done" ? "review.unparsed" : "review.partial")), h("pre.review-raw", { tabindex: 0 }, raw));
    body.append(h("div.actions", r.status === "done" && raw && !pane.busy() && h("button.button.small.primary.review-fix", { type: "button",
      onclick: act(() => call("review.fix", { id: r.id, findings: [] })) }, tr("review.fix")), again()));
  }
  body.append(scopeNote(r.scope));
  return el;
}

function report(pane, r, again) {
  const { findings, summary, not_checked } = r.report;
  if (!chosen.has(r.id)) chosen.set(r.id, new Set(findings.map((_, i) => i).filter((i) => !r.sent?.includes(i))));
  const picked = chosen.get(r.id);
  const send = h("button.button.small.primary.review-fix", { type: "button", onclick: act(() => call("review.fix", { id: r.id, findings: [...picked] })) });
  const all = h("button.button.small.review-all", { type: "button" });
  const boxes = [];
  const refresh = () => {
    send.textContent = picked.size ? `${tr("review.fix")} (${picked.size})` : tr("review.fix");
    send.disabled = !picked.size || pane.busy();
    all.textContent = tr(picked.size === findings.length ? "review.select_none" : "review.select_all");
    boxes.forEach((box) => { box.checked = picked.has(Number(box.value)); });
  };
  all.addEventListener("click", () => {
    const every = picked.size !== findings.length;
    findings.forEach((_, i) => (every ? picked.add(i) : picked.delete(i)));
    refresh();
  });
  const field = (key, value) => value && [h("dt", tr(`review.${key}`)), h("dd", value)];
  const item = (f, i) => {
    const box = h("input", { type: "checkbox", value: String(i), onchange: () => { box.checked ? picked.add(i) : picked.delete(i); refresh(); } });
    boxes.push(box);
    return h("li.finding", h("label", box, h("span", f.title), r.sent?.includes(i) && h("small.sent", tr("review.sent"))),
      h("dl", field("location", f.location), field("description", f.description), field("consequences", f.consequences), field("suggestion", f.suggestion)));
  };
  const groups = PRIORITIES.map((priority) => {
    const here = findings.map((f, i) => [f, i]).filter(([f]) => f.priority === priority);
    return here.length ? h("section.priority", { class: priority }, h("h4", `${tr(`review.priority_${priority}`)} (${here.length})`), h("ul", here.map(([f, i]) => item(f, i)))) : null;
  });
  refresh();
  return [...groups.filter(Boolean),
    h("section.review-summary", h("h4", tr("review.summary")), h("p", summary)),
    not_checked && h("section.review-summary", h("h4", tr("review.not_checked")), h("p", not_checked)),
    h("div.actions", findings.length ? [send, all] : null, again())].filter(Boolean);
}

/** Co dokładnie Codex oceniał i czy dało się oddzielić zmiany tego zadania. */
function scopeNote(scope) {
  if (!scope) return "";
  const list = (key, names) => names?.length ? h("p", `${tr(key)}: ${names.slice(0, 12).join(", ")}${names.length > 12 ? "…" : ""}`) : null;
  const lines = [h("p", { class: scope.separable === "full" ? "" : "warn" }, tr(`review.scope_${scope.separable}`)),
    scope.separable === "none" && scope.reason && h("p", tr(`review.reason_${scope.reason}`)),
    scope.overlap && h("p.warn", tr("review.overlap")), scope.moved?.length ? h("p.warn", `${tr("review.moved")}: ${scope.moved.join(", ")}`) : null,
    list("review.files", scope.files), list("review.dirty_before", scope.dirty_before), list("review.after_work", scope.after_work), list("review.outside", scope.outside)];
  return h("div.review-scope", lines.filter(Boolean));
}

