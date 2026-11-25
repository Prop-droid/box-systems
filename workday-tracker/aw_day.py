#!/usr/bin/env python3
"""Workday tracker, screen part: daily work time from ActivityWatch on the Mac.

Work time = time with keyboard or mouse input (ActivityWatch "not-afk")
          + idle time inside a call (Tomas 2026-11-24: "you should count them as active").
A call is seen from the window data: a Google Meet / Zoom / Teams / FaceTime window in
focus. Sightings less than CALL_GAP_MIN apart are one call; idle time between the first
and the last sighting counts as work.

READ-ONLY: reads the ActivityWatch API on the Mac over `ssh mac`. A sleeping Mac is
normal (exit 0, old rows stay). Each run recomputes the last DAYS days, so gaps heal.

Usage:
  aw_day.py              # last 7 days incl. today
  aw_day.py --days 3
Output (upsert by date): ~/.local/share/workday-tracker/aw_days.jsonl
  Aggregates only: hours, app names, site hosts, call titles. No window titles of other pages.
"""
import collections
import datetime as dt
import json
import re
import subprocess
import sys
import urllib.parse

import clickup_day as cu

DAYS = 7
CALL_GAP_MIN = 20        # two call-window sightings closer than this are the same call
CALL_IDLE_CAP_MIN = 90   # one idle stretch longer than this is not counted as call time
FOCUS_GAP_MIN = 5        # work blocks closer than this are one focus block
MIN_STAY_S = 10          # a shorter stay in an app is not counted as a switch
LIMIT_H = 7.0
OUT = cu.DATA / "aw_days.jsonl"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "mac"]
MEET_PATH = re.compile(r"^/[a-z]{3}-[a-z]{4}-[a-z]{3}")
CALL_APPS = {"zoom.us", "FaceTime", "Microsoft Teams", "Webex", "Around", "Slack Huddle"}


def mac_get(path):
    """GET on the Mac's ActivityWatch API. None when the Mac or the API is not reachable."""
    url = "http://localhost:5600/api/0/" + path
    try:
        r = subprocess.run(SSH + [f"curl -s -m 25 '{url}'"], capture_output=True, text=True, timeout=60)
        return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
    except (subprocess.TimeoutExpired, ValueError):
        return None


def span(e):
    s = dt.datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")).astimezone(cu.TZ)
    return s, s + dt.timedelta(seconds=e["duration"])


def union(iv):
    """Merge overlapping intervals."""
    out = []
    for s, e in sorted(iv):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        elif e > s:
            out.append((s, e))
    return out


def clip(iv, lo, hi):
    return [(max(s, lo), min(e, hi)) for s, e in iv if min(e, hi) > max(s, lo)]


def overlap(a, b):
    """Seconds that interval a spends inside the merged interval list b."""
    return sum(max(0.0, (min(a[1], e) - max(a[0], s)).total_seconds()) for s, e in b)


def secs(iv):
    return sum((e - s).total_seconds() for s, e in iv)


def call_title(d):
    """The call name when this window is a call, else None."""
    app, title, url = d.get("app") or "", d.get("title") or "", d.get("url") or ""
    if app in CALL_APPS:
        return f"{app} call"
    u = urllib.parse.urlparse(url)
    if u.netloc == "meet.google.com" and MEET_PATH.match(u.path):
        return re.sub(r"^Meet\s*[-–]\s*", "", title).strip() or "Google Meet"
    if title.startswith("Meet - ") and "Google Chrome" in app:
        return title[7:].strip()
    return None


def call_sessions(win):
    """[(start, end, title)] from call-window sightings. The title is the name seen for the longest time."""
    hits = sorted((s, e, t) for s, e, d in win for t in [call_title(d)] if t)
    out = []
    for s, e, t in hits:
        if out and (s - out[-1][1]).total_seconds() <= CALL_GAP_MIN * 60:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e, collections.Counter()])
        if not t.startswith("Untitled"):
            out[-1][2][t] += (e - s).total_seconds()
    return [(s, e, c.most_common(1)[0][0] if c else "Call") for s, e, c in out]


def day_row(day, afk, win):
    lo = dt.datetime.combine(day, dt.time(0), cu.TZ)
    hi = lo + dt.timedelta(days=1)
    active = union(clip([(s, e) for s, e, d in afk if d.get("status") == "not-afk"], lo, hi))
    idle = clip([(s, e) for s, e, d in afk if d.get("status") == "afk"], lo, hi)
    wd = [(max(s, lo), min(e, hi), d) for s, e, d in win if min(e, hi) > max(s, lo)]
    calls, call_idle = [], []
    for cs, ce, title in call_sessions(wd):
        inside = [(max(s, cs), min(e, ce)) for s, e in idle if min(e, ce) > max(s, cs)]
        inside = [(s, e) for s, e in inside if (e - s).total_seconds() <= CALL_IDLE_CAP_MIN * 60]
        call_idle += inside
        calls.append({"title": title[:60], "start": cs.strftime("%H:%M"), "end": ce.strftime("%H:%M"),
                      "idle_counted_min": round(secs(inside) / 60)})
    work = union(active + call_idle)
    if not work:
        return None

    # focus blocks: work intervals with gaps up to FOCUS_GAP_MIN closed
    blocks = []
    for s, e in work:
        if blocks and (s - blocks[-1][1]).total_seconds() <= FOCUS_GAP_MIN * 60:
            blocks[-1] = (blocks[-1][0], e)
        else:
            blocks.append((s, e))
    longest = max(blocks, key=lambda b: b[1] - b[0])

    apps, hosts, hours = collections.Counter(), collections.Counter(), [0.0] * 24
    switches, last_app = 0, None
    for s, e, d in sorted(wd, key=lambda x: x[0]):
        app = d.get("app") or "?"
        if app == "loginwindow":
            continue
        t = overlap((s, e), work)
        if t <= 0:
            continue
        apps[app] += t
        host = urllib.parse.urlparse(d.get("url") or "").netloc
        if host:
            hosts[host.removeprefix("www.")] += t
        if (e - s).total_seconds() >= MIN_STAY_S and app != last_app:
            switches += last_app is not None
            last_app = app
    for s, e in work:
        t = s
        while t < e:
            nxt = min(e, t.replace(minute=0, second=0, microsecond=0) + dt.timedelta(hours=1))
            hours[t.hour] += (nxt - t).total_seconds() / 60
            t = nxt
    work_h = secs(work) / 3600
    top = lambda c, n: [{"name": k, "h": round(v / 3600, 2)} for k, v in c.most_common(n)]
    return {
        "date": day.isoformat(), "weekday": day.strftime("%a"),
        "work_h": round(work_h, 2), "input_h": round(secs(active) / 3600, 2),
        "call_idle_h": round(secs(union(call_idle)) / 3600, 2), "over_limit": work_h > LIMIT_H,
        "first": work[0][0].strftime("%H:%M"), "last": work[-1][1].strftime("%H:%M"),
        "span_h": round((work[-1][1] - work[0][0]).total_seconds() / 3600, 2),
        "longest_focus_min": round((longest[1] - longest[0]).total_seconds() / 60),
        "longest_focus_at": longest[0].strftime("%H:%M"),
        "focus_blocks_25min": sum(1 for b in blocks if (b[1] - b[0]).total_seconds() >= 25 * 60),
        "app_switches": switches, "switches_per_work_h": round(switches / work_h, 1) if work_h else 0,
        "calls": calls, "apps": top(apps, 8), "sites": top(hosts, 12),
        "work_min_by_hour": [round(m) for m in hours],
    }


def main(argv):
    days = int(argv[1]) if len(argv) == 2 and argv[0] == "--days" else DAYS
    buckets = mac_get("buckets/")
    if not buckets:
        print(f"{dt.datetime.now(cu.TZ):%Y-%m-%d %H:%M} aw: Mac or ActivityWatch not reachable, skipped")
        return 0
    name = lambda kind: next((b for b in buckets if b.startswith(f"aw-watcher-{kind}_")), None)
    today = dt.datetime.now(cu.TZ).date()
    start = dt.datetime.combine(today - dt.timedelta(days=days - 1), dt.time(0), cu.TZ)
    q = urllib.parse.urlencode({"start": start.isoformat(), "end": (dt.datetime.now(cu.TZ) + dt.timedelta(minutes=1)).isoformat(),
                                "limit": -1})
    raw = {k: mac_get(f"buckets/{name(k)}/events?{q}") if name(k) else None for k in ("afk", "window")}
    if raw["afk"] is None or raw["window"] is None:
        print(f"{dt.datetime.now(cu.TZ):%Y-%m-%d %H:%M} aw: could not read the afk or window data, skipped")
        return 0
    afk = [(*span(e), e["data"]) for e in raw["afk"]]
    win = [(*span(e), e["data"]) for e in raw["window"]]
    rows = [r for n in range(days) for r in [day_row(today - dt.timedelta(days=n), afk, win)] if r]
    cu.DATA.mkdir(parents=True, exist_ok=True)
    cu.upsert(OUT, rows)
    for r in sorted(rows, key=lambda r: r["date"]):
        print(f'{r["date"]} {r["weekday"]} | work {r["work_h"]}h (input {r["input_h"]} + calls {r["call_idle_h"]}) '
              f'| {r["first"]}-{r["last"]} | longest focus {r["longest_focus_min"]} min | '
              f'switches/h {r["switches_per_work_h"]}{" | OVER 7h" if r["over_limit"] else ""}')
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
