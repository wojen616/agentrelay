// Propozycja przejścia z Chat do Workera. Intencję rozpoznaje model i kończy odpowiedź znacznikiem (codex/engine.py).
import { tr } from "./i18n.js";
import { h } from "./dom.js";
import { emit } from "./rpc.js";

const MARK = /\n?[ \t]*<tryb_worker(?:\s+operacja="(read|test|write)")?\s*\/>\s*$/;
const PARTIAL = /\n[ \t]*<(?:t(?:r(?:y(?:b(?:_[^>\n]*)?)?)?)?)?$/; // znacznik jeszcze w strumieniu
const declined = new Set();

export const clean = (text) => text.replace(MARK, "").replace(PARTIAL, "");
export const declinedOffer = (id) => declined.has(id);

/** Operacja proponowana przez odpowiedź albo null, gdy propozycji nie ma. */
export function offered(text) {
  const found = MARK.exec(text);
  return found ? found[1] ?? "write" : null;
}

/** Żaden przycisk nie dostaje fokusu, żeby Enter z pisania niczego nie przełączył. */
export function offerCard(pane, message, redraw) {
  return h("div.approval.worker-offer", { role: "alert" }, h("b", tr("codex.worker_offer")),
    h("div.actions",
      h("button.button", { type: "button", onclick: () => { declined.add(message.id); redraw(); } }, tr("codex.worker_stay")),
      h("button.button.primary", { type: "button", onclick: () => emit("worker-accept", { pane, message }) }, tr("codex.worker_switch"))));
}
