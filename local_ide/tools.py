"""Workspace-scoped filesystem, search, diff, and shell tools for Local Antigravity IDE."""

import base64
import datetime as _dt
import difflib
import html as _html
import json
import os
import re
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".next", "dist", "build", "scratch"}


def safe_path(project_root: str, rel_or_abs: str) -> str:
    """Resolve a path strictly inside project_root to prevent out-of-workspace writes."""
    root = os.path.abspath(project_root)
    raw = (rel_or_abs or ".").strip()
    cand = os.path.abspath(raw if os.path.isabs(raw) else os.path.join(root, raw))
    if os.path.commonpath([root, cand]) != root:
        raise ValueError(f"Path '{cand}' escapes project root '{root}'.")
    return cand


def list_tree(project_root: str, max_depth: int = 4, max_entries: int = 400) -> list[dict[str, Any]]:
    """Build a nested or flat sorted file tree for the explorer sidebar."""
    root = os.path.abspath(project_root)
    items: list[dict[str, Any]] = []

    def walk(dir_path: str, depth: int) -> None:
        if depth > max_depth or len(items) >= max_entries:
            return
        try:
            entries = sorted(
                os.scandir(dir_path),
                key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()),
            )
        except OSError:
            return
        for entry in entries:
            if len(items) >= max_entries:
                return
            if entry.is_dir(follow_symlinks=False):
                if entry.name in SKIP_DIRS:
                    continue
                rel = os.path.relpath(entry.path, root).replace("\\", "/")
                items.append({"name": entry.name, "path": rel, "type": "dir", "depth": depth})
                walk(entry.path, depth + 1)
            else:
                rel = os.path.relpath(entry.path, root).replace("\\", "/")
                items.append({"name": entry.name, "path": rel, "type": "file", "depth": depth})

    walk(root, 0)
    return items


def tool_list_files(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """List files inside a workspace folder."""
    target = safe_path(project_root, args.get("path") or ".")
    depth = max(1, min(6, int(args.get("depth", 3))))
    entries = list_tree(target, max_depth=depth, max_entries=200)
    lines = [f"{'  ' * e['depth']}{e['name']}{'/' if e['type'] == 'dir' else ''}" for e in entries]
    return {"output": "\n".join(lines) or "(empty directory)"}


def tool_read_file(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Read a range of lines from a workspace file."""
    path = safe_path(project_root, args.get("path", ""))
    if not os.path.isfile(path):
        raise FileNotFoundError(f"File not found: {path}")
    start = max(1, int(args.get("start_line", 1)))
    end = max(start, int(args.get("end_line", start + 249)))
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        all_lines = f.readlines()
    sliced = all_lines[start - 1 : end]
    numbered = "".join(f"{i}: {line}" for i, line in enumerate(sliced, start=start))
    rel = os.path.relpath(path, project_root).replace("\\", "/")
    return {"output": f"File: {rel} (lines {start}-{min(end, len(all_lines))} of {len(all_lines)})\n{numbered}"}


def _make_diff(rel_path: str, before: str, after: str) -> str:
    lines = list(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            n=3,
        )
    )
    return "".join(lines)[:8000]


def tool_write_file(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Create, overwrite, or append to a file in the project workspace."""
    path = safe_path(project_root, args.get("path", ""))
    content = args.get("content", "")
    append = bool(args.get("append", False))
    before = ""
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            before = f.read()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    after = (before + content) if append else content
    with open(path, "w", encoding="utf-8") as f:
        f.write(after)
    rel = os.path.relpath(path, project_root).replace("\\", "/")
    diff = _make_diff(rel, before, after)
    verb = "Appended to" if append else "Wrote"
    return {
        "output": f"{verb} {rel} ({len(after.splitlines())} total lines).",
        "file_changed": rel,
        "before_content": before,
        "diff": diff,
    }


def tool_edit_file(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Replace exact Target text with Replacement inside a workspace file."""
    path = safe_path(project_root, args.get("path", ""))
    target = args.get("target", "")
    replacement = args.get("replacement", "")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"File not found: {path}")
    if not target:
        raise ValueError("`target` cannot be empty.")
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        before = f.read()
    if target not in before:
        raise ValueError("`target` text not found in file; check whitespace/indentation.")
    after = before.replace(target, replacement, 1)
    with open(path, "w", encoding="utf-8") as f:
        f.write(after)
    rel = os.path.relpath(path, project_root).replace("\\", "/")
    diff = _make_diff(rel, before, after)
    return {
        "output": f"Edited {rel} (+{len(replacement.splitlines())}/-{len(target.splitlines())} lines).",
        "file_changed": rel,
        "before_content": before,
        "diff": diff,
    }


def tool_search_code(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Search files in the project workspace for a regex or substring pattern."""
    pattern = (args.get("pattern") or "").strip()
    if not pattern:
        raise ValueError("`pattern` is required.")
    base = safe_path(project_root, args.get("path") or ".")
    rx = re.compile(pattern, re.IGNORECASE)
    hits: list[str] = []
    for cur_root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fname in files:
            fpath = os.path.join(cur_root, fname)
            if os.path.getsize(fpath) > 512_000:
                continue
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    for idx, line in enumerate(f, 1):
                        if rx.search(line):
                            rel = os.path.relpath(fpath, project_root).replace("\\", "/")
                            hits.append(f"{rel}:{idx}: {line.rstrip()[:160]}")
                            if len(hits) >= 80:
                                return {"output": "\n".join(hits) + "\n...(truncated at 80 matches)"}
            except OSError:
                continue
    return {"output": "\n".join(hits) or "No matches found."}


GLOBAL_BRAIN_FILE = os.path.join(os.path.expanduser("~"), ".local_antigravity_ide", "brain.md")


def project_brain_path(project_root: str) -> str:
    """Return path to the project-scoped persistent brain.md file."""
    return os.path.join(os.path.abspath(project_root), ".agents", "brain.md")


def load_brains(project_root: str, max_chars: int = 4000) -> tuple[str, str]:
    """Read global and project brain.md contents (capped for fast prompt injection)."""
    out = []
    for p in (GLOBAL_BRAIN_FILE, project_brain_path(project_root)):
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    out.append(f.read().strip()[:max_chars])
            except OSError:
                out.append("")
        else:
            out.append("")
    return out[0], out[1]


def write_brain_file(project_root: str, scope: str, content: str, mode: str = "replace") -> str:
    """Persist notes to global or project brain.md and return the target path."""
    target = GLOBAL_BRAIN_FILE if scope == "global" else project_brain_path(project_root)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    text = (content or "").rstrip()
    if mode == "append" and os.path.isfile(target):
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            prev = f.read().rstrip()
        merged = (prev + "\n" + text).strip() + "\n" if prev else (text + "\n")
    else:
        merged = (text + "\n") if text else ""
    with open(target, "w", encoding="utf-8") as f:
        f.write(merged)
    return target


def tool_update_brain(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Save persistent facts, preferences, or architecture notes to brain.md."""
    content = (args.get("content") or "").strip()
    if not content:
        raise ValueError("`content` is required.")
    scope = "global" if str(args.get("scope", "project")).lower() == "global" else "project"
    mode = "replace" if str(args.get("mode", "append")).lower() == "replace" else "append"
    target = write_brain_file(project_root, scope, content, mode=mode)
    return {
        "output": f"Saved to {scope} brain ({target}) [{mode}].",
        "brain_updated": scope,
    }


def tool_run_command(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute a shell command; auto-detaches background servers so the agent never hangs."""
    import tempfile

    cmd = (args.get("command") or "").strip()
    if not cmd:
        raise ValueError("`command` is required.")
    timeout = max(5, min(300, int(args.get("timeout", 60))))
    explicit_bg = bool(args.get("background", False))
    looks_like_server = bool(
        re.search(r"\b(uvicorn|http\.server|flask\s+run|npm\s+run\s+dev|vite|next\s+dev|ollama\s+serve)\b", cmd, re.I)
        or re.search(r"python(?:\.exe)?\s+[^\n]*(?:server|hub|daemon)\.py\b", cmd, re.I)
    )
    cwd = os.path.abspath(project_root)

    if explicit_bg or looks_like_server:
        log_f = tempfile.NamedTemporaryFile(prefix="ide_bg_", suffix=".log", delete=False, mode="w+", encoding="utf-8", errors="replace")
        log_path = log_f.name
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            shell=True,
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0),
        )
        time.sleep(2.5 if explicit_bg else 3.0)
        log_f.flush()
        log_f.seek(0)
        preview = log_f.read()[-4000:].strip()
        log_f.close()
        rc = proc.poll()
        if rc is None:
            return {
                "output": f"Server/background process running (PID {proc.pid}, log: {log_path}).\n{preview}".strip(),
                "terminal_cmd": cmd,
                "terminal_out": preview or f"Running in background (PID {proc.pid})",
                "exit_code": 0,
            }
        return {
            "output": f"Exit code: {rc}\n{preview}".strip(),
            "terminal_cmd": cmd,
            "terminal_out": preview,
            "exit_code": rc,
        }

    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        shell=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        combined = (out or "").strip()
        return {
            "output": f"Exit code: {proc.returncode}\n{combined[-8000:]}".strip(),
            "terminal_cmd": cmd,
            "terminal_out": combined[-8000:],
            "exit_code": proc.returncode,
        }
    except subprocess.TimeoutExpired:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            proc.kill()
        out, _ = proc.communicate()
        tail = (out or "").strip()[-2000:]
        return {
            "output": f"Command timed out after {timeout}s and was stopped.\n{tail}".strip(),
            "terminal_cmd": cmd,
            "terminal_out": f"Timed out after {timeout}s",
            "exit_code": -1,
        }


def tool_web_search(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Search the web via Bing and return clean top results (titles, URLs, snippets)."""
    query = str(args.get("query") or "").strip()
    if not query:
        return {"output": "Error: query is required."}
    limit = max(1, min(10, int(args.get("max_results", 5))))
    url = "https://www.bing.com/search?q=" + urllib.parse.quote_plus(query)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/125.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("utf-8", errors="replace")

    blocks = re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', raw, flags=re.S)
    out_lines: list[str] = []
    for blk in blocks[:limit]:
        m_a = re.search(r'<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', blk, flags=re.S)
        if not m_a:
            continue
        href, title_html = m_a.group(1), m_a.group(2)
        title = re.sub(r"<[^>]+>", "", _html.unescape(title_html)).strip()
        m_u = re.search(r"[?&]u=a1([^&]+)", href)
        clean_url = _html.unescape(href)
        if m_u:
            try:
                pad = m_u.group(1) + "=" * ((4 - len(m_u.group(1)) % 4) % 4)
                clean_url = base64.urlsafe_b64decode(pad).decode("utf-8", errors="replace")
            except Exception:
                pass
        m_s = re.search(r'<div class="b_caption"[^>]*>(.*?)</div>', blk, flags=re.S) or re.search(r'<p[^>]*>(.*?)</p>', blk, flags=re.S)
        snip = re.sub(r"<[^>]+>", " ", _html.unescape(m_s.group(1))) if m_s else ""
        snip = re.sub(r"\s+", " ", snip).strip()
        out_lines.append(f"{len(out_lines) + 1}. {title}\n   URL: {clean_url}\n   {snip[:240]}")
    return {"output": "\n\n".join(out_lines) or "No search results found."}


def tool_fetch_url(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Fetch a webpage and strip HTML/scripts into clean readable text."""
    url = str(args.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"output": "Error: url must start with http:// or https://"}
    max_chars = max(500, min(20000, int(args.get("max_chars", 8000))))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    cleaned = re.sub(r"<(script|style|noscript)[^>]*>[\s\S]*?</\1>", " ", raw, flags=re.I)
    cleaned = re.sub(r"<[^>]+>", " ", _html.unescape(cleaned))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return {"output": cleaned[:max_chars] or "(Empty page)"}


def tool_inspect_video(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Analyze a local video file or YouTube/TikTok URL using fast keyframes + audio transcript."""
    import video_vision

    target = str(args.get("video_or_url") or "").strip()
    if not target:
        return {"output": "Error: video_or_url is required."}
    if not target.startswith(("http://", "https://")):
        target = safe_path(project_root, target)
    prompt = str(args.get("prompt") or "Describe what happens in this video, including speech and visuals.")
    frames = max(8, min(24, int(args.get("frames", 16))))
    mdl = video_vision.QUALITY_MODEL if args.get("quality") else video_vision.DEFAULT_MODEL
    return {"output": video_vision.analyze_video(target, prompt, num_frames=frames, model=mdl)}


def tool_list_dir(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """List directory entries with size, modified timestamp, and line count (for text files)."""
    target = safe_path(project_root, args.get("path") or ".")
    if not os.path.isdir(target):
        return {"output": f"Directory not found: {target}"}
    sort_by = str(args.get("sort_by") or "name").lower()
    limit = max(1, min(200, int(args.get("max_entries", 80))))

    rows: list[dict[str, Any]] = []
    for entry in os.scandir(target):
        if entry.name in SKIP_DIRS:
            continue
        try:
            st = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        is_dir = entry.is_dir(follow_symlinks=False)
        lines: int | None = None
        if not is_dir and st.st_size <= 1_000_000:
            try:
                with open(entry.path, "rb") as f:
                    chunk = f.read()
                if b"\x00" not in chunk[:2048]:
                    lines = chunk.count(b"\n") + (1 if chunk and not chunk.endswith(b"\n") else 0)
            except OSError:
                pass
        rows.append({
            "name": entry.name + ("/" if is_dir else ""),
            "is_dir": is_dir,
            "size": 0 if is_dir else st.st_size,
            "mtime": st.st_mtime,
            "lines": lines,
        })

    if sort_by == "size":
        rows.sort(key=lambda r: (r["is_dir"], -r["size"], r["name"].lower()))
    elif sort_by == "modified":
        rows.sort(key=lambda r: (-r["mtime"], r["name"].lower()))
    else:
        rows.sort(key=lambda r: (not r["is_dir"], r["name"].lower()))

    def _fmt_size(sz: int, is_d: bool) -> str:
        if is_d:
            return "<DIR>"
        if sz >= 1_048_576:
            return f"{sz / 1_048_576:.1f} MB"
        if sz >= 1024:
            return f"{sz / 1024:.1f} KB"
        return f"{sz} B"

    out = []
    for r in rows[:limit]:
        ts = _dt.datetime.fromtimestamp(r["mtime"]).strftime("%Y-%m-%d %H:%M")
        lstr = f"{r['lines']}L" if r["lines"] is not None else "-"
        out.append(f"{r['name']:<36s}  {_fmt_size(r['size'], r['is_dir']):>9s}  {lstr:>7s}  {ts}")
    return {"output": "\n".join(out) or "(empty directory)"}


def tool_git_ops(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run structured git operations (status, diff, log, commit) without raw shell parsing."""
    action = str(args.get("action") or "status").strip().lower()
    rel_path = str(args.get("path") or ".").strip()
    target = safe_path(project_root, rel_path)
    rel = os.path.relpath(target, os.path.abspath(project_root))

    if action == "status":
        cmd = ["git", "status", "--short", "--branch"]
    elif action == "diff":
        cmd = ["git", "diff", "--", rel]
    elif action == "log":
        cmd = ["git", "log", "-n", "12", "--oneline"]
    elif action == "commit":
        msg = str(args.get("message") or "").strip()
        if not msg:
            return {"output": "Error: commit requires a non-empty 'message'."}
        add_res = subprocess.run(["git", "add", "--", rel], cwd=project_root, capture_output=True, text=True, timeout=30)
        if add_res.returncode != 0:
            return {"output": f"git add failed: {(add_res.stderr or add_res.stdout).strip()}"}
        cmd = ["git", "commit", "-m", msg]
    else:
        return {"output": f"Unsupported git action '{action}'. Use status, diff, log, or commit."}

    try:
        res = subprocess.run(cmd, cwd=project_root, capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        return {"output": "Error: git is not installed or not on PATH."}
    out = ((res.stdout or "") + ("\n" + res.stderr if res.stderr else "")).strip()
    return {"output": (f"Exit {res.returncode}\n{out}" if res.returncode != 0 else out or "(clean)")[:12000]}


def tool_http_request(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Make an HTTP/REST request (GET/POST/PUT/PATCH/DELETE) with optional headers and body."""
    url = str(args.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"output": "Error: url must start with http:// or https://"}
    method = str(args.get("method") or "GET").strip().upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"):
        return {"output": f"Unsupported HTTP method: {method}"}
    headers = dict(args.get("headers") or {})
    if "User-Agent" not in headers:
        headers["User-Agent"] = "LocalAntigravityIDE/1.0"
    body = args.get("body")
    data_bytes: bytes | None = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data_bytes = json.dumps(body).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        else:
            data_bytes = str(body).encode("utf-8")
    timeout = max(2, min(120, int(args.get("timeout", 20))))

    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return {"output": f"HTTP {resp.status}\n{raw[:16000]}"}
    except urllib.error.HTTPError as err:
        err_body = err.read().decode("utf-8", errors="replace")[:8000]
        return {"output": f"HTTP {err.code} Error\n{err_body}"}


def tool_diff_files(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Compare two workspace files using unified diff."""
    pa = safe_path(project_root, str(args.get("path_a") or ""))
    pb = safe_path(project_root, str(args.get("path_b") or ""))
    for p in (pa, pb):
        if not os.path.isfile(p):
            return {"output": f"File not found: {p}"}
    ctx = max(0, min(10, int(args.get("context_lines", 3))))
    lines_a = open(pa, "r", encoding="utf-8", errors="replace").readlines()
    lines_b = open(pb, "r", encoding="utf-8", errors="replace").readlines()
    diff = "".join(difflib.unified_diff(lines_a, lines_b, fromfile=args.get("path_a", "a"), tofile=args.get("path_b", "b"), n=ctx))
    return {"output": diff[:16000] if diff else "Files are identical."}


def tool_watch_file(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Poll a workspace file until it is created or modified (or timeout expires)."""
    path = safe_path(project_root, str(args.get("path") or ""))
    timeout_sec = max(1.0, min(60.0, float(args.get("timeout_sec", 15.0))))
    poll_sec = max(0.1, min(2.0, float(args.get("poll_ms", 250)) / 1000.0))

    def _sig(p: str) -> tuple[bool, float, int]:
        if not os.path.isfile(p):
            return (False, 0.0, 0)
        st = os.stat(p)
        return (True, st.st_mtime, st.st_size)

    start_sig = _sig(path)
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        time.sleep(poll_sec)
        cur = _sig(path)
        if cur != start_sig:
            tail = ""
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    tail = "".join(f.readlines()[-20:])
            except OSError:
                pass
            event = "created" if not start_sig[0] else "modified"
            return {"output": f"File {event}: {path} ({cur[2]} bytes)\n--- tail ---\n{tail}"[:8000]}
    return {"output": f"No changes detected within {timeout_sec:.1f}s for {path}."}


def tool_sql_query(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute a SQLite query against a workspace .db/.sqlite file."""
    db_path = safe_path(project_root, str(args.get("db_path") or ""))
    query = str(args.get("query") or "").strip()
    if not query:
        return {"output": "Error: query is required."}
    max_rows = max(1, min(500, int(args.get("max_rows", 100))))

    os.makedirs(os.path.dirname(db_path) or project_root, exist_ok=True)
    with sqlite3.connect(db_path, timeout=15) as conn:
        cur = conn.cursor()
        cur.execute(query)
        if cur.description:
            cols = [d[0] for d in cur.description]
            rows = cur.fetchmany(max_rows)
            lines = [" | ".join(cols), "-" * min(80, len(" | ".join(cols)))]
            lines.extend(" | ".join(str(v) for v in r) for r in rows)
            return {"output": "\n".join(lines) if rows else f"Columns: {', '.join(cols)}\n(0 rows)"}
        conn.commit()
        return {"output": f"OK (rows_affected={cur.rowcount})"}


def tool_inspect_image(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Inspect a workspace image using local Qwen3-VL vision model."""
    img_path = safe_path(project_root, str(args.get("path") or ""))
    if not os.path.isfile(img_path):
        return {"output": f"Image not found: {img_path}"}
    prompt = str(args.get("prompt") or "Describe this image in detail, including any text or UI errors.")
    model = "huihui_ai/qwen3-vl-abliterated:30b" if args.get("quality") else "huihui_ai/qwen3-vl-abliterated:8b"
    b64 = base64.b64encode(open(img_path, "rb").read()).decode("ascii")
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt, "images": [b64]}],
        "stream": False,
        "think": False,
        "options": {"temperature": 0.2, "num_ctx": 8192, "num_predict": 1536},
    }
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return {"output": (data.get("message") or {}).get("content", "").strip() or "(Empty vision response)"}


def tool_reference_to_game(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run Reference-to-Game CLI (init, inspect, prompt, palette, compare, validate) inside workspace."""
    import sys

    r2g_script = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "integrations",
        "reference-to-game-main",
        "skills",
        "reference-to-game",
        "scripts",
        "r2g.py",
    )
    if not os.path.isfile(r2g_script):
        return {"output": f"r2g.py not found at {r2g_script}"}

    action = str(args.get("action") or "inspect").strip().lower()
    allowed = {"init", "inspect", "prompt", "palette", "compare", "validate", "install-core"}
    if action not in allowed:
        return {"output": f"Unsupported action '{action}'. Use one of: {sorted(allowed)}"}

    case_dir = safe_path(project_root, str(args.get("case_dir") or "cases/my_game"))
    cmd = [sys.executable, r2g_script, action, case_dir]

    if action == "init":
        for inp in args.get("inputs") or []:
            inp_path = safe_path(project_root, str(inp))
            cmd.extend(["--input", inp_path])
        if args.get("brief"):
            cmd.extend(["--brief", str(args["brief"])])
    elif action == "prompt":
        out_p = safe_path(project_root, str(args.get("out") or os.path.join(case_dir, "IMPLEMENT.txt")))
        cmd.extend(["--out", out_p])
    elif action == "validate" and args.get("release"):
        cmd.append("--release")

    res = subprocess.run(cmd, cwd=project_root, capture_output=True, text=True, timeout=60)
    out = (res.stdout or "") + ("\n" + res.stderr if res.stderr else "")
    return {"output": out.strip() or f"r2g {action} exited with code {res.returncode}"}


def tool_qwen_image_colab(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Check colab-mcp status or generate an auto-shutdown Blackwell Colab cell for Qwen-Image-2.1-Turbo."""
    from integrations.colab_blackwell_runner import build_auto_shutdown_script, colab_mcp_status

    mode = str(args.get("mode") or "script").strip().lower()
    if mode == "status":
        return {"output": json.dumps(colab_mcp_status(), indent=2)}

    prompt = str(args.get("prompt") or "A crisp 3D studio product render on a transparent background")
    width = int(args.get("width") or 1024)
    height = int(args.get("height") or 1024)
    refs = list(args.get("reference_images") or [])[:10]
    seed = int(args.get("seed") or 42)
    script = build_auto_shutdown_script(
        prompt=prompt,
        width=width,
        height=height,
        reference_images=refs,
        seed=seed,
    )
    return {
        "output": (
            "Auto-shutdown Blackwell Colab script (calls google.colab.runtime.unassign() in finally:):\n\n"
            + script
        )
    }


def tool_voicestudio(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Check VoiceStudio install/MCP status or inspect its CLI/backend in integrations/VoiceStudio-main."""
    vs_root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "integrations", "VoiceStudio-main")
    if not os.path.isdir(vs_root):
        return {"output": f"VoiceStudio not found at {vs_root}"}
    action = str(args.get("action") or "status").strip().lower()
    if action == "status":
        has_pkg = os.path.isfile(os.path.join(vs_root, "package.json"))
        has_py = os.path.isfile(os.path.join(vs_root, "pyproject.toml"))
        return {
            "output": json.dumps(
                {
                    "voicestudio_dir": vs_root,
                    "has_package_json": has_pkg,
                    "has_pyproject": has_py,
                    "cli_dir": os.path.join(vs_root, "cli"),
                    "backend_dir": os.path.join(vs_root, "backend"),
                    "license": "AGPL-3.0",
                },
                indent=2,
            )
        }
    return {"output": f"VoiceStudio dir ready at {vs_root} (action='{action}')."}


def tool_code_any_shape(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run a GeoFunc script locally in Blender or generate an auto-shutdown Blackwell Colab cell for Code-Any-Shape-4B."""
    from integrations.colab_blackwell_runner import build_code_any_shape_script

    mode = str(args.get("mode") or "colab").strip().lower()
    if mode == "run_geofunc":
        script_path = safe_path(project_root, str(args.get("script_path") or ""))
        if not os.path.isfile(script_path):
            return {"output": f"GeoFunc script not found: {script_path}"}
        blender_exe = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "BLENDER", "blender.exe")
        if not os.path.isfile(blender_exe):
            blender_exe = "blender"
        res = subprocess.run([blender_exe, "--background", "--python", script_path], cwd=project_root, capture_output=True, text=True, timeout=120)
        return {"output": ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[:4000]}

    image_name = str(args.get("image_name") or "input.png")
    return {"output": "Auto-shutdown Blackwell Colab script for Code-Any-Shape-4B:\n\n" + build_code_any_shape_script(image_name)}


def tool_just_add_z(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Inspect Just Add Z 3D studio paths (Mixamo rigging, GLB/FBX export) on Windows."""
    jaz_root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "integrations", "just-add-z-main")
    if not os.path.isdir(jaz_root):
        return {"output": f"Just Add Z not found at {jaz_root}"}
    return {
        "output": json.dumps(
            {
                "just_add_z_dir": jaz_root,
                "studio_dir": os.path.join(jaz_root, "studio"),
                "skills_dir": os.path.join(jaz_root, "skills"),
                "windows_studio_ready": os.path.isdir(os.path.join(jaz_root, "studio")),
                "note": "Studio UI + Mixamo rigging + GLB/FBX export run on Windows; heavy 3D mesh gen can use ComfyUI_AMD Hunyuan3D-2.1 or Blackwell Colab.",
            },
            indent=2,
        )
    }


def tool_kukkiri(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Generate an auto-shutdown Blackwell Colab script for Kukkiri mosaic restoration or check local repo."""
    from integrations.colab_blackwell_runner import build_kukkiri_script

    kuk_root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "integrations", "kukkiri-main")
    mode = str(args.get("mode") or "colab").strip().lower()
    if mode == "status":
        return {"output": json.dumps({"kukkiri_dir": kuk_root, "exists": os.path.isdir(kuk_root)}, indent=2)}

    input_video = str(args.get("input_video") or "input.mp4")
    output_video = str(args.get("output_video") or "restored.mp4")
    model = str(args.get("model") or "kiyo-v4")
    sensitivity = str(args.get("sensitivity") or "high")
    return {
        "output": "Auto-shutdown Blackwell Colab script for Kukkiri:\n\n"
        + build_kukkiri_script(input_video=input_video, output_video=output_video, model=model, sensitivity=sensitivity)
    }


def tool_blender_scenario(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run local Blender Python scripts or inspect Scenario Blender plugin & local MCP status."""
    ws_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    plugin_dir = os.path.join(ws_root, "integrations", "blender-plugin-main")
    blender_exe = os.path.join(ws_root, "BLENDER", "blender.exe")
    if not os.path.isfile(blender_exe):
        blender_exe = "blender"

    mode = str(args.get("mode") or "status").strip().lower()
    if mode == "run_script":
        script_path = safe_path(project_root, str(args.get("script_path") or ""))
        if not os.path.isfile(script_path):
            return {"output": f"Blender script not found: {script_path}"}
        res = subprocess.run([blender_exe, "--background", "--python", script_path], cwd=project_root, capture_output=True, text=True, timeout=180)
        return {"output": ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[:4000]}

    return {
        "output": json.dumps(
            {
                "scenario_plugin_dir": plugin_dir,
                "addon_dir": os.path.join(plugin_dir, "scenario"),
                "skills_dir": os.path.join(plugin_dir, "skills", "scenario-blender"),
                "blender_exe": blender_exe,
                "blender_exists": os.path.isfile(blender_exe),
                "scenario_repo_url": "https://blender.scenario.com/repo/index.json",
                "local_mcp_url": "http://127.0.0.1:9876/mcp",
            },
            indent=2,
        )
    }


def tool_design_skills(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """List or read Google Labs Stitch design skills (design-md, extract-design-md, enhance-prompt, taste-design, etc.)."""
    skills_root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".agents", "skills")
    if not os.path.isdir(skills_root):
        return {"output": f"Skills folder not found: {skills_root}"}

    skill_name = str(args.get("skill") or "").strip()
    if not skill_name:
        names = sorted(d for d in os.listdir(skills_root) if os.path.isfile(os.path.join(skills_root, d, "SKILL.md")))
        return {"output": "Installed design & agent skills:\n" + "\n".join(f"- {n}" for n in names)}

    md_path = safe_path(skills_root, os.path.join(skill_name, "SKILL.md"))
    if not os.path.isfile(md_path):
        return {"output": f"Skill '{skill_name}' not found in {skills_root}"}
    with open(md_path, "r", encoding="utf-8", errors="replace") as f:
        return {"output": f.read()[:12000]}


def tool_trellis_colab(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Generate an auto-shutdown Blackwell Colab script for microsoft/TRELLIS.2-4B image-to-3D GLB."""
    from integrations.colab_blackwell_runner import build_trellis_script

    return {
        "output": "Auto-shutdown Blackwell Colab script for TRELLIS.2-4B:\n\n"
        + build_trellis_script(
            image_path=str(args.get("image_path") or "qwen_logo_cropped.png"),
            output_glb=str(args.get("output_glb") or "qwen_logo_3d.glb"),
            pipeline_type=str(args.get("pipeline_type") or "1536_cascade"),
            seed=int(args.get("seed") or 42),
        )
    }


def tool_dust_sand3d(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Inspect Sand3D / ComfyUI-Dust paths or run a Sand3D Python script via local Blender."""
    ws_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sand3d_dir = os.path.join(ws_root, "integrations", "sand3d-main")
    dust_dir = os.path.join(ws_root, "integrations", "comfyui-dust-main")
    mode = str(args.get("mode") or "status").strip().lower()

    if mode == "api_guide":
        llms_txt = os.path.join(sand3d_dir, "llms.txt")
        if os.path.isfile(llms_txt):
            with open(llms_txt, "r", encoding="utf-8", errors="replace") as f:
                return {"output": f.read()[:12000]}
        return {"output": f"llms.txt not found in {sand3d_dir}"}

    if mode == "run_script":
        script_path = safe_path(project_root, str(args.get("script_path") or ""))
        if not os.path.isfile(script_path):
            return {"output": f"Sand3D script not found: {script_path}"}
        blender_exe = r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe"
        if not os.path.isfile(blender_exe):
            blender_exe = "blender"
        env = os.environ.copy()
        src_path = os.path.join(sand3d_dir, "src")
        env["PYTHONPATH"] = src_path + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        res = subprocess.run([blender_exe, "--background", "--python", script_path], cwd=project_root, env=env, capture_output=True, text=True, timeout=180)
        return {"output": ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[:4000]}

    return {
        "output": json.dumps(
            {
                "sand3d_dir": sand3d_dir,
                "comfyui_dust_dir": dust_dir,
                "example_workflows": os.path.join(dust_dir, "example_workflows"),
                "recommended_4070_ti_super_weights": "dust-research-v1-9b_int8_convrot.safetensors (Sandflow/dust-research-v1-comfyui)",
                "weights_license": "CC BY-NC 4.0 (Sand3D library is Apache 2.0)",
            },
            indent=2,
        )
    }


def tool_open_skydive(_project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Inspect OpenSkydive desktop computer-use agent paths, Windows installer URL, and Ollama/MCP setup."""
    ws_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sky_dir = os.path.join(ws_root, "integrations", "openSkydive-main")
    if not os.path.isdir(sky_dir):
        return {"output": f"openSkydive not found at {sky_dir}"}
    return {
        "output": json.dumps(
            {
                "open_skydive_dir": sky_dir,
                "bridge_dir": os.path.join(sky_dir, "bridge"),
                "tauri_dir": os.path.join(sky_dir, "src-tauri"),
                "windows_installer_url": "https://github.com/ThinkFlowLab/openSkydive/releases/latest/download/openSkydive-Windows-setup.exe",
                "hotkey_windows": "Ctrl+Shift+Space (Esc Esc to stop)",
                "ollama_endpoint": "http://127.0.0.1:11434",
                "recommended_models": ["qwen3.5:122b", "qwen4:latest", "huihui_ai/qwen3-vl-abliterated:8b"],
                "license": "Apache-2.0",
            },
            indent=2,
        )
    }


def tool_sleep_cycle(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run or inspect the Wake -> Sleep -> Dream memory consolidation cycle."""
    import sleep_consolidate

    mode = str(args.get("mode") or "run").strip().lower()
    if mode == "journal":
        if os.path.isfile(sleep_consolidate.JOURNAL_PATH):
            with open(sleep_consolidate.JOURNAL_PATH, "r", encoding="utf-8", errors="replace") as f:
                return {"output": f.read()[-6000:] or "(Empty sleep journal)"}
        return {"output": "No sleep journal recorded yet."}

    model = str(args.get("model") or "qwen3.5:122b")
    dry_run = bool(args.get("dry_run", False))
    res = sleep_consolidate.run_sleep_cycle(model=model, dry_run=dry_run, project_root=project_root)
    return {"output": json.dumps(res, indent=2)}


def tool_search_context(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Search oversized tool outputs indexed in the local SQLite FTS5 Context Mode cache."""
    from .context_mode import search_context

    return search_context(
        project_root,
        query=str(args.get("query") or ""),
        context_id=str(args.get("context_id") or ""),
        limit=int(args.get("limit") or 15),
    )


def tool_read_context_lines(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """Read an exact 1-based line range from an indexed Context Mode output."""
    from .context_mode import read_context_lines

    return read_context_lines(
        project_root,
        context_id=str(args.get("context_id") or ""),
        start_line=int(args.get("start_line") or 1),
        end_line=int(args.get("end_line") or 80),
    )


def tool_list_contexts(project_root: str, args: dict[str, Any]) -> dict[str, Any]:
    """List recently indexed oversized tool outputs in the SQLite FTS5 Context Mode cache."""
    from .context_mode import list_contexts

    return list_contexts(project_root, limit=int(args.get("limit") or 15))


OLLAMA_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "List files and folders inside the active project directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative subdirectory (default '.')"},
                    "depth": {"type": "integer", "description": "Max folder depth (1-6, default 3)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read lines from a file inside the project workspace.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path to file"},
                    "start_line": {"type": "integer", "description": "1-based start line"},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Modify an existing file by replacing exact target text with replacement text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "target": {"type": "string", "description": "Exact existing text in the file"},
                    "replacement": {"type": "string", "description": "New replacement text"},
                },
                "required": ["path", "target", "replacement"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create, overwrite, or append to a file in the project workspace. For large files (>120 lines), write the first part and pass append=true for remaining chunks.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                    "append": {"type": "boolean", "description": "Set true to append content instead of overwriting"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_code",
            "description": "Search for a text or regex pattern across project files.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "path": {"type": "string", "description": "Optional relative subdirectory"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a shell command in the active project root (build, test, python script, git status, etc.).",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 60)"},
                    "background": {"type": "boolean", "description": "Set true for long-running servers/daemons so it returns immediately with PID & log"},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_brain",
            "description": "Save persistent notes, user preferences, hardware facts, or architecture decisions into brain.md so they are remembered across all future chats.",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "Markdown bullet/note to save"},
                    "scope": {"type": "string", "description": "'project' (default) or 'global'"},
                    "mode": {"type": "string", "description": "'append' (default) or 'replace'"},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": "Search the web cleanly for benchmarks, docs, or current info without raw HTML clutter.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "max_results": {"type": "integer", "description": "Number of results (1-10, default 5)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_url",
            "description": "Fetch a webpage URL and return clean readable text.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "http:// or https:// URL"},
                    "max_chars": {"type": "integer", "description": "Max characters to return (default 8000)"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_video",
            "description": "Watch and hear any local video file or YouTube/TikTok URL (extracts keyframes + audio transcript via Qwen3-VL).",
            "parameters": {
                "type": "object",
                "properties": {
                    "video_or_url": {"type": "string", "description": "Local video path or YouTube/TikTok URL"},
                    "prompt": {"type": "string", "description": "What to look for or summarize"},
                    "frames": {"type": "integer", "description": "Keyframes to extract (min 8, default 16)"},
                    "quality": {"type": "boolean", "description": "True to use 30B vision instead of fast 8B"},
                },
                "required": ["video_or_url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_image",
            "description": "Inspect a workspace image (.png/.jpg) using local Qwen3-VL vision.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to image inside project"},
                    "prompt": {"type": "string", "description": "Question about the image"},
                    "quality": {"type": "boolean", "description": "True to use 30B vision instead of fast 8B"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and folders in a directory with exact file sizes, line counts, and modified times.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative directory (default '.')"},
                    "sort_by": {"type": "string", "description": "'name' (default), 'size', or 'modified'"},
                    "max_entries": {"type": "integer", "description": "Max entries (default 80)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "git_ops",
            "description": "Run structured git operations (status, diff, log, commit) without parsing raw shell output.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "'status', 'diff', 'log', or 'commit'"},
                    "path": {"type": "string", "description": "Optional file/folder scope (default '.')"},
                    "message": {"type": "string", "description": "Commit message (required for action='commit')"},
                },
                "required": ["action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "http_request",
            "description": "Send an HTTP/REST API request (GET, POST, PUT, PATCH, DELETE) with custom headers and JSON/text body.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "http:// or https:// URL"},
                    "method": {"type": "string", "description": "GET, POST, PUT, PATCH, DELETE (default GET)"},
                    "headers": {"type": "object", "description": "Optional HTTP headers object"},
                    "body": {"description": "Optional JSON object/array or raw string body"},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 20)"},
                },
                "required": ["url"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "diff_files",
            "description": "Compare two workspace files and return a unified diff.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path_a": {"type": "string", "description": "First file path"},
                    "path_b": {"type": "string", "description": "Second file path"},
                    "context_lines": {"type": "integer", "description": "Context lines around changes (default 3)"},
                },
                "required": ["path_a", "path_b"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "watch_file",
            "description": "Poll a workspace file until it is created or modified (e.g. waiting for a build/log), up to timeout_sec.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to watch"},
                    "timeout_sec": {"type": "number", "description": "Max seconds to wait (1-60, default 15)"},
                    "poll_ms": {"type": "integer", "description": "Poll interval in ms (default 250)"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sql_query",
            "description": "Run a SQLite query against a workspace .db/.sqlite database file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "db_path": {"type": "string", "description": "Path to SQLite .db file inside project"},
                    "query": {"type": "string", "description": "SQL statement to execute"},
                    "max_rows": {"type": "integer", "description": "Max rows to return (default 100)"},
                },
                "required": ["db_path", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reference_to_game",
            "description": "Run Reference-to-Game (r2g.py) to turn images/videos/sketches into a Three.js playable game.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "'init', 'inspect', 'prompt', 'palette', 'compare', 'validate', or 'install-core'"},
                    "case_dir": {"type": "string", "description": "Workspace case directory (e.g. 'cases/my_game')"},
                    "inputs": {"type": "array", "items": {"type": "string"}, "description": "Input reference image/video paths for 'init'"},
                    "brief": {"type": "string", "description": "Short game brief for 'init'"},
                    "out": {"type": "string", "description": "Output prompt file path for 'prompt'"},
                    "release": {"type": "boolean", "description": "Pass --release for 'validate'"},
                },
                "required": ["action", "case_dir"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "qwen_image_colab",
            "description": "Generate an auto-shutdown Blackwell Colab script for Qwen-Image-2.1-Turbo (stops GPU immediately on finish) or check colab-mcp status.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "'script' (default) or 'status'"},
                    "prompt": {"type": "string", "description": "Image generation/editing prompt"},
                    "width": {"type": "integer", "description": "Output width (default 1024, up to 2048)"},
                    "height": {"type": "integer", "description": "Output height (default 1024, up to 2048)"},
                    "reference_images": {"type": "array", "items": {"type": "string"}, "description": "Up to 10 reference image URLs/paths"},
                    "seed": {"type": "integer", "description": "Random seed (default 42)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "voicestudio",
            "description": "Inspect VoiceStudio local ElevenLabs-alternative workspace/CLI/MCP paths.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "description": "'status' (default)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "code_any_shape",
            "description": "Run a GeoFunc 3D script locally in Blender or generate an auto-shutdown Blackwell Colab script for Code-Any-Shape-4B.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "'colab' (default) or 'run_geofunc'"},
                    "image_name": {"type": "string", "description": "Input image filename for Colab"},
                    "script_path": {"type": "string", "description": "Local GeoFunc .py path for 'run_geofunc'"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "just_add_z",
            "description": "Check Just Add Z 3D character studio, Mixamo rigging, and export workspace paths.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "kukkiri",
            "description": "Generate an auto-shutdown Blackwell Colab script for Kukkiri streaming video mosaic restoration or check status.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "'colab' (default) or 'status'"},
                    "input_video": {"type": "string", "description": "Input video filename"},
                    "output_video": {"type": "string", "description": "Output video filename"},
                    "model": {"type": "string", "description": "'kiyo-v4' (default) or 'kiyo-ltx-v1.1'"},
                    "sensitivity": {"type": "string", "description": "'high' (default) or 'low'"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "blender_scenario",
            "description": "Inspect Scenario for Blender plugin/MCP status or run a Python script in local Blender.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "'status' (default) or 'run_script'"},
                    "script_path": {"type": "string", "description": "Workspace Blender Python script path for 'run_script'"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "design_skills",
            "description": "List or read installed Google Labs design skills (design-md, extract-design-md, enhance-prompt, taste-design, react-components, shadcn-ui, etc.).",
            "parameters": {
                "type": "object",
                "properties": {
                    "skill": {"type": "string", "description": "Skill name to read (omit to list all skills)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trellis_colab",
            "description": "Generate an auto-shutdown Blackwell Colab script for microsoft/TRELLIS.2-4B image-to-3D GLB.",
            "parameters": {
                "type": "object",
                "properties": {
                    "image_path": {"type": "string", "description": "Input image path on Colab"},
                    "output_glb": {"type": "string", "description": "Output GLB filename"},
                    "pipeline_type": {"type": "string", "description": "'512', '1024_cascade', or '1536_cascade' (default)"},
                    "seed": {"type": "integer", "description": "Random seed (default 42)"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "dust_sand3d",
            "description": "Check Dust 9B / Sand3D status, read Sand3D llms.txt API guide, or execute a Sand3D Python script in Blender.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "'status' (default), 'api_guide', or 'run_script'"},
                    "script_path": {"type": "string", "description": "Workspace Sand3D .py script path for 'run_script'"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "open_skydive",
            "description": "Inspect OpenSkydive (Windows voice/screen computer-use agent) paths, Windows installer, and Ollama/MCP setup.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sleep_cycle",
            "description": "Run the Wake -> Sleep -> Dream consolidation cycle to synthesize & save verified lessons, or read the sleep journal.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "description": "'run' (default) or 'journal'"},
                    "model": {"type": "string", "description": "Ollama model for dreaming (default 'qwen3.5:122b')"},
                    "dry_run": {"type": "boolean", "description": "True to preview without writing"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_context",
            "description": "BM25 full-text search inside oversized tool outputs indexed by Context Mode (SQLite FTS5).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search keywords or phrase"},
                    "context_id": {"type": "string", "description": "Optional specific context ID (e.g. ctx_a1b2c3d4); omit to search all indexed outputs"},
                    "limit": {"type": "integer", "description": "Max matching lines to return (1-40, default 15)"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_context_lines",
            "description": "Read an exact 1-based line range from an oversized output indexed by Context Mode (max 200 lines per call).",
            "parameters": {
                "type": "object",
                "properties": {
                    "context_id": {"type": "string", "description": "Context ID returned in the indexed preview"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (default 80)"},
                },
                "required": ["context_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_contexts",
            "description": "List recently indexed oversized tool outputs stored in the SQLite FTS5 Context Mode database.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Number of recent indexed outputs to list (default 15)"},
                },
            },
        },
    },
]

TOOL_DISPATCH = {
    "list_files": tool_list_files,
    "list_dir": tool_list_dir,
    "read_file": tool_read_file,
    "edit_file": tool_edit_file,
    "write_file": tool_write_file,
    "search_code": tool_search_code,
    "run_command": tool_run_command,
    "update_brain": tool_update_brain,
    "web_search": tool_web_search,
    "fetch_url": tool_fetch_url,
    "inspect_video": tool_inspect_video,
    "inspect_image": tool_inspect_image,
    "git_ops": tool_git_ops,
    "http_request": tool_http_request,
    "diff_files": tool_diff_files,
    "watch_file": tool_watch_file,
    "sql_query": tool_sql_query,
    "reference_to_game": tool_reference_to_game,
    "qwen_image_colab": tool_qwen_image_colab,
    "voicestudio": tool_voicestudio,
    "code_any_shape": tool_code_any_shape,
    "just_add_z": tool_just_add_z,
    "kukkiri": tool_kukkiri,
    "blender_scenario": tool_blender_scenario,
    "design_skills": tool_design_skills,
    "trellis_colab": tool_trellis_colab,
    "dust_sand3d": tool_dust_sand3d,
    "open_skydive": tool_open_skydive,
    "sleep_cycle": tool_sleep_cycle,
    "search_context": tool_search_context,
    "read_context_lines": tool_read_context_lines,
    "list_contexts": tool_list_contexts,
}
