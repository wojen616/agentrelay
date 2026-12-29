import { tr } from "./i18n.js";
import { act, ask, dialog, h, icon, toast } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { call } from "./rpc.js";
import { setting } from "./state.js";
import { codex } from "./flavor.js";

/** Okno tworzenia lub edycji projektu. Zwraca zapisany projekt albo null. */
export async function editProject(id = null) {
  const p = id ? await call("project.get", { id }) : { name: "", description: "", instructions: "", context: "", folder: "", files: [] };
  return new Promise((resolve) => {
    let saved = null;
    let files = [...p.files];
    const d = dialog(id ? tr("project.title") : tr("common.new_project"), { wide: true, onclose: () => resolve(saved) });
    const name = h("input", { type: "text", value: p.name, required: true, maxlength: 200 });
    const description = h("input", { type: "text", value: p.description });
    const instructions = h("textarea", { rows: 5, value: p.instructions, placeholder: tr("project.instructions_hint") });
    const context = h("textarea", { rows: 5, value: p.context, placeholder: tr("project.context_hint") });
    const tray = h("div.attachments");
    const draw = () => tray.replaceChildren(...files.map((a) => attachmentCard(a, () => { files = files.filter((x) => x !== a); draw(); })));
    draw();
    let folder = p.folder, token = null; // token: nowy wybór z natywnego dialogu, "" = odpięty
    const where = h("small.folder-path"), unpin = h("button.button", { type: "button", onclick: () => { folder = token = ""; show(); } }, tr("side.unpin"));
    const show = () => { where.textContent = folder || tr("project.no_folder"); unpin.hidden = !folder; };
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
    }, field(tr("project.name"), name),
    h("div.field", h("span", tr("project.folder")),
      h("small", tr("project.folder_hint")),
      !codex && setting("tools.mode") === "off" && h("small", tr("project.folder_off")),
      where, h("span.inline", h("button.button", { type: "button", onclick: choose }, tr("project.choose_folder")), unpin)),
    field(tr("project.description"), description), field(tr("project.instructions"), instructions), field(tr("project.context"), context),
    h("div.field", h("span", tr("project.files")), h("small", tr("project.files_hint")), tray,
      h("button.button", { type: "button", onclick: act(async () => {
        const { token, count } = await call("files.pick");
        if (!count) return;
        const result = await call("files.add", { token });
        files.push(...result.attachments); draw(); result.errors.forEach((x) => toast(x, "error"));
      }) }, icon("clip"), tr("common.add_files"))),
    h("div.actions", id && h("button.button.danger", { type: "button", onclick: act(async () => {
      if (await ask(tr("project.delete_title"), { text: tr("project.delete_text"), ok: tr("common.delete"), danger: true })) { await call("project.delete", { id }); d.close(); }
    }) }, tr("project.delete")), h("span.grow"), h("button.button", { type: "button", onclick: d.close }, tr("common.cancel")), h("button.button.primary", { type: "submit" }, tr("common.save"))));
    d.body.append(form);
    if (!id) name.focus();
  });
}
