<p align="center"><img src="docs/icon.png" width="128" alt="promptsill icon"></p>

<h1 align="center">promptsill</h1>

<p align="center">A status line for <a href="https://code.claude.com">Claude Code</a> that knows about your dev machine, not just your session.</p>

<a href="docs/preview-en.png"><img src="docs/preview-en.svg" alt="promptsill status line in four situations. An ordinary hour: context with token counts, limit pace, cache timer, an approved pull request. A web project: Remote Control, a session waiting for you, a dev server, a port held by another folder, the wrong node version. An Android build on a busy Mac: Claude's todo progress and running tool, a rebase with conflicts, memory, swap, Gradle and Kotlin daemons, the emulator. Back from a break: a proxy, an expired cache, a newer Claude Code installed, a guard badge, overheating, low battery, low disk, a large session file"></a>

```text
Opus high · context ██▏   42% 84k/200k · 5h ███▏  63% +23%, runs out at 15:10, resets at 17:00 · week 35%, resets Sun 14:00 · cache 44s
checkout-redesign ↑2 ±3 · approved · memory 9.4/16 GB
```

## What it shows that others don't

The second line is about the project you're in and the machine it runs on. Apart from the branch and, on macOS, memory, each part appears only when it has something to say:

- **Git branch** with commits ahead and behind, `not pushed` and the number of changed files. It's clickable: it opens the pull request when one is open, otherwise the branch page. Next to it, `approved` or `changes requested` once the pull request has a review, and `worktree` when the session runs in a linked git worktree.
- **Unfinished git operations.** `rebasing 3/7, conflicts 2` in the middle of a rebase, and likewise `merging`, `cherry-picking`, `reverting` or `bisecting`. During a rebase the branch shows its own name instead of `(detached)`.
- **Your dev servers.** `vite :5173` when this project's server is running, clickable to open it in the browser.
- **Busy ports.** `:3000 taken: api` when the port your project needs is held by another folder's server.
- **Node version.** `node 20, need 22 (.nvmrc)` when the active `node` doesn't match `.nvmrc`, `.node-version` or `engines`.
- **Memory** on macOS. Used and total memory, plus swap once it reaches 0.5 GB. Yellow under 2 GB free or over 3 GB of swap, red under 1 GB free or over 6 GB of swap.
- **Gradle and Kotlin daemons**, counted separately, with the RAM they hold together: `Gradle 2 + Kotlin 1 (1.9 GB)`. Shown in JVM and mobile projects, or anywhere when memory is tight or the daemons hold 1.5 GB or more.
- **iOS simulators and the Android emulator** in mobile projects, or anywhere when memory is tight, so you notice the ones you forgot to close.
- **A slowed-down Mac.** `CPU slowed to 70%` when macOS throttles the CPU, `overheating` on a thermal warning, `low power mode`, and `battery 15%` when the battery is at 20% or less and not charging. A build that suddenly takes twice as long usually has one of these behind it.
- **Low disk space.** `disk 12.0 GB free` once less than 15 GB is left on the home volume, red under 5 GB. Xcode's DerivedData, simulators and Gradle caches eat it quietly.
- **A huge session file**, from 50 MB up.

## The Claude part

The first line is about Claude Code itself.

- **Model, effort and fast mode.** `Opus xhigh fast`. On a narrow terminal only the model name stays.
- **Session name** from `--name`, `/rename` or Claude's own title, dimmed and cut on a word at 32 characters, so parallel sessions are easy to tell apart. `"session_name": false` in the config hides it.
- **Modes that differ from a plain session:** the vim mode (`NORMAL`, `INSERT`), `agent security-reviewer` when started with `--agent`, `style Explanatory` for a custom output style, and `thinking off`. `install` sets `hideVimModeIndicator`, so the vim mode isn't shown twice.
- **Context** as a bar with 1/8-cell precision, followed by the tokens in the window and its size: `42% 420k/1M`. With a 1M window the percentage alone hides how much room is left. The bar and the percentage show the share of the full window; the color follows how close auto-compact is, so `33% 332k/1M` is red when Claude Code compacts near 400k.
- Claude Code can report a separate weekly allowance for Fable. The status line shows it beside the overall weekly limit after Claude caches the account usage. Run `promptsill claude-limits` to read both cached percentages and reset times as JSON.
- **Limit pace.** For the 5-hour and weekly limits, promptsill compares how much you've used with how much of the window has passed. 60% in the first hour of five is a problem; 60% in the last hour is fine. Colors follow the pace, not the raw percentage. `+23%` means you're 23 points ahead of an even pace, and `runs out at 15:10` says when you'll hit the limit if you keep going like this.
- **Spend limit** behind a Claude gateway that sets one: `spend $12/$50`, or a percentage when the gateway doesn't report dollars. Colored by the same pace as the other limits when the gateway says whether the period is a day, a week or a month.
- **Prompt cache timer.** `cache 44s` shortly before the cache expires, and `cache expired (184k tokens)` after it has. The next message after expiry re-reads the whole conversation, here 184k tokens, which costs more of your limit; from 100k up it turns yellow. When the cache was rebuilt for another reason, promptsill says why for five minutes: `cache reset: tools changed`, `system prompt changed`, `model changed`, `history rewritten` or `server side`.
- **Remote Control.** `remote control` while the session is reachable from claude.ai or the Claude app, clickable to open it there. Claude Code doesn't pass this to status lines, so promptsill reads it from Claude Code's own session files in `~/.claude/sessions/`. That's an internal format; if a future version changes it, the label just stops appearing.
- **Proxy.** `proxy KZ` when the session's network goes through a proxy (`HTTPS_PROXY` or `ALL_PROXY` in the environment Claude Code runs with), red `proxy KZ down` when a proxy on this machine stops answering. The country comes from `PROMPTSILL_PROXY_LABEL`, which the tool that starts the proxy sets after checking the exit; promptsill itself makes no requests to find it out. Without the variable it just says `proxy`. A local proxy on the port named in `AGENTMEISTER_METER_PORT` is Agentmeister's traffic meter on a direct tab, not a proxy, and gets no label. `PROMPTSILL_PROXY_DETAIL` (say `vless 203.0.113.7`) and `PROMPTSILL_PROXY_URL` (an `http(s)://` or `file://` page about the exit) are optional. In a terminal that can click links the label links to that page and the detail stays off the line; in macOS Terminal, with `links` off or without a URL, the detail goes right after the label. When the label can change during a session, say the proxy switches subscriptions or a watcher shuts it down, point `PROMPTSILL_PROXY_FILE` at a JSON file such as `{"label": "SE", "detail": "hysteria2 198.51.100.4", "closed": false}`. promptsill reads it on every redraw; its `label` and `detail` replace the variables, a missing key keeps the variable's value, and `"closed": true` turns the part red: `proxy SE closed`. The path must be absolute. A missing or broken file is ignored and the variables apply.
- **Cache health.** `cache hits 72%, 2 misses` after five requests, once cache reads drop under 80% of the input or three requests have missed, yellow, red under 50%. A cache that keeps missing burns the limit with nothing else on screen.
- **What Claude is doing.** `todo 1/3: Running tests` while a TodoWrite list is open, and the tool call still waiting for its result, dimmed: `Bash: Run the test suite`, `Edit: app.py`, `github: create_pull_request`. promptsill reads the last 512 KB of the transcript for this.
- **A newer Claude Code.** `2.1.300 installed, restart` when `claude --version` is newer than the version the session runs. The check runs in the background once an hour, never while the line is drawn.
- **Lines and time.** `+156 −23` lines changed and how long the session has run, `2h 15m`. The first to go on a narrow terminal.
- **Your other sessions.** `kcalm waits for you` when another Claude Code session on this machine is stuck on a permission prompt or a question, and `authmeister done` for ten minutes after one finishes its turn. Three or more are counted: `3 sessions wait for you`. This also comes from `~/.claude/sessions/`.

When the terminal is narrow, the session name, finished sessions, the running tool and the lines and time go first. Then the other parts are shortened, and only after that are the least important dropped. The context, the 5-hour limit, any limit in yellow or red and the branch stay; an uncolored weekly or spend limit can be dropped. CJK characters and emoji count as two columns.

## Subagent rows

Claude Code lists running subagents below the prompt. `install` also sets `subagentStatusLine`, and promptsill draws those rows:

```text
Explore · Find config files · Sonnet 5.5 high · 1m · ▁▄█ 68k 34%
```

That is who, what it is doing, the model and effort, how long it has run, a sparkline of its last token counts and its share of its context window, colored like the main context bar. Finished tasks say `done`, `failed` or `stopped`. When the panel is narrow, the description is cut first. If another tool already owns `subagentStatusLine`, `install` leaves it alone.

## Install

### Homebrew (macOS, Linux)

```bash
brew install kopylovis/tap/promptsill
promptsill install
```

### Claude Code plugin

```text
/plugin marketplace add kopylovis/promptsill
/plugin install promptsill@promptsill
/promptsill:setup
```

The plugin keeps its copy of promptsill up to date on every session start. Run `/promptsill:setup uninstall` before you uninstall the plugin.

### By hand

```bash
mkdir -p ~/.local/bin
curl -fsSL https://raw.githubusercontent.com/kopylovis/promptsill/main/promptsill -o ~/.local/bin/promptsill
chmod +x ~/.local/bin/promptsill
promptsill install
```

promptsill is a single Python file with no dependencies. It needs `python3` 3.9 or newer, and uses `git`, `lsof`, `ps`, `node` and, on macOS, `vm_stat`, `sysctl` and `pmset` when they're available. The cache timer needs Claude Code 2.1.251 or newer; everything else works with older versions.

## Commands

```text
promptsill install [--force] [--lang en|ru]   add the statusLine to ~/.claude/settings.json
promptsill uninstall                          remove it, and bring back the one it replaced
promptsill preview [--lang en|ru] [--width N] render sample data for the current folder
promptsill subagents [--lang en|ru]           rows for the agent panel, set up by install
promptsill codex [watch] [--cwd DIR] [--session UUID]
                                              Codex session and project status, see below
promptsill codex install [--force]            set up the footer in Codex
promptsill badge set|clear|list ...           labels from hooks and scripts, see below
promptsill --version
```

`install` never replaces another status line unless you pass `--force`. When you do, the old one is saved and `uninstall` restores it. Before every change, `settings.json` is copied to `settings.json.promptsill-backup`. `CLAUDE_CONFIG_DIR` is respected, and `--settings FILE` points `install` and `uninstall` at another settings file.

## Codex

Run `promptsill codex install` to configure the footer in new Codex CLI sessions. It shows the model and effort,
context used, the five-hour and weekly limits when available, Git branch and input and output totals. The previous
promptsill default updates automatically. Use `/statusline` to customize the footer or `--force` to reset it.

Run `promptsill codex watch` in a terminal pane for a two-line view that refreshes every three seconds. It uses
the same project and machine details as the Claude Code status line. When Codex reports the data, the first line
also shows cached input from the most recent request and total tokens for the session. Press Ctrl+C to close it.

Run `promptsill codex` for a terminal snapshot. It shows the model, proxy, context and rate-limit windows from the
local Codex session when those fields are available, alongside the usual project and machine status. Inside a Codex
session it uses `CODEX_THREAD_ID` unless you pass `--cwd`. Otherwise it picks the most recently updated session in
the current folder. Use `--session UUID` to select a session or `--cwd DIR` to look in another folder.

The command reads session files under `CODEX_HOME` (by default `~/.codex`). It uses the latest saved metrics and
makes no network requests. If a session file or its metrics are unavailable, you still get project and machine
status. Codex's footer uses its built-in fields. The terminal view includes the project and machine details.

## Settings

Labels are in English by default, and in Russian when your locale (`LC_ALL`, `LC_MESSAGES` or `LANG`) is Russian. To choose explicitly, use `install --lang ru`, the `PROMPTSILL_LANG` environment variable, or the config file.

Optional `~/.config/promptsill/config.json`:

```json
{
  "lang": "en",
  "links": true,
  "color": true,
  "ascii": false,
  "session_name": true
}
```

- `links`: clickable links on the branch, review state, dev servers, Remote Control, the proxy label and badges ([OSC 8](https://gist.github.com/egmontkob/eb114294efbcd5adb1944c9f3cb5feda); iTerm2, Kitty, WezTerm, Ghostty and others, usually with Cmd-click or Ctrl-click; macOS Terminal doesn't support them).
- `color`: `false` turns colors off; so does the `NO_COLOR` environment variable.
- `ascii`: `[##---]` bars for fonts without block characters; also `PROMPTSILL_ASCII=1`.
- `session_name`: `false` hides the session name. Claude Code titles a session in the language you write in, so with English labels and a Russian conversation the title is Russian.

## Badges from hooks and scripts

Any hook or script can put a short label on the second line, for example to show that a mode is on. A badge is a JSON file in `~/.local/state/promptsill/badges/` (or `$XDG_STATE_HOME/promptsill/badges/`), one file per badge. promptsill shows it on the next refresh and stops showing it when the file is gone.

```json
{"text": "humanize", "color": "green"}
```

Only `text` is required. The other fields:

- `color`: `green`, `yellow`, `red`, `cyan` or `dim`.
- `session`: show the badge only in the Claude Code session with this `session_id`. Hooks get it in their input.
- `cwd`: show it only in this folder and below.
- `expires`: Unix time after which the badge is ignored.
- `url`: makes the badge a clickable link.
- `priority`: 1 to 5, default 2. When the line doesn't fit, higher numbers are dropped first.

The same from the command line:

```bash
promptsill badge set build-mode release --color yellow --cwd ~/app --ttl 3600
promptsill badge clear build-mode
promptsill badge list
```

Names may contain letters, digits, `.`, `_` and `-`. Prefix them with your tool's name so they don't clash. promptsill shows at most 8 badges, strips control characters from the text and cuts it at 40 characters.

## Privacy

promptsill runs locally and makes no network requests; the only connection it opens is to a proxy port on this machine, to see whether the proxy answers. It reads the JSON Claude Code sends it, the badge files, the file in `PROMPTSILL_PROXY_FILE`, Claude Code's list of running sessions, the end of the session transcript and, for `promptsill codex`, Codex's session files. It runs `git`, `lsof`, `ps`, `node --version`, `vm_stat`, `sysctl`, `pmset` and once an hour `claude --version`, and keeps a short cache in `~/.cache/promptsill`. The context window of each Claude Code session goes to `~/.cache/promptsill/context/<session id>.json` (`size`, `used`, `model`), because the window size never reaches the transcript; the Agentmeister desktop app reads it from there. Claude's plan limits from the same JSON (5-hour, weekly and Fable weekly: `used_percentage`, `resets_at`, plus `updated_at`) go to `~/.cache/promptsill/limits.json`, rewritten only when a number changes, and Agentmeister shows them on the phone. Slow parts of it are refreshed by a detached `promptsill _refresh` process, so drawing the line never waits for them.

## Development

```bash
make test               # unit tests and smoke checks
./promptsill preview    # see the line for the current folder
python3 docs/preview.py # regenerate the pictures in docs/
```

## License

[MIT](LICENSE)
