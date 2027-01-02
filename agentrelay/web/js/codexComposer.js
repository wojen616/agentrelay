// Edytor Codexa: ten sam co w Claude, plus tryby (Chat, Prompt Workshop, Worker), katalog roboczy i zlecenia.
import { tr } from "./i18n.js";
import { act, ask, h, icon, iconButton, toast } from "./dom.js";
import { Composer } from "./composer.js";
import { toClaude } from "./codexLink.js";
import { KINDS, OPERATIONS, taskForm } from "./codexTasks.js";
import { call, emit, on } from "./rpc.js";
import { save, setting, state } from "./state.js";
import { MODES, OPEN_STATUSES, modeOf } from "./modes.js";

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
    // Wszystko pod kluczem szkicu. Kontekstem zadania jest domyślnie cała rozmowa; można go dla jednego zlecenia odłączyć.
    this.carried = new Map(); // rozmowa sprzed wiadomości przeniesionej z Chat
    this.answers = new Map(); // ta wiadomość, żeby nie dopisać jej do rozmowy drugi raz
    this.dropped = new Set();
    this.tasks = []; // zadania Workera, dla paska stanu
    this.carriedChip = h("button.button.small.carried", { type: "button", title: tr("codex.drop_context"),
      onclick: () => { this.carried.delete(this.key); this.dropped.add(this.key); this.drawButtons(); } }, h("span", tr("codex.with_context")), icon("close"));
    this.workerBar = h("div.worker-bar", this.kind, this.operation, h("button.button.small", { type: "button",
      onclick: act(async () => {
        const key = this.key;
        // Zlecenie z edytora także z formularza: powstaje w rozmowie (w razie potrzeby nowej) i tam wraca wynik.
        taskForm({ goal: this.input.value, brief: await this.context(), operation: this.operation.value, kind: this.kind.value,
          project_id: this.pane.projectId(), source_chat: this.pane.id, folder: this.folder(), attachments: this.attachments.map((a) => a.id),
          from_chat: true, options: this.pane.id ? null : this.pane.pending, answer_to: this.answers.get(key) ?? null,
          done: async (task) => { this.forget(key); await this.delegated(task); emit("show-card", task.id); } });
      }) }, tr("codex.details")),
      this.carriedChip);
    // Stan zadania tej rozmowy widać w każdym trybie, także przy zwiniętym edytorze.
    this.runState = h("button.run-state", { type: "button", hidden: true, onclick: () => emit("show-card", this.running().id) });
    this.runStop = iconButton("stop", tr("codex.stop_task"), act(() => call("codex.task_cancel", { id: this.running().id })), "run-stop");
    this.el.prepend(h("div.composer-head", this.modes, h("span.grow"), this.runState, this.runStop, this.collapse));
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

  /** Niezakończone zadanie tej rozmowy: najpierw to, które działa lub czeka na zgodę. */
  running() {
    const open = this.tasks.filter((t) => this.pane.id && t.chat === this.pane.id && OPEN_STATUSES.includes(t.status));
    return open.find((t) => t.status === "running" || t.status === "approval") ?? open.at(-1);
  }

  setTasks(tasks) { this.tasks = tasks; this.drawButtons(); }

  async context() {
    // „Tylko treść zadania”: rozmowy nie dołączamy sami, także tej przeniesionej z Chat.
    if (setting("tasks.context") === "minimal") return "";
    if (this.carried.has(this.key)) return this.carried.get(this.key);
    if (this.dropped.has(this.key) || !this.pane.id) return "";
    return call("codex.handover_context", { id: this.pane.id });
  }

  forget(key) { this.carried.delete(key); this.answers.delete(key); this.dropped.delete(key); }

  async setMode(mode) {
    const target = modeOf(mode);
    this.worker = !!target.task;
    if (target.conversation && this.pane.mode() !== target.conversation) await this.pane.change({ mode: target.conversation });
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
    await call("draft.save", { key: this.key, text: "", attachments: [] });
    const from = this.key;
    await this.pane.open(conversation.id);
    for (const map of [this.carried, this.answers]) if (map.has(from)) { map.set(conversation.id, map.get(from)); map.delete(from); }
    if (this.dropped.delete(from)) this.dropped.add(conversation.id);
  }

  /** Katalog zadania, w tej samej kolejności, co w backendzie (codex.task_create): rozmowa, projekt, domyślny. */
  folder() {
    const project = state.lists.projects.find((p) => p.id === this.pane.projectId());
    return this.pane.conversation?.cwd || project?.folder || setting("codex.workdir") || "";
  }

  /** Przełączenie zaakceptowane w Chat: wiadomość wraca do edytora bez zmian i czeka na ręczne wysłanie. */
  async accept({ text, attachments, context, operation, source }) {
    if (this.editing) this.cancelEdit();
    const draft = this.input.value;
    const other = (draft.trim() && draft !== text) || this.attachments.some((a) => !attachments.some((b) => b.id === a.id));
    if (other && !await ask(tr("codex.replace_draft"), { text: tr("codex.replace_draft_text"), ok: tr("codex.replace") })) return;
    await this.setMode("worker");
    this.operation.value = operation;
    this.kind.value = operation === "write" ? "implement" : operation === "test" ? "test" : "analyze";
    this.forget(this.key);
    this.carried.set(this.key, context);
    this.answers.set(this.key, source);
    this.fill(text, attachments);
    this.saveDraft();
    this.focus();
  }

  async pickFolder(reset = false) {
    await this.ensure();
    return call("codex.pick_folder", { id: this.pane.id, reset });
  }

  add(attachments) {
    // Rozmowa z Codexem nie czyta PDF; zadanie może, bo wykonawcę (i to, co przyjmuje) sprawdza aplikacja.
    if (this.worker) return super.add(attachments);
    if (attachments.some((a) => a.kind === "pdf")) toast(tr("codex.no_pdf"), "error");
    super.add(attachments.filter((a) => a.kind !== "pdf"));
  }

  async submit(now = false) {
    if (!this.worker || this.editing) return super.submit(now); // edycja wysłanej wiadomości należy do rozmowy
    const goal = this.input.value;
    if (this.sending || this.loading || !goal.trim()) return;
    this.sending = true;
    try {
      // Zapis bez żadnego katalogu: od razu dialog wyboru, treść zostaje w polu.
      if (this.operation.value !== "read" && !this.folder() && !await this.pickFolder()) return toast(tr("codex.needs_folder"), "error");
      await this.ensure(); // zadanie zostaje w rozmowie jako karta, więc rozmowa musi istnieć
      const key = this.key;
      const spec = { goal, operation: this.operation.value, kind: this.kind.value, brief: await this.context(), attachments: this.attachments.map((a) => a.id) };
      const task = await call("codex.task_create", { spec, project_id: this.pane.projectId() ?? null, folder: "", source_chat: this.pane.id, answer_to: this.answers.get(key) ?? null });
      this.forget(key);
      if (this.key === key) { this.fill("", []); this.saveDraft(); }
      toast(tr("codex.task_added"));
      emit("show-card", task.id);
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
    const task = this.running();
    this.modes.replaceChildren(...MODES.map(({ id, label }) => h("button.tab", { type: "button", role: "tab", "aria-selected": String(mode === id), onclick: act(() => this.setMode(id)) }, label)));
    this.runState.hidden = this.runStop.hidden = !task;
    if (task) {
      this.runState.className = `run-state ${task.status}`;
      this.runState.replaceChildren(h("span.status-dot"), h("span", `Worker: ${tr(`status.${task.status}`)}`));
      this.runState.title = task.title;
    }
    this.workerBar.hidden = !this.worker;
    this.carriedChip.hidden = setting("tasks.context") === "minimal" || (this.carried.has(this.key) ? !this.carried.get(this.key) : this.dropped.has(this.key) || !this.pane.messages.length);
    this.input.placeholder = tr(`codex.placeholder_${this.worker && task ? "worker_next" : mode}`);
    const cwd = this.folder();
    this.folderButton.replaceChildren(icon("folder"), h("span", cwd ? cwd.split("/").pop() : tr("codex.folder")));
    this.folderButton.title = cwd || tr("codex.folder_hint");
  }

}
