// Limity planu: układ jak „Settings → Usage” w oficjalnej aplikacji.
import { act, dialog, h, iconButton } from "./dom.js";
import { call, emit, on } from "./rpc.js";
import { state } from "./state.js";

const store = { data: null, error: "", loading: false };

export async function refreshUsage(force = false) {
  if (!state.key.plan?.ready || store.loading) return;
  store.loading = true;
  emit("usage");
  try { store.data = await call("plan.usage", { force }); store.error = ""; }
  catch (error) { store.error = error.message; }
  store.loading = false;
  emit("usage");
}

const level = (percent) => percent >= 90 ? "critical" : percent >= 75 ? "warning" : "";

function resetText({ group, resets }) {
  if (!resets) return group === "session" ? "Zacznie się od następnej wiadomości" : "";
  if (group !== "session") return `Reset: ${new Date(resets * 1000).toLocaleString("pl", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}`;
  const minutes = Math.ceil(resets - Date.now() / 1000) / 60;
  if (minutes <= 0) return "Limit właśnie się odnawia";
  const all = Math.ceil(minutes), hours = Math.floor(all / 60);
  return `Reset za ${hours ? `${hours} godz. ` : ""}${all % 60} min`;
}

const ago = (time) => {
  const minutes = Math.floor((Date.now() / 1000 - time) / 60);
  return minutes < 1 ? "przed chwilą" : `${minutes} min temu`;
};

const bar = (limit) => h("div.usage-row",
  h("div.usage-label", h("span", limit.label), h("small", resetText(limit))),
  h("div.meter", { role: "progressbar", "aria-label": limit.label, "aria-valuenow": String(limit.percent) }, h("i", { class: level(limit.percent), style: { width: `${Math.min(100, limit.percent)}%`, minWidth: limit.percent ? "" : "0" } })),
  h("b", `${Math.round(limit.percent)}% wykorzystane`));

function contents() {
  const d = store.data;
  if (!state.key.plan?.ready) return [h("p.muted", "Limity pokazuję tylko dla planu Claude (przez zalogowany Claude Code).")];
  if (!d) return [h("p.muted", store.error || "Wczytuję…"), store.error && h("button.button.small", { type: "button", onclick: act(() => refreshUsage(true)) }, "Spróbuj ponownie")];
  const session = d.limits.filter((l) => l.group === "session"), weekly = d.limits.filter((l) => l.group !== "session");
  const money = (value) => new Intl.NumberFormat("pl", { style: "currency", currency: d.extra.currency }).format(value);
  const extra = !d.extra.enabled ? "Wyłączone" : `Wykorzystane ${money(d.extra.used ?? 0)}${d.extra.limit === null ? " (bez limitu miesięcznego)" : ` z ${money(d.extra.limit)}`}`;
  return [
    h("h4.usage-title", "Limity planu", d.plan && h("span.badge", d.plan[0].toUpperCase() + d.plan.slice(1))), session.map(bar),
    weekly.length ? [h("h4.usage-title", "Limity tygodniowe"), weekly.map(bar)] : null,
    h("h4.usage-title", "Dodatkowe użycie"), h("p.muted", extra),
    h("div.usage-foot", h("small", store.error ? `${store.error} Dane sprzed: ${ago(d.fetched)}` : `Ostatnia aktualizacja: ${ago(d.fetched)}`),
      iconButton("retry", "Odśwież", act(() => refreshUsage(true)), store.loading ? "off" : "")),
  ];
}

/** Sam się odświeża, dopóki jest na ekranie. */
export function usagePanel() {
  const el = h("div.usage");
  const draw = () => el.replaceChildren(...contents().flat(2).filter(Boolean));
  let seen = false;
  const off = [on("usage", tick), on("key-ready", tick)];
  const timer = setInterval(tick, 15000);
  function tick() {
    if (el.isConnected) { seen = true; draw(); }
    else if (seen) { clearInterval(timer); off.forEach((stop) => stop()); }
    else draw();
  }
  draw();
  refreshUsage();
  return el;
}

export function openUsage() {
  const d = dialog("Użycie");
  d.body.append(usagePanel());
  d.body.querySelector("button")?.focus();
}

/** Kółko przy polu pisania: ile bieżącej sesji już poszło. */
export function usageRing() {
  const label = h("small");
  const el = h("button.usage-ring", { type: "button", hidden: true, onclick: () => openUsage() }, h("i"), label);
  const draw = () => {
    const limits = store.data?.limits ?? [], session = limits.find((l) => l.group === "session");
    el.hidden = !(state.key.plan?.ready && session);
    if (el.hidden) return;
    el.style.setProperty("--used", `${Math.min(100, session.percent)}%`);
    el.dataset.level = level(Math.max(...limits.map((l) => l.percent)));
    label.textContent = `${Math.round(session.percent)}%`;
    el.title = limits.map((l) => `${l.group === "session" ? l.label : `Tydzień, ${l.label.toLowerCase()}`}: ${Math.round(l.percent)}%. ${resetText(l)}`).join("\n");
    el.setAttribute("aria-label", `Użycie planu. ${el.title}`);
  };
  on("usage", draw);
  on("key-ready", () => { draw(); refreshUsage(); });
  on("activity", () => refreshUsage(true));
  on("limits", () => setTimeout(() => refreshUsage(true), 1000));
  on("shown", () => refreshUsage());
  setInterval(() => { if (document.visibilityState === "visible") refreshUsage(); draw(); }, 60000);
  draw();
  refreshUsage();
  return el;
}
