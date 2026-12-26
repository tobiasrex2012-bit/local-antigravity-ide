"""Harness2-inspired persistent lesson store (Propose -> Probe -> Compose -> Save Verified Rule)."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any

LESSONS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".ultron_lessons")
MAX_LESSONS_PER_DOMAIN = 40


def _paths(domain: str) -> tuple[str, str]:
    safe_dom = re.sub(r"[^a-zA-Z0-9_-]", "_", (domain or "general").strip().lower())
    os.makedirs(LESSONS_DIR, exist_ok=True)
    return (
        os.path.join(LESSONS_DIR, f"{safe_dom}_lessons.json"),
        os.path.join(LESSONS_DIR, f"{safe_dom}_lessons.md"),
    )


def load_lessons(domain: str, limit: int = 10) -> list[dict[str, Any]]:
    """Return top verified lessons for a domain sorted by hits and recency."""
    json_path, _ = _paths(domain)
    if not os.path.isfile(json_path):
        return []
    try:
        items = json.loads(open(json_path, "r", encoding="utf-8").read())
        if not isinstance(items, list):
            return []
        items.sort(key=lambda x: (int(x.get("hits", 1)), float(x.get("updated_at", 0))), reverse=True)
        return items[:limit]
    except Exception:
        return []


def format_lessons_block(domain: str, limit: int = 10) -> str:
    """Format verified lessons into a compact prompt block."""
    lessons = load_lessons(domain, limit=limit)
    if not lessons:
        return ""
    lines = ["VERIFIED LESSONS FROM PAST FAILURES (APPLY AUTOMATICALLY):"]
    for item in lessons:
        rule = str(item.get("rule") or "").strip()
        if rule:
            lines.append(f"- {rule}")
    return "\n".join(lines) if len(lines) > 1 else ""


def _write_domain_files(domain: str, items: list[dict[str, Any]]) -> None:
    json_path, md_path = _paths(domain)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(items, f, indent=2)
    md_lines = [f"# Verified Lessons ({domain})", ""]
    for it in items:
        hits = it.get("hits", 1)
        src = it.get("source") or "unknown"
        md_lines.append(f"- **[x{hits} | {src}]** {it.get('rule', '')}")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines) + "\n")


def record_lesson(domain: str, rule: str, error_sig: str = "", source: str = "") -> dict[str, Any]:
    """Store or reinforce a concise verified rule, keeping the lesson library compact."""
    cleaned = re.sub(r"\s+", " ", (rule or "").strip()).lstrip("-*0123456789. ").strip()
    if len(cleaned) < 12:
        raise ValueError("Lesson rule too short to record.")
    cleaned = cleaned[:260]

    json_path, _ = _paths(domain)
    items: list[dict[str, Any]] = []
    if os.path.isfile(json_path):
        try:
            loaded = json.loads(open(json_path, "r", encoding="utf-8").read())
            if isinstance(loaded, list):
                items = loaded
        except Exception:
            items = []

    norm_new = re.sub(r"[^a-z0-9]+", " ", cleaned.lower()).strip()
    now = time.time()
    for it in items:
        norm_old = re.sub(r"[^a-z0-9]+", " ", str(it.get("rule") or "").lower()).strip()
        if norm_old == norm_new or (len(norm_new) > 25 and (norm_new in norm_old or norm_old in norm_new)):
            it["hits"] = int(it.get("hits", 1)) + 1
            it["updated_at"] = now
            if len(cleaned) > len(str(it.get("rule") or "")):
                it["rule"] = cleaned
            _write_domain_files(domain, items)
            return it

    entry = {
        "rule": cleaned,
        "error_sig": (error_sig or "")[:180],
        "source": source or "auto",
        "hits": 1,
        "updated_at": now,
    }
    items.append(entry)
    items.sort(key=lambda x: (int(x.get("hits", 1)), float(x.get("updated_at", 0))), reverse=True)
    items = items[:MAX_LESSONS_PER_DOMAIN]
    _write_domain_files(domain, items)
    return entry


def distill_lesson_with_model(
    ollama_url: str,
    model: str,
    domain: str,
    failure_trace: str,
    fix_summary: str,
    source: str = "",
    keep_alive: str = "5m",
    timeout: int = 90,
) -> str | None:
    """Ask a local model to distill a failure + verified fix into 1 concise reusable rule."""
    prompt = (
        f"Domain: {domain}\n"
        f"Failure before fix:\n{(failure_trace or '')[-1200:]}\n\n"
        f"Verified fix/outcome:\n{(fix_summary or '')[-800:]}\n\n"
        "Write ONE concise, concrete engineering rule (1 sentence, under 35 words) so an AI avoids this exact error next time. "
        "Output ONLY the rule sentence with no intro or markdown."
    )
    rule_text = ""
    try:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
            "keep_alive": keep_alive,
            "options": {"temperature": 0.1, "num_predict": 100},
        }
        req = urllib.request.Request(
            f"{ollama_url.rstrip('/')}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        rule_text = ((data.get("message") or {}).get("content") or "").strip().splitlines()[0].strip()
    except Exception:
        pass

    if len(rule_text) < 15:
        first_err = " ".join((failure_trace or "").strip().splitlines()[-2:])[:160]
        if first_err:
            rule_text = f"Avoid error '{first_err}' by verifying types, imports, and API compatibility before returning code."
    if len(rule_text) >= 15:
        record_lesson(domain, rule_text, error_sig=failure_trace[:160], source=source or model)
        return rule_text
    return None
