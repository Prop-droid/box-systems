#!/usr/bin/env python3
"""VTT outlier lane (weekly, Monday). Post-level, not term-level: finds videos that
beat their own creator's usual views, so a format that works shows up even on a
small account. The heat lanes answer "which topic is hot"; this answers "which
post is the muse".

YouTube (yt-dlp, no key, $0): search each watchlist term, then read the creator's
latest uploads in the same tab (Shorts or Videos). baseline = median views of the
creator's other recent posts; multiple = post views / baseline. Keep >= MIN_MULT.
Rank = ln(multiple) * ln(baseline), so 5x on a big creator beats 20x on a 50-view
channel (formula from disit-tech/viral-scout, MIT).

TikTok (Apify xmolodtsov/tiktok-search-scraper, $0.0003/post): keyword search over
TIKTOK_TERMS, posts from the last 30 days. baseline = the creator's follower count
(a per-creator median needs one profile scrape per creator; the $5 Apify free tier
cannot carry that). Free-plan limits set by the actor's developer: 100 results per
run, 20 runs per month. Two runs a week = 8 runs, about $0.06 a week. Skipped (not
failed) when the Apify month is already over APIFY_SKIP_USD.

Writes $VTT_DIR/outliers/<platform>-<date>.jsonl. The subfolder is deliberate:
CCC's lib/vttServer.ts DAILY_RE reads every <a>-<b>-<date>.jsonl in $VTT_DIR as a
heat lane, and these rows are not heat.

Run:  python3 ingest_outliers.py            write + exit 1 if < MIN_SCORED creators
      python3 ingest_outliers.py --dry-run  print the top 10, write nothing
      python3 ingest_outliers.py --only=youtube|tiktok   one platform
      python3 ingest_outliers.py --digest-block   print the Monday digest block
"""
import json
import math
import os
import statistics
import subprocess
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone

from vtt_common import VTT_DIR, load_watchlist, relevant

OUT_DIR = VTT_DIR / "outliers"
PER_TERM = 20
MIN_VIEWS = 10_000      # floor before any creator lookup: skips most channels, keeps the run short
MIN_MULT = 3.0
BASELINE_N = 30         # creator's latest uploads read for the median
MIN_BASELINE = 5        # fewer other posts than this = no trustworthy "usual"
MAX_CHANNELS = 200
MIN_SCORED = 20         # exit gate: fewer scored creators = the lane is broken
MAX_AGE_DAYS = 90       # flat search has no upload date; checked per kept post
MAX_DATE_LOOKUPS = 60
KEEP = 20
SHORT_MAX_S = 180
TIKTOK_ACTOR = "xmolodtsov~tiktok-search-scraper"
# Candy-first subset of the watchlist: 2 runs x 5 terms x 20 posts fits the actor's free plan.
TIKTOK_TERMS = ["high fiber candy", "low sugar candy", "healthy candy", "sugar free candy",
                "protein candy", "fibermaxxing", "high fiber snacks", "candy salad",
                "swedish candy", "late night snacks"]
TIKTOK_PER_TERM = 20
TIKTOK_MIN_FOLLOWERS = 500   # below this, views/followers is noise
TIKTOK_MIN_ROWS = 20         # exit gate: fewer posts back = the actor is broken
APIFY_SKIP_USD = 4.00        # of the $5 free tier; the weekly hashtag lane needs the rest
APIFY_TOKEN_FILE = os.path.expanduser("~/.config/apify/token")
BLOCK_PER_PLATFORM = {"tiktok": 3, "youtube": 2}   # scores are not comparable across baselines
BLOCK_MAX_AGE_DAYS = 7


def ytdlp_json(args, timeout):
    try:
        r = subprocess.run(["yt-dlp", *args, "--dump-json", "--no-warnings"],
                           capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        print(f"FAIL yt-dlp {args[0]}: {e}", file=sys.stderr)
        return []
    out = []
    for line in r.stdout.splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def yt_candidates():
    """id -> candidate, deduped across terms; only relevant posts over the view floor."""
    cands = {}
    for term in load_watchlist():
        for d in ytdlp_json([f"ytsearch{PER_TERM}:{term}", "--flat-playlist"], 90):
            views = int(d.get("view_count") or 0)
            vid, ch = d.get("id"), d.get("channel_id")
            if not vid or not ch or views < MIN_VIEWS:
                continue
            if not relevant(term, d.get("title", ""), d.get("channel", "")):
                continue
            c = cands.setdefault(vid, {
                "id": vid, "title": (d.get("title") or "")[:160], "views": views,
                "channel_id": ch, "creator": d.get("channel") or "",
                "duration": d.get("duration") or 0, "terms": []})
            if term not in c["terms"]:
                c["terms"].append(term)
    return cands


_tabs = {}


def creator_tab(channel_id, tab):
    """[(id, views)] for the creator's latest uploads in one tab; cached per run."""
    key = (channel_id, tab)
    if key not in _tabs:
        rows = ytdlp_json([f"https://www.youtube.com/channel/{channel_id}/{tab}",
                           "--flat-playlist", "--playlist-end", str(BASELINE_N)], 60)
        _tabs[key] = [(d.get("id"), int(d.get("view_count") or 0)) for d in rows if d.get("id")]
    return _tabs[key]


def yt_baseline(c):
    """(median of the creator's other recent posts, tab) or (None, None).
    The post must be among the latest BASELINE_N uploads of its own tab: that keeps
    Shorts compared with Shorts, and drops old posts that search still ranks."""
    first = "shorts" if c["duration"] <= SHORT_MAX_S else "videos"
    for tab in (first, "videos" if first == "shorts" else "shorts"):
        rows = creator_tab(c["channel_id"], tab)
        if any(i == c["id"] for i, _ in rows):
            others = [v for i, v in rows if i != c["id"] and v > 0]
            if len(others) >= MIN_BASELINE:
                return statistics.median(others), tab
            return None, None
    return None, None


def yt_age_days(vid):
    d = ytdlp_json([f"https://www.youtube.com/watch?v={vid}", "--skip-download"], 60)
    up = d[0].get("upload_date") if d else None
    if not up:
        return None
    return (date.today() - datetime.strptime(up, "%Y%m%d").date()).days


def run_youtube():
    """-> (rows, scored creator count)."""
    cands = sorted(yt_candidates().values(), key=lambda c: -c["views"])
    print(f"youtube: {len(cands)} candidates over {MIN_VIEWS} views", file=sys.stderr)
    scored, hits, channels = set(), [], set()
    for c in cands:
        if c["channel_id"] not in channels and len(channels) >= MAX_CHANNELS:
            continue
        channels.add(c["channel_id"])
        base, tab = yt_baseline(c)
        if not base:
            continue
        scored.add(c["channel_id"])
        mult = c["views"] / base
        if mult >= MIN_MULT:
            hits.append((math.log(mult) * math.log(max(base, 2)), mult, base, tab, c))
    hits.sort(key=lambda h: -h[0])
    today = date.today().isoformat()
    rows, lookups, kept_creators = [], 0, set()
    for score, mult, base, tab, c in hits:
        if len(rows) >= KEEP or lookups >= MAX_DATE_LOOKUPS:
            break
        if c["channel_id"] in kept_creators:   # one post per creator: the best one
            continue
        lookups += 1
        age = yt_age_days(c["id"])
        if age is not None and age > MAX_AGE_DAYS:
            continue
        kept_creators.add(c["channel_id"])
        url = (f"https://www.youtube.com/shorts/{c['id']}" if tab == "shorts"
               else f"https://www.youtube.com/watch?v={c['id']}")
        rows.append({
            "date": today, "platform": "youtube", "format": tab, "terms": c["terms"],
            "title": c["title"], "url": url, "views": c["views"], "creator": c["creator"],
            "creator_url": f"https://www.youtube.com/channel/{c['channel_id']}/{tab}",
            "baseline": int(base), "baseline_kind": f"median_last_{BASELINE_N}",
            "multiple": round(mult, 1), "score": round(score, 2), "age_days": age})
    print(f"youtube: {len(scored)} creators scored, {len(hits)} at >= {MIN_MULT}x, "
          f"{len(rows)} kept (<= {MAX_AGE_DAYS}d old)", file=sys.stderr)
    return rows, len(scored)


def apify(path, body=None, timeout=240):
    tok = os.environ.get("APIFY_TOKEN") or open(APIFY_TOKEN_FILE).read().strip()
    sep = "&" if "?" in path else "?"
    req = urllib.request.Request(
        f"https://api.apify.com/v2/{path}{sep}token={tok}",
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def run_tiktok():
    """-> (rows, posts returned), or (None, 0) when skipped for budget."""
    used = apify("users/me/limits")["data"]["current"]["monthlyUsageUsd"]
    if used > APIFY_SKIP_USD:
        print(f"tiktok: SKIPPED, Apify month at ${used:.2f} (> ${APIFY_SKIP_USD:.2f})", file=sys.stderr)
        return None, 0
    items = []
    for i in range(0, len(TIKTOK_TERMS), 5):
        batch = TIKTOK_TERMS[i:i + 5]
        try:
            items += apify(f"acts/{TIKTOK_ACTOR}/run-sync-get-dataset-items?maxTotalChargeUsd=0.05", {
                "keywords": batch, "maxItems": 100, "maxItemsPerKeyword": TIKTOK_PER_TERM,
                "dateRange": "THIS_MONTH", "location": "US"})
        except Exception as e:
            print(f"FAIL tiktok {batch}: {e}", file=sys.stderr)
    today, now = date.today().isoformat(), datetime.now(timezone.utc)
    best = {}  # creator -> best row (one post per creator)
    for it in items:
        ch = it.get("channel") or {}
        views, fol, user = int(it.get("views") or 0), int(ch.get("followers") or 0), ch.get("username")
        if not user or not it.get("postPage") or views < MIN_VIEWS or fol < TIKTOK_MIN_FOLLOWERS:
            continue
        # Full caption incl. hashtags must carry a term word: drops off-topic and most non-English posts.
        if not relevant(it.get("keyword") or "", it.get("title") or ""):
            continue
        mult = views / fol
        if mult < MIN_MULT:
            continue
        try:
            age = (now - datetime.fromisoformat(it["uploadedAtFormatted"].replace("Z", "+00:00"))).days
        except (KeyError, ValueError, AttributeError):
            age = None
        row = {
            "date": today, "platform": "tiktok", "format": "short", "terms": [it.get("keyword") or ""],
            "title": " ".join((it.get("title") or "").split())[:160], "url": it["postPage"],
            "views": views, "creator": f"@{user}", "creator_url": f"https://www.tiktok.com/@{user}",
            "baseline": fol, "baseline_kind": "followers", "multiple": round(mult, 1),
            "score": round(math.log(mult) * math.log(fol), 2), "age_days": age}
        if user not in best or row["score"] > best[user]["score"]:
            best[user] = row
    rows = sorted(best.values(), key=lambda r: -r["score"])[:KEEP]
    print(f"tiktok: {len(items)} posts back, {len(rows)} kept at >= {MIN_MULT}x followers", file=sys.stderr)
    return rows, len(items)


def write_rows(platform, rows):
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{platform}-{date.today().isoformat()}.jsonl"
    tmp = out.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    tmp.rename(out)
    print(f"{out}: {len(rows)} outliers", file=sys.stderr)


def fmt_views(n):
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}K" if n >= 1000 else str(n)


def line(r):
    return (f"{r['multiple']:.0f}x · {fmt_views(r['views'])} views · {r['platform']} · "
            f"{r['creator']}: {r['title'][:70]} {r['url']}")


def show(rows):
    for r in rows[:10]:
        print(f"{line(r)}  [usual {fmt_views(r['baseline'])} ({r['baseline_kind']}), "
              f"age {r['age_days']}d, {r['creator_url']}]")


def digest_block():
    """Deterministic block for run_digest.sh (never LLM-written). Bullets must NOT
    start with bold: trend_gap.py reads '- **term**' bullets as trend flags."""
    cutoff = (date.today() - timedelta(days=BLOCK_MAX_AGE_DAYS)).isoformat()
    latest = {}  # platform -> newest fresh file
    if OUT_DIR.is_dir():
        for p in sorted(OUT_DIR.glob("*-????-??-??.jsonl")):
            platform, day = p.stem.split("-", 1)
            if day >= cutoff:
                latest[platform] = p
    rows = []
    for platform, n in BLOCK_PER_PLATFORM.items():
        if platform in latest:
            prows = [json.loads(l) for l in latest[platform].read_text().splitlines() if l.strip()]
            rows += sorted(prows, key=lambda r: -r["score"])[:n]
    print("\n🚀 **Outlier posts** (views vs the creator's usual)")
    if not rows:
        print("- No data this week: the outlier lane did not write a file.")
        return
    for r in rows:
        print("- " + line(r))


def main():
    if "--digest-block" in sys.argv:
        return digest_block()
    dry = "--dry-run" in sys.argv
    only = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--only=")), None)
    failed = []
    if only in (None, "youtube"):
        rows, scored = run_youtube()
        show(rows) if dry else write_rows("youtube", rows)
        if scored < MIN_SCORED:
            failed.append(f"youtube: only {scored} creators scored (< {MIN_SCORED})")
    if only in (None, "tiktok"):
        try:
            rows, posts = run_tiktok()
        except Exception as e:
            rows, posts = [], 0
            print(f"FAIL tiktok: {e}", file=sys.stderr)
        if rows is not None:   # None = budget skip, not a failure
            show(rows) if dry else write_rows("tiktok", rows)
            if posts < TIKTOK_MIN_ROWS:
                failed.append(f"tiktok: only {posts} posts back (< {TIKTOK_MIN_ROWS})")
    if failed:
        print("FAIL: " + "; ".join(failed), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
