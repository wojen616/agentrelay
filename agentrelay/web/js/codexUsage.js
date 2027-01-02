// Wskaźnik i panel limitów Codexa. Pokazujemy tylko to, co podał Codex; reszta to N/A.
import { locale, tr } from "./i18n.js";
import { act, dialog, h, number } from "./dom.js";
import { call } from "./rpc.js";

const NA = () => tr("codex.na");
const percent = (v) => v === null || v === undefined ? NA() : `${Math.round(v)}%`;
const clock = (t) => new Date(t * 1000).toLocaleString(locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

/** Długość okna podaje Codex w minutach; niczego nie zakładamy z góry. */
export function windowName(w) {
  const m = w.minutes;
  const length = !m ? NA() : m < 1440 ? tr("codex.hours", { count: Math.round(m / 60 * 10) / 10 }) : tr("codex.days", { count: Math.round(m / 1440 * 10) / 10 });
  return w.limit ? `${w.limit} · ${length}` : length;
}

function until(t) {
  if (!t) return NA();
  const left = Math.max(0, t - Date.now() / 1000), d = Math.floor(left / 86400), hours = Math.floor(left % 86400 / 3600), min = Math.floor(left % 3600 / 60);
  return d ? tr("codex.in_days", { days: d, hours }) : hours ? tr("codex.in_hours", { hours, min }) : tr("codex.in_minutes", { min });
}

/** Najciaśniejsze okno: to ono pierwsze zablokuje pracę. */
export function tightest(usage) {
  return usage?.windows.filter((w) => w.left !== null).sort((a, b) => a.left - b.left)[0] ?? null;
}

export function usageBadge(el, usage) {
  const w = tightest(usage), stale = usage?.updated && Date.now() / 1000 - usage.updated > 900;
  el.className = `usage-badge level-${!usage?.available || stale ? "gray" : usage.level}`;
  el.replaceChildren(h("span.dot"), h("span", w ? tr("codex.left", { value: Math.round(w.left) }) : NA()));
  el.title = usage?.available ? usage.windows.map((x) => `${windowName(x)}: ${tr("codex.left", { value: x.left === null ? NA() : Math.round(x.left) })}`).join("\n") : tr("codex.no_limits");
  el.setAttribute("aria-label", `${tr("codex.limits")}: ${w ? Math.round(w.left) + "%" : NA()}`);
}

/** @param session `tokens` otwartej rozmowy (kontekst i licznik to co innego niż limit konta) */
export function openUsage(getUsage, session) {
  const d = dialog(tr("codex.limits"));
  const pair = (label, value) => h("div.pair", h("span", label), h("b", value));
  const draw = (u) => {
    const tokens = session?.() ?? null, total = tokens?.total ?? {};
    const count = (v) => v === null || v === undefined ? NA() : number(v);
    const credits = u.credits ? u.credits.unlimited ? tr("codex.unlimited") : u.credits.balance ?? NA() : NA();
    d.body.replaceChildren(...[
      h("h3", tr("codex.account_limit")),
      !u.available && h("p.muted", u.problem === "no_subscription" ? tr("codex.no_subscription") : u.problem || tr("codex.no_limits")),
      ...u.windows.map((w) => h("div.limit", { class: `level-${w.used === null ? "gray" : w.used >= 90 ? "red" : w.used >= 75 ? "orange" : w.used >= 50 ? "yellow" : "green"}` },
        h("div.pair", h("span", windowName(w)), h("b", tr("codex.used_left", { used: percent(w.used), left: percent(w.left) }))),
        h("div.meter", h("span", { style: { width: `${Math.min(100, w.used ?? 0)}%` } })),
        h("small", tr("codex.resets", { when: w.resets ? `${clock(w.resets)} (${until(w.resets)})` : NA() })))),
      u.reached && h("p.problem", tr("codex.reached", { reason: u.reached })),
      pair(tr("codex.plan"), u.plan || NA()),
      pair(tr("codex.allowed"), u.allowed === null ? NA() : u.allowed ? tr("codex.yes") : tr("codex.no")),
      pair(tr("codex.credits"), credits),
      u.spend && pair(tr("codex.spend"), `${u.spend.used} / ${u.spend.limit} ${u.spend.unit ?? ""}`),
      h("h3", tr("codex.session")),
      pair(tr("codex.context"), tokens?.context_used != null && tokens.context_window ? `${number(tokens.context_used)} / ${number(tokens.context_window)} (${Math.round(tokens.context_used / tokens.context_window * 100)}%)` : NA()),
      pair(tr("codex.tokens_in"), count(total.inputTokens)), pair(tr("codex.tokens_cached"), count(total.cachedInputTokens)),
      pair(tr("codex.tokens_out"), count(total.outputTokens)), pair(tr("codex.tokens_reasoning"), count(total.reasoningOutputTokens)),
      h("div.actions", h("small.grow", tr("codex.updated", { when: u.updated ? clock(u.updated) : NA() })),
        h("button.button", { type: "button", onclick: act(async () => draw(await call("codex.usage", { force: true }))) }, tr("codex.refresh")))].filter(Boolean)); // replaceChildren wypisałby „false” jako tekst
  };
  draw(getUsage());
  act(async () => draw(await call("codex.usage")))();
}
