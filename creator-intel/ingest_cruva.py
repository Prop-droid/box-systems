#!/usr/bin/env python3
"""creator-intel: daily pull of the best-selling TikTok Shop creator videos from Cruva.

Writes one slim JSON file per day into CREATOR_INTEL_DIR (default
~/brain/projects/2026-12/creator-intel). The Creative Command Center reads the newest
file (lib/creatorIntel.ts) and turns the top videos into Intel "Ready to brief" cards.

Window: videos POSTED in the last WINDOW_DAYS days, ranked by GMV. A video posted this
week has had no time to sell, so a 7-day window only returns noise.

An empty or failed pull exits non-zero and writes nothing: an empty file would read as
"no creator sold anything", which is never true for this shop.

Smoke without touching the real dir:
  CREATOR_INTEL_DIR=/tmp/ci python3 ingest_cruva.py
"""
import json
import os
import sys
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

KEY_FILE = Path(os.environ.get("CRUVA_KEY_FILE", Path.home() / ".config/cruva/key"))
SHOP_ID = os.environ.get("CRUVA_SHOP_ID", "6973b842049ffa73546bc260")
OUT_DIR = Path(os.environ.get("CREATOR_INTEL_DIR", Path.home() / "brain/projects/2026-12/creator-intel"))
WINDOW_DAYS = int(os.environ.get("CREATOR_INTEL_WINDOW_DAYS", "30"))
TOP_N = 50
KEEP_FILES = 30


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        f"https://api.cruva.com{path}",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "x-api-key": KEY_FILE.read_text().strip(),
            "x-shop-id": SHOP_ID,
            "User-Agent": "creator-intel/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as r:
        return json.load(r)


def iso_day(s) -> str:
    """Cruva returns post_time as MM/DD/YYYY; keep ISO so files sort and compare."""
    if not isinstance(s, str):
        return ""
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return ""


def num(v) -> float:
    return float(v) if isinstance(v, (int, float)) else 0.0


def slim(v: dict) -> dict:
    hooks = [h for h in (v.get("hooks") or []) if isinstance(h, dict) and h.get("hook")]
    points = sorted(
        [p for p in (v.get("top_selling_points") or []) if isinstance(p, dict) and p.get("selling_point")],
        key=lambda p: -num(p.get("score")),
    )
    return {
        "video_id": str(v.get("video_id") or ""),
        "handle": v.get("handle") or "",
        "post_date": iso_day(v.get("post_time")),
        "video_url": v.get("video_url") or "",
        "gmv": round(num(v.get("gmv")), 2),
        "organic_gmv": round(num(v.get("organic_gmv")), 2),
        "ads_gmv": round(num(v.get("ads_gmv")), 2),
        "ad_spend": round(num(v.get("ad_spend")), 2),
        "orders": int(num(v.get("orders"))),
        "views": int(num(v.get("view_count"))),
        "hooks": [{"hook": h["hook"].strip(), "why": (h.get("explanation") or "").strip()} for h in hooks[:2]],
        "selling_points": [{"point": (p.get("explanation") or p["selling_point"]).strip(), "score": num(p.get("score"))} for p in points[:3]],
        "overview": (v.get("content_overview") or "").strip(),
        "transcript": (v.get("transcript") or "").strip()[:1200],
        "misleading_claims": v.get("misleading_claims") or [],
        "is_ai": bool(v.get("is_ai")),
    }


def main() -> int:
    today = date.today()
    body = {
        "page_size": TOP_N,
        "page_number": 1,
        "filters": {
            "sort_by": "gmv",
            "sort_direction": "desc",
            "date_range": {"from": (today - timedelta(days=WINDOW_DAYS)).isoformat(), "to": today.isoformat()},
        },
    }
    data = (post("/affiliate/videos/list", body).get("data") or {})
    rows = [slim(v) for v in (data.get("results") or [])]
    rows = [r for r in rows if r["video_id"] and r["gmv"] > 0]
    if not rows:
        print("creator-intel: Cruva returned no selling videos; nothing written (treat as a failed pull)", file=sys.stderr)
        return 2
    out = {
        "source": "cruva",
        "pulledAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "windowDays": WINDOW_DAYS,
        "from": body["filters"]["date_range"]["from"],
        "to": body["filters"]["date_range"]["to"],
        "totalVideos": data.get("total_count"),
        "videos": rows,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    dest = OUT_DIR / f"cruva-videos-{today.isoformat()}.json"
    tmp = dest.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, indent=1))
    tmp.replace(dest)
    for old in sorted(OUT_DIR.glob("cruva-videos-*.json"))[:-KEEP_FILES]:
        old.unlink()
    with_hook = sum(1 for r in rows if r["hooks"])
    print(f"creator-intel: {len(rows)} videos ({with_hook} with a hook), top GMV ${rows[0]['gmv']:.0f} -> {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
