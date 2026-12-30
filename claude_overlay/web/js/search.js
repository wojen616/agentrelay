import { locale, tr } from "./i18n.js";
import { act, debounce, dialog, h } from "./dom.js";
import { open } from "./state.js";
import { call, emit } from "./rpc.js";
import { activity, slot } from "./activity.js";

const mark = (s) => s.split(/(\x02[^\x03]*\x03)/).map((part) => part.startsWith("\x02") ? h("mark", part.slice(1, -1)) : part);
let current = null;

export function openSearch(chat) {
  if (current) return current.focus();
  const d = dialog(tr("common.search_history"), { onclose: () => { current = null; } });
  const input = h("input", { type: "search", placeholder: tr("search.placeholder"), "aria-label": tr("search.label") });
  const results = h("div.results");
  let ticket = 0;
  const run = act(async () => {
    const mine = ++ticket, hits = await call("chat.search", { query: input.value });
    if (mine !== ticket) return;
    results.replaceChildren(...hits.map((hit) => h("button.result", { type: "button", onclick: act(async () => { d.close(); await open(hit.thread_of ?? hit.id); if (hit.thread_of) emit("open-thread", { id: hit.id, message: hit.message_id }); else if (hit.message_id) chat.scrollTo(hit.message_id); }) },
      h("span.head", h("b", hit.title), slot(() => hit.thread_of ? activity.threads[hit.id] : activity.chats[hit.id])), hit.archived ? h("small", tr("search.archived")) : null, hit.snippet && h("span", mark(hit.snippet)), h("small", new Date(hit.updated_at * 1000).toLocaleDateString(locale)))),
    ...(input.value.trim() && !hits.length ? [h("p.muted", tr("search.no_results"))] : []));
  });
  input.addEventListener("input", debounce(run, 150));
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === "ArrowDown") { e.preventDefault(); const first = results.querySelector("button"); e.key === "Enter" ? first?.click() : first?.focus(); } });
  d.body.append(input, results);
  input.focus();
  current = input;
}
