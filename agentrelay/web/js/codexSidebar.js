// Lewy panel Codexa: historia jak w Claude, do tego zadania Workera i import sesji z Codex CLI.
import { tr } from "./i18n.js";
import { act, h, icon } from "./dom.js";
import { Sidebar } from "./sidebar.js";
import { taskRow } from "./codexTasks.js";
import { emit } from "./rpc.js";

export class CodexSidebar extends Sidebar {
  bottom() {
    return h("button.ghost", { type: "button", title: tr("codex.import"), "aria-label": tr("codex.import"), onclick: () => emit("codex-import") }, icon("download"));
  }

  meta(c) { return c.mode === "workshop" ? [h("span", "Workshop")] : []; }

  /** W widoku projektu widać tylko jego zadania. */
  extra(project) {
    const tasks = (this.tasks ?? []).filter((t) => !project || t.project === project.id);
    const live = tasks.filter((t) => ["running", "approval"].includes(t.status));
    const from = tasks.filter((t) => t.source === "claude" && !live.includes(t)).slice(0, 15);
    const mine = tasks.filter((t) => t.source !== "claude" && !live.includes(t)).slice(0, 10);
    const group = (label, rows) => rows.length ? h("section", h("h3", label), rows.map((t) => taskRow(t, act(() => emit("codex-task", t.id)), this.task === t.id))) : null;
    return [group(tr("codex.active_sessions"), live), group(tr("codex.from_claude_list"), from), group(tr("codex.my_tasks"), mine)].filter(Boolean);
  }

  async draw() {
    await super.draw();
    if (this.task) for (const el of this.list.querySelectorAll(".row-wrap.current")) el.classList.remove("current");
  }
}
