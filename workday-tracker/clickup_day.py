#!/usr/bin/env python3
"""Workday tracker, ClickUp part: daily counts of chat messages, task comments,
mentions of Tomas, and a snapshot of his open assigned tasks.

READ-ONLY against ClickUp. Stores counts and channel names only, never message text.

Usage:
  clickup_day.py                 # yesterday (Europe/Vilnius)
  clickup_day.py 2026-11-19      # one day
  clickup_day.py --days 14       # the last 14 full days, one pass

Output (upsert by date): ~/.local/share/workday-tracker/{clickup_days,assigned_snapshots}.jsonl
Run: ~/systems/workday-tracker/run_daily.sh  (systemd: workday-tracker.timer)
"""
import collections
import datetime as dt
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Vilnius")
WORKSPACE = "9011638245"
ME = "81523916"
HOME_LIST = "901110066469"  # Tomas | Creative Strategist List
# Statuses where the next action is Tomas's (his pick, 2026-11-20).
MY_MOVE = {"cs review", "blocked", "in progress"}
MAX_COMMENT_TASKS = 300
MENTION_RE = re.compile(r"\(#[^)#]*#" + ME + r"\)")
# Box jobs that post to chat with Tomas's token (team-capacity, ccc-leaderboard). Not his own activity.
BOT_PREFIXES = ("**WEEK SPRINT", "\U0001F3C6 **Creative Leaderboards**")

HERE = Path(__file__).resolve().parent
DATA = Path.home() / ".local/share/workday-tracker"   # outside git: colleague channel names
TOKEN = (Path.home() / ".config/clickup/pk").read_text().strip()


def get(url):
    """GET with retry on rate limit and transient errors. Returns {} after 4 failures."""
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, headers={"Authorization": TOKEN})
            with urllib.request.urlopen(req, timeout=30) as f:
                return json.load(f)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(int(e.headers.get("Retry-After") or 20))
            elif e.code >= 500:
                time.sleep(3 * (attempt + 1))
            else:
                return {"_err": e.code}
        except Exception:
            time.sleep(3 * (attempt + 1))
    return {"_err": "retries"}


def pages(url, limit=100, max_pages=50):
    """Yield items from a cursor-paginated v3 endpoint."""
    cursor = None
    for _ in range(max_pages):
        sep = "&" if "?" in url else "?"
        u = f"{url}{sep}limit={limit}" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
        d = get(u)
        if "_err" in d:
            yield {"_err": d["_err"]}
            return
        yield from d.get("data", [])
        cursor = d.get("next_cursor")
        if not cursor:
            return


def day_of(ms):
    return dt.datetime.fromtimestamp(int(ms) / 1000, TZ)


def new_day():
    return {
        "chat": {"total": 0, "followed": 0, "mine": 0, "automated": 0, "mentions_me": 0, "channels_active": 0,
                 "channels_i_wrote_in": 0, "top": []},
        "comments": {"total": 0, "mine": 0, "mentions_me": 0, "assigned_to_me": 0, "tasks": 0},
        "my_hours": [0] * 24,      # my messages + my comments per local hour
        "my_first": None, "my_last": None,
        "errors": 0,
    }


def note_mine(day, when):
    day["my_hours"][when.hour] += 1
    hm = when.strftime("%H:%M")
    day["my_first"] = min(day["my_first"] or hm, hm)
    day["my_last"] = max(day["my_last"] or hm, hm)


def collect(start, end):
    """Count ClickUp activity between two aware datetimes. Returns {date_str: day_dict}."""
    s_ms, e_ms = int(start.timestamp() * 1000), int(end.timestamp() * 1000)
    days = collections.defaultdict(new_day)
    d = start
    while d < end:                       # make sure quiet days still get a row
        days[d.strftime("%Y-%m-%d")]
        d += dt.timedelta(days=1)

    base = f"https://api.clickup.com/api/v3/workspaces/{WORKSPACE}/chat/channels"
    followed = {c["id"] for c in pages(base + "?is_follower=true") if "id" in c}
    per_channel = collections.defaultdict(lambda: collections.Counter())  # date -> channel -> n
    wrote_in = collections.defaultdict(set)
    names = {}
    for ch in pages(base):
        if "_err" in ch:
            for v in days.values():
                v["errors"] += 1
            break
        if int(ch.get("latest_comment_at") or 0) < s_ms:
            continue
        cid = ch["id"]
        names[cid] = ch.get("name") or ch.get("type", "DM")
        for m in pages(f"{base}/{cid}/messages", max_pages=40):
            if "_err" in m:
                days[start.strftime("%Y-%m-%d")]["errors"] += 1
                break
            ms = int(m.get("date") or 0)
            if ms >= e_ms:
                continue
            if ms < s_ms:
                break                     # newest first: the rest is older
            when = day_of(ms)
            key = when.strftime("%Y-%m-%d")
            day = days[key]
            day["chat"]["total"] += 1
            per_channel[key][cid] += 1
            if cid in followed:
                day["chat"]["followed"] += 1
            content = str(m.get("content") or "")
            if str(m.get("user_id")) == ME and content.lstrip().startswith(BOT_PREFIXES):
                day["chat"]["automated"] += 1
            elif str(m.get("user_id")) == ME:
                day["chat"]["mine"] += 1
                wrote_in[key].add(cid)
                note_mine(day, when)
            elif MENTION_RE.search(content):
                day["chat"]["mentions_me"] += 1

    for key, counter in per_channel.items():
        c = days[key]["chat"]
        c["channels_active"] = len(counter)
        c["channels_i_wrote_in"] = len(wrote_in[key])
        c["top"] = [{"channel": names[cid], "n": n, "i_wrote": cid in wrote_in[key]}
                    for cid, n in counter.most_common(8)]

    # Task comments: tasks assigned to Tomas (any list) or on his own list, changed in the window.
    task_ids = {}
    for query in (f"assignees%5B%5D={ME}", f"list_ids%5B%5D={HOME_LIST}"):
        for page in range(10):
            d = get(f"https://api.clickup.com/api/v2/team/{WORKSPACE}/task?{query}"
                    f"&date_updated_gt={s_ms}&include_closed=true&subtasks=true&page={page}")
            for t in d.get("tasks", []):
                task_ids[t["id"]] = True
            if d.get("last_page", True) or len(task_ids) >= MAX_COMMENT_TASKS:
                break
    touched = collections.defaultdict(set)
    for tid in list(task_ids)[:MAX_COMMENT_TASKS]:
        d = get(f"https://api.clickup.com/api/v2/task/{tid}/comment")
        for c in d.get("comments", []):
            ms = int(c.get("date") or 0)
            if not (s_ms <= ms < e_ms):
                continue
            when = day_of(ms)
            key = when.strftime("%Y-%m-%d")
            day = days[key]
            day["comments"]["total"] += 1
            touched[key].add(tid)
            if str((c.get("user") or {}).get("id")) == ME:
                day["comments"]["mine"] += 1
                note_mine(day, when)
            else:
                parts = c.get("comment") or []
                if any(p.get("type") == "tag" and str((p.get("user") or {}).get("id")) == ME
                       for p in parts if isinstance(p, dict)):
                    day["comments"]["mentions_me"] += 1
                if str((c.get("assignee") or {}).get("id")) == ME:
                    day["comments"]["assigned_to_me"] += 1
    for key, s in touched.items():
        days[key]["comments"]["tasks"] = len(s)
    if len(task_ids) >= MAX_COMMENT_TASKS:
        for v in days.values():
            v["comments"]["truncated"] = True
    return days


def assigned_snapshot():
    """Open tasks assigned to Tomas right now, by status and list."""
    by_status, by_list, total = collections.Counter(), collections.Counter(), 0
    for page in range(20):
        d = get(f"https://api.clickup.com/api/v2/team/{WORKSPACE}/task?assignees%5B%5D={ME}"
                f"&include_closed=false&subtasks=true&page={page}")
        for t in d.get("tasks", []):
            total += 1
            by_status[t["status"]["status"]] += 1
            by_list[t["list"]["name"]] += 1
        if d.get("last_page", True):
            break
    return {"open_assigned": total,
            "my_move": sum(n for s, n in by_status.items() if s in MY_MOVE),
            "by_status": dict(by_status.most_common()),
            "by_list": dict(by_list.most_common())}


def upsert(path, rows, key="date"):
    """Replace rows with the same key, keep the file sorted by key."""
    old = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                old[r[key]] = r
    for r in rows:
        old[r[key]] = r
    path.write_text("".join(json.dumps(old[k], ensure_ascii=False) + "\n" for k in sorted(old)))


def main(argv):
    today = dt.datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    if len(argv) == 2 and argv[0] == "--days":
        start, end = today - dt.timedelta(days=int(argv[1])), today
    elif len(argv) == 1:
        start = dt.datetime.strptime(argv[0], "%Y-%m-%d").replace(tzinfo=TZ)
        end = start + dt.timedelta(days=1)
    else:
        start, end = today - dt.timedelta(days=1), today
    DATA.mkdir(parents=True, exist_ok=True)
    days = collect(start, end)
    rows = [{"date": k, "weekday": dt.date.fromisoformat(k).strftime("%a"), **v}
            for k, v in sorted(days.items()) if start.strftime("%Y-%m-%d") <= k < end.strftime("%Y-%m-%d")]
    upsert(DATA / "clickup_days.jsonl", rows)
    snap = {"date": dt.datetime.now(TZ).strftime("%Y-%m-%d"), **assigned_snapshot()}
    upsert(DATA / "assigned_snapshots.jsonl", [snap])
    for r in rows:
        c, k = r["chat"], r["comments"]
        print(f'{r["date"]} {r["weekday"]} | chat {c["total"]} (mine {c["mine"]}, @me {c["mentions_me"]}) '
              f'| comments {k["total"]} (mine {k["mine"]}, @me {k["mentions_me"]}) '
              f'| active {r["my_first"] or "--"}-{r["my_last"] or "--"} | err {r["errors"]}')
    print(f'assigned now: {snap["open_assigned"]} open, {snap["my_move"]} your move')


if __name__ == "__main__":
    main(sys.argv[1:])
