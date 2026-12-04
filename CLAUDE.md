# ~/systems — box automation estate

Canonical home for every cron/agent job on the 24/7 agent box (Debian 13,
`systemctl --user`, NOT launchd — ignore Mac-era plist/Google Drive comments
still in some headers). Git repo, pushed to private `Prop-droid/box-systems`.
Edit scripts HERE only; the old `~/sha-systems` two-copy model is retired.

Read this before touching anything. Per-dir READMEs/SETUP.md have depth;
this file is the map.

## Subsystem map

Schedule = live systemd user timer (Europe/Vilnius). "Dry run" = the safe
command to prove a change works before the timer fires.

### Data pipelines (BQ / ClickUp / Atria)

- **bq-clickup-perf/** — daily Meta ad-performance writeback (ROAS/Spend/Orders/
  Spend30d/LastActive) from BQ facebook_dashboard onto every Creative Strategist
  ClickUp task with Meta spend (diff-only writes). Meta only, no AppLovin.
  Schedule: daily 14:30. Entry: `run_perf_writeback.sh` → `bq_to_clickup_perf.py`.
  Dry run: `PERF_DRY_RUN=1 python3 bq_to_clickup_perf.py` (computes + prints, writes nothing).
- **launch-autofill/** — daily pre-fill of empty launch/taxonomy custom fields on
  active CS-list tasks (images inferred from name/desc; videos read script or
  comment-ping Tomas). Entry: `run_autofill.sh` → `autofill.py`.
  Dry run: `AUTOFILL_LINT=1 python3 autofill.py` (or `--lint`).
  Note: the launchd plist here is `.disabled`; scheduling status is whatever
  `systemctl --user list-timers` says (no live timer as of 2026-07-06).
- **winners-refresh/** — weekly refresh of the ClickUp `winners.jsonl` archive
  (discover → enrich → reparse; scripts live in
  `~/brain/projects/2026-05/ClickUp Connection/`). Schedule: Mon 04:00.
  Entry: `run_winners_refresh.sh`. No dry-run; safe-ish (idempotent, ~5 min),
  verify via log line `winners.jsonl N -> M lines`.
- **comments-digest/** — weekly FB ad-comments digest → `out/digest-YYYY-MM-DD.md`
  (CCC serves it at `/api/comments/digest`). Schedule: Tue 04:00.
  Entry: `run_digest.sh`. No flag; a manual run only writes a local md (needs BQ).
  Exits 0 on no data by design (upstream feed was dead; don't "fix" that).
  Before the Claude pass, `flag_comments.py` runs Laya yes/no flags (adverse,
  order/site problem, subscription, price) over every comment → `{{FLAGS}}`
  prompt block + `out/flags-DATE.jsonl`. Fail-soft if laya.service is down.
- **compliance-scrub/** — RETIRED 2026-11-23 (timer off, units in `systemd/retired/`; the
  compliance gate now runs before the ClickUp push, and `brain-push/gate.py` still calls `scan.py`).
  Not in the watchdog lists. Was: daily 05:45 deterministic banned-claims scan
  (compliance-eval policy.json) over *.md changed <25h in ~/brain shippable-copy
  surfaces (skips VOC/survey/personas: real customer data, never fixed);
  digest to Discord #creative on hits, silent when clean.
  Dry run: `SCRUB_DRY=1 python3 scan.py`.
- **fatigue-sentinel/** — daily creative fatigue watch: winning ads whose hook
  rate/ROAS decays vs 7-day baseline → one ntfy alert; Mon heartbeat.
  Schedule: daily 08:30 (enabled 2026-07-05). Entry: `run_sentinel.sh` →
  `fatigue_sentinel.py`. Dry run: `./run_sentinel.sh --dry-run` (prints pushes,
  sends one real `[TEST]` min-priority push as delivery proof).
- **creator-intel/** — daily 03:15 (`creator-intel.timer`) Cruva REST pull of the 50 best-selling
  TikTok Shop creator videos posted in the last 30 days. Entry: `ingest_cruva.py` (stdlib only,
  key `~/.config/cruva/key`). Writes `cruva-videos-<date>.json` to
  `~/brain/projects/2026-12/creator-intel` (CCC env `CREATOR_INTEL_DIR`; loader
  `lib/creatorIntel.ts` → Intel "Ready to brief"). Empty pull = exit 2, nothing written.
  Smoke: `CREATOR_INTEL_DIR=/tmp/ci python3 ingest_cruva.py`. Trybe is not wired yet.
- **atria-weekly/** — weekly FULL followed-brands Atria swipe pull + headless-claude
  NEW-ads diff (deterministic python diff as fallback). Complementary to the daily
  brand-filtered research-monitor. Schedule: Mon 07:30 (enabled 2026-07-05).
  Entry: `run_atria_weekly.sh`. Source chain (2026-11-04): Atria API first; on any
  Atria failure (plan-gated 403/40302 on 2026-11-01..03) it falls back to the Meta
  Ad Library under Camoufox (`research-agent/bin/adlib_pull.py`, `ADLIB_SUFFIX=""`)
  over `followed-roster.txt` (88 brands; refreshed from every successful Atria
  pull). Same no-suffix output file, diff keys on `platform_native_id`. Unit allows
  90 min. Smoke without touching the real dir: `ATRIA_KEY_FILE=/tmp/badkey
  ATRIA_ROSTER=<2-line roster> ATRIA_OUT_DIR=/tmp/x ADLIB_SCROLLS=0
  CLAUDE_BIN=/bin/false bash run_atria_weekly.sh` (401 forces the fallback path).

- **viral-trend-tracker/trend_gap.py** — Mon 10:30 (`trend-gap.timer`): joins
  VTT digests 7-28d old against ClickUp tasks created since; unbriefed trends
  → #creative with a "go <term>" gate. Dry run: `GAP_DRY=1 python3 trend_gap.py`.
- **viral-trend-tracker/ingest_outliers.py** — Monday lane inside `vtt-ingest`
  (`run_all.sh`, last, 30 min limit): post-level outliers, not term heat. YouTube
  via yt-dlp ($0): post views / median of the creator's latest 30 uploads. TikTok
  via Apify `xmolodtsov/tiktok-search-scraper` (2 runs, ~$0.06; actor free plan =
  100 results per run, 20 runs per month): views / followers; skipped when the
  Apify month is over $4. Keeps >= 3x, <= 90 days old, one post per creator.
  Writes `$VTT_DIR/outliers/<platform>-<date>.jsonl` (a SUBFOLDER on purpose: CCC
  `lib/vttServer.ts` reads every `<a>-<b>-<date>.jsonl` in `$VTT_DIR` as a heat
  lane). `run_digest.sh` appends `--digest-block` (top 5) to the Monday digest;
  its bullets must not start with bold or `trend_gap.py` reads them as trends.
  Dry run: `python3 ingest_outliers.py --dry-run --only=youtube` (~10 min; a
  TikTok dry run still spends the 2 Apify runs).

### Research agent

- **research-agent/** — three lanes, one dir:
  - `bin/monitor.sh` — daily 01:45, cheap NO-LLM Atria competitor-ad diff into the
    CCC /research feed (brand set in `monitor.conf`). Manual: `bash bin/monitor.sh`.
    Source chain: Atria API first; on failure (plan-gated 403/40302 since
    2026-11-01) `bin/adlib_pull.py` renders the public Meta Ad Library under
    Camoufox (scrapling uv-tool python) and writes the same
    `atria-swipe-<date>-gr-ns-plus10.jsonl`, so CCC/lanes need no change.
    `status.json.source` says which ran. Seen-state is cumulative; a "new" ad must
    also have launched ≤14d ago. Test one brand without touching the real dir:
    `ATRIA_OUT_DIR=/tmp/x ADLIB_SCROLLS=1 bin/adlib_pull.py m107585658730958`.
  - `bin/deepdive.sh` — headless research pass draining one queued question.
    Dry run: `bash bin/deepdive.sh --dry-run`. NOTE: its original timer
    (`research-deepdive.timer`, daily 01:00) was REPURPOSED to the lanes engine —
    deepdive itself is currently manual-only.
  - `lanes/` — research lanes engine (atria + BQ + comments → scored lanes).
    Runs daily 01:00 via `research-deepdive.service` → `bin/run-lanes.sh` (env
    wrapper; reads `~/creative-command-center/.env.local` for BQ_TABLE/BRAND).
    Tests: `node --test lanes/score.test.mjs lanes/tag.test.mjs`.
  - Output data lives in `~/brain/systems/research-agent/output/` (NOT here).

### Reports & synthesis (headless claude)

- **sha-weekly-report/** — Mon 04:45 SHA brand-health report: 6 bq queries →
  prompt template → `claude -p` → `~/brain/projects/<YYYY-MM>/sha-weekly-report-<MON>/report.md`.
  Entry: `run_report.sh [YYYY-MM-DD-of-monday]` (no arg = last Mon–Sun). Manual
  run for a past week is the test; it overwrites only that week's folder.
- **iteration-suggestions/** — Tue+Thu 10:00, drafts creative iteration proposals
  from the latest weekly report and posts to Discord #creative (revived
  2026-08-31 as the performance→iteration loop; the old ClickUp "Tomas Pod"
  target + END_DATE self-disable are gone). Tomas green-lights with "go <n>";
  Creative Lead bot briefs it behind its ask-first gate; verdict-miner records
  the decision. Entry: `run.sh`. `enrich.py` resolves each `{{SH-12345-N}}` ref
  to the ClickUp task, the Air file (task `✨ File Link` board → asset named
  `SH-12345-N_*`) and its image/thumbnail; `post_drop.py` posts one message per
  suggestion with the image attached (2026-12-01). An unresolved ref posts as text.
  Dry run: `DRY_RUN=1 bash run.sh` (drafts, resolves links + images, does not post).
- **agents/** — weekly (Sun 05:30: transcript janitor, memory-hygiene, skill-garden,
  retro) and monthly (1st 06:00: consolidation, token-audit) maintenance agents.
  Prompts in `prompts/<name>.md`, reports in `reports/<name>/YYYY-MM-DD.md`.
  Entry: `run_agents.sh weekly|monthly`. No dry-run flag — agents are read/report
  only; test one prompt by piping it to `claude-max --print` yourself.
- **gbrain-weekly/** — Mon 03:30 gbrain maintenance: embed stale + doctor
  remediate CAPPED AT $5 real spend. Entry: `run_gbrain_weekly.sh`. No dry-run;
  a manual run spends money — prefer `gbrain health` to inspect.

### Feedback / lessons loops (write proposals, never canon)

- **creative-feedback/** — TWO jobs. (1) verdict-miner, daily 04:15: mines
  Tomas's Discord conversations for shipped/edited/killed creative verdicts →
  `ledger.jsonl` (per his 2026-08-31 decision: capture decisions from
  conversations, not manual /feedback). Entry: `run_verdict_miner.sh` →
  `mine_verdicts.py`. Dry run: `DRY_RUN=1 python3 mine_verdicts.py`.
  Checkpoint `.mine_state.json`; extraction is intentionally conservative —
  borderline flicker is absorbed by the ≥3-consistent-records synth gate.
  (2) Tue 05:00 synthesis of unpromoted creative feedback +
  decision disagreements → `proposals.jsonl` + `proposals.md`. Promotion is a
  separate human-gated step (`mark_promoted.py`, `keep_best_gate.py`).
  Entry: `run_feedback_synth.sh`. Tests: `python3 test_keep_best_gate.py
  test_decisions_unpromoted.py test_mark_decision_promoted.py` (run each).
- **task-lessons/** — cross-job lesson capture/recall. `lib.sh` is sourced by other
  runners (`lessons_capture` on every exit — best-effort, never changes job rc);
  `recall.sh <skill> N` primes prompts with past lessons. Synthesis Tue 05:30 via
  `run_lessons_synth.sh`. Safe to run manually (idempotent on promoted flag).
- **compliance-eval/** — eval harness for the shameless-script skill; deterministic
  `scorer.py` over `policy.json`, gold set gates the scorer. Not scheduled — run
  around skill/policy changes. Smoke: `python3 test_scorer.py` then
  `python3 run_eval.py --mode generate --limit 3`. Regression gate:
  `run_eval.py --mode generate --compare baseline_YYYYMMDD` (exit 1 = regression).

### Infra / guards

- **watchdog/** — two layers: `box-watchdog.sh` (scheduled, daily 06:30) checks
  timers in its `TIMERS` list + core services + syncthing/tailscale, writes
  `reports/latest.md`, ntfy summary. `run_watchdog.sh [--weekly]` runs the
  modular `checks/*.sh` against `jobs.conf`. Both safe to run manually.
  When you ADD a timer, add it to `box-watchdog.sh` TIMERS and `jobs.conf`.
- **fable-resume/** — every 15 min: relaunches the fable-window driver when tasks
  are pending and nothing is running (see cgroup gotcha below). Entry: `resume.sh`.
  Manual run is safe (exits early on STOP/PAUSE/no-pending).
- **fable-window/** — snapshot of the Fable 5 window harness (canonical live dir is
  `~/fable-window/`): `driver.sh` runs `tasks/*.task` as sequential headless claude
  jobs with per-task MODEL/CWD, limit-retry (30 min x16). Controls: `touch
  ~/fable-window/START_NOW` / `STOP`; `PAUSE_90` honored mid-loop.
- **account-firewall/** — hard work/personal Google split (Tomas 2026-10-06).
  `guard.py` is symlinked as `~/.local/bin/gws` (= work), `gws-work` and
  `gws-personal`. It binds `~/.config/gws-{work,personal}` (the raw `/usr/bin/gws`
  has no creds) and refuses writes that carry the other side's markers
  (`rules.json`). `guard.py hook` = the box Claude PreToolUse hook (cross-side
  MCP writes, cred bypass). Timers have no `~/.local/bin` on PATH, so call
  `~/.local/bin/gws-work` by absolute path. Test: `python3 account-firewall/test_guard.py`.
- **brain-push/** — Tue 08:30 wiki -> eJam Company Brain sync behind a hard gate
  (Tomas 2026-11-12). `gate.py` stops pages with keys, non-company emails,
  personal markers, local paths, box hosts, ClickUp user IDs, named-person
  exits, or a folder outside `gate_config.json`; `direct_write_guard.py` is the
  PreToolUse hook that blocks direct `mcp__brain__*` writes. Blocked page or
  failed run -> Discord #dev; 401 -> re-auth unit + sign-in URL. Rules:
  `brain-push/README.md`. Dry report: `python3 brain-push/gate.py`.
  Test: `python3 brain-push/test_gate.py`.
- **transcript-janitor/** — gzip+archive Claude transcripts >30d (never deletes,
  never touches memory/*.md). Called by agents-weekly; manual: `run_janitor.sh`.
- **laya/** — always-on local Jev clone (Laya, CPU) on 127.0.0.1:8095,
  `laya.service`; lazy-loads, unloads after 15 min idle (~2 GB when warm).
  Client `lib/decide.py` (`yes/choose/ask_batch`, None = escalate to Claude).
  Zero-shot = triage-grade: crisp yes/no gates only, never a full tagger.
  Test: `python3 ~/systems/lib/decide.py "<text>" "<yes/no question>"`.
- **md-server/** — always-on read-only markdown browser for `~/brain` on :8092
  (Tailnet/LAN). `md-server.service` (Type=simple, Restart=on-failure).
  Test: `curl -s localhost:8092 | head`.
- **litellm/** — DORMANT metering proxy on 127.0.0.1:4000; no client points at it.
  Confirmed delete-candidate; don't build on it.
- **lib/** — `hermes_fallback.sh`: shared retry-through-Hermes for failed headless
  claude runs (`hermes_fallback <prompt_file> <out> <err>`; spends paid tokens,
  only fires on actual failure).
- **tablet-night-mode.sh** — day/night dashboard modes + self-heal via Fully REST
  (22:00 night: sensitivity 50, black screensaver; 08:00 day: sensitivity 90,
  motion-wake). `rearm` (every 15 min) heals: Fully dead → adb relaunch when the
  tablet is idle (never steals foreground mid-use; Discord #ops-log alert once
  per outage if adb is down too); alive → re-asserts drifted motion settings.
  IP discovered by probing REST on .160/.161 (cached in `.state/tablet-ip`) —
  never derived from adb. tablet-screen.sh (raw adb off/on) kept as manual tool.
  22:00/08:00 via tablet-screen-{off,on} units; `relaunch` (09:00 via
  tablet-fully-relaunch units) brings Fully back after Tomas exits it for
  movies — day/night modes exit 0 when Fully is down (intentional exits are
  not failures; 2026-08-24). adb relaunch needs Wireless debugging ON.
- **tablet-disabled-watch.sh** - daily 09:30 (`tablet-disabled-watch.timer`):
  checks that every package in `tablet-disabled-expected.txt` is still disabled
  on the tablet (a Play Store update can re-enable one). Alert only, Discord
  #ops-log once per distinct problem and once per adb outage. Edit the list when
  the debloat set changes. Dry run: `DRY_RUN=1 bash tablet-disabled-watch.sh`.

- **wispr-calls/** - Mon-Fri hourly 08:40-20:40 (`wispr-calls.timer`): `run.sh`
  reads Wispr Flow Notetaker call text from the Mac over `ssh mac` (read-only,
  no audio), `extract.py` parses the "Next Steps" / "Decisions Made" parts of
  each Wispr summary (no LLM; owners come from the call's speaker map), and
  `build_board.py` writes the follow-up board (focus order: Mine, Owed to me, Creative team; all other people's items sit in one closed "Not in focus" block; the team roster is `focus.json`). It also writes `board/board.json`, which the CCC `/calls` page reads (CCC forwards ticks to `wispr-board.service`; one tick state for both pages). `wispr-board.service` (always on)
  serves it at `http://100.107.26.69:8099/` on the Tailscale address only and
  keeps the done ticks in `state/done.json`. `brief.py` prints the open "Mine"
  block that `ea-calendar/digest.py` adds to the 08:00 digest (Mon-Fri).
  Data lives outside git in `~/.local/share/wispr-calls/` (colleague call text:
  never commit it, never push it to the company brain, never put the board on
  funnel 8443). A sleeping Mac is normal (exit 0, last data stays); the run
  fails after 100 h without a good sync, or at once with `SCHEMA_CHANGED` when
  Wispr changes `flow.sqlite` (fix `export_mac.py`). Dry run: `bash run.sh`.

- **workday-tracker/** - daily 05:15 (`workday-tracker.timer`): `run_daily.sh` →
  `clickup_day.py` counts yesterday's ClickUp chat messages, task comments,
  mentions of Tomas, his active hours (first/last own message) and a snapshot of
  his open assigned tasks. READ-ONLY, no posts, no LLM. Tomas asked for
  workspace-wide chat + all his assigned tasks here, so this job is the stated
  exception to the list-901110066469-only rule. Box jobs that post with his
  token are excluded through `BOT_PREFIXES` (add a prefix when a new job posts
  to chat). Data lives outside git in `~/.local/share/workday-tracker/` (counts
  and channel names, never message text). Backfill: `clickup_day.py --days 14`
  (about 5 min; comments are a lower bound, 300-task cap). Planned next parts:
  ActivityWatch pull over `ssh mac`, Garmin wake time, calendar, weekly review.
  Second job, Mon-Fri hourly 08:20-20:20 (`workday-todos.timer`): `run_todos.sh`
  → `clickup_todos.py` reads his chats (DMs, group DMs, channel parts around his
  messages and mentions) and the comments on his tasks for the last 10 days, and
  one headless Claude pass (Sonnet, `--tools ""`, cwd in a temp dir) returns the
  open action items: `mine` and `owed`. Output `todos.json` in the same data
  folder; CCC `/calls` reads it ("Mine, from ClickUp", "Owed to me > From
  ClickUp") and ticks go to `wispr-board.service`, so both item sources share
  one tick state. `todo_fetch_cache.json` makes a run read only channels and
  tasks that changed (about 20 s with no change; the first run or `--all` takes
  about 6 min and 6 Claude batches). Item key = sha1(conversation, source
  message, kind, ordinal), so a tick survives a reworded item. Items leave after
  21 days with no activity. Dry run: `python3 clickup_todos.py --dry`.
  The same hourly runner first calls `aw_day.py` (best effort, a sleeping Mac is
  normal): it reads ActivityWatch on the Mac over `ssh mac` and writes
  `aw_days.jsonl` (work hours, first/last, longest focus block, app switches,
  top apps and sites; last 7 days recomputed each run). Work time = input time
  + idle time inside a call (Tomas 2026-11-24). A call = a Meet/Zoom/Teams
  window in focus; sightings under 20 min apart are one call. Log `logs/aw.log`.

## systemd user-unit patterns

- Every cron job = a `Type=oneshot` `.service` + an `OnCalendar` `.timer` with
  `Persistent=true` (catches up after downtime). Always-on services =
  `Type=simple` + `Restart=on-failure` + `WantedBy=default.target`.
- Units use `%h` for $HOME and assume the suite at `~/systems`.
- Deploy flow: edit unit in `systemd/`, run `bash systemd/install.sh`
  (copies to `~/.config/systemd/user/`, daemon-reload, `enable --now` every
  timer). Idempotent. NEVER hand-edit only the live copy — it gets clobbered.
- **Repo vs live drift:** `systemd/` here holds only this suite's units. Live
  `~/.config/systemd/user/` also has units owned elsewhere (fable-resume,
  iteration-suggestions, raw-ingest-scan, qrevo-watch, coach-*,
  tablet-brief, hermes-gateway, camofox, creative-command-center, tablet-dash,
  agentic-bots, litellm, visionclaw-shim). Check `systemctl --user list-timers
  --all` for ground truth, not the README table (e.g. research-deepdive.service
  now runs the lanes engine, not deepdive.sh).
- **Cgroup kill gotcha:** a tmux session / background child spawned directly from
  a oneshot service DIES when the service exits — the whole cgroup is reaped.
  To launch something that outlives the oneshot, detach it into its own
  transient unit:
  `systemd-run --user --unit <name> --collect bash -c '<cmd> >> log 2>&1'`
  (`--collect` garbage-collects the unit after exit so reruns don't hit
  "unit already exists"). This is exactly what `fable-resume/resume.sh` does.
- Guard against double-launch with an ANCHORED pgrep (`pgrep -f "^bash .*driver.sh"`)
  — unanchored patterns false-match stray tmux command strings — plus
  `systemctl --user is-active <unit>`.
- Timers get no login environment: no `~/.local/bin` on PATH, no `~/.hermes/.env`.
  Every runner exports its own PATH and sources its own env. A headless job that
  exits 127 = PATH problem; 203/EXEC = lost exec bit (has happened after repo
  renames — `chmod +x` and commit).
- Timer slots are deliberately staggered through the night (00:30–08:30);
  put new heavy jobs in a free slot, early morning, before the report crons
  that consume their output.

## Headless claude conventions

- Invoke via the wrapper `/usr/local/bin/claude-max` (root-owned; sudo to edit).
  It: exits 0 early if `~/.claude/PAUSE_CLAUDE_BG` exists (manual pause flag —
  ALL headless claude crons obey it; usage-guard, which set it, was removed 2026-11-17), unsets ANTHROPIC_API_KEY (Max OAuth
  subscription, no per-token cost), sets CLAUDE_CONFIG_DIR, and prepends
  `~/.local/bin` to PATH (claude is a native user-local install; the root npm
  global was removed 2026-06-18).
- Prompt goes via **STDIN**, never as a positional arg after `--allowed-tools`
  (it's variadic and eats the prompt):
  `claude-max --print --model claude-sonnet-4-6 --dangerously-skip-permissions --allowed-tools "Read Write Bash Glob Grep" < prompt.md > out.md`
- Interactive-style runs (fable driver) use `claude -p "$prompt" --model X
  --dangerously-skip-permissions < /dev/null` — the `</dev/null` matters or the
  job can hang on a tty read.
- `--dangerously-skip-permissions` is required headless (no one to approve).
  Bound the blast radius with `--allowed-tools` instead.
- Wrap in `timeout` (1500–3600s). Validate output (non-empty + starts with an
  `# ` H1), retry up to 3x, land atomically from a tmp file. Keep a
  deterministic non-LLM fallback where the artifact MUST land (see
  atria-weekly's python diff), and/or `lib/hermes_fallback.sh`.
- Model discipline: Sonnet (`claude-sonnet-4-6`) for cron agents/reports (cap
  discipline); bigger models only where a human queued the task (fable driver).
- No usage guard runs (removed 2026-11-17; the account has no 5h window now). Limit-hit runs
  exit nonzero with "usage limit" in output — treat as transient (retry/sleep),
  not as failure. A `claude -p` run that emits ZERO output with rc 0 is the
  known silent failure mode — that's what the validate-retry loop is for.
- Long outputs (reports): `--output-format text` returns ONLY the last assistant
  turn. If thinking eats the output cap, Claude Code auto-continues and text mode
  silently drops everything before the seam (sha-weekly-report lost 3/3 attempts
  2026-10-12). Use `--output-format stream-json --verbose` + stitch every text
  block (`stitch_stream` in sha-weekly-report/run_report.sh) and/or
  `CLAUDE_CODE_MAX_OUTPUT_TOKENS=64000`.
- OAuth health: `box-doctor/claude-auth-check.sh` (live probe + refresh-token
  expiry warning, hard ~30d cliff). Runs 21:30 via `claude-auth-check.timer`
  (alerts #ops-log ahead of the night batch) and inside box-doctor. Dead auth
  fix = ssh the box, `claude /login`.
- Headless auth since 2026-11-06: a 1-year `claude setup-token` token
  (CLAUDE_CODE_OAUTH_TOKEN) sits in `~/.config/environment.d/60-claude-oauth.conf`
  and the user manager env, so every user service/timer uses it instead of the
  ~30d login (services started earlier need a restart). Headless only: interactive
  claude with it set hits the onboarding screen. Renew before ~2027-11-06; details in
  memory reference_box_claude_setup.
- One-shot headless runs must finish synchronously — never background a child
  and "wait for a notification" (there is none; two fable agents died this way).
- Hook opt-out for crons where relevant: `export RTK_HOOK_OFF=1`.
- Best-effort `lessons_capture` (task-lessons/lib.sh) at the end of runners:
  `|| true`, never changes the job's exit code.

## Fleet networking (what code here actually needs)

Full manual = the `fleet-control` skill. Load-bearing subset for this repo:

- **Tailscale IPs, not mDNS.** From the box, `mac`/`*.local` do NOT resolve.
  Mac = `100.68.166.21` (ssh key `~/.ssh/id_ed25519_mac`, user tomas).
  This box = `100.107.26.69` / MagicDNS `tomas-agent-box`.
  Always `-o BatchMode=yes -o ConnectTimeout=5` + `timeout N` around ssh/rsync
  in cron paths, `|| true` if best-effort.
- **Per-host ssh keys/aliases** live in `~/.ssh/config` — use the alias
  (`github-personal`, `nobara`, key-pinned Mac), never assume the default key.
- **Tablet** (Lenovo P11 Pro) is LAN adb at `192.168.1.89` (LAN moved to 192.168.1.x on 2026-10-31; port rotates across
  reboots — rediscover the serial like `tablet-screen.sh` does).
- **Alerts (Discord; Tomas 2026-09-18 reversed the Telegram-only rule of 2026-08-31):**
  box alerts go to Discord #ops-log via `~/systems/lib/discord-notify.sh "Title"
  "body" [priority]`; agent-facing feeds (digests Tomas replies to) go to the
  owning bot's channel via `~/systems/lib/discord-post.sh <channel-id> <TOKEN_VAR>
  [file]`. `tg-notify.sh` and `tg-post.sh` are now shims to these, so old callers
  keep working; do not add new Telegram callers. ntfy remains only for phone
  topics (`tomas-ph-1ea8ac8e`).
- **No creative-strategy pings Sat/Sun (Tomas 2026-10-10):** any job posting
  Shameless/creative signal (#creative, Creative Feed, ClickUp/phone pushes) must
  stay silent on weekends and let Monday's run catch up. Precedents:
  launch-details-scan (state deferral), fatigue-sentinel (stateless skip),
  compliance-scrub (Monday 73h window). Infra alerts to #ops-log are exempt.
- **Creds live OUTSIDE the repo:** BQ SA `~/.config/gcloud/ejam-dwh-sa.json`,
  ClickUp `~/.config/clickup/pk` (600), provider keys `~/.hermes/.env`, Atria
  `~/.config/atria/key`, gbrain `~/.gbrain/.pgurl`. Guard-check them at the top
  of every runner and fail loud. Never commit secrets.

## Git

- Remote: `git@github-personal:Prop-droid/box-systems.git` (private). The
  `github-personal` ssh alias is REQUIRED — plain `github.com` resolves to the
  wrong account's key.
- Commit style: `type(scope): imperative summary` — e.g. `feat(compliance-eval):`,
  `fix(comments-digest):`, `infra:`. Before any risky live change, land a
  `baseline before <thing>` commit; after, the change commit. Keep commits
  scoped per subsystem.
- `.gitignore` keeps run artifacts out; logs go to `~/Library/Logs/<job>/` or
  `<dir>/logs/` (both gitignored patterns) — yes, `~/Library/Logs` on Linux is
  a plain dir kept for Mac-script parity.

## VERIFY

Run the relevant block after touching a subsystem. Green = safe to walk away.

```bash
# scheduling ground truth + anything failed
systemctl --user list-timers --all | grep -v n/a
systemctl --user --failed
journalctl --user -u <job>.service -n 50   # last run's output

# whole-estate health (safe, sends one ntfy)
bash ~/systems/watchdog/box-watchdog.sh

# per-subsystem dry runs
PERF_DRY_RUN=1 python3 ~/systems/bq-clickup-perf/bq_to_clickup_perf.py
AUTOFILL_LINT=1 python3 ~/systems/launch-autofill/autofill.py
~/systems/fatigue-sentinel/run_sentinel.sh --dry-run
DRY_RUN=1 bash ~/systems/iteration-suggestions/run.sh
bash ~/systems/research-agent/bin/deepdive.sh --dry-run
node --test ~/systems/research-agent/lanes/score.test.mjs ~/systems/research-agent/lanes/tag.test.mjs
python3 ~/systems/compliance-eval/test_scorer.py
cd ~/systems/creative-feedback && python3 test_keep_best_gate.py && python3 test_decisions_unpromoted.py
bash ~/systems/fable-resume/resume.sh; echo "rc=$? (0 = no-op or launched)"
curl -s localhost:8092 >/dev/null && echo md-server OK

# headless claude plumbing (cheap end-to-end probe)
echo 'Reply with exactly: OK' | /usr/local/bin/claude-max --print --model claude-sonnet-4-6

# after editing units
bash ~/systems/systemd/install.sh
```

Manual-run cautions: `gbrain-weekly` spends up to $5; `agents/run_agents.sh`
and `sha-weekly-report/run_report.sh` burn Claude window tokens;
`winners-refresh`/`bq-clickup-perf` (without PERF_DRY_RUN) write to ClickUp.
