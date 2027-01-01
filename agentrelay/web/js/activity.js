// Wskaźniki pracy w rozmowach. Stan liczy backend (activity.get); pytamy o niego tylko po zdarzeniu o zmianie.
import { tr } from "./i18n.js";
import { h } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { state } from "./state.js";

const KINDS = [["asking", "?"], ["error", "!"], ["working", ""], ["unread", ""], ["paused", ""]];
export const activity = { chats: {}, threads: {}, recent: {} };

/**
 * Czaty, które pracują albo czekają na użytkownika: najpierw czekające, w obrębie stanu od ostatnio używanego.
 * `info` to odpowiedź activity.get (selektor celu dostaje stany Claude także w oknie Codexa).
 */
export function liveFirst(chats, info = activity) {
  const rank = (c) => info.chats[c.id]?.asking ? 2 : info.chats[c.id]?.working ? 1 : 0;
  return chats.filter(rank).sort((a, b) => rank(b) - rank(a) || (info.recent[b.id] ?? 0) - (info.recent[a.id] ?? 0));
}

/** Najważniejszy stan czatu jako słowo (tam, gdzie nie da się wstawić znaku, np. w liście wyboru). */
export const stateName = (id, info = activity) => {
  const kind = KINDS.find(([k]) => info.chats[id]?.[k]);
  return kind ? tr(`state.${kind[0]}`) : "";
};

/** Suma stanów wskazanych czatów (projekt, folder, „wszystkie poza otwartym”). */
export function total(ids) {
  const sum = {};
  for (const id of ids) for (const [kind, count] of Object.entries(activity.chats[id] ?? {})) sum[kind] = (sum[kind] ?? 0) + count;
  return sum;
}

function paint(el) {
  const counts = el.counts() ?? {}, signature = KINDS.map(([kind]) => counts[kind] ?? 0).join();
  if (signature === el.dataset.signature) return; // bez przebudowy animacja nie zaczyna się od nowa
  el.dataset.signature = signature;
  const marks = KINDS.filter(([kind]) => counts[kind]).map(([kind, glyph]) => {
    const label = tr(`activity.${kind}`, { count: counts[kind] });
    return h("span.act", { class: kind, title: label, role: "img", "aria-label": label }, h("i", glyph), counts[kind] > 1 && h("b", String(counts[kind])));
  });
  el.replaceChildren(...(marks.length ? marks : el.fallback ? [el.fallback] : []));
}

/** Miejsce na wskaźnik, które samo się odświeża, także w otwartym menu. `fallback` widać, gdy nic się nie dzieje. */
export function slot(counts, { cls = "", fallback } = {}) {
  const el = h("span.activity-slot", { class: cls });
  Object.assign(el, { counts, fallback });
  paint(el);
  return el;
}

export const chatSlot = (id, options) => slot(() => activity.chats[id], options);
export const othersSlot = () => slot(() => total(Object.keys(activity.chats).filter((id) => id !== state.id)), { cls: "badge-slot" });

export const repaint = () => document.querySelectorAll(".activity-slot").forEach(paint);

// Lista przebudowuje się tylko, gdy zmienia się skład lub kolejność „Aktywnych”, nie przy każdym zdarzeniu.
let order = "";
function reorder() {
  const next = liveFirst(Object.keys(activity.chats).map((id) => ({ id }))).map((c) => `${c.id}:${activity.chats[c.id].asking ? 1 : 0}`).join();
  if (next === order) return;
  order = next;
  emit("activity-order");
}

let loading = false, stale = false;
export async function refresh() {
  if (loading) { stale = true; return; } // jedno pytanie naraz, więc starsza odpowiedź nie nadpisze nowszej
  loading = true;
  try {
    do {
      stale = false;
      Object.assign(activity, await call("activity.get"));
      repaint();
      reorder();
    } while (stale);
  } finally { loading = false; }
}

for (const name of ["generation", "ask", "thread", "lists", "deleted", "codex_tasks", "codex_state", "activity_changed", "shown"]) on(name, () => refresh());
on("chat", repaint); // inny otwarty czat zmienia, co liczy się jako „pozostałe”
// Powrót do okna z otwartym czatem to jego przeczytanie.
window.addEventListener("focus", () => {
  const marks = activity.chats[state.id];
  if (marks?.unread || marks?.error) call("app.set_current", { id: state.id });
});
