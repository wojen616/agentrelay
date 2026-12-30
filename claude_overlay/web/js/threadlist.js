// Kolumna z wątkami otwartej rozmowy. Włącza ją i wyłącza ikona wątków w nagłówku.
import { tr } from "./i18n.js";
import { h, icon } from "./dom.js";
import { emit, on } from "./rpc.js";
import { side, state, threadNote } from "./state.js";
import { activity, slot } from "./activity.js";

export class ThreadList {
  /** @param create nowy wątek; picked po wyborze pozycji */
  constructor({ create, picked, onheader }) {
    this.doneOpen = false;
    this.list = h("div.thread-list");
    this.el = h("aside.threadlist", { "aria-label": tr("header.threads") },
      h("header.bar", { onpointerdown: onheader }, h("b", tr("header.threads"))),
      h("button.row.thread-new", { type: "button", onclick: create }, icon("plus"), h("span.grow", tr("common.new_thread"))),
      this.list);
    this.picked = picked;
    on("chat", () => this.draw());
    side.on("chat", () => this.draw());
  }

  entry(t) {
    const lead = slot(() => activity.threads[t.id], { cls: "lead", fallback: icon(t.done ? "check" : "thread") });
    const note = threadNote(t);
    const current = t.id === side.id;
    return h("button.row.thread-row", { type: "button", "data-thread": t.id, title: t.title || tr("common.thread"), "aria-current": current ? "true" : null,
      class: [t.attention && "attention", t.unread && "unread", current && "current"].filter(Boolean).join(" "),
      onclick: () => { emit("open-thread", { id: t.id }); this.picked(); } },
      lead, h("span.grow", h("span.name", t.title || tr("common.thread")), note !== String(t.count) && h("small", note)), h("small.count", String(t.count)));
  }

  draw() {
    const focused = this.list.contains(document.activeElement) ? document.activeElement.dataset.thread ?? "done" : null;
    const done = state.threads.filter((t) => t.done);
    const group = done.length ? h("details.thread-group", { open: this.doneOpen },
      h("summary", icon("right"), h("span.grow", tr("thread.done_group", { count: done.length })), done.some((t) => t.unread) && h("span.dot.new")),
      done.map((t) => this.entry(t))) : null;
    group?.addEventListener("toggle", () => { this.doneOpen = group.open; });
    this.list.replaceChildren(...state.threads.filter((t) => !t.done).map((t) => this.entry(t)), ...(group ? [group] : []));
    if (focused) (focused === "done" ? this.list.querySelector("summary") : this.list.querySelector(`[data-thread="${focused}"]`))?.focus({ preventScroll: true });
  }
}
