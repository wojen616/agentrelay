import { act, ask, dialog, h, icon, toast } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { call } from "./rpc.js";
import { setting } from "./state.js";

/** Okno tworzenia lub edycji projektu. Zwraca zapisany projekt albo null. */
export async function editProject(id = null) {
  const p = id ? await call("project.get", { id }) : { name: "", description: "", instructions: "", context: "", folder: "", files: [] };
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
    let folder = p.folder, token = null; // token: nowy wybór z natywnego dialogu, "" = odpięty
    const where = h("small.folder-path"), unpin = h("button.button", { type: "button", onclick: () => { folder = token = ""; show(); } }, "Odepnij");
    const show = () => { where.textContent = folder || "Nie wybrano"; unpin.hidden = !folder; };
    const choose = act(async () => {
      const choice = await call("project.pick_folder", { start: folder });
      if (!choice) return;
      ({ path: folder, token } = choice);
      if (!name.value.trim()) name.value = folder.split("/").filter(Boolean).pop() ?? "";
      show();
    });
    show();
    const field = (label, el, hint) => h("label.field", h("span", label), el, hint && h("small", hint));
    const form = h("form.form", {
      onsubmit: act(async (e) => {
        e.preventDefault();
        const row = await call("project.save", { id, folder: token, values: { name: name.value, description: description.value, instructions: instructions.value, context: context.value } });
        saved = await call("project.files", { id: row.id, attachments: files.map((a) => a.id) });
        d.close();
      }),
    }, field("Nazwa", name),
    h("div.field", h("span", "Folder z plikami"),
      h("small", "Claude czyta i zmienia pliki w tym folderze w rozmowach projektu."),
      setting("tools.mode") === "off" && h("small", "Teraz nie ma do niego dostępu: włącz go w Ustawienia → Dostęp do plików i poleceń."),
      where, h("span.inline", h("button.button", { type: "button", onclick: choose }, "Wybierz folder…"), unpin)),
    field("Opis", description), field("Instrukcje", instructions), field("Kontekst", context),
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
