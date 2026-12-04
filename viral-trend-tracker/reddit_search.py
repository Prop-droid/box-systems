#!/usr/bin/env python3
"""Reddit post search that works from this box. Use it instead of `rdt search`.

Reddit answers search.json with 403 from the box (since 2026-10-27; checked
again 2026-12-02 with the saved session, with no session, and with Chrome,
Safari and Firefox TLS). The logged-in search page still answers, so this reads
that page with the rdt cookies (same code as the VTT reddit lane).

  reddit_search.py "fiber gummies"                    # relevance, last week, 15 posts
  reddit_search.py "subreddit:snacks fiber" -t month  # one subreddit
  reddit_search.py "olipop" -s top -t year -n 40 --json

Then read a post with `rdt read <id>`; subreddit listings (`rdt sub`, `rdt popular`)
still work. Exit 1 with "session rejected" = the cookies need a new export
(reddit_cookies_import.py).
"""
import argparse
import json
import re
import sys

from ingest_reddit import _page_posts


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("query")
    ap.add_argument("-s", "--sort", default="relevance", choices=["relevance", "hot", "top", "new", "comments"])
    ap.add_argument("-t", "--time", default="week", choices=["hour", "day", "week", "month", "year", "all"])
    ap.add_argument("-n", "--limit", type=int, default=15)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    try:
        found = _page_posts(a.query, sort=a.sort, t=a.time, limit=a.limit)
    except Exception as e:
        sys.exit(f"reddit search failed: {e}")
    rows = []
    for title, sub, link, votes, comments in found:
        m = re.search(r"/comments/([a-z0-9]+)/", link)
        rows.append({"id": m.group(1) if m else "", "subreddit": sub, "title": title, "score": votes,
                     "comments": comments, "url": "https://www.reddit.com" + link})
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        for r in rows:
            print(f"{r['score']:>6} pts {r['comments']:>5} com  r/{r['subreddit']}  {r['title']}\n        {r['url']}  (id {r['id']})")
        print(f"{len(rows)} posts", file=sys.stderr)
    sys.exit(0 if rows else 1)


if __name__ == "__main__":
    main()
