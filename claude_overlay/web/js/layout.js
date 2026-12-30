// Układ wspólny dla obu okien: przeciągane panele, kolumna wątków i przejścia do wątków.
import { act, h, iconButton, toast } from "./dom.js";
import { tr } from "./i18n.js";
import { call, emit, on } from "./rpc.js";
import { open, save, setting, side, state } from "./state.js";

const root = document.documentElement;

/**
 * @param keys ustawienia: czy historia, kontekst i kolumna wątków są otwarte
 * @param frame element, w którym leżą historia i kontekst obok czatu
 * @param narrow szerokość okna, poniżej której dany panel wysuwa się nad czat zamiast zajmować miejsce
 */
export function panels({ app, view, keys, frame = () => app, narrow = { sidebar: 900, context: 900 }, panel, column, buttons, redraw, beforeThread = () => {} }) {
  const togglePanel = (name) => act(() => {
    if (innerWidth < narrow[name]) {
      const cls = `show-${name}`;
      if (root.classList.toggle(cls)) root.classList.remove(name === "sidebar" ? "show-context" : "show-sidebar");
      redraw();
      return;
    }
    return save({ [keys[name]]: !setting(keys[name]) });
  });

  const divider = (name, sign) => h("div.divider", { class: `${name}-divider`, onpointerdown: (e) => {
    const start = e.clientX, width = setting(`appearance.${name}_width`);
    const size = (x) => Math.max(200, Math.min(480, Math.round(width + sign * (x - start))));
    e.target.setPointerCapture(e.pointerId);
    const go = (m) => root.style.setProperty(`--${name}`, `${size(m.clientX)}px`);
    e.target.addEventListener("pointermove", go);
    e.target.addEventListener("pointerup", (u) => { e.target.removeEventListener("pointermove", go); save({ [`appearance.${name}_width`]: size(u.clientX) }); }, { once: true });
  } });

  const columnOpen = () => root.classList.contains("with-threads") && root.dataset.mode !== "mini";
  async function toggleThreads() {
    const mini = view === "overlay" && setting("overlay.mode") === "mini"; // w mini nie ma miejsca na kolumnę
    if (mini) await call("window.action", { view, action: "mode", value: "overlay" });
    await save({ [keys.threads]: mini || !setting(keys.threads) });
  }
  /** Kolumna nałożona na czat (wąskie okno) zasłania to, co właśnie wybrano, więc się chowa. */
  function dismissFloating() {
    if (!columnOpen() || !root.classList.contains("threads-float")) return false;
    save({ [keys.threads]: false });
    return true;
  }
  /** Kolumna zajmuje własne miejsce tylko wtedy, gdy czatowi zostaje używalna szerokość; inaczej nakłada się na niego. */
  function fitThreads() {
    const full = view !== "overlay";
    const tight = full && innerWidth < narrow.sidebar; // historia i kontekst są wtedy wysuwane i nie zajmują miejsca
    const beside = full && !tight ? [...(frame()?.querySelectorAll(":scope > .sidebar, :scope > .divider, :scope > .context, :scope > .workshop") ?? [])]
      .reduce((sum, el) => sum + el.offsetWidth, panel.isOpen ? 320 : 0) : 0;
    const width = full ? 240 : Math.max(180, Math.min(240, app.clientWidth * .38));
    root.classList.toggle("threads-float", (tight && panel.isOpen) || app.clientWidth - beside - width < (full ? 320 : 270));
  }
  /** Kropki na ikonie widać także przy schowanej kolumnie. */
  function markThreads() {
    const waiting = state.threads.some((t) => t.attention);
    for (const button of buttons) {
      button.classList.toggle("on", columnOpen());
      button.classList.toggle("busy", state.threads.some((t) => t.active));
      button.classList.toggle("attention", waiting);
      button.classList.toggle("failed", state.threads.some((t) => t.attention === "error"));
      button.classList.toggle("unread", !waiting && state.threads.some((t) => t.unread));
      button.setAttribute("aria-pressed", String(columnOpen()));
    }
  }

  const sizes = new ResizeObserver(() => fitThreads());
  const watchSize = (...elements) => { for (const el of [app, ...elements]) sizes.observe(el); };

  // ---- wątki ----------------------------------------------------------------
  on("new-thread", act(async (anchor) => { await beforeThread(); await panel.start(anchor); }));
  on("open-thread", act(async ({ id, message }) => { await beforeThread(); await panel.open(id, message); }));
  on("close-thread", () => panel.close());
  on("chat", ({ changed }) => { markThreads(); if (changed) act(() => panel.follow())(); });
  side.on("chat", ({ changed }) => { if (changed && side.id) act(() => state.reload())(); }); // pierwsza wiadomość tworzy wątek
  const goToThread = act(async ({ thread, parent }) => { if (parent !== state.id) await open(parent); emit("open-thread", { id: thread }); });
  on("thread_note", (n) => toast(n.text, "info", () => goToThread(n)));
  on("goto_thread", goToThread);

  return { togglePanel, divider, toggleThreads, dismissFloating, fitThreads, markThreads, watchSize };
}

export const threadsButton = (toggle) => iconButton("thread", tr("header.threads"), act(toggle), "threads");

export function newThreadColumn(ThreadList, { onheader, picked }) {
  return new ThreadList({
    create: () => {
      const anchor = state.messages.findLast((x) => x.kind !== "continue")?.id;
      if (!anchor) return toast(tr("header.no_thread_yet"));
      emit("new-thread", anchor);
      picked();
    },
    picked, onheader,
  });
}
