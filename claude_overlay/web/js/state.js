// Wspólny stan strony i operacje na rozmowach.
import { tr } from "./i18n.js";
import { call, emit, on } from "./rpc.js";
import { codex } from "./flavor.js";

/** Jedna otwarta rozmowa: główny czat albo wątek obok niego. Zdarzenia panelu mają jego przedrostek. */
class Pane {
  constructor(prefix) {
    this.prefix = prefix;
    this.ticket = 0;
    this.target = null;
    Object.assign(this, this.blank());
  }

  blank(pending = {}) {
    return { id: null, conversation: null, messages: [], usage: null, draft: null, ask: null, wait: null, queue: [], threads: [],
      // ustawienia rozmowy, której jeszcze nie ma w bazie
      pending: { model: null, project_id: null, params: {}, ...(codex && { mode: this.main && setting("codex.mode") === "workshop" ? "workshop" : "chat" }), ...pending } };
  }

  get main() { return !this.prefix; }
  /** Czat, z którego wyrasta ten wątek; nie musi być tym, który widać obok. */
  get parentId() { return this.conversation?.thread_of ?? this.pending.thread_of; }
  get draftKey() { return this.main ? "new" : `side:${this.parentId}`; }
  on(name, fn) { on(this.prefix + name, fn); }
  emit(name, data) { emit(this.prefix + name, data); }
  model() { return this.conversation?.model ?? this.pending.model ?? defaultModel(); }
  mode() { return this.conversation?.mode ?? this.pending.mode ?? "chat"; }
  modelInfo(id = this.model()) { return state.models.find((m) => m.id === id) ?? { id, name: id, efforts: state.efforts, images: true, context: 0, max_output: 128000 }; }
  params() { return this.conversation?.params ?? this.pending.params; }
  projectId() { return this.conversation ? this.conversation.project_id : this.pending.project_id; }
  busy() { return this.id !== null && state.active.has(this.id); }

  /** Zmienia się przy każdym przejściu między rozmowami; pozwala porzucić nieaktualną decyzję. */
  navigation() { return this.ticket; }

  async open(id) {
    const mine = ++this.ticket;
    this.target = id;
    const data = await call("chat.open", { id });
    if (mine !== this.ticket) return; // użytkownik zdążył wybrać inną rozmowę
    const changed = this.id !== id;
    data.messages.forEach(merge);
    data.active ? state.active.add(id) : state.active.delete(id);
    Object.assign(this, { id, conversation: data.conversation, messages: data.messages, usage: data.usage, ask: data.ask, wait: data.wait, queue: data.queue, threads: data.threads });
    if (changed) { this.draft = data.draft; if (this.main) call("app.set_current", { id }); }
    this.emit("chat", { changed });
  }

  reload() { return this.target ? this.open(this.target) : undefined; }

  async fresh(pending = {}) {
    this.ticket++;
    this.target = null;
    Object.assign(this, this.blank(pending));
    if (this.main) call("app.set_current", { id: null });
    this.draft = await call("draft.get", { key: this.draftKey });
    this.emit("chat", { changed: true, fresh: true });
  }

  /** Zmienia ustawienie rozmowy niezależnie od tego, czy już istnieje w bazie. */
  async change(changes) {
    if (this.id) this.conversation = await call("chat.update", { id: this.id, changes });
    else Object.assign(this.pending, changes);
    this.emit("options");
  }

  async send(text, attachments) {
    const { conversation } = await call("chat.send", { id: this.id, text, attachments, options: this.id ? null : this.pending });
    await this.open(conversation);
  }
}

export var state = Object.assign(new Pane(""), {
  view: "full", settings: {}, models: [], efforts: [], shortcuts: {}, pad_actions: [], key: {}, limits: {}, lists: { conversations: [], folders: [], projects: [] },
  active: new Set(),
});
export const side = new Pane("side:");
const panes = [state, side];

export function setting(key) { return state?.settings[key]; } // deklaracja: pierwszy panel pyta o ustawienia, zanim moduł się skończy
/** Model, którym pójdzie wiadomość, gdy rozmowa nie ma własnego. */
const defaultModel = () => codex ? setting("codex.model") || (state.models.find((m) => m.default)?.id ?? "") : setting("claude.model");
/** Czy jest czym rozmawiać: plan przez Claude Code albo klucz API. */
export const ready = () => !!(state.key.present || state.key.plan?.ready);
export const save = (values) => call("settings.set", { values });
// Skróty dla części interfejsu, które dotyczą tylko głównego czatu.
export const model = () => state.model();
export const modelInfo = (id) => state.modelInfo(id);
export const params = () => state.params();
export const projectId = () => state.projectId();
export const busy = () => state.busy();
export const navigation = () => state.navigation();
export const open = (id) => state.open(id);
export const reload = () => state.reload();
export const fresh = (pending) => state.fresh(pending);
export const change = (changes) => state.change(changes);

const ATTENTION = { ask: "thread.asking", question: "thread.question", error: "thread.error", limit: "thread.waiting",
  interrupted: "thread.interrupted", unfinished: "thread.unfinished" };
/** Krótki opis stanu wątku na listach: czego od użytkownika chce, co robi, a w spokoju liczba wiadomości. */
export const threadNote = (t) => t.attention ? tr(ATTENTION[t.attention]) : t.active ? tr("thread.writing") : t.waiting ? tr("thread.waiting")
  : t.unread ? tr("thread.unread") : String(t.count);

// Zdarzenia strumienia i odpowiedzi wywołań przychodzą niezależnie: porcja tekstu może wyprzedzić zrzut
// rozmowy, a zrzut może być od niej nowszy. Każda porcja zna swoją pozycję, więc scalenie jest jednoznaczne.
const tails = new Map();

function merge(message) {
  const tail = tails.get(message.id);
  if (message.status !== "streaming" || !tail) return;
  for (const key of ["text", "thinking"]) {
    const { at, part } = tail[key], have = message[key];
    if (at <= have.length && at + part.length > have.length) message[key] = have.slice(0, at) + part;
  }
}

on("delta", (d) => {
  let tail = tails.get(d.message);
  if (!tail) tails.set(d.message, tail = { text: { at: d.at.text, part: "" }, thinking: { at: d.at.thinking, part: "" } });
  for (const key of ["text", "thinking"]) {
    if (tail[key].at + tail[key].part.length !== d.at[key]) tail[key] = { at: d.at[key], part: "" };
    tail[key].part += d[key];
  }
  for (const pane of panes) {
    const message = d.conversation === pane.id && pane.messages.find((m) => m.id === d.message);
    if (message) { merge(message); pane.emit("stream", message); }
  }
});

const options = () => panes.forEach((p) => p.emit("options"));
const family = (id) => id === side.target || state.threads.some((t) => t.id === id);

on("lists", async () => { state.lists = await call("app.lists"); emit("lists-ready"); });
on("settings", (s) => { state.settings = s; emit("settings-ready"); });
on("models", (m) => { state.models = m; options(); });
on("key", (k) => { state.key = k; emit("key-ready"); });
on("eye", ({ on }) => { state.eye = on; options(); });
on("limits", (l) => { state.limits = l; });
on("conversation", (c) => { for (const p of panes) if (c.id === p.id) { p.conversation = c; p.emit("options"); } });
on("deleted", ({ id }) => {
  if (id === side.id || id === side.parentId) emit("close-thread"); // wątki znikają razem ze swoim czatem
  if (id === state.id) return fresh();
  if (family(id)) reload();
});
on("thread", ({ conversation }) => {
  for (const p of panes) if (conversation === p.target) p.reload();
  if (side.target && conversation === side.parentId) side.reload(); // „zakończony” przychodzi z numerem czatu, z którego wątek wyrasta
});
on("ask", ({ conversation }) => { if (family(conversation)) reload(); });
on("queue", ({ conversation, items }) => { for (const p of panes) if (conversation === p.id) { p.queue = items; p.emit("queue-ready"); } });
on("generation", ({ conversation, message, state: phase }) => {
  phase === "started" ? state.active.add(conversation) : state.active.delete(conversation);
  if (phase === "finished") tails.delete(message);
  for (const p of panes) if (conversation === p.target) p.reload(); // także wtedy, gdy ta rozmowa dopiero się otwiera
  if (family(conversation)) reload(); // licznik i stan wątku w głównym czacie
  emit("activity");
});
