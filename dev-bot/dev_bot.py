#!/usr/bin/env python3
"""channel-agent: a Discord channel -> Claude Code sessions on the box.

Top-level message in the watched channel = new task -> creates a thread + fresh
claude session. Message inside a known thread = --resume of that thread's session.
State: sessions.json maps thread_id -> session_id.

Instances are configured via .env in BOT_DIR (default: script dir):
  DISCORD_TOKEN=...                      # required
  CHANNEL_NAME=dev                       # channel to watch
  CLAUDE_CWD=/home/tomas                 # cwd for claude sessions
  SYSTEM_PROMPT_FILES=/path/a:/path/b    # optional, concatenated; else default guardrails
  MODEL=claude-fable-5
  EFFORT=xhigh                           # reasoning effort (low|medium|high|xhigh|max);
                                         # auto (or empty) = no --effort flag, model picks.
                                         # A message that starts with `max:` or `xhigh:` runs
                                         # that one turn at that level (split_effort).
  CLAUDE_CODE_AUTO_COMPACT_WINDOW=1000000  # optional, this bot's context window (CLI env);
  COMPACT_AT=750000                      # optional, with HARD_COMPACT_AT: the between-turn
  HARD_COMPACT_AT=900000                 # compaction points (defaults 150k/180k)
  EXTRA_CHANNELS=ops-log                 # optional, extra home channels: plain human
                                         # messages there dispatch tasks too (bot/webhook
                                         # posts still ignored unless trusted + mention)

Messages that @mention a bot are ignored here — those belong to the agentic-bots
persona runner (draft-and-approve), which answers DMs/@mentions. Plain channel
messages belong to this executor.
"""
import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import discord

BASE = Path(os.environ.get("BOT_DIR", Path(__file__).resolve().parent))
ENV = BASE / ".env"
SESSIONS_FILE = BASE / "sessions.json"

GUILD_ID = 1515766239228723410          # Agentic OS
ALLOWED_USERS = {385075348066271233}    # Tomas
DROPS_DIR = Path.home() / "Downloads" / "discord-drops"
CLAUDE_BIN = os.path.expanduser("~/.local/bin/claude")
TIMEOUT_S = 30 * 60
# Channels where channel-agent executors (not the persona runner) own @mentions.
# Must stay in sync with the same default in agentic-os/discord/agent_bots.py.
EXEC_CHANNELS = set(os.environ.get(
    "EXECUTOR_CHANNELS", "dev,coach,assistant,creative,qa,ops-log").split(","))
# Fleet bot user-ids (name -> id). A message AUTHORED by one of these bots that
# @mentions this bot dispatches a real run — inter-agent communication. Regenerate
# via /users/@me per token if bots are added.
try:
    TRUSTED_BOT_IDS = set(json.loads(
        (Path(__file__).resolve().parent / "fleet_bots.json").read_text()).values())
except Exception:
    TRUSTED_BOT_IDS = set()
CHUNK = 1900

DEFAULT_GUARDRAILS = (
    "You are dispatched from a Discord channel in Tomas's Agentic OS server for "
    "development, system-fix and infra tasks across his fleet (see the "
    "fleet-control skill). Rules: (1) Destructive or hard-to-reverse operations "
    "(rm -rf, disabling/removing services or crons, resets, dropping data) require "
    "an explicit in-thread confirmation BEFORE running - state the exact command and "
    "wait for the next message. (2) Never push to work-account (tomas-ejam) repos. "
    "(3) Reply Hermes-style: lead with what changed + proof, short; this lands in "
    "Discord, so no giant walls of text. (4) If blocked on info only Tomas has, ask "
    "in one compact question. (5) To read any Discord channel or thread for context "
    "(cross-channel/thread recall), run: python3 ~/systems/dev-bot/discord_read.py "
    "list | <name-or-id> [N]."
)


# Outbound attachments (2026-12-10): the agent puts `[[attach:/abs/path]]` alone on a line
# of its final reply; send_reply() uploads the file with the last text chunk and drops the
# line. Media and PDF only, so a reply can never ship a key or config file by accident.
ATTACH_RE = re.compile(r"^[ \t]*\[\[attach:[ \t]*(.+?)[ \t]*\]\][ \t]*$\n?", re.M)
ATTACH_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov", ".pdf"}
ATTACH_MAX = 10                       # Discord's per-message file cap
ATTACH_FALLBACK_LIMIT = 10 * 1024 * 1024
ATTACH_HINT = (
    "Attach files to your Discord reply: put `[[attach:/absolute/path]]` alone on a line in "
    "your final message. The bot uploads the file and removes the line. Allowed: png jpg "
    "jpeg webp gif mp4 webm mov pdf; max 10 files; each under the server upload limit "
    "(about 10 MB). When you change something that is seen (a web UI such as CCC, a report "
    "page, a chart, an image, a video cut), attach proof: `~/systems/bin/shot <url|file.html> "
    "[out.png] [--mobile] [--tall]` takes a screenshot and prints its path. Text-only work "
    "needs no attachment."
)


def split_attachments(text: str, limit: int = ATTACH_FALLBACK_LIMIT) -> tuple[str, list[Path], list[str]]:
    """(reply without its attach lines, files to upload, one note per skipped file)."""
    files: list[Path] = []
    notes: list[str] = []
    for raw in ATTACH_RE.findall(text):
        p = Path(os.path.expanduser(raw.strip().strip("`\"'")))
        if not p.is_absolute() or not p.is_file():
            notes.append(f"attachment not found: {raw}")
        elif p.suffix.lower() not in ATTACH_EXT:
            notes.append(f"attachment type not allowed: {p.name}")
        elif p.stat().st_size > limit:
            notes.append(f"attachment too large ({p.stat().st_size / 1e6:.1f} MB): {p}")
        elif p in files:
            continue
        elif len(files) >= ATTACH_MAX:
            notes.append(f"attachment over the {ATTACH_MAX}-file cap: {p.name}")
        else:
            files.append(p)
    return ATTACH_RE.sub("", text), files, notes


async def send_reply(dest, text: str):
    """Send a reply in <=CHUNK pieces, cut at natural boundaries, with any [[attach:...]]
    files on the last piece. Returns the last message sent (the compaction anchor)."""
    limit = getattr(getattr(dest, "guild", None), "filesize_limit", None) or ATTACH_FALLBACK_LIMIT
    text, files, notes = split_attachments(text, limit)
    if notes:
        text = text.rstrip() + "\n" + "\n".join(f"-# ⚠️ {n}" for n in notes)
    text = text.strip() or ("" if files else "(no output)")
    while len(text) > CHUNK:
        window = text[:CHUNK]
        # break at a natural boundary: paragraph > line > word
        cut = window.rfind("\n\n")
        if cut < CHUNK // 2:
            cut = window.rfind("\n")
        if cut < CHUNK // 2:
            cut = window.rfind(" ")
        if cut < CHUNK // 2:
            cut = CHUNK
        await dest.send(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if files:
        try:
            return await dest.send(text or None, files=[discord.File(str(p)) for p in files])
        except discord.HTTPException as e:
            print(f"WARN: attachment upload failed: {e!r}", flush=True)
            text = (text + "\n" if text else "") + (
                f"-# ⚠️ attachment upload failed ({e.status}): " + ", ".join(str(p) for p in files))
    return await dest.send(text[:2000])


# Lean one-shot call (2026-11-12 usage audit): no MCP servers, no settings/hooks, no tools,
# no skills, no transcript. With cwd=/tmp (no project memory) a title call sends about
# 500 tokens; the plain `claude -p` form sent about 46,000. Text-in/text-out helpers only.
LEAN_ARGS = ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--setting-sources", "",
             "--tools", "", "--disable-slash-commands", "--no-session-persistence"]
LEAN_CWD = "/tmp"


def thread_title(text: str, fallback: str) -> str:
    """2-4 word thread name via a cheap haiku call; falls back to truncated text."""
    try:
        p = subprocess.run(
            [CLAUDE_BIN, "-p", "--model", "claude-haiku-4-5-20251001", *LEAN_ARGS,
             "--system-prompt", "You write short ticket titles. Reply with the title only."],
            input="Name this task in 2-4 plain words, like a short ticket title. "
                  f"Reply with the title only, no quotes or punctuation.\n\nTask:\n{text[:600]}",
            capture_output=True, text=True, timeout=25, cwd=LEAN_CWD)
        t = " ".join((p.stdout or "").split()).strip("\"'.,:;")
        if 0 < len(t) <= 80:
            return t
    except Exception as e:
        print(f"[title] error: {e}", flush=True)
    return fallback


def load_env():
    for line in ENV.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k, v)
    # Per-bot context size (2026-11-13). The CLI window itself comes from
    # CLAUDE_CODE_AUTO_COMPACT_WINDOW in the same .env (child claude inherits it; it wins
    # over autoCompactWindow in ~/.claude/settings.json). Keep COMPACT_AT < HARD_COMPACT_AT
    # < that window, so the between-turn compaction here runs before the CLI's own.
    global COMPACT_AT, HARD_COMPACT_AT
    COMPACT_AT = int(os.environ.get("COMPACT_AT", COMPACT_AT))
    HARD_COMPACT_AT = int(os.environ.get("HARD_COMPACT_AT", HARD_COMPACT_AT))


def effort_args(override: str | None = None) -> list[str]:
    """--effort for claude. EFFORT=auto (or empty) omits the flag so the model picks
    its own effort per turn; the CLI only accepts low|medium|high|xhigh|max and
    warns + falls back to default on anything else, so don't pass 'auto' through.
    override = a one-turn level from split_effort() (a `max:` message prefix)."""
    level = (override or os.environ.get("EFFORT", "xhigh")).strip().lower()
    return [] if level in ("", "auto") else ["--effort", level]


# One-turn effort override (2026-11-12): the bots run at a moderate default (.env EFFORT);
# a request that starts with `max:` or `xhigh:` runs that one turn at that level.
# The request sits at the very start of the prompt (resumed thread) or right after the
# Discord-context marker (fresh session). Relayed bot dispatches are wrapped, so they never match.
EFFORT_PREFIX = re.compile(
    r"(\A|\[Latest request addressed to you\]\n)[ \t]*(max|xhigh)[ \t]*:[ \t]*", re.I)


def split_effort(prompt: str) -> tuple[str, str | None]:
    """(prompt without the effort prefix, level or None)."""
    m = EFFORT_PREFIX.search(prompt)
    if not m:
        return prompt, None
    return prompt[:m.start()] + m.group(1) + prompt[m.end():], m.group(2).lower()


def system_prompt() -> str:
    files = os.environ.get("SYSTEM_PROMPT_FILES", "")
    if not files:
        return DEFAULT_GUARDRAILS
    parts = []
    for p in files.split(":"):
        try:
            parts.append(Path(p).read_text().strip())
        except OSError as e:
            print(f"WARN: system prompt file {p}: {e}", flush=True)
    return "\n\n".join(parts) or DEFAULT_GUARDRAILS


def turn_system_prompt(sys_prompt: str | None = None) -> str:
    """The exact system prompt of a bot turn. run_claude and the pre-compact fork must
    send the same text, or the fork's prefix misses the prompt cache."""
    return (sys_prompt or system_prompt()) + "\n\n" + ATTACH_HINT


def load_sessions() -> dict:
    try:
        return json.loads(SESSIONS_FILE.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_sessions(s: dict):
    tmp = SESSIONS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=1))
    tmp.replace(SESSIONS_FILE)


def snippet(text: str, n: int = 80) -> str:
    line = " ".join(text.strip().split())
    return line[:n] + ("…" if len(line) > n else "")


def tool_phrase(name: str, inp: dict) -> str:
    """Plain-English 'what is happening now' phrase for a tool call. Never raw commands."""
    if name == "Bash":
        d = (inp.get("description") or "").strip().rstrip(".")
        return f"{d}…" if d else "Running a command…"
    if name == "Read":
        f = os.path.basename(inp.get("file_path", ""))
        return f"Reading {f}…" if f else "Reading a file…"
    if name in ("Edit", "Write", "NotebookEdit"):
        f = os.path.basename(inp.get("file_path", ""))
        return f"Editing {f}…" if f else "Editing a file…"
    if name in ("Grep", "Glob"):
        return "Searching the code…"
    if name in ("Task", "Agent"):
        d = (inp.get("description") or "").strip()
        return f"Delegating: {d}…" if d else "Delegating a subtask…"
    if name == "Skill":
        s = inp.get("skill", "")
        return f"Using the {s} skill…" if s else "Loading a skill…"
    if name == "WebSearch":
        q = snippet(inp.get("query", ""), 50)
        return f"Searching the web: {q}…" if q else "Searching the web…"
    if name == "WebFetch":
        return "Reading a webpage…"
    if name.startswith("mcp__"):
        return f"Using {name.split('__')[-1]}…"
    return f"Using {name}…"


class StatusBoard:
    """One Discord message per task, edited in place: current activity + checklist + counters."""
    MIN_EDIT_GAP = 2.0  # seconds between edits (Discord rate limits)
    MAX_TODOS = 8

    MARKS = {"completed": "☑", "in_progress": "▸", "pending": "◻"}

    def __init__(self, thread: discord.Thread):
        self.thread = thread
        self.msg: discord.Message | None = None
        self.current = "Starting…"
        self.todos: list[dict] = []
        self.steps = 0
        self.started = time.monotonic()
        self._last_edit = 0.0
        self._pending: asyncio.Task | None = None
        self._done = False

    def _counter(self) -> str:
        return f"{self.steps} step" + ("s" if self.steps != 1 else "")

    def _elapsed(self) -> str:
        mins, secs = divmod(int(time.monotonic() - self.started), 60)
        return f"{mins}m {secs:02d}s" if mins else f"{secs}s"

    def _render(self, header: str) -> str:
        lines = [header]
        for td in self.todos[:self.MAX_TODOS]:
            mark = self.MARKS.get(td.get("status"), "◻")
            lines.append(f"{mark} {snippet(td.get('content', ''), 60)}")
        if len(self.todos) > self.MAX_TODOS:
            lines.append(f"… +{len(self.todos) - self.MAX_TODOS} more")
        if not self._done:
            lines.append(f"-# {self._counter()} · {self._elapsed()}")
        return "\n".join(lines)[:1990]

    async def _push(self, header: str | None = None):
        header = header or f"⏳ **{self.current}**"
        try:
            if self.msg is None:
                self.msg = await self.thread.send(self._render(header))
            else:
                await self.msg.edit(content=self._render(header))
            self._last_edit = time.monotonic()
        except discord.HTTPException as e:
            print(f"WARN: status edit failed: {e}", flush=True)

    async def _delayed_push(self, delay: float):
        await asyncio.sleep(delay)
        await self._push()

    async def on_block(self, block: dict):
        t = block.get("type")
        if t == "text":
            s = snippet(block.get("text", ""), 100)
            if not s:
                return
            self.current = s
        elif t == "tool_use":
            self.steps += 1
            name = block.get("name", "?")
            inp = block.get("input") or {}
            if name == "TodoWrite":
                self.todos = inp.get("todos") or []
                active = next((td for td in self.todos if td.get("status") == "in_progress"), None)
                if active:
                    self.current = snippet(active.get("activeForm", ""), 80) + "…"
            else:
                self.current = tool_phrase(name, inp)
        else:
            return  # thinking etc. — narration text covers it
        gap = time.monotonic() - self._last_edit
        if gap >= self.MIN_EDIT_GAP:
            await self._push()
        elif self._pending is None or self._pending.done():
            self._pending = asyncio.create_task(self._delayed_push(self.MIN_EDIT_GAP - gap))

    async def finish(self, header_icon: str, word: str | None = None):
        if self._pending and not self._pending.done():
            self._pending.cancel()
        self._done = True
        word = word or {"✅": "Done", "❌": "Failed", "⏱️": "Timed out"}.get(header_icon, "Done")
        await self._push(f"{header_icon} {word} · {self._counter()} · {self._elapsed()}")


async def save_attachments(msg: discord.Message) -> list[str]:
    """Download message attachments to DROPS_DIR; returns the saved paths."""
    paths: list[str] = []
    if not msg.attachments:
        return paths
    DROPS_DIR.mkdir(parents=True, exist_ok=True)
    for att in msg.attachments:
        name = re.sub(r"[^\w.\- ]", "_", att.filename).strip() or "file"
        path = DROPS_DIR / f"{msg.id}-{name}"
        try:
            await att.save(path)
            paths.append(str(path))
        except (discord.HTTPException, OSError) as e:
            print(f"WARN: attachment save failed ({att.filename}): {e}", flush=True)
    return paths


def with_attachments(content: str, paths: list[str]) -> str:
    if not paths:
        return content
    listing = "\n".join(paths)
    return (f"{content}\n\n[Attachments from this Discord message, saved on the box:\n"
            f"{listing}\nUse these files as part of the task.]")


# Lowered 250k/275k -> 150k/180k on 2026-11-12 (usage audit): every request re-reads the whole
# context and a cold resume re-writes it, so cost grows with context size. These stay below the
# CLI's own auto-compact window (autoCompactWindow 200000 in ~/.claude/settings.json), so the
# between-turn compaction here (with the memory flush) runs first.
# History: ~300k+ contexts got 529-load-shed on every call (INTEL wedge, 2026-08-13).
# These are the defaults; a bot's .env can raise them (COMPACT_AT, HARD_COMPACT_AT) together
# with CLAUDE_CODE_AUTO_COMPACT_WINDOW. dev-bot runs at a 1M window since 2026-11-13 (Tomas).
COMPACT_AT = 150_000  # tokens; compact after the reply once the session is past this
HARD_COMPACT_AT = 180_000  # past this a turn must wait for compaction; below it a new message wins


def session_context_tokens(session_id: str, cwd: str | None = None) -> int:
    """Context the next resume of this session will carry, read from its transcript.
    Last assistant usage after the most recent compact boundary; 0 if unknown."""
    root = Path(os.path.expanduser(cwd or os.environ.get("CLAUDE_CWD", "~"))).resolve()
    proj = str(root).replace("/", "-").replace(".", "-")
    path = Path.home() / ".claude" / "projects" / proj / f"{session_id}.jsonl"
    tokens = 0
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, path.stat().st_size - 262_144))  # usage lives near the end
            for raw in fh.read().decode("utf-8", "replace").splitlines():
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("type") == "system" and d.get("subtype") == "compact_boundary":
                    tokens = 0
                elif d.get("type") == "assistant":
                    u = (d.get("message") or {}).get("usage") or {}
                    t = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                         + u.get("cache_creation_input_tokens", 0))
                    if t:
                        tokens = t
    except OSError:
        return 0
    return tokens


PRE_COMPACT_FLUSH_PROMPT = (
    "[Pre-compression memory flush — Tomas's standing rule, 2026-08-27] This session's "
    "context is about to be compacted. Before it is: persist anything durable from this "
    "session that is NOT yet saved — decisions Tomas made, corrections he gave, canon/"
    "product facts, task state and open threads, gotchas learned — to your memory "
    "directory per your memory instructions (one fact per file, MEMORY.md pointer). "
    "Skip anything already recorded in memory, canon, or a repo. If nothing qualifies, "
    "save nothing. Reply with one line: what you saved, or 'nothing new'."
)

COMPACT_PRESERVE = (
    "Preserve in full: outstanding tasks and their exact state, decisions made and their "
    "reasons, file paths and IDs touched, facts Tomas asked to remember, and any "
    "instructions he gave for future turns."
)


_FLUSHES: dict[str, asyncio.Task] = {}  # session_id -> running memory flush (one at a time)


async def _run_quiet(cmd: list[str], workdir: str, env: dict, timeout: float) -> int | None:
    """Run a subprocess silently; returncode, or None on timeout. Cancel-safe: a
    cancelled caller terminates the child instead of orphaning it."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, cwd=workdir, env=env,
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        return await asyncio.wait_for(proc.wait(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as e:
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 10)
            except asyncio.TimeoutError:
                proc.kill()
        if isinstance(e, asyncio.CancelledError):
            raise
        return None


async def compact_session(session_id: str, cwd: str | None = None, model: str | None = None,
                          sys_prompt: str | None = None) -> bool:
    """Run /compact on a session between turns, before it reaches 529-shed size.
    The memory-save turn runs on a FORK of the session, detached and in parallel
    (2026-10-06): nothing durable is lost, but it no longer adds to the wait, and a
    cancelled compaction doesn't kill it. Same model/system prompt as the bot's turns
    so the fork's 250k prefix is a prompt-cache hit."""
    env = dict(os.environ)
    env["PATH"] = os.path.expanduser("~/.local/bin") + ":" + env.get("PATH", "")
    workdir = os.path.expanduser(cwd or os.environ.get("CLAUDE_CWD", "~"))
    flush = _FLUSHES.get(session_id)
    if flush is None or flush.done():
        flush_cmd = [
            CLAUDE_BIN, "-p", PRE_COMPACT_FLUSH_PROMPT, "--resume", session_id, "--fork-session",
            "--model", model or os.environ.get("MODEL", "claude-fable-5"),
            *effort_args(),
            "--append-system-prompt", turn_system_prompt(sys_prompt),
        ]
        # CLAUDE_INVOKED_BY: memory-compiler hooks skip the fork (the real session's
        # PreCompact hook already captures this transcript)
        flush_env = dict(env, CLAUDE_INVOKED_BY="bot-precompact-flush")
        _FLUSHES[session_id] = asyncio.create_task(_run_quiet(flush_cmd, workdir, flush_env, 900))
    rc = await _run_quiet([CLAUDE_BIN, "-p", "--resume", session_id, "/compact " + COMPACT_PRESERVE],
                          workdir, env, 600)
    return rc == 0


class Compaction:
    """Compacts one session between turns. The reply it follows gets a 🗜️ reaction that
    turns ✅ when done (2026-10-06, replaces the chat notes). Below HARD_COMPACT_AT a new
    message cancels it: the turn runs on the full context and compaction retries after
    that reply. Above it, whoever is waiting sees a live elapsed timer, not a guessed ETA."""
    TICK = 15  # seconds between timer edits

    def __init__(self, thread, session_id: str, anchor: discord.Message | None = None,
                 cwd: str | None = None, model: str | None = None, sys_prompt: str | None = None):
        self.thread, self.anchor = thread, anchor
        self.cancellable = session_context_tokens(session_id, cwd=cwd) <= HARD_COMPACT_AT
        self.started = time.monotonic()
        self.note: discord.Message | None = None
        self.ticker: asyncio.Task | None = None
        self.task = asyncio.create_task(self._run(session_id, cwd, model, sys_prompt))

    def _elapsed(self) -> str:
        mins, secs = divmod(int(time.monotonic() - self.started), 60)
        return f"{mins}m {secs:02d}s" if mins else f"{secs}s"

    async def _react(self, remove: str | None = None, add: str | None = None):
        if self.anchor is None:
            return
        try:
            if remove:
                await self.anchor.remove_reaction(remove, self.thread.guild.me)
            if add:
                await self.anchor.add_reaction(add)
        except discord.HTTPException:
            pass

    async def _run(self, session_id, cwd, model, sys_prompt) -> bool:
        try:
            await self._react(add="🗜️")
            ok = await compact_session(session_id, cwd=cwd, model=model, sys_prompt=sys_prompt)
        except asyncio.CancelledError:
            await self._finish(None)
            raise
        await self._finish(ok)
        return ok

    async def _finish(self, ok: bool | None):
        if self.ticker:
            self.ticker.cancel()
            await asyncio.gather(self.ticker, return_exceptions=True)
        await self._react(remove="🗜️", add={True: "✅", False: "⚠️"}.get(ok))
        if self.note:
            text = {True: f"🗜️ Compacted in {self._elapsed()} — on your message now.",
                    False: "🗜️ Compaction failed — continuing on the full context.",
                    None: "🗜️ Compaction paused — answering you first."}[ok]
            try:
                await self.note.edit(content=text)
            except discord.HTTPException:
                pass

    def show_wait(self):
        """Someone is now waiting on this compaction — show the live timer."""
        if self.ticker is None and not self.task.done():
            self.ticker = asyncio.create_task(self._tick())

    def interrupt(self):
        """A new message arrived: cancel if the full context is still safe, else show the timer."""
        if self.task.done():
            return
        if self.cancellable:
            self.task.cancel()
        else:
            self.show_wait()

    async def _tick(self):
        try:
            while True:
                text = (f"🗜️ Compacting first — session is too big to answer on safely · "
                        f"{self._elapsed()}")
                if self.note is None:
                    self.note = await self.thread.send(text)
                else:
                    await self.note.edit(content=text)
                await asyncio.sleep(self.TICK)
        except discord.HTTPException:
            pass


AUTO_CONTINUE_PROMPT = (
    "[Auto-continue] Your previous turn hit the bot's 30-min limit and was cut off mid-task. "
    "Continue from where you stopped; don't redo finished steps.")


async def run_turn(thread, prompt: str, resume: str | None, runner=None,
                   **kw) -> tuple[str, str | None]:
    """One task turn with its status board. A 30-min timeout auto-continues once in the
    same session (2026-10-06); a second one pings Tomas instead of silently stopping."""
    runner = runner or run_claude  # resolved at call time: codex_bot patches run_claude
    effort_once = split_effort(prompt)[1]  # a `max:` turn keeps its level when it auto-continues
    for attempt in (1, 2):
        board = StatusBoard(thread)
        async with thread.typing():
            reply, session_id = await runner(prompt, resume, on_block=board.on_block, **kw)
        resume = session_id or resume
        timed_out = reply.startswith("⏱️")
        if timed_out and resume and attempt == 1:
            await board.finish("⏱️", "30 min hit — auto-continuing")
            prompt = (f"{effort_once}: " if effort_once else "") + AUTO_CONTINUE_PROMPT
            continue
        await board.finish("⏱️" if timed_out else "❌" if reply.startswith("❌") else "✅")
        break
    if timed_out:
        owner = next(iter(ALLOWED_USERS))
        reply = (f"<@{owner}> ⏱️ Still not finished after 2 × 30 min, so I stopped. "
                 "The session is saved — reply here to continue it.")
    return reply, resume


async def run_claude(prompt: str, resume: str | None, on_block=None,
                     cwd: str | None = None, model: str | None = None,
                     sys_prompt: str | None = None) -> tuple[str, str | None]:
    """Streams claude's work via on_block(content_block). Returns (reply_text, session_id).
    cwd/model/sys_prompt override the instance .env config (used by general_bot)."""
    prompt, effort_once = split_effort(prompt)
    cmd = [
        CLAUDE_BIN, "-p", prompt,
        "--model", model or os.environ.get("MODEL", "claude-fable-5"),
        *effort_args(effort_once),
        "--dangerously-skip-permissions",
        "--output-format", "stream-json",
        "--verbose",
        "--append-system-prompt", turn_system_prompt(sys_prompt),
    ]
    if resume:
        cmd += ["--resume", resume]
    env = dict(os.environ)
    env["PATH"] = os.path.expanduser("~/.local/bin") + ":" + env.get("PATH", "")
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=os.path.expanduser(cwd or os.environ.get("CLAUDE_CWD", "~")),
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=32 * 1024 * 1024,
    )
    stderr_task = asyncio.create_task(proc.stderr.read())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + TIMEOUT_S
    result_text: str | None = None
    session_id = resume
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError
            line = await asyncio.wait_for(proc.stdout.readline(), remaining)
            if not line:
                break
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            t = ev.get("type")
            if t == "system" and ev.get("subtype") == "init":
                session_id = ev.get("session_id") or session_id
            elif t == "assistant" and on_block:
                for block in (ev.get("message") or {}).get("content") or []:
                    await on_block(block)
            elif t == "result":
                result_text = ev.get("result")
                session_id = ev.get("session_id") or session_id
    except asyncio.TimeoutError:
        proc.kill()
        stderr_task.cancel()
        return ("⏱️ Task timed out after 30 min. The session is saved - reply here to continue it.", session_id)
    except ValueError:
        # stream-json line exceeded the buffer limit (huge tool result) — readline raises ValueError
        proc.kill()
        stderr_task.cancel()
        return ("❌ Output stream overflowed the line buffer (oversized tool result). "
                "The session is saved - reply here to continue it.", session_id)
    rc = await proc.wait()
    err = await stderr_task
    if result_text is None:
        tail = (err or b"").decode(errors="replace")[-800:]
        return (f"❌ claude exited {rc}:\n```\n{tail or '(no output)'}\n```", session_id)
    return (result_text or "(empty result)", session_id)


async def thread_context(thread: discord.Thread, limit: int = 15) -> str:
    """Last messages of a thread, oldest first, for a bot joining mid-conversation."""
    lines = []
    try:
        async for m in thread.history(limit=limit):
            txt = " ".join(m.content.split())
            if not txt or txt.startswith(("⏳", "☑", "◻", "▸", "-#")):
                continue  # skip live status boards
            lines.append(f"{m.author.display_name}: {txt[:400]}")
    except discord.HTTPException:
        pass
    return "\n".join(reversed(lines))


async def channel_context(channel, exclude_thread_id: int | None = None,
                          limit: int = 10, thread_tails: int = 2) -> str:
    """Recent parent-channel messages + tails of the most recently active threads.
    Injected into fresh sessions so terse follow-ups ('A', 'yes do that') that refer
    to a conversation in the channel or a sibling thread still resolve."""
    if channel is None:
        return ""
    parts = []
    lines = []
    try:
        async for m in channel.history(limit=limit):
            if m.id == exclude_thread_id:
                continue  # the triggering message itself (thread id == starter msg id)
            txt = " ".join(m.content.split())
            if not txt or txt.startswith(("⏳", "☑", "◻", "▸", "-#")):
                continue
            lines.append(f"{m.author.display_name}: {txt[:400]}")
    except discord.HTTPException:
        pass
    if lines:
        parts.append(f"[#{channel.name} recent messages]\n" + "\n".join(reversed(lines)))
    threads = [t for t in getattr(channel, "threads", []) if t.id != exclude_thread_id]
    threads.sort(key=lambda t: t.last_message_id or 0, reverse=True)
    for t in threads[:thread_tails]:
        tail = await thread_context(t, limit=8)
        if tail:
            parts.append(f"[thread “{t.name}” recent messages]\n{tail}")
    return "\n\n".join(parts)


class ChannelAgent(discord.Client):
    def __init__(self, channel_name: str):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.channel_name = channel_name
        self.sessions = load_sessions()
        self.locks: dict[int, asyncio.Lock] = {}
        self.queues: dict[int, list[str]] = {}
        self.compactions: dict[int, Compaction] = {}
        self.bot_dispatches: dict[int, list[float]] = {}
        self.channel_id: int | None = None
        self.extra_names = {c.strip() for c in os.environ.get(
            "EXTRA_CHANNELS", "").split(",") if c.strip()}
        self.extra_ids: set[int] | None = None

    def resolve_channel(self) -> int | None:
        if self.channel_id is None:
            guild = self.get_guild(GUILD_ID)
            chan = discord.utils.get(guild.text_channels, name=self.channel_name) if guild else None
            if chan:
                self.channel_id = chan.id
                print(f"channel-agent: watching #{chan.name} ({chan.id})", flush=True)
        return self.channel_id

    def home_channel_ids(self) -> set[int]:
        """Main channel + EXTRA_CHANNELS — plain human messages in any of these dispatch."""
        ids = {cid} if (cid := self.resolve_channel()) is not None else set()
        if self.extra_ids is None and self.extra_names:
            guild = self.get_guild(GUILD_ID)
            if guild:
                found = {c.id for c in guild.text_channels if c.name in self.extra_names}
                if found:
                    self.extra_ids = found
                    print(f"channel-agent: extra channels {sorted(self.extra_names)} -> {sorted(found)}", flush=True)
        return ids | (self.extra_ids or set())

    async def on_ready(self):
        print(f"channel-agent ready as {self.user}; #{self.channel_name} found: "
              f"{self.resolve_channel() is not None}", flush=True)

    def lock_for(self, tid: int) -> asyncio.Lock:
        return self.locks.setdefault(tid, asyncio.Lock())

    BOT_DISPATCH_MAX, BOT_DISPATCH_WINDOW = 5, 600  # per-channel inter-agent loop breaker

    def bot_dispatch_ok(self, cid: int) -> bool:
        now = time.monotonic()
        hist = self.bot_dispatches.setdefault(cid, [])
        hist[:] = [t for t in hist if now - t < self.BOT_DISPATCH_WINDOW]
        if len(hist) >= self.BOT_DISPATCH_MAX:
            print(f"WARN: inter-agent dispatch cap hit in {cid}", flush=True)
            return False
        hist.append(now)
        return True

    async def send_chunked(self, dest, text: str):
        return await send_reply(dest, text)

    def queue_for(self, tid: int) -> list[str]:
        return self.queues.setdefault(tid, [])

    async def thread_context(self, thread: discord.Thread, limit: int = 15) -> str:
        return await thread_context(thread, limit)

    async def enqueue(self, thread: discord.Thread, prompt: str, msg: discord.Message | None = None):
        """Terminal-style: messages sent while a task runs are queued, never interrupt it.
        They're delivered (batched) to the same session as soon as the current turn ends."""
        self.queue_for(thread.id).append(prompt)
        if c := self.compactions.get(thread.id):
            c.interrupt()
        if self.lock_for(thread.id).locked():
            if msg:
                try:
                    await msg.add_reaction("📨")
                except discord.HTTPException:
                    pass
            return
        asyncio.create_task(self.drain(thread))

    async def drain(self, thread: discord.Thread):
        async with self.lock_for(thread.id):
            q = self.queue_for(thread.id)
            while q:
                prompt = "\n\n".join(q)
                q.clear()
                resume = self.sessions.get(str(thread.id))  # resolved NOW, not at message time
                if resume is None:
                    # Fresh session — give it the conversation so far: this thread (when
                    # @mentioned into an existing one) AND the surrounding channel + sibling
                    # threads, so a terse new task ('A') referring to a prior exchange lands.
                    ctx_parts = []
                    tctx = await self.thread_context(thread)
                    if tctx:
                        ctx_parts.append(f"[This thread so far, oldest first]\n{tctx}")
                    cctx = await channel_context(thread.parent, exclude_thread_id=thread.id)
                    if cctx:
                        ctx_parts.append(cctx)
                    if ctx_parts:
                        ctx = "\n\n".join(ctx_parts)
                        prompt = (f"[Discord context — background only; the request may refer "
                                  f"to it (e.g. picking an option offered earlier)]\n{ctx}\n\n"
                                  f"[Latest request addressed to you]\n{prompt}")
                try:
                    if resume and session_context_tokens(resume) > HARD_COMPACT_AT:
                        c = Compaction(thread, resume)  # too big to run on: wait, with a timer
                        c.show_wait()
                        await asyncio.wait({c.task})
                    reply, session_id = await run_turn(thread, prompt, resume)
                    if session_id:
                        self.sessions[str(thread.id)] = session_id
                        save_sessions(self.sessions)
                    last = await self.send_chunked(thread, reply)
                    # compact now, while Tomas reads — unless his next message is already
                    # queued and the context is still safe to run on
                    sid = session_id or resume
                    tokens = session_context_tokens(sid) if sid else 0
                    if tokens > COMPACT_AT and (not q or tokens > HARD_COMPACT_AT):
                        c = self.compactions[thread.id] = Compaction(thread, sid, anchor=last)
                        if q:
                            c.show_wait()
                        await asyncio.wait({c.task})
                        self.compactions.pop(thread.id, None)
                except Exception as e:
                    # drain() runs as a bare create_task — an uncaught exception dies
                    # silently and leaves the thread with a dangling status board.
                    print(f"ERROR: drain({thread.id}): {e!r}", flush=True)
                    try:
                        await thread.send(f"❌ Task crashed: `{e!r}`"[:1980] + "\nReply here to retry.")
                    except Exception:
                        pass
        if self.queue_for(thread.id):  # message raced in between final check and lock release
            asyncio.create_task(self.drain(thread))

    async def on_message(self, msg: discord.Message):
        if msg.author.id == getattr(self.user, "id", None):
            return
        if not msg.content.strip() and not msg.attachments:
            return
        # Mention dispatch (2026-07-29): @mentioning THIS bot (user OR its managed role)
        # anywhere in an executor channel dispatches a real tool session here — the
        # tool-less persona runner yields these (it keeps war-room/DMs). Mentions of
        # OTHER bots only are their executors' business.
        me = msg.guild.me if msg.guild else None
        my_roles = {r.id for r in getattr(me, "roles", [])}
        mentions_me = (self.user in msg.mentions
                       or any(r.managed and r.id in my_roles for r in msg.role_mentions))
        other_bot = (any(m.bot and m.id != self.user.id for m in msg.mentions)
                     or any(r.managed and r.id not in my_roles for r in msg.role_mentions))
        if msg.author.bot:
            # Inter-agent dispatch (2026-07-29): a trusted fleet bot @mentioning this
            # bot triggers a real run. Cap per channel breaks mention loops.
            if msg.author.id not in TRUSTED_BOT_IDS or not mentions_me:
                return
            if not self.bot_dispatch_ok(msg.channel.id):
                return
        elif msg.author.id not in ALLOWED_USERS:
            return
        if other_bot and not mentions_me:
            return
        parent = msg.channel.parent if isinstance(msg.channel, discord.Thread) else msg.channel
        home = getattr(parent, "id", None) in self.home_channel_ids()
        if not home and not (mentions_me and getattr(parent, "name", None) in EXEC_CHANNELS):
            return
        content = msg.content
        if mentions_me:
            content = content.replace(f"<@{self.user.id}>", "").replace(f"<@!{self.user.id}>", "")
            for r in msg.role_mentions:
                if r.managed and r.id in my_roles:
                    content = content.replace(f"<@&{r.id}>", "")
            content = content.strip() or msg.content
        if msg.author.bot:
            content = (f"[Dispatched by fellow agent {msg.author.display_name} — its request is "
                       f"below. Reply with the result. Only @mention another agent if you need "
                       f"them to act; never mention one just to acknowledge.]\n{content}")
        # Follow-up inside a thread
        if isinstance(msg.channel, discord.Thread):
            prompt = with_attachments(content, await save_attachments(msg))
            await self.enqueue(msg.channel, prompt, msg)
            return
        # New task at channel top level
        files = await save_attachments(msg)
        fallback = (content.strip().replace("\n", " ")[:80]
                    or (msg.attachments[0].filename[:80] if msg.attachments else "task"))
        name = await asyncio.to_thread(thread_title, content or fallback, fallback)
        try:
            thread = await msg.create_thread(name=name)
        except discord.HTTPException:
            # another mentioned bot created the thread first (thread id == message id)
            thread = msg.channel.get_thread(msg.id) or await self.fetch_channel(msg.id)
        await self.enqueue(thread, with_attachments(content, files))


def main():
    load_env()
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        sys.exit("DISCORD_TOKEN missing in .env")
    ChannelAgent(os.environ.get("CHANNEL_NAME", "dev")).run(token)


if __name__ == "__main__":
    main()
