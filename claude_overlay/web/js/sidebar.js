// Lewy panel: historia, foldery, projekty, filtry.
import { act, ask, h, icon, iconButton, menu, toast } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { fresh, open, state } from "./state.js";
import { editProject } from "./projects.js";

const DAY = 86400;
function group(t) {
  const midnight = new Date().setHours(0, 0, 0, 0) / 1000;
  if (t >= midnight) return "Dzisiaj";
  if (t >= midnight - DAY) return "Wczoraj";
  if (t >= midnight - 7 * DAY) return "Ostatnie 7 dni";
  if (t >= midnight - 30 * DAY) return "Ostatnie 30 dni";
  const d = new Date(t * 1000), name = d.toLocaleString("pl", { month: "long", year: "numeric" });
  return name[0].toUpperCase() + name.slice(1);
}

export async function exportChat(id, format) {
  const token = await call("data.export_pick", { format, id });
  if (token) toast(`Zapisano: ${await call("data.export", { token, format, id })}`);
}

export function chatMenu(anchor, c) {
  const update = (changes) => () => call("chat.update", { id: c.id, changes });
  const moveTo = (kind, list, current, create) => () => menu(anchor, [
    { label: "Brak", checked: !current, run: update({ [kind]: null }) },
    ...list.map((x) => ({ label: x.name, checked: x.id === current, run: update({ [kind]: x.id }) })), "-",
    { icon: "plus", label: "Nowy…", run: async () => { const id = await create(); if (id) await update({ [kind]: id })(); } }]);
  menu(anchor, [
    { icon: "edit", label: "Zmień nazwę", run: async () => { const title = await ask("Zmień nazwę", { value: c.title }); if (title?.trim()) await update({ title })(); } },
    { icon: "pin", label: c.pinned ? "Odepnij" : "Przypnij", run: update({ pinned: !c.pinned }) },
    { icon: "star", label: c.favorite ? "Usuń z ulubionych" : "Dodaj do ulubionych", run: update({ favorite: !c.favorite }) },
    { icon: "folder", label: "Przenieś do folderu…", run: moveTo("folder_id", state.lists.folders, c.folder_id, newFolder) },
    { icon: "project", label: "Przypisz do projektu…", run: moveTo("project_id", state.lists.projects, c.project_id, async () => (await editProject())?.id) }, "-",
    { icon: "copy", label: "Duplikuj rozmowę", run: async () => open((await call("chat.duplicate", { id: c.id })).id) },
    { icon: "download", label: "Eksportuj…", run: () => menu(anchor, [["md", "Markdown (.md)"], ["txt", "Tekst (.txt)"], ["json", "Pełna kopia z załącznikami (.json)"]].map(([f, label]) => ({ icon: "download", label, run: () => exportChat(c.id, f) }))) },
    { icon: "box", label: c.archived ? "Przywróć z archiwum" : "Archiwizuj", run: update({ archived: !c.archived }) },
    { icon: "trash", label: "Usuń", danger: true, run: async () => { if (await ask("Usunąć rozmowę?", { text: `„${c.title}” zostanie trwale usunięta.`, ok: "Usuń", danger: true })) await call("chat.delete", { id: c.id }); } },
  ]);
}

async function newFolder() {
  const name = await ask("Nowy folder", { value: "" });
  return name?.trim() ? (await call("folder.save", { name })).id : null;
}

export class Sidebar {
  constructor() {
    this.filter = "all";
    this.project = null;
    this.closed = new Set();
    this.archived = [];
    this.tabs = h("div.tabs", { role: "tablist" });
    this.list = h("nav.history", { "aria-label": "Historia rozmów" });
    this.el = h("aside.sidebar",
      h("div.sidebar-top", h("button.button.primary.grow", { type: "button", onclick: act(() => this.newChat()) }, icon("plus"), "Nowa rozmowa"),
        iconButton("search", "Szukaj w historii", () => emit("search", {}))),
      this.tabs, this.list,
      h("div.sidebar-bottom", h("button.ghost.grow", { type: "button", onclick: () => emit("open-settings") }, icon("settings"), "Ustawienia")));
    for (const e of ["lists-ready", "chat", "activity"]) on(e, () => this.draw());
  }

  async draw() {
    const names = { all: "Wszystkie", recent: "Ostatnie", favorite: "Ulubione", archived: "Archiwum" };
    this.tabs.replaceChildren(...Object.entries(names).map(([id, label]) => h("button.tab", {
      type: "button", role: "tab", "aria-selected": String(this.filter === id), onclick: act(() => { this.filter = id; return this.draw(); }),
    }, label)));
    if (this.filter === "archived") this.archived = await call("chat.archived");
    const focused = document.activeElement?.dataset?.chat;
    this.list.replaceChildren(...this.sections());
    if (focused) this.list.querySelector(`[data-chat="${focused}"]`)?.focus();
  }

  sections() {
    const { conversations, folders, projects } = state.lists, out = [];
    const project = projects.find((p) => p.id === this.project);
    if (this.project && !project) this.project = null;
    let items = this.filter === "archived" ? this.archived : conversations;
    if (project) items = items.filter((c) => c.project_id === project.id);
    if (this.filter === "favorite") items = items.filter((c) => c.favorite);
    if (this.filter === "recent") return [this.section("Ostatnio używane", [...items].sort((a, b) => b.opened_at - a.opened_at).slice(0, 30))];

    if (this.filter === "all") {
      if (project) out.push(h("div.scope", iconButton("left", "Wszystkie rozmowy", () => { this.project = null; this.draw(); }), h("span.grow", project.name), iconButton("settings", "Edytuj projekt", act(() => editProject(project.id)))));
      else out.push(h("section", h("h3", h("span.grow", "Projekty"), iconButton("plus", "Nowy projekt", act(() => editProject()))),
        projects.map((p) => h("button.row", { type: "button", onclick: () => { this.project = p.id; this.draw(); } }, icon("project"), h("span.grow", p.name), h("small", String(p.chats))))));
      if (project) out.push(this.projectActions(project, items));
      const pinned = items.filter((c) => c.pinned);
      if (pinned.length) out.push(this.section("Przypięte", pinned));
      items = items.filter((c) => !c.pinned);
      if (!project) {
        out.push(h("section", h("h3", h("span.grow", "Foldery"), iconButton("plus", "Nowy folder", act(newFolder))), folders.map((f) => this.folder(f, items.filter((c) => c.folder_id === f.id)))));
        items = items.filter((c) => !c.folder_id);
      }
    }
    const groups = new Map();
    for (const c of items) { const g = group(c.updated_at); groups.has(g) ? groups.get(g).push(c) : groups.set(g, [c]); }
    for (const [name, list] of groups) out.push(this.section(name, list));
    if (!items.length && this.filter !== "all") out.push(h("p.muted", "Nic tu jeszcze nie ma."));
    return out;
  }

  async newChat() {
    await fresh({ project_id: this.project });
    emit("picked");
    document.querySelector("main .composer textarea")?.focus();
  }

  /** Przyciski w widoku projektu i nowa rozmowa, której nie ma jeszcze w bazie. */
  projectActions(project, items) {
    const others = state.lists.conversations.filter((c) => c.project_id !== project.id);
    const pending = !state.id && state.pending.project_id === project.id;
    return h("section",
      h("button.row", { type: "button", onclick: act(() => this.newChat()) }, icon("plus"), h("span.grow", "Nowa rozmowa w projekcie")),
      others.length ? h("button.row", { type: "button", onclick: (e) => menu(e.currentTarget, others.slice(0, 20).map((c) => ({
        label: c.title || "Nowa rozmowa", run: () => call("chat.update", { id: c.id, changes: { project_id: project.id } }) }))) },
        icon("project"), h("span.grow", "Dodaj istniejącą rozmowę…")) : null,
      pending ? h("div.row-wrap.current", h("button.row", { type: "button", onclick: act(() => this.newChat()) }, h("span.grow", "Nowa rozmowa (napisz wiadomość)"))) : null,
      !items.length && !pending ? h("p.muted", "W tym projekcie nie ma jeszcze rozmów.") : null);
  }

  folder(f, items) {
    const closed = this.closed.has(f.id);
    const toggle = () => { closed ? this.closed.delete(f.id) : this.closed.add(f.id); this.draw(); };
    return h("div.folder", h("div.row-wrap", h("button.row", { type: "button", "aria-expanded": String(!closed), onclick: toggle }, icon(closed ? "right" : "down"), h("span.grow", f.name), h("small", String(items.length))),
      iconButton("more", "Opcje folderu", (e) => menu(e.currentTarget, [
        { icon: "edit", label: "Zmień nazwę", run: async () => { const name = await ask("Zmień nazwę folderu", { value: f.name }); if (name?.trim()) await call("folder.save", { id: f.id, name }); } },
        { icon: "trash", label: "Usuń folder", danger: true, run: async () => { if (await ask("Usunąć folder?", { text: "Rozmowy z folderu zostaną w historii.", ok: "Usuń", danger: true })) await call("folder.delete", { id: f.id }); } }]))),
    !closed && h("div.nested", items.map((c) => this.row(c))));
  }

  section(name, items) { return h("section", h("h3", name), items.map((c) => this.row(c))); }

  row(c) {
    return h("div.row-wrap", { class: c.id === state.id ? "current" : "" },
      h("button.row", { type: "button", "data-chat": c.id, title: c.title, onclick: act(async () => { await open(c.id); emit("picked"); }), oncontextmenu: (e) => { e.preventDefault(); chatMenu(e.currentTarget, c); } },
        state.active.has(c.id) ? h("span.pulse") : null, c.favorite ? icon("star") : null, h("span.grow", c.title || "Nowa rozmowa")),
      iconButton("more", "Opcje rozmowy", (e) => chatMenu(e.currentTarget, c)));
  }

  /** Poprzednia/następna rozmowa (kontroler: LB/RB). */
  step(by) {
    const ids = [...this.list.querySelectorAll("[data-chat]")].map((e) => e.dataset.chat);
    const list = ids.length ? ids : state.lists.conversations.map((c) => c.id);
    const next = list[Math.max(0, Math.min(list.length - 1, list.indexOf(state.id) + by))];
    if (next && next !== state.id) return open(next);
  }
}
