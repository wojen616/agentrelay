// Lista wiadomości: render, strumień, akcje na wiadomościach.
import { act, bytes, dialog, h, icon, iconButton, menu, number, toast } from "./dom.js";
import { render } from "./markdown.js";
import { call, emit, on } from "./rpc.js";
import { open, setting, state, ready } from "./state.js";

const time = (t) => new Date(t * 1000).toLocaleString("pl", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

const TOOLS = { Bash: "Claude chce uruchomić polecenie", Edit: "Claude chce zmienić plik", Write: "Claude chce zapisać plik", NotebookEdit: "Claude chce zmienić notatnik", Read: "Claude chce odczytać plik", WebFetch: "Claude chce pobrać stronę", WebSearch: "Claude chce szukać w internecie" };
// Dziennik działań (⚙) pokazujemy także wtedy, gdy tok rozumowania jest wyłączony.
const hideThinking = (text) => !text || !(setting("claude.show_thinking") || text.includes("⚙"));

export const attachmentCard = (a, onremove) => h("div.attachment", { class: a.kind },
  h("button.attachment-open", { type: "button", title: `${a.name} — podgląd`, onclick: act(() => preview(a)) },
    a.kind === "image" ? h("img", { src: `co://media/thumb/${a.id}`, alt: a.name, loading: "lazy" }) : h("span.file-icon", icon("file"), h("b", a.name.split(".").pop().slice(0, 5))),
    h("span.attachment-info", h("span.name", a.name), h("small", `${bytes(a.size)}${a.width ? ` · ${a.width}×${a.height}` : ""}`))),
  onremove && iconButton("close", `Usuń ${a.name}`, onremove, "remove"));

export async function preview(a) {
  const d = dialog(a.name, { wide: true });
  if (a.kind === "image") d.body.append(h("img.preview", { src: `co://media/full/${a.id}`, alt: a.name }));
  else if (a.kind === "text") {
    const { text, truncated } = await call("files.text", { id: a.id });
    d.body.append(h("pre.preview", { tabindex: 0 }, text), truncated && h("p.muted", "Podgląd obcięty; do Claude trafi cały plik."));
  } else d.body.append(h("p", "Podgląd PDF otworzy się w domyślnej przeglądarce dokumentów."));
  d.body.append(h("div.actions", h("button.button", { type: "button", onclick: act(() => call("files.open", { id: a.id })) }, "Otwórz w systemie")));
}

export class Chat {
  constructor(pane) {
    this.pane = pane;
    this.list = h("div.messages");
    this.scroller = h("div.scroller", { tabindex: -1, onscroll: () => this.onScroll() }, this.list);
    this.jump = iconButton("down", "Na dół", () => this.toBottom(true), "jump");
    this.el = h("section.chat", { "aria-label": "Rozmowa" }, this.scroller, this.jump);
    this.nodes = new Map();
    this.follow = true;
    this.phase = null;
    new ResizeObserver(() => { if (this.follow) this.toBottom(); }).observe(this.list);
    pane.on("chat", ({ changed }) => { if (changed) { this.nodes.clear(); this.list.replaceChildren(); this.follow = true; this.phase = null; } this.draw(); });
    pane.on("stream", (m) => this.onStream(m.id));
    on("phase", (p) => { if (p.conversation === this.pane.id) { this.phase = p.text; this.drawStatus(p.message); } });
    on("ask", (a) => { if (a.conversation === this.pane.id) { this.pane.ask = a.id ? a : null; this.drawStatus(a.message); if (this.follow) this.toBottom(); } });
    on("generation", (g) => { if (g.conversation === pane.id && g.state === "started") this.phase = null; });
    on("notice", (n) => { if (n.conversation === this.pane.id) toast(n.text); });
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
    if (!this.pane.main) return h("div.empty", h("h1", "Wątek"), h("p", "Claude zna główny czat do tego miejsca. Odpowiedzi stąd do niego nie trafiają."));
    const project = state.lists.projects.find((p) => p.id === this.pane.pending.project_id);
    return h("div.empty", h("img", { src: "co://app/icon.svg", alt: "" }), h("h1", project ? project.name : "W czym pomóc?"),
      ready() ? h("p", project?.description || (project ? "Napisz, co zrobić. Claude zleci zadania do wątków, a wyniki wrócą tutaj." : "Napisz wiadomość, wklej obrazy, upuść pliki albo zrób screenshot."))
        : h("p", "Aby rozmawiać, zaloguj się planem Claude w Claude Code albo dodaj klucz API."),
      !ready() && h("button.button.primary", { type: "button", onclick: () => emit("open-settings", "claude") }, "Połącz z Claude"));
  }

  create(m) {
    const node = { text: null, thinking: "", signature: "" };
    node.body = h("div.markdown");
    node.files = h("div.attachments");
    node.thought = h("div.markdown");
    node.think = h("details.thinking", h("summary", icon("right"), "Tok rozumowania i działania"), node.thought);
    node.think.addEventListener("toggle", () => { if (node.think.open) render(node.thought, node.thinking); });
    node.status = h("div.status");
    node.tools = h("footer.tools");
    node.threads = h("div.thread-links", { hidden: true });
    node.el = h("article.message", { class: [m.role, m.kind === "report" && "report"].filter(Boolean).join(" "), tabindex: 0,
      "aria-label": m.role === "user" ? "Twoja wiadomość" : m.kind === "report" ? "Wynik wątku" : "Odpowiedź Claude", "data-id": m.id },
      node.think, node.files, node.body, node.status, node.threads, node.tools);
    return node;
  }

  update(node, m, last) {
    this.setText(node, m.role, m.text);
    node.thinking = m.thinking;
    node.think.hidden = hideThinking(node.thinking);
    const threads = this.pane.threads.filter((t) => t.anchor_id === m.id);
    const signature = JSON.stringify([threads, m.status, m.error, m.stop_reason, m.variants, last, m.attachments.length, this.pane.busy(), this.pane.ask?.id]);
    if (signature === node.signature) return;
    node.signature = signature;
    node.message = m;
    node.files.replaceChildren(...m.attachments.map((a) => attachmentCard(a)));
    node.threads.replaceChildren(...threads.map((t) => h("button.thread-link", { type: "button", onclick: () => emit("open-thread", { id: t.id }) },
      t.active ? h("span.pulse") : icon("thread"), h("span.grow", t.title || "Wątek"), h("small", t.asking ? "czeka na zgodę" : t.unread ? "nowa odpowiedź" : String(t.count)))));
    node.threads.hidden = !threads.length;
    node.el.classList.toggle("streaming", m.status === "streaming");
    this.drawStatus(m.id);
    this.drawTools(node, m, last);
  }

  setText(node, role, text) {
    if (node.text === text) return;
    node.text = text;
    if (role === "user") node.body.textContent = text;
    else render(node.body, text);
    node.body.hidden = !text;
  }

  drawStatus(id) {
    const node = this.nodes.get(id), m = node?.message;
    if (!m) return;
    const parts = [];
    if (m.status === "streaming") {
      if (this.pane.ask?.message === id) parts.push(this.askCard(this.pane.ask));
      else if (this.phase?.startsWith("tool:")) parts.push(h("span.pulse"), h("span.activity", this.phase.slice(5)));
      else if (!node.text) parts.push(h("span.pulse"), this.phase === "look" ? "Claude patrzy na ekran…" : this.phase === "thinking" ? "Claude się zastanawia…" : "Czekam na odpowiedź…");
    } else if (m.error) {
      parts.push(h("div.problem", { role: "alert" }, icon("info"), h("div", m.error.message, m.error.request_id && h("small", `ID żądania: ${m.error.request_id}`))));
      if (["no_key", "auth", "no_plan"].includes(m.error.kind)) parts.push(h("button.button", { type: "button", onclick: () => emit("open-settings", "claude") }, "Ustawienia połączenia"));
    } else if (m.status === "stopped") parts.push("Zatrzymano.");
    else if (m.status === "interrupted") parts.push("Odpowiedź przerwana (aplikacja została zamknięta).");
    else if (m.stop_reason === "max_tokens") parts.push("Osiągnięto limit długości odpowiedzi.");
    else if (m.stop_reason === "model_context_window_exceeded") parts.push("Rozmowa wypełniła okno kontekstu modelu. Zacznij nową rozmowę.");
    node.status.replaceChildren(...parts);
    node.status.hidden = !parts.length;
  }

  /** Pytanie o zgodę. Żaden przycisk nie dostaje fokusu, żeby Enter z pisania niczego nie zatwierdził. */
  askCard(a) {
    const answer = (label, decision, cls = "") => h("button.button", { type: "button", class: cls, onclick: act(() => call("chat.answer", { id: a.conversation, ask: a.id, decision })) }, label);
    return h("div.approval", { role: "alert" }, h("b", TOOLS[a.tool] ?? `Claude chce użyć: ${a.tool}`), h("pre", { tabindex: 0 }, a.detail),
      h("div.actions", answer("Odmów", "deny"), answer("Zezwalaj na wszystko w tej rozmowie", "always"), answer("Zezwól", "allow", "primary")));
  }

  drawTools(node, m, last) {
    const cid = this.pane.id, items = [];
    if (m.variants.length > 1) {
      const at = m.variants.indexOf(m.id);
      const go = (i) => act(() => call("chat.variant", { id: cid, message: m.variants[i] }));
      items.push(h("span.variants", iconButton("left", "Poprzedni wariant", go(at - 1), at ? "" : "off"), `${at + 1}/${m.variants.length}`,
        iconButton("right", "Następny wariant", go(at + 1), at < m.variants.length - 1 ? "" : "off")));
    }
    if (m.status !== "streaming") {
      items.push(iconButton("copy", "Kopiuj", act(async () => { await call("clipboard.write", { text: m.text }); toast("Skopiowano"); })));
      if (m.role === "user") items.push(iconButton("edit", "Edytuj", () => this.pane.emit("edit", m)));
      else {
        if (m.kind === "report") {
          if (this.pane.threads.some((t) => t.id === m.ref)) items.push(h("button.button.small", { type: "button", onclick: () => emit("open-thread", { id: m.ref }) }, icon("thread"), "Otwórz wątek"));
        } else items.push(iconButton("retry", "Ponów odpowiedź", act(() => call("chat.retry", { id: cid, message: m.id }))));
        const unfinished = ["stopped", "interrupted", "error"].includes(m.status) || m.stop_reason === "max_tokens";
        if (last && unfinished && m.text) items.push(h("button.button.small", { type: "button", onclick: act(() => call("chat.continue", { id: cid })) }, icon("play"), "Kontynuuj"));
      }
      items.push(iconButton("more", "Więcej", (e) => menu(e.currentTarget, [
        this.pane.main && { icon: "thread", label: "Odpowiedz w wątku", run: () => emit("new-thread", m.id) },
        this.pane.main && { icon: "branch", label: "Duplikuj rozmowę do tego miejsca", run: async () => open((await call("chat.duplicate", { id: cid, upto: m.id })).id) },
        m.usage && { icon: "info", label: `${m.model}`, note: `${number((m.usage.input_tokens ?? 0) + (m.usage.cache_read_input_tokens ?? 0) + (m.usage.cache_creation_input_tokens ?? 0))} → ${number(m.usage.output_tokens ?? 0)} tok.`, disabled: true },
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

