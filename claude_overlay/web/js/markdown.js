// Markdown + kod + LaTeX. Wynik zawsze przechodzi przez DOMPurify, bo treść pochodzi z modelu.
import { tr } from "./i18n.js";
import { Marked } from "../vendor/marked.js";
import DOMPurify from "../vendor/purify.js";
import hljs from "../vendor/highlight.js";
import katex from "../vendor/katex/katex.js";
import { call } from "./rpc.js";
import { icon, toast } from "./dom.js";

const escape = (s) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
const tex = (source, display) => katex.renderToString(source, { displayMode: display, throwOnError: false, trust: false, strict: "ignore", maxExpand: 500 });

const blockMath = {
  name: "blockMath", level: "block",
  start: (src) => src.match(/(^|\n) {0,3}(\$\$|\\\[)/)?.index,
  tokenizer(src) {
    const m = /^ {0,3}(?:\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\])[ \t]*(?:\n+|$)/.exec(src);
    if (m) return { type: "blockMath", raw: m[0], text: (m[1] ?? m[2]).trim() };
  },
  renderer: (t) => `<div class="math">${tex(t.text, true)}</div>`,
};
const inlineMath = {
  name: "inlineMath", level: "inline",
  start: (src) => src.match(/\$|\\\(|\\\[/)?.index,
  tokenizer(src) {
    // Pojedynczy dolar: bez spacji przy znakach i bez cyfry po nim, żeby „5$ i 10$” zostało tekstem.
    const m = /^(?:\$\$([^$]+?)\$\$|\$(?!\s)((?:\\.|[^$\\\n])+?)(?<!\s)\$(?!\d)|\\\(([\s\S]+?)\\\)|\\\[([\s\S]+?)\\\])/.exec(src);
    if (m) return { type: "inlineMath", raw: m[0], text: m[1] ?? m[2] ?? m[3] ?? m[4], display: m[1] !== undefined || m[4] !== undefined };
  },
  renderer: (t) => tex(t.text, t.display),
};

const marked = new Marked({
  gfm: true, breaks: false,
  extensions: [blockMath, inlineMath],
  renderer: {
    code({ text, lang }) {
      const name = (lang ?? "").trim().split(/\s+/)[0].toLowerCase();
      const html = name && hljs.getLanguage(name) ? hljs.highlight(text, { language: name, ignoreIllegals: true }).value : escape(text);
      return `<div class="code"><div class="code-head"><span>${escape(name || tr("code.text"))}</span><button type="button" class="code-copy" title="${escape(tr("code.copy"))}">${escape(tr("common.copy"))}</button></div><pre tabindex="0"><code class="hljs">${html}</code></pre></div>`;
    },
    // Zdalnych obrazów nie pobieramy: mogłyby wynosić dane z rozmowy w adresie.
    image: ({ href, text }) => `<a href="${escape(href)}">${escape(text || href)}</a>`,
    html: ({ text }) => escape(text),
    table(token) {
      const cell = (tag, c, i) => `<${tag}${token.align[i] ? ` align="${token.align[i]}"` : ""}>${this.parser.parseInline(c.tokens)}</${tag}>`;
      return `<div class="table"><table><thead><tr>${token.header.map((c, i) => cell("th", c, i)).join("")}</tr></thead><tbody>${token.rows.map((r) => `<tr>${r.map((c, i) => cell("td", c, i)).join("")}</tr>`).join("")}</tbody></table></div>`;
    },
  },
});

function toNode(html) {
  const box = document.createElement("div");
  box.className = "md-block";
  // Adresy i ścieżki obsługuje links.js (klik nigdy nie nawiguje), więc przepuszczamy też file:// i „plik.ts:12”.
  box.append(DOMPurify.sanitize(html, { RETURN_DOM_FRAGMENT: true, FORBID_TAGS: ["style", "form", "input", "iframe"], ADD_ATTR: ["align"],
    ALLOWED_URI_REGEXP: /^(?!\s*(?:javascript|vbscript|data|blob):)/i }));
  return box;
}

/**
 * Aktualizuje element tak, by odpowiadał tekstowi. Bloki, które się nie zmieniły, zostają
 * nietknięte, więc długa odpowiedź nie jest przeliczana od nowa przy każdej porcji strumienia.
 */
export function render(el, text) {
  const tokens = marked.lexer(text);
  const previous = el._blocks ?? [];
  const links = JSON.stringify(tokens.links ?? {});
  const same = el._links === links;
  el._links = links;
  let i = 0;
  const visible = tokens.filter((t) => t.type !== "space" && t.type !== "def");
  while (same && i < previous.length && i < visible.length && previous[i] === visible[i].raw) i++;
  while (el.childElementCount > i) el.lastElementChild.remove();
  for (const token of visible.slice(i)) {
    const list = [token];
    list.links = tokens.links;
    el.append(toNode(marked.parser(list)));
  }
  el._blocks = visible.map((t) => t.raw);
}

document.addEventListener("click", (event) => {
  const button = event.target.closest?.(".code-copy");
  if (!button) return;
  call("clipboard.write", { text: button.closest(".code").querySelector("code").textContent })
    .then(() => { button.replaceChildren(icon("check"), tr("common.copied")); setTimeout(() => { button.textContent = tr("common.copy"); }, 1500); })
    .catch((e) => toast(e.message, "error"));
});
