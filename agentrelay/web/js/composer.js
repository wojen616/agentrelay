// Edytor wiadomości: tekst, wiele załączników, schowek, przeciąganie, szkice, edycja.
import { has, tr } from "./i18n.js";
import { act, debounce, h, icon, iconButton, menu, toast } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { call, emit, on } from "./rpc.js";
import { matches } from "./keys.js";
import { usageRing } from "./usage.js";
import { taskForm } from "./codexTasks.js";
import { defaultEffort, setting, state } from "./state.js";

export class Composer {
  constructor(pane) {
    this.pane = pane;
    this.attachments = [];
    this.loading = 0;
    this.editing = null;
    this.key = "new";
    this.input = h("textarea", { rows: 1, placeholder: pane.main ? tr("composer.placeholder") : tr("composer.thread_placeholder"), "aria-label": tr("composer.message"), spellcheck: "false" });
    this.tray = h("div.attachments");
    this.banner = h("div.banner", { hidden: true }, icon("edit"), h("span.grow", tr("composer.editing")), h("button.button.small", { type: "button", onclick: () => this.cancelEdit() }, tr("common.cancel")));
    this.sendButton = h("button.send", { type: "button", onclick: act(() => this.pane.busy() ? this.stop() : this.submit()) });
    this.modelButton = h("button.model", { type: "button", title: tr("composer.model_effort"), onclick: (e) => this.modelMenu(e.currentTarget) });
    this.eye = iconButton("eye", "", act(async () => { await this.pane.call("screen.eye", { on: !this.pane.looks() }); this.focus(); }), "eye");
    this.queueButton = h("button.button.small", { type: "button", title: tr("composer.queue_hint"), onclick: act(() => this.submit()) }, tr("composer.queue"));
    this.nowButton = h("button.button.small", { type: "button", title: tr("composer.now_hint"), onclick: act(() => this.now()) }, tr("composer.now"));
    this.waiting = h("div.queue", { hidden: true, "aria-label": tr("composer.queue_label") });
    this.el = h("form.composer", { onsubmit: (e) => e.preventDefault() }, this.waiting, this.banner, this.tray, this.input,
      h("div.composer-bar",
        iconButton("clip", tr("common.add_files"), act(() => this.pick())),
        iconButton("camera", tr("composer.screenshot_title"), (e) => menu(e.currentTarget, [
          { icon: "camera", label: tr("composer.region"), note: setting("shortcuts.keys").screenshot, run: () => this.shot("region") },
          { icon: "expand", label: tr("composer.screen"), run: () => this.shot("screen") },
          { icon: "panel", label: tr("composer.all_screens"), run: () => this.shot("all") }])),
        this.eye,
        iconButton("paste", tr("composer.paste"), act(async () => this.harvest(await call("clipboard.read")))),
        this.tools(), pane.main && !pane.isCodex ? this.taskTools() : [], h("span.grow"), this.meter(), this.actions(), this.modelButton, this.queueButton, this.nowButton, this.sendButton));
    this.saveDraft = debounce(() => {
      if (!this.editing) this.pane.call("draft.save", { key: this.key, text: this.input.value, attachments: this.attachments.map((a) => a.id) }).catch(() => {});
    }, 350);

    this.input.addEventListener("input", () => { this.resize(); this.drawButtons(); this.saveDraft(); });
    this.input.addEventListener("keydown", (e) => this.onKey(e));
    this.input.addEventListener("paste", (e) => { e.preventDefault(); act(async () => this.harvest(await call("clipboard.read")))(); });
    pane.on("edit", (m) => this.startEdit(m));
    pane.on("chat", ({ changed }) => { if (changed) this.restore(); this.drawButtons(); });
    pane.on("chat", () => this.drawQueue());
    pane.on("moved", () => act(() => this.move())());
    pane.on("queue-ready", () => this.drawQueue());
    pane.on("interject-ready", () => { this.drawQueue(); this.drawButtons(); });
    on("activity", () => { this.drawButtons(); this.drawQueue(); });
    pane.on("options", () => this.drawButtons());
    on("settings-ready", () => this.drawButtons());
    on("lists-ready", () => this.drawButtons());
  }

  // ---- miejsca na dodatki (okno Codexa) -----------------------------------------
  tools() { return []; }
  meter() { return usageRing(); }
  /** Główny czat: tryb (czyli uprawnienia tej rozmowy, niezależne od modelu) i zlecenie zadania w tle. */
  taskTools() {
    this.access = h("select.access", { title: tr("composer.mode"), "aria-label": tr("composer.mode"), onchange: act(() => this.pane.change({ params: { ...this.pane.params(), access: this.access.value } })) },
      [["", "composer.mode_auto"], ["chat", "composer.mode_chat"], ["read", "operation.read"], ["test", "operation.test"], ["write", "operation.write"]].map(([value, key]) => h("option", { value }, tr(key))));
    return [this.access, h("button.button.small.new-task", { type: "button", title: tr("composer.new_task_hint"), onclick: () => taskForm({ goal: this.input.value,
      attachments: this.attachments.map((a) => a.id), project_id: this.pane.conversation?.project_id ?? this.pane.pending?.project_id ?? null,
      conversation_id: this.pane.id, options: this.pane.id ? null : this.pane.pending, done: (task) => this.delegated(task) }) }, icon("plus"), h("span", tr("composer.new_task")))];
  }
  actions() { return []; }
  /** Treść i załączniki poszły do zadania: edytor i szkic są puste, a widać rozmowę, do której wróci wynik. */
  async delegated(task) {
    this.saveDraft.flush();
    this.fill("", []);
    await this.pane.call("draft.save", { key: this.key, text: "", attachments: [] });
    if (task.conversation_id) await this.pane.open(task.conversation_id);
  }
  effort() { return this.pane.params().effort ?? defaultEffort(this.pane); }

  // ---- szkic ---------------------------------------------------------------
  restore() {
    this.saveDraft.flush();
    this.key = this.pane.id ?? this.pane.draftKey;
    this.setEditing(null);
    this.fill(this.pane.draft?.text ?? "", this.pane.draft?.attachments ?? []);
  }

  fill(text, attachments) {
    this.input.value = text;
    this.attachments = [...attachments];
    this.drawTray();
    this.resize();
    this.drawButtons();
  }

  /** Niezapisana rozmowa trafiła do innego projektu: wpisana treść idzie z nią, puste pole pokazuje tamtejszy szkic. */
  async move() {
    const from = this.key, to = this.pane.draftKey;
    if (this.pane.id || from === to) return;
    this.key = to;
    if (this.input.value || this.attachments.length) {
      this.saveDraft();
      await this.pane.call("draft.save", { key: from, text: "", attachments: [] });
      return;
    }
    const draft = await this.pane.call("draft.get", { key: to });
    if (this.key === to && !this.pane.id && !this.input.value && !this.attachments.length) this.fill(draft.text, draft.attachments);
  }

  // ---- edycja wysłanej wiadomości --------------------------------------------
  startEdit(m) {
    if (!this.editing) this.stash = { text: this.input.value, attachments: this.attachments };
    this.setEditing(m);
    this.fill(m.text, m.attachments);
    this.focus();
  }

  cancelEdit() {
    this.setEditing(null);
    this.fill(this.stash?.text ?? "", this.stash?.attachments ?? []);
    this.focus();
  }

  setEditing(m) { this.editing = m; this.banner.hidden = !m; }

  // ---- załączniki ------------------------------------------------------------
  async pick() {
    const { token, count } = await call("files.pick");
    if (count) await this.receive(count, call("files.add", { token }));
    this.focus();
  }

  /** Dane ze schowka lub upuszczone na okno: tekst w miejsce kursora, reszta jako załączniki. */
  async harvest({ text, token, count }) {
    if (text) this.insert(text);
    if (token) await this.receive(count, call("clipboard.add", { token }));
    if (!text && !token) toast(tr("composer.clipboard_empty"));
    this.focus();
  }

  async receive(count, promise) {
    this.loading += count;
    this.drawTray();
    try {
      const { attachments, errors } = await promise;
      this.add(attachments);
      errors.forEach((e) => toast(e, "error"));
    } finally {
      this.loading -= count;
      this.drawTray();
      this.drawButtons();
    }
  }

  add(attachments) {
    this.attachments.push(...attachments);
    if (attachments.some((a) => a.kind === "image") && !this.pane.modelInfo().images) toast(tr("composer.no_images"), "error");
    this.drawTray();
    this.drawButtons();
    this.saveDraft();
  }

  insert(text) {
    this.input.focus();
    // execCommand zachowuje historię cofania (Ctrl+Z).
    if (!document.execCommand("insertText", false, text)) this.input.setRangeText(text, this.input.selectionStart, this.input.selectionEnd, "end");
    this.input.dispatchEvent(new Event("input"));
  }

  drawTray() {
    this.tray.replaceChildren(...this.attachments.map((a, i) => attachmentCard(a, () => { this.attachments.splice(i, 1); this.drawTray(); this.drawButtons(); this.saveDraft(); })),
      ...Array.from({ length: this.loading }, () => h("div.attachment.loading", h("span.pulse"))));
    this.tray.hidden = !this.tray.childElementCount;
  }

  shot(mode) { this.saveDraft.flush(); return this.pane.call("shot.take", { mode }); }

  // ---- kolejka ----------------------------------------------------------------
  drawQueue() {
    const id = this.pane.id, running = this.pane.busy();
    const button = (label, run) => h("button.button.small", { type: "button", onclick: act(run) }, label);
    // Wtrącenia, które agent już dostał, ale jeszcze ich nie uwzględnił; czekające w kolejce widać niżej jako kolejkę.
    const open = running ? this.pane.interjections : [];
    const said = open.filter((item) => item.stage !== "queued" || item.forced).map((item) => h("div.queued.interjection",
      h("span.grow", { title: item.text }, `✎ ${item.text}`),
      h("small", { role: "status" }, tr(item.forced ? "composer.stage_forced" : `composer.stage_${item.stage}`))));
    const marked = new Set(open.map((item) => item.id));
    this.waiting.replaceChildren(...said, ...this.pane.queue.map((item, i) => h("div.queued",
      h("span.grow", { title: item.text }, `${item.attachments.length ? `📎${item.attachments.length} ` : ""}${item.text}`),
      running && !marked.has(item.id) && !item.attachments.length && button(tr("composer.now"), () => this.pane.call("chat.interject_queued", { id, item: item.id })),
      !running && !i && button(tr("composer.send"), () => this.pane.call("chat.resume_queue", { id })),
      button(tr("common.edit"), () => this.takeBack(id, item.id)),
      iconButton("close", tr("composer.unqueue"), act(() => this.pane.call("chat.unqueue", { id, item: item.id }))))));
    this.waiting.hidden = !this.waiting.childElementCount;
    emit("resized");
  }

  async takeBack(id, item) {
    if (this.editing) this.cancelEdit();
    const found = await this.pane.call("chat.unqueue", { id, item });
    if (!found || this.pane.id !== id) return;
    this.fill([found.text, this.input.value].filter(Boolean).join("\n"), [...found.attachments, ...this.attachments]);
    this.saveDraft();
    this.focus();
  }

  // ---- wtrącenie i FORCE ------------------------------------------------------
  /** Co robi przycisk wtrącenia: "force" (czeka wtrącenie), "forcing" (przerwanie w toku) albo "" (zwykły). */
  forceState() {
    if (!this.pane.busy()) return "";
    if (this.inflight?.id === this.pane.id) return "force"; // od pierwszego kliknięcia, bez czekania na odpowiedź
    const open = this.pane.interjections;
    return open.some((item) => !item.forced) ? "force" : open.length ? "forcing" : "";
  }

  async now() {
    if (this.forceState() !== "force") return this.submit(true);
    const id = this.pane.id;
    await this.inflight?.sent; // FORCE nie może wyprzedzić wiadomości, której dotyczy
    await this.pane.call("chat.force", { id });
    this.focus();
  }

  // ---- wysyłanie -------------------------------------------------------------
  async submit(now = false) {
    if (this.loading || this.sending) return;
    if (this.pane.busy()) return this.whileBusy(now);
    const text = this.input.value, attachments = this.attachments;
    if (!text.trim() && !attachments.length) return;
    const ids = attachments.map((a) => a.id), editing = this.editing;
    this.sending = true;
    this.drawButtons();
    try {
      if (editing) { await this.pane.call("chat.edit", { id: this.pane.id, message: editing.id, text, attachments: ids }); this.cancelEdit(); }
      else {
        this.saveDraft.flush();
        const place = this.pane.id;
        if (this.pane.looks()) ids.push((await call("screen.grab")).id);
        if (this.pane.id !== place) throw new Error(tr("composer.moved")); // szkic czeka w poprzedniej
        this.fill("", []);
        try { this.pane.draft = null; await this.pane.send(text, ids); } catch (error) { this.fill(text, attachments); throw error; } // nic nie może przepaść
      }
    } finally { this.sending = false; this.drawButtons(); }
    this.focus();
  }

  async whileBusy(now) {
    const id = this.pane.id, text = this.input.value, attachments = this.attachments;
    if (!text.trim() && !attachments.length) return;
    if (this.editing) return toast(tr("composer.edit_waits"));
    const direct = now && !attachments.length;
    this.sending = true;
    this.saveDraft.flush();
    const ids = attachments.map((a) => a.id);
    try {
      if (!direct && this.pane.looks()) ids.push((await call("screen.grab")).id);
      if (this.pane.id !== id) throw new Error(tr("composer.moved"));
      this.fill("", []);
      try {
        const sent = direct ? this.pane.call("chat.interject", { id, text }) : this.pane.call("chat.queue", { id, text, attachments: ids });
        if (direct) {
          this.inflight = { id, sent: sent.catch(() => {}) };
          this.drawButtons();
        }
        const restarted = await sent;
        // Przy generowaniu promptu wiadomość z załącznikami nie czeka w kolejce, więc o kolejce mówimy dopiero teraz.
        if (now && !direct && !restarted) toast(tr("composer.attachments_queued"));
      }
      catch (error) { this.fill(text, attachments); throw error; }
    } finally { this.sending = false; this.inflight = null; this.drawButtons(); }
    this.focus();
  }

  stop() { return this.pane.call("chat.stop", { id: this.pane.id }); }

  onKey(e) {
    if (e.isComposing) return;
    if (this.pane.busy() && matches(e, "send")) { e.preventDefault(); act(() => this.submit(true))(); }
    else if (matches(e, "send") || (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.altKey && setting("composer.enter_sends"))) { e.preventDefault(); act(() => this.submit())(); }
    else if (e.key === "ArrowUp" && !this.input.value && !this.editing && !this.pane.busy()) {
      const mine = this.pane.messages.findLast((m) => m.role === "user" && m.kind === "normal");
      if (mine) { e.preventDefault(); this.startEdit(mine); }
    } else if (e.key === "Escape" && this.editing) { e.preventDefault(); e.stopPropagation(); this.cancelEdit(); }
  }

  // ---- wygląd ----------------------------------------------------------------
  resize() {
    this.input.style.height = "auto";
    this.input.style.height = `${Math.min(this.input.scrollHeight, Math.max(120, innerHeight * 0.4))}px`;
    emit("resized");
  }

  drawButtons() {
    if (this.access) this.access.value = this.pane.params().access ?? "";
    const running = this.pane.busy();
    this.sendButton.replaceChildren(icon(running ? "stop" : "send"));
    this.sendButton.title = running ? tr("composer.stop_title") : tr("composer.send_title", { keys: setting("shortcuts.keys")?.send.replace("Return", "Enter") });
    this.sendButton.setAttribute("aria-label", running ? tr("composer.stop") : tr("composer.send"));
    const looks = this.pane.looks();
    this.eye.title = looks ? tr("composer.eye_on") : tr("composer.eye_off");
    this.eye.setAttribute("aria-label", tr("composer.eye_label"));
    this.eye.setAttribute("aria-pressed", String(looks));
    this.eye.classList.toggle("on", looks);
    const written = !!(this.input.value.trim() || this.attachments.length);
    this.queueButton.hidden = !(running && written);
    const force = this.forceState();
    this.nowButton.hidden = !(force || running && written && !this.attachments.length);
    this.nowButton.textContent = tr(force ? "composer.force" : "composer.now");
    this.nowButton.title = tr(force ? "composer.force_hint" : "composer.now_hint");
    this.nowButton.classList.toggle("force", !!force);
    this.nowButton.disabled = force === "forcing";
    this.sendButton.classList.toggle("stop", running);
    this.sendButton.disabled = !running && (this.sending || this.loading > 0 || (!this.input.value.trim() && !this.attachments.length));
    const project = state.lists.projects.find((p) => p.id === this.pane.projectId());
    const last = this.pane.messages.findLast((m) => m.role === "assistant" && m.kind === "normal" && m.model);
    this.modelButton.title = [tr("composer.model_effort"), this.pane.model(), this.effort(),
      last && last.model !== this.pane.model() && tr("roles.last_answer", { name: last.model })].filter(Boolean).join(" · ");
    this.modelButton.textContent = `${this.pane.modelInfo().name.replace(/^Claude /, "")}${project ? ` · ${project.name}` : ""}`;
  }

  modelMenu(anchor) {
    const effort = this.effort(), name = (e) => has(`effort.${e}`) ? tr(`effort.${e}`) : e;
    menu(anchor, [
      ...this.pane.modelList().map((m) => ({ label: m.name, checked: m.id === this.pane.model(), run: () => this.pane.change({ model: m.id }) })), "-",
      ...this.pane.modelInfo().efforts.map((e) => ({ label: tr("composer.effort", { name: name(e) }), checked: e === effort, run: () => this.pane.change({ params: { ...this.pane.params(), effort: e } }) })),
    ]);
  }

  focus() { this.input.focus({ preventScroll: true }); }
}
