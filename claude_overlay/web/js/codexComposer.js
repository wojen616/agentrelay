// Edytor Codexa: ten sam co w Claude, plus tryby (Chat, Prompt Workshop, Worker), katalog roboczy i zlecenia.
import { tr } from "./i18n.js";
import { act, h, icon, iconButton, toast } from "./dom.js";
import { Composer } from "./composer.js";
import { toClaude } from "./codexLink.js";
import { KINDS, OPERATIONS, taskForm } from "./codexTasks.js";
import { call, emit, on } from "./rpc.js";
import { save, setting, state } from "./state.js";

export const MODES = [["chat", "Chat"], ["workshop", "Prompt Workshop"], ["worker", "Worker"]];

export class CodexComposer extends Composer {
  constructor(pane) {
    super(pane);
    on("codex-changed", () => this.drawButtons());
    if (!pane.main) return; // wątek to zwykła rozmowa, bez trybów
    this.worker = setting("codex.mode") === "worker"; // Worker nie jest rodzajem rozmowy, tylko trybem edytora
    this.modes = h("div.tabs.modes", { role: "tablist" });
    this.collapse = iconButton("down", tr("codex.collapse"), () => this.setCollapsed(!this.el.classList.contains("collapsed")), "collapse");
    this.operation = h("select", { "aria-label": tr("codex.operation") }, OPERATIONS.map((o) => h("option", { value: o }, tr(`operation.${o}`))));
    this.kind = h("select", { "aria-label": tr("codex.kind") }, KINDS.map((k) => h("option", { value: k }, tr(`kind.${k}`))));
    this.workerBar = h("div.worker-bar", this.kind, this.operation, h("button.button.small", { type: "button",
      onclick: () => taskForm({ goal: this.input.value, operation: this.operation.value, kind: this.kind.value, project_id: this.pane.projectId() }) }, tr("codex.details")));
    this.el.prepend(h("div.composer-head", this.modes, h("span.grow"), this.collapse));
    this.input.before(this.workerBar);
    this.el.classList.toggle("collapsed", !!setting("codex.history")?.collapsed);
  }

  get mode() { return this.worker ? "worker" : this.pane.mode(); }
  setCollapsed(collapsed) {
    this.el.classList.toggle("collapsed", collapsed);
    const value = { ...setting("codex.history"), collapsed };
    state.settings["codex.history"] = value;
    save({ "codex.history": value });
  }

  tools() {
    if (!this.pane.main) return [];
    this.folderButton = h("button.button.small.folder", { type: "button", title: tr("codex.folder_hint"), onclick: act(() => this.pickFolder()) });
    return [this.folderButton];
  }

  meter() { return null; } // limity Codexa pokazuje nagłówek

  actions() {
    if (!this.pane.main) return [];
    return [h("button.button.small.to-claude", { type: "button", title: tr("codex.send_to_claude"), "aria-label": tr("codex.send_to_claude"),
      onclick: act(() => toClaude(this.input.value, this.attachments.map((a) => a.id))) }, icon("handoff"), h("span", tr("codex.send_to_claude")))];
  }

  effort() {
    return this.pane.params().effort || setting("codex.effort") || this.pane.modelInfo().default_effort;
  }

  canInterject() { return true; } // App Server przyjmuje wtrącenia w każdym modelu (turn/steer)

  async setMode(mode) {
    this.worker = mode === "worker";
    if (!this.worker && this.pane.mode() !== mode) await this.pane.change({ mode });
    await save({ "codex.mode": mode });
    this.drawButtons();
    emit("codex-mode");
    this.focus();
  }

  /** Rozmowa powstaje w bazie dopiero, gdy potrzebuje jej katalog roboczy albo edytor promptu. */
  async ensure() {
    if (this.pane.id) return;
    const text = this.input.value, attachments = this.attachments.map((a) => a.id);
    this.saveDraft.flush();
    const conversation = await call("codex.chat.create", { options: this.pane.pending });
    await call("draft.save", { key: conversation.id, text, attachments });
    await call("draft.save", { key: "new", text: "", attachments: [] });
    await this.pane.open(conversation.id);
  }

  async pickFolder(reset = false) {
    await this.ensure();
    await call("codex.pick_folder", { id: this.pane.id, reset });
  }

  add(attachments) {
    if (attachments.some((a) => a.kind === "pdf")) toast(tr("codex.no_pdf"), "error");
    super.add(attachments.filter((a) => a.kind !== "pdf"));
  }

  async submit(now = false) {
    if (!this.worker) return super.submit(now);
    const goal = this.input.value;
    if (this.sending || !goal.trim()) return;
    if (this.attachments.length) return toast(tr("codex.no_task_files"), "error");
    this.sending = true;
    try {
      await call("codex.task_create", { spec: { goal, operation: this.operation.value, kind: this.kind.value }, project_id: this.pane.projectId() ?? null, folder: "" });
      this.fill("", []);
      this.saveDraft();
      toast(tr("codex.task_added"));
    } finally { this.sending = false; this.drawButtons(); }
  }

  drawButtons() {
    super.drawButtons();
    const usable = !!state.codex?.active;
    if (!usable && !this.pane.busy()) this.sendButton.disabled = true;
    if (!this.modes) return;
    const mode = this.mode;
    if (this.worker) { // zadanie biegnie obok rozmowy, więc jej odpowiedź w toku niczego nie blokuje
      this.sendButton.replaceChildren(icon("send"));
      this.sendButton.classList.remove("stop");
      this.sendButton.disabled = !usable || !!this.sending || !this.input.value.trim();
      this.queueButton.hidden = this.nowButton.hidden = true;
    }
    this.modes.replaceChildren(...MODES.map(([id, label]) => h("button.tab", { type: "button", role: "tab", "aria-selected": String(mode === id), onclick: act(() => this.setMode(id)) }, label)));
    this.workerBar.hidden = !this.worker;
    this.input.placeholder = tr(`codex.placeholder_${mode}`);
    const cwd = this.pane.conversation?.cwd;
    this.folderButton.replaceChildren(icon("folder"), h("span", cwd ? cwd.split("/").pop() : tr("codex.folder")));
    this.folderButton.title = cwd || tr("codex.folder_hint");
  }

}
