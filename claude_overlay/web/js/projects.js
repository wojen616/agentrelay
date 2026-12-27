import { act, ask, dialog, h, icon, toast } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { call } from "./rpc.js";

/** Okno tworzenia lub edycji projektu. Zwraca zapisany projekt albo null. */
export async function editProject(id = null) {
  const p = id ? await call("project.get", { id }) : { name: "", description: "", instructions: "", context: "", files: [] };
  return new Promise((resolve) => {
    let saved = null;
    let files = [...p.files];
    const d = dialog(id ? "Projekt" : "Nowy projekt", { wide: true, onclose: () => resolve(saved) });
    const name = h("input", { type: "text", value: p.name, required: true, maxlength: 200 });
    const description = h("input", { type: "text", value: p.description });
    const instructions = h("textarea", { rows: 5, value: p.instructions, placeholder: "Jak Claude ma się zachowywać w tym projekcie. Trafia do instrukcji systemowych." });
    const context = h("textarea", { rows: 5, value: p.context, placeholder: "Fakty o projekcie, które Claude powinien znać w każdej rozmowie." });
    const tray = h("div.attachments");
    const draw = () => tray.replaceChildren(...files.map((a) => attachmentCard(a, () => { files = files.filter((x) => x !== a); draw(); })));
    draw();
    const field = (label, el, hint) => h("label.field", h("span", label), el, hint && h("small", hint));
    const form = h("form.form", {
      onsubmit: act(async (e) => {
        e.preventDefault();
        const row = await call("project.save", { id, values: { name: name.value, description: description.value, instructions: instructions.value, context: context.value } });
        saved = await call("project.files", { id: row.id, attachments: files.map((a) => a.id) });
        d.close();
      }),
    }, field("Nazwa", name), field("Opis", description), field("Instrukcje", instructions), field("Kontekst", context),
    h("div.field", h("span", "Pliki projektu"), h("small", "Dołączane na początku każdej rozmowy w projekcie. Zmiana instrukcji lub plików działa od następnej wiadomości."), tray,
      h("button.button", { type: "button", onclick: act(async () => {
        const { token, count } = await call("files.pick");
        if (!count) return;
        const result = await call("files.add", { token });
        files.push(...result.attachments); draw(); result.errors.forEach((x) => toast(x, "error"));
      }) }, icon("clip"), "Dodaj pliki")),
    h("div.actions", id && h("button.button.danger", { type: "button", onclick: act(async () => {
      if (await ask("Usunąć projekt?", { text: "Rozmowy zostaną w historii, ale stracą instrukcje i pliki projektu.", ok: "Usuń", danger: true })) { await call("project.delete", { id }); d.close(); }
    }) }, "Usuń projekt"), h("span.grow"), h("button.button", { type: "button", onclick: d.close }, "Anuluj"), h("button.button.primary", { type: "submit" }, "Zapisz")));
    d.body.append(form);
    if (!id) name.focus();
  });
}
