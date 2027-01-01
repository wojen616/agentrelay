// Klikalne linki w całej aplikacji. Jeden mechanizm: obserwuje treść, która się pojawia, i obsługuje każde kliknięcie.
// Adresy rozpoznajemy sami; ścieżka staje się linkiem dopiero, gdy backend potwierdzi, że taki plik istnieje.
import { tr } from "./i18n.js";
import { act, h, menu, toast } from "./dom.js";
import { call } from "./rpc.js";
import { state } from "./state.js";

/** Miejsca z treścią od modeli, narzędzi i z plików. Reszta to własne napisy aplikacji. */
const CONTENT = ".markdown, pre, .message, .review-body, .approval, .problem, .dialog-body, .task-detail, .task-foot, .prompt-text, .folder-path, .context, .codex-notice, div.toast";
const SKIP = "a, button, input, textarea, select, option, [contenteditable], .katex, svg, .code-head, .no-links, h1, h2, h3";
const ADDRESS = /(?:https?:\/\/|mailto:)[^\s<>"'`\u0002\u0003]+|(?<![\p{L}\p{N}._%+\-\/:])[\p{L}\p{N}._%+\-]+@[\p{L}\p{N}\-]+(?:\.[\p{L}\p{N}\-]+)*\.\p{L}{2,}/giu;
// Początek ścieżki: file://, ~/, ./, ../, /coś, katalog/coś albo nazwa.rozszerzenie.
const START = /(?<![\p{L}\p{N}_\/\\.\-~@:])(?:file:\/\/|~\/|\.{1,2}\/|\/(?=[\p{L}\p{N}_.])|[\p{L}\p{N}_.\-@+]+\/|\.?[\p{L}\p{N}_\-]+(?:\.[\p{L}\p{N}_\-]+)*\.[A-Za-z][A-Za-z0-9]{0,7}(?![\p{L}\p{N}_\/]))/gu;
// W cudzysłowach nazwa może mieć spacje i nie mieć katalogu.
const QUOTED = /(?<=["'„“`«])[^"'„“”`«»\n]{1,200}\.[A-Za-z0-9]{1,8}(?::\d+){0,2}(?=["'”“`»])/gu;

const known = new Map(); // kontekst + fragment → wynik links.resolve
const queue = new Set();
let timer = 0;

/** Rozmowa (a w widoku zadania: zadanie), względem której czytamy ścieżki względne. */
function context(node) {
  const el = node.nodeType === 1 ? node : node.parentElement;
  const task = el?.closest("[data-task]")?.dataset.task ?? null;
  return { conversation: el?.closest("[data-cid]")?.dataset.cid || state.id || null, task };
}

/** Adres bez kropki, przecinka czy nawiasu, który należy już do zdania. */
function trimAddress(text) {
  let out = text;
  for (;;) {
    const last = out.at(-1);
    const open = { ")": "(", "]": "[", "}": "{" }[last];
    if (/[.,;:!?'"*_~”»]/.test(last) || open && out.split(open).length < out.split(last).length) out = out.slice(0, -1);
    else return out;
  }
}

function addresses(text) {
  return [...text.matchAll(ADDRESS)].map((m) => {
    const shown = trimAddress(m[0]);
    return { at: m.index, length: shown.length, target: /^(https?|mailto):/i.test(shown) ? shown : `mailto:${shown}` };
  });
}

/** Fragmenty, które mogą być ścieżkami: od każdego początku do końca linii (długość ustali backend). */
function candidates(node, text, taken) {
  const starts = new Set();
  // Cały fragment kodu to często jedna ścieżka ze spacjami.
  if (node.parentElement.tagName === "CODE" && node.parentElement.childNodes.length === 1 && text.length < 300 && !text.includes("\n")) starts.add(0);
  for (const re of [QUOTED, START]) for (const m of text.matchAll(re)) starts.add(m.index);
  return [...starts].sort((a, b) => a - b).filter((at) => !taken.some((t) => at >= t.at && at < t.at + t.length))
    .slice(0, 200).map((at) => ({ at, run: text.slice(at, at + 400).split("\n")[0] }));
}

function anchor(text, target, ctx) {
  return h("a.app-link", { href: "#", draggable: "false", title: target, "data-target": target, "data-cid": ctx.conversation ?? "", "data-task": ctx.task }, text);
}

/** Podmienia znalezione kawałki węzła tekstowego na linki; sam tekst zostaje bez zmian. */
function wrap(node, found, ctx) {
  const text = node.data, parts = [];
  let end = 0;
  for (const f of found.sort((a, b) => a.at - b.at)) {
    if (f.at < end) continue;
    parts.push(text.slice(end, f.at), anchor(text.slice(f.at, f.at + f.length), f.target, ctx));
    end = f.at + f.length;
  }
  if (!parts.length) return;
  node.replaceWith(...parts.filter((p) => p !== ""), ...(end < text.length ? [text.slice(end)] : []));
}

const selected = (node) => { const s = getSelection(); return !s.isCollapsed && s.containsNode(node, true); };

function textNodes(root) {
  if (root.nodeType === 3) return [root];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT), out = [];
  while (walker.nextNode()) out.push(walker.currentNode);
  return out;
}

async function scan() {
  const roots = [...queue];
  queue.clear();
  const work = [], later = [];
  const ask = new Map(); // kontekst → fragmenty, o które trzeba zapytać
  const seen = new Set();
  for (const root of roots) {
    if (!root.isConnected) continue;
    for (const node of textNodes(root)) {
      if (seen.has(node) || node.data.length < 4 || !/[./@:]/.test(node.data)) continue;
      seen.add(node);
      const parent = node.parentElement;
      if (!parent || parent.closest(SKIP) || !parent.closest(CONTENT)) continue;
      if (selected(node)) { later.push(node); continue; } // przebudowa zgubiłaby zaznaczenie
      const ctx = context(node), key = `${ctx.conversation}|${ctx.task}|`;
      const urls = addresses(node.data), paths = candidates(node, node.data, urls);
      if (!urls.length && !paths.length) continue;
      for (const p of paths) if (!known.has(key + p.run)) {
        if (!ask.has(key)) ask.set(key, { ctx, runs: new Set() });
        ask.get(key).runs.add(p.run);
      }
      work.push({ node, ctx, key, urls, paths, text: node.data });
    }
  }
  for (const [key, { ctx, runs }] of ask) {
    const list = [...runs];
    for (let i = 0; i < list.length; i += 400) {
      const part = list.slice(i, i + 400);
      const results = await call("links.resolve", { runs: part, conversation: ctx.conversation, task: ctx.task }).catch(() => []);
      part.forEach((run, n) => known.set(key + run, results[n] ?? null));
    }
  }
  for (const { node, ctx, key, urls, paths, text } of work) {
    if (!node.isConnected || node.data !== text) continue; // treść zdążyła się zmienić, obserwator zgłosi ją znowu
    if (selected(node)) { later.push(node); continue; }
    const files = paths.map((p) => {
      const found = known.get(key + p.run);
      return found && { at: p.at, length: found.length, target: p.run.slice(0, found.length) };
    }).filter(Boolean);
    wrap(node, [...urls, ...files], ctx);
  }
  if (later.length) { later.forEach((n) => queue.add(n)); schedule(1500); }
  if (known.size > 4000) known.clear();
}

function schedule(ms = 200) {
  if (timer) return;
  timer = setTimeout(() => { timer = 0; scan().catch(() => {}); }, ms);
}

new MutationObserver((records) => {
  for (const record of records) {
    if (record.type === "characterData") queue.add(record.target);
    else for (const node of record.addedNodes) if (node.nodeType === 3 || node.nodeType === 1 && !node.matches("a.app-link")) queue.add(node);
  }
  if (queue.size) schedule();
}).observe(document.body, { childList: true, subtree: true, characterData: true });
// Plik mógł dopiero powstać: po skończonej odpowiedzi pytamy o niego od nowa.
export const forget = () => known.clear();

// ---- otwieranie ------------------------------------------------------------
/** Cel i kontekst dowolnego odnośnika, także tego z Markdown. null: to nie nasz link. */
function linkOf(el) {
  if (el.classList.contains("app-link")) return { target: el.dataset.target, conversation: el.dataset.cid || null, task: el.dataset.task ?? null };
  const href = el.getAttribute("href") ?? "";
  if (!href || href.startsWith("#")) return null;
  let target = href;
  if (!/^(https?|mailto):/i.test(href)) { try { target = decodeURI(href); } catch { /* zostaje zapis z treści */ } }
  return { target, ...context(el) };
}

const open = (link, reveal = false) => call("links.open", { ...link, reveal });
const copy = act(async (text) => { await call("clipboard.write", { text }); toast(tr("common.copied")); });
const shown = (target) => target.replace(/^mailto:/i, "");

function onClick(event) {
  const el = event.target.closest?.("a[href]");
  if (!el) return;
  event.preventDefault(); // widok rozmowy nigdy nie przechodzi pod adres z treści
  const link = linkOf(el);
  if (!link) return;
  const s = getSelection();
  if (!s.isCollapsed && s.containsNode(el, true)) return; // to było zaznaczanie, nie kliknięcie
  event.stopPropagation();
  act(open)(link);
}
document.addEventListener("click", onClick, true);
document.addEventListener("auxclick", (e) => { if (e.button === 1) onClick(e); }, true);
document.addEventListener("contextmenu", (event) => {
  const el = event.target.closest?.("a[href]");
  const link = el && linkOf(el);
  if (!link) return;
  event.preventDefault();
  const web = /^(https?|mailto):/i.test(link.target), picked = String(getSelection()).trim();
  menu(el, [
    { icon: "handoff", label: tr("links.open"), run: () => open(link) },
    !web && { icon: "folder", label: tr("links.reveal"), run: () => open(link, true) },
    { icon: "copy", label: tr(web ? "links.copy_address" : "links.copy_path"), run: () => copy(shown(link.target)) },
    picked && { icon: "copy", label: tr("common.copy"), run: () => copy(picked) },
  ]);
}, true);
// W polu tekstowym (edytor promptu) linki otwiera Ctrl+klik: zwykły klik ustawia kursor.
document.addEventListener("click", (event) => {
  const field = event.target.closest?.("textarea.prompt-editor");
  if (!field || !event.ctrlKey) return;
  const text = field.value, at = field.selectionStart;
  const from = text.lastIndexOf("\n", at - 1) + 1, to = text.indexOf("\n", at);
  const line = text.slice(from, to < 0 ? text.length : to), column = at - from;
  const url = addresses(line).find((a) => column >= a.at && column <= a.at + a.length);
  if (url) return act(open)({ target: url.target, conversation: state.id, task: null });
  const words = [...line.matchAll(/[^\s"'`<>()]+/g)].find((w) => column >= w.index && column <= w.index + w[0].length);
  if (words) act(open)({ target: words[0].replace(/[.,;!?]+$/, ""), conversation: state.id, task: null });
});
