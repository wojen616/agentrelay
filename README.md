# AgentRelay

English | [Polski](README.pl.md)

**Your AI Agent Command Center.** A desktop command center for AI agents, with an overlay you can open on top of any window. Hand a task to one agent, keep talking to another, and get the result delivered back into the conversation. Built for SteamOS and KDE Plasma 6 on Wayland. Formerly *Claude Overlay*.

- **Consultant chat** with history, projects, folders, side threads, attachments and screenshots; **overlay** (`Ctrl+Space`) and mini mode.
- **Background tasks**: queued, monitored, cancellable, restartable. Results arrive by themselves with previews of images, files and diffs.
- **Interchangeable providers and roles**: Claude and Codex can each be consultant, worker, reviewer, planner, auditor and so on.
- **Task Center**, notifications, second opinion, model comparison, cross-review and handoff.

The interface is available in English and Polish and follows the system language. Set `AGENTRELAY_LANG=pl` or `en` to override.

This project is not affiliated with or endorsed by Anthropic or OpenAI.

## Requirements

- x86_64 Linux with KDE Plasma 6. Developed and tested on SteamOS; other distributions should work but have not been tested.
- About 2 GB of free disk space during installation (about 850 MB afterwards).
- At least one of: [Claude Code](https://code.claude.com/docs) signed in with a paid plan, an Anthropic API key (chat only, no background tasks), or OpenAI Codex CLI (`codex login`).

## Installation and update

```bash
git clone https://github.com/wojen616/agentrelay.git
cd agentrelay
packaging/install.sh --desktop     # update later: git pull && packaging/install.sh
```

| Option | Effect |
|---|---|
| `--desktop` | adds an icon to the desktop |
| `--autostart` | starts the app with Desktop Mode, hidden in the tray |
| `--steam` | adds the app to your Steam library (Steam must be running) |
| `--no-start` | does not start the app after installation |
| `--no-restart` | replaces the files but leaves a running app alone |

No `sudo`, no changes to the system partition. The installer downloads its own Python and libraries and verifies checksums.

| What | Where (XDG variables are respected) |
|---|---|
| Program | `~/.local/opt/agentrelay` |
| Command | `~/.local/bin/agentrelay` |
| Chats, attachments, task results, backups | `~/.local/share/agentrelay` |
| Settings | `~/.config/agentrelay/settings.json` |
| Cache | `~/.cache/agentrelay` |
| Log (no chat content or keys), Git worktrees | `~/.local/state/agentrelay` |

## Migrating from Claude Overlay

Run `packaging/install.sh`. It closes the old app, copies settings, chats, projects, attachments, shortcuts and backups to the new locations, verifies the copy (database integrity, row counts, file checksums) and only then switches over. It can be interrupted and run again without duplicating anything. If the check fails, installation stops and the old app keeps working.

- The old data is only read, never deleted. A backup is kept in `~/.config/agentrelay/backups/`.
- The API key is not copied; AgentRelay reads the existing keyring entry. Claude Code and Codex credentials are never touched.
- Keep `~/.local/state/claude-overlay` while it holds unapplied task changes.
- The old program files stay. Remove them with `packaging/uninstall.sh --legacy` (keeps old chats and settings).
- A custom data folder set in the old settings is copied too (next to it, as `agentrelay` or `<name>-agentrelay`); the old one is never opened for writing.
- `--no-restart` with the old app running skips the migration; run the installer again without it.

## Providers

**Claude plan**: install Claude Code, run `claude`, type `/login`. AgentRelay runs the unmodified program and never sees your tokens. This is meant for personal use with your own account; see the [legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance).

**Anthropic API key**: paste it in **Settings → Providers**. Billed per token, stored in the system keyring. Conversation only.

**Codex**: install the CLI and run `codex login`. AgentRelay talks to `codex app-server` and never reads its credentials.

**Settings → Providers** shows what each one can actually do (chat, background tasks, modes, sandbox, reasoning effort, usage limits). Buttons for things a provider cannot do are not offered.

## Codex window

`Ctrl+Alt+Space`, the header button or `agentrelay --codex` opens a separate Codex window with the same components as the main one (shared projects, its own history), Chat and Prompt Workshop, and an "Ask Codex" panel above the message box. Every ` ```prompt ` block can be inserted into the consultant's message box, sent to a chosen chat, or copied. It can import Codex CLI sessions.

Text you send to Codex, and the files it reads, go to OpenAI.

## Roles and profiles

Roles: consultant, worker, reviewer, planner, auditor, debugger, prompt writer, summarizer, plus your own. For each you can pick a provider, model, effort and instructions in **Settings → Models & Roles**, globally or per project. "Automatic" takes a ready provider. The bar above the chat switches consultant, worker and reviewer, and swaps consultant with worker. Save the whole setup as a profile and switch back later. Each role remembers the model and effort chosen for each provider. Role and default changes apply to new chats and tasks: an existing chat keeps its model until you change it next to the message box, and a running task is never changed.

A conversation can move between Claude and Codex: AgentRelay keeps its own history and passes it on. Very long histories are sent as a digest of the oldest turns plus the recent ones, within `context.budget` (about 60,000 tokens by default).

## Modes and permissions

**Chat** (no tools), **Read** (read files), **Test** (run commands, no edits), **Write** (change files). They are enforced by the tools and sandbox given to the provider, not by prompt text, and switching the model or handing a task over never widens them, and “allow in this chat” ends when the provider or mode changes. In Read and Test modes Codex cannot even ask to leave its sandbox. Claude has no command sandbox, so each command in a Claude task asks for your approval; Codex runs inside its sandbox (no network, no writes outside the task folder except `/tmp`). With Codex, Test mode never works on the original: tasks and chats get a copy (a Git worktree), so a chat in this mode needs a repository. Automatic fallback never moves a non-read task from a sandboxed provider to one without a sandbox. In Test mode, Claude asks before every command. The Test copy is a private clone, so uncommitted files never reach your repository's object store. If switching the model would make the default mode grant more than before, the chat keeps the previous level until you pick a higher one.

A worker receives the text you approved: project instructions and results added later are not included (except results of tasks it waits for). A chat cannot move to another project while a reply is running, waiting to resume or has queued messages. After restoring a backup, queued tasks stay paused until you resume them.

## Background tasks

Start one with **+ Task** next to the message box, from **Task Center**, or ask the consultant. The number of parallel tasks is set in **Settings → Tasks** (2 by default). Writing tasks work in a separate Git worktree until you review the diff and apply it; the app never commits. A worktree starts from the last commit.

A task can be queued, held, starting, running, waiting for your answer or approval, waiting for a limit, completed, failed, cancelled, blocked, interrupted or disconnected. A finished task is also rated: success, partial, failed or unknown. There are no made-up progress bars: you see elapsed time, the last confirmed step and the log.

You can cancel (including child processes), retry, send further instructions, hand over to another provider (after you confirm who will work, in which mode, and which unapplied changes it takes over), ask for a review and send the findings back for fixing, ask for a second opinion, or compare models with a summary at the end. Handover chains are limited to 4. Automatic fallback to another provider on a limit is off until you choose one.

In a project, work the consultant hands off (a `<watek>` marker) goes to the task queue as a background Worker task. Work that needs more than the chat's mode allows (including a chat without file access) waits for your approval. It stays an ordinary thread if you choose so in **Settings → Tasks → Consultant delegations in projects**, turn delegation off, no provider can run background tasks, or writing or testing targets a folder without Git.

**Resume** continues the provider's saved session, **Retry** starts a new one on the preserved changes, and **Start over** discards them after confirmation. Files from earlier attempts are kept. The consultant cannot rerun or recreate work you rejected or cancelled without your consent, and until you give it the previous result stays as it was. It sees and manages only its project's tasks, or its chat's tasks outside projects; a list of the others (without results) needs your consent.

Tasks belong to the app, not to the window: closing or hiding it does not stop them. Quitting or a crash does stop them; after restart they show as interrupted with their last confirmed state and can be resumed or retried.

## Results

The result appears in the conversation that ordered the task, once, even if you were elsewhere or the app was restarted. Images get a thumbnail and a large preview, documents and reports are shown as formatted text, write tasks list changed files and the diff. Only files that really exist, were changed during the task and lie in its folder are shown (copies up to 50 MB are kept; backups and export do not include them). Actions on a card: details, discuss, fix, send for review, open, open folder, retry, cancel.

Claude (plan) can query and manage tasks with its own tools. Codex and the API get a snapshot of the real task state with your message and propose actions as buttons that you click. Looking at task status never calls a model.

**Notifications** (in the app and system ones) cover completion, errors, approvals, questions, limits, crashes and new files; each type can be muted in **Settings → Notifications**. Clicking opens the task.

## Threads

A thread is a side chat next to the main one. Open one with **Reply in thread** in a message menu or **New thread** in the thread column. The threads button in the header shows and hides that column; in a narrow window it overlaps the chat.

- Each chat remembers its thread: after switching chats the panel shows the one last open there, or the running or newest one if you never picked any. One you closed stays closed. In a narrow window, the overlay and the Codex workshop a closed panel does not open by itself, so it does not cover the chat. This lasts until the app is closed.
- Claude knows the main chat up to the point where the thread was opened. Nothing from a thread you opened yourself goes back.
- Main chat and thread can generate at the same time. Both can change files, so avoid giving them the same ones.
- A thread closes itself and moves to **Done** when Claude finishes. **Reopen** brings it back.
- A thread that needs you (a question, permission, an error, an interruption or the plan limit) stays open, is highlighted in the column and puts an orange dot on the threads button.
- The switch above the column picks **Current project** (threads of the open chat) or **All**: threads of every chat and project, most recently active first, labelled with the project name. A thread you pick opens together with its chat. The choice is remembered, separately for the Claude and Codex windows.
- When a thread you are not looking at finishes, fails or needs you, you also get a notification.

### Activity marks

Chats in the list show what is going on in them, including their threads and the Worker tasks Claude delegated from them: a spinning ring (working), a green dot (new reply you have not seen), an orange **?** (waiting for your answer or permission), a red **!** (error) or a grey ring (queued or waiting for the plan limit). A number appears when more than one thread is in that state. The same marks appear on threads, on projects and closed folders, in the overlay's **⋯** menu, and as a small badge on the history button when another chat needs attention or is working. A failed main chat keeps its mark until you open it from the list or send something new.

Chats that are working or waiting for you move to a collapsible **Active** group at the top of the list, whatever their age: waiting ones first, then working ones, each by latest activity. They go back to their date group when the work ends. The target chat list on prompt cards groups them the same way.

## When the limit runs out

A reply that hits your plan limit waits until the limit resets and then resumes by itself where it stopped. Below it you can **cancel** that or **resume right away**; a new message in the same chat also replaces the waiting work. The waiting state is stored in the database, so it survives closing the overlay and powering off the device. Work only resumes while the overlay is running (autostart, off by default, takes care of that after a reboot). Permissions work as usual: a request waits for you, and an automatically resumed reply takes no screenshots.

## Queue and interjections

You can keep typing while Claude is still answering:

- **Enter** (queue): the message is sent when the reply finishes. Queued messages can be edited or removed.
- **Ctrl+Enter** or the **Interject** button: the agent receives the text while it works and carries on. Text only.
- **FORCE** (the same button, red until the agent has taken the interjection into account): stops the current reply or command and deals with the interjection at once, in the same session. History and changes made so far stay, and the text is not sent twice. While the button is red, send another interjection with Ctrl+Enter. Instructions to Worker tasks work the same way.

When an agent reads a plain interjection: Claude (plan) after the current tool, or only after the reply ends if it is just writing; Codex after about a second while writing, or after the current command finishes. Claude through the paid API accepts nothing mid-reply: the interjection waits for the end, and FORCE stops the reply and sends it at once. An interrupted command may be unfinished, so the agent may check it and run it again.

After a stop or an error the queue waits for you. It is not kept after the app quits.

## Plan usage

For plan models, the ring next to the model button shows how much of the current 5-hour session is used. Click it, or open **Settings → Providers**, to see the session and weekly limits, their reset times and extra usage. It reads the same data as `/usage` in Claude Code and costs no tokens. Anthropic reports percentages, not token counts.

## Shortcuts

| Shortcut | Action | Works |
|---|---|---|
| `Ctrl+Space` | show or hide the overlay | everywhere |
| `Ctrl+Shift+Space` | new chat | everywhere |
| `Ctrl+Shift+S` | screenshot: select an area, or press Enter for the whole screen | everywhere |
| `Ctrl+Alt+S` | show Claude the screen: the screenshot goes straight into your message | everywhere |
| `Ctrl+Alt+Space` | show or hide the Codex window (only when Codex is available) | everywhere |
| `Ctrl+Shift+V` | add clipboard contents | in the app |
| `Ctrl+Shift+F` | search history | in the app |
| `Enter` or `Ctrl+Enter` | send | in the app |
| `Escape` | hide the overlay | in the app |

Change them in **Settings → Shortcuts**, which also reports conflicts with other programs.

From a terminal or your own key binding: `agentrelay --toggle | --mini | --new | --screenshot | --look | --codex | --full | --quit`.

## Letting Claude see the screen

- **Ask in plain words.** Claude requests a screenshot, the app takes it, and Claude answers. You can turn this off in **Settings → Providers**.
- **Eye icon** next to the text box: attaches a fresh screenshot to every new message until you turn it off or quit the app.
- **`Ctrl+Alt+S`**: takes a screenshot and opens the overlay with it attached. It used to be `Ctrl+Alt+Space`, which now opens Codex.

These are single pictures, not a live view, and Claude cannot click anything. The overlay hides while the picture is taken, but everything else on the screen is captured, including game chat and notifications. The screenshot is sent to Anthropic and stays in your chat history.

## Code review

When Claude finishes work that touched files, the reply gets a **Code review** button. The provider assigned to the Reviewer role does the review (automatic: one other than Claude, or Claude if there is none). Nothing runs until you press it. The reviewer works read-only with no approvals, so it cannot change your project. The report appears under the reply, grouped by priority, and stays in the chat. Tick the findings you want fixed and press **Have Claude fix them**, then run the review again.

The chat list shows where each review stands (requested, running, OK, number of findings, failed, fixing, to be re-checked, cancelled), also for chats you are not looking at. Unread results are highlighted until you see the report, clicking a mark opens it, and the filter above the list narrows it to running, unread or needs-you chats.

**Thread memory.** Codex in Ask Codex and Prompt Workshop knows what was ordered from Claude in this thread, what came out of it, the review findings and your decisions, so it does not order finished work again. The ⓘ button shows this memory and clears it. It is sent to OpenAI together with your messages.

**Links.** Web and mail addresses and existing file paths in any chat, report or log are clickable and open in your system's default apps; `src/main.ts:125:8` opens the editor at that place. Programs are never run this way: the app shows their folder instead. Right-click copies the address or path.

To tell Claude's changes apart from your own, the app copies the project files into its own data folder before and after each turn with file access (your repository is not written to). This is not possible for your home folder, very large folders, or work done while Codex was off; the report then says so. The chat and the changes are sent to OpenAI.

## Adding a provider

Implement `Adapter` (`agentrelay/providers/adapter.py`): `id`, `name`, `color`, `capabilities()`, `status()`, `models()`, `refresh()` and, for background tasks, `execute(job) -> Outcome`; for the chat also `provider()` returning a provider from `providers/base.py` (`stream`, `models`, `close`; models are named `provider:model`). Register it in `agentrelay/app.py`. Roles, Task Center, cards and settings pick it up from its capabilities. `tests/fakes.py` is a minimal example.

## SteamOS and Game Mode

Use Desktop Mode. In Game Mode the app runs as a normal full-screen window without the overlay or global shortcuts. Dedicated controller and touch support was removed in this version.

## Uninstalling

```bash
packaging/uninstall.sh             # remove the app, keep chats and settings
packaging/uninstall.sh --purge     # also delete chats, settings and the API key
packaging/uninstall.sh --legacy    # remove only the old Claude Overlay program files
```

`--purge` also removes unapplied worktrees; run `git worktree prune` in projects that had them.

## Diagnostics and troubleshooting

- **Settings → Diagnostics** and `~/.local/state/agentrelay/agentrelay.log`; `agentrelay --verbose` from a terminal prints more.
- **A provider is unavailable**: Settings → Providers says why (not installed, not signed in). Queued tasks wait; you can assign them to another provider.
- **A task is "disconnected" or "interrupted"**: open it in Task Center, read the log, then retry or resume.
- **The shortcut does nothing**: Settings → Shortcuts shows whether it is active and what else uses it.
- **The overlay disappears behind a game**: press `Ctrl+Space`.
- **Migration failed**: the old app and data are untouched; the log names the file that did not match.

## Development

Python 3.13, PySide6 with Qt WebEngine, plain JavaScript without a build step. You need [uv](https://docs.astral.sh/uv/).

```bash
uv venv --python 3.13 .dev/venv
uv pip install --python .dev/venv/bin/python -r packaging/requirements.txt pytest
.dev/venv/bin/python -m agentrelay --verbose
tests/run_all.sh                   # needs KDE; runs in isolated KWin sessions
```

## License

No license has been chosen yet. Bundled third-party libraries keep their own licenses, listed in [`agentrelay/web/vendor/licenses`](agentrelay/web/vendor/licenses).
