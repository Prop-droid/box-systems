# Conventions: systemd units, headless claude, fleet networking

Moved unchanged from `~/systems/CLAUDE.md` on 2026-12-06. `CLAUDE.md` routes here.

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
