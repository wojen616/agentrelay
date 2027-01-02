// Prawy panel Codexa: te same sekcje co w Claude; inne są ustawienia rozmowy i liczniki.
import { tr } from "./i18n.js";
import { act, h } from "./dom.js";
import { Context, select } from "./context.js";
import { tightest, openUsage, windowName } from "./codexUsage.js";
import { on } from "./rpc.js";
import { params, setting, state } from "./state.js";

export class CodexContext extends Context {
  constructor(composer) {
    super();
    this.composer = composer;
    for (const e of ["codex-changed"]) on(e, () => this.visible && !this.el.contains(document.activeElement) && this.draw());
  }

  chatSection() {
    const info = state.modelInfo(), cwd = state.conversation?.cwd;
    const effort = params().effort ?? "";
    return h("section", h("h3", tr("chat.label")), this.modelFields(),
      info.efforts.length ? this.field(tr("ctx.effort"), select(effort, [["", tr("ctx.default_effort", { name: setting("codex.effort") || info.default_effort || tr("codex.default") })],
        ...info.efforts.map((e) => [e, e])], act((v) => this.setParam("effort", v)))) : null,
      this.instructions(),
      h("div.field", h("span", tr("codex.folder")), h("small.folder-path", cwd || tr("codex.default_folder")),
        h("span.inline", h("button.button.small", { type: "button", onclick: act(() => this.composer.pickFolder()) }, tr("project.choose_folder")),
          cwd ? h("button.button.small", { type: "button", onclick: act(() => this.composer.pickFolder(true)) }, tr("set.restore_defaults")) : null)));
  }

  usageSection() {
    const tokens = state.conversation?.tokens, usage = state.codex?.usage, window = tightest(usage);
    return h("section", h("h3", tr("ctx.usage")), this.tokenRows(), this.windowMeter(tokens?.context_used, tokens?.context_window),
      window ? this.row(windowName(window), tr("codex.left", { value: Math.round(window.left) })) : null,
      usage ? h("button.button.small", { type: "button", onclick: () => openUsage(() => state.codex.usage, () => state.conversation?.tokens) }, tr("codex.limits")) : null);
  }
}
