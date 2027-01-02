// Wątek obok głównego czatu: osobny edytor i osobna odpowiedź, która może biec równolegle.
import { tr } from "./i18n.js";
import { act, ask, h, iconButton, menu } from "./dom.js";
import { Chat } from "./chat.js";
import { Composer } from "./composer.js";
import { call, emit, on } from "./rpc.js";
import { side, state } from "./state.js";
import { codex } from "./flavor.js";

export class SidePanel {
  /** @param extra przycisk listy wątków w nakładce, gdzie panel zasłania nagłówek czatu */
  constructor(onheader, extra, Editor = Composer) {
    this.chosen = new Map(); // czat → ostatnio otwarty w nim wątek; null, gdy użytkownik sam go zamknął
    this.chat = new Chat(side);
    this.composer = new Editor(side);
    this.title = h("span.title");
    this.done = iconButton("check", tr("thread.mark_done"), act(() => this.toggleDone()), "thread-mark");
    this.more = iconButton("more", tr("thread.options"), (e) => menu(e.currentTarget, [
      !this.done.disabled && { icon: "check", label: this.done.title, run: () => this.toggleDone() },
      { icon: "trash", label: tr("thread.delete"), danger: true, run: () => this.remove() }]));
    this.closed = h("div.closed-thread", { hidden: true }, h("span", tr("thread.closed")),
      h("button.button.primary.reopen", { type: "button", onclick: act(() => this.toggleDone()) }, tr("thread.reopen")));
    this.el = h("aside.side", { "aria-label": tr("common.thread") },
      h("header.bar", { onpointerdown: onheader }, iconButton("left", tr("thread.close"), () => this.dismiss()), this.title, h("span.grow"), extra, this.done, this.more),
      this.chat.el, this.closed, this.composer.el);
    side.on("chat", () => {
      if (side.id) this.chosen.set(side.parentId, side.id);
      this.draw();
      this.report();
    });
    addEventListener("focus", () => this.report());
  }

  get isOpen() { return document.documentElement.classList.contains("with-side"); }

  /** Backend musi wiedzieć, który wątek widać, żeby nie powiadamiać o tym, na co użytkownik patrzy. */
  report() {
    const id = this.isOpen ? side.id : null;
    if (id || this.reported) call("thread.viewing", { view: codex ? "codex" : document.documentElement.dataset.view, id }).catch(() => {});
    this.reported = id;
  }

  draw() {
    this.title.textContent = side.conversation?.title || tr("common.new_thread");
    this.more.hidden = !side.id;
    const thread = this.thread();
    const label = tr(thread?.done ? "thread.reopen" : "thread.mark_done");
    Object.assign(this.done, { hidden: !thread, disabled: !!thread?.active, title: label });
    this.done.setAttribute("aria-label", label);
    this.done.setAttribute("aria-pressed", String(!!thread?.done));
    this.done.classList.toggle("on", !!thread?.done);
    this.closed.hidden = !thread?.done || thread.active;
  }

  /** Stan z samego wątku, bo obok może być otwarty inny czat, z inną listą wątków. */
  thread() { return side.id && side.conversation ? { id: side.id, done: !!side.conversation.done, active: side.busy() } : null; }

  async toggleDone() {
    const thread = this.thread();
    if (thread) await call("thread.done", { id: thread.id, done: !thread.done });
  }

  /** Pokazuje panel bez zabierania fokusu. */
  reveal() {
    document.documentElement.classList.add("with-side");
    this.draw();
    this.report();
    this.chat.toBottom();
    emit("resized");
  }

  show() {
    document.documentElement.classList.remove("show-context");
    this.reveal();
    this.composer.focus();
  }

  /** Po przejściu do innego czatu panel pokazuje jego wątek, a nie ten z poprzedniego. */
  async follow() {
    const root = document.documentElement;
    if (root.dataset.mode === "mini") return;
    const known = this.chosen.get(state.id);
    let id = state.threads.some((t) => t.id === known) ? known : null;
    // Zamknięty panel nie otwiera się sam tam, gdzie zasłoniłby czat albo warsztat.
    const covers = getComputedStyle(this.el).position !== "static" || state.mode() === "workshop";
    if (!id && known !== null && (this.isOpen || !covers)) {
      const latest = [...state.threads].sort((a, b) => b.updated_at - a.updated_at);
      id = (latest.find((t) => t.active) ?? latest.find((t) => !t.done) ?? latest[0])?.id;
    }
    if (!id) {
      if (!state.id || side.parentId !== state.id) this.close();
      return;
    }
    this.composer.saveDraft.flush();
    await side.open(id);
    if (side.target === id) this.reveal();
  }

  async open(id, message) {
    this.composer.saveDraft.flush();
    await side.open(id);
    if (side.target !== id) return; // w międzyczasie przełączono czat albo wątek
    this.show();
    if (message) this.chat.scrollTo(message);
  }

  /** Wątek powstaje w bazie dopiero z pierwszą wiadomością, więc puste nie zostają. */
  async start(anchor) {
    const c = state.conversation;
    this.composer.saveDraft.flush();
    await side.fresh({ thread_of: state.id, anchor_id: anchor, model: state.model(), project_id: c.project_id, params: { ...c.params } });
    this.show();
  }

  /** Zamknięcie przez użytkownika: ten czat ma zostać bez wątku także po powrocie. */
  dismiss() {
    if (this.isOpen) this.chosen.set(side.parentId, null);
    return this.close();
  }

  close() {
    const open = this.isOpen;
    if (open) this.composer.saveDraft.flush();
    side.ticket++; // porzuca też wątek, który dopiero się wczytuje
    side.target = null;
    Object.assign(side, side.blank());
    if (!open) return false;
    document.documentElement.classList.remove("with-side");
    this.report();
    emit("resized");
    return true;
  }

  async remove() {
    if (await ask(tr("thread.delete_title"), { text: tr("thread.delete_text"), ok: tr("common.delete"), danger: true })) await call("chat.delete", { id: side.id });
  }
}
