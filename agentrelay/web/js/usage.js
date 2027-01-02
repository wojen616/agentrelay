// Limity planu: układ jak „Settings → Usage” w oficjalnej aplikacji.
import { locale, tr } from "./i18n.js";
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
  if (!resets) return group === "session" ? tr("usage.starts_next") : "";
  if (group !== "session") return tr("usage.reset_on", { when: new Date(resets * 1000).toLocaleString(locale, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) });
  const minutes = Math.ceil(resets - Date.now() / 1000) / 60;
  if (minutes <= 0) return tr("usage.resetting");
  const all = Math.ceil(minutes), hours = Math.floor(all / 60);
  return tr(hours ? "usage.reset_in_hours" : "usage.reset_in", { hours, minutes: all % 60 });
}

const ago = (time) => {
  const minutes = Math.floor((Date.now() / 1000 - time) / 60);
  return minutes < 1 ? tr("usage.just_now") : tr("usage.minutes_ago", { minutes });
};

const bar = (limit) => h("div.usage-row",
  h("div.usage-label", h("span", limit.label), h("small", resetText(limit))),
  h("div.meter", { role: "progressbar", "aria-label": limit.label, "aria-valuenow": String(limit.percent) }, h("i", { class: level(limit.percent), style: { width: `${Math.min(100, limit.percent)}%`, minWidth: limit.percent ? "" : "0" } })),
  h("b", tr("usage.used", { percent: Math.round(limit.percent) })));

function contents() {
  const d = store.data;
  if (!state.key.plan?.ready) return [h("p.muted", tr("usage.plan_only"))];
  if (!d) return [h("p.muted", store.error || tr("usage.loading")), store.error && h("button.button.small", { type: "button", onclick: act(() => refreshUsage(true)) }, tr("usage.try_again"))];
  const session = d.limits.filter((l) => l.group === "session"), weekly = d.limits.filter((l) => l.group !== "session");
  const money = (value) => new Intl.NumberFormat(locale, { style: "currency", currency: d.extra.currency }).format(value);
  const extra = !d.extra.enabled ? tr("usage.disabled") : tr("usage.spent", { used: money(d.extra.used ?? 0) }) + (d.extra.limit === null ? tr("usage.no_cap") : tr("usage.of", { limit: money(d.extra.limit) }));
  return [
    h("h4.usage-title", tr("usage.plan_limits"), d.plan && h("span.badge", d.plan[0].toUpperCase() + d.plan.slice(1))), session.map(bar),
    weekly.length ? [h("h4.usage-title", tr("usage.weekly")), weekly.map(bar)] : null,
    h("h4.usage-title", tr("usage.extra")), h("p.muted", extra),
    h("div.usage-foot", h("small", store.error ? tr("usage.stale", { error: store.error, ago: ago(d.fetched) }) : tr("usage.updated", { ago: ago(d.fetched) })),
      iconButton("retry", tr("usage.refresh"), act(() => refreshUsage(true)), store.loading ? "off" : "")),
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
  const d = dialog(tr("usage.title"));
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
    el.title = limits.map((l) => `${l.group === "session" ? l.label : tr("usage.week_of", { name: l.label.toLowerCase() })}: ${Math.round(l.percent)}%. ${resetText(l)}`).join("\n");
    el.setAttribute("aria-label", tr("usage.ring", { detail: el.title }));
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
