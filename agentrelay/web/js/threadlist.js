// Kolumna z wątkami otwartej rozmowy. Włącza ją i wyłącza ikona wątków w nagłówku.
import { tr } from "./i18n.js";
import { act, h, icon } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { save, setting, side, state, threadNote } from "./state.js";
import { activity, slot } from "./activity.js";
import { threadMark } from "./reviewStatus.js";
import { threadsScopeKey } from "./flavor.js";

const SCOPES = ["project", "all"];
// Po tych zdarzeniach zbiorcza lista może być nieaktualna; o wątki innych czatów trzeba zapytać osobno.
const CHANGES = ["thread", "generation", "ask", "lists", "deleted", "conversation", "activity_changed", "shown"];

export class ThreadList {
  /** @param create nowy wątek; picked po wyborze pozycji */
  constructor({ create, picked, onheader }) {
    this.doneOpen = false;
    this.list = h("div.thread-list");
    this.every = []; // wątki wszystkich czatów; pobierane tylko w zakresie „all”
    this.tabs = h("div.tabs.thread-scope", { role: "tablist", "aria-label": tr("threads.scope") }, SCOPES.map((id) =>
      h("button.tab", { type: "button", role: "tab", "data-scope": id, onclick: () => this.choose(id) }, tr(`threads.scope_${id}`))));
    this.el = h("aside.threadlist", { "aria-label": tr("header.threads") },
      h("header.bar", { onpointerdown: onheader }, h("b", tr("header.threads")), this.tabs),
      h("button.row.thread-new", { type: "button", onclick: create }, icon("plus"), h("span.grow", tr("common.new_thread"))),
      this.list);
    this.picked = picked;
    on("chat", () => this.draw());
    side.on("chat", () => this.draw());
    on("reviews", () => this.draw());
    on("settings-ready", () => { if (this.scope !== this.shown) this.show(); }); // wybór w drugim oknie
    for (const name of CHANGES) on(name, () => { if (this.scope === "all") this.load(); });
    this.show();
  }

  get scope() { return setting(threadsScopeKey) === "all" ? "all" : "project"; }

  choose(id) {
    if (id === this.scope) return;
    state.settings[threadsScopeKey] = id; // od razu, bez czekania na zapis
    this.show();
    act(() => save({ [threadsScopeKey]: id }))();
  }

  /** Rysuje wybrany zakres; dla „all” najpierw pokazuje to, co już ma, potem świeże dane. */
  show() {
    this.shown = this.scope;
    for (const tab of this.tabs.children) tab.setAttribute("aria-selected", String(tab.dataset.scope === this.shown));
    this.draw();
    if (this.shown === "all") this.load();
  }

  /** Jedno pytanie naraz, więc starsza odpowiedź nie nadpisze nowszej. */
  async load() {
    if (this.loading) { this.stale = true; return; }
    this.loading = true;
    try {
      do {
        this.stale = false;
        this.every = await call("thread.all");
        this.draw();
      } while (this.stale);
    } finally { this.loading = false; }
  }

  /** Wątek z innego czatu otwiera się razem z nim, tak jak z powiadomienia. */
  pick(t) {
    if (this.scope !== "all") emit("open-thread", { id: t.id });
    else {
      emit("thread-project", t.project_id);
      emit("picked");
      emit("goto_thread", { thread: t.id, parent: t.chat });
    }
    this.picked();
  }

  entry(t) {
    const lead = slot(() => activity.threads[t.id], { cls: "lead", fallback: icon(t.done ? "check" : "thread") });
    const note = threadNote(t);
    const current = t.id === side.id, title = t.title || tr("common.thread"), status = note !== String(t.count) && note;
    const project = this.scope === "all" && (t.project || tr("threads.no_project"));
    const line = project ? h("small.origin", h("span.project", project), status && h("span.state", `· ${status}`)) : status && h("small", status);
    return h("button.row.thread-row", { type: "button", "data-thread": t.id, title: project ? `${title}\n${project} · ${t.chat_title || tr("common.new_chat")}` : title,
      "aria-current": current ? "true" : null, class: [t.attention && "attention", t.unread && "unread", current && "current"].filter(Boolean).join(" "),
      onclick: () => this.pick(t) },
      lead, h("span.grow", h("span.name", title), line), threadMark(t.id), h("small.count", String(t.count)));
  }

  draw() {
    const focused = this.list.contains(document.activeElement) ? document.activeElement.dataset.thread ?? "done" : null;
    const threads = this.scope === "all" ? this.every : state.threads;
    const done = threads.filter((t) => t.done);
    const group = done.length ? h("details.thread-group", { open: this.doneOpen },
      h("summary", icon("right"), h("span.grow", tr("thread.done_group", { count: done.length })), done.some((t) => t.unread) && h("span.dot.new")),
      done.map((t) => this.entry(t))) : null;
    group?.addEventListener("toggle", () => { this.doneOpen = group.open; });
    this.list.replaceChildren(...threads.filter((t) => !t.done).map((t) => this.entry(t)), ...(group ? [group] : []));
    if (focused) (focused === "done" ? this.list.querySelector("summary") : this.list.querySelector(`[data-thread="${focused}"]`))?.focus({ preventScroll: true });
  }
}
