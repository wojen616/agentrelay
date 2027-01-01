// Obsługa bez myszy: nawigacja przestrzenna strzałkami.
import { closeTop, topLayer } from "./dom.js";

const FOCUSABLE = "button:not(:disabled), a[href], input:not(:disabled), textarea:not(:disabled), select:not(:disabled), summary, [tabindex='0']";
const editable = (el) => el?.matches?.("textarea, input:not([type=checkbox]):not([type=range]):not([type=button])");
const scope = () => topLayer() ?? document.getElementById("app");

function candidates() {
  return [...scope().querySelectorAll(FOCUSABLE)].filter((el) => {
    if (el.closest("[hidden]") || el.tabIndex < 0) return false;
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== "hidden" && s.pointerEvents !== "none" && !el.classList.contains("off");
  });
}

export function scrollBy(amount, el = document.activeElement) {
  let box = el;
  while (box && box !== document.body && !(box.scrollHeight > box.clientHeight + 2 && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement;
  if (!box || box === document.body) box = scope().querySelector(".dialog-body, .scroller, .answer");
  box?.scrollBy({ top: amount, behavior: "instant" });
  return box;
}

export function move(direction) {
  const all = candidates(), from = document.activeElement;
  if (!all.length) return;
  if (!from || from === document.body || !scope().contains(from)) { (scope().querySelector("[autofocus], textarea, .primary") ?? all[0]).focus(); return; }
  const a = from.getBoundingClientRect(), vertical = direction === "up" || direction === "down", sign = direction === "down" || direction === "right" ? 1 : -1;
  // Długa wiadomość: najpierw przewijamy jej treść, dopiero potem zmieniamy fokus.
  const scroller = from.closest(".scroller");
  if (vertical && scroller && from.matches(".message")) {
    const v = scroller.getBoundingClientRect();
    if (sign > 0 ? a.bottom > v.bottom + 4 : a.top < v.top - 4) { scroller.scrollBy({ top: sign * v.height * 0.5, behavior: "instant" }); return; }
  }
  let best = null, score = Infinity;
  for (const el of all) {
    if (el === from || el.contains(from) && !el.matches(".message") || from.contains(el) && vertical) continue;
    const b = el.getBoundingClientRect();
    const main = vertical ? (sign > 0 ? b.top - a.top : a.bottom - b.bottom) : (sign > 0 ? b.left - a.left : a.right - b.right);
    if (main <= 1) continue;
    const gap = Math.max(0, vertical ? (sign > 0 ? b.top - a.bottom : a.top - b.bottom) : (sign > 0 ? b.left - a.right : a.left - b.right));
    const across = vertical ? Math.max(0, b.left - a.right, a.left - b.right) : Math.max(0, b.top - a.bottom, a.top - b.bottom);
    const offset = Math.abs(vertical ? (b.left + b.right - a.left - a.right) / 2 : (b.top + b.bottom - a.top - a.bottom) / 2);
    const s = gap + across * 4 + offset * (vertical ? 0.15 : 0.6);
    if (s < score) { score = s; best = el; }
  }
  if (best) { best.focus({ preventScroll: true }); best.scrollIntoView({ block: "nearest", inline: "nearest" }); }
}

export function setup() {
  addEventListener("keydown", (e) => {
    const direction = { ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right" }[e.key];
    if (!direction || e.defaultPrevented || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return;
    const el = document.activeElement;
    if (editable(el)) {
      // Z pustego pola strzałki wyprowadzają fokus na zewnątrz.
      if (el.value !== "" || el.type === "number") return;
    } else if (el?.matches("select, input[type=range]") && (direction === "left" || direction === "right" || el.matches("select"))) return;
    e.preventDefault();
    move(direction);
  });
}

export const back = () => closeTop();
