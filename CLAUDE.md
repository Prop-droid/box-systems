# ~/systems — box automation estate

Canonical home for every cron/agent job on the 24/7 agent box (Debian 13,
`systemctl --user`, NOT launchd — ignore Mac-era plist/Google Drive comments
still in some headers). Git repo, pushed to private `Prop-droid/box-systems`.
Edit scripts HERE only; the old `~/sha-systems` two-copy model is retired.

**This file routes. Detail lives in `docs/`.** Keep this file under 8 KB: put
new detail in a `docs/` file and add one name or one row here. Per-dir
READMEs/SETUP.md have depth.

## Read before you act

Read the matching file before the task. Do not work from memory of it.

| Task | Read first |
|---|---|
| Touch, run, debug or add a subsystem: schedule, entry script, dry run, known traps | its entry in `docs/subsystem-map.md` (search for `**<dir>/**`) |
| Write or edit a systemd unit or timer; write a runner that calls headless claude; ssh, tablet, alerts or creds in a job | `docs/conventions.md` |
| Prove a change works | the VERIFY block below |

A headless cron agent that only writes a report does not need these files.

## Subsystems (names only; detail in `docs/subsystem-map.md`)

- **Data pipelines (BQ / ClickUp / Atria):** bq-clickup-perf, launch-autofill,
  winners-refresh, comments-digest, compliance-scrub (RETIRED), fatigue-sentinel,
  creator-intel, trybe-review, atria-weekly, viral-trend-tracker
  (trend_gap.py, ingest_outliers.py)
- **Research agent:** research-agent (bin/monitor.sh, bin/deepdive.sh, lanes/)
- **Reports & synthesis (headless claude):** sha-weekly-report,
  iteration-suggestions, agents, gbrain-weekly
- **Feedback / lessons loops (write proposals, never canon):** creative-feedback,
  task-lessons, compliance-eval
- **Infra / guards:** watchdog, fable-resume, fable-window, account-firewall,
  brain-push, transcript-janitor, laya, md-server, litellm (DORMANT), lib,
  tablet-night-mode.sh, tablet-disabled-watch.sh, wispr-calls, workday-tracker

When you add or change a subsystem, write its entry in `docs/subsystem-map.md`
and add its name to the list above.

## Always-on guards

These repeat the highest-cost rules from the detail files, so they hold even
when a detail file is not loaded.

- Deploy units with `bash systemd/install.sh`. NEVER hand-edit only the live
  copy in `~/.config/systemd/user/`.
- When you ADD a timer, add it to `watchdog/box-watchdog.sh` TIMERS and
  `watchdog/jobs.conf`.
- Headless claude: call `/usr/local/bin/claude-max`, send the prompt via STDIN,
  wrap it in `timeout`, and validate the output.
- Timers get no login environment. Every runner exports its own PATH and
  sources its own env.
- No creative-strategy pings Sat/Sun. Infra alerts to #ops-log are exempt.
- Alerts go to Discord through `lib/discord-notify.sh` or `lib/discord-post.sh`.
  Do not add new Telegram callers.
- From the box use Tailscale IPs or ssh aliases, not mDNS.
- Creds live OUTSIDE the repo. Never commit secrets. Data for `wispr-calls/` and
  `workday-tracker/` stays in `~/.local/share/`, never in git.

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
