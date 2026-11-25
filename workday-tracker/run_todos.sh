#!/bin/bash
# Workday tracker: ClickUp to-dos for the CCC /calls page (read-only + one headless Claude pass, no tools).
# systemd: workday-todos.timer. Data outside git in ~/.local/share/workday-tracker/.
set -uo pipefail
DIR="$HOME/systems/workday-tracker"
mkdir -p "$DIR/logs"
[ -r "$HOME/.config/clickup/pk" ] || { echo "$(date -Is) FAIL: ClickUp token missing" >> "$DIR/logs/todos.log"; exit 1; }
cd "$DIR" || exit 1
# Screen time from ActivityWatch on the Mac (work hours, calls counted as work). Best effort:
# a sleeping Mac is normal and never fails this job.
timeout 240 /usr/bin/python3 "$DIR/aw_day.py" >> "$DIR/logs/aw.log" 2>&1 || true
timeout 1500 /usr/bin/python3 "$DIR/clickup_todos.py" >> "$DIR/logs/todos.log" 2>&1
