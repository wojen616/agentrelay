// Tryb mini: selektor projektu w górnej belce. Przełącza rozmowy tymi samymi operacjami co historia w pełnym oknie.
import { tr } from "./i18n.js";
import { act, h, icon, menu, topLayer } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { editProject } from "./projects.js";
import { fresh, open, state } from "./state.js";

export class ProjectPicker {
  /**
   * @param start pytanie „gdzie pracujemy?”: po wyborze z menu nie ma już o co pytać
   * @param dock panel „Ask Codex”, którego konsultacja nie może przejść do niezależnej rozmowy
   */
  constructor({ start, dock, done }) {
    Object.assign(this, { start, dock, done });
    this.glyph = h("span.glyph");
    this.name = h("span.name");
    this.el = h("button.picker", { type: "button", "aria-haspopup": "menu", onclick: act(() => this.open()) }, this.glyph, this.name, icon("down"));
    state.on("chat", () => this.draw());
    state.on("options", () => this.draw());
    on("lists-ready", () => this.draw());
    this.draw();
  }

  draw() {
    const project = state.lists.projects.find((p) => p.id === state.projectId());
    const name = project?.name ?? tr("ctx.no_project"), kind = project ? "folder" : "chat";
    this.name.textContent = name;
    this.el.title = `${tr("picker.label")}: ${name}`;
    this.el.setAttribute("aria-label", this.el.title);
    if (this.glyph.dataset.kind !== kind) { this.glyph.dataset.kind = kind; this.glyph.replaceChildren(icon(kind)); }
  }

  async open() {
    state.lists = await call("app.lists"); // kolejność według ostatniego użycia zmienia się bez zdarzenia o listach
    emit("lists-ready");
    if (topLayer()) return;
    const current = state.projectId();
    const projects = [...state.lists.projects].sort((a, b) => b.used_at - a.used_at);
    menu(this.el, [
      { icon: "plus", label: tr("common.new_project"), run: () => this.create() },
      { icon: "chat", label: tr("picker.new_chat"), checked: !current, run: () => this.independent() },
      "-",
      ...projects.map((p) => ({ icon: "folder", label: p.name, filter: p.name, checked: p.id === current, run: () => this.choose(p.id) })),
    ], { search: { placeholder: tr("picker.search"), empty: tr("picker.empty"), none: tr("picker.none") } });
  }

  /** Projekt: ostatnio używana w nim rozmowa, a gdy żadnej nie ma, nowa. Dotychczasowa zostaje bez zmian. */
  async choose(project) {
    if (project !== state.projectId()) {
      const last = state.lists.conversations.filter((c) => c.project_id === project).sort((a, b) => b.opened_at - a.opened_at)[0];
      await (last ? open(last.id) : fresh({ project_id: project }));
    }
    this.done();
  }

  async create() {
    const project = await editProject();
    if (project) await fresh({ project_id: project.id });
    this.done();
  }

  async independent() {
    const consults = state.codex?.enabled;
    if (consults) await call("handoff.bind", { chat: "new", conversation: null }); // zostaje w historii Codexa
    const opened = fresh();
    this.start.skip();
    await opened;
    if (consults) await this.dock.follow(true);
    this.done();
  }
}
