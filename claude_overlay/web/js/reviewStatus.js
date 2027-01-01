// Status review na listach czatów. Stan liczy backend (review.states) z tego, co zapisał mechanizm review;
// pytamy o niego po zdarzeniach o zmianie, więc lista jest aktualna także dla rozmów, których nikt nie ogląda.
import { locale, tr } from "./i18n.js";
import { act, h } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { open, state } from "./state.js";

export const reviews = {}; // czat → {items: [...]}, najważniejszy pierwszy
const LIVE = ["queued", "running", "fixing"];
const ATTENTION = ["failed", "findings", "reverify"];
export const FILTERS = ["live", "unread", "attention"];
const plural = new Intl.PluralRules(locale);

export function label(item) {
  if (item.state !== "findings") return tr(`review.chip_${item.state}`);
  return item.count === null ? tr("review.chip_findings_text") : tr(`review.chip_findings_${plural.select(item.count)}`, { count: item.count });
}

const matches = (item, filter) => filter === "live" ? LIVE.includes(item.state) : filter === "unread" ? item.unread
  : item.unread || ATTENTION.includes(item.state);
export const hasReview = (chat, filter) => !!reviews[chat]?.items.some((item) => !filter || matches(item, filter));

function details(item) {
  return [item.thread ? tr("review.chip_thread", { title: item.title || tr("common.thread") }) : null, label(item),
    item.state === "running" && item.stage?.startsWith("op:") ? item.stage.slice(3) : null,
    item.state === "fixing" && item.note === "limit" ? tr("review.chip_limit") : null,
    item.note === "unfinished" ? tr("review.chip_unfinished") : null,
    item.error || null,
    new Date(item.at * 1000).toLocaleString(locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }),
    item.unread ? tr("review.chip_unread") : null].filter(Boolean).join(" · ");
}

const chip = (item, extra) => [h("i.review-mark"), h("span.review-label", label(item)), extra > 0 && h("small", `+${extra}`), item.unread && h("b.review-new")];

/** Oznaczenie pod wierszem czatu; kliknięcie prowadzi do raportu. Null: czat bez review wygląda jak dotąd. */
export function badge(chat, filter) {
  const items = reviews[chat]?.items.filter((item) => !filter || matches(item, filter));
  if (!items?.length) return null;
  const item = items[0], text = (filter ? items : reviews[chat].items).map(details).join("\n");
  return h("button.review-badge", { type: "button", class: `${item.state}${item.unread ? " unread" : ""}`, title: text, "aria-label": text,
    "data-review-chat": chat, onclick: act(() => openReview({ ...item, chat })) }, chip(item, items.length - 1));
}

/** To samo bez klikania: w menu i na listach, gdzie wiersz sam jest przyciskiem. */
export function mark(items) {
  if (!items?.length) return null;
  const item = items[0], text = items.map(details).join("\n");
  return h("span.review-badge.static", { class: `${item.state}${item.unread ? " unread" : ""}`, title: text, role: "img", "aria-label": text }, chip(item, items.length - 1));
}
export const chatMark = (chat) => mark(reviews[chat]?.items);
export const threadMark = (id) => mark(Object.values(reviews).flatMap((r) => r.items).filter((item) => item.conversation === id));

/** Zbiorczo dla projektu albo zwiniętego folderu: tylko to, co trwa lub czeka na użytkownika. */
export function groupMark(chats) {
  const items = chats.flatMap((id) => reviews[id]?.items ?? []).filter((item) => LIVE.includes(item.state) || matches(item, "attention"));
  if (!items.length) return null;
  items.sort((a, b) => LIVE.includes(b.state) - LIVE.includes(a.state) || b.unread - a.unread);
  const item = items[0], text = items.map(details).join("\n");
  return h("span.review-badge.static.compact", { class: `${item.state}${item.unread ? " unread" : ""}`, title: text, role: "img", "aria-label": text },
    h("i.review-mark"), h("small", String(items.length)));
}

/** Kropka na przycisku listy czatów: w innym czacie czeka nieprzeczytany wynik. */
export function otherDot() {
  const dot = h("span.review-dot", { title: tr("review.chip_unread") });
  dots.add(dot);
  paintDot(dot);
  return dot;
}
const dots = new Set();
function paintDot(dot) {
  dot.hidden = !Object.keys(reviews).some((chat) => chat !== state.id && hasReview(chat, "unread"));
}
const repaintDots = () => dots.forEach((dot) => (dot.isConnected ? paintDot(dot) : dots.delete(dot)));

/** Otwiera czat (albo wątek) i pokazuje właściwy raport. */
export async function openReview({ review, conversation, chat }) {
  emit("picked");
  if (conversation !== chat) emit("goto_thread", { thread: conversation, parent: chat });
  else await open(chat);
  emit("show-review", review);
}

let loading = false, stale = false, signature = "{}";
export async function refresh() {
  if (loading) { stale = true; return; } // jedno pytanie naraz, więc starsza odpowiedź nie nadpisze nowszej
  loading = true;
  try {
    do {
      stale = false;
      const next = await call("review.states");
      const now = JSON.stringify(next);
      if (now === signature) continue;
      signature = now;
      for (const key of Object.keys(reviews)) delete reviews[key];
      Object.assign(reviews, next);
      repaintDots();
      emit("reviews");
    } while (stale);
  } finally { loading = false; }
}

for (const name of ["review", "generation", "thread", "deleted", "lists", "shown", "activity_changed"]) on(name, () => refresh().catch(() => {}));
on("chat", repaintDots);
on("open_review", (target) => act(openReview)(target));
