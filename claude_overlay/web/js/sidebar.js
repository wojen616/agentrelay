// Lewy panel: historia, foldery, projekty, filtry.
import { locale, tr } from "./i18n.js";
import { act, ask, h, icon, iconButton, menu, toast } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { fresh, open, save, setting, state } from "./state.js";
import { historyKey } from "./flavor.js";
import { editProject } from "./projects.js";
import { activity, chatSlot, liveFirst, slot, total } from "./activity.js";
import { FILTERS, badge, groupMark, hasReview } from "./reviewStatus.js";

const DAY = 86400;
function group(t) {
  const midnight = new Date().setHours(0, 0, 0, 0) / 1000;
  if (t >= midnight) return tr("date.today");
  if (t >= midnight - DAY) return tr("date.yesterday");
  if (t >= midnight - 7 * DAY) return tr("date.week");
  if (t >= midnight - 30 * DAY) return tr("date.month");
  const d = new Date(t * 1000), name = d.toLocaleString(locale, { month: "long", year: "numeric" });
  return name[0].toUpperCase() + name.slice(1);
}

/** Druga linia na liście: godzina dla świeżych rozmów, data dla starszych. */
function when(t, dayName) {
  const d = new Date(t * 1000), midnight = new Date().setHours(0, 0, 0, 0) / 1000;
  const time = d.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  if (t >= midnight) return time;
  if (t >= midnight - DAY) return dayName ? `${tr("date.yesterday")}, ${time}` : time;
  return d.toLocaleDateString(locale, { day: "numeric", month: "short", ...(d.getFullYear() !== new Date().getFullYear() && { year: "numeric" }) });
}

export async function exportChat(id, format) {
  const token = await call("data.export_pick", { format, id });
  if (token) toast(tr("side.saved", { path: await call("data.export", { token, format, id }) }));
}

export function chatMenu(anchor, c) {
  const update = (changes) => () => call("chat.update", { id: c.id, changes });
  const moveTo = (kind, list, current, create) => () => menu(anchor, [
    { label: tr("side.none"), checked: !current, run: update({ [kind]: null }) },
    ...list.map((x) => ({ label: x.name, checked: x.id === current, run: update({ [kind]: x.id }) })), "-",
    { icon: "plus", label: tr("side.new_item"), run: async () => { const id = await create(); if (id) await update({ [kind]: id })(); } }]);
  menu(anchor, [
    { icon: "edit", label: tr("common.rename"), run: async () => { const title = await ask(tr("common.rename"), { value: c.title }); if (title?.trim()) await update({ title })(); } },
    { icon: "pin", label: c.pinned ? tr("side.unpin") : tr("side.pin"), run: update({ pinned: !c.pinned }) },
    { icon: "star", label: c.favorite ? tr("side.unfavorite") : tr("side.favorite"), run: update({ favorite: !c.favorite }) },
    { icon: "folder", label: tr("side.to_folder"), run: moveTo("folder_id", state.lists.folders, c.folder_id, newFolder) },
    { icon: "project", label: tr("side.to_project"), run: moveTo("project_id", state.lists.projects, c.project_id, async () => (await editProject())?.id) }, "-",
    { icon: "copy", label: tr("side.duplicate"), run: async () => open((await call("chat.duplicate", { id: c.id })).id) },
    { icon: "download", label: tr("side.export"), run: () => menu(anchor, [["md", "Markdown (.md)"], ["txt", tr("side.text_format")], ["json", tr("side.json_format")]].map(([f, label]) => ({ icon: "download", label, run: () => exportChat(c.id, f) }))) },
    { icon: "box", label: c.archived ? tr("side.unarchive") : tr("side.archive_action"), run: update({ archived: !c.archived }) },
    { icon: "trash", label: tr("common.delete"), danger: true, run: async () => { if (await ask(tr("side.delete_title"), { text: tr("side.delete_text", { title: c.title }), ok: tr("common.delete"), danger: true })) await call("chat.delete", { id: c.id }); } },
  ]);
}

async function newFolder() {
  const name = await ask(tr("common.new_folder"), { value: "" });
  return name?.trim() ? (await call("folder.save", { name })).id : null;
}

export class Sidebar {
  constructor() {
    const saved = setting(historyKey) ?? {}; // zakładka, otwarty projekt i zwinięte foldery przeżywają zamknięcie
    this.filter = saved.filter ?? "all";
    this.project = saved.project ?? null;
    this.closed = new Set(saved.closed);
    this.liveClosed = !!saved.liveClosed;
    this.archived = [];
    this.reviewFilter = ""; // „live”, „unread”, „attention”; celowo nie przeżywa zamknięcia aplikacji
    this.filters = h("div.review-filters", { role: "group", "aria-label": tr("review.filter_label"), hidden: true });
    this.tabs = h("div.tabs", { role: "tablist" });
    this.list = h("nav.history", { "aria-label": tr("side.history_label") });
    this.el = h("aside.sidebar",
      h("div.sidebar-top", h("button.button.primary.grow", { type: "button", onclick: act(() => this.newChat()) }, icon("plus"), tr("common.new_chat")),
        iconButton("search", tr("common.search_history"), () => emit("search", {}))),
      this.tabs, this.filters, this.list,
      h("div.sidebar-bottom", this.bottom(), h("button.ghost.grow", { type: "button", onclick: () => emit("open-settings") }, icon("settings"), tr("common.settings"))));
    for (const e of ["lists-ready", "chat", "activity", "activity-order", "reviews"]) on(e, () => this.draw());
    // Wątek z innego projektu, wybrany ze zbiorczej listy: widok projektu przechodzi razem z nim.
    on("thread-project", (id) => { if (this.project && this.project !== id) this.show(id); });
  }

  async draw() {
    const names = { all: tr("side.all"), recent: tr("side.recent"), favorite: tr("side.favorites"), archived: tr("side.archive") };
    this.tabs.replaceChildren(...Object.entries(names).map(([id, label]) => h("button.tab", {
      type: "button", role: "tab", "aria-selected": String(this.filter === id), onclick: act(() => { this.filter = id; this.remember(); return this.draw(); }),
    }, label)));
    if (this.filter === "archived") this.archived = await call("chat.archived");
    const focused = document.activeElement?.dataset?.chat;
    this.drawFilters();
    this.list.replaceChildren(...this.sections());
    if (focused) this.list.querySelector(`[data-chat="${focused}"]`)?.focus();
  }

  /** Filtr według statusów review; widać go dopiero, gdy któryś czat je ma. */
  drawFilters() {
    const chats = this.filter === "archived" ? this.archived : state.lists.conversations;
    const count = (filter) => chats.filter((c) => hasReview(c.id, filter)).length;
    const any = chats.some((c) => hasReview(c.id));
    if (!any) this.reviewFilter = "";
    this.filters.hidden = !any;
    this.filters.replaceChildren(...(any ? ["", ...FILTERS].map((id) => h("button.review-filter", { type: "button", "data-filter": id || "all",
      "aria-pressed": String(this.reviewFilter === id), onclick: () => { this.reviewFilter = id; this.draw(); } },
    tr(`review.filter_${id || "all"}`), id && h("small", String(count(id))))) : []));
  }

  remember() {
    const value = { ...setting(historyKey), filter: this.filter, project: this.project, liveClosed: this.liveClosed, closed: [...this.closed].filter((id) => state.lists.folders.some((f) => f.id === id)) };
    state.settings[historyKey] = value;
    save({ [historyKey]: value });
  }

  show(project) {
    this.project = project;
    this.remember();
    this.draw();
  }

  // ---- miejsca na dodatki (okno Codexa) -----------------------------------------
  bottom() { return []; }
  extra() { return []; }
  meta() { return []; }

  sections() {
    const { conversations, folders, projects } = state.lists, out = [];
    const project = projects.find((p) => p.id === this.project);
    if (this.project && !project) this.project = null;
    let items = this.filter === "archived" ? this.archived : conversations;
    if (project) items = items.filter((c) => c.project_id === project.id);
    if (this.filter === "favorite") items = items.filter((c) => c.favorite);
    // Filtr review to jedna płaska lista po datach, bez projektów, folderów i grupy aktywnych.
    if (this.reviewFilter) {
      items = items.filter((c) => hasReview(c.id, this.reviewFilter));
      const dated = new Map();
      for (const c of items) { const g = group(c.updated_at); dated.has(g) ? dated.get(g).push(c) : dated.set(g, [c]); }
      return items.length ? [...dated].map(([name, list]) => this.section(name, list)) : [h("p.muted", tr("review.filter_empty"))];
    }
    // Pracujące i czekające czaty są tylko w „Aktywnych”; reszta listy ich nie powtarza.
    const live = this.filter === "archived" ? [] : liveFirst(items), shown = items.length;
    items = items.filter((c) => !live.includes(c));
    const active = live.length ? [this.liveSection(live)] : [];
    if (this.filter === "recent") return [...active, this.section(tr("side.recently_used"), [...items].sort((a, b) => b.opened_at - a.opened_at).slice(0, 30), true)];

    if (this.filter === "all") {
      if (project) out.push(h("div.scope", iconButton("left", tr("side.all_chats"), () => this.show(null)), h("span.grow", project.name), iconButton("settings", tr("common.edit_project"), act(() => editProject(project.id)))));
      out.push(...active);
      if (!project) out.push(h("section", h("h3", h("span.grow", tr("side.projects")), iconButton("plus", tr("common.new_project"), act(() => editProject()))),
        projects.map((p) => h("button.row", { type: "button", onclick: () => this.show(p.id) }, icon("project"), h("span.grow", p.name),
        slot(() => total(state.lists.conversations.filter((c) => c.project_id === p.id).map((c) => c.id))),
        groupMark(state.lists.conversations.filter((c) => c.project_id === p.id).map((c) => c.id)), h("small", String(p.chats))))));
      if (project) out.push(this.projectActions(project, items, !shown));
      out.push(...this.extra(project));
      const pinned = items.filter((c) => c.pinned);
      if (pinned.length) out.push(this.section(tr("side.pinned"), pinned, true));
      items = items.filter((c) => !c.pinned);
      if (!project) {
        out.push(h("section", h("h3", h("span.grow", tr("side.folders")), iconButton("plus", tr("common.new_folder"), act(newFolder))), folders.map((f) => this.folder(f, items.filter((c) => c.folder_id === f.id)))));
        items = items.filter((c) => !c.folder_id);
      }
    }
    if (this.filter !== "all") out.push(...active);
    const groups = new Map();
    for (const c of items) { const g = group(c.updated_at); groups.has(g) ? groups.get(g).push(c) : groups.set(g, [c]); }
    for (const [name, list] of groups) out.push(this.section(name, list));
    if (!shown && this.filter !== "all") out.push(h("p.muted", tr("side.empty")));
    return out;
  }

  async newChat() {
    await fresh({ project_id: this.project });
    emit("picked");
    document.querySelector("main .composer textarea")?.focus();
  }

  /** Przyciski w widoku projektu i nowa rozmowa, której nie ma jeszcze w bazie. */
  projectActions(project, items, empty) {
    const others = state.lists.conversations.filter((c) => c.project_id !== project.id);
    const pending = !state.id && state.pending.project_id === project.id;
    return h("section",
      h("div.actions-block",
      h("button.button", { type: "button", onclick: act(() => this.newChat()) }, icon("plus"), tr("side.new_in_project")),
      others.length ? h("button.ghost", { type: "button", onclick: (e) => menu(e.currentTarget, others.slice(0, 20).map((c) => ({
        label: c.title || tr("common.new_chat"), run: () => call("chat.update", { id: c.id, changes: { project_id: project.id } }) }))) },
        icon("project"), h("span.grow", tr("side.add_existing"))) : null),
      pending ? h("div.row-wrap.current.pending", h("button.row.chat", { type: "button", onclick: act(() => this.newChat()) }, h("span.name", tr("side.pending_chat")))) : null,
      empty && !pending ? h("p.muted", tr("side.project_empty")) : null);
  }

  folder(f, items) {
    const closed = this.closed.has(f.id);
    const toggle = () => { closed ? this.closed.delete(f.id) : this.closed.add(f.id); this.remember(); this.draw(); };
    return h("div.folder", h("div.row-wrap", h("button.row", { type: "button", "aria-expanded": String(!closed), onclick: toggle }, icon(closed ? "right" : "down"), h("span.grow", f.name), closed ? slot(() => total(items.map((c) => c.id))) : null, closed ? groupMark(items.map((c) => c.id)) : null, h("small", String(items.length))),
      iconButton("more", tr("side.folder_options"), (e) => menu(e.currentTarget, [
        { icon: "edit", label: tr("common.rename"), run: async () => { const name = await ask(tr("side.rename_folder"), { value: f.name }); if (name?.trim()) await call("folder.save", { id: f.id, name }); } },
        { icon: "trash", label: tr("side.delete_folder"), danger: true, run: async () => { if (await ask(tr("side.delete_folder_title"), { text: tr("side.delete_folder_text"), ok: tr("common.delete"), danger: true })) await call("folder.delete", { id: f.id }); } }]))),
    !closed && h("div.nested", items.map((c) => this.row(c))));
  }

  liveSection(items) {
    const closed = this.liveClosed;
    const toggle = () => { this.liveClosed = !closed; this.remember(); this.draw(); };
    return h("section.live", h("h3", h("button.live-toggle", { type: "button", "aria-expanded": String(!closed), onclick: toggle },
      icon(closed ? "right" : "down"), h("span.grow", tr("side.active")), closed ? slot(() => total(items.map((c) => c.id))) : null,
      closed ? groupMark(items.map((c) => c.id)) : null, h("small", String(items.length)))),
    closed ? null : items.map((c) => this.row(c)));
  }

  section(name, items, dayName) {
    return h("section", h("h3", name), items.map((c) => this.row(c, dayName)));
  }

  row(c, dayName) {
    const asking = !!activity.chats[c.id]?.asking, busy = asking || state.active.has(c.id);
    const project = !this.project && state.lists.projects.find((p) => p.id === c.project_id);
    const review = badge(c.id, this.reviewFilter);
    return h("div.row-wrap", { class: [c.id === state.id && "current", review && "reviewed"].filter(Boolean).join(" ") },
      h("button.row.chat", { type: "button", "data-chat": c.id, title: c.title, onclick: act(async () => { await open(c.id); emit("picked"); }), oncontextmenu: (e) => { e.preventDefault(); chatMenu(e.currentTarget, c); } },
        h("span.head", h("span.name", c.title || tr("common.new_chat")), chatSlot(c.id)),
        h("span.meta", c.favorite ? icon("star") : null, this.meta(c),
          h("span.when", { class: asking ? "waiting" : busy ? "busy" : "" }, asking ? tr("side.waiting_for_you") : busy ? tr("thread.writing") : when(c.updated_at, dayName)),
          project ? h("span.project", project.name) : null)),
      iconButton("more", tr("header.chat_options"), (e) => chatMenu(e.currentTarget, c)), review);
  }

  /** Poprzednia/następna rozmowa (kontroler: LB/RB). */
  step(by) {
    const ids = [...this.list.querySelectorAll("[data-chat]")].map((e) => e.dataset.chat);
    const list = ids.length ? ids : state.lists.conversations.map((c) => c.id);
    const next = list[Math.max(0, Math.min(list.length - 1, list.indexOf(state.id) + by))];
    if (next && next !== state.id) return open(next);
  }
}
