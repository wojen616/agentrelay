// Prompt Workshop: edytor gotowego promptu obok rozmowy.
import { locale, tr } from "./i18n.js";
import { act, ask, debounce, dialog, h, iconButton, menu, toast } from "./dom.js";
import { deliver } from "./handoff.js";
import { call } from "./rpc.js";
import { state } from "./state.js";

/** Różnice linia po linii (najdłuższy wspólny podciąg). */
function lineDiff(before, after) {
  const a = before.split("\n"), b = after.split("\n");
  const table = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--) for (let j = b.length - 1; j >= 0; j--) table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
  const out = [];
  for (let i = 0, j = 0; i < a.length || j < b.length;) {
    if (i < a.length && j < b.length && a[i] === b[j]) { out.push(["", `  ${a[i]}`]); i++; j++; }
    else if (j < b.length && (i === a.length || table[i][j + 1] >= table[i + 1][j])) out.push(["add", `+ ${b[j++]}`]);
    else out.push(["del", `- ${a[i++]}`]);
  }
  return out;
}

export function workshop(composer) {
  const prompt = h("textarea.prompt-editor", { "aria-label": tr("codex.final_prompt"), placeholder: tr("codex.prompt_placeholder"), spellcheck: "false" });
  const savePrompt = debounce(act(async () => {
    const text = prompt.value;
    if (!state.id && !text) return;
    await composer.ensure();
    state.conversation.prompt = prompt.value = text;
    await call("codex.prompt_save", { id: state.id, text });
  }), 500);
  prompt.addEventListener("input", savePrompt);
  const set = (text) => { prompt.value = text; savePrompt(); };
  const button = (label, run, cls = "") => h("button.button.small", { type: "button", class: cls, onclick: act(async () => {
    if (!prompt.value.trim()) return toast(tr("codex.empty_prompt"), "error");
    await run(prompt.value);
  }) }, label);
  const refine = (action) => async (text) => { await composer.ensure(); await call("codex.refine", { id: state.id, action, prompt: text }); };
  // Te same zasady co przy karcie promptu: idą pliki wybrane przy ostatniej wersji, a szkic Claude nie jest nadpisywany.
  const hand = ({ new_session = false, run = false } = {}) => async (text) => {
    await composer.ensure();
    await call("codex.version_add", { id: state.id, text });
    const target = new_session ? "new" : (await call("handoff.targets")).current ?? "new";
    const result = await deliver({ conversation: state.id, target, text, run, window: true, reveal: run });
    if (result) toast(tr("handoff.handed_files", { count: result.attachments.length }));
  };

  async function templates(anchor) {
    const items = await call("codex.templates");
    if (!items.length) return toast(tr("codex.no_templates"));
    menu(anchor, [...items.map((t) => ({ label: t.title, run: () => set(t.text) })), "-",
      ...items.map((t) => ({ label: tr("codex.delete_template", { name: t.title }), danger: true, run: () => call("codex.prompt_delete", { id: t.id }) }))]);
  }

  async function versions() {
    const items = state.id ? await call("codex.versions", { id: state.id }) : [];
    if (!items.length) return toast(tr("codex.no_versions"));
    const d = dialog(tr("codex.versions"), { wide: true });
    const view = h("pre.diff", { tabindex: 0 });
    let shown = items[0];
    const show = (v) => { shown = v; view.replaceChildren(...lineDiff(v.text.slice(0, 40000), prompt.value.slice(0, 40000)).map(([cls, line]) => h("span", { class: cls }, `${line}\n`))); };
    d.body.append(h("p.muted", tr("codex.compare_hint")), h("div.actions.versions", items.map((v, i) => h("button.button.small", { type: "button", onclick: () => show(v) },
      `${items.length - i} · ${new Date(v.created_at * 1000).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })}`))), view,
    h("div.actions", h("button.button", { type: "button", onclick: () => { set(shown.text); d.close(); } }, tr("codex.restore_version"))));
    show(shown);
  }

  const el = h("aside.workshop",
    h("div.composer-head", h("b.grow", tr("codex.final_prompt")), iconButton("close", tr("common.close"), () => composer.setMode("chat"))),
    prompt,
    h("div.actions",
      button("Copy Prompt", async (text) => { await call("clipboard.write", { text }); toast(tr("common.copied")); }),
      button("Improve Prompt", refine("improve")), button("Shorten Prompt", refine("shorten")), button("Expand Prompt", refine("expand"))),
    h("div.actions",
      button("Send to Claude", hand({}), "primary"), button("Send to Claude — New Session", hand({ new_session: true })),
      button(tr("codex.run_now"), async (text) => { if (await ask(tr("codex.run_now"), { text: tr("codex.run_now_text"), ok: tr("codex.run_now") })) await hand({ new_session: true, run: true })(text); })),
    h("div.actions",
      button("Save as Template", async (text) => { const name = await ask("Save as Template", { value: state.conversation?.title ?? "", ok: tr("common.save") }); if (name) { await call("codex.template_save", { title: name, text }); toast(tr("codex.template_saved")); } }),
      h("button.button.small", { type: "button", onclick: act((e) => templates(e.target)) }, tr("codex.templates")),
      h("button.button.small", { type: "button", onclick: act(versions) }, tr("codex.versions"))));

  let last = null;
  /** Po przejściu do innej rozmowy zawsze; w tej samej tylko, gdy użytkownik akurat nie pisze. */
  const sync = () => {
    if (state.id === last && document.activeElement === prompt) return;
    last = state.id;
    prompt.value = state.conversation?.prompt ?? "";
  };
  return { el, sync };
}
