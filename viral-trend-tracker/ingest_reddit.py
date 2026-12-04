#!/usr/bin/env python3
"""VTT Reddit lane. Daily social-heat = sum(score+comments) of relevance-filtered
posts per watchlist term (last week, relevance-sorted). Writes source="reddit".
Run: python3 ingest_reddit.py. Exit 1 unless >= MIN_OK_TERMS terms return data.

Two routes, same numbers (post score + comment count):
  1. `rdt search --json` (Reddit's search.json).
  2. The logged-in search page (/svc/shreddit/search), read with the same saved
     cookies. Reddit has answered search.json with "403 Blocked" from this box
     since 2026-10-27 while the session itself stayed valid, so after the first
     rdt failure the run uses route 2 for every remaining term.
Both need ~/.config/rdt-cli/credential.json. Without a valid session Reddit
serves a "Prove your humanity" page; then only fresh cookies help
(reddit_cookies_import.py).
"""
import html
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from vtt_common import load_watchlist, relevant, write_merged, write_receipts, top_receipts

RDT = os.path.expanduser("~/.local/bin/rdt")
PER_TERM = 25
MIN_OK_TERMS = 6


CRED = os.path.expanduser("~/.config/rdt-cli/credential.json")
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
MAX_PAGES = 5  # the search page returns ~7 posts per page
_rdt_down = False

_TITLE_RE = re.compile(r'<a data-testid="post-title" href="(/r/([^/"]+)/comments/[^"]+)"[^>]*aria-label="([^"]*)"')
_VOTES_RE = re.compile(r'number="(-?\d+)"[^>]*></faceplate-number>\s*votes?')
_COMMENTS_RE = re.compile(r'number="(-?\d+)"[^>]*></faceplate-number>\s*comments?')
_NEXT_RE = re.compile(r'<faceplate-partial[^>]*src="(/svc/shreddit/search/\?[^"]*cursor=[^"]*)"')


def _rdt_posts(term):
    """[(title, subreddit, permalink, score, comments)] from search.json via rdt."""
    r = subprocess.run([RDT, "search", term, "-s", "relevance", "-t", "week",
                        "-n", str(PER_TERM), "--json"], capture_output=True, text=True, timeout=45)
    payload = json.loads(r.stdout)
    if payload.get("ok") is False:  # rdt error envelope, e.g. {"error": {"code": "forbidden"}}
        err = payload.get("error") or {}
        raise RuntimeError(f"rdt {err.get('code')}: {err.get('message')}")
    out = []
    for ch in payload["data"]["data"]["children"]:
        d = ch.get("data", {})
        out.append((d.get("title", ""), d.get("subreddit", ""), d.get("permalink", ""),
                    int(d.get("score", 0)), int(d.get("num_comments", 0))))
    return out


def _cookie_header():
    cookies = json.load(open(CRED))["cookies"]
    # token_v2 is a short-lived bearer that expired long ago; the session cookie carries the login.
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k != "token_v2")


def _page_posts(term, sort="relevance", t="week", limit=PER_TERM):
    """Same tuples as _rdt_posts, parsed from the logged-in search page.
    reddit_search.py (interactive search) calls this with its own sort/t/limit."""
    cookie = _cookie_header()
    url = "https://www.reddit.com/svc/shreddit/search/?" + urllib.parse.urlencode(
        {"q": term, "type": "posts", "sort": sort, "t": t})
    out, seen = [], set()
    for page in range(max(MAX_PAGES, limit // 5)):
        req = urllib.request.Request(url, headers={
            "User-Agent": UA, "Cookie": cookie, "Accept": "text/html", "Accept-Language": "en-US,en;q=0.9"})
        body = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "replace")
        if "Prove your humanity" in body:
            raise RuntimeError("reddit page: session rejected (challenge page) - cookies need a refresh")
        marks = list(_TITLE_RE.finditer(body))
        for i, m in enumerate(marks):
            block = body[m.end():marks[i + 1].start() if i + 1 < len(marks) else len(body)]
            v, c = _VOTES_RE.search(block), _COMMENTS_RE.search(block)
            link = m.group(1)
            if link in seen or not (v and c):
                continue
            seen.add(link)
            out.append((html.unescape(m.group(3)), m.group(2), link, int(v.group(1)), int(c.group(1))))
        nxt = _NEXT_RE.search(body)
        if len(out) >= limit or not marks or not nxt:
            break
        url = "https://www.reddit.com" + html.unescape(nxt.group(1))
        time.sleep(1)
    return out[:limit]


def heat(term):
    global _rdt_down
    found = None
    if not _rdt_down:
        try:
            found = _rdt_posts(term)
        except Exception as e:
            _rdt_down = True
            print(f"rdt route down ({e}); using the search page for this run", file=sys.stderr)
    if found is None:
        try:
            found = _page_posts(term)
        except Exception as e:
            print(f"FAIL {term}: {e}", file=sys.stderr)
            return None
    total, kept, posts = 0, 0, []
    for title, sub, link, votes, comments in found:
        if relevant(term, title, sub):
            score = votes + comments
            total += score
            kept += 1
            if link:
                posts.append((title, "https://reddit.com" + link, score))
    return total, kept, posts


def main():
    rows, receipts, ok = [], [], 0
    from datetime import date
    today = date.today().isoformat()
    for t in load_watchlist():
        h = heat(t)
        if h is None:
            continue
        value, posts, kept = h
        rows.append({"date": today, "source": "reddit", "platform": "reddit",
                     "term": t, "value": value, "posts": posts})
        receipts.extend(top_receipts("reddit", "reddit", t, kept))
        if posts > 0:
            ok += 1
        print(f"{t}: heat={value} ({posts} posts)", file=sys.stderr)
        time.sleep(1)
    write_merged("reddit", "reddit", rows, ok)
    write_receipts("reddit", "reddit", receipts)
    if ok < MIN_OK_TERMS:
        if ok == 0:
            # Every term failing = the lane, not the terms. search.json has been
            # "403 Blocked" from this box since 2026-10-27, so the lane now reads the
            # logged-in search page; that route fails only when the session is gone.
            print("reddit lane DOWN: 0 terms returned data. If the errors say 'session rejected', Reddit dropped the "
                  "saved login - refresh ~/.config/rdt-cli/credential.json with reddit_cookies_import.py (cookie "
                  "export from a logged-in browser) and re-run.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
