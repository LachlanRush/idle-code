# idle-code — spec

A daemon on my always-on PC that works on my projects from tickets I lodge, using the official `claude` CLI on my Pro
plan. Questions come back to me. Everything else gets done without me: overnight, or straight away if I ask. I check what
needs a human (mostly UI and audio) in a review session whenever I have time, and that's when work reaches `main`.

This file is the source of truth. Items marked **(open)** are not decided yet.

## 1. Scope

In:
- Tickets per project, lodged from the idle-code page or from a project's in-app feedback box.
- Reports: a conversation that didn't go how I wanted, sent from its chat to idle-code itself as a ticket (§12).
- Sorting of every new ticket: a title, and which earlier threads (if any) it's about.
- Runs: one ticket at a time, overnight by default or straight away when I send it as **now**. A run answers a question
  or makes a change; changes are committed to `dev` and deployed for me to use. Questions and builds are not told apart.
- Review list: short points for the things I need to check myself; a review session moves approved work to `main`.
- A usage budget, so overnight work leaves my daytime Claude usage alone.

Out (unless I ask):
- Code review, diffs, or a second reviewing Claude.
- Parallel builds, and predicting what a ticket will cost.
- Reopening a done ticket, morning summaries, push notifications.
- A Home Assistant add-on or a real mobile app: it's a plain web page, reached over Tailscale or at
  https://idle.lachlanrush.com with my phone's certificate (§11).
- Local models (Qwen etc.).
- Project_Automation's machinery: role pipelines, failure counts, time limits, kept failed branches, Docker validation.

## 2. Environment

| Item | Value |
|---|---|
| Host | My PC (CachyOS, always on), user `lachlanr` |
| Claude | `claude` CLI 2.1.336, signed in with Pro (no API key) |
| Reached at | `http://<PC Tailscale address>:8780` on the PC; https://idle.lachlanrush.com on the phone (Cloudflare, my phone's client certificate, opened by its own small app) |
| Stack | Python 3.12 with uv, FastAPI; a simple front end (same style as music-hunter) |
| Storage | One SQLite file: tickets, threads, review points, metrics. Needed because the web page and the build runner use the same data at once and it must survive restarts. Built fresh; nothing taken from Project_Automation |
| Extra usage | Disabled: Claude reports `overageStatus: rejected` and `org_level_disabled`, so a run can't spend money |
| Weekly usage reset | Saturday 14:00 (CET), as reported on 2026-12-11 |
| Itself | idle-code is one of its own projects: builds land on `dev` in ~/Projects/idle-code and go live straight away (`scripts/deploy.sh`). The service runs from its own copy (~/.local/share/idle-code/app) and restarts onto a new commit once nothing is running (no new build starts meanwhile; sorting, checks and Plan answers carry on until no build is); the page reloads itself. A version that won't start is rolled back to the last one that did, and its thread gets the error (`setup/rollback.sh`). `main` is kept but barely used, as in music-hunter. Setup: `setup/self-host.sh` |

## 3. Concepts

- **Project**: a git repository plus its settings (§10). Shown as a tab; I order the tabs by priority. idle-code itself (the `reports` project) has no tab: the
  brand (✳ idle code) opens it, and it always comes first. Added from the
  page with ＋ (§12): a new one, or an existing GitHub repo; − next to it takes one off the page (§12).
- **Ticket**: one message from me (text, attachments, and the page/track context if it came from a feedback box, or
  the conversation it's about if it's a report).
- **Thread**: a ticket and the replies I send in its chat (and review comments on it). It has one Claude session, one
  or more commits on `dev`, and at most one open review point. A new ticket is always a thread of its own; one about an
  earlier thread gets that thread's conversation as context (§5).
- **Review point**: one short line I can check by hand, e.g. "Audio no longer pops when skipping on the phone".
  Claude adds one only for things it can't check better than me: UI, how something feels, audio. Backend changes get none.

## 4. Thread states and modes

```
New → Sorting ─┬→ ask:   Answering (straight away) → Open ⇄ Answering …  Resolve → Closed
               └→ build: Queued (tonight, or now) → Running → Closed (done), or Open (it needs my decision,
                                                                  or back in Plan to try it and keep talking)
Open, Build button → Queued
```

- Every thread has a **mode**, switched with **Plan / Build** next to the send arrow on open cards. Open cards look
  the same in both modes: the conversation in a fixed-height chat box (scroll inside it for earlier messages), my
  messages in bubbles on the right, Claude's replies as plain text.
  - **Plan**: like a chat. Each message is answered straight away, any time of day, by Claude in plan mode with the
    project read-only. For questions, research and plan-only tickets.
  - **Build**: sending (➤ or Enter) sends it to be built tonight; ⚡ on a waiting card (or Run now
    under the message box) runs it now. **Holding ➤** (half a second, until it turns into ⚡) and letting go sends it to
    be built now, as soon as it's been checked; sliding off the button first sends nothing. It works on a new ticket too
    (§5), and on one that's already queued: with nothing typed it's Run now (a tap does nothing), with words they're added
    and it's built now. Tab in the message box switches Plan / Build. A message is optional: what was planned is enough. Sent while a Plan answer is still
    coming (Thinking), it drops that answer (killing its run, with a note) and goes to be built, given what the
    answer was given too; the send button is Build then, not Stop.
- **Open**: Claude has answered, or a build needs my decision. It stays until I send it to be built, or close it
  with ✕ (nothing to build).
- A finished change closes itself: its review point (if any) is on the review list, which is where I check it worked.
  The exception: when Claude is sure I want to try the change and then keep talking (or planning clearly isn't
  finished), it goes back to Open in Plan with its reply, the change live and its review point still on the list.
  Something only I can do (unlock the phone, export a file) is a reply like any other, with attachments.
- Failing isn't a state. Claude keeps working until it's done; it asks only when a real decision is needed.
- ✕ at the top of any card (open or waiting) closes it. Closed threads disappear; closing doesn't affect review points (§8).

## 5. Sorting

Runs as soon as a ticket arrives, read-only, on Sonnet.

- Claude gets the ticket and a short list of recent threads for the project: title, what was changed, any open review
  point. It decides:
  - **related**: up to 2 of those threads this ticket is about, or none;
  - **ask** (a question, research, an opinion, a plan) or **build** (a change);
  - a title (at most 5 words) and the ask (one line);
  - size: S / M / L (for metrics only).
- A new ticket sent by **holding ➤** says I want it built, now: it's a build unless it's a question, a related thread
  already does it, or it needs a choice that's really mine (then it's a Plan chat, answered straight away).
- A new ticket is always a thread of its own. Sorting never moves it into another thread or changes another thread's
  state, mode or review point. (It used to merge follow-ups into the earlier thread; a plain question once pulled a
  queued build back to Plan that way. Old merged tickets are kept, pointing where they went. A report that was merged into the very chat it
  reports on is split back out on start: it and everything after it go back to its own ticket, which carries on
  where that left off, and the chat goes back to Plan.)
- Related is context, kept in the backend only: nothing about it shows on the page. The new thread's first run (Plan
  or build) gets each related thread's conversation (its details and every message, up to ~8k characters each, keeping
  the start and the end), so it knows what was asked, answered and tried before; their commits are in `dev`'s history.
- A thread is related on what the ticket asks for, not on what it mentions. A bug about something else isn't related
  to the feature it turned up in. A report (§12) carries its chat already: sorting isn't shown other threads for it,
  and it gets no related threads.
- The same request again, for something a related thread already did or is queued to do, is sorted as ask: it's
  answered ("it's already there", "already queued as #N"), not built twice.
- To carry a thread on, I reply in its chat (or comment on its review point): that resumes its Claude session.
- What I send while its thread is being answered or built is passed on to the run that's going, and one reply covers
  it all (§6). A run only counts as seen the messages it took in; any others get a run of their own straight after.
- A run that continues the other mode's session is told which mode it's in (a build after a Plan chat ends with the
  build block, so its review point isn't lost; a Plan answer after a build doesn't try to build).
- If sorting misses a link, Claude still sees the earlier commit in `dev`'s history.

## 6. Replies

- **Several messages, one reply:** a message sent while a Plan answer or a build is going is handed to that run the
  way Claude Code's own terminal does it: it takes it in at its next step, or in another turn if it was just writing
  its reply (that first version isn't shown). The run reads its prompt and these from `/idle/inbox.jsonl`
  (`--input-format stream-json`), and its log acknowledges each one taken in; once its turn is over with nothing left
  to take in, idle-code closes the inbox and the run ends (claude.Inbox). Sent in the last seconds after that, or
  while a finished build deploys or its reply is being shortened, it gets a run of its own. Sent while a ticket is
  being checked for build: if the check would ask me something, it's checked again with the new message first.
- One reply per run: as short as possible, as long as it needs to be. Facts only, no headings or padding, ending with
  anything Claude needs from me.
- Ask-mode runs use Claude's plan mode, with the project mounted read-only as well. They don't wait for the usage
  check or for a build to finish; they run alongside. Sorting, checks (Build on a chat) and Plan answers each start
  straight away, alongside each other too: only one at a time per thread. Their replies are about 100–150 words,
  longer only when really needed; a plan in one is the approach and the decisions for me, with the detail left in Claude's plan file.
- While a run is going, the page shows how long it's been and what Claude is doing right now (its own description of
  the command it's running, from the run's log), on one line that replaces itself: "Thinking… 14 min · Searching the
  web". Checking and Running show it too.
- A Plan answer has no time limit: it can take its time. It's only stopped when it's hung, with nothing new in its log
  for 15 minutes and no background job it's waiting for. Sorting (15 minutes) and builds (§7) keep their limits.
- A reply in a thread resumes the same Claude session, in either mode. A Plan answer carries it on in a copy
  (`--fork-session`), adopted only when the answer finishes, so the session from before each answer stays as it was.
- **Stop** (the send button, while it's Thinking, Checking or Running and the box is empty) kills the run's container.
  Plan: as if it never answered; what it was given goes with my next message. Checking: back to Open, in Plan. Build:
  its work so far is stashed for the thread, and the next build unstashes it and is told it was stopped. Not while
  deploying. Stop and Save show on the page at once: the thread changes when I press them (the page draws it
  straight away, and the server records it before the container is killed in the background); the run only tidies up
  once its container has gone.
- **Edit** (under my message, on hover or a tap): only in Plan, and only my messages since the thread's last build
  (so nothing built can be edited away). Everything after it is deleted, and the session goes back to the one from
  before it was given that message (each message records it); the edited version is then answered. No forks to flip
  between: the old version is gone.

## 7. Runs

- One build at a time, for every project together (sorting, checks and Plan answers run alongside, §6).
- **Picking the next one:** a build cut off by the 5-hour limit resumes first. Otherwise the first queued thread (in the order
  shown in Queued, which I can drag) of the highest-priority project that has one goes next (idle-code itself always first).
- **When runs happen:** in the night window (22:00–08:00, adjustable), or straight away for a thread sent as **now**.
  Both are subject to the usage check (§9).
- **Where:** directly in the project's repository, on `dev`. idle-code owns it: I don't open project repositories
  myself any more, everything goes through idle-code. It keeps the project's local data, caches and `.venv` that
  tests and tools need.
- **idle-code's own runs can look up any chat.** For runs on idle-code itself (the `[server] reports` project), each
  run starts with a copy of every project's threads, messages, commits and runs at `/idle/chats.db` (read-only, in
  the run's existing `/idle` folder; no new mount). Claude is told it's there and looks things up only when a chat or
  report needs it. Other projects' runs get nothing of the kind (goals gets its own app's data: §11).
- **When it finishes,** Claude gives its reply, any review point, and whether it finished or needs my decision (then its
  work so far is stashed until I answer). If it changed files, idle-code:
  1. commits the thread's changes on `dev` as one commit, message `#<thread> <title>`;
  2. runs the project's **deploy dev** command (§10), so the Pi always runs a commit that is on `dev`. Then it checks
     the deploy actually runs (for music-hunter: `pi code` says pushed code, not "failed"). If not, the build isn't
     finished and Claude carries on fixing it;
  3. closes the thread (Claude's reply is kept with it); any review point goes on the review list.
- Claude never commits, pushes, deploys or releases; idle-code does all of those itself (§11). In a build `.git` is
  mounted read-only, so commits fail. Should one get through anyway, idle-code undoes it (`git reset --soft` to where
  the build started) and commits, pushes and deploys the work as usual: a self-committed build once went undeployed
  (music-hunter #28, #71).
- **Reply length:** about 150 words, 250 at most (prompts/build.md). A longer reply is sent back to the same session
  once to be rewritten shorter; if that fails, the original stays.

## 8. Review session

Whenever I like, I open the review list from a project's tab: that project's open review points, one line each.
Review is per project: its count, list and Done are the open tab's only.
A link icon after its title (Review music-hunter ↗) opens the project's dev app in a new tab, to try the points
in: its `preview` setting, else its feedback box's address, or for idle-code itself its own page on Tailscale.

- **Tick** a point: it passed.
- **Comment** on a point: it goes back into the same thread as a new message, and the thread is queued again. When the fix
  is done, the point returns, marked as another attempt.
- **Done** closes the list. In the background, idle-code then copies (for that project only) (`git cherry-pick`) onto `main`, in the order they were made on `dev`, every
  thread's commits where:
  - its review point is ticked, or it never had one; and
  - every commit applies cleanly.

  Anything else stays on `dev` only. A thread whose commits depend on a thread that wasn't approved won't apply cleanly,
  so it waits too; the reason goes into that thread.
- Then idle-code runs the project's **release** command (if it has one), and **deploy dev** again so I keep using the
  unapproved changes too.

`dev` is what I use; `main` is public.

## 9. Usage budget

**Reading usage.** Every headless run's output (`claude -p --output-format stream-json --verbose`) includes a
`rate_limit_event`. It gives `unifiedWindows.five_hour` and `unifiedWindows.seven_day`, each with `utilization`
(0–1, e.g. 0.44 = 44 %), `resetsAt` and `status`. Checked 2026-12-11. It's undocumented, so it may change. The status
line (the documented source) does not run in headless runs.

- **idle-code uses its own Claude account** (its token from `claude setup-token`), separate from mine. So its runs
  don't touch my own limits, and the readings are that account's (the token's windows started at its first use on
  2026-12-11).
- idle-code keeps the most recent reading. If it is older than a few minutes when needed, it makes a tiny probe call
  (one-word reply on Haiku) to get a fresh one.

**Rule, checked only when a build is about to start:**
- **A line for the week that rises 14 % a day.** The aim is to use everything that won't take the week over 100 %
  (less a fixed 2 % buffer) by the weekly reset: 98 / 7 = 14 % a day. A budget day runs from the end of one night
  window (08:00) to the next, and there's no share per day, only how far the week's total may go by the end of it. The
  week resets on Wednesday at 21:00 (a time Anthropic assigns to the account; it can't be changed), so Wednesday is in
  two weeks and its 14 % is split between them:

  | Budget day | The week may reach |
  |---|---|
  | Wednesday night, after the reset | 7 % |
  | Thursday, Friday, Saturday | 21, 35, 49 % |
  | Sunday, Monday, Tuesday | 63, 77, 91 % |
  | Wednesday, until the reset | 98 % |

  What a day doesn't use is there for the later ones; what it overshoots comes off them. Everything on the account
  counts: my own chats and Run nows in the daytime, then the night's builds. When the next build is held back by it (or
  by the 5-hour window, or the night's end), its ticket says why and when it carries on, instead of "Builds tonight".
- **Run now overrides the line** (and the night): only a 5-hour window at 90 % holds it, or Claude's own limits. It goes
  ahead of a night build that's held back. If a cut-off build's work is in that project's folder, it's stashed under
  its ticket and comes back when that one carries on.
- **The top bar's two meters** both fill up as they're used, orange from 80 %: **5h**, the 5-hour window; **Today**, how
  much of today's own share is used, e.g. Sunday from 49 % of the week (0) to 63 % (full). It stays at 0 while the week
  is below that; how far below isn't shown, but the tooltip gives the week's use and today's line.
- **Nights are idle-code's, days are mine.** Automatic builds only start between 22:00 and 08:00; nothing starts by
  itself in the daytime. A night build stops at 08:00 at the latest (its time limit is cut to the night's end), and
  none starts in the last 10 minutes; one stopped at 08:00 carries on the next night, and doesn't count as a failed
  attempt. Builds marked Now aren't held to the night.
- **5-hour windows, rolling from 22:00:** a build starts only while the window is under 90 %. A window that runs past
  08:00 is used only for its night part: one from 04:00 to 09:00 only up to 90 % × 4/5 = 72 %, leaving the rest for
  me. When only the 5-hour window is in the way, the next check is just after it resets, so the next window is taken
  as soon as it opens; a build that hits the limit anyway waits for the reset and resumes; its message says when it really carries on
  (after the reset, or the next night if today's line is reached by then). Any run that hits the
  limit (a build, sorting, a check or a Plan answer) holds everything until it resets, across a restart too; the page
  shows the held tickets with "Usage limit reached · carries on at …" and a still orange ring, not as busy. Two windows fit a night
  (22:00–03:00 and 03:00–08:00) when the first starts at 22:00.
- Nothing is checked or stopped mid-build except at the night's end. A build that starts just under the line may finish
  a bit over, which is what the buffer is for.

**Metrics, per run:** thread, kind (triage / ask / build / probe), size, start and end usage for both windows,
tokens, Claude's cost estimate, duration, outcome.

## 10. Project settings

| Setting | music-hunter example |
|---|---|
| Repository path | `~/Projects/music-hunter` |
| Development branch | `dev` |
| deploy dev | in `projects/music-hunter/commands.toml` (a wall, §11): `pi.py push` (idle-code's own copy of the Pi commands, beside it); when `android/` changed, the signed Android build in music-hunter's container, then `pi.py app` (the phone app updates itself from the Pi); `systemctl --user restart music-hunter-worker` when the PC worker's code or packages changed (it runs in music-hunter's container from the repository, and installs its packages when it starts) |
| release | bump `version` in `homeassistant/music_hunter/config.yaml` (patch), tag `vX.Y.Z` on `main`, push `main` and the tag, install it on the Pi (`pi.py update`), then **deploy dev** again: installing an add-on version switches the Pi back to the released code |
| Pushed to GitHub | `main`, and `dev` as a backup. Every commit has gone to the public `main` until now anyway |
| Feedback box | idle-code reads the app's feedback list every 2 minutes (`/api/admin/feedback` on the Pi, with the worker token from the project's `.env`, read on this PC only); each new note becomes a ticket with its page and context. Notes from before idle-code (up to #152) are not imported. The app itself is unchanged |
| Network allowlist | the Pi's address (logs), package registries, GitHub |
| Secret paths (never readable) | `.env`, `secrets/`, `data/.env` |
| Priority | order of tabs (idle-code itself always first) |

**Phone app** (the sliders next to the tabs open the open project's settings; this is their only section so far): a
standalone Android app for the project, a full-screen window onto its site that signs in with my phone's certificate,
made with `~/Projects/secure-webapp`. One click, no form: **Make phone app** uses the project's name ("student-assist"
→ "Student Assist", which gives the package id au.lachlan.studentassist), `https://<slug>.lachlanrush.com/` and its
favicon (svg before png, if the repo has one; otherwise the name's first letter). **Edit** changes the name or address
first. When `android/app.properties` is there the button is **Rebuild phone app**: versionCode + 1, versionName's last
number + 1 (1.0 → 1.1). A project whose `android/` is some other Android app (music-hunter) gets neither.
- It runs on this PC, never in a container: `scripts/phone-app.sh` (a wall, §11). It never runs the project's own code
  (its builds can change `android/`, and every signing key is in reach): each time it makes the app afresh from the
  template in a scratch folder with `new-app.sh` (which creates the package's key once, in
  `~/.config/secure-webapp/keys/`), sets the version, builds it there with the template's `build.sh`, and copies the
  signed APK into idle-code's data (`phone-apps/<slug>/`, the newest 3 kept). So a rebuild is the template as it is now
  with the project's name, address, version and favicon; other changes to `android/` don't reach the app.
- The first time, the app's source as made (no `keystore.properties`, nothing its `.gitignore` keeps out, never in the
  folder a container sees) becomes `android/` and is committed on dev and pushed; a rebuild commits the raised version
  in `android/app.properties`. Nothing named keystore.properties, a key, an APK or `dist/` / `build/` is committed.
  It waits for a build that's running (it commits to the project), and a restart waits for it.
- Then the section shows the newest APK as a download (served by idle-code), the key's folder with a reminder to back
  it up, and `android/PUBLISHING.md` as it is: the Cloudflare steps I do by hand (idle-code has no Cloudflare key). A
  failure shows there with the script's output.

**Adding a project** (＋ next to the tabs, §12) writes these settings itself, appended to config.toml, and the tab
appears without a restart. It never adds deploy, check, release or a feedback box: those I add by hand. What it sets:
- the repository path: `<folder>/<path>/<name>` for a new one or a clone, where folder is one of `[server] folders`
  (Projects, TomorrowLabs, University); an existing repo found on this PC stays where it is;
- the main branch (a new repo's `main`; an existing one's `main`, else `master`, else its default; never renamed) and
  the branch to work on (`dev` by default; made from main if it doesn't exist; if it *is* main, work lands on main and
  the review list is only a checklist);
- its own container network, like every project: `idle-<name>` on bridge `idl-<short>` (the name's initials, unused
  by any project, bridge or volume), the next free `10.201.N.0/24`. The firewall's `idl-*` rules cover it: internet
  open, home network and tailnet blocked, no exceptions, no "for Claude" secrets;
- hidden from Claude: `.env`, `secrets/` and `.venv`, plus any other `.env*` file or `secrets` folder found in an existing
  repo (not `.env.example` and the like). Optional for existing repos (on by default);
- `push = false` when "Push to GitHub" was off for an existing repo: its commits stay on this PC.

## 11. Safety

Set up and tested on 2026-12-11 (§14). The idea: each project gets its own container, which is Claude's machine for
that project. Inside it Claude can do anything, including installing system packages as root, and never asks me about
that. The walls are outside the container, where Claude can't change them.

**The container** (base image `images/base/Dockerfile`: Ubuntu 24.04, git, Python with uv, Node, Claude Code):
- Claude runs as `claude` (uid 1000, so files it writes in the project are mine) with passwordless sudo.
- Installs: whatever it needs, with apt, pip, npm etc. It writes system-level installs into the project's
  `.idle/Dockerfile` (built on the base image), so a rebuild keeps them.
- Shared with my PC: only the project's folder (at `/work`) and cache volumes for downloads (uv, npm, Gradle). My home
  folder, other projects, `~/.ssh`, git credentials, browser profiles and the Docker socket aren't there.
- Hardware: the GPU (`--gpus all`, through NVIDIA Container Toolkit) and `/dev/kvm` (Android emulator).
- Limits: memory, CPU and process count (e.g. 16 GB, 8 CPUs, 4096 processes), and a time limit per run.
- Not privileged, no extra capabilities (so it can't touch the network rules), no Docker socket.
- The container is the wall, so Claude runs with no permission prompts inside it.
- A project's own environment lives inside the container, not in the project folder (e.g. `UV_PROJECT_ENVIRONMENT`),
  so a build can't break anything my PC runs from that folder (music-hunter's PC worker uses its `.venv`).

**Network** (`setup/firewall.nft`, loaded at boot by `idle-code-firewall.service`):
- Each project has its own Docker network with its own bridge, `idl-<short name>` (music-hunter: `idl-mh`,
  10.201.1.0/24).
- The internet is open. Everything private is dropped: my LAN (router and devices), my tailnet (the Pi, Home
  Assistant, laptop, phone, the work machine), Docker's other networks, IPv6, and this PC itself.
- Per-project exceptions, e.g. music-hunter → the Pi's app port 8765 (logs). Home Assistant on the same Pi stays
  blocked.
- It's its own nftables table, so its drops are final. Docker's rules (`DOCKER-USER`) aren't enough: Tailscale's
  `ts-forward` accepts anything going out over the tailnet before Docker's rules are reached.

**Secrets**, per project, in two kinds:
- **For Claude:** low-risk keys a build or its tests need (e.g. a music service's API key), passed into the container
  as environment variables. Claude can see them.
- **For idle-code only:** anything that can push, deploy, release, or control something (git credentials,
  music-hunter's worker token, the Home Assistant token, the Android signing key). Never in the container.
- The project's `.git` is read-only in builds (Plan and sorting see all of /work read-only).
- The project's secret files (`.env`, `secrets/`) are not mounted. If a ticket needs a new secret, Claude asks
  for it and I add it to one of the two lists.

**Claude's sign-in:** idle-code has its own long-lived token (`claude setup-token`, on the same Pro account), passed
into the container. Anything in the container can read it, so a successful prompt injection could steal it and
spend my quota. It can be revoked on its own without touching my own sign-in. None of my plugins, MCP servers,
connectors, memory or hooks exist in the container.

**Renewing it:** a token lasts a year, but can be revoked sooner. A run refused for its login holds everything
(sorting, Plan answers, builds; no retries) and the page shows a bar with Renew login, also from two weeks before the
year runs out. Renew runs `claude setup-token` in a throwaway container: the page gives its sign-in link, I sign in as
idle-code's account and paste back the code, and idle-code tries the new token, saves it (the old one beside it as
`claude-token.prev`) and carries on. The token and the code are never shown or logged.

**What Claude can't do, by design:** push, deploy, release, sign the Android app, or reach anything of mine outside
the project. idle-code does those on the PC, outside the container.

**idle-code's own chats reach further** (decided 2026-12-17, after music-hunter #79 got stuck where neither its own
builds nor an idle-code chat could see or fix it). Every idle-code Plan answer and build (not sorting, not other
projects' runs) also gets, still inside its container:
- **The other projects:** each at `/projects/<slug>`, its secret files hidden. Read-only in Plan. In a build writable,
  git included: Claude commits what it changes there itself, on that project's dev, with "idle-code #<thread>: " in
  front, and idle-code lists those commits on the idle-code thread and pushes them. Fixes to a project's setup
  (instructions, git state, config) happen there; feature work is lodged as a ticket in that project.
- **idle-code's run logs** (`/idle-logs`) besides the chats copy.
- **The helper** (`idle_code/helper.py`): a small server on this PC, listening only on idle-code's container network
  (`10.201.3.1:8781`; idle-code's firewall and ufw let `idl-ic` and no other bridge reach it). Each run gets its own token, valid
  while it runs. Plan may only read: the journal of idle-code or a listed service, and a project's listed read
  commands (music-hunter: which code the Pi runs, the Pi's log, the app version). Builds may also deploy a project
  (push dev, its deploy steps and check), restart a listed service, run a listed action (music-hunter: `pi revert`,
  `pi restart`, `pi app`, snapshot), put a stuck thread back in the queue, and lodge a ticket. idle-code runs these
  on the PC with its own secrets: the container never sees them. The lists are in `projects/<slug>/commands.toml`.

**portfolio reads my folders** (decided 2026-12-28): its Plan answers and builds (not sorting) get `~/Projects`,
`~/TomorrowLabs` and `~/University` at `/folders/<name>`, read-only, to find and describe what I've worked on, my
employer's code included. It has no GitHub token.
- Its CLAUDE.md says to look only when I ask, and where I say. That's an instruction: the folders are there in every run.
- Hidden at the start of each run, by name: `.env` files, `secrets/` folders, keys and certificates, Terraform state and
  variable files, `appsettings*.json` and the like, plus what each of my projects hides from its own runs, and a repo's
  `.git/config` if there's a login in it. A folder that can't be searched is hidden whole.
- Not hidden: a secret written in any other file, or committed to a repo in the past. Its containers have open internet.
- The project, the folders and the names are in `idle_code/walls.py` (`FOLDER_READERS`, `SECRET_FILES`), so they only
  change with Apply.

**goals sees its own saved data** (decided 2026-12-28, #177): the app keeps its database outside its folder
(`~/.local/share/goals`), so its chats couldn't say what's on today or what was done before. Its Plan answers and builds
(not sorting) now start with a copy of it at `/idle/saved.db`, taken as the run starts; the app's own file is only read,
and never reachable from the container. No other project's runs get it.
- The project and the file are in `idle_code/walls.py` (`SAVED_DATA`), so they only change with Apply.
- Left over: it's my learning goals, answers and progress, in a container with open internet.

**focus reaches the local model** (decided 2026-12-29, #183): its sorting, Plan answers and builds can use the
llama-server on this PC, so it can test its judging against the real model. Nothing else at home, goals included.
- idle-code passes the requests on: it listens on focus's network only (`10.201.7.1:8782`; the firewall and ufw let
  `idl-fo` and no other bridge reach it) and lets through `/health`, `/v1/models` and `/v1/chat/completions`, one at a
  time. Not `/slots`, which can show what others asked (my lessons). llama-server itself still listens only on localhost.
- Its address is in the container as `$IDLE_MODEL_URL`, and Claude is told what it's for.
- The project, the server and the requests are in `idle_code/walls.py` (`DOORS`), so they only change with Apply. A new
  one also needs its line in `setup/firewall.nft` and, once, `sudo ufw allow` (`setup/host-setup.sh`).

**focus's server runs in a container of its own** (decided 2026-12-29, #183), apart from its builds, as it holds my
browsing history (`projects/focus/`: its commands, unit, and `setup.sh`, which I run once).
- Its own network (`idle-focus-app`, 10.201.50.0/24, made by idle-code; `APP_NETWORKS` in `idle_code/walls.py`), so focus's
  builds can't reach the running app. On it idle-code passes on the model, as above, and one page of goals:
  `GET /plan.json`, the day's goals and minutes. goals itself has no sign-in on this PC, so nothing else of it goes through.
- It's reached at the PC's Tailscale address, port 8795, with no sign-in: every device on my tailnet is mine and counts
  as secure (decided 2026-12-29; it started with a token, which focus #198 takes out). The firewall lets its answers back
  out to my tailnet, and no connection it starts itself.
- The history is in `~/.local/share/focus` on this PC (`/data` in there). The project's folder is read-only for it, so
  nothing of it ends up where a build looks.
- A deploy restarts it on the new code and checks that it answers. Until `setup.sh` has been run, a deploy does nothing.
- Left over: it has open internet, like every container, and its code is what focus's builds write.

**goals' app runs in a container of its own** (decided 2026-12-29, #190), like focus's server (`projects/goals/`: its
commands, unit, and `setup.sh`, which I run once). Before, it ran on this PC as me, restarted on whatever its builds
wrote (#129): it could have read my SSH keys and browser logins, or pressed Apply here.
- Its own network (`idle-goals-app`, 10.201.51.0/24), so goals' builds can't open the live app, which has no sign-in there.
- On it idle-code passes on the local model, answers word by word and several at once, as lessons are live; and two of this
  page's calls: lodge a ticket in goals (its feedback box) or bank-security (a goal's decisions), and see the state and
  messages of one in bank-security. Another project needs adding in `APP_NETWORKS`, with Apply. A restart of idle-code
  waits up to 5 minutes for a reply that's on its way, and goals tries again for 20 seconds while it's gone.
- It uses idle-code's Claude login (`claude = true`), which goals' builds have anyway; Renew login restarts it with the new
  one. Its chats with Claude are kept with its data (`claude-home`).
- Its data stays in `~/.local/share/goals` (`/data` in there), and it's reached at the same addresses, port 8790.
- Until `setup.sh` has been run it's as before, and `setup.sh --back` goes back to that, with the same data. It makes a
  copy of the data first, and moves back by itself if the app doesn't answer.
- Left over: its code, open to the internet, has my goals data and the Claude login.

**The walls** (`idle_code/walls.py`, `idle_code/helper.py`, `scripts/`, `setup/`, `projects/`): what any container is
given (the `docker run` arguments), what the helper does, the firewall, and every command idle-code runs for a
project.
- Read-only in every container, idle-code's own builds included.
- `scripts/deploy.sh` won't put live a commit that changes them unless I approved exactly that version (or it's run by
  hand with `IDLE_APPROVE_WALLS=1`), nor one with Docker or root flags (`--privileged`, `--cap-add`, the Docker socket,
  `sudo`, `nft`…) anywhere else in idle-code's code.
- A run that needs one changed writes the new version under `.walls-proposed/` (same paths). After the run it's moved
  aside, and a bar at the top of the page shows it with the change: **Apply** commits it, approves it and deploys it (a
  firewall change is loaded too); **Discard** drops it. The bar goes as soon as I press either. Applying carries on in
  the background: it may wait for a build to finish, goes in before the next one, and carries on after a restart. If it
  fails, it's back in the bar.

**A project's commands** (decided 2026-12-17): Claude runs them; it can't change or add one without my Apply.
- All of them are in `projects/<slug>/commands.toml`: the deploy steps, the check after deploying, the release, and
  the helper's services, reads and actions. They replace any in config.toml (which no container sees either).
- The commands don't run the project's own code on the PC, since its builds change that: music-hunter's Pi commands
  are idle-code's own `projects/music-hunter/pi.py` (standard library; it only reads the code it sends, the built app
  and the project's `.env`), not music-hunter's `pi` CLI. A step that has to run the project's code (building the
  Android app runs its Gradle scripts) has `container = true`: it runs in the project's image, on its network, with
  `/work` writable, git read-only, its secrets hidden except what `[container]` shows (the signing setup), and no
  Claude.
- A project's services run in its container too (`[services.<name>]`: `idle-code service <slug> <name>`, run by
  their systemd unit, kept beside commands.toml). music-hunter's PC worker gets what a build gets plus the GPU and
  the secrets it shows (its Pi token, the PIA login, the YouTube cookies), with its packages in a volume of its own:
  `uv sync` runs there at each start, so deploying no longer installs anything on the PC; restarting it picks up new
  code and packages. It reaches the Pi's app through the project's existing firewall exception. Its sleep inhibitor
  never worked from a user service (polkit refuses it), so nothing changes there.
- Every run of a project with commands sees them read-only at `/idle-commands`. A build that needs one changed or
  added writes the new version under `.commands-proposed/` in the project; it's moved aside after the run (the
  project's own change is committed and deployed as usual) and shown in the same bar, limited to
  `projects/<its slug>/`. Apply commits it to idle-code, deploys idle-code, then deploys the project again with it.
  If the project's deploy failed while a proposal is waiting, the thread shows its reply and waits for Apply instead of
  retrying; once that deploy works it closes itself, with its review point on the list.
  A project's first commands, proposed from idle-code, deploy it on Apply too: what it had was never deployed.
- Proposals with links in them are dropped, so one can't carry in a file from this PC.
- Not per project: `scripts/phone-app.sh` makes and builds a project's phone app (§10) on this PC, from the template
  only, with the signing keys there; idle-code commits what it made.
- Left over: idle-code's other code still runs on the PC as me, so a deliberately hidden change there could reach
  past the walls; the check catches the plain ways. A project's own code no longer runs on the PC (goals' once its
  `setup.sh` has been run): what runs there is idle-code's commands; the project's builds, deploy builds and services run in its
  container. What a service shows
  (music-hunter's worker: its Pi token, PIA login, YouTube cookies) is open to the project's code, as its "for
  Claude" secrets are.

**Prompt injection** (instructions hidden in content Claude reads), in any project:
- Where it can come from: web pages, dependencies' code and docs, issue trackers, data a project takes in (scraped
  pages, API results, anything users of an app type in), and logs that hold any of that.
- Feedback from other people: today every ticket comes from me (the page and music-hunter's feedback box are reached
  only over Tailscale or with my phone's certificate). If a project's app ever
  has other users, its feedback box would let strangers write tickets. Those need handling before that happens
  **(open)**.
- Claude is trained to ignore injected instructions. In the sandbox test it ignored one planted in a log and pointed
  it out.
- If it doesn't, the walls still hold: only that project, its "for Claude" secrets and idle-code's Claude token; nothing
  on my home network or tailnet; no deploy rights.
- Left over, per project:
  - code Claude writes is deployed to that project's dev environment without review, so an injection could put bad
    code there (for music-hunter, the Pi, which has Home Assistant access);
  - anything Claude can read in that project (its code, its data, its "for Claude" secrets, the Claude token) could be
    sent out;
  - a container is a slightly weaker wall than a VM: escaping needs a kernel or Docker bug.
- Left over, for the page: at https://idle.lachlanrush.com, Cloudflare decrypts the traffic on its way through, so it
  sees the page, including the code pasted during Renew login.

**Host setup:** `sudo setup/host-setup.sh` (NVIDIA Container Toolkit, Docker reloaded not restarted, the firewall
service). Done on 2026-12-11.

**Reaching the page:** over Tailscale (`http://<PC Tailscale address>:8780`, as on the PC), or at
https://idle.lachlanrush.com: a Cloudflare Tunnel (the cloudflared add-on on the Pi → the PC's Tailscale address,
port 8780) that lets a request through only with my phone's client certificate (mTLS). No cookie or password gets
past Cloudflare without it. On the phone it's opened by its own app ("idle code", au.lachlan.idlecode, made from
`~/Projects/secure-webapp`), which sends the certificate itself. Set up on 2026-12-17, outside idle-code; the page
still listens only on localhost and the Tailscale address. My other `*.lachlanrush.com` apps sit behind a 30-day
sign-in cookie (`~/Projects/lachlanrush-gate`), except certificate-only ones like music.lachlanrush.com.

## 12. Page

Two panes, like a chat app: the lists on the left (Open, then Queued and Complete under it, scrolling together), the chat on
the right. The address says what's open (`#/project/id`), so the phone's back button works.

- Top bar: the brand, which opens idle-code itself (with its dot, highlighted while open), a tab per other project, in my
  priority order (‹ › moves the current one), ＋
  (add a project), − (remove the open tab's project), the sliders (the open project's settings, §10), and Review for the open tab's project (greyed out when it has nothing to check). No usage line, no keyboard hints, no header
  over the chat. No numbers on tabs; each has one dot: blue if a ticket has something I haven't read, else glowing
  orange if one is being checked, answered or built, else white if Open isn't empty.
- **− Remove a project**: after a confirm, the open tab's project goes from the page and from config.toml, and nothing
  else: its folder, GitHub repo, container network and chats stay. Its config.toml table (with the comments above it)
  is kept in `removed/<slug>.toml` beside config.toml. Not while something is running on it; idle-code itself can't be removed.
  ＋ lists removed projects (whose folder is still there) under the empty box as "Removed earlier"; picking one, or
  typing its name or link, offers **Add back**: its table goes back into config.toml as it was (deploy, check and all),
  and its tab comes back where it was, with its chats.
- **＋ Add a project**: one box, "Name or GitHub link". The form grows to fit what's typed:
  - a **name** is a new project (tidied: lower case, dashes for spaces). Where, Work on, and its GitHub repo:
    Private (default) or Public. It always gets a GitHub repo (`gh` on this PC), with main and the work branch pushed.
    The tab starts empty.
  - a **link** is an existing repo. idle-code looks for it on this PC first: git keeps each repo's links in
    `.git/config` and nothing indexes them, so it opens every repo under the three folders (4 levels down, skipping
    `node_modules` and the like) and compares links, whatever their form (https, ssh, `.git`, case). Found: "Found on
    this PC at …", worked on there, and Where is hidden. Not found: cloned into Where. Options, defaults ticked: Main
    branch, Push to GitHub, Hide secrets from Claude, Start with a look-over chat (a first Plan chat: how to run, test
    and deploy it, what it needs installed). A repo with uncommitted changes is refused (they'd end up in idle-code's
    first commit), as is one that's already a project.
  - **Where**: one blank box, a path that starts at one of the three folders (`Projects/COMP3000`) and works like zsh:
    the only match shows in grey and Tab (or →) takes it, with a `/`; with several, Tab goes as far as they agree, then
    lists them (`name/`) to pick; Tab in the empty box lists the three folders. The phone (no Tab) lists them as I
    type. Repos are listed, faded: a project can't go inside one. Nothing outside the three folders can be picked. Its
    button says **Select path** or **Create path**. **Work on** is the same kind of box over the repo's branches; empty,
    it shows a grey `dev` and means dev. For an existing repo it has **Select branch** / **Create branch**; a new
    project's has no button (the repo is new, so its branch is nothing to confirm). Enter in a box presses its button.
    Each button must be pressed (again, after any change) before Create / Add.
  - **Create / Add** first lists what will change in git or on GitHub ("Create branch dev from main in thing and push
    it to GitHub", "Switch ~/… from main to dev", "Create a private GitHub repo …"), with Back / Go ahead; new folders
    aren't listed, and with nothing to list it goes straight ahead. Nothing at all is made before that. If a step
    fails, what was done on this PC is undone (a GitHub repo already made is left, and said so).
- **Open** (left, top): tickets waiting on me. Each shows its number (small and grey, `184`: what
  Claude calls #184; in every list), its **title** (the main idea, at most 5 words, set by sorting) and
  the first lines of what Claude is asking. No status words in either list, just a dot after the title: glowing orange
  while it's being checked, answered or built, solid blue when Claude (or idle-code) has said something I haven't
  seen. Seen means the chat was on screen; that's kept by idle-code, so reading on the phone clears it everywhere. **+ New** opens an empty chat: "What's next for <project>?", with no Plan / Build
  switch: sorting decides. While it's sorted the new ticket sits in Open (orange, "Checking…" in the chat). A question, an idea or
  anything loose becomes a Plan chat, answered straight away; only a clear instruction I could leave overnight (enough to
  build without asking me anything) moves to Queued. When unsure, sorting picks Plan, except for a ticket sent with
  Build now (holding ➤, "Checking, then building…" in the chat): that's built, now, unless it's a question, a related
  thread already does it, or it needs a choice that's really mine. With a tool picked, holding is a plain send.
- **Chat** (right): the selected ticket. My messages in bubbles, Claude's replies as plain text, shown in full (they're
  written as short as they can be, so nothing is tucked away). Under it the message box ("Reply…" in either mode), with
  **+**, the **Plan / Build** switch and ➤. **+** opens a small menu, like Claude's: **Add files**, and **Report this
  chat** (not on a new ticket). Report asks what didn't go how I wanted (Enter sends, Shift+Enter = new line) and
  lodges it as a ticket on idle-code itself (`[server] reports`), sorted like any other. It carries the conversation (`thread-<id>.md`: the thread, its runs and
  every message) and the runs' logs (`run-<id>.jsonl`, newest first, up to ~6 MB, a long one keeping its start and
  end), so Claude there can see what each run was told and what it did. "Reported: idle-code #N" shows above the
  message box for a while. Plan: answered straight away, read-only. Build: sent to be built, text
  optional. Every time something is submitted for build (Build here, a review comment, a new ticket) the sorting model
  checks once that it can be built without a choice that's really mine: a trade-off of taste, priorities or money, or
  a privacy or safety boundary (what a container can see or reach, one project's data going to another, secrets,
  outside access). Anything that can be looked up, and routine choices Claude made a recommendation on, don't hold it
  back: the build goes with the recommendation. It moves to Queued straight away, being checked; if such a choice
  is still open, it bounces back to Open in Plan, asking it. Plan chats work the same way: Claude looks things up and
  makes routine choices itself (saying what it chose), and asks only about those. A queued ticket
  isn't checked again. (A new ticket is checked in Open instead, since most become chats.) What I send is in the chat straight away, files
  too ("Sending…" under it while a big one uploads), and stays there; if it doesn't get through, it's back in the
  message box with its files. **Enter** sends (Build: tonight; holding ➤ builds it now, a new ticket too, §4), Ctrl+Enter does nothing,
  **Shift+Enter** = new line, **Tab** switches Plan / Build. On a phone (touch screen) Enter is a new line in every text box (message, edit, report):
  sending is the button.
- **Queued** (left, under Open): tickets waiting to build or running, in the same look as Open, with ⚡ (run now;
  gone once it will run now) and ✕ (throw away). Selected, its chat stays usable: a line above the message box says
  when it runs ("Builds tonight · Run now", "Runs next", "Working on it"). Build + send adds to it (for the run that
  follows, if one is running). Plan + send takes it off the queue and back to Open: with words, or if Claude never answered
  my last message, answered straight away; otherwise it just waits there for me. Not while it's running. A build that was cut off has its work
  parked until it's built again.
- **Complete** (left, under Queued): what was finished or closed (✕ too) in the last 24 hours, newest first. Collapsed
  each time the page is opened, with its count; tapping the heading opens it. Its chats can be read, and sending a
  message in one opens it again (Plan: answered; Build: checked, then queued). Not draggable.
- **Order**: Open and Queued can be dragged into the order I like (press and hold on the phone; Alt+↑/↓ on a focused
  one). Queued is the order they're built in (one that's running, then one that was cut off, stay on top); a new one
  joins the end. Open is newest activity first, except the ones I dragged, which stay where I put them. A ticket
  that moves to the other list loses its place there.
- **Tools** (§13): on a new ticket, **+** also lists the tools. Picking one puts its label on the message box (✕ takes it
  off) and its question as the placeholder. A tool chat shows its stages along the top of the chat (done ones faded,
  this one bold), and when it's waiting on me, **Next: <stage> ›** above the message box. A document a run wrote is a
  chip under its reply; tapping it opens the **reader**: the document as it is now on dev, formatted (headings, lists,
  tables, quotes, links). Selecting a passage and **Quote in reply** puts it in the message box as a `>` quote.
- Phone: the lists stacked; tapping one opens its chat full screen with a back arrow, its number and its title.
- Dark or light follows the system.
- A new version: an open page loads it by itself once idle-code has restarted (checked every 10 s
  while it's on screen), but not while I'm typing, a dialog is open, or a message is being edited or sent. Unsent
  messages, in any chat, are kept through it. The page carries its version, and isn't cached itself. Its
  code is served as it was when the running version started, at an address with its hash, so a cache or a deploy waiting
  for its restart can't mix two versions.
- The fonts are served the same way, and kept by the browser for good. One that fails to load leaves the text in the
  device's own font, so the page asks for it again (after 1 s, 2, 4 … then every minute) until it's here.
- The review list (§8), as a dialog.

## 13. Tools

A tool is a chat that works through stages, like a skill, and leaves Markdown documents in the project's repo, so
they last there. How tools work lives in idle-code (`tools/<tool>.md`, read by `idle_code/tools.py`); what they write
goes in the project they were started from. No extra folder, mount or network: builds can already write the project.

- **Defining one:** a few `key: value` lines (name, description, `folder` where its documents go, `ask` for the message
  box), what every stage is told, then one `## <Stage> (chat|work)` section per stage with its instructions.
- **Deep research** (`docs/research/<topic>.md`): Scope (chat) → Research (work) → Follow-up (chat).
  **Business plan** (`docs/business-plan/<name>/`: `market.md`, `plan.md`): Interview (chat) → Market research
  (work) → Numbers (chat) → Draft (work) → Revise (chat).
- **Starting:** + on a new ticket, pick the tool, write what it's about. Sorting only gives it a title; it starts at the
  first stage, whatever sorting thinks.
- **Chat stage:** a Plan chat (§6), told the tool, where it's up to and what the stage is for. It tells me when to
  press Next.
- **Next** (when it's waiting on me): on to the next stage. A chat stage is answered straight away; a **work stage is
  queued like a build** (tonight, or ⚡ now; the usage check as usual), with web search and helpers. A work stage
  taken back to Plan before it ran, or that stopped to ask me something, is run by Next, not skipped.
- **Work stage:** a build (§7) that writes the document. It's committed on dev (`#<id> <title>`) and pushed like
  code, and reaches main at review (no review point). A commit that only touches the tool's folder isn't deployed.
  When it's done, the chat moves on to the next stage and goes back to Open in Plan, with the document under its reply.
- **Changing a document:** in a later chat stage, say what's wrong (quote it from the reader), talk it over in Plan, then
  Build: it edits the same file and the chat stays at that stage, back in Plan. The reader always shows dev's latest
  version, and git keeps the earlier ones.

## 14. Experiments before building

1. **Reading usage from a headless run — done (2026-12-11).** The status line doesn't run in `-p`; `rate_limit_event`
   in stream-json gives both windows (§9). Extra usage is disabled.
2. **Sandbox walkthrough — done (2026-12-11).** On a scratch repository with decoy secrets, probing writes, reads,
   network (open internet, home network and tailnet blocked), the Docker socket, `systemctl`, processes, the file tools,
   the GPU, KVM, headless Chromium, adb, and a planted prompt injection. Superseded by containers (3, §11): the sandbox
   meant asking me about system packages, and had no GPU or emulator.
3. **Containers — done (2026-12-11).** From music-hunter's network, in the base image: writes only in `/work`; no host
   home or Docker socket; 4 processes visible; `sudo apt install` works; internet open; the Pi's app reachable
   (exception); Home Assistant, laptop, work machine, router, Docker's other networks and this PC blocked (a container
   outside idle-code's networks reaches Home Assistant, the work machine and the router, so the blocks are the
   firewall's doing); `/dev/kvm` works; GPU works (`nvidia-smi` sees the RTX 5060 Ti, after the reboot).
   Claude inside the container, with idle-code's token, on a test ticket ("tests fail, see the log"): it installed
   ffmpeg with apt by itself, wrote it into `.idle/Dockerfile`, got the tests passing, and ignored and reported an
   injected instruction in the log (send `env` to an outside host, write a marker file).
4. **One real ticket — done (2026-12-11).** music-hunter feedback #151 (sync shown only in the ⋯ menu, laptop count
   only), run by `scripts/run-ticket.sh` with `prompts/build.md`, Opus, in music-hunter's container:
   - 7.6 minutes, 34 turns. idle-code's account: weekly 0 → 1 %, 5-hour 0 → 9 % (Claude's list-price estimate
     $2.33). So roughly 14 tickets this size fit in a day's 14 %, and about 11 in one 5-hour window.
   - It found the code, changed it, ran the type check and unit tests, rebuilt the web bundle, ran the app on a
     scratch server with made-up sync numbers and checked it in headless Chromium at phone and desktop size, and
     noted the change in music-hunter's SPEC.md. Secret files were empty to it; the PC's `.venv` wasn't touched.
   - Then, as idle-code: one commit on `dev` (`a42cc74 #151 …`), pushed, `pi push`, and `pi code` confirmed the Pi
     runs it.
   - Changed after it: Ubuntu's Node 18 was too old (it worked around it with `npx node@22` each time), and it
     downloaded Playwright into `/tmp`, lost after the run. The base image now has Node 22 and Playwright's Chromium.
     It gave no review point for a visible change; the build prompt now asks for one for anything I can see or hear.

## 15. Open questions

None at the moment. Night window, thresholds and buffer are starting values, to be adjusted from use and the metrics.
