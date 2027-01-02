// Pamięć wątku, z której korzysta Codex: podgląd i ręczne czyszczenie.
import { tr } from "./i18n.js";
import { act, ask, dialog, h } from "./dom.js";
import { call } from "./rpc.js";

const GROUPS = { funkcja: "feature", decyzja: "decision", preferencja: "preference", problem: "problem", review: "review", prompt: "prompt", claude: "claude", worker: "worker" };
// Klucze to stany z memory.py; polskie znaki zapisane kodami, bo w stronie nie ma polskich napisów.
const STATES = { "pomys\u0142": "idea", "om\u00f3wiono": "discussed", "przygotowano prompt": "prepared", "zlecono": "ordered", "w realizacji": "running",
  "wdro\u017cono": "done", "zweryfikowano": "verified", "wymaga poprawy": "needs_fix", "odrzucono": "rejected",
  "wykonano": "executed", "nieudane": "failed", "anulowane": "cancelled", "zablokowane": "blocked",
  "czeka na zgod\u0119 u\u017cytkownika": "approval", "w kolejce": "queued" };

/** `id`: rozmowa z Codexem albo czat Claude. */
export async function openMemory(id) {
  const d = dialog(tr("memory.title"), { wide: true });
  const list = h("div.stack.memory-list");
  const clear = h("button.button.danger.memory-clear", { type: "button", disabled: !id, onclick: act(async () => {
    if (!await ask(tr("memory.clear"), { text: tr("memory.clear_text"), ok: tr("memory.clear"), danger: true })) return;
    await call("memory.clear", { id });
    await draw();
  }) }, tr("memory.clear"));
  d.body.append(h("p.muted", tr("memory.hint")), list, h("div.actions", clear));
  const draw = async () => {
    const entries = id ? await call("memory.get", { id }) : [];
    list.replaceChildren(...(entries.length ? entries.map((e) => h("div.memory-entry", { "data-state": STATES[e.state] ?? "" },
      h("small", [GROUPS[e.group] && tr(`memory.group_${GROUPS[e.group]}`), STATES[e.state] && tr(`memory.state_${STATES[e.state]}`)].filter(Boolean).join(" · ")),
      h("p", e.text))) : [h("p.muted", tr("memory.empty"))]));
  };
  await draw();
}
