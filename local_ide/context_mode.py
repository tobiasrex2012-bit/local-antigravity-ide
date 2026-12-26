"""Local SQLite FTS5 Context Mode for Local Antigravity IDE.

Stops oversized tool outputs (shell logs, large file reads, web fetches, API
responses) from flooding the local LLM context window. Every line is indexed
in `<project_root>/.ultron_lessons/context_cache.db` (FTS5 + BM25), and the
model receives a compact head/tail preview plus a `context_id` it can query
with `search_context` or `read_context_lines`.
"""
from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from contextlib import closing
from typing import Any

COMPACT_THRESHOLD_CHARS = 2500
PREVIEW_HEAD_LINES = 14
PREVIEW_TAIL_LINES = 10
SKIP_TOOLS = {"search_context", "read_context_lines", "list_contexts"}
MAX_STORED_CONTEXTS = 60

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def _db_path(project_root: str) -> str:
    folder = os.path.join(project_root, ".ultron_lessons")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, "context_cache.db")


def _connect(project_root: str) -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path(project_root), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS contexts (
            id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            label TEXT NOT NULL,
            total_lines INTEGER NOT NULL,
            total_chars INTEGER NOT NULL,
            created_at REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS context_lines (
            context_id TEXT NOT NULL,
            line_no INTEGER NOT NULL,
            text TEXT NOT NULL,
            PRIMARY KEY (context_id, line_no)
        )
        """
    )
    conn.execute(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS context_fts
        USING fts5(context_id UNINDEXED, line_no UNINDEXED, text, tokenize='unicode61')
        """
    )
    return conn


def _prune_old(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT id FROM contexts ORDER BY created_at DESC LIMIT -1 OFFSET ?",
        (MAX_STORED_CONTEXTS,),
    ).fetchall()
    if not rows:
        return
    ids = [(r["id"],) for r in rows]
    conn.executemany("DELETE FROM context_fts WHERE context_id = ?", ids)
    conn.executemany("DELETE FROM context_lines WHERE context_id = ?", ids)
    conn.executemany("DELETE FROM contexts WHERE id = ?", ids)


def _fts_query(raw: str) -> str:
    tokens = _FTS_TOKEN_RE.findall(raw or "")
    if not tokens:
        return ""
    return " OR ".join(f'"{tok}"*' for tok in tokens[:12])


def index_output(project_root: str, text: str, source: str, label: str = "") -> dict[str, Any]:
    """Index full output text line-by-line into SQLite FTS5 and return a compact preview."""
    lines = text.splitlines()
    if not lines:
        lines = [text]
    context_id = f"ctx_{uuid.uuid4().hex[:8]}"
    total_lines = len(lines)
    total_chars = len(text)

    with closing(_connect(project_root)) as conn:
        conn.execute(
            "INSERT INTO contexts (id, source, label, total_lines, total_chars, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (context_id, source, (label or "")[:160], total_lines, total_chars, time.time()),
        )
        line_rows = [(context_id, i + 1, ln) for i, ln in enumerate(lines)]
        conn.executemany(
            "INSERT INTO context_lines (context_id, line_no, text) VALUES (?, ?, ?)",
            line_rows,
        )
        conn.executemany(
            "INSERT INTO context_fts (context_id, line_no, text) VALUES (?, ?, ?)",
            line_rows,
        )
        _prune_old(conn)
        conn.commit()

    if total_lines > PREVIEW_HEAD_LINES + PREVIEW_TAIL_LINES:
        head = "\n".join(f"{i+1}: {lines[i][:240]}" for i in range(PREVIEW_HEAD_LINES))
        tail_start = total_lines - PREVIEW_TAIL_LINES
        tail = "\n".join(f"{i+1}: {lines[i][:240]}" for i in range(tail_start, total_lines))
        hidden = total_lines - (PREVIEW_HEAD_LINES + PREVIEW_TAIL_LINES)
        preview = (
            f"[CONTEXT MODE] Output indexed ({total_lines} lines, {total_chars:,} chars) -> id=`{context_id}`\n"
            f"Use `search_context(context_id=\"{context_id}\", query=\"...\")` or "
            f"`read_context_lines(context_id=\"{context_id}\", start_line=1, end_line=80)` to inspect only what you need.\n"
            f"--- head ---\n{head}\n"
            f"... [{hidden} lines hidden in SQLite FTS5 index `{context_id}`] ...\n"
            f"--- tail ---\n{tail}"
        )
    else:
        snippet = "\n".join(f"{i+1}: {ln[:240]}" for i, ln in enumerate(lines[:PREVIEW_HEAD_LINES]))
        preview = (
            f"[CONTEXT MODE] Output indexed ({total_lines} lines, {total_chars:,} chars) -> id=`{context_id}`\n"
            f"Use `search_context(context_id=\"{context_id}\", query=\"...\")` or "
            f"`read_context_lines(context_id=\"{context_id}\", start_line=1, end_line={total_lines})`.\n"
            f"--- preview ---\n{snippet}"
        )

    saved_chars = max(0, total_chars - len(preview))
    saved_pct = round((saved_chars / total_chars) * 100, 1) if total_chars else 0.0
    return {
        "context_id": context_id,
        "total_lines": total_lines,
        "total_chars": total_chars,
        "saved_chars": saved_chars,
        "saved_pct": saved_pct,
        "preview": preview,
    }


def maybe_compact_result(
    project_root: str,
    tool_name: str,
    args: dict[str, Any],
    result: dict[str, Any],
    threshold: int = COMPACT_THRESHOLD_CHARS,
) -> dict[str, Any]:
    """If a tool result contains oversized text, index it into FTS5 and return a compact payload."""
    if not isinstance(result, dict) or tool_name in SKIP_TOOLS:
        return result

    target_key = None
    for key in ("output", "content", "stdout"):
        val = result.get(key)
        if isinstance(val, str) and len(val) > threshold:
            target_key = key
            break
    if not target_key:
        return result

    label = str(args.get("command") or args.get("path") or args.get("url") or args.get("pattern") or "")
    info = index_output(project_root, result[target_key], source=tool_name, label=label)
    compact = dict(result)
    compact[target_key] = info["preview"]
    compact["context_id"] = info["context_id"]
    compact["context_saved_pct"] = info["saved_pct"]
    compact["context_total_chars"] = info["total_chars"]
    return compact


def search_context(
    project_root: str,
    query: str,
    context_id: str = "",
    limit: int = 15,
) -> dict[str, Any]:
    """BM25-ranked FTS5 search over indexed tool outputs."""
    q = (query or "").strip()
    if not q:
        return {"output": "Provide a non-empty `query` to search indexed context."}
    limit = max(1, min(int(limit or 15), 40))

    with closing(_connect(project_root)) as conn:
        rows = []
        fts_q = _fts_query(q)
        if fts_q:
            try:
                if context_id:
                    rows = conn.execute(
                        """
                        SELECT f.context_id, f.line_no, f.text, c.source, c.label, bm25(context_fts) AS rank
                        FROM context_fts f
                        JOIN contexts c ON c.id = f.context_id
                        WHERE f.context_id = ? AND context_fts MATCH ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (context_id, fts_q, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        """
                        SELECT f.context_id, f.line_no, f.text, c.source, c.label, bm25(context_fts) AS rank
                        FROM context_fts f
                        JOIN contexts c ON c.id = f.context_id
                        WHERE context_fts MATCH ?
                        ORDER BY rank
                        LIMIT ?
                        """,
                        (fts_q, limit),
                    ).fetchall()
            except sqlite3.OperationalError:
                rows = []

        if not rows:
            like = f"%{q}%"
            if context_id:
                rows = conn.execute(
                    """
                    SELECT l.context_id, l.line_no, l.text, c.source, c.label
                    FROM context_lines l
                    JOIN contexts c ON c.id = l.context_id
                    WHERE l.context_id = ? AND l.text LIKE ?
                    ORDER BY l.line_no
                    LIMIT ?
                    """,
                    (context_id, like, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT l.context_id, l.line_no, l.text, c.source, c.label
                    FROM context_lines l
                    JOIN contexts c ON c.id = l.context_id
                    WHERE l.text LIKE ?
                    ORDER BY c.created_at DESC, l.line_no
                    LIMIT ?
                    """,
                    (like, limit),
                ).fetchall()

    if not rows:
        scope = f"`{context_id}`" if context_id else "all indexed outputs"
        return {"output": f"No matches for `{q}` in {scope}."}

    formatted = [
        f"[{r['context_id']} L{r['line_no']} ({r['source']})] {str(r['text'])[:300]}"
        for r in rows
    ]
    return {"output": f"Found {len(rows)} match(es) for `{q}`:\n" + "\n".join(formatted)}


def read_context_lines(
    project_root: str,
    context_id: str,
    start_line: int = 1,
    end_line: int = 80,
) -> dict[str, Any]:
    """Read an exact 1-based line range from an indexed output (capped at 200 lines)."""
    cid = (context_id or "").strip()
    if not cid:
        return {"output": "Provide a valid `context_id`."}
    start = max(1, int(start_line or 1))
    end = max(start, min(int(end_line or start + 79), start + 199))

    with closing(_connect(project_root)) as conn:
        meta = conn.execute(
            "SELECT source, label, total_lines, total_chars FROM contexts WHERE id = ?",
            (cid,),
        ).fetchone()
        if not meta:
            return {"output": f"Context `{cid}` not found."}
        rows = conn.execute(
            "SELECT line_no, text FROM context_lines WHERE context_id = ? AND line_no BETWEEN ? AND ? ORDER BY line_no",
            (cid, start, end),
        ).fetchall()

    body = "\n".join(f"{r['line_no']}: {r['text']}" for r in rows)
    header = (
        f"[{cid}] {meta['source']} ({meta['label']}) — "
        f"showing lines {start}-{min(end, meta['total_lines'])} of {meta['total_lines']}"
    )
    return {"output": f"{header}\n{body}"}


def list_contexts(project_root: str, limit: int = 15) -> dict[str, Any]:
    """List recently indexed tool outputs in the SQLite FTS5 cache."""
    limit = max(1, min(int(limit or 15), MAX_STORED_CONTEXTS))
    with closing(_connect(project_root)) as conn:
        rows = conn.execute(
            "SELECT id, source, label, total_lines, total_chars FROM contexts ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    if not rows:
        return {"output": "No indexed outputs in context cache yet."}
    lines = [
        f"- `{r['id']}` | {r['source']} | {r['total_lines']} lines | {r['total_chars']:,} chars | {r['label']}"
        for r in rows
    ]
    return {"output": "Indexed outputs:\n" + "\n".join(lines)}


def get_context_stats(project_root: str) -> dict[str, Any]:
    """Return aggregate Context Mode savings stats and recent indexed entries."""
    with closing(_connect(project_root)) as conn:
        agg = conn.execute(
            "SELECT COUNT(*) AS count, COALESCE(SUM(total_lines), 0) AS total_lines, COALESCE(SUM(total_chars), 0) AS total_chars FROM contexts"
        ).fetchone()
        recent = conn.execute(
            "SELECT id, source, label, total_lines, total_chars FROM contexts ORDER BY created_at DESC LIMIT 10"
        ).fetchall()

    count = int(agg["count"] or 0)
    total_chars = int(agg["total_chars"] or 0)
    # Each compacted output replaces raw text with a ~2,000-char preview on average
    saved_chars = max(0, total_chars - count * 2000) if count else 0
    saved_tokens = round(saved_chars / 3.5)
    return {
        "count": count,
        "total_lines": int(agg["total_lines"] or 0),
        "total_chars": total_chars,
        "saved_chars": saved_chars,
        "saved_tokens_est": saved_tokens,
        "recent": [
            {
                "id": r["id"],
                "source": r["source"],
                "label": r["label"],
                "total_lines": r["total_lines"],
                "total_chars": r["total_chars"],
            }
            for r in recent
        ],
    }
