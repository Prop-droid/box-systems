#!/usr/bin/env python3
"""Post the enrich.py plan to Discord: one message per suggestion, creative image attached.

Usage: post_drop.py <channel_id> <TOKEN_VAR> <plan.json> [max_messages]
TOKEN_VAR = env var name in ~/agentic-os/discord/bots.env (same contract as lib/discord-post.sh).
An image that Discord refuses is dropped and the text still posts.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BOTS_ENV = Path.home() / "agentic-os" / "discord" / "bots.env"
LIMIT = 1900


def send(ch, tok, content, images):
    url = f"https://discord.com/api/v10/channels/{ch}/messages"
    # Discord 403s the default Python-urllib UA
    headers = {"Authorization": f"Bot {tok}", "User-Agent": "box-discord-post/1.0"}
    payload = {"content": content}
    if images:
        payload["attachments"] = [{"id": i, "filename": Path(p).name} for i, p in enumerate(images)]
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="payload_json"\r\n'
                 f"Content-Type: application/json\r\n\r\n{json.dumps(payload)}\r\n".encode()]
        for i, p in enumerate(images):
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="files[{i}]"; '
                         f'filename="{Path(p).name}"\r\nContent-Type: image/jpeg\r\n\r\n'.encode()
                         + Path(p).read_bytes() + b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    else:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode() or "{}").get("id")
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                wait = 2.0
                try:
                    wait = float(json.loads(e.read().decode()).get("retry_after", 2))
                except Exception:
                    pass
                time.sleep(wait + 0.5)
                continue
            raise


def chunks(text):
    out, cur = [], ""
    for line in text.splitlines(True):
        if len(cur) + len(line) > LIMIT and cur:
            out.append(cur)
            cur = ""
        cur += line
    out.append(cur)
    return out


def main():
    ch, var, plan_file = sys.argv[1], sys.argv[2], sys.argv[3]
    cap = int(sys.argv[4]) if len(sys.argv) > 4 else None
    m = re.search(rf"^{var}=(\S+)", BOTS_ENV.read_text(), re.M)
    if not m:
        sys.exit(f"post_drop: {var} not set in {BOTS_ENV}")
    tok = m.group(1)
    plan = json.load(open(plan_file))[:cap]
    if not plan:
        sys.exit("post_drop: empty plan")
    n = 0
    for msg in plan:
        parts = chunks(msg["content"].strip())
        for k, part in enumerate(parts):
            imgs = [p for p in msg.get("images", []) if os.path.isfile(p)] if k == len(parts) - 1 else []
            try:
                mid = send(ch, tok, part, imgs)
            except urllib.error.HTTPError as e:
                if not imgs:
                    raise
                print(f"WARN: image upload refused ({e.code}); posting text only", file=sys.stderr)
                mid = send(ch, tok, part, [])
                imgs = []
            n += 1
            print(f"posted {n} id={mid} images={len(imgs)}")
            time.sleep(1.2)


if __name__ == "__main__":
    main()
