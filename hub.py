#!/usr/bin/env python3
"""Claude Hub: a local page that lists every Claude Code conversation on this
Mac and reopens any of them in Terminal with one click.

Runs as a login item (LaunchAgent) on http://127.0.0.1:8777.
Only the Python standard library is used. Works on Python 3.9+.
"""
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PORT = int(os.environ.get("CLAUDE_HUB_PORT") or 8777)
TERMINAL_APP = "Terminal"
POLL_SECONDS = 4

HOME = os.path.expanduser("~")
CLAUDE_DIR = os.path.join(HOME, ".claude")
PROJECTS_DIR = os.path.join(CLAUDE_DIR, "projects")
LIVE_DIR = os.path.join(CLAUDE_DIR, "sessions")
BASE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE, "state")
LAUNCH_DIR = os.path.join(STATE_DIR, "launch")
INDEX_FILE = os.path.join(STATE_DIR, "index.json")
HUB_FILE = os.path.join(STATE_DIR, "hub.json")
INDEX_VERSION = 6
TEXT_DIR = os.path.join(STATE_DIR, "text")   # what was said in each conversation, kept for searching
SETTINGS_FILE = os.path.join(CLAUDE_DIR, "settings.json")
DEFAULT_WINDOW = 200000     # tokens a conversation holds before Claude Code compacts it, unless
BIG_WINDOW = 1000000        # the settings or what the hub has seen say this Mac uses the large one
MAX_TEXT = 20000            # characters kept per message for searching
ARCHIVE_DIR = os.path.join(BASE, "archive")
TAR = "/usr/bin/tar"
TRASH_DIR = os.path.join(HOME, ".Trash")
APP_PATH = os.path.join(HOME, "Applications", "Claude Hub.app")
TINT_TOOL = os.path.join(BASE, "terminal", "bin", "termtint")
# Window colours a conversation can have: termtint's name -> the dot colour shown on the hub page.
COLOURS = {"blue": "#4f8fe6", "green": "#3fae6a", "purple": "#8f6fe0", "teal": "#2fa8a8",
           "pink": "#e0679c", "yellow": "#d9a521", "orange": "#d9763f", "red": "#d9534a",
           "gray": "#8a8780"}
AUTO_COLOURS = [c for c in COLOURS if c != "gray"]   # gray = no tint; only when picked by hand
# The Terminal look the hub can adjust: text size and the colour of bold text.
LOOK_PROFILE = "Claude Dark"
BOLD_COLOURS = {"gold": "#FFD79A", "white": "#FFFFFF", "peach": "#F7B594", "sky": "#A9D1FF", "mint": "#A8E6B4"}
TEXT_SIZES = [12, 13, 14, 15, 16, 17, 18, 19, 20, 22, 24]
# Other places Claude Code keeps files for one conversation, by session id.
SIDE_DIRS = ("file-history", "session-env", "uploads")
PART_NAMES = {"tool-results": "saved tool output", "subagents": "subagents",
              "file-history": "file backups", "uploads": "uploads"}

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TS_RE = re.compile(rb'"timestamp":"(\d{4}-\d\d-\d\dT[\d:.]+Z)"')
REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
SKIP_PREFIXES = (
    "<local-command", "<command-name>", "<command-message>", "<task-notification",
    "<bash-", "[Request interrupted", "Caveat: The messages below",
)
JUNK_DIRS = (os.path.join(CLAUDE_DIR, ""), "/private/tmp/", "/tmp/", "/private/var/", "/var/")

lock = threading.RLock()
index = {}      # transcript path -> scanned facts
live = {}       # session id -> running process facts
hub = {}        # pins, hidden, names, restore set, settings
status = {"indexing": True, "started": time.time()}
archived = {}   # session id -> facts about a compressed conversation
jobs = {}       # session id -> {"kind": "archive" | "restore", "error": ...}
job_queue = queue.Queue()
launches = {}   # launch name -> {"colour", "time"}: windows opened a moment ago, not yet seen as live
# Windows the hub opens run Claude Code with its own window title turned off, so the hub can keep
# the title bar showing the conversation's name from the hub.
TITLE_OFF = "CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1"
title_state = {}   # claude pid -> {"owned": the hub sets this window's title, "title": last one it set}
title_lock = threading.Lock()
text_cache = {}    # session id -> (file time, [(who, when, text, lowered text)])
text_lock = threading.Lock()
windows = {"mtime": None, "by_model": {}}   # compaction window per model, from Claude Code's settings
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
work_lock = threading.Lock()  # one compress or unpack at a time


class HubError(Exception):
    """A problem worth showing to the person as it is."""


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- storage

def load_json(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(data, fh)
    os.replace(tmp, path)


def save_hub():
    with lock:
        save_json(HUB_FILE, hub)


# ---------------------------------------------------------------- scanning

def encode_path(p):
    """How Claude Code names a project folder after the launch directory."""
    return re.sub(r"[^A-Za-z0-9]", "-", p)


def decode_folder(name):
    """Find the real directory for a project folder name by walking the disk."""
    def walk(path, rest, depth):
        if not rest:
            return path
        if depth > 12:
            return None
        try:
            entries = os.listdir(path)
        except OSError:
            return None
        for e in entries:
            enc = "-" + encode_path(e)
            if rest == enc or rest.startswith(enc + "-"):
                full = os.path.join(path, e)
                if os.path.isdir(full):
                    found = walk(full, rest[len(enc):], depth + 1)
                    if found:
                        return found
        return None
    return walk("/", name, 0)


def prompt_text(o):
    """The text a person typed, or None for tool results and harness rows."""
    if o.get("isMeta") or o.get("isSidechain") or o.get("isCompactSummary") \
            or o.get("isVisibleInTranscriptOnly"):
        return None
    content = (o.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                return None
            if block.get("type") == "text":
                parts.append(block.get("text") or "")
        text = "\n".join(parts)
    else:
        return None
    text = REMINDER_RE.sub("", text)
    text = re.sub(r"</?pasted_content[^>]*>", "", text).strip()
    if text.startswith("\u276f"):
        text = text[1:].strip()
    if not text or text.startswith(SKIP_PREFIXES):
        return None
    return text


def new_entry():
    return {"v": INDEX_VERSION, "offset": 0, "text_size": 0, "ctx": None, "prompts": 0, "custom_title": None,
            "ai_title": None, "first_prompt": None, "first_ts": None,
            "recent": [], "cwd_tail": [], "cwds": [], "launch": None,
            "last_ts": None, "last_reply": None}


def scan_transcript(path, entry):
    """Read whatever was appended to a transcript since the last scan."""
    st = os.stat(path)
    if entry is None or entry.get("v") != INDEX_VERSION or st.st_size < entry.get("offset", 0):
        entry = new_entry()
    text_file = os.path.join(TEXT_DIR, os.path.basename(path)[:-6] + ".jsonl")
    if entry["offset"] and not os.path.isfile(text_file):
        entry = new_entry()   # the search text went missing: read the conversation again
    offset = entry["offset"]
    said = []                 # (who, when, text) found in this pass
    with open(path, "rb") as fh:
        fh.seek(offset)
        for line in fh:
            if not line.endswith(b"\n"):
                break  # still being written
            offset += len(line)
            if line.startswith(b'{"type":"'):
                kind = line[9:line.find(b'"', 9)]
                if kind in (b"custom-title", b"ai-title"):
                    try:
                        o = json.loads(line)
                    except ValueError:
                        continue
                    if kind == b"custom-title":
                        entry["custom_title"] = o.get("customTitle") or entry["custom_title"]
                    else:
                        entry["ai_title"] = o.get("aiTitle") or entry["ai_title"]
                continue
            head = line[:400]
            if b'"isSidechain":true' in head:
                continue
            if b'"role":"assistant","content":[{"type":"text"' in head:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                reply = "\n".join(b.get("text") or "" for b in (o.get("message") or {}).get("content") or []
                                  if isinstance(b, dict) and b.get("type") == "text").strip()
                if reply:
                    said.append(("a", o.get("timestamp"), reply))
                continue
            if b'"type":"user"' not in head:
                continue
            if b'"type":"tool_result"' in line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("type") != "user":
                continue
            text = prompt_text(o)
            if not text:
                continue
            entry["prompts"] += 1
            ts = o.get("timestamp")
            cwd = o.get("cwd")
            said.append(("u", ts, text))
            if entry["first_prompt"] is None:
                entry["first_prompt"] = text[:300]
                entry["first_ts"] = ts
            entry["recent"] = (entry["recent"] + [{"t": text[:600], "ts": ts}])[-5:]
            if cwd:
                entry["cwd_tail"] = (entry["cwd_tail"] + [cwd])[-60:]
                if cwd not in entry["cwds"] and len(entry["cwds"]) < 40:
                    entry["cwds"].append(cwd)
    # Keep the text file exactly in step with the offset, even if the hub stopped half-way last time.
    os.makedirs(TEXT_DIR, exist_ok=True)
    with open(text_file, "ab") as fh:
        fh.truncate(entry.get("text_size", 0))
        fh.seek(0, os.SEEK_END)
        for who, ts, text in said:
            fh.write(json.dumps({"w": who, "ts": ts, "t": text[:MAX_TEXT]}).encode() + b"\n")
        entry["text_size"] = fh.tell()
    entry["offset"] = offset
    entry["size"] = st.st_size
    entry["mtime"] = st.st_mtime
    entry["parts"] = disk_parts(path, st.st_size)
    entry["disk"] = sum(n for _, n in entry["parts"])
    read_tail(path, st.st_size, entry)
    if not entry["launch"]:
        entry["launch"] = find_launch_dir(path, entry)
    return entry


def side_paths(path):
    """Folders that belong to the same conversation as a transcript."""
    sid = os.path.basename(path)[:-6]
    return [path[:-6]] + [os.path.join(CLAUDE_DIR, d, sid) for d in SIDE_DIRS]


def tree_size(root):
    total = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def disk_parts(path, transcript_size):
    """What a conversation's space on disk is made of."""
    sid = os.path.basename(path)[:-6]
    parts = [["transcript", transcript_size]]
    other = 0
    found = []
    try:
        found = [(c, os.path.join(path[:-6], c)) for c in os.listdir(path[:-6])]
    except OSError:
        pass
    found += [(d, os.path.join(CLAUDE_DIR, d, sid)) for d in SIDE_DIRS]
    for name, full in found:
        try:
            n = tree_size(full) if os.path.isdir(full) and not os.path.islink(full) \
                else os.lstat(full).st_size
        except OSError:
            continue
        if name in PART_NAMES:
            parts.append([PART_NAMES[name], n])
        else:
            other += n
    if other:
        parts.append(["other files", other])
    return [part for part in parts if part[1] > 0]


def read_tail(path, size, entry):
    """Last activity time and Claude's last reply, from the end of the file."""
    chunk_size = 2_000_000
    with open(path, "rb") as fh:
        start = max(0, size - chunk_size)
        fh.seek(start)
        chunk = fh.read()
    stamps = TS_RE.findall(chunk)
    last = stamps[-1].decode() if stamps else None
    if entry["recent"]:
        prompt_ts = entry["recent"][-1].get("ts")
        if prompt_ts and (not last or prompt_ts > last):
            last = prompt_ts
    entry["last_ts"] = last or entry.get("last_ts")
    lines = chunk.split(b"\n")
    if start > 0:
        lines = lines[1:]
    read_context(lines, entry)
    for line in reversed(lines):
        if b'"type":"assistant"' not in line or b'"type":"text"' not in line:
            continue
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if o.get("type") != "assistant" or o.get("isSidechain"):
            continue
        parts = [b.get("text") or "" for b in (o.get("message") or {}).get("content") or []
                 if isinstance(b, dict) and b.get("type") == "text"]
        text = "\n".join(parts).strip()
        if text:
            entry["last_reply"] = text[:900]
            return


def read_context(lines, entry):
    """How many tokens the conversation holds right now: what Claude's latest reply was sent with,
    or the size right after a compaction if that came later."""
    after_compaction = None   # tokens left by a compaction that came after the latest reply
    for line in reversed(lines):
        head = line[:400]
        if after_compaction is None and b'"subtype":"compact_boundary"' in line[:2000]:
            try:
                tokens = int((json.loads(line).get("compactMetadata") or {}).get("postTokens") or 0)
            except (ValueError, TypeError):
                tokens = 0
            if not tokens:
                entry["ctx"] = None   # compacted, new size not recorded: unknown until the next reply
                return
            after_compaction = tokens
            continue
        if b'"role":"assistant"' not in head or b'"isSidechain":true' in head or b'"usage"' not in line:
            continue
        try:
            msg = json.loads(line).get("message") or {}
        except ValueError:
            continue
        use = msg.get("usage") or {}
        tokens = sum(int(use.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                    "cache_creation_input_tokens", "output_tokens"))
        if tokens and msg.get("model") != "<synthetic>":
            entry["ctx"] = {"tokens": after_compaction or tokens, "model": msg.get("model")}
            return
    if after_compaction:
        entry["ctx"] = {"tokens": after_compaction, "model": (entry.get("ctx") or {}).get("model")}


def context_of(entry):
    """Tokens in use and the size at which Claude Code compacts, for the meter on the page."""
    ctx = entry.get("ctx")
    if not ctx:
        return None
    try:
        mtime = os.path.getmtime(SETTINGS_FILE)
    except OSError:
        mtime = None
    if mtime != windows["mtime"]:
        models = (load_json(SETTINGS_FILE, {}) or {}).get("modelSettings") or {}
        windows["by_model"] = {m: v.get("autoCompactWindow") for m, v in models.items()
                               if isinstance(v, dict) and isinstance(v.get("autoCompactWindow"), int)}
        windows["mtime"] = mtime
    # The size is not written in the conversation. Use the model's own setting; else any size set
    # for another model on this Mac; else the large one once a conversation is seen above the
    # standard size; else the standard size.
    limit = windows["by_model"].get(ctx.get("model"))
    if not limit or limit <= 0:
        seen = hub.setdefault("big_window", {})
        if ctx["tokens"] > DEFAULT_WINDOW and ctx.get("model") and not seen.get(ctx["model"]):
            seen[ctx["model"]] = True
        limit = max(windows["by_model"].values(), default=0) or (
            BIG_WINDOW if seen.get(ctx.get("model")) else DEFAULT_WINDOW)
    return {"tokens": ctx["tokens"], "limit": max(limit, ctx["tokens"]), "model": ctx.get("model")}


def load_text(sid):
    """Everything said in a conversation, as kept by the scanner."""
    path = os.path.join(TEXT_DIR, sid + ".jsonl")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return []
    with text_lock:
        hit = text_cache.get(sid)
        if hit and hit[0] == mtime:
            return hit[1]
    msgs = []
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                text = o.get("t") or ""
                msgs.append((o.get("w"), o.get("ts"), text, text.lower()))
    except OSError:
        return []
    with text_lock:
        text_cache[sid] = (mtime, msgs)
    return msgs


def search(q):
    """Conversations where a message, yours or Claude's, holds every word of `q`."""
    q = " ".join((q or "").split())[:200]
    words = q.lower().split()[:8]
    if len("".join(words)) < 2:
        return {"q": q, "hits": {}}
    with lock:
        sids = [os.path.basename(path)[:-6] for path in index] + list(archived)
    hits = {}
    for sid in sids:
        found = [m for m in load_text(sid) if all(w in m[3] for w in words)]
        if not found:
            continue
        snips = []
        for who, ts, text, low in reversed(found[-3:]):
            at = max(0, min(min(low.find(w) for w in words), len(text)))
            start, end = max(0, at - 70), min(len(text), at + 150)
            snips.append({"w": who, "ts": ts, "t": ("\u2026" if start else "") + " ".join(text[start:end].split())
                          + ("\u2026" if end < len(text) else "")})
        hits[sid] = {"count": len(found), "snips": snips}
    return {"q": q, "hits": hits}


def find_launch_dir(path, entry):
    """The directory `claude` was started in; --resume only works from there."""
    folder = os.path.basename(os.path.dirname(path))
    for cwd in entry["cwds"]:
        p = cwd
        while p and p != "/":
            if encode_path(p) == folder:
                return p
            p = os.path.dirname(p)
    return decode_folder(folder)


def work_dir(entry):
    """Where the conversation has mostly been working lately."""
    useful = [c for c in entry["cwd_tail"] if not (c + "/").startswith(JUNK_DIRS)]
    if useful:
        return Counter(useful).most_common(1)[0][0]
    return entry.get("launch")


def transcripts():
    found = []
    try:
        projects = os.listdir(PROJECTS_DIR)
    except OSError:
        return found
    for proj in projects:
        pdir = os.path.join(PROJECTS_DIR, proj)
        try:
            names = os.listdir(pdir)
        except OSError:
            continue
        for name in names:
            if name.endswith(".jsonl") and UUID_RE.match(name[:-6]):
                found.append(os.path.join(pdir, name))
    return found


def refresh_index():
    changed = False
    paths = transcripts()
    for path in paths:
        try:
            st = os.stat(path)
        except OSError:
            continue
        with lock:
            entry = index.get(path)
        if entry and entry.get("v") == INDEX_VERSION and entry.get("size") == st.st_size \
                and entry.get("mtime") == st.st_mtime:
            continue
        try:
            fresh = scan_transcript(path, dict(entry) if entry else None)
        except OSError as e:
            log("scan failed", path, e)
            continue
        with lock:
            index[path] = fresh
        changed = True
    with lock:
        for gone in set(index) - set(paths):
            del index[gone]
            changed = True
        if changed:
            save_json(INDEX_FILE, index)
    return changed


# ---------------------------------------------------------------- live sessions

def read_live():
    """Sessions that have a running `claude` process right now."""
    records = {}
    try:
        names = os.listdir(LIVE_DIR)
    except OSError:
        return {}
    for name in names:
        if not name.endswith(".json"):
            continue
        o = load_json(os.path.join(LIVE_DIR, name), None)
        if not isinstance(o, dict) or not o.get("sessionId"):
            continue
        try:
            pid = int(o.get("pid") or name[:-5])
        except ValueError:
            continue
        records[pid] = o
    if not records:
        return {}
    try:
        ps = subprocess.run(["/bin/ps", "-o", "pid=,tty=,command=", "-p",
                             ",".join(str(p) for p in records)],
                            capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for row in ps.splitlines():
        parts = row.split(None, 2)
        if len(parts) < 3 or "claude" not in parts[2]:
            continue
        pid = int(parts[0])
        o = records[pid]
        sid = o["sessionId"]
        rec = {"pid": pid, "tty": None if parts[1].startswith("?") else parts[1],
               "status": o.get("status") or "idle", "name": o.get("name"),
               "name_source": o.get("nameSource"), "kind": o.get("kind"),
               "updated": o.get("updatedAt") or 0, "since": o.get("statusUpdatedAt") or 0,
               "cwd": o.get("cwd"), "started": o.get("startedAt") or 0}
        if sid not in out or rec["updated"] > out[sid]["updated"]:
            out[sid] = rec
    return out


# ---------------------------------------------------------------- background loop

def poll_loop():
    first = True
    while True:
        try:
            refresh_index()
            now_live = read_live()
            now = time.time()
            with lock:
                live.clear()
                live.update(now_live)
                status["indexing"] = False
                alive = hub.setdefault("alive", {})
                if first:
                    start_restore(alive, now_live)
                for sid in now_live:
                    alive[sid] = now
                adopt_launch_colours(now_live)
                for sid in [s for s, t in alive.items() if now - t > 86400]:
                    del alive[sid]
                hub["last_poll"] = now
                restore = hub.get("restore")
                if restore:
                    restore["sids"] = [s for s in restore["sids"] if s not in now_live]
                    if not restore["sids"] or now - restore.get("found", now) > 7 * 86400:
                        hub["restore"] = None
                save_hub()
            first = False
            sync_titles()
        except Exception as e:  # keep the hub alive whatever a transcript holds
            log("poll error", repr(e))
        time.sleep(POLL_SECONDS)


def start_restore(alive, now_live):
    """On hub start-up: which conversations were open when it last stopped?

    The hub starts at login, so after a restart these are the conversations
    that were open when the Mac shut down."""
    last_poll = hub.get("last_poll")
    if not last_poll:
        return
    known = {os.path.basename(p)[:-6] for p in index}
    sids = [s for s, t in alive.items()
            if t >= last_poll - 120 and s not in now_live and s in known]
    if not sids:
        return
    sids.sort(key=lambda s: -alive[s])
    hub["restore"] = {"sids": sids, "when": last_poll, "found": time.time()}
    log("restore set:", sids)
    if hub.get("settings", {}).get("open_after_restart", True):
        threading.Timer(6, open_hub_page).start()


def open_hub_page():
    target = ["-a", APP_PATH] if os.path.isdir(APP_PATH) else ["http://127.0.0.1:%d/" % PORT]
    done = subprocess.run(["/usr/bin/open"] + target)
    log("opened the hub page after a restart, exit code", done.returncode)


# ---------------------------------------------------------------- views

def start_menu_bar_app():
    """At login, start the app quietly so its menu bar icon is there."""
    if not hub.get("settings", {}).get("menu_bar", True) or not os.path.isdir(APP_PATH):
        return
    binary = os.path.join(APP_PATH, "Contents/MacOS/ClaudeHub")
    if subprocess.run(["/usr/bin/pgrep", "-f", binary], capture_output=True).returncode != 0:
        subprocess.run(["/usr/bin/open", "-g", "-a", APP_PATH, "--args", "--background"])
        log("started the menu bar app")


def title_of(sid, e, lv=None):
    if sid in archived and not hub.get("names", {}).get(sid):
        return archived[sid]["title"]
    live_name = lv["name"] if lv and lv.get("name_source") == "user" else None
    title = (hub.get("names", {}).get(sid) or e["custom_title"] or live_name or e["ai_title"]
             or (lv or {}).get("name") or e["first_prompt"] or "Untitled conversation")
    return " ".join(title.split())[:140]


def row(sid, e, lv=None, **extra):
    out = {
        "id": sid,
        "title": title_of(sid, e, lv),
        "renamed": sid in hub.get("names", {}),
        "launch": e["launch"],
        "folder": work_dir(e),
        "prompts": e["prompts"],
        "size": e.get("disk") or e.get("size", 0),
        "parts": e.get("parts") or [],
        "first_ts": e["first_ts"],
        "last_ts": e["last_ts"],
        "recent": e["recent"],
        "last_reply": e["last_reply"],
        "live": {"status": lv["status"], "tty": lv["tty"], "since": lv["since"]} if lv else None,
        "color": colour_of(sid),
        "context": context_of(e),
        "pinned": sid in hub.get("pinned", []),
        "hidden": sid in hub.get("hidden", []),
        "archived": None,
        "job": jobs.get(sid),
    }
    out.update(extra)
    return out


def start_folders():
    """Folders worth offering for a new conversation, most used first."""
    started = Counter()
    worked = {}
    for e in list(index.values()) + [m["entry"] for m in archived.values()]:
        if not e["prompts"]:
            continue
        if e.get("launch"):
            started[e["launch"]] += 1
        w = work_dir(e)
        if w:
            worked[w] = max(worked.get(w, ""), e.get("last_ts") or "")
    out = [{"path": p, "count": n, "start": True} for p, n in started.most_common()]
    rest = sorted(((ts, p) for p, ts in worked.items() if p not in started), reverse=True)
    return out + [{"path": p, "count": 0, "start": False} for _, p in rest[:8]]


def session_list():
    with lock:
        out = []
        for path, e in index.items():
            sid = os.path.basename(path)[:-6]
            lv = live.get(sid)
            if e["prompts"] == 0 and not lv:
                continue
            out.append(row(sid, e, lv))
        known = {os.path.basename(path)[:-6] for path in index}
        for sid, lv in live.items():
            # Just started: open in a terminal, nothing said yet, so no transcript on disk.
            if sid not in known and sid not in archived:
                e = new_entry()
                e["launch"] = lv.get("cwd")
                e["first_prompt"] = "New conversation"
                e["last_ts"] = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime((lv.get("started") or 0) / 1000))
                out.append(row(sid, e, lv))
        for sid, meta in archived.items():
            out.append(row(sid, meta["entry"], None, size=meta["archive_size"], parts=[],
                           archived={"full_size": meta["disk"], "at": meta["archived_at"]}))
        out.sort(key=lambda s: s["last_ts"] or "", reverse=True)
        restore = hub.get("restore")
        settings = hub.get("settings", {})
        return {
            "sessions": out,
            "restore": restore if restore and restore.get("sids") else None,
            "indexing": status["indexing"],
            "settings": {"open_after_restart": settings.get("open_after_restart", True),
                         "menu_bar": settings.get("menu_bar", True),
                         "remote_control": settings.get("remote_control", False)},
            "folders": start_folders(),
            "home": HOME,
            "colors": [[name, dot] for name, dot in COLOURS.items()],
            "page": int(os.path.getmtime(os.path.join(BASE, "index.html"))),  # the page reloads when this changes
            "look": dict(look_now(), sizes=TEXT_SIZES, bolds=[[n, c] for n, c in BOLD_COLOURS.items()]),
        }


def find_path(sid):
    with lock:
        for path in index:
            if os.path.basename(path)[:-6] == sid:
                return path
    return None


def find_entry(sid):
    with lock:
        return index.get(find_path(sid))


# ---------------------------------------------------------------- actions

def shell_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


def claude_binary():
    path = os.pathsep.join([os.path.join(HOME, ".local/bin"), "/opt/homebrew/bin",
                            "/usr/local/bin", os.environ.get("PATH", "")])
    return shutil.which("claude", path=path) or os.path.join(HOME, ".local/bin/claude")


def colour_of(sid):
    """A conversation's window colour: the one picked in the hub, else the one it last opened with."""
    return hub.get("colors", {}).get(sid) or hub.get("tints", {}).get(sid)


def pick_colour(seed, sid=None):
    """The colour for a window about to open: the user's pick; else the one it had last time, if no
    other open conversation is using it; else the first free one (the seed keeps the choice steady)."""
    with lock:
        chosen = hub.get("colors", {}).get(sid) if sid else None
        if chosen in COLOURS:
            return chosen
        now = time.time()
        in_use = {colour_of(s) for s in live if s != sid}
        in_use |= {l["colour"] for l in launches.values() if now - l["time"] < 120}
        last = hub.get("tints", {}).get(sid) if sid else None
        if last in COLOURS and last not in in_use:
            return last
        start = sum(ord(c) * (i + 1) for i, c in enumerate(seed)) % len(AUTO_COLOURS)
        ring = AUTO_COLOURS[start:] + AUTO_COLOURS[:start]
        return next((c for c in ring if c not in in_use), ring[0])


def adopt_launch_colours(now_live):
    """Match windows the hub just opened to their conversations (by terminal), so a brand-new
    conversation's colour is remembered under its id. Call with the lock held."""
    now = time.time()
    for name in [n for n, l in launches.items() if now - l["time"] > 600]:
        del launches[name]
    tints = hub.setdefault("tints", {})
    for sid, lv in now_live.items():
        if sid in tints or not lv.get("tty"):
            continue
        for name, l in list(launches.items()):
            try:
                with open(os.path.join(LAUNCH_DIR, name + ".tty")) as fh:
                    tty = fh.read().strip()
            except OSError:
                continue
            if tty == "/dev/" + lv["tty"]:
                tints[sid] = l["colour"]
                del launches[name]
                break


def look_now():
    look = hub.get("look") or {}
    return {"size": look.get("size", 15), "bold": look.get("bold", "gold")}


def set_look(size=None, bold=None):
    """Change the text size or bold colour of the Claude Dark look, in open windows and new ones."""
    lines, tab_lines = [], []
    if size is not None:
        if size not in TEXT_SIZES:
            return {"ok": False, "error": "Unknown text size."}
        lines.append('set font size of settings set "%s" to %d' % (LOOK_PROFILE, size))
        tab_lines.append("set font size of t to %d" % size)
    if bold is not None:
        if bold not in BOLD_COLOURS:
            return {"ok": False, "error": "Unknown colour."}
        h = BOLD_COLOURS[bold].lstrip("#")
        # Terminal reads these numbers with gamma 1.8, so adjust to land on the colour meant.
        rgb = ", ".join(str(round(65535 * (int(h[i:i + 2], 16) / 255) ** (2.2 / 1.8))) for i in (0, 2, 4))
        lines.append('set bold text color of settings set "%s" to {%s}' % (LOOK_PROFILE, rgb))
        tab_lines.append("set bold text color of t to {%s}" % rgb)
    if not lines:
        return {"ok": False, "error": "Nothing to change."}
    script = """tell application "Terminal"
  if not (exists settings set "%s") then return "missing"
  %s
  repeat with w in windows
    try
      repeat with t in tabs of w
        if name of current settings of t is "%s" then
          %s
        end if
      end repeat
    end try
  end repeat
  return "ok"
end tell""" % (LOOK_PROFILE, "\n  ".join(lines), LOOK_PROFILE, "\n          ".join(tab_lines))
    try:
        done = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "macOS is asking whether Claude Hub may control Terminal. "
                                      "Allow it, then try again."}
    if "missing" in done.stdout:
        return {"ok": False, "error": "Terminal has no \u201c%s\u201d look to change." % LOOK_PROFILE}
    if done.returncode != 0 or "ok" not in done.stdout:
        return {"ok": False, "error": done.stderr.strip()[:200] or "Terminal did not answer."}
    with lock:
        look = look_now()
        if size is not None:
            look["size"] = size
        if bold is not None:
            look["bold"] = bold
        hub["look"] = look
        save_hub()
    return {"ok": True}


def set_colour(sid, colour):
    """Pick a conversation's window colour in the hub; an open window changes straight away."""
    if not UUID_RE.match(sid or ""):
        return {"ok": False, "error": "Unknown conversation."}
    if colour not in COLOURS:
        return {"ok": False, "error": "Unknown colour."}
    with lock:
        if sid not in live and sid not in archived and not find_entry(sid):
            return {"ok": False, "error": "That conversation is no longer on disk."}
        hub.setdefault("colors", {})[sid] = colour
        hub.setdefault("tints", {})[sid] = colour
        save_hub()
        lv = live.get(sid)
    if not lv or not lv.get("tty"):
        return {"ok": True, "applied": False}
    try:
        done = subprocess.run([TINT_TOOL, "--tty", "/dev/" + lv["tty"], colour],
                              capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Saved, but macOS is asking whether Claude Hub may control "
                                      "Terminal. Allow it, then pick the colour again."}
    except OSError:
        return {"ok": False, "error": "Saved, but the window colour tool is missing (%s)." % TINT_TOOL}
    if done.returncode != 0:
        return {"ok": False, "error": "Saved for next time, but the open window could not be changed."}
    return {"ok": True, "applied": True}


def window_title(sid, lv=None):
    """What the title bar of a conversation's window should say."""
    e = find_entry(sid)
    named = hub.get("names", {}).get(sid) or (lv and lv.get("name_source") == "user")
    if e is None and sid not in archived and not named:
        # Nothing said yet: say where it is rather than show Claude's placeholder name.
        cwd = (lv or {}).get("cwd") or ""
        name = "New conversation \u2014 " + ("Home" if cwd == HOME else os.path.basename(cwd) or "Claude")
    else:
        name = title_of(sid, e or dict(new_entry(), first_prompt="New conversation"), lv)
    name = CONTROL_RE.sub(" ", name)[:90]
    status_now = (lv or {}).get("status")
    if status_now == "busy":
        return "\u25d0 " + name
    if status_now == "blocked":
        return "\u25cf " + name + " \u2014 needs you"
    return name


def owns_title(pid):
    """Was this claude started with its own window title turned off (that is, by the hub)?"""
    try:
        env = subprocess.run(["/bin/ps", "eww", "-o", "command=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return TITLE_OFF in env


TITLE_SCRIPT = '''on run argv
  tell application "Terminal"
    repeat with w in windows
      try
        repeat with t in tabs of w
          set n to 1
          repeat while n < (count of argv)
            if tty of t is (item n of argv) then set custom title of t to (item (n + 1) of argv)
            set n to n + 2
          end repeat
        end repeat
      end try
    end repeat
  end tell
end run'''


def sync_titles():
    """Keep the title bar of hub-opened windows in step with the hub: the conversation's name,
    with a mark in front while Claude is working or waiting for you."""
    with title_lock:
        with lock:
            current = dict(live)
        pids = {lv["pid"] for lv in current.values()}
        for pid in [p for p in title_state if p not in pids]:
            del title_state[pid]
        wanted = []
        for sid, lv in current.items():
            if not lv.get("tty"):
                continue
            st = title_state.get(lv["pid"])
            if st is None:
                st = title_state[lv["pid"]] = {"owned": owns_title(lv["pid"]), "title": None}
            if not st["owned"]:
                continue
            with lock:
                title = window_title(sid, lv)
            if title != st["title"]:
                wanted.append((st, "/dev/" + lv["tty"], title))
        if not wanted:
            return
        args = [x for _, tty, title in wanted for x in (tty, title)]
        try:
            done = subprocess.run(["/usr/bin/osascript", "-e", TITLE_SCRIPT] + args,
                                  capture_output=True, text=True, timeout=15)
        except (OSError, subprocess.SubprocessError) as e:
            log("title error", repr(e))
            return
        if done.returncode != 0:
            log("title error", done.stderr.strip()[:200])
            return
        for st, _, title in wanted:
            st["title"] = title


def title_owner(sid):
    """For a reply to the page: None = not open, True = the hub sets its window title, False = an
    open window that still shows Claude's own title (opened before this feature, or by hand)."""
    with lock:
        lv = live.get(sid)
    if not lv or not lv.get("tty"):
        return None
    with title_lock:
        st = title_state.get(lv["pid"])
    return bool(st and st["owned"])


# The leading space matters: a question asked while the shell starts (such as zsh's "insecure
# directories" one) reads one key, and would otherwise eat the first letter of the command.
ITERM_OPEN_SCRIPT = '''on run argv
  tell application id "com.googlecode.iterm2"
    activate
    set w to (create window with default profile)
    tell current session of w to write text " exec " & quoted form of (item 1 of argv)
  end tell
end run'''


def iterm_installed():
    return any(os.path.isdir(os.path.join(d, "iTerm.app"))
               for d in ("/Applications", os.path.join(HOME, "Applications")))


def open_in_iterm(script):
    """Run a launch script in a new iTerm window. Returns an error to show, or None."""
    try:
        done = subprocess.run(["/usr/bin/osascript", "-e", ITERM_OPEN_SCRIPT, script],
                              capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return "macOS may be asking whether Claude Hub may control iTerm. Allow it, then try again."
    if done.returncode == 0:
        return None
    if "-1743" in done.stderr or "Not authorized" in done.stderr:
        return ("macOS blocked this. Allow iTerm under System Settings > Privacy & Security > "
                "Automation, then try again.")
    return "Could not open iTerm: " + done.stderr.strip()


def run_in_terminal(name, cwd, claude_args, colour, title):
    """Open a window in `cwd` running claude with the given arguments: in iTerm when it is
    installed, otherwise in Apple's Terminal."""
    iterm = iterm_installed()
    if iterm:
        # Colour the tab, not the background, so it is readable with any iTerm theme. Claude Code
        # keeps its own window title, because the hub can only update titles in Apple's Terminal.
        h = COLOURS[colour].lstrip("#")
        look = "" if colour == "gray" else "printf '%s'\n" % "".join(
            "\\033]6;1;bg;%s;brightness;%d\\007" % (part, int(h[i:i + 2], 16))
            for part, i in (("red", 0), ("green", 2), ("blue", 4)))
        title_env = ""
    else:
        look = ("# Use the Claude Dark look whatever Terminal's default is, then give this window its own\n"
                "# background tint so open conversations are easy to tell apart.\n"
                "TINT=%s\n"
                "if [ -x \"$TINT\" ] && \"$TINT\" restyle >/dev/null 2>&1; then\n"
                "  \"$TINT\" %s >/dev/null 2>&1\n"
                "fi\n" % (shell_quote(TINT_TOOL), colour))
        title_env = TITLE_OFF + " "
    os.makedirs(LAUNCH_DIR, exist_ok=True)
    script = os.path.join(LAUNCH_DIR, name + ".command")
    with open(script, "w") as fh:
        fh.write(
            "#!/bin/zsh\n"
            "# Written by Claude Hub. Opens one Claude Code conversation.\n"
            "clear\n"
            "if ! cd -- %(cwd)s 2>/dev/null; then\n"
            "  echo 'Claude Hub: this folder is gone:'\n"
            "  echo '  '%(cwd)s\n"
            "  echo 'Claude Code can only resume a conversation from the folder it was started in.'\n"
            "  exec \"${SHELL:-/bin/zsh}\" -il\n"
            "fi\n"
            "%(look)s"
            "tty > %(ttyfile)s 2>/dev/null  # lets the hub match this window to its conversation\n"
            "CLAUDE=$(command -v claude || echo %(bin)s)\n"
            "printf '\\033]0;%%s\\007' %(title)s\n"
            "%(title_env)s\"$CLAUDE\" %(args)s\n"
            "exec \"${SHELL:-/bin/zsh}\" -il\n"
            % {"cwd": shell_quote(cwd), "bin": shell_quote(claude_binary()), "args": claude_args,
               "look": look, "title_env": title_env, "ttyfile": shell_quote(os.path.join(LAUNCH_DIR, name + ".tty")),
               "title": shell_quote(CONTROL_RE.sub(" ", title)[:90])})
    os.chmod(script, 0o755)
    if iterm:
        error = open_in_iterm(script)
        if error:
            return {"ok": False, "error": error}
    else:
        done = subprocess.run(["/usr/bin/open", "-a", TERMINAL_APP, script],
                              capture_output=True, text=True)
        if done.returncode != 0:
            return {"ok": False, "error": "Could not open Terminal: " + done.stderr.strip()}
    with lock:
        launches[name] = {"colour": colour, "time": time.time()}
    return {"ok": True}


def resume(sid, force=False):
    """Open a Terminal window in the right folder with the conversation resumed."""
    if not UUID_RE.match(sid or ""):
        return {"ok": False, "error": "Unknown conversation."}
    if sid in archived:
        if sid in jobs and not jobs[sid].get("error"):
            return {"ok": False, "error": "It is still being unpacked. Try again in a moment."}
        try:
            with work_lock:
                do_restore(sid)
        except HubError as e:
            return {"ok": False, "error": str(e)}
    entry = find_entry(sid)
    if not entry:
        return {"ok": False, "error": "That conversation is no longer on disk."}
    with lock:
        lv = live.get(sid)
    if lv and not force:
        return {"ok": False, "already_open": True,
                "error": "This conversation is already open in a Terminal window."}
    cwd = entry.get("launch")
    if not cwd:
        return {"ok": False, "error": "Could not work out which folder this conversation was started in."}
    # --remote-control goes last: its session name is optional, so nothing may follow it.
    colour = pick_colour(sid, sid)
    remote = " --remote-control" if hub.get("settings", {}).get("remote_control") else ""
    done = run_in_terminal(sid, cwd, "--resume " + sid + remote, colour, window_title(sid))
    if done["ok"]:
        with lock:
            hub.setdefault("tints", {})[sid] = colour
            save_hub()
        log("resumed", sid, "in", cwd, "colour", colour)
    return done


def new_conversation(cwd):
    """Open a Terminal window with a fresh conversation started in `cwd`."""
    cwd = os.path.expanduser((cwd or "").strip())
    if not cwd.startswith("/"):
        return {"ok": False, "error": "Pick a folder to start in."}
    cwd = os.path.normpath(cwd)
    try:
        if not os.path.isdir(cwd) and os.path.lexists(cwd):
            return {"ok": False, "error": "That is a file, not a folder."}
        os.stat(cwd)
    except FileNotFoundError:
        return {"ok": False, "error": "That folder does not exist."}
    except OSError:
        pass  # macOS privacy rules can hide a folder from the hub; Terminal can still open it
    try:
        for old in os.listdir(LAUNCH_DIR):
            full = os.path.join(LAUNCH_DIR, old)
            if old.startswith("new-") and time.time() - os.path.getmtime(full) > 86400:
                os.remove(full)
    except OSError:
        pass
    name = "new-%d" % int(time.time() * 1000)
    done = run_in_terminal(name, cwd, "", pick_colour(name), "New conversation")
    if done["ok"]:
        log("new conversation in", cwd)
    return done


def front_tty():
    """The terminal device of Terminal's front window, to tell what is being watched."""
    script = ('tell application "Terminal" to if (count of windows) > 0 then '
              'return tty of selected tab of front window')
    try:
        done = subprocess.run(["/usr/bin/osascript", "-e", script],
                              capture_output=True, text=True, timeout=5)
    except subprocess.TimeoutExpired:
        return {"tty": None}
    return {"tty": done.stdout.strip().replace("/dev/", "") or None}


# ---------------------------------------------------------------- compressing

def archive_paths(sid):
    return os.path.join(ARCHIVE_DIR, sid + ".tar.xz"), os.path.join(ARCHIVE_DIR, sid + ".json")


def load_archived():
    try:
        names = os.listdir(ARCHIVE_DIR)
    except OSError:
        return
    for name in names:
        sid = name[:-5]
        if name.endswith(".json") and UUID_RE.match(sid) and os.path.isfile(archive_paths(sid)[0]):
            meta = load_json(os.path.join(ARCHIVE_DIR, name), None)
            if isinstance(meta, dict) and "entry" in meta:
                archived[sid] = meta


def conversation_files(path):
    """Every file of a conversation, relative to ~/.claude, in a fixed order."""
    rels = []
    for root in [path] + side_paths(path):
        if os.path.islink(root) or os.path.isfile(root):
            rels.append(os.path.relpath(root, CLAUDE_DIR))
        elif os.path.isdir(root):
            for folder, dirs, files in os.walk(root):
                dirs.sort()
                for name in sorted(files):
                    rels.append(os.path.relpath(os.path.join(folder, name), CLAUDE_DIR))
    return rels


def digest_files(rels):
    h, total = hashlib.sha256(), 0
    for rel in rels:
        full = os.path.join(CLAUDE_DIR, rel)
        if os.path.islink(full) or not os.path.isfile(full):
            continue
        with open(full, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                h.update(block)
                total += len(block)
    return h.hexdigest(), total


def digest_archive(archive):
    proc = subprocess.Popen([TAR, "-xOf", archive], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    h, total = hashlib.sha256(), 0
    for block in iter(lambda: proc.stdout.read(1 << 20), b""):
        h.update(block)
        total += len(block)
    if proc.wait() != 0:
        return None, 0
    return h.hexdigest(), total


def do_archive(sid):
    """Pack a conversation into one compressed file, check the copy byte for byte,
    and only then remove the originals."""
    path = find_path(sid)
    with lock:
        entry = dict(index.get(path) or {})
    if not entry:
        raise HubError("That conversation is no longer on disk.")
    title = title_of(sid, entry)
    if sid in read_live():
        raise HubError("It is open in Terminal. Close it there first.")
    before = os.stat(path)
    rels = conversation_files(path)
    roots = [os.path.relpath(r, CLAUDE_DIR) for r in [path] + side_paths(path) if os.path.lexists(r)]
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    final, meta_file = archive_paths(sid)
    partial, listing = final + ".partial", final + ".list"

    def tidy():
        for leftover in (partial, listing):
            try:
                os.remove(leftover)
            except OSError:
                pass

    try:
        with open(listing, "wb") as fh:
            fh.write(b"".join(os.fsencode(rel) + b"\0" for rel in rels))
        packed = subprocess.run(
            [TAR, "-cJf", partial, "--options", "xz:compression-level=3,xz:threads=0",
             "-C", CLAUDE_DIR, "-n", "--null", "-T", listing], capture_output=True, text=True)
        if packed.returncode != 0:
            raise HubError("Could not compress it: " + packed.stderr.strip()[-200:])
        want = digest_files(rels)
        got = digest_archive(partial)
        after = os.stat(path)
        if want != got or not want[1]:
            raise HubError("The compressed copy did not match the original, so nothing was removed.")
        if (after.st_size, after.st_mtime) != (before.st_size, before.st_mtime) or sid in read_live():
            raise HubError("The conversation changed while it was being compressed, so nothing was removed.")
        meta = {"id": sid, "title": title, "archived_at": time.time(), "disk": want[1],
                "archive_size": os.path.getsize(partial), "sha256": want[0],
                "transcript": os.path.relpath(path, CLAUDE_DIR), "roots": roots, "entry": entry}
        save_json(meta_file, meta)
        os.replace(partial, final)
    except OSError as e:
        tidy()
        raise HubError("Could not compress it: %s" % e)
    except HubError:
        tidy()
        raise
    tidy()
    for rel in roots:
        full = os.path.join(CLAUDE_DIR, rel)
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full, ignore_errors=True)
        elif os.path.lexists(full):
            os.remove(full)
    with lock:
        index.pop(path, None)
        archived[sid] = meta
        save_json(INDEX_FILE, index)
    log("compressed", sid, title, "%d -> %d bytes" % (meta["disk"], meta["archive_size"]))


def do_restore(sid):
    """Unpack a compressed conversation back to where Claude Code expects it."""
    meta = archived.get(sid)
    if not meta:
        raise HubError("That conversation is not compressed.")
    archive, meta_file = archive_paths(sid)
    for rel in meta["roots"]:
        if os.path.lexists(os.path.join(CLAUDE_DIR, rel)):
            raise HubError("Could not unpack it: %s is already there." % rel)
    staging = os.path.join(CLAUDE_DIR, ".hub-unpack-" + sid)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        os.mkdir(staging)
        done = subprocess.run([TAR, "-xf", archive, "-C", staging], capture_output=True, text=True)
        if done.returncode != 0:
            raise HubError("Could not unpack it: " + done.stderr.strip()[-200:])
        if not os.path.isfile(os.path.join(staging, meta["transcript"])):
            raise HubError("Could not unpack it: the transcript is missing from the compressed file.")
        for rel in meta["roots"]:
            src, dst = os.path.join(staging, rel), os.path.join(CLAUDE_DIR, rel)
            if os.path.lexists(src):
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                os.rename(src, dst)
    except OSError as e:
        raise HubError("Could not unpack it: %s" % e)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    os.remove(archive)
    os.remove(meta_file)
    with lock:
        archived.pop(sid, None)
    refresh_index()
    log("unpacked", sid, meta["title"])


def enqueue(kind, sid):
    if not UUID_RE.match(sid or ""):
        return {"ok": False, "error": "Unknown conversation."}
    with lock:
        if sid in jobs and not jobs[sid].get("error"):
            return {"ok": True}
        if kind == "archive" and (sid in archived or not find_path(sid)):
            return {"ok": False, "error": "That conversation cannot be compressed."}
        if kind == "archive" and sid in live:
            return {"ok": False, "error": "\u201c%s\u201d is open in Terminal. Close it there first."
                                          % title_of(sid, find_entry(sid))}
        if kind == "restore" and sid not in archived:
            return {"ok": False, "error": "That conversation is not compressed."}
        jobs[sid] = {"kind": kind}
    job_queue.put((kind, sid))
    return {"ok": True}


def job_worker():
    while True:
        kind, sid = job_queue.get()
        try:
            with work_lock:
                (do_archive if kind == "archive" else do_restore)(sid)
            with lock:
                jobs.pop(sid, None)
        except HubError as e:
            jobs[sid] = {"kind": kind, "error": str(e)}
        except Exception as e:
            log("job failed", kind, sid, repr(e))
            jobs[sid] = {"kind": kind, "error": "Something went wrong: %r" % e}


# AppleScript that brings the window holding one terminal device to the front, per terminal app.
FOCUS_SCRIPTS = {
    "Terminal": '''
if application id "com.apple.Terminal" is not running then return "missing"
tell application id "com.apple.Terminal"
  repeat with w in windows
    try
      repeat with t in tabs of w
        if tty of t is "%s" then
          set selected tab of w to t
          set index of w to 1
          activate
          return "found"
        end if
      end repeat
    end try
  end repeat
end tell
return "missing"''',
    "iTerm": '''
if application id "com.googlecode.iterm2" is not running then return "missing"
tell application id "com.googlecode.iterm2"
  repeat with w in windows
    repeat with t in tabs of w
      repeat with s in sessions of t
        if tty of s is "%s" then
          if miniaturized of w then set miniaturized of w to false
          select w
          select t
          select s
          activate
          return "found"
        end if
      end repeat
    end repeat
  end repeat
end tell
return "missing"''',
}


def app_running(name):
    return subprocess.run(["/usr/bin/pgrep", "-f", "/%s.app/Contents/MacOS/" % name],
                          capture_output=True).returncode == 0


def focus(sid):
    """Bring the Terminal or iTerm window of an open conversation to the front."""
    with lock:
        lv = live.get(sid)
    if not lv or not lv.get("tty"):
        return {"ok": False, "error": "That conversation is not open in a Terminal or iTerm window."}
    tty = "/dev/" + lv["tty"]
    problem = None
    for app, script in FOCUS_SCRIPTS.items():
        if not app_running(app):
            continue
        try:
            done = subprocess.run(["/usr/bin/osascript", "-e", script % tty],
                                  capture_output=True, text=True, timeout=20)
        except subprocess.TimeoutExpired:
            problem = problem or ("macOS is asking whether Claude Hub may control %s. "
                                  "Allow it, then try again." % app)
            continue
        if done.returncode == 0 and "found" in done.stdout:
            return {"ok": True}
        if "-1743" in done.stderr or "Not authorized" in done.stderr:
            problem = problem or ("macOS blocked this. Allow %s under System Settings > "
                                  "Privacy & Security > Automation, then try again." % app)
        elif done.returncode != 0:
            problem = problem or done.stderr.strip() or "%s did not answer." % app
    return {"ok": False, "error": problem or "It is running, but not in a Terminal or iTerm window I can find."}


def trash(sid):
    """Move a conversation and its files to the Trash, where it can be recovered."""
    if not UUID_RE.match(sid or ""):
        return {"ok": False, "error": "Unknown conversation."}
    with lock:
        path = find_path(sid)
        entry = index.get(path)
        if sid in jobs and not jobs[sid].get("error"):
            return {"ok": False, "error": "It is being compressed or unpacked right now."}
        if not entry and sid not in archived:
            return {"ok": False, "error": "That conversation is no longer on disk."}
        title = title_of(sid, entry or archived[sid]["entry"])
        if sid in read_live():
            return {"ok": False, "error": "\u201c%s\u201d is open in Terminal. Close it there first." % title}
        safe = re.sub(r"[^A-Za-z0-9 _.,()'-]", " ", title)
        safe = " ".join(safe.split())[:60].strip(" .") or "untitled"
        dest = os.path.join(TRASH_DIR, "Claude conversation - %s - %s" % (safe, sid[:8]))
        if os.path.exists(dest):
            dest += time.strftime(" %Y-%m-%d %H%M%S")
        if sid in archived:
            moves = [(f, os.path.basename(f)) for f in archive_paths(sid)]
        else:
            moves = [(path, os.path.basename(path))]
        for side in ([] if sid in archived else side_paths(path)):
            if os.path.exists(side):
                label = os.path.basename(os.path.dirname(side))
                label = "project-files" if side == path[:-6] else label
                moves.append((side, label))
        try:
            os.mkdir(dest)
            for src, name in moves:
                shutil.move(src, os.path.join(dest, name))
            with open(os.path.join(dest, "HOW TO PUT THIS BACK.txt"), "w") as fh:
                fh.write("Claude Hub moved this conversation to the Trash on %s.\n\n"
                         "Title: %s\nSession: %s\n\nTo bring it back, move each item to where it was:\n\n"
                         % (time.strftime("%Y-%m-%d %H:%M"), title, sid))
                for src, name in moves:
                    fh.write("  %s\n    -> %s\n" % (name, src))
        except OSError as e:
            log("trash failed", sid, repr(e))
            return {"ok": False, "error": "Could not move it to the Trash: %s" % e}
        index.pop(path, None)
        archived.pop(sid, None)
        jobs.pop(sid, None)
        save_json(INDEX_FILE, index)
        for key in ("pinned", "hidden"):
            hub[key] = [s for s in hub.get(key, []) if s != sid]
        hub.get("names", {}).pop(sid, None)
        hub.get("alive", {}).pop(sid, None)
        if hub.get("restore"):
            hub["restore"]["sids"] = [s for s in hub["restore"]["sids"] if s != sid]
        save_hub()
    for leftover in (os.path.join(LAUNCH_DIR, sid + ".command"), os.path.join(TEXT_DIR, sid + ".jsonl")):
        try:
            os.remove(leftover)
        except OSError:
            pass
    with text_lock:
        text_cache.pop(sid, None)
    log("moved to Trash:", sid, title)
    return {"ok": True, "title": title}


def copy_text(text):
    done = subprocess.run(["/usr/bin/pbcopy"], input=str(text or "")[:4000].encode())
    return {"ok": done.returncode == 0}


def set_flag(key, sid, on):
    if not UUID_RE.match(sid or ""):
        return {"ok": False, "error": "Unknown conversation."}
    with lock:
        items = [s for s in hub.get(key, []) if s != sid]
        if on:
            items.append(sid)
        hub[key] = items
        save_hub()
    return {"ok": True}


def rename(sid, name):
    if not UUID_RE.match(sid or ""):
        return {"ok": False, "error": "Unknown conversation."}
    with lock:
        names = hub.setdefault("names", {})
        name = " ".join((name or "").split())[:140]
        if name:
            names[sid] = name
        else:
            names.pop(sid, None)
        save_hub()
    sync_titles()   # an open window's title bar follows straight away
    return {"ok": True, "window": title_owner(sid)}


# ---------------------------------------------------------------- web server

class Handler(BaseHTTPRequestHandler):
    server_version = "ClaudeHub"

    def log_message(self, *a):
        pass

    def local_only(self):
        host = (self.headers.get("Host") or "").lower()
        return host in ("127.0.0.1:%d" % PORT, "localhost:%d" % PORT)

    def send(self, code, body, ctype="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.local_only():
            return self.send(403, {"error": "local only"})
        url = urlsplit(self.path)
        path = url.path
        if path == "/api/search":
            return self.send(200, search((parse_qs(url.query).get("q") or [""])[0]))
        if path == "/":
            with open(os.path.join(BASE, "index.html"), "rb") as fh:
                return self.send(200, fh.read(), "text/html; charset=utf-8")
        if path == "/api/state":
            return self.send(200, session_list())
        if path == "/api/front":
            return self.send(200, front_tty())
        self.send(404, {"error": "not found"})

    def do_POST(self):
        # The custom header and Host check keep other web pages from driving the hub.
        origin = self.headers.get("Origin")
        if not self.local_only() or self.headers.get("X-Claude-Hub") != "1" or (
                origin and origin not in ("http://127.0.0.1:%d" % PORT, "http://localhost:%d" % PORT)):
            return self.send(403, {"error": "local only"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self.send(400, {"error": "bad request"})
        path = self.path
        sid = body.get("id")
        if path == "/api/resume":
            return self.send(200, resume(sid, bool(body.get("force"))))
        if path == "/api/resume-many":
            results = []
            for one in body.get("ids", [])[:20]:
                results.append(resume(one))
                time.sleep(0.5)
            opened = sum(1 for r in results if r.get("ok"))
            return self.send(200, {"ok": opened > 0 or not results, "opened": opened,
                                   "error": next((r["error"] for r in results if not r.get("ok")), None)})
        if path == "/api/new":
            return self.send(200, new_conversation(body.get("cwd")))
        if path in ("/api/archive", "/api/unarchive"):
            kind = "archive" if path == "/api/archive" else "restore"
            results = [enqueue(kind, one) for one in (body.get("ids") or [])[:200]]
            return self.send(200, {"ok": all(r.get("ok") for r in results), "queued": sum(1 for r in results if r.get("ok")),
                                   "error": next((r["error"] for r in results if not r.get("ok")), None)})
        if path == "/api/job-ack":
            with lock:
                if jobs.get(sid, {}).get("error"):
                    jobs.pop(sid, None)
            return self.send(200, {"ok": True})
        if path == "/api/focus":
            return self.send(200, focus(sid))
        if path in ("/api/pin", "/api/hide"):
            key = "pinned" if path == "/api/pin" else "hidden"
            ids = body.get("ids") or [sid]
            results = [set_flag(key, one, bool(body.get("on"))) for one in ids[:200]]
            return self.send(200, {"ok": all(r.get("ok") for r in results)})
        if path == "/api/delete":
            results = [trash(one) for one in (body.get("ids") or [])[:200]]
            done = sum(1 for r in results if r.get("ok"))
            return self.send(200, {"ok": done == len(results), "deleted": done,
                                   "error": next((r["error"] for r in results if not r.get("ok")), None)})
        if path == "/api/copy":
            return self.send(200, copy_text(body.get("text")))
        if path == "/api/look":
            size = body.get("size")
            return self.send(200, set_look(size if isinstance(size, int) else None, body.get("bold")))
        if path == "/api/color":
            return self.send(200, set_colour(sid, body.get("color")))
        if path == "/api/rename":
            return self.send(200, rename(sid, body.get("name")))
        if path == "/api/restore/dismiss":
            with lock:
                hub["restore"] = None
                save_hub()
            return self.send(200, {"ok": True})
        if path == "/api/settings":
            with lock:
                for key in ("open_after_restart", "menu_bar", "remote_control"):
                    if key in body:
                        hub.setdefault("settings", {})[key] = bool(body[key])
                save_hub()
            return self.send(200, {"ok": True})
        self.send(404, {"error": "not found"})


def main():
    os.makedirs(LAUNCH_DIR, exist_ok=True)
    cached = load_json(INDEX_FILE, {})
    index.update({p: e for p, e in cached.items()
                  if isinstance(e, dict) and e.get("v") == INDEX_VERSION})
    hub.update(load_json(HUB_FILE, {}))
    load_archived()
    known = {os.path.basename(p)[:-6] for p in transcripts()} | set(archived)
    try:
        for name in os.listdir(TEXT_DIR):
            if name[:-6] not in known:
                os.remove(os.path.join(TEXT_DIR, name))
    except OSError:
        pass
    threading.Thread(target=job_worker, daemon=True).start()
    threading.Timer(3, start_menu_bar_app).start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=poll_loop, daemon=True).start()
    log("Claude Hub on http://127.0.0.1:%d" % PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
