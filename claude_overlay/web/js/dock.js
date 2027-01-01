// Panel „Ask Codex” nad edytorem Claude: konsultacja z Codexem przypisana do otwartego czatu, z tymi samymi
// komponentami co okno Codexa. Zwinięcie tylko chowa treść, więc odpowiedź, szkic i załączniki zostają.
import { tr } from "./i18n.js";
import { act, h, icon, iconButton, toast } from "./dom.js";
import { Chat } from "./chat.js";
import { Composer } from "./composer.js";
import { setClaudeEditor } from "./handoff.js";
import { openMemory } from "./memoryView.js";
import { call, emit, on } from "./rpc.js";
import { Pane, attach, save, setting, state } from "./state.js";

const view = new URLSearchParams(location.search).get("view");
const saved = () => setting("codex.claude_panel") ?? { open: false, mode: "chat" };

class Consultation extends Pane {
  constructor() {
    super("consult:", { panel: true });
    this.claude = "new"; // czat Claude, do którego należy ta konsultacja
    this.eye = false;
  }

  get draftKey() { return `panel:${this.claude}`; }
  looks() { return this.eye; }

  /** Rozmowa powstaje z pierwszą wiadomością i od razu należy do otwartego czatu. */
  async send(text, attachments) {
    const chat = this.claude, draft = this.draftKey, created = !this.id;
    const { conversation } = await this.call("chat.send", { id: this.id, text, attachments, options: { ...(created && this.pending), panel: true } });
    if (created) {
      await call("handoff.bind", { chat, conversation });
      await this.call("draft.save", { key: draft, text: "", attachments: [] });
    }
    if (this.claude === chat) await this.open(conversation);
  }
}

class PanelComposer extends Composer {
  constructor(pane) {
    super(pane);
    this.el.classList.replace("composer", "panel-composer"); // „.composer” zostaje nazwą głównego edytora
    on("codex-changed", () => this.drawButtons());
    this.drawButtons();
  }

  meter() { return null; }
  effort() { return this.pane.params().effort || setting("codex.effort") || this.pane.modelInfo().default_effort; }

  add(attachments) {
    if (attachments.some((a) => a.kind === "pdf")) toast(tr("codex.no_pdf"), "error");
    super.add(attachments.filter((a) => a.kind !== "pdf"));
  }

  shot(mode) { this.saveDraft.flush(); return call("handoff.shot", { mode, view }); }

  drawButtons() {
    super.drawButtons();
    this.input.placeholder = tr(`codex.placeholder_${this.pane.mode()}`);
    if (!state.codex?.active && !this.pane.busy()) this.sendButton.disabled = true;
  }
}

export class Dock {
  constructor(editor) {
    setClaudeEditor(editor);
    this.pane = new Consultation();
    attach(this.pane);
    this.chat = new Chat(this.pane);
    this.chat.onsent = () => this.setOpen(false);
    this.composer = new PanelComposer(this.pane);
    this.unread = new Set(); // konsultacje z odpowiedzią, której użytkownik jeszcze nie widział
    this.mine = new Set();
    this.ticket = 0;
    this.loaded = null;

    this.status = h("span.dock-status", { "aria-live": "polite" });
    this.chevron = icon("down");
    this.toggle = h("button.dock-toggle", { type: "button", "aria-expanded": "false", onclick: () => this.setOpen(!this.isOpen) },
      h("img", { src: "co://app/codex.svg", alt: "" }), h("b", "Ask Codex"), this.status, h("span.grow"), this.chevron);
    this.tabs = h("div.tabs", { role: "tablist" });
    this.tools = h("span.dock-tools", this.tabs,
      iconButton("plus", tr("dock.new_task"), act(() => this.newTask()), "dock-new"),
      iconButton("info", tr("memory.title"), act(() => openMemory(this.pane.id ?? (this.pane.claude === "new" ? null : this.pane.claude))), "dock-memory"),
      iconButton("expand", tr("dock.window"), act(() => call("handoff.open_window", { conversation: this.pane.id })), "dock-window"));
    this.inner = h("div.dock-inner"); // rozmowa i pole trafiają do środka dopiero przy włączonym module
    this.body = h("div.dock-body", this.inner);
    this.el = h("section.dock", { "aria-label": "Ask Codex", hidden: true }, h("div.dock-head", this.toggle, this.tools), this.body);

    state.on("chat", () => act(() => this.follow())());
    this.pane.on("chat", () => { if (this.pane.id) this.mine.add(this.pane.id); this.draw(); });
    this.pane.on("options", () => this.draw());
    on("activity", () => this.draw());
    on("codex-changed", () => { this.draw(); act(() => this.follow())(); });
    on("settings-ready", () => this.draw());
    on("codex:eye", ({ on: looking }) => { this.pane.eye = looking; this.composer.drawButtons(); });
    on("codex:generation", ({ conversation, state: phase }) => {
      if (phase === "finished" && this.mine.has(conversation) && !(this.isOpen && this.pane.id === conversation)) this.unread.add(conversation);
      this.draw();
    });
    on("codex:deleted", ({ id }) => { this.unread.delete(id); if (id === this.pane.id) { this.loaded = null; act(() => this.follow())(); } });
    this.draw();
  }

  get isOpen() { return !this.el.hidden && saved().open; }

  setOpen(open) {
    const value = { ...saved(), open };
    state.settings["codex.claude_panel"] = value;
    save({ "codex.claude_panel": value }).catch(() => {});
    if (!open && this.el.contains(document.activeElement)) document.activeElement.blur();
    this.draw();
    if (open) {
      this.composer.resize();
      this.chat.toBottom();
      this.composer.focus();
    }
    emit("resized");
  }

  /** Escape w panelu go zwija. */
  dismiss() {
    if (!this.isOpen || !this.el.contains(document.activeElement)) return false;
    this.setOpen(false);
    return true;
  }

  async setMode(mode) {
    const value = { ...saved(), mode };
    state.settings["codex.claude_panel"] = value;
    await save({ "codex.claude_panel": value });
    await this.pane.change({ mode });
    this.draw();
  }

  /** Po przejściu do innego czatu Claude panel pokazuje jego konsultację; poprzednia biegnie dalej w tle. */
  async follow(force = false) {
    if (!state.codex?.enabled) return;
    const chat = state.id ?? "new";
    if (!force && chat === this.loaded) return;
    this.loaded = chat;
    const mine = ++this.ticket;
    this.composer.saveDraft.flush();
    const { conversation, eye } = await call("handoff.panel", { chat });
    if (mine !== this.ticket) return;
    this.pane.claude = chat;
    this.pane.eye = eye;
    await (conversation ? this.pane.open(conversation) : this.pane.fresh());
  }

  /** Nowe zadanie: osobna rozmowa, więc zrzuty z poprzedniego nie pójdą z nowym promptem. */
  async newTask() {
    this.composer.saveDraft.flush();
    await call("handoff.bind", { chat: this.pane.claude, conversation: null });
    await this.pane.fresh();
    this.composer.focus();
  }

  draw() {
    const open = saved().open, busy = this.pane.busy();
    this.el.hidden = !(state.codex?.enabled && state.codex.info?.installed);
    if (!this.el.hidden && !this.inner.childElementCount) this.inner.append(this.chat.el, this.composer.el);
    this.el.classList.toggle("open", open);
    this.toggle.setAttribute("aria-expanded", String(open));
    this.toggle.title = tr(open ? "dock.collapse" : "dock.expand");
    this.body.inert = !open;
    this.tools.hidden = !open;
    if (open && !this.el.hidden && this.pane.id) this.unread.delete(this.pane.id);
    const fresh = !open && this.pane.id && this.unread.has(this.pane.id);
    this.status.replaceChildren(...(busy ? [h("span.pulse"), h("span", tr("dock.generating"))] : fresh ? [h("span.dock-dot"), h("span", tr("dock.ready"))] : []));
    this.status.dataset.state = busy ? "working" : fresh ? "unread" : "";
    this.tabs.replaceChildren(...[["chat", "Chat"], ["workshop", "Prompt Workshop"]].map(([id, label]) =>
      h("button.tab", { type: "button", role: "tab", "aria-selected": String(this.pane.mode() === id), onclick: act(() => this.setMode(id)) }, label)));
  }
}
