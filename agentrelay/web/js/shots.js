// Podgląd zrzutów: kilka z rzędu, a potem decyzja, dokąd trafią.
import { tr } from "./i18n.js";
import { act, dialog, h, iconButton } from "./dom.js";
import { fresh, state } from "./state.js";

let shots = [], open = null;

let fallback = null; // „Nowa rozmowa” zawsze trafia do głównego edytora

export function addShot(attachment, composer, main = composer) {
  fallback = main;
  shots.push(attachment);
  if (open) return draw(composer);
  const d = dialog(tr("composer.screenshot_title"), { wide: true, onclose: () => { open = null; if (!keep) shots = []; keep = false; } });
  let keep = false;
  open = { d, keep: () => { keep = true; } };
  draw(composer);
}

function draw(composer) {
  const { d, keep } = open;
  const finish = (isNew) => act(async () => {
    const list = shots;
    shots = [];
    d.close();
    if (isNew) await fresh();
    const target = isNew ? fallback : composer;
    target.add(list);
    target.focus();
  });
  const talking = composer.pane.messages.length, main = !composer.pane.panel; // z panelu Codexa nie zaczyna się nowej rozmowy Claude
  const primary = h("button.button.primary", { type: "button", onclick: finish(false) }, talking ? tr("shots.add_chat") : tr("shots.add_message"));
  d.body.replaceChildren(
    h("div.shots", { class: shots.length === 1 ? "single" : "" }, shots.map((a, i) => h("figure", h("img", { src: `co://media/full/${a.id}`, alt: `Screenshot ${i + 1}` }), h("figcaption", `${a.width}×${a.height}`),
      iconButton("trash", tr("common.delete"), () => { shots.splice(i, 1); shots.length ? draw(composer) : d.close(); }, "remove")))),
    h("div.actions", h("button.button", { type: "button", onclick: act(() => { keep(); d.close(); return composer.shot("region"); }) }, tr("shots.another")), h("span.grow"),
      talking && main ? h("button.button", { type: "button", onclick: finish(true) }, tr("common.new_chat")) : null, primary));
  primary.focus();
}
