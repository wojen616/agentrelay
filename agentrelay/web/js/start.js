// Tryb mini, nowa rozmowa: pytanie, czy pracować w projekcie, czy zadać szybkie pytanie poza nim.
import { tr } from "./i18n.js";
import { act, h, icon } from "./dom.js";
import { on } from "./rpc.js";
import { setting, state } from "./state.js";

export class Start {
  /** @param done wywoływane po wyborze */
  constructor(composer, done) {
    this.composer = composer;
    this.done = done;
    this.answered = -1; // numer rozmowy (state.navigation), o którą już nie pytamy
    this.picking = false;
    this.signature = "";
    this.el = h("section.start", { hidden: true, "aria-label": tr("start.where"), onkeydown: (e) => this.onKey(e) });
    state.on("chat", () => this.draw());
    state.on("options", () => this.draw());
    on("lists-ready", () => this.draw());
  }

  get visible() { return !this.el.hidden; }

  wanted() {
    return state.view === "overlay" && setting("overlay.mode") === "mini" && state.id === null && state.target === null
      && !state.pending.project_id && this.answered !== state.navigation() && state.lists.projects.length > 0;
  }

  draw() {
    const show = this.wanted();
    if (!show) this.picking = false;
    this.el.hidden = !show;
    const signature = show ? JSON.stringify([state.navigation(), this.picking, state.lists.projects.map((p) => [p.id, p.name])]) : "";
    if (signature === this.signature) return; // przerysowanie zabrałoby fokus
    this.signature = signature;
    const button = (cls, run, ...children) => h("button", { type: "button", class: cls, onclick: act(run) }, ...children);
    this.el.replaceChildren(...!show ? [] : this.picking ? [
      button("button small start-back", () => { this.back(); }, icon("left"), tr("start.back")),
      h("div.start-list", state.lists.projects.map((p) => button("menu-item", () => this.choose(p.id), icon("project"), h("span.grow", p.name)))),
    ] : [
      h("p", tr("start.where")),
      h("div.start-choice", button("button start-project", () => this.step(true), icon("project"), tr("start.in_project")),
        button("button primary start-quick", () => this.choose(null), tr("start.quick"))),
    ]);
  }

  step(picking) {
    this.picking = picking;
    this.draw();
    this.focus();
  }

  /** Escape i „wstecz” na padzie: z listy projektów do pytania. */
  back() {
    if (!this.visible || !this.picking) return false;
    this.step(false);
    return true;
  }

  async choose(project) {
    this.answered = state.navigation();
    if (project) await state.change({ project_id: project });
    this.draw();
    this.done();
  }

  /** Wybór padł gdzie indziej (selektor projektu w belce). */
  skip() {
    this.answered = state.navigation();
    this.draw();
  }

  focus() { this.el.querySelector(this.picking ? ".start-list button" : ".start-quick")?.focus({ preventScroll: true }); }

  /** Kto po prostu zaczyna pisać albo wkleja, nie musi nic wybierać: znak trafia do pola. */
  onKey(e) {
    const typed = e.key === "Dead" || (e.key.length === 1 && e.key !== " " && !e.ctrlKey && !e.metaKey);
    if (typed || (e.ctrlKey && e.code === "KeyV" && !e.shiftKey)) this.composer.focus();
  }
}
