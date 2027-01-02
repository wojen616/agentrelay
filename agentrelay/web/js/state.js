// Wspólny stan strony i operacje na rozmowach.
import { tr } from "./i18n.js";
import { call, codexCall, emit, on } from "./rpc.js";
import { codex } from "./flavor.js";

/** Jedna otwarta rozmowa: główny czat albo wątek obok niego. Zdarzenia panelu mają jego przedrostek. */
export class Pane {
  /** `panel`: konsultacja z Codexem w oknie Claude; idzie do historii i silnika Codexa. */
  constructor(prefix, { panel = false } = {}) {
    this.prefix = prefix;
    this.panel = panel;
    this.isCodex = panel || codex; // nie „codex”: tak nazywa się w `state` stan modułu
    this.channel = panel ? "codex:" : ""; // przedrostek zdarzeń z backendu
    this.call = panel ? codexCall : call;
    this.ticket = 0;
    this.target = null;
    Object.assign(this, this.blank());
  }

  blank(pending = {}) {
    return { id: null, review: null, conversation: null, messages: [], usage: null, draft: null, ask: null, wait: null, queue: [], interjections: [], threads: [],
      // ustawienia rozmowy, której jeszcze nie ma w bazie
      pending: { model: null, project_id: null, params: {}, ...(this.isCodex && { mode: this.panel ? setting("codex.claude_panel")?.mode ?? "chat" : this.main && setting("codex.mode") === "workshop" ? "workshop" : "chat" }), ...pending } };
  }

  get main() { return !this.prefix; }
  /** Modele, którymi można tu pisać. */
  modelList() { return this.panel ? (state.codex?.models ?? []).map((m) => ({ ...m, context: 0, max_output: 0 })) : state.models; }
  /** Czy każda wiadomość idzie ze zrzutem ekranu („oko”). */
  looks() { return !!state.eye; }
  /** Czat, z którego wyrasta ten wątek; nie musi być tym, który widać obok. */
  get parentId() { return this.conversation?.thread_of ?? this.pending.thread_of; }
  /** Niezapisana rozmowa ma szkic osobny dla każdego projektu i jeden poza projektami. */
  get draftKey() { return !this.main ? `side:${this.parentId}` : this.pending.project_id ? `new:${this.pending.project_id}` : "new"; }
  on(name, fn) { on(this.prefix + name, fn); }
  emit(name, data) { emit(this.prefix + name, data); }
  model() { return this.conversation?.model ?? this.pending.model ?? defaultModel(this); }
  mode() { return this.conversation?.mode ?? this.pending.mode ?? "chat"; }
  modelInfo(id = this.model()) { return this.modelList().find((m) => m.id === id) ?? { id, name: id, efforts: this.panel ? [] : state.efforts, images: true, context: 0, max_output: 128000 }; }
  params() { return this.conversation?.params ?? this.pending.params; }
  projectId() { return this.conversation ? this.conversation.project_id : this.pending.project_id; }
  busy() { return this.id !== null && state.active.has(this.id); }

  /** Zmienia się przy każdym przejściu między rozmowami; pozwala porzucić nieaktualną decyzję. */
  navigation() { return this.ticket; }

  async open(id) {
    const mine = ++this.ticket;
    this.target = id;
    const data = await this.call("chat.open", { id });
    if (mine !== this.ticket) return; // użytkownik zdążył wybrać inną rozmowę
    const changed = this.id !== id;
    data.messages.forEach(merge);
    data.active ? state.active.add(id) : state.active.delete(id);
    Object.assign(this, { id, conversation: data.conversation, messages: data.messages, usage: data.usage, review: data.review, ask: data.ask, wait: data.wait, queue: data.queue, interjections: data.interjections, threads: data.threads });
    if (changed) { this.draft = data.draft; if (this.main) call("app.set_current", { id }); }
    this.emit("chat", { changed });
  }

  reload() { return this.target ? this.open(this.target) : undefined; }

  async fresh(pending = {}) {
    this.ticket++;
    this.target = null;
    Object.assign(this, this.blank(pending));
    if (this.main) this.rememberPending();
    this.draft = await this.call("draft.get", { key: this.draftKey });
    this.emit("chat", { changed: true, fresh: true });
  }

  /** Zmienia ustawienie rozmowy niezależnie od tego, czy już istnieje w bazie. */
  async change(changes) {
    const pending = this.pending, id = this.id;
    if (id) {
      const updated = await this.call("chat.update", { id, changes });
      if (id !== this.id) return;
      this.conversation = updated;
    } else {
      // Nowy model w jeszcze niezapisanej rozmowie też nie poszerza dostępu.
      if (this.main && !this.isCodex && changes.model && !("access" in (changes.params ?? {}) && changes.params.access !== this.pending.params?.access)) {
        const params = { ...this.pending.params, ...changes.params };
        const access = await call("chat.kept_access", { previous: this.pending.model ?? "", model: changes.model, access: params.access ?? "", project_id: this.pending.project_id ?? null });
        changes = { ...changes, params: access ? { ...params, access } : params };
      }
      if (pending !== this.pending || this.id) return;
      Object.assign(this.pending, changes);
      if (this.main && "project_id" in changes) { this.rememberPending(); this.emit("moved"); }
    }
    this.emit("options");
  }

  /** Aktywna jest niezapisana rozmowa: ona też ma wrócić po zamknięciu i w drugim widoku. */
  rememberPending() { call("app.set_current", { id: null, project: this.pending.project_id }); }

  async send(text, attachments) {
    const { conversation } = await this.call("chat.send", { id: this.id, text, attachments, options: this.id ? null : this.pending });
    await this.open(conversation);
  }
}

export var state = Object.assign(new Pane(""), {
  view: "full", settings: {}, models: [], efforts: [], shortcuts: {}, key: {}, limits: {}, lists: { conversations: [], folders: [], projects: [] },
  active: new Set(), consultants: {},
});
export const side = new Pane("side:");
const panes = [state, side];
const panels = [];

export function setting(key) { return state?.settings[key]; } // deklaracja: pierwszy panel pyta o ustawienia, zanim moduł się skończy
/** Model, którym pójdzie wiadomość, gdy rozmowa nie ma własnego. */
const consultant = (pane) => state.consultants[pane.projectId?.() ?? ""] ?? state.consultants[""];
const defaultModel = (pane) => pane.isCodex ? setting("codex.model") || (pane.modelList().find((m) => m.default)?.id ?? "") : consultant(pane)?.model || setting("claude.model");
export const defaultEffort = (pane) => pane.conversation?.default_effort ??
  (pane.isCodex ? setting("codex.effort") : consultant(pane)?.effort ?? setting("claude.effort"));
/** Czy jest czym rozmawiać: plan przez Claude Code albo klucz API. */
export const ready = () => !!(state.key.present || state.key.plan?.ready || state.consultants[""]?.ready);
on("consultants", (found) => { state.consultants = found; state.emit("options"); side.emit("options"); emit("codex-changed"); }); // przycisk review zależy od Recenzenta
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

function delta(d, targets) {
  let tail = tails.get(d.message);
  if (!tail) tails.set(d.message, tail = { text: { at: d.at.text, part: "" }, thinking: { at: d.at.thinking, part: "" } });
  for (const key of ["text", "thinking"]) {
    if (tail[key].at + tail[key].part.length !== d.at[key]) tail[key] = { at: d.at[key], part: "" };
    tail[key].part += d[key];
  }
  for (const pane of targets) {
    const message = d.conversation === pane.id && pane.messages.find((m) => m.id === d.message);
    if (message) { merge(message); pane.emit("stream", message); }
  }
}
on("delta", (d) => delta(d, panes));

/** Podłącza panel „Ask Codex” do zdarzeń modułu Codex (okno Claude dostaje je z przedrostkiem). */
export function attach(pane) {
  panels.push(pane);
  on("codex:delta", (d) => delta(d, [pane]));
  on("codex:conversation", (c) => { if (c.id === pane.id) { pane.conversation = c; pane.emit("options"); } });
  on("codex:thread", ({ conversation }) => { if (conversation === pane.target) pane.reload(); });
  on("codex:ask", ({ conversation }) => { if (conversation === pane.target) pane.reload(); });
  on("codex:queue", ({ conversation, items }) => { if (conversation === pane.id) { pane.queue = items; pane.emit("queue-ready"); } });
  on("codex:interject", ({ conversation, items }) => { if (conversation === pane.id) { pane.interjections = items; pane.emit("interject-ready"); } });
  on("codex:generation", ({ conversation, message, state: phase }) => {
    phase === "started" ? state.active.add(conversation) : state.active.delete(conversation);
    if (phase === "finished") tails.delete(message);
    if (conversation === pane.target) pane.reload();
    emit("activity");
  });
}
const options = () => [...panes, ...panels].forEach((p) => p.emit("options"));
const family = (id) => id === side.target || state.threads.some((t) => t.id === id);

on("lists", async () => {
  state.lists = await call("app.lists");
  const gone = state.pending.project_id;
  if (!state.id && !state.target && gone && !state.lists.projects.some((p) => p.id === gone)) await state.change({ project_id: null });
  emit("lists-ready");
});
on("settings", (s) => { state.settings = s; emit("settings-ready"); });
on("models", (m) => { state.models = m; options(); });
on("key", (k) => { state.key = k; emit("key-ready"); });
on("eye", ({ on }) => { state.eye = on; options(); });
on("limits", (l) => { state.limits = l; });
// Po zmianie ról niezapisana rozmowa, która szła za domyślnym modelem, nie dostaje przy tym szerszego dostępu.
export function holdAccess(held) {
  const access = !state.isCodex && !state.id && !state.pending.model && held?.[state.pending.project_id ?? ""];
  if (!access || state.pending.params?.access) return;
  state.pending.params = { ...state.pending.params, access };
  state.emit("options");
}
on("defaults", holdAccess);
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
on("review", ({ conversation }) => { for (const p of panes) if (conversation === p.target) p.reload(); });
on("queue", ({ conversation, items }) => { for (const p of panes) if (conversation === p.id) { p.queue = items; p.emit("queue-ready"); } });
on("interject", ({ conversation, items }) => { for (const p of panes) if (conversation === p.id) { p.interjections = items; p.emit("interject-ready"); } });
on("generation", ({ conversation, message, state: phase }) => {
  phase === "started" ? state.active.add(conversation) : state.active.delete(conversation);
  if (phase === "finished") tails.delete(message);
  for (const p of panes) if (conversation === p.target) p.reload(); // także wtedy, gdy ta rozmowa dopiero się otwiera
  if (family(conversation)) reload(); // licznik i stan wątku w głównym czacie
  emit("activity");
});
