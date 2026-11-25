#!/bin/bash
# Workday tracker: daily ClickUp counts for yesterday (read-only). systemd: workday-tracker.timer
# Data lives outside git in ~/.local/share/workday-tracker/ (channel names of colleagues: never commit).
set -uo pipefail
DIR="$HOME/systems/workday-tracker"
mkdir -p "$DIR/logs"
[ -r "$HOME/.config/clickup/pk" ] || { echo "$(date -Is) FAIL: ClickUp token missing" >> "$DIR/logs/run.log"; exit 1; }
{
  echo "=== $(date -Is)"
  timeout 1500 /usr/bin/python3 "$DIR/clickup_day.py"
} >> "$DIR/logs/run.log" 2>&1
