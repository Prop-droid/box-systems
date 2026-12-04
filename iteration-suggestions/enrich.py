#!/usr/bin/env python3
"""Turn the raw iteration drop into a post plan with ClickUp + Air links and creative images.

Each {{SH-12345-4}} ref (the -4 variation is optional) resolves to:
  - the ClickUp task URL (REST, custom task id),
  - the Air file: task field "File Link" -> share board -> the asset named SH-12345-4_*,
  - that asset's image (static) or thumbnail (video), saved under _media/.
A ref that does not resolve keeps its plain text; the drop still posts.

Outputs:
  FINAL_FILE  flat markdown of the whole drop (archive in drops/, feeds PREVIOUS DROPS)
  PLAN_FILE   JSON list of {"content", "images"}: one Discord message per suggestion
"""
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path.home()
BASE = Path(__file__).resolve().parent
MEDIA = BASE / "_media"
AIR_API = "https://api.air.inc"
REF_RE = re.compile(r"\{\{(SH-\d+)(?:-(\d+))?\}\}")
ITEM_RE = re.compile(r"^\*\*\d+\.\s")
UA = "box-iteration-drop/1.0"


def log(msg):
    print(msg, file=sys.stderr)


def http_json(url, headers=None, data=None, method="GET"):
    h = {"User-Agent": UA, "Accept": "application/json"}
    h.update(headers or {})
    if data is not None:
        data = json.dumps(data).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def air_headers():
    cfg = HOME / ".config" / "air"
    return {"x-api-key": (cfg / "api_key").read_text().strip(),
            "x-air-workspace-id": (cfg / "workspace_id").read_text().strip()}


def clickup_task(ref, tok, ws):
    """-> (task url, [Air links from the File Link fields])."""
    d = http_json(f"https://api.clickup.com/api/v2/task/{ref}?custom_task_ids=true&team_id={ws}",
                  {"Authorization": tok})
    url = d.get("url") or f"https://app.clickup.com/t/{d['id']}"
    links = []
    for f in d.get("custom_fields", []):
        v = f.get("value")
        if "File Link" in f.get("name", "") and isinstance(v, str) and "air.inc" in v:
            links.append(v.strip())
    return url, links


def list_assets(board, nested):
    assets, cursor = [], None
    for _ in range(5):  # 100 per page
        q = {"parentBoardId": board, "limit": 100}
        if nested:
            q["includeNestedAssets"] = "true"
        if cursor:
            q["cursor"] = cursor
        r = http_json(f"{AIR_API}/v1/assets?" + urllib.parse.urlencode(q), air_headers())
        assets += r.get("data", [])
        cursor = (r.get("pagination") or {}).get("cursor")
        if not cursor:
            break
    return assets


def board_assets(link):
    """Air link -> (short id or None, board id, assets on the board, assets incl. sub-boards)."""
    short = None
    m = re.search(r"app\.air\.inc/a/([0-9a-z]+)", link)
    if m:
        short = m.group(1)
        board = http_json(f"{AIR_API}/shorturl/{short}")["data"]["id"]
    else:
        m = re.search(r"app\.air\.inc/b/(?:[^/]*?-)?([0-9a-f-]{36})", link)
        if not m:
            return None, None, [], []
        board = m.group(1)
    return short, board, list_assets(board, False), list_assets(board, True)


def pick_asset(assets, ref, var):
    """Asset whose file name is this ref (+ variation). Square static / vertical video first."""
    if var:
        pat = re.compile(rf"^{re.escape(ref)}-{var}(?!\d)", re.I)
    else:
        pat = re.compile(rf"^{re.escape(ref)}(?!\d)", re.I)
    hits = [a["coverVersion"] for a in assets
            if a.get("coverVersion") and pat.match(a["coverVersion"].get("fileName") or "")]
    if not hits and var and not any(re.match(r"SH-\d+", (a.get("coverVersion") or {}).get("fileName") or "", re.I)
                                    for a in assets):
        # Board with no SH-coded names at all (AI batches: "03-the-sour-menu",
        # "Gifters and Hosts - 08-GIF-buy-gift-keep"): the leading number is the variation.
        num = re.compile(rf"(?:^|\s-\s)0*{var}-")
        hits = [a["coverVersion"] for a in assets
                if a.get("coverVersion") and num.search(a["coverVersion"].get("fileName") or "")]
        if len(hits) != 1:
            return None
    if not hits:
        return None

    def rank(cv):
        w, h = cv.get("width") or 0, cv.get("height") or 0
        if cv.get("type") == "video":
            return (0 if h > w else 1, cv.get("fileName") or "")
        return (0 if w == h else 1, cv.get("fileName") or "")
    return sorted(hits, key=rank)[0]


def download(url, dest):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        body = r.read()
    if len(body) < 2000:  # placeholder or error body, not a creative
        raise ValueError(f"image too small ({len(body)} bytes)")
    dest.write_bytes(body)
    return str(dest)


def resolve(ref, var, tok, ws, cache):
    """-> {"clickup", "air", "image", "kind"}; every key optional."""
    out = {}
    if ref not in cache:
        try:
            url, links = clickup_task(ref, tok, ws)
            boards = []
            for link in links:
                try:
                    boards.append((link,) + board_assets(link))
                except Exception as e:
                    log(f"WARN: {ref} Air board {link} unreadable: {e}")
                    boards.append((link, None, None, [], []))
            cache[ref] = (url, boards)
        except Exception as e:
            log(f"WARN: {ref} ClickUp lookup failed: {e}")
            cache[ref] = (None, [])
    url, boards = cache[ref]
    if url:
        out["clickup"] = url
    for link, short, board, direct, nested in boards:
        cv = pick_asset(direct, ref, var)
        if cv and short:
            # the only share-link shape that opens ONE file (the others redirect to the board)
            out["air"] = f"https://app.air.inc/a/{short}/b/{board}/c/{cv['id']}"
        elif cv:
            out["air"] = f"https://app.air.inc/b/{board}/c/{cv['id']}"
        else:
            cv = pick_asset(nested, ref, var)
            if not cv:
                continue
            out["air"] = link  # the file sits on a sub-board: the board link is the honest target
        thumb = (cv.get("urls") or {}).get("thumbnail")
        out["kind"] = cv.get("type")
        if thumb:
            try:
                name = f"{ref}{'-' + var if var else ''}.jpg"
                out["image"] = download(thumb, MEDIA / name)
            except Exception as e:
                log(f"WARN: {ref}-{var} image download failed: {e}")
        return out
    if boards:
        out["air"] = boards[0][0]  # board link: the file itself was not found by name
        log(f"WARN: {ref}{'-' + var if var else ''} has an Air board but no file with that name")
    return out


def main():
    tok, ws = os.environ["CLICKUP_TOKEN"], os.environ["WORKSPACE_ID"]
    text = open(os.environ["RAW_FILE"]).read().strip()
    i = text.find("🔁")  # strip any preamble before the drop header
    if i > 0:
        text = text[i:]
    MEDIA.mkdir(exist_ok=True)
    for old in MEDIA.glob("*.jpg"):
        old.unlink()

    cache, info = {}, {}
    for ref, var in sorted(set(REF_RE.findall(text))):
        info[(ref, var)] = resolve(ref, var, tok, ws, cache)

    def label(ref, var):
        return f"{ref}-{var}" if var else ref

    # Split into Discord messages: intro, one per numbered suggestion, the rest (Watchlist).
    blocks, cur = [], []
    for line in text.splitlines():
        starts = ITEM_RE.match(line) or line.startswith("**Watchlist")
        if starts and cur:
            blocks.append(cur)
            cur = []
        cur.append(line)
    if cur:
        blocks.append(cur)
    # A section header (**IMAGE**) at the tail of a block belongs to the next suggestion.
    for n in range(len(blocks) - 1):
        tail = []
        while blocks[n] and (not blocks[n][-1].strip()
                             or re.fullmatch(r"\*\*[A-Z ]+\*\*", blocks[n][-1].strip())):
            tail.insert(0, blocks[n].pop())
        if any(t.strip() for t in tail) and blocks[n]:
            blocks[n + 1] = tail + blocks[n + 1]
        elif not blocks[n]:
            blocks[n] = tail  # the block was only a header: leave it alone

    plan = []
    for lines in blocks:
        body = "\n".join(lines).strip()
        if not body:
            continue
        refs = REF_RE.findall(body)
        is_item = any(ITEM_RE.match(l) for l in lines)
        images = []
        if is_item and refs:
            ref, var = refs[0]
            d = info.get((ref, var), {})
            body = REF_RE.sub(lambda m: label(m.group(1), m.group(2)), body)
            links = []
            if d.get("clickup"):
                links.append(f"[ClickUp](<{d['clickup']}>)")
            if d.get("air"):
                links.append(f"[Air](<{d['air']}>)")
            if links:
                body += "\n" + " · ".join(links)
            if d.get("image"):
                images.append(d["image"])
        else:
            def inline(m):
                d = info.get((m.group(1), m.group(2)), {})
                s = label(m.group(1), m.group(2))
                if d.get("clickup"):
                    s = f"[{s}](<{d['clickup']}>)"
                if d.get("air"):
                    s += f" ([Air](<{d['air']}>))"
                if d.get("image") and d["image"] not in images:
                    images.append(d["image"])
                return s
            body = REF_RE.sub(inline, body)
        plan.append({"content": body, "images": images[:4]})

    open(os.environ["FINAL_FILE"], "w").write("\n\n".join(p["content"] for p in plan))
    json.dump(plan, open(os.environ["PLAN_FILE"], "w"), indent=1)
    got = sum(1 for d in info.values() if d.get("image"))
    air = sum(1 for d in info.values() if d.get("air"))
    cu = sum(1 for d in info.values() if d.get("clickup"))
    print(f"enrich: {len(info)} refs, {cu} ClickUp, {air} Air, {got} images, {len(plan)} messages")


if __name__ == "__main__":
    main()
