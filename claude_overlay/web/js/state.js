// Wspólny stan strony i operacje na rozmowach.
import { call, emit, on } from "./rpc.js";

export const state = {
  view: "full", settings: {}, models: [], efforts: [], shortcuts: {}, pad_actions: [], key: {}, limits: {}, lists: { conversations: [], folders: [], projects: [] },
  active: new Set(),
  id: null, conversation: null, messages: [], usage: null, draft: null, ask: null, queue: [],
  pending: { model: null, project_id: null, params: {} }, // ustawienia rozmowy, której jeszcze nie ma w bazie
};

export const setting = (key) => state.settings[key];
/** Czy jest czym rozmawiać: plan przez Claude Code albo klucz API. */
export const ready = () => !!(state.key.present || state.key.plan?.ready);
export const save = (values) => call("settings.set", { values });
export const model = () => state.conversation?.model ?? state.pending.model ?? setting("claude.model");
export const modelInfo = (id = model()) => state.models.find((m) => m.id === id) ?? { id, name: id, efforts: state.efforts, images: true, context: 0, max_output: 128000 };
export const params = () => state.conversation?.params ?? state.pending.params;
export const projectId = () => state.conversation ? state.conversation.project_id : state.pending.project_id;
export const busy = () => state.id !== null && state.active.has(state.id);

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
  const message = d.conversation === state.id && state.messages.find((m) => m.id === d.message);
  if (message) { merge(message); emit("stream", message); }
});

let ticket = 0, target = null;
/** Zmienia się przy każdym przejściu między rozmowami; pozwala porzucić nieaktualną decyzję. */
export const navigation = () => ticket;
export async function open(id) {
  const mine = ++ticket;
  target = id;
  const data = await call("chat.open", { id });
  if (mine !== ticket) return; // użytkownik zdążył wybrać inną rozmowę
  const changed = state.id !== id;
  data.messages.forEach(merge);
  data.active ? state.active.add(id) : state.active.delete(id);
  Object.assign(state, { id, conversation: data.conversation, messages: data.messages, usage: data.usage, ask: data.ask, queue: data.queue });
  if (changed) { state.draft = data.draft; call("app.set_current", { id }); }
  emit("chat", { changed });
}

export const reload = () => target ? open(target) : undefined;

export async function fresh(pending = {}) {
  ticket++;
  target = null;
  Object.assign(state, { id: null, conversation: null, messages: [], usage: null, ask: null, queue: [], pending: { model: null, project_id: null, params: {}, ...pending } });
  call("app.set_current", { id: null });
  state.draft = await call("draft.get", { key: "new" });
  emit("chat", { changed: true, fresh: true });
}

/** Zmienia ustawienie rozmowy niezależnie od tego, czy już istnieje w bazie. */
export async function change(changes) {
  if (state.id) state.conversation = await call("chat.update", { id: state.id, changes });
  else Object.assign(state.pending, changes);
  emit("options");
}

export async function send(text, attachments) {
  const { conversation } = await call("chat.send", { id: state.id, text, attachments, options: state.id ? null : state.pending });
  await open(conversation);
}

on("lists", async () => { state.lists = await call("app.lists"); emit("lists-ready"); });
on("settings", (s) => { state.settings = s; emit("settings-ready"); });
on("models", (m) => { state.models = m; emit("options"); });
on("key", (k) => { state.key = k; emit("key-ready"); });
on("eye", ({ on }) => { state.eye = on; emit("options"); });
on("limits", (l) => { state.limits = l; });
on("conversation", (c) => { if (c.id === state.id) { state.conversation = c; emit("options"); } });
on("deleted", ({ id }) => { if (id === state.id) fresh(); });
on("thread", ({ conversation }) => { if (conversation === target) reload(); });
on("queue", ({ conversation, items }) => { if (conversation === state.id) { state.queue = items; emit("queue-ready"); } });
on("generation", ({ conversation, message, state: phase }) => {
  phase === "started" ? state.active.add(conversation) : state.active.delete(conversation);
  if (phase === "finished") tails.delete(message);
  if (conversation === target) reload(); // także wtedy, gdy ta rozmowa dopiero się otwiera
  emit("activity");
});
