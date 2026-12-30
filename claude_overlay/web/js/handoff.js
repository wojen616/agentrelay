// Przekazywanie gotowych promptów z Codexa do Claude: karta przy każdej wersji promptu, wysyłka i wstawianie do edytora.
// Te same elementy działają w oknie Codexa i w panelu „Ask Codex”; bloki rozpoznaje i pliki zbiera backend (handoff.*).
import { locale, tr } from "./i18n.js";
import { act, ask, bytes, h, icon, iconButton, toast } from "./dom.js";
import { preview } from "./chat.js";
import { codex } from "./flavor.js";
import { call, emit, on } from "./rpc.js";
import { render } from "./markdown.js";
import { fresh, open, state } from "./state.js";
import { liveFirst, stateName } from "./activity.js";

/** Tani wstępny odsiew: tylko takie wiadomości warto rozbierać po stronie backendu. */
export const PROMPT_HINT = /^ {0,3}(`{3,}|~{3,})[ \t]*prompt\b/im;

const cards = new Set(); // karty na ekranie; znikają z listy, gdy wypadną z dokumentu
const busy = new Set(); // wersje w trakcie przekazywania: drugi klik nie robi nic
const problems = new Map(); // wersja → ostatni błąd, do ponowienia
let targets = null, editor = null;

const list = () => targets ??= call("handoff.targets").catch((error) => { targets = null; throw error; });
const key = (c) => `${c.message}:${c.block}`;

/** Okno Claude podaje swój główny edytor: tam trafiają wstawiane prompty. */
export const setClaudeEditor = (composer) => { editor = composer; };

/**
 * Wstawia tekst i pliki do głównego edytora Claude, bez wysyłania. `target`: czat, 'new' albo nic (bieżący).
 * Istniejącego szkicu nie zastępuje: dopisuje po potwierdzeniu.
 */
export async function insertIntoClaude({ text = "", attachments = [], target }) {
  if (target === "new") { if (state.id) await fresh(); }
  else if (target && target !== state.id) await open(target);
  if (target && target !== "new" && state.id !== target) return false; // użytkownik zdążył wybrać inny czat
  if (document.documentElement.dataset.view === "overlay") emit("close-thread"); // wątek zasłaniałby edytor
  if (editor.editing) editor.cancelEdit();
  if (editor.input.value.trim() || editor.attachments.length) {
    if (!await ask(tr("handoff.draft_title"), { text: tr("handoff.draft_text"), ok: tr("handoff.draft_append") })) return false;
  }
  editor.focus();
  if (text) {
    editor.input.setSelectionRange(editor.input.value.length, editor.input.value.length);
    editor.insert(editor.input.value ? `\n\n${text}` : text);
  }
  const have = new Set(editor.attachments.map((a) => a.sha));
  const added = attachments.filter((a) => !have.has(a.sha));
  if (added.length) editor.add(added);
  editor.saveDraft();
  return true;
}

/** Wywołanie `handoff.deliver`; przy brakujących plikach pyta, zanim cokolwiek pójdzie bez nich. */
export async function deliver(params) {
  let result = await call("handoff.deliver", params);
  if (result.missing) {
    const go = await ask(tr("handoff.missing_title"), { text: tr("handoff.missing_text", { names: result.missing.join(", ") }), ok: tr("handoff.missing_ok") });
    if (!go) return null;
    result = await call("handoff.deliver", { ...params, allow_missing: true });
  }
  return result;
}

const activeChat = async () => (codex ? (await list()).current : state.id) ?? "new";

async function send(card, run) {
  const { data, chat } = card, id = key(data);
  if (busy.has(id)) return;
  busy.add(id);
  problems.delete(id);
  draw(card);
  try {
    const target = data.target ?? await activeChat();
    const blank = !codex && !state.id && target === "new"; // pusty czat Claude przejmuje konsultację
    const result = await deliver({ conversation: card.conversation, message: data.message, block: data.block, target, run,
      window: codex, adopt: blank, options: !codex && !state.id && target === "new" ? state.pending : null });
    if (!result) return;
    if (!run) {
      if (codex) toast(tr("handoff.handed"));
      else await insertIntoClaude({ text: result.text, attachments: result.attachments, target });
      return;
    }
    const note = tr(result.queued ? "handoff.queued" : "handoff.sent_to", { name: result.title || tr("common.new_chat") });
    if (blank && !state.id) await open(result.chat);
    toast(note, "info", !codex && result.chat !== state.id ? act(() => open(result.chat)) : undefined);
    chat.onsent?.();
  } catch (error) {
    problems.set(id, error.message);
    toast(error.message, "error");
  } finally {
    busy.delete(id);
    for (const other of cards) if (key(other.data) === id) draw(other);
  }
}

const select = (card, changes) => call("handoff.select", { conversation: card.conversation, message: card.data.message, block: card.data.block, changes });

function file(card, a) {
  const off = a.kind === "image" && !card.data.enabled;
  const box = h("input", { type: "checkbox", checked: a.checked, disabled: off, "aria-label": tr("handoff.include", { name: a.name }) });
  box.addEventListener("change", act(() => select(card, { check: { [a.id]: box.checked } })));
  return h("figure.prompt-file", { class: [a.checked ? "" : "excluded", a.available ? "" : "missing"].join(" "), "data-id": a.id },
    h("button.prompt-thumb", { type: "button", title: tr("chat.preview_of", { name: a.name }), disabled: !a.available, onclick: act(() => preview(a)) },
      a.kind === "image" && a.available ? h("img", { src: `co://media/thumb/${a.id}`, alt: a.name }) : h("span.file-icon", icon("file"), h("b", a.name.split(".").pop().slice(0, 5)))),
    box, iconButton("close", tr("handoff.remove", { name: a.name }), act(() => select(card, { remove: a.id })), "remove"),
    h("figcaption", { title: `${a.name} · ${bytes(a.size)}` }, !a.available ? tr("handoff.unavailable") : a.old ? tr("handoff.old") : a.name));
}

/** Lista celów: aktywne czaty w osobnej grupie na górze, stan przy tytule. */
async function drawTargets(card, box) {
  const { chats, current, activity } = await list(), here = codex ? current : state.id;
  const label = (id, title) => [title || tr("common.new_chat"), stateName(id, activity)].filter(Boolean).join(" · ");
  const title = (id) => label(id, chats.find((c) => c.id === id)?.title);
  const value = card.data.target ?? "";
  const rest = chats.filter((c) => c.id !== here || c.id === value), live = liveFirst(rest, activity);
  const head = [["", tr("handoff.active", { name: here ? title(here) : tr("common.new_chat") })], ["new", tr("common.new_chat")]];
  const others = rest.filter((c) => !live.includes(c));
  if (value && value !== "new" && !rest.some((c) => c.id === value)) head.push([value, tr("handoff.no_target")]);
  const option = ([v, text]) => h("option", { value: v, selected: v === value }, text);
  const pair = (c) => [c.id, label(c.id, c.title)];
  const nodes = [...head.map(option),
    ...(live.length ? [h("optgroup", { label: `${tr("side.active")} (${live.length})` }, live.map((c) => option(pair(c))))] : []),
    ...others.map((c) => option(pair(c)))];
  const signature = nodes.map((n) => n.outerHTML).join("") + value;
  if (box.dataset.signature === signature) return;
  box.dataset.signature = signature;
  box.replaceChildren(...nodes);
  box.value = value;
}

function draw(card) {
  const { data, el, chat } = card, id = key(data), working = busy.has(id);
  const files = data.items, chosen = files.filter((a) => a.checked).length, images = files.some((a) => a.kind === "image");
  const include = h("input", { type: "checkbox", checked: data.enabled });
  include.addEventListener("change", act(() => select(card, { enabled: include.checked })));
  const target = h("select.prompt-target", { "aria-label": tr("handoff.target"), disabled: working });
  target.addEventListener("change", act(() => select(card, { target: target.value || null })));
  target.addEventListener("blur", () => act(drawTargets)(card, target));
  act(() => drawTargets(card, target))();
  const button = (label, cls, run) => h("button.button.small", { type: "button", class: cls, disabled: working, onclick: act(run) }, label);
  const refine = chat.pane.panel && chat.pane.mode() === "workshop" && h("div.actions.prompt-refine",
    ["improve", "shorten", "expand"].map((action) => button(tr(`handoff.${action}`), "", () => chat.pane.call("codex.refine", { id: card.conversation, action, prompt: data.text }))));
  const problem = problems.get(id), sent = data.sent;
  el.replaceChildren(...[
    h("header", icon("codex"), h("b.grow", tr("handoff.prompt", { version: data.version })),
      button([icon("copy"), tr("common.copy")], "prompt-copy", async () => { await call("clipboard.write", { text: data.text }); toast(tr("common.copied")); })),
    h("pre.prompt-text", { tabindex: 0 }, data.text),
    files.length || data.removed ? h("div.prompt-attachments",
      h("div.prompt-options", h("b", tr("handoff.files", { count: chosen, total: files.length })),
        images ? h("label", include, tr("handoff.shots")) : null,
        files.some((a) => !a.checked && (a.kind !== "image" || data.enabled)) ? button(tr("handoff.all"), "", () => select(card, { check: Object.fromEntries(files.map((a) => [a.id, true])) })) : null,
        data.removed ? button(tr("handoff.restore", { count: data.removed }), "", () => select(card, { restore: true })) : null),
      h("div.prompt-files", files.map((a) => file(card, a)))) : null,
    h("div.prompt-send", h("label", h("span", tr("handoff.target")), target),
      button(tr("handoff.insert"), "prompt-insert", () => send(card, false)),
      button(working ? [h("span.pulse"), tr("handoff.sending")] : tr("codex.send_to_claude"), "primary prompt-run", () => send(card, true))),
    refine,
    problem ? h("p.problem", { role: "alert" }, problem) : null,
    sent ? h("small.prompt-sent", tr("handoff.was_sent", { name: sent.title || tr("common.new_chat"), when: new Date(sent.at * 1000).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" }) })) : null,
  ].filter(Boolean));
  el.setAttribute("aria-busy", String(working));
}

/** Podmienia treść gotowej odpowiedzi: zwykły Markdown, a w miejscu bloków `prompt` karty z przekazywaniem. */
export async function promptBody(chat, node, m) {
  if (node.prompts === m.text) return;
  node.prompts = m.text;
  const conversation = m.conversation_id;
  const found = await call("handoff.cards", { conversation, message: m.id }).catch(() => null);
  if (node.prompts !== m.text || node.text !== m.text) return;
  if (!found?.length) return;
  const lines = m.text.split("\n"), parts = [];
  let at = 0;
  const prose = (to) => {
    const text = lines.slice(at, to).join("\n");
    if (!text.trim()) return;
    const box = h("div");
    render(box, text);
    parts.push(box);
  };
  for (const data of found) {
    prose(data.from);
    const card = { data, chat, conversation, el: h("section.prompt-card", { "data-message": m.id, "data-block": String(data.block) }) };
    cards.add(card);
    draw(card);
    parts.push(card.el);
    at = data.to + 1;
  }
  prose(lines.length);
  node.body._blocks = null;
  node.body.replaceChildren(...parts);
}

/** Wybór, wysłanie albo nowe wiadomości zmieniają karty; lista czatów zmienia tylko cele. */
async function refresh(conversation) {
  for (const card of [...cards]) if (!card.el.isConnected) cards.delete(card);
  const mine = [...cards].filter((c) => !conversation || c.conversation === conversation);
  const messages = new Map();
  for (const card of mine) messages.set(card.data.message, card.conversation);
  for (const [message, cid] of messages) {
    const found = await call("handoff.cards", { conversation: cid, message }).catch(() => []);
    for (const card of mine) {
      const data = card.data.message === message && found.find((d) => d.block === card.data.block);
      if (!data) continue;
      const scroll = card.el.querySelector(".prompt-text")?.scrollTop ?? 0;
      card.data = data;
      draw(card);
      card.el.querySelector(".prompt-text").scrollTop = scroll;
    }
  }
}

// Zmiana stanów czatów odświeża same listy celów, bez przebudowy kart; otwartej listy nie ruszamy.
function retarget() {
  targets = null;
  for (const card of cards) {
    const box = card.el.querySelector("select.prompt-target");
    if (box && box !== document.activeElement) act(drawTargets)(card, box);
  }
}
for (const name of ["generation", "ask", "thread", "activity_changed", "codex_tasks"]) on(name, retarget);
const redraw = () => { targets = null; for (const card of [...cards]) card.el.isConnected ? draw(card) : cards.delete(card); };
on("handoff", ({ conversation }) => act(refresh)(conversation));
for (const name of ["lists", "deleted", "shown"]) on(name, redraw);
state.on("chat", redraw);
