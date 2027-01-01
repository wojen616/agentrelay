// Propozycje działań od konsultanta bez narzędzi: znacznik <relay .../> staje się przyciskiem. Nic nie dzieje się
// samo — wykonuje to kliknięcie użytkownika, a zgody i zmiany zawsze otwierają szczegóły zadania.
import { tr } from "./i18n.js";
import { act, h, toast } from "./dom.js";
import { call } from "./rpc.js";
import { openTaskCenter } from "./taskCenter.js";
import { askFix, chooseProvider } from "./results.js";

const MARK = /\s*<relay\s+action="([a-z]+)"\s+task="([0-9a-f]{4,32})"\s*\/>/g;
const PARTIAL = /\n?<(?:r(?:e(?:l(?:a(?:y[^>]*)?)?)?)?)?$/;

export const strip = (text) => text.replace(MARK, "").replace(PARTIAL, "");
export const proposals = (text) => [...text.matchAll(MARK)].slice(0, 6).map(([, action, task]) => ({ action, task }));

const RUN = {
  cancel: (id) => call("codex.task_cancel", { id }),
  retry: (id) => call("codex.task_retry", { id }),
  approve: (id) => openTaskCenter({ task: id }),
  open: (id) => openTaskCenter({ task: id }),
  fix: async (id) => askFix(await call("codex.task", { id })),
  handoff: (id, anchor) => chooseProvider(anchor, "", act((provider) => call("tasks.handoff", { id, provider }))),
  review: (id, anchor) => chooseProvider(anchor, "", act(async (provider) => { await call("tasks.review", { id, provider }); toast(tr("codex.task_added")); })),
};

export function relayButtons(found) {
  return found.filter((p) => RUN[p.action]).map((p) => {
    const button = h("button.button.small", { type: "button", "data-relay": p.action, onclick: act((e) => RUN[p.action](p.task, button)) }, tr(`relay.${p.action}`));
    call("codex.task", { id: p.task }).then((t) => { button.textContent = `${tr(`relay.${p.action}`)}: ${t.title}`; }).catch(() => { button.remove(); });
    return button;
  });
}
