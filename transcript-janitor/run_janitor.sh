#!/bin/bash
# Transcript janitor: gzip + archive Claude Code session transcripts older than 30 days.
# Never deletes without a verified archive copy; never touches memory/ dirs (*.md) —
# only *.jsonl session files. Called weekly by agents/run_agents.sh (Sun 05:30).
#   DRY_RUN=1 run_janitor.sh   -> count only, change nothing
#
# 2026-12-10: project dirs start with "-" (-home-tomas...), so the old `dirname "$rel"`
# read them as options, mkdir got nothing, the gzip redirect failed, and the run still
# printed "archived N" and exited 0. Nothing was archived from August to December.
# Now: `--` on every path call, gzip -t before rm, count real successes, exit 1 on a miss.
# The CLI's own 30-day delete is off (cleanupPeriodDays in ~/.claude/settings.json), so
# this script is the only thing that moves transcripts out of the live dir.
set -uo pipefail

SRC="$HOME/.claude/projects"
DST="$HOME/.claude/archive/projects"
DAYS="${JANITOR_DAYS:-30}"
DRY="${DRY_RUN:-0}"

before=$(du -sm -- "$SRC" | awk '{print $1}')
count=0; failed=0
while IFS= read -r -d '' f; do
  rel="${f#"$SRC"/}"
  out="$DST/$rel.gz"
  if [ "$DRY" = "1" ]; then count=$((count+1)); continue; fi
  if mkdir -p -- "$(dirname -- "$out")" \
     && gzip -c -- "$f" > "$out.tmp" \
     && gzip -t -- "$out.tmp" \
     && mv -f -- "$out.tmp" "$out"; then
    touch -r "$f" -- "$out"   # keep the session's own date on the archive copy
    rm -- "$f"
    count=$((count+1))
  else
    rm -f -- "$out.tmp"
    failed=$((failed+1))
    echo "janitor: FAILED to archive $rel" >&2
  fi
done < <(find "$SRC" -name '*.jsonl' -mtime +"$DAYS" -not -path '*/memory/*' -print0 2>/dev/null)
after=$(du -sm -- "$SRC" | awk '{print $1}')

if [ "$DRY" = "1" ]; then
  echo "janitor: DRY RUN, $count transcripts (>${DAYS}d) would be archived, live dir ${before}M"
  exit 0
fi
echo "janitor: archived $count transcripts (>${DAYS}d), $failed failed, ${before}M -> ${after}M"
[ "$failed" -eq 0 ]
