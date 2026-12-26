"""Option A: Practical Wake -> Sleep -> Dream Consolidation Cycle for Local Qwen.

Inspired by Google Research's 'Language Models Need Sleep':
  1. Wake Intake: Collects brain notes, existing verified lessons, and recent project architecture.
  2. Dream Phase: Prompts local Ollama (qwen3.5:122b / qwen4) to cross-pollinate existing
     lessons into synthetic edge-case coding & web-design rules.
  3. Sleep Phase: Distills & saves verified rules into lesson_store.py (auto-injected into
     local_ide/agent.py) and logs a human-readable journal in .ultron_lessons/sleep_journal.md.

Usage:
    python sleep_consolidate.py [--model qwen3.5:122b] [--dry-run]
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import urllib.request
from typing import Any

import lesson_store

ROOT = os.path.dirname(os.path.abspath(__file__))
OLLAMA_URL = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/") + "/api/chat"
JOURNAL_PATH = os.path.join(lesson_store.LESSONS_DIR, "sleep_journal.md")


def _collect_wake_memory(project_root: str = ROOT) -> dict[str, Any]:
    """Gather recent brain files and existing coding lessons."""
    lessons = lesson_store.load_lessons("coding", limit=20)
    brain_texts: list[str] = []
    for candidate in [
        os.path.join(project_root, ".local_ide_brain.md"),
        os.path.join(os.path.expanduser("~"), ".local_ide_global_brain.md"),
    ]:
        if os.path.isfile(candidate):
            try:
                with open(candidate, "r", encoding="utf-8", errors="replace") as f:
                    brain_texts.append(f.read()[:3000])
            except OSError:
                pass
    return {
        "lessons": [it.get("rule", "") for it in lessons if it.get("rule")],
        "brain": "\n---\n".join(brain_texts),
    }


def _dream_with_ollama(model: str, wake: dict[str, Any]) -> list[str]:
    """Generate synthetic cross-domain engineering & web-design rules via local Ollama."""
    lessons_txt = "\n".join(f"- {r}" for r in wake["lessons"][:15]) or "(none yet)"
    prompt = (
        "You are running a SLEEP & DREAM consolidation cycle for Local Antigravity IDE.\n"
        "Combine the existing verified rules and workspace notes below into 3 brand-new, "
        "concrete, non-duplicate engineering, 3D-Blender, or web-design rules that prevent "
        "subtle bugs (e.g. combining Three.js/CSS 360° math, tool-call chunking, or Sand3D/Colab safety).\n"
        "Return ONLY a JSON array of 3 concise strings (each 40-220 chars).\n\n"
        f"EXISTING LESSONS:\n{lessons_txt}\n\n"
        f"WORKSPACE NOTES:\n{wake['brain'][:2500] or '(none)'}"
    )
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "options": {"temperature": 0.45, "num_ctx": 8192, "num_predict": 512},
    }
    req = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=240) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    raw = ((data.get("message") or {}).get("content") or "").strip()
    start = raw.find("[")
    end = raw.rfind("]")
    if start != -1 and end > start:
        parsed = json.loads(raw[start : end + 1])
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if isinstance(x, str) and len(str(x).strip()) >= 16][:5]
    return []


def run_sleep_cycle(model: str = "qwen3.5:122b", dry_run: bool = False, project_root: str = ROOT) -> dict[str, Any]:
    """Execute one Wake -> Dream -> Sleep consolidation pass."""
    wake = _collect_wake_memory(project_root)
    if dry_run:
        dreamed = [
            "Before serving Three.js/GLB scenes locally, verify assets return HTTP 200 and run node --check on app.js.",
        ]
    else:
        dreamed = _dream_with_ollama(model, wake)

    saved: list[str] = []
    if not dry_run:
        for rule in dreamed:
            try:
                lesson_store.record_lesson("coding", rule, source=f"sleep-dream:{model}")
                saved.append(rule)
            except Exception:
                pass

    os.makedirs(lesson_store.LESSONS_DIR, exist_ok=True)
    ts = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    entry_lines = [
        f"## Sleep Cycle — {ts} (`{model}`{' [dry-run]' if dry_run else ''})",
        f"- Wake lessons reviewed: {len(wake['lessons'])}",
        f"- Dreamed & consolidated ({len(saved if not dry_run else dreamed)}):",
    ]
    for r in (saved if not dry_run else dreamed):
        entry_lines.append(f"  - {r}")
    entry_lines.append("")
    if not dry_run:
        with open(JOURNAL_PATH, "a", encoding="utf-8") as f:
            f.write("\n".join(entry_lines) + "\n")

    return {
        "model": model,
        "dry_run": dry_run,
        "wake_lessons_count": len(wake["lessons"]),
        "dreamed_rules": saved if not dry_run else dreamed,
        "journal_path": JOURNAL_PATH,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Run Wake -> Sleep -> Dream consolidation for Local Qwen.")
    ap.add_argument("--model", default="qwen3.5:122b")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    res = run_sleep_cycle(model=args.model, dry_run=args.dry_run)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
