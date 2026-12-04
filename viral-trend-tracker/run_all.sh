#!/usr/bin/env bash
# VTT nightly ingest — all lanes, sequentially. One lane failing must not block
# the others; the job is red only if EVERY lane failed. Timers get no login env,
# so export PATH (tw/rdt/yt-dlp live in ~/.local/bin) and VTT_DIR here.
set -uo pipefail
cd "$(dirname "$0")"
export PATH="$HOME/.local/bin:/usr/bin:/bin"
export VTT_DIR="${VTT_DIR:-$HOME/brain/projects/2026-08/viral-trend-tracker}"

ok=0
failed=""
lanes="ingest_reddit ingest_x ingest_youtube ingest_ads ingest_trends"
# TikTok lane is WEEKLY (Monday, ahead of the 07:00 digest + 10:30 trend-gap): nightly
# runs ($0.23 each, ~$7/mo) overran the $5 Apify free tier and 403'd the lane for
# 16 nights (2026-11-08..23). The actor returns a 7-day window, so one pull a week
# covers the week (Tomas 2026-12-02). CCC must treat tiktok as a weekly lane.
[ "$(date +%u)" = "1" ] && lanes="ingest_tiktok $lanes"
# Outlier lane is WEEKLY too (Monday, last): post-level outliers vs the creator's own
# baseline, YouTube via yt-dlp ($0) + TikTok via Apify (~$0.06, skipped over $4 used).
# Writes $VTT_DIR/outliers/, feeds the 07:00 digest block. ~12 min (Tomas 2026-12-04).
[ "$(date +%u)" = "1" ] && lanes="$lanes ingest_outliers"
# Amazon lane is MONTHLY (1st of the month): nightly runs (~$0.40 each) ate the
# whole $5 Apify free-tier credit and killed the TikTok lane too (Tomas 2026-09-07).
[ "$(date +%d)" = "01" ] && lanes="$lanes ingest_amazon"
total=$(echo $lanes | wc -w)
for lane in $lanes; do
  echo "== $lane =="
  # ingest_x waits out one X rate-limit window (15 min) to reach the whole watchlist.
  limit=900; [ "$lane" = ingest_x ] && limit=3000
  [ "$lane" = ingest_outliers ] && limit=1800
  if timeout "$limit" python3 "$lane.py"; then
    ok=$((ok + 1))
  else
    echo "$lane FAILED (rc=$?)"
    failed="$failed $lane"
  fi
done
echo "VTT ingest: $ok/$total lanes ok"
# A dead lane is invisible to the watchdog (the job exits 0 while any lane
# works) and CCC keeps scoring its old nights: reddit wrote 0 rows for six
# nights (2026-10-27..11-01) before a review caught it. Alert #ops-log per run.
if [ -n "$failed" ]; then
  bash "$HOME/systems/lib/discord-notify.sh" "vtt-ingest: lane FAILED —$failed" \
    "$ok/$total lanes ok on $(date +%F). Failed lanes wrote 0 rows; CCC Trends marks them stale after 2 nights. Details: journalctl --user -u vtt-ingest.service -n 80" high || true
fi
[ "$ok" -ge 1 ] && exit 0 || exit 1
