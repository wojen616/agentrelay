# Claude Overlay

English | [Polski](README.pl.md)

An unofficial desktop client for Claude with an overlay you can open on top of any window, including full-screen games. Built for SteamOS Desktop Mode (KDE Plasma 6 on Wayland).

- **Overlay**: press `Ctrl+Space` anywhere to show or hide it. It remembers its position and size.
- **Claude can see your screen** when you ask, for example "look at my screen, what should I do here?".
- **Full window** with chat history, search, projects, folders and a context panel.
- **Mini mode**: just the text box and the latest answer. A new chat first asks whether to work in one of your projects or ask a quick question outside them. The project selector in the top bar switches between projects, creates a new one, or starts a separate chat without a project.
- **Attachments**: several images, PDFs, text and code files in one message, by paste, drag and drop, or screenshot.
- **Local history** in SQLite, with export, import and automatic backups.
- **Gamepad and touch** support.

The interface is available in English and Polish and follows the system language: Polish when the system is set to Polish, English otherwise. In Desktop Mode the language of the KDE session is used, in Game Mode the language of Steam. It is read at startup, so restart the app after changing it. Set `CLAUDE_OVERLAY_LANG=pl` or `en` to override.

This project is not affiliated with or endorsed by Anthropic.

## Requirements

- x86_64 Linux with KDE Plasma 6. Developed and tested on SteamOS; other distributions should work but have not been tested.
- About 2 GB of free disk space during installation (about 850 MB afterwards).
- One of:
  - [Claude Code](https://code.claude.com/docs), signed in to your own claude.ai account with a paid plan, or
  - an Anthropic API key.

## Installation

Switch to Desktop Mode, open a terminal (Konsole) and run:

```bash
git clone https://github.com/wojen616/claude_ui_steamos.git
cd claude_ui_steamos
packaging/install.sh --desktop
```

The app starts when the installer finishes. You can also open it from the application menu or run `~/.local/bin/claude-overlay`.

| Option | Effect |
|---|---|
| `--desktop` | adds an icon to the desktop |
| `--autostart` | starts the app with Desktop Mode, hidden in the tray |
| `--steam` | adds the app to your Steam library (Steam must be running) |
| `--no-start` | does not start the app after installation |
| `--no-restart` | replaces the files but leaves a running app alone; the new version applies after its next restart |

The installer does not use `sudo` and does not touch the SteamOS system partition, so system updates do not remove the app. It downloads its own Python and libraries (about 250 MB) and verifies their checksums.

| What | Where |
|---|---|
| Program | `~/.local/opt/claude-overlay` |
| Command | `~/.local/bin/claude-overlay` |
| Chats, attachments, backups | `~/.local/share/claude-overlay` |
| Settings | `~/.config/claude-overlay/settings.json` |
| Log (no chat content or keys) | `~/.local/state/claude-overlay/claude-overlay.log` |

## Connecting to Claude

### Option 1: your Claude plan, through Claude Code

1. Install [Claude Code](https://code.claude.com/docs).
2. Run `claude` in a terminal, type `/login` and sign in.
3. Start Claude Overlay. It detects Claude Code by itself. If it was already running, choose **Settings → Claude → Check again**.

The app runs the unmodified `claude` program on your computer and never sees your password or tokens. By default Claude Code runs without tools here, so it cannot read your files or run commands. You can turn that on in Settings → Access: either Claude asks in the chat before changing files and before most commands, or it has full access without asking. File contents it reads are sent to Anthropic. Chats count towards the same usage limits as claude.ai and Claude Code.

**This option is meant for personal use with your own account.** Anthropic does not allow third-party apps to offer claude.ai login or to route requests through plan credentials on behalf of their users, and its rules do not say outright whether private use like this is fine. Read the [Claude Code legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance) and decide for yourself. If in doubt, use an API key.

### Option 2: API key

1. Create a key in the [Claude Console](https://platform.claude.com/settings/keys).
2. Paste it in **Settings → Claude → Save and check**.

API usage is billed separately, per token. The key is stored in the system keyring (KWallet or another Secret Service), never in a plain file. If no keyring is available, the key is kept only until you close the app.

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

## Tasks in projects

In a project the main chat is for talking and handing out work. Claude sends each task to its own thread (up to 5 per reply, running in parallel) while you keep typing. When a thread finishes, a short result with an **Open thread** button is added to the main chat. Permission requests appear in the thread and the notification takes you there. A stopped or failed thread sends no result. When Claude requests a new task from inside a thread, it opens as another thread of the main chat, with a note there saying where it came from. A thread opened that way cannot request further ones until you write in it.

Each thread is a separate session, so project tasks use up your plan limit faster.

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

For plan models, the ring next to the model button shows how much of the current 5-hour session is used. Click it, or open **Settings → Usage**, to see the session and weekly limits, their reset times and extra usage. It reads the same data as `/usage` in Claude Code and costs no tokens. Anthropic reports percentages, not token counts.

## Codex (optional)

If OpenAI Codex CLI is installed and signed in (`codex login`), the app adds a second, independent assistant. Nothing is installed for you, no extra API key is needed, and everything can be turned off in **Settings → Codex**. The app never reads Codex credentials; it talks to `codex app-server`.

- **Its own window** (`Ctrl+Alt+Space`, the header button, or `claude-overlay --codex`): it works like the Claude window: projects (shared by both), folders, pins, favorites, archive, search, export, reply variants, side threads, queue and interjections, context panel; chat history is separate. It also imports Codex sessions, sets a working folder per chat, and takes images and text files (not PDF). Codex has no reply-length limit setting. Chats and threads have no tools: file work belongs to Worker. Dock it to the full window or keep it separate.
- **Chat** and **Prompt Workshop** cannot change files or run commands. The workshop turns a conversation into a prompt for Claude; sending it only fills Claude's message box unless you choose to run it.
- **Ask Codex panel**: a collapsible panel above Claude's message box, with its own consultation for each Claude chat (chat or workshop mode, screenshots, pasting, files). Collapsing it stops nothing; the bar shows a reply in progress or an unread one.
- **Handing a prompt to Claude**: every ` ```prompt ` block in a Codex reply (panel or window) gets **Insert** (into Claude's message box, never sends), **Send** (to the chat you pick, keeping that chat's settings) and **Copy**. The screenshots and files you gave Codex for this task go along as real attachments; you can preview, untick or remove each one. After a prompt is sent, earlier files are left unticked for later prompts in the same consultation. **New task** starts a separate consultation.
- **Worker**: tasks run in separate sessions, read-only, with tests, or with file changes. File changes are made in a separate Git worktree, outside your project, until you review the diff and apply it. The app never commits. If you ask for file, terminal or Git work in Chat, Codex offers to switch; on approval the message, attachments, folder and chat context move to the Worker editor and you send it yourself.
  - **One conversation, any mode**: switch between Chat, Prompt Workshop and Worker as often as you like. A Worker task stays in the chat as a card with its live state, permissions and instruction field, and the message box stays usable while it runs and after it ends. When it finishes, the report (changed files, tests, problems) becomes part of the chat, so Chat can discuss it and the next task knows what was agreed and done; in long chats older messages are shortened. Nothing switches back by itself.
  - **Follow-ups build on each other**: tasks from one chat run one after another. A new one continues from the unapplied changes of the previous one (so you review and apply them together), or from the files you already applied but have not committed.
  - **Permission prompts** have three answers: allow once, allow everything in this chat, or reject. Full access covers every later request of that one task (commands, file changes, extra permissions, MCP tools, merging its changes), shows a shield marker and can be revoked at any time. It is kept until you quit the app; retrying a task asks again. An approved command may run outside the sandbox, so grant full access only to tasks you trust. Codex's own configuration is not changed.
  - **Interrupt**: the task view has a message field. Instructions go into the running turn without restarting it; whatever Codex does not accept in time is sent as a follow-up turn in the same session. Each instruction shows whether it was passed on. Stopping the task is a separate button.
- **Claude can delegate** (plan models only): it gets tools to hand work to Codex and collect the result. With the default semi-automatic autonomy, read-only tasks start on their own and anything that runs tests or changes files waits for your approval.
- **Limits**: the window and the Claude header show what Codex reports (windows, reset times, plan, credits). Missing values show as N/A.

Things to know:

- Codex's sandbox blocks network access and writes outside the task folder, **except `/tmp`**, which Codex leaves writable.
- A worktree starts from the last commit, so the task does not see your uncommitted changes. It is told which files those are.
- Text you send to Codex, and the files it reads, go to OpenAI. The delegation form shows the exact text beforehand.
- Sessions created here appear in Codex's own history (`codex resume`).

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

From a terminal or your own key binding: `claude-overlay --toggle | --mini | --new | --screenshot | --look | --codex | --full | --quit`.

## Letting Claude see the screen

- **Ask in plain words.** Claude requests a screenshot, the app takes it, and Claude answers. You can turn this off in **Settings → Claude**.
- **Eye icon** next to the text box: attaches a fresh screenshot to every new message until you turn it off or quit the app.
- **`Ctrl+Alt+S`**: takes a screenshot and opens the overlay with it attached. It used to be `Ctrl+Alt+Space`, which now opens Codex.

These are single pictures, not a live view, and Claude cannot click anything. The overlay hides while the picture is taken, but everything else on the screen is captured, including game chat and notifications. The screenshot is sent to Anthropic and stays in your chat history.

## Code review by Codex

When Claude finishes work that touched files, the reply gets a **Review with Codex** button (only if the Codex module is on and Codex is installed). Nothing runs until you press it. Codex works in a read-only sandbox with no network and no approvals, so it cannot change your project. The report appears under the reply, grouped by priority, and stays in the chat. Tick the findings you want fixed and press **Have Claude fix them**, then run the review again.

The chat list shows where each review stands (requested, running, OK, number of findings, failed, fixing, to be re-checked, cancelled), also for chats you are not looking at. Unread results are highlighted until you see the report, clicking a mark opens it, and the filter above the list narrows it to running, unread or needs-you chats.

**Thread memory.** Codex in Ask Codex and Prompt Workshop knows what was ordered from Claude in this thread, what came out of it, the review findings and your decisions, so it does not order finished work again. The ⓘ button shows this memory and clears it. It is sent to OpenAI together with your messages.

**Links.** Web and mail addresses and existing file paths in any chat, report or log are clickable and open in your system's default apps; `src/main.ts:125:8` opens the editor at that place. Programs are never run this way: the app shows their folder instead. Right-click copies the address or path.

To tell Claude's changes apart from your own, the app copies the project files into its own data folder before and after each turn with file access (your repository is not written to). This is not possible for your home folder, very large folders, or work done while Codex was off; the report then says so. The chat and the changes are sent to OpenAI.

## Steam and gamepads

- **Add to Steam**: use `install.sh --steam`, or in Steam choose Games → Add a Non-Steam Game → Claude Overlay.
- **Gamepad**: start the app from Steam with a "Gamepad" layout. A confirms, B goes back, X jumps to the text box, Y opens the on-screen keyboard, Start sends, LB/RB switch chats, and LT/RT and the right stick scroll. You can remap the buttons in **Settings → Controller**.
- **Game Mode**: the app runs as a normal full-screen window. The overlay is not available there, because gamescope does not give apps global shortcuts or window layers.

## Updating and uninstalling

```bash
git pull && packaging/install.sh   # update; chats and settings are kept
packaging/uninstall.sh             # remove the app, keep chats and settings
packaging/uninstall.sh --purge     # also delete chats, settings and the API key
```

`--purge` also removes unapplied Codex worktrees; run `git worktree prune` in projects that had them, and delete leftover `codex/task-*` branches if you do not need them.

## Troubleshooting

- **The shortcut does nothing**: Settings → Shortcuts shows whether it is active and what else uses it.
- **The overlay disappears behind a game**: this happens when you click the game. Press `Ctrl+Space` to bring it back.
- **"Claude Code is not signed in"**: run `claude` in a terminal and type `/login`.
- **The API key is gone after a restart**: the keyring was locked. Unlock KWallet and save the key again.
- **Anything else**: see Settings → Diagnostics and the log file.

## Project status

Not yet tested: the paid Anthropic API with a real key (only a local stand-in server), a physical Steam Deck, gamepad or touchscreen (simulated only), the Steam on-screen keyboard, the "Add to Steam" feature, real Game Mode, and Codex with a real gamepad, touchscreen or second physical monitor.

Details, in Polish: [feature status](docs/STATUS.md) and [architecture](docs/ARCHITEKTURA.md).

## Development

Python 3.13, PySide6 with Qt WebEngine, and a plain JavaScript frontend with no build step. You need [uv](https://docs.astral.sh/uv/).

```bash
uv venv --python 3.13 .dev/venv
uv pip install --python .dev/venv/bin/python -r packaging/requirements.txt pytest
.dev/venv/bin/python -m claude_overlay --verbose
tests/run_all.sh                   # needs KDE; runs in isolated KWin sessions
```

## License

No license has been chosen yet. Bundled third-party libraries keep their own licenses, listed in [`claude_overlay/web/vendor/licenses`](claude_overlay/web/vendor/licenses).
