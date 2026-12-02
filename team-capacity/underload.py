#!/usr/bin/env python3
"""Underload alert (Tomas 2026-12-03, #creative: "I need alert when Editors and designer doesn't have enough Tasks for this week").

Per pool person (8 editors + designer):
  capacity left = 7.2h x weekdays left this week (today counts until 17:00 Vilnius) minus days off on those days
  loaded        = remaining hours on their open tasks (to do / in progress / needs fixing) due by this Friday or overdue
                  remaining = live estimate minus time tracked since the last rollover cut (rollover already cut the rest);
                  blank estimate = Deliverable-Type default (img 2.5h, vid 8h), flagged; shared task = split evenly
  free          = capacity left - loaded
Alert when free >= THRESHOLD_H (one workday). cs review / approved / backlog / blocked never count as load.
Excluded: Video Resize + receipt-upload placeholders.

Timer: underload.py --auto (Mon 09:00 + Wed 09:00 Vilnius; Sat/Sun skip). Posts to Discord #creative as the creative bot.
Manual: python3 underload.py [--post] [--threshold 7.2]   (prints only without --post)"""
import argparse, collections, os, subprocess, sys
from datetime import datetime, timedelta, time as dtime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config as C, clickup as CU, metrics as M, weeks as W, rollover as R, capacity as CAP

THRESHOLD_H = C.DAY_H
OPEN = (C.S_QUEUE, C.S_LIVE, C.S_FIX)
SKIP_NAME = ("video resize", "receipt")
H = 3.6e6

def days_left(now):
    """Weekdays left this week incl. today (today drops off after 17:00 Vilnius)."""
    mon = W.monday_of(now)
    first = now.date() if now.time() < dtime(17, 0) else now.date() + timedelta(days=1)
    return [(mon + timedelta(days=i)).date() for i in range(5) if (mon + timedelta(days=i)).date() >= first]

def remaining_h(t, ledger_cuts):
    est = int(t.get("time_estimate") or 0)
    if not est: return C.DEFAULT_EST_H[M.kind(t)], True
    prev = (ledger_cuts.get(t["id"]) or [None])[-1]
    since_cut = max(0, int(t.get("time_spent") or 0) - (prev["tracked_total_ms"] if prev else 0))
    return max(0.0, (est - since_cut) / H), False

def load(tasks, ledger_cuts, fri_end_ms):
    """-> {code: {"h": hours, "n": tasks, "blank": [custom_id]}}"""
    out = {c: {"h": 0.0, "n": 0, "blank": []} for c in C.POOL}
    for t in tasks:
        ppl = M.people(t); due = int(t.get("due_date") or 0)
        if not ppl or M.status(t) not in OPEN or not due or due > fri_end_ms: continue
        if any(k in t.get("name", "").lower() for k in SKIP_NAME): continue
        h, blank = remaining_h(t, ledger_cuts)
        for p in ppl:
            out[p]["h"] += h / len(ppl); out[p]["n"] += 1
            if blank: out[p]["blank"].append(t.get("custom_id") or t["id"])
    return out

def capacity_left(days, off):
    """off: {code: [(iso_date, hours, reason)]} -> {code: hours left}"""
    keep = {d.isoformat() for d in days}
    return {c: max(0.0, C.DAY_H * len(days) - sum(h for d, h, _ in off.get(c, []) if d in keep)) for c in C.POOL}

def days_off(days):
    if not days: return {c: [] for c in C.POOL}, None
    tmin = datetime.combine(days[0], dtime(0, 0), W.TZ).isoformat()
    tmax = datetime.combine(days[-1] + timedelta(days=1), dtime(0, 0), W.TZ).isoformat()
    try:
        import calendar_pull as CP
        return CAP.days_off(*CP.pull(tmin, tmax)), None
    except Exception as e:  # calendar down = assume nobody off, say so in the message
        return {c: [] for c in C.POOL}, str(e)[:120]

def render(now, days, cap, ld, threshold, cal_err):
    rows = []
    for c in C.POOL:
        free = cap[c] - ld[c]["h"]
        rows.append((free, c))
    under = [(f, c) for f, c in sorted(rows, reverse=True) if f >= threshold and cap[c] > 0]
    label = W.iso_label(now)[0]
    if not under: return None, f"Underload {label}: nobody has {threshold:g}h+ free ({len(days)} days left)"
    lines = [f"**Low task load, {label}** ({len(days)} workdays left, {now:%a %H:%M} Vilnius). Needs more tasks this week:"]
    for f, c in under:
        L = ld[c]; note = f", {len(L['blank'])} with no estimate" if L["blank"] else ""
        lines.append(f"- {C.NAMES[c]}: {f:.1f}h free of {cap[c]:.1f}h left ({L['h']:.1f}h loaded on {L['n']} tasks{note})")
    if cal_err: lines.append(f"(calendar check failed, days off not counted: {cal_err})")
    return "\n".join(lines), f"Underload {label}: {len(under)} people"

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--post", action="store_true"); ap.add_argument("--auto", action="store_true")
    ap.add_argument("--threshold", type=float, default=THRESHOLD_H)
    a = ap.parse_args(); now = datetime.now(W.TZ)
    if now.weekday() >= 5 and a.auto: print("weekend: skipped"); return
    days = days_left(now)
    if not days: print("week over: skipped"); return
    fri_end = W.ms(datetime.combine(W.monday_of(now).date() + timedelta(days=4), dtime(23, 59, 59), W.TZ))
    try:
        tasks = CU.list_tasks(0, statuses=list(OPEN))
        off, cal_err = days_off(days)
        msg, head = render(now, days, capacity_left(days, off), load(tasks, R.cuts(), fri_end), a.threshold, cal_err)
    except Exception as e:
        if a.auto: R.notify("team-capacity underload check FAILED", str(e)[:800], "high")
        raise
    print(msg or head)
    if msg and (a.post or a.auto):
        p = subprocess.run([os.path.expanduser("~/systems/lib/discord-post.sh"), C.DISCORD_CHANNEL, C.DISCORD_TOKEN_VAR],
                           input=msg, capture_output=True, text=True, timeout=120)
        if p.returncode != 0:
            R.notify("team-capacity underload post FAILED", (p.stderr or p.stdout)[-600:], "high"); sys.exit(1)
if __name__ == "__main__": main()
