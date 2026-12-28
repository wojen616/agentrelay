// Edytor wiadomości: tekst, wiele załączników, schowek, przeciąganie, szkice, edycja.
import { act, debounce, h, icon, iconButton, menu, toast } from "./dom.js";
import { attachmentCard } from "./chat.js";
import { call, emit, on } from "./rpc.js";
import { matches } from "./keys.js";
import { usageRing } from "./usage.js";
import { busy, change, model, modelInfo, projectId, send, setting, state } from "./state.js";

export class Composer {
  constructor() {
    this.attachments = [];
    this.loading = 0;
    this.editing = null;
    this.key = "new";
    this.input = h("textarea", { rows: 1, placeholder: "Napisz do Claude…", "aria-label": "Wiadomość", spellcheck: "false" });
    this.tray = h("div.attachments");
    this.banner = h("div.banner", { hidden: true }, icon("edit"), h("span.grow", "Edytujesz wiadomość. Poprzednia wersja zostanie w historii."), h("button.button.small", { type: "button", onclick: () => this.cancelEdit() }, "Anuluj"));
    this.sendButton = h("button.send", { type: "button", onclick: act(() => busy() ? this.stop() : this.submit()) });
    this.modelButton = h("button.model", { type: "button", title: "Model i wysiłek", onclick: (e) => this.modelMenu(e.currentTarget) });
    this.eye = iconButton("eye", "", act(async () => { await call("screen.eye", { on: !state.eye }); this.focus(); }), "eye");
    this.queueButton = h("button.button.small", { type: "button", title: "Wyślij, gdy Claude skończy (Enter)", onclick: act(() => this.submit()) }, "Do kolejki");
    this.nowButton = h("button.button.small", { type: "button", title: "Przekaż Claude od razu, w trakcie pracy (Ctrl+Enter)", onclick: act(() => this.submit(true)) }, "Wtrąć");
    this.waiting = h("div.queue", { hidden: true, "aria-label": "Kolejka wiadomości" });
    this.el = h("form.composer", { onsubmit: (e) => e.preventDefault() }, this.waiting, this.banner, this.tray, this.input,
      h("div.composer-bar",
        iconButton("clip", "Dodaj pliki", act(() => this.pick())),
        iconButton("camera", "Screenshot", (e) => menu(e.currentTarget, [
          { icon: "camera", label: "Fragment ekranu", note: setting("shortcuts.keys").screenshot, run: () => this.shot("region") },
          { icon: "expand", label: "Bieżący monitor", run: () => this.shot("screen") },
          { icon: "panel", label: "Wszystkie monitory", run: () => this.shot("all") }])),
        this.eye,
        iconButton("paste", "Wklej ze schowka", act(async () => this.harvest(await call("clipboard.read")))),
        iconButton("keyboard", "Klawiatura ekranowa", () => this.keyboard(true), "osk"),
        h("span.grow"), usageRing(), this.modelButton, this.queueButton, this.nowButton, this.sendButton));
    this.saveDraft = debounce(() => {
      if (!this.editing) call("draft.save", { key: this.key, text: this.input.value, attachments: this.attachments.map((a) => a.id) }).catch(() => {});
    }, 350);

    this.input.addEventListener("input", () => { this.resize(); this.drawButtons(); this.saveDraft(); });
    this.input.addEventListener("keydown", (e) => this.onKey(e));
    this.input.addEventListener("paste", (e) => { e.preventDefault(); act(async () => this.harvest(await call("clipboard.read")))(); });
    on("harvest", (data) => act(() => this.harvest(data))());
    on("edit", (m) => this.startEdit(m));
    on("chat", ({ changed }) => { if (changed) this.restore(); this.drawButtons(); });
    on("chat", () => this.drawQueue());
    on("queue-ready", () => this.drawQueue());
    on("activity", () => { this.drawButtons(); this.drawQueue(); });
    on("options", () => this.drawButtons());
    on("settings-ready", () => this.drawButtons());
    on("lists-ready", () => this.drawButtons());
  }

  // ---- szkic ---------------------------------------------------------------
  restore() {
    this.saveDraft.flush();
    this.key = state.id ?? "new";
    this.setEditing(null);
    this.fill(state.draft?.text ?? "", state.draft?.attachments ?? []);
  }

  fill(text, attachments) {
    this.input.value = text;
    this.attachments = [...attachments];
    this.drawTray();
    this.resize();
    this.drawButtons();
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
    if (!text && !token) toast("Schowek jest pusty");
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
    if (attachments.some((a) => a.kind === "image") && !modelInfo().images) toast("Wybrany model nie obsługuje obrazów", "error");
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

  shot(mode) { this.saveDraft.flush(); return call("shot.take", { mode }); }

  // ---- kolejka ----------------------------------------------------------------
  drawQueue() {
    const id = state.id, running = busy();
    const button = (label, run) => h("button.button.small", { type: "button", onclick: act(run) }, label);
    this.waiting.replaceChildren(...state.queue.map((item, i) => h("div.queued",
      h("span.grow", { title: item.text }, `${item.attachments.length ? `📎${item.attachments.length} ` : ""}${item.text}`),
      running && this.canInterject() && !item.attachments.length && button("Wtrąć", () => call("chat.interject_queued", { id, item: item.id })),
      !running && !i && button("Wyślij", () => call("chat.resume_queue", { id })),
      button("Edytuj", () => this.takeBack(id, item.id)),
      iconButton("close", "Usuń z kolejki", act(() => call("chat.unqueue", { id, item: item.id }))))));
    this.waiting.hidden = !state.queue.length;
    emit("resized");
  }

  async takeBack(id, item) {
    if (this.editing) this.cancelEdit();
    const found = await call("chat.unqueue", { id, item });
    if (!found || state.id !== id) return;
    this.fill([found.text, this.input.value].filter(Boolean).join("\n"), [...found.attachments, ...this.attachments]);
    this.saveDraft();
    this.focus();
  }

  canInterject() { return model().startsWith("plan:"); }

  // ---- wysyłanie -------------------------------------------------------------
  async submit(now = false) {
    if (this.loading || this.sending) return;
    if (busy()) return this.whileBusy(now);
    const text = this.input.value, attachments = this.attachments;
    if (!text.trim() && !attachments.length) return;
    const ids = attachments.map((a) => a.id), editing = this.editing;
    this.sending = true;
    this.drawButtons();
    try {
      if (editing) { await call("chat.edit", { id: state.id, message: editing.id, text, attachments: ids }); this.cancelEdit(); }
      else {
        this.saveDraft.flush();
        const place = state.id;
        if (state.eye) ids.push((await call("screen.grab")).id);
        if (state.id !== place) throw new Error("Rozmowa zmieniła się w trakcie zrzutu, więc wiadomość nie została wysłana"); // szkic czeka w poprzedniej
        this.fill("", []);
        try { state.draft = null; await send(text, ids); } catch (error) { this.fill(text, attachments); throw error; } // nic nie może przepaść
      }
    } finally { this.sending = false; this.drawButtons(); }
    this.focus();
  }

  async whileBusy(now) {
    const id = state.id, text = this.input.value, attachments = this.attachments;
    if (!text.trim() && !attachments.length) return;
    if (this.editing) return toast("Edycja poczeka do końca odpowiedzi");
    const direct = now && this.canInterject() && !attachments.length;
    if (now && !direct) toast(attachments.length ? "Z załącznikami nie można się wtrącić, dodaję do kolejki" : "Ten model nie przyjmuje wtrąceń, dodaję do kolejki");
    this.sending = true;
    this.saveDraft.flush();
    const ids = attachments.map((a) => a.id);
    try {
      if (!direct && state.eye) ids.push((await call("screen.grab")).id);
      if (state.id !== id) throw new Error("Rozmowa zmieniła się w trakcie zrzutu, więc wiadomość nie została wysłana");
      this.fill("", []);
      try { await (direct ? call("chat.interject", { id, text }) : call("chat.queue", { id, text, attachments: ids })); }
      catch (error) { this.fill(text, attachments); throw error; }
    } finally { this.sending = false; this.drawButtons(); }
    this.focus();
  }

  stop() { return call("chat.stop", { id: state.id }); }

  onKey(e) {
    if (e.isComposing) return;
    if (busy() && matches(e, "send")) { e.preventDefault(); act(() => this.submit(true))(); }
    else if (matches(e, "send") || (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.altKey && setting("composer.enter_sends"))) { e.preventDefault(); act(() => this.submit())(); }
    else if (e.key === "ArrowUp" && !this.input.value && !this.editing && !busy()) {
      const mine = state.messages.findLast((m) => m.role === "user" && m.kind === "normal");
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
    const running = busy();
    this.sendButton.replaceChildren(icon(running ? "stop" : "send"));
    this.sendButton.title = running ? "Zatrzymaj generowanie" : `Wyślij (${setting("shortcuts.keys")?.send.replace("Return", "Enter")})`;
    this.sendButton.setAttribute("aria-label", running ? "Zatrzymaj" : "Wyślij");
    this.eye.title = state.eye ? "Claude widzi ekran: do każdej wiadomości dołączam świeży zrzut. Kliknij, żeby wyłączyć" : "Dołączaj zrzut ekranu do każdej wiadomości";
    this.eye.setAttribute("aria-label", "Zrzut ekranu do każdej wiadomości");
    this.eye.setAttribute("aria-pressed", String(!!state.eye));
    this.eye.classList.toggle("on", !!state.eye);
    const written = !!(this.input.value.trim() || this.attachments.length);
    this.queueButton.hidden = !(running && written);
    this.nowButton.hidden = !(running && written && this.canInterject() && !this.attachments.length);
    this.sendButton.classList.toggle("stop", running);
    this.sendButton.disabled = !running && (this.sending || this.loading > 0 || (!this.input.value.trim() && !this.attachments.length));
    const project = state.lists.projects.find((p) => p.id === projectId());
    this.modelButton.textContent = `${modelInfo().name.replace(/^Claude /, "")}${project ? ` · ${project.name}` : ""}`;
  }

  modelMenu(anchor) {
    const effort = (state.conversation?.params ?? state.pending.params).effort ?? setting("claude.effort");
    const names = { low: "niski", medium: "średni", high: "wysoki", xhigh: "bardzo wysoki", max: "maksymalny" };
    menu(anchor, [
      ...state.models.map((m) => ({ label: m.name, checked: m.id === model(), run: () => change({ model: m.id }) })), "-",
      ...modelInfo().efforts.map((e) => ({ label: `Wysiłek: ${names[e]}`, checked: e === effort, run: () => change({ params: { ...(state.conversation?.params ?? state.pending.params), effort: e } }) })),
    ]);
  }

  focus() { this.input.focus({ preventScroll: true }); }

  async keyboard(explicit = false) {
    this.focus();
    const shown = await call("keyboard.show").catch(() => false);
    if (!shown && explicit) toast("Klawiatura ekranowa wymaga uruchomionego Steam (możesz też użyć Steam + X)", "error");
  }
}
