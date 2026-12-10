#!/bin/bash
# Transcript backup: copy every Claude Code session transcript on the box to the Mac.
# Before this (2026-12-10) the transcripts lived on one disk only.
#
#   live     ~/.claude/projects/**/*.jsonl          -> mac:~/Backups/agent-box-claude/live/
#   archive  ~/.claude/archive/projects/**/*.jsonl.gz -> mac:~/Backups/agent-box-claude/archive/
#
# Nothing on the box is changed. rsync runs WITHOUT --delete, so a file lost on the box
# stays on the Mac. One prune on the Mac: a raw live copy goes away only after its .gz
# is in the Mac archive dir (the janitor moved it), so the Mac holds each session once.
#
# The Mac sleeps. An unreachable Mac is a skip (exit 0), not a failure; the job alerts
# #ops-log only when no run has succeeded for STALE_H hours. Timer: transcript-backup.timer.
#   DRY_RUN=1 backup_to_mac.sh   -> rsync --dry-run, no prune, no state write
set -uo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

HOST="${BACKUP_HOST:-mac}"                       # ssh alias -> Tailscale IP, key pinned
DEST="${BACKUP_DEST:-Backups/agent-box-claude}"  # relative to the Mac home dir
STALE_H="${STALE_H:-72}"
DRY="${DRY_RUN:-0}"
LIVE="$HOME/.claude/projects"
ARCH="$HOME/.claude/archive/projects"
STATE="$HOME/systems/.state/transcript-backup.last-ok"
NOTIFY="$HOME/systems/lib/discord-notify.sh"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=8"

stale_alert() {  # $1 = reason
  local last=0 now age
  [ -f "$STATE" ] && last=$(stat -c %Y "$STATE")
  now=$(date +%s); age=$(( (now - last) / 3600 ))
  if [ "$last" -eq 0 ] || [ "$age" -ge "$STALE_H" ]; then
    [ "$DRY" = "1" ] || bash "$NOTIFY" "transcript-backup stale" \
      "No transcript backup to $HOST for ${age}h ($1). Wake the Mac or run ~/systems/transcript-janitor/backup_to_mac.sh" high || true
  fi
}

if ! timeout 20 ssh $SSH_OPTS "$HOST" "mkdir -p '$DEST/live' '$DEST/archive'" 2>/dev/null; then
  echo "transcript-backup: skip, $HOST unreachable"
  stale_alert "$HOST unreachable"
  exit 0
fi

RS=(rsync -a -z --prune-empty-dirs --timeout=120 -e "ssh $SSH_OPTS")
[ "$DRY" = "1" ] && RS+=(--dry-run)
rc=0
# live: raw session transcripts only (no memory/*.md, no tool-result blobs)
timeout 3000 "${RS[@]}" --exclude='/*/memory/' --include='*/' --include='*.jsonl' --exclude='*' \
  "$LIVE/" "$HOST:$DEST/live/" || rc=$?
if [ -d "$ARCH" ]; then
  timeout 3000 "${RS[@]}" --include='*/' --include='*.jsonl.gz' --exclude='*' \
    "$ARCH/" "$HOST:$DEST/archive/" || rc=$?
fi
# rc 24 = "some files vanished": a session ended or the janitor moved a file mid-copy. Not a fault.
[ "$rc" -eq 24 ] && rc=0
if [ "$rc" -ne 0 ]; then
  echo "transcript-backup: rsync failed rc=$rc" >&2
  stale_alert "rsync rc=$rc"
  exit 1
fi
[ "$DRY" = "1" ] && { echo "transcript-backup: DRY RUN ok"; exit 0; }

# Mac-side prune: drop a raw live copy once its verified .gz sits in the Mac archive dir.
# The script goes over stdin to bash, so the Mac login shell (zsh) never parses it.
report=$(timeout 600 ssh $SSH_OPTS "$HOST" bash -s -- "$DEST" <<'REMOTE' 2>/dev/null
cd "$HOME/$1" || exit 1
n=0
while IFS= read -r -d '' g; do
  r="live/${g#archive/}"; r="${r%.gz}"
  if [ -f "$r" ] && gzip -t -- "$g" 2>/dev/null; then rm -f -- "$r" && n=$((n+1)); fi
done < <(find archive -name '*.jsonl.gz' -print0)
live=$(find live -name '*.jsonl' | wc -l | tr -d ' ')
arch=$(find archive -name '*.jsonl.gz' | wc -l | tr -d ' ')
echo "live $live files, archive $arch files, $(du -sh . | cut -f1 | tr -d ' ') on disk, pruned $n raw copies"
REMOTE
) || report="copied, but the Mac-side prune/report step failed"

mkdir -p "$(dirname "$STATE")"; date '+%F %T' > "$STATE"
echo "transcript-backup: ok -> $HOST:~/$DEST ($report)"
