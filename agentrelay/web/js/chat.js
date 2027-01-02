// Lista wiadomości: render, strumień, akcje na wiadomościach.
import { locale, tr } from "./i18n.js";
import { act, bytes, dialog, h, icon, iconButton, menu, number, toast } from "./dom.js";
import { render } from "./markdown.js";
import { messageActions, selected, showTask, toClaude } from "./codexLink.js";
import { codex, logo } from "./flavor.js";
import { call, emit, on } from "./rpc.js";
import { PROMPT_HINT, insertIntoClaude, promptBody } from "./handoff.js";
import { open, setting, state, ready, threadNote } from "./state.js";
import { activity, slot } from "./activity.js";
import { clean, declinedOffer, offerCard, offered } from "./workerOffer.js";
import { reviewKey, reviewNodes } from "./review.js";
import { taskCard } from "./taskCard.js";
import { proposals, relayButtons, strip } from "./relay.js";
import { forget as forgetLinks } from "./links.js";
import { opinionForm } from "./codexTasks.js";

const time = (t) => new Date(t * 1000).toLocaleString(locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

const TOOLS = Object.fromEntries(["Bash", "Edit", "Write", "NotebookEdit", "Read", "WebFetch", "WebSearch", "codex_integrate", "tasks_all_projects", "task_instruct", "task_takeover"].map((tool) => [tool, tr(`ask.${tool}`)]));
// Dziennik działań (⚙) pokazujemy także wtedy, gdy tok rozumowania jest wyłączony.
const hideThinking = (text) => !text || !(setting("claude.show_thinking") || text.includes("⚙"));

export const attachmentCard = (a, onremove) => h("div.attachment", { class: a.kind },
  h("button.attachment-open", { type: "button", title: tr("chat.preview_of", { name: a.name }), onclick: act(() => preview(a)) },
    a.kind === "image" ? h("img", { src: `co://media/thumb/${a.id}`, alt: a.name, loading: "lazy" }) : h("span.file-icon", icon("file"), h("b", a.name.split(".").pop().slice(0, 5))),
    h("span.attachment-info", h("span.name", a.name), h("small", `${bytes(a.size)}${a.width ? ` · ${a.width}×${a.height}` : ""}`))),
  onremove && iconButton("close", tr("chat.remove", { name: a.name }), onremove, "remove"));

export async function preview(a) {
  const d = dialog(a.name, { wide: true });
  if (a.kind === "image") d.body.append(h("img.preview", { src: `co://media/full/${a.id}`, alt: a.name }));
  else if (a.kind === "text") {
    const { text, truncated } = await call("files.text", { id: a.id });
    d.body.append(h("pre.preview", { tabindex: 0 }, text), truncated && h("p.muted", tr("chat.truncated")));
  } else d.body.append(h("p", tr("chat.pdf_preview")));
  d.body.append(h("div.actions", h("button.button", { type: "button", onclick: act(() => call("files.open", { id: a.id })) }, tr("chat.open_system"))));
}

export class Chat {
  constructor(pane) {
    this.pane = pane;
    this.list = h("div.messages");
    this.scroller = h("div.scroller", { tabindex: -1, onscroll: () => this.onScroll() }, this.list);
    this.jump = iconButton("down", tr("chat.to_bottom"), () => this.toBottom(true), "jump");
    this.el = h("section.chat", { "aria-label": tr("chat.label") }, this.scroller, this.jump);
    this.nodes = new Map();
    this.follow = true;
    this.phase = null;
    new ResizeObserver(() => { if (this.follow) this.toBottom(); }).observe(this.list);
    pane.on("chat", ({ changed }) => { if (changed) { this.nodes.clear(); this.list.replaceChildren(); this.follow = true; this.phase = null; } this.draw(); });
    pane.on("stream", (m) => this.onStream(m.id));
    const at = (name) => pane.channel + name;
    on(at("phase"), (p) => { if (p.conversation === this.pane.id) { this.phase = p.text; this.drawStatus(p.message); } });
    on(at("ask"), (a) => { if (a.conversation === this.pane.id) { this.pane.ask = a.id ? a : null; this.drawStatus(a.message); if (this.follow) this.toBottom(); } });
    on(at("generation"), (g) => {
      if (g.conversation === pane.id && g.state === "started") this.phase = null;
      else forgetLinks(); // pliki utworzone przez tę odpowiedź już istnieją
    });
    on(at("notice"), (n) => { if (n.conversation === this.pane.id) toast(n.text); });
    on("codex-changed", () => this.draw()); // przycisk review zależy od dostępności Codexa
  }

  onScroll() {
    const { scrollTop, scrollHeight, clientHeight } = this.scroller;
    this.follow = scrollHeight - scrollTop - clientHeight < 48;
    this.jump.classList.toggle("visible", !this.follow);
  }

  toBottom(smooth = false) {
    this.follow = true;
    this.scroller.scrollTo({ top: this.scroller.scrollHeight, behavior: smooth && setting("appearance.animations") ? "smooth" : "instant" });
  }

  scrollTo(mid) {
    const node = this.nodes.get(mid)?.el;
    if (!node) return;
    this.follow = false;
    node.scrollIntoView({ block: "start" });
    node.classList.add("flash");
    setTimeout(() => node.classList.remove("flash"), 1500);
  }

  draw() {
    this.el.dataset.cid = this.pane.id ?? ""; // względem tej rozmowy czytamy ścieżki w linkach
    const shown = this.pane.messages.filter((m) => m.kind !== "continue");
    if (!shown.length) { this.nodes.clear(); this.list.replaceChildren(this.empty()); return; }
    this.list.querySelector(".empty")?.remove();
    const keep = new Set(shown.map((m) => m.id));
    for (const [id, node] of this.nodes) if (!keep.has(id)) { node.el.remove(); this.nodes.delete(id); }
    shown.forEach((m, i) => {
      let node = this.nodes.get(m.id);
      if (!node) this.nodes.set(m.id, node = this.create(m));
      this.update(node, m, i === shown.length - 1);
      if (this.list.children[i] !== node.el) this.list.insertBefore(node.el, this.list.children[i] ?? null);
    });
    if (this.follow) this.toBottom();
  }

  empty() {
    if (this.pane.panel) return h("div.empty", h("img", { src: "co://app/codex.svg", alt: "" }), h("p", state.codex?.active ? tr(`dock.intro_${this.pane.mode()}`) : tr("codex.unavailable")));
    if (!this.pane.main) return h("div.empty", h("h1", tr("common.thread")), h("p", tr("chat.thread_intro")));
    const project = state.lists.projects.find((p) => p.id === this.pane.pending.project_id);
    const mode = setting("codex.mode") === "worker" ? "worker" : this.pane.mode();
    if (codex) return h("div.empty", h("img", { src: logo, alt: "" }), h("h1", project ? project.name : "Codex"),
      h("p", project && mode === "chat" ? project.description || tr("chat.project_intro") : tr(`codex.intro_${mode}`)));
    return h("div.empty", h("img", { src: logo, alt: "" }), h("h1", project ? project.name : tr("chat.how_help")),
      ready() ? h("p", project?.description || (project ? tr("chat.project_intro") : tr("chat.intro")))
        : h("p", tr("chat.need_connection")),
      !ready() && h("button.button.primary", { type: "button", onclick: () => emit("open-settings", "claude") }, tr("chat.connect")));
  }

  create(m) {
    const node = { text: null, thinking: "", signature: "" };
    node.body = h("div.markdown");
    node.files = h("div.attachments");
    node.thought = h("div.markdown");
    node.think = h("details.thinking", h("summary", icon("right"), tr("chat.thinking_log")), node.thought);
    node.think.addEventListener("toggle", () => { if (node.think.open) render(node.thought, node.thinking); });
    node.status = h("div.status");
    node.tools = h("footer.tools");
    node.threads = h("div.thread-links", { hidden: true });
    node.review = h("div.review-area", { hidden: true });
    node.relay = h("div.actions.relay", { hidden: true });
    node.el = h("article.message", { class: [m.role, ["report", "relay", "codex"].includes(m.kind) && "report", m.kind === "task" && "task"].filter(Boolean).join(" "), tabindex: 0,
      "aria-label": m.role === "user" ? tr("chat.your_message") : m.kind === "codex" ? tr("codex.result") : m.kind === "report" || m.kind === "relay" ? tr("chat.thread_result") : this.pane.isCodex ? tr("codex.reply") : tr("chat.claude_reply"), "data-id": m.id },
      node.think, node.files, node.body, node.relay, node.status, node.review, node.threads, node.tools);
    if (m.kind === "task") node.body.after(taskCard(m.ref, { choices: codex && this.pane.main }));
    else if (m.kind === "codex" && m.ref) node.body.after(taskCard(m.ref, { withReport: true })); // wynik dostarczony do rozmowy
    return node;
  }

  update(node, m, last) {
    this.setText(node, m.role, m.text);
    if (this.pane.isCodex && m.role === "assistant" && m.status !== "streaming" && PROMPT_HINT.test(m.text)) promptBody(this, node, m);
    node.thinking = m.thinking;
    node.think.hidden = hideThinking(node.thinking);
    const threads = this.pane.panel ? [] : this.pane.threads.filter((t) => t.anchor_id === m.id);
    const proposed = m.role === "assistant" && m.kind === "normal" && m.status !== "streaming" ? proposals(m.text) : [];
    if (node.proposed !== JSON.stringify(proposed)) {
      node.proposed = JSON.stringify(proposed);
      node.relay.replaceChildren(...relayButtons(proposed));
      node.relay.hidden = !proposed.length;
    }
    node.offer = codex && !this.pane.panel && last && m.role === "assistant" && m.kind === "normal" && m.status === "done" && !declinedOffer(m.id)
      && this.pane.mode() === "chat" && !(this.pane.main && setting("codex.mode") === "worker") && offered(m.text) !== null;
    const signature = JSON.stringify([threads, m.status, m.error, m.stop_reason, m.variants, last, m.attachments.length, this.pane.busy(), this.pane.ask?.id, this.pane.wait, node.offer, reviewKey(this.pane, m)]);
    if (signature === node.signature) return;
    node.signature = signature;
    node.message = m;
    node.files.replaceChildren(...m.attachments.map((a) => attachmentCard(a)));
    const link = (t) => h("button.thread-link", { type: "button", onclick: () => emit("open-thread", { id: t.id }) },
      slot(() => activity.threads[t.id], { fallback: icon(t.done ? "check" : "thread") }), h("span.grow", t.title || tr("common.thread")), h("small", { class: t.attention ? "attention" : "" }, threadNote(t)));
    const done = threads.filter((t) => t.done);
    const group = done.length ? h("details.thread-done", { open: node.doneOpen }, h("summary", icon("right"), tr("thread.done_group", { count: done.length })), h("div.thread-links", done.map(link))) : null;
    group?.addEventListener("toggle", () => { node.doneOpen = group.open; });
    node.threads.replaceChildren(...threads.filter((t) => !t.done).map(link), ...(group ? [group] : []));
    node.threads.hidden = !threads.length;
    node.review.replaceChildren(...reviewNodes(this.pane, m));
    node.review.hidden = !node.review.childElementCount;
    node.el.classList.toggle("streaming", m.status === "streaming");
    this.drawStatus(m.id);
    this.drawTools(node, m, last);
  }

  setText(node, role, text) {
    if (node.text === text) return;
    node.text = text;
    if (node.prompts) { node.prompts = null; node.body.replaceChildren(); node.body._blocks = null; }
    if (role === "user") node.body.textContent = text;
    else render(node.body, strip(this.pane.isCodex ? clean(text) : text));
    node.body.hidden = !text;
  }

  drawStatus(id) {
    const node = this.nodes.get(id), m = node?.message;
    if (!m) return;
    const parts = [];
    if (m.status === "streaming") {
      if (this.pane.ask?.message === id) parts.push(this.askCard(this.pane.ask));
      else if (this.phase?.startsWith("tool:")) parts.push(h("span.pulse"), h("span.activity", this.phase.slice(5)));
      else if (!node.text) parts.push(h("span.pulse"), this.phase === "look" ? tr("chat.looking") : this.phase === "thinking" ? tr("chat.thinking") : tr("chat.waiting"));
    } else if (this.pane.wait?.message === id) {
      if (m.error) parts.push(h("div.problem", { role: "alert" }, icon("info"), h("div", m.error.message)));
      parts.push(this.waitCard(this.pane.wait));
    } else if (m.error) {
      parts.push(h("div.problem", { role: "alert" }, icon("info"), h("div", m.error.message, m.error.request_id && h("small", tr("chat.request_id", { id: m.error.request_id })))));
      if (["no_key", "auth", "no_plan"].includes(m.error.kind)) parts.push(h("button.button", { type: "button", onclick: () => emit("open-settings", this.pane.isCodex ? "codex" : "claude") }, tr("chat.connection_settings")));
    } else if (m.stop_reason === "superseded") parts.push(tr("chat.superseded"));
    else if (m.status === "stopped") parts.push(tr("chat.stopped"));
    else if (m.status === "interrupted") parts.push(tr("chat.interrupted"));
    else if (m.stop_reason === "max_tokens") parts.push(tr("chat.max_tokens"));
    else if (m.stop_reason === "model_context_window_exceeded") parts.push(tr("chat.context_full"));
    if (node.offer) parts.push(offerCard(this.pane, m, () => this.draw()));
    node.status.replaceChildren(...parts);
    node.status.hidden = !parts.length;
  }

  /** Pytanie o zgodę. Żaden przycisk nie dostaje fokusu, żeby Enter z pisania niczego nie zatwierdził. */
  askCard(a) {
    const answer = (label, decision, cls = "") => h("button.button", { type: "button", class: cls, onclick: act(() => this.pane.call("chat.answer", { id: a.conversation, ask: a.id, decision })) }, label);
    const names = a.tool.startsWith("codex_") ? ["codex.ask_deny", "codex.ask_all", "codex.ask_once"] : ["ask.deny", "ask.always", "ask.allow"];
    return h("div.approval", { role: "alert" }, h("b", TOOLS[a.tool] ?? tr("ask.other", { tool: a.tool })), h("pre", { tabindex: 0 }, a.detail),
      h("div.actions", answer(tr(names[0]), "deny"), answer(tr(names[1]), "always"), answer(tr(names[2]), "allow", "primary")));
  }

  /** Praca wstrzymana przez limit: kiedy ruszy sama i jak nią sterować. */
  waitCard(w) {
    const id = this.pane.id, button = (label, method, cls = "") => h("button.button.small", { type: "button", class: cls, onclick: act(() => this.pane.call(method, { id })) }, label);
    const key = !w.resume_at ? "wait.paused" : { limit: "wait.auto", unknown: "wait.unknown", retry: "wait.retry" }[w.reason];
    return h("div.approval.limit-wait", { role: "status" }, h("span", tr(key, { when: w.resume_at ? time(w.resume_at) : "" })),
      h("div.actions", w.resume_at ? button(tr("wait.cancel"), "chat.cancel_wait") : null, button(tr("wait.now"), "chat.resume_now", "primary")));
  }

  drawTools(node, m, last) {
    const cid = this.pane.id, items = [];
    if (m.variants.length > 1) {
      const at = m.variants.indexOf(m.id);
      const go = (i) => act(() => this.pane.call("chat.variant", { id: cid, message: m.variants[i] }));
      items.push(h("span.variants", iconButton("left", tr("chat.prev_variant"), go(at - 1), at ? "" : "off"), `${at + 1}/${m.variants.length}`,
        iconButton("right", tr("chat.next_variant"), go(at + 1), at < m.variants.length - 1 ? "" : "off")));
    }
    if (m.status !== "streaming") {
      items.push(iconButton("copy", tr("common.copy"), act(async () => { await call("clipboard.write", { text: this.pane.isCodex ? clean(m.text) : m.text }); toast(tr("common.copied")); })));
      if (m.role === "user") { if (m.kind !== "work") items.push(iconButton("edit", tr("common.edit"), () => this.pane.emit("edit", m))); }
      else {
        if (m.kind === "codex") items.push(h("button.button.small", { type: "button", onclick: () => showTask(m.ref) }, icon("codex"), tr("codex.open_task")));
        else if (m.kind === "report" || m.kind === "relay") {
          if (this.pane.threads.some((t) => t.id === m.ref)) items.push(h("button.button.small", { type: "button", onclick: () => emit("open-thread", { id: m.ref }) }, icon("thread"), tr("common.open_thread")));
        } else if (m.kind !== "task") items.push(iconButton("retry", tr("chat.retry"), act(() => this.pane.call("chat.retry", { id: cid, message: m.id }))));
        // Zaznaczony kawałek odpowiedzi idzie zamiast całości.
        if (this.pane.isCodex && m.text) items.push(h("button.button.small", { type: "button", onmousedown: (e) => e.preventDefault(),
          onclick: act(() => this.pane.panel ? insertIntoClaude({ text: selected(m.id) || clean(m.text) }) : toClaude(selected(m.id) || clean(m.text), [])) }, tr("codex.send_to_claude")));
        const unfinished = ["stopped", "interrupted", "error"].includes(m.status) || m.stop_reason === "max_tokens";
        if (last && unfinished && m.text && this.pane.wait?.message !== m.id) items.push(h("button.button.small", { type: "button", onclick: act(() => this.pane.call("chat.continue", { id: cid })) }, icon("play"), tr("chat.continue")));
      }
      items.push(iconButton("more", tr("common.more"), (e) => menu(e.currentTarget, [
        this.pane.main && { icon: "thread", label: tr("chat.reply_in_thread"), run: () => emit("new-thread", m.id) },
        this.pane.main && { icon: "branch", label: tr("chat.duplicate_upto"), run: async () => open((await this.pane.call("chat.duplicate", { id: cid, upto: m.id })).id) },
        m.role === "assistant" && m.text && { icon: "codex", label: tr("opinion.title"), run: () => opinionForm({ question: tr("opinion.default_question"), context: selected(m.id) || m.text, conversation_id: cid, project_id: this.pane.projectId() }) },
        ...messageActions(cid, m, this.pane.projectId(), this.pane),
        m.usage && { icon: "info", label: `${m.model}`, note: `${number((m.usage.input_tokens ?? 0) + (m.usage.cache_read_input_tokens ?? 0) + (m.usage.cache_creation_input_tokens ?? 0))} → ${number(m.usage.output_tokens ?? 0)} ${tr("chat.tokens")}`, disabled: true },
        { icon: "info", label: time(m.created_at), disabled: true },
      ])));
    }
    node.tools.replaceChildren(...items);
  }

  onStream(id) {
    const node = this.nodes.get(id);
    if (!node || node.frame) return;
    // Najwyżej jeden render na klatkę, niezależnie od tempa strumienia.
    node.frame = requestAnimationFrame(() => {
      node.frame = 0;
      const m = this.pane.messages.find((x) => x.id === id);
      if (!m) return;
      const first = !node.text;
      this.setText(node, "assistant", m.text);
      node.thinking = m.thinking;
      node.think.hidden = hideThinking(node.thinking);
      if (node.think.open) render(node.thought, node.thinking);
      if (first) this.drawStatus(id);
    });
  }

}

