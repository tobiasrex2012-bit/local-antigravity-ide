"""Streaming local Ollama agent loop with native tool-calling + fallback XML tool parser."""

import json
import os
import queue
import re
import threading
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable, Generator

from .context_mode import maybe_compact_result
from .tools import OLLAMA_TOOL_SCHEMAS, TOOL_DISPATCH, load_brains

OLLAMA_BASE = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
TOOL_CALL_RE = re.compile(r"<tool_call>\s*(\{[\s\S]*?\})\s*</tool_call>", re.IGNORECASE)


def build_system_prompt(project_root: str, mode: str, use_native_tools: bool, deep_think: bool = False) -> str:
    """Build system instructions tailored to Ask or Agent mode in the active workspace."""
    global_brain, project_brain = load_brains(project_root)
    memory_block = ""
    if global_brain:
        memory_block += f"\n<global_brain>\n{global_brain}\n</global_brain>\n"
    if project_brain:
        memory_block += f"\n<project_brain>\n{project_brain}\n</project_brain>\n"
    try:
        import lesson_store
        lessons_txt = lesson_store.format_lessons_block("coding", limit=8)
        if lessons_txt:
            memory_block += f"\n<verified_lessons>\n{lessons_txt}\n</verified_lessons>\n"
    except Exception:
        pass

    base = (
        f"You are Local Antigravity IDE, an expert autonomous AI coding assistant running locally.\n"
        f"Active project folder: {os.path.abspath(project_root)}\n"
        f"{memory_block}"
    )
    deep_hint = (
        "\n- Deep Reasoning Mode: carefully double-check all assumptions, types, edge cases, file paths, and logic step-by-step before outputting final code."
        if deep_think
        else ""
    )
    if mode != "agent":
        return base + "Answer concisely and clearly. Format code blocks cleanly with filenames." + deep_hint
    tool_hint = (
        "Use the provided tools (`list_files`, `list_dir`, `read_file`, `diff_files`, `watch_file`, `search_code`, `edit_file`, `write_file`, `run_command`, `git_ops`, `sql_query`, `update_brain`, `search_context`, `read_context_lines`, `list_contexts`, `web_search`, `fetch_url`, `http_request`, `inspect_video`, `inspect_image`, `design_skills`, `reference_to_game`, `qwen_image_colab`, `trellis_colab`, `dust_sand3d`, `open_skydive`, `sleep_cycle`, `code_any_shape`, `just_add_z`, `blender_scenario`, `voicestudio`, `kukkiri`) "
        "to inspect/diff/watch files, check sizes/git state, query SQLite DBs, search/call APIs, watch/hear videos, inspect images, load design skills, build 3D/game/Colab assets, make edits, execute commands, and persist long-term memory."
        if use_native_tools
        else "To invoke a tool, emit ONLY `<tool_call>{\"name\": \"...\", \"arguments\": {...}}</tool_call>`.\n"
        "Available tools: list_files(path, depth), list_dir(path, sort_by, max_entries), read_file(path, start_line, end_line), "
        "diff_files(path_a, path_b, context_lines), watch_file(path, timeout_sec, poll_ms), edit_file(path, target, replacement), "
        "write_file(path, content), search_code(pattern, path), run_command(command, timeout), git_ops(action, path, message), "
        "sql_query(db_path, query, max_rows), update_brain(content, scope, mode), search_context(query, context_id, limit), read_context_lines(context_id, start_line, end_line), list_contexts(limit), web_search(query, max_results), "
        "fetch_url(url, max_chars), http_request(url, method, headers, body, timeout), inspect_video(video_or_url, prompt, frames, quality), "
        "inspect_image(path, prompt, quality), design_skills(skill), reference_to_game(action, case_dir, ...), "
        "qwen_image_colab(mode, prompt, ...), trellis_colab(image_path, output_glb, ...), dust_sand3d(mode, script_path), open_skydive(), sleep_cycle(mode, model, dry_run), code_any_shape(mode, ...), just_add_z(), blender_scenario(mode, script_path), voicestudio(action), kukkiri(mode, ...)."
    )
    return (
        base
        + f"{tool_hint}\n"
        + "Rules:\n"
        + "- Inspect files before editing so `edit_file` target strings match verbatim.\n"
        + "- When a tool returns `[CONTEXT MODE] Output indexed ... -> id=...`, do NOT rerun the command just to see more — call `search_context(context_id, query)` or `read_context_lines(context_id, start_line, end_line)` to pull only the lines you need.\n"
        + "- For ANY website, landing page, or UI task: call `design_skills(skill=\"award-web-craft\")` first (and `taste-design` / `design-md` as needed) to apply editorial typography, hairline ledgers, pre-decoded scroll choreography, interactive 3D/theme-morphing, and zero generic rounded SaaS cards.\n"
        + "- Keep each `write_file` call under ~120 lines; for larger HTML/CSS/JS files, write the initial skeleton first and add sections with `write_file(..., append=true)` or `edit_file` so tool-call JSON never truncates.\n"
        + "- After changing code, run a syntax check or test via `run_command` to verify.\n"
        + "- Save important user preferences, hardware facts, or project architecture to `update_brain` when learned.\n"
        + "- Never leave a task half-done; summarize exact file paths and command results when done."
        + deep_hint
    )


def _normalize_think(think: bool | str) -> bool | str:
    """Normalize UI think setting into Ollama's bool or reasoning-level string."""
    if isinstance(think, bool):
        return think
    val = str(think or "").strip().lower()
    if val in ("", "false", "0", "off", "none"):
        return False
    if val in ("true", "1", "on"):
        return True
    if val in ("low", "medium", "high", "xhigh", "max"):
        return val
    return False


def _stream_ollama_turn(
    model: str,
    messages: list[dict[str, Any]],
    think: bool | str,
    num_ctx: int,
    num_predict: int,
    use_tools: bool,
    cancel_evt: threading.Event,
    extra_tools: list[dict[str, Any]] | None = None,
) -> Generator[tuple[str, Any], None, dict[str, Any]]:
    """Stream one Ollama /api/chat turn, yielding ('thought'|'token', delta) and returning final message."""
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "think": _normalize_think(think),
        "options": {"temperature": 0.25, "num_ctx": num_ctx, "num_predict": num_predict},
    }
    if use_tools:
        payload["tools"] = OLLAMA_TOOL_SCHEMAS + (extra_tools or [])

    req = urllib.request.Request(
        f"{OLLAMA_BASE}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    content_parts: list[str] = []
    thought_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []

    with opener.open(req, timeout=600) as resp:
        for raw_line in resp:
            if cancel_evt.is_set():
                break
            if not raw_line.strip():
                continue
            chunk = json.loads(raw_line.decode("utf-8"))
            msg = chunk.get("message") or {}
            th = msg.get("thinking") or ""
            if th:
                thought_parts.append(th)
                yield ("thought", th)
            tok = msg.get("content") or ""
            if tok:
                content_parts.append(tok)
                yield ("token", tok)
            if msg.get("tool_calls"):
                tool_calls.extend(msg["tool_calls"])
            if chunk.get("done"):
                break

    return {
        "role": "assistant",
        "content": "".join(content_parts),
        "thinking": "".join(thought_parts),
        "tool_calls": tool_calls,
    }


def _parse_fallback_tool_calls(text: str) -> list[dict[str, Any]]:
    """Extract <tool_call>{...}</tool_call> blocks when a model lacks native Ollama tool schema support."""
    parsed: list[dict[str, Any]] = []
    for m in TOOL_CALL_RE.finditer(text or ""):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and obj.get("name") in TOOL_DISPATCH:
                parsed.append({"function": {"name": obj["name"], "arguments": obj.get("arguments") or {}}})
        except json.JSONDecodeError:
            continue
    return parsed


DANGEROUS_CMD_RE = re.compile(
    r"\b(msiexec|winget|choco|scoop|pip|pip3|npm|pnpm|yarn|npx|bun|cargo|curl|wget|"
    r"invoke-webrequest|iwr|irm|start-process|reg|schtasks|sc|net\s+user|del|erase|rmdir|"
    r"format|diskpart|rundll32|regsvr32|mshta|certutil|bitsadmin)\b|"
    r"\.(?:msi|exe|bat|cmd|ps1|vbs|lnk)\b|https?://|\|\s*(?:iex|sh|bash|powershell)",
    re.IGNORECASE,
)
SAFE_READONLY_CMD_RE = re.compile(
    r"^(?:python(?:\.exe)?\s+-m\s+(?:py_compile|pytest|unittest)\b|"
    r"node(?:\.exe)?\s+--check\b|git\s+(?:status|diff|log)\b|dir\b|ls\b)",
    re.IGNORECASE,
)


def classify_tool_risk(name: str, args: dict[str, Any], policy: str) -> tuple[bool, bool, str]:
    """Return (needs_approval, is_dangerous, summary_reason) for a workspace tool call."""
    if name == "run_command":
        cmd = str(args.get("command") or "").strip()
        is_danger = bool(DANGEROUS_CMD_RE.search(cmd))
        if is_danger:
            return True, True, "Installer, package download, network, or system-level command"
        if policy == "auto_all":
            return False, False, ""
        if policy == "safe_tests" and SAFE_READONLY_CMD_RE.match(cmd) and not any(x in cmd for x in (";", "&&", "||", ">", "|", "$(")):
            return False, False, ""
        return True, False, "Shell command execution requires your confirmation"

    if name == "git_ops" and str(args.get("action") or "").strip().lower() == "commit" and policy != "auto_all":
        return True, False, f"Git commit requires your confirmation ({args.get('message', '')[:60]})"

    if name == "http_request" and str(args.get("method") or "GET").strip().upper() not in ("GET", "HEAD") and policy == "ask":
        return True, False, f"HTTP {str(args.get('method')).upper()} request to {args.get('url', '')}"

    if name == "sql_query" and policy == "ask":
        q = str(args.get("query") or "").strip().upper()
        if not q.startswith(("SELECT", "PRAGMA", "EXPLAIN", "WITH")):
            return True, False, f"Mutating SQLite query on {args.get('db_path', '')}"

    if name in ("write_file", "edit_file") and policy == "ask":
        p = str(args.get("path") or "").lower()
        if p.endswith((".bat", ".cmd", ".ps1", ".vbs", ".reg")):
            return True, True, f"Executable script modification ({p})"
    return False, False, ""


def _execute_tool(project_root: str, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Run one workspace tool safely and return (payload_dict, is_error)."""
    handler = TOOL_DISPATCH.get(name)
    if not handler:
        return {"output": f"Unknown tool: {name}"}, True
    try:
        res = handler(project_root, args)
        res = maybe_compact_result(project_root, name, args, res)
        return res, bool(res.get("exit_code", 0) != 0 and name == "run_command" and False)
    except Exception as exc:
        return {"output": f"Tool error ({name}): {exc}"}, True


DELEGATE_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": "delegate_to_ai2",
        "description": "Assign a coding/file-editing subtask to AI #2 so both AIs split the work in parallel or sequence.",
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "Clear coding instructions for AI #2."},
                "target_file": {"type": "string", "description": "Optional file path AI #2 should inspect or edit."},
            },
            "required": ["task"],
        },
    },
}


def _run_ai2_subtask(
    model2: str,
    task: str,
    target_file: str,
    project_root: str,
    think2: bool | str,
    num_ctx: int,
    num_predict2: int,
    cancel: threading.Event,
) -> Generator[dict[str, Any], None, str]:
    """Run AI #2 as a coding worker with read/edit/write/search tools on the workspace."""
    yield {"type": "second_start", "model": model2, "mode": "team"}
    yield {"type": "second_token", "delta": f"**Assigned task:** {task}" + (f" (`{target_file}`)" if target_file else "") + "\n\n"}
    sys2 = (
        f"You are AI #2 ({model2}), collaborating with AI #1 in `{os.path.abspath(project_root)}`. "
        "Complete ONLY your assigned coding subtask cleanly using `read_file`, `edit_file`, `write_file`, `search_code`, or `list_files`. "
        "Do NOT modify unrelated files. Summarize what you changed concisely."
    )
    user_p = f"Task from AI #1:\n{task}" + (f"\nTarget file: `{target_file}`" if target_file else "")
    msgs2: list[dict[str, Any]] = [{"role": "system", "content": sys2}, {"role": "user", "content": user_p}]
    safe_tools = [t for t in OLLAMA_TOOL_SCHEMAS if t["function"]["name"] != "run_command"]
    active_think = _normalize_think(think2)
    final_summary = ""

    for _s in range(6):
        if cancel.is_set():
            return "Cancelled."
        gen = _stream_ollama_turn(model2, msgs2, active_think, min(num_ctx, 32768), num_predict2, True, cancel, extra_tools=[])
        # Override tools with safe file-only tools inside payload by passing use_tools=True? Let's filter execution below.
        fmsg: dict[str, Any] = {}
        try:
            while True:
                try:
                    kind, payload = next(gen)
                    if kind == "token":
                        final_summary += payload
                        yield {"type": "second_token", "delta": payload}
                except StopIteration as st:
                    fmsg = st.value or {}
                    break
        except Exception as exc:
            yield {"type": "second_token", "delta": f"\n*(AI #2 error: {exc})*"}
            return f"AI #2 error: {exc}"

        tcalls = fmsg.get("tool_calls") or []
        msgs2.append({"role": "assistant", "content": fmsg.get("content") or "", **({"tool_calls": tcalls} if tcalls else {})})
        if not tcalls:
            return (fmsg.get("content") or final_summary or "Done.").strip()
        for c in tcalls:
            fn = c.get("function") or {}
            tn = fn.get("name", "")
            ra = fn.get("arguments") or {}
            if isinstance(ra, str):
                try:
                    ra = json.loads(ra)
                except json.JSONDecodeError:
                    ra = {}
            if tn == "run_command":
                res = {"output": "AI #2 cannot execute shell commands directly; AI #1 handles command verification."}
                is_err = True
            else:
                yield {"type": "tool_start", "name": f"AI2:{tn}", "args": ra}
                res, is_err = _execute_tool(project_root, tn, ra)
                yield {
                    "type": "tool_end",
                    "name": f"AI2:{tn}",
                    "output": res.get("output", ""),
                    "diff": res.get("diff", ""),
                    "before_content": res.get("before_content"),
                    "file_changed": res.get("file_changed", ""),
                    "is_error": is_err,
                }
            msgs2.append({"role": "tool", "content": res.get("output", "")})
    return (final_summary or "Subtask completed.").strip()


def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate token count conservatively (~3.5 chars/token + per-message overhead)."""
    chars = 0
    for m in messages:
        chars += len(str(m.get("content") or ""))
        chars += len(str(m.get("thinking") or ""))
        if m.get("tool_calls"):
            chars += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    return int(chars / 3.5) + len(messages) * 6


def _compact_history_if_needed(
    msgs: list[dict[str, Any]],
    num_ctx: int,
    reserve: int = 4096,
) -> tuple[list[dict[str, Any]], dict[str, int] | None]:
    """Compact older middle turns when estimated tokens approach num_ctx."""
    before = _estimate_tokens(msgs)
    budget = max(2048, num_ctx - max(2048, reserve))
    if before <= budget or len(msgs) <= 4:
        return msgs, None

    sys_msg = msgs[0]
    cut = max(2, len(msgs) - 8)
    while cut > 1 and msgs[cut].get("role") == "tool":
        cut -= 1
    if cut <= 1:
        return msgs, None

    dropped = msgs[1:cut]
    bullets: list[str] = []
    for m in dropped:
        role = m.get("role", "user")
        txt = re.sub(r"\s+", " ", str(m.get("content") or "")).strip()
        if not txt:
            continue
        if len(txt) > 160:
            txt = txt[:160] + "..."
        bullets.append(f"- {role}: {txt}")
    summary_text = (
        f"[Auto-trimmed {len(dropped)} older messages to keep context under {num_ctx} tokens]\n"
        + "\n".join(bullets[-12:])
    )
    compacted = [sys_msg, {"role": "user", "content": summary_text}, *msgs[cut:]]
    # If still above budget (e.g., huge tool outputs), trim tool outputs in tail except last 2 messages
    if _estimate_tokens(compacted) > budget:
        for i in range(2, max(2, len(compacted) - 2)):
            c = str(compacted[i].get("content") or "")
            if compacted[i].get("role") == "tool" and len(c) > 1500:
                compacted[i] = {**compacted[i], "content": c[:1200] + "\n...[trimmed]..."}
    after = _estimate_tokens(compacted)
    return compacted, {"before": before, "after": after, "dropped": len(dropped)}


def run_agent_stream(
    model: str,
    history: list[dict[str, Any]],
    project_root: str,
    mode: str = "agent",
    think: bool | str = False,
    num_ctx: int = 32768,
    num_predict: int = 8192,
    deep_think: bool = False,
    harness2_lessons: bool = False,
    model2: str = "",
    think2: bool | str = False,
    num_predict2: int = 4096,
    team_mode: bool = False,
    confirm_policy: str = "ask",
    request_approval_fn: Callable[[dict[str, Any]], tuple[threading.Event, dict[str, Any]]] | None = None,
    max_steps: int = 16,
    cancel_evt: threading.Event | None = None,
) -> Generator[dict[str, Any], None, None]:
    """Run streaming Ask or Agent loop yielding structured UI events for SSE."""
    cancel = cancel_evt or threading.Event()
    use_native_tools = mode == "agent"
    active_think = _normalize_think(think)
    deep_mode = bool(deep_think) or str(active_think).lower() in ("high", "xhigh", "max")
    sys_text = build_system_prompt(project_root, mode, use_native_tools, deep_think=deep_mode)
    if team_mode and model2 and mode == "agent":
        sys_text += (
            f"\n- TEAMWORK MODE: You have a partner model AI #2 (`{model2}`). "
            "Use `delegate_to_ai2(task, target_file)` to assign concrete file edits or helper coding tasks to AI #2 while you coordinate, edit other files, and run verification."
        )
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": sys_text},
        *history,
    ]
    reserve_tok = max(3072, min(6144, num_predict))
    msgs, trim_info = _compact_history_if_needed(msgs, num_ctx, reserve=reserve_tok)
    if trim_info:
        yield {"type": "context_trimmed", **trim_info}
    yield {"type": "context_usage", "used": _estimate_tokens(msgs), "limit": num_ctx}
    steps = max_steps if mode == "agent" else 1
    failures: list[str] = []
    recovered = False

    for _step in range(steps):
        if cancel.is_set():
            yield {"type": "error", "message": "Stopped by user."}
            return
        if _step > 0:
            msgs, step_trim = _compact_history_if_needed(msgs, num_ctx, reserve=reserve_tok)
            if step_trim:
                yield {"type": "context_trimmed", **step_trim}
            yield {"type": "context_usage", "used": _estimate_tokens(msgs), "limit": num_ctx}

        final_msg: dict[str, Any] = {}
        turn_ok = False
        for _retry in range(4):
            extra = [DELEGATE_TOOL_SCHEMA] if (team_mode and model2 and use_native_tools) else None
            gen = _stream_ollama_turn(model, msgs, active_think, num_ctx, num_predict, use_native_tools, cancel, extra_tools=extra)
            try:
                while True:
                    try:
                        ev_kind, payload = next(gen)
                        yield {"type": ev_kind, "delta": payload}
                    except StopIteration as stop:
                        final_msg = stop.value or {}
                        turn_ok = True
                        break
                if turn_ok:
                    break
            except urllib.error.HTTPError as err:
                err_body = err.read().decode("utf-8", errors="replace")
                err_low = err_body.lower()
                if err.code == 400 and use_native_tools and "does not support tools" in err_low:
                    use_native_tools = False
                    msgs[0] = {"role": "system", "content": build_system_prompt(project_root, mode, False, deep_think=deep_mode)}
                    continue
                if "invalid think value" in err_low or "unexpected reasoning effort" in err_low:
                    if active_think in ("xhigh", "max"):
                        active_think = "high"
                    elif isinstance(active_think, str):
                        active_think = True
                    else:
                        active_think = False
                    continue
                if err.code == 400 and "does not support thinking" in err_low and active_think is not False:
                    active_think = False
                    continue
                if err.code == 500 and ("invalid tool call arguments" in err_low or "unexpected end of json input" in err_low):
                    num_predict = min(16384, max(num_predict * 2, 8192))
                    msgs.append({
                        "role": "user",
                        "content": (
                            "Your previous tool call JSON was truncated mid-output. "
                            "Keep each `write_file` call under ~100 lines and use `write_file(..., append=true)` or `edit_file` for remaining parts."
                        ),
                    })
                    continue
                yield {"type": "error", "message": f"Ollama HTTP {err.code}: {err_body or err.reason}"}
                return
            except Exception as exc:
                yield {"type": "error", "message": f"Ollama error: {exc}"}
                return

        if not turn_ok:
            yield {"type": "error", "message": "Ollama failed after compatibility retries."}
            return

        if cancel.is_set():
            yield {"type": "error", "message": "Stopped by user."}
            return

        tcalls = final_msg.get("tool_calls") or []
        used_fallback = False
        if not tcalls and mode == "agent":
            tcalls = _parse_fallback_tool_calls(final_msg.get("content") or "")
            used_fallback = bool(tcalls)

        assistant_entry: dict[str, Any] = {"role": "assistant", "content": final_msg.get("content") or ""}
        if final_msg.get("tool_calls"):
            assistant_entry["tool_calls"] = final_msg["tool_calls"]
        msgs.append(assistant_entry)

        if not tcalls or mode != "agent":
            if harness2_lessons and failures and recovered:
                try:
                    import lesson_store
                    rule = lesson_store.distill_lesson_with_model(
                        OLLAMA_BASE, model, "coding", failures[-1], f"Resolved inside Local IDE ({mode}).", source=model
                    )
                    if rule:
                        yield {"type": "lesson_saved", "rule": rule}
                except Exception:
                    pass
            yield {"type": "context_usage", "used": _estimate_tokens(msgs), "limit": num_ctx}
            yield {"type": "done", "history": msgs[1:]}
            return

        for call in tcalls:
            fn = call.get("function") or {}
            tname = fn.get("name", "")
            raw_args = fn.get("arguments") or {}
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    raw_args = {}

            if tname == "delegate_to_ai2" and model2:
                sub_gen = _run_ai2_subtask(
                    model2=model2,
                    task=str(raw_args.get("task") or ""),
                    target_file=str(raw_args.get("target_file") or ""),
                    project_root=project_root,
                    think2=think2,
                    num_ctx=num_ctx,
                    num_predict2=num_predict2,
                    cancel=cancel,
                )
                sub_out = ""
                try:
                    while True:
                        yield next(sub_gen)
                except StopIteration as st:
                    sub_out = st.value or "Done."
                if used_fallback:
                    msgs.append({"role": "user", "content": f"Tool `delegate_to_ai2` result:\n{sub_out}"})
                else:
                    msgs.append({"role": "tool", "content": sub_out})
                continue

            needs_ask, is_danger, risk_reason = classify_tool_risk(tname, raw_args, confirm_policy)
            if needs_ask and request_approval_fn is not None:
                aid = uuid.uuid4().hex[:10]
                wait_evt, decision_box = request_approval_fn({"id": aid, "tool": tname, "args": raw_args})
                yield {
                    "type": "approval_needed",
                    "approval_id": aid,
                    "tool": tname,
                    "args": raw_args,
                    "command": str(raw_args.get("command") or ""),
                    "danger": is_danger,
                    "reason": risk_reason,
                }
                while not wait_evt.is_set():
                    if cancel.is_set():
                        decision_box["approved"] = False
                        break
                    wait_evt.wait(timeout=0.2)

                if cancel.is_set():
                    yield {"type": "error", "message": "Stopped by user."}
                    return
                if not decision_box.get("approved"):
                    deny_msg = (
                        f"REJECTED BY USER: The user blocked `{tname}` ({raw_args.get('command') or raw_args.get('path')}). "
                        f"Do NOT retry this command or install anything without asking first."
                    )
                    yield {
                        "type": "tool_end",
                        "name": tname,
                        "output": deny_msg,
                        "is_error": True,
                    }
                    if used_fallback:
                        msgs.append({"role": "user", "content": f"Tool `{tname}` result:\n{deny_msg}"})
                    else:
                        msgs.append({"role": "tool", "content": deny_msg})
                    continue

            yield {"type": "tool_start", "name": tname, "args": raw_args}
            res, is_err = _execute_tool(project_root, tname, raw_args)
            ec = res.get("exit_code")
            if is_err or (ec is not None and ec != 0):
                failures.append(f"{tname}: {res.get('output', '')[-800:]}")
            elif tname == "run_command" and ec == 0 and failures:
                recovered = True
            yield {
                "type": "tool_end",
                "name": tname,
                "output": res.get("output", ""),
                "diff": res.get("diff", ""),
                "before_content": res.get("before_content"),
                "file_changed": res.get("file_changed", ""),
                "terminal_cmd": res.get("terminal_cmd", ""),
                "terminal_out": res.get("terminal_out", ""),
                "exit_code": res.get("exit_code"),
                "brain_updated": res.get("brain_updated", ""),
                "is_error": is_err,
            }

            if used_fallback:
                msgs.append({"role": "user", "content": f"Tool `{tname}` result:\n{res.get('output', '')}"})
            else:
                msgs.append({"role": "tool", "content": res.get("output", "")})

    yield {"type": "context_usage", "used": _estimate_tokens(msgs), "limit": num_ctx}
    yield {"type": "done", "history": msgs[1:]}


def run_second_opinion_stream(
    model: str,
    history: list[dict[str, Any]],
    project_root: str,
    think: bool | str = False,
    num_ctx: int = 32768,
    num_predict: int = 8192,
    cancel_evt: threading.Event | None = None,
) -> Generator[dict[str, Any], None, None]:
    """Stream a concise second-AI review/complement using the selected 2nd model (allows RAM/GPU spill)."""
    cancel = cancel_evt or threading.Event()
    if cancel.is_set() or not model:
        return
    last_user = next((m.get("content", "") for m in reversed(history) if m.get("role") == "user"), "")
    last_ans = next((m.get("content", "") for m in reversed(history) if m.get("role") == "assistant"), "")
    msgs = [
        {
            "role": "system",
            "content": (
                f"You are AI #2 ({model}) reviewing AI #1's response in {os.path.abspath(project_root)}. "
                "Briefly point out any bugs, missing edge cases, or better improvements—or confirm if solid. Keep it concise."
            ),
        },
        {"role": "user", "content": f"User request:\n{last_user[-3000:]}\n\nAI #1 response:\n{last_ans[-4000:]}"},
    ]
    yield {"type": "second_start", "model": model}
    active_think = _normalize_think(think)
    for _retry in range(3):
        gen = _stream_ollama_turn(model, msgs, active_think, num_ctx, num_predict, False, cancel)
        try:
            while True:
                try:
                    ev_kind, payload = next(gen)
                    if ev_kind == "token":
                        yield {"type": "second_token", "delta": payload}
                except StopIteration:
                    return
        except urllib.error.HTTPError as err:
            err_low = err.read().decode("utf-8", errors="replace").lower()
            if "invalid think value" in err_low or "unexpected reasoning effort" in err_low:
                active_think = "high" if active_think in ("xhigh", "max") else (True if isinstance(active_think, str) else False)
                continue
            if err.code == 400 and "does not support thinking" in err_low and active_think is not False:
                active_think = False
                continue
            yield {"type": "second_token", "delta": f"\n*(AI #2 error: Ollama HTTP {err.code})*"}
            return
        except Exception as exc:
            yield {"type": "second_token", "delta": f"\n*(AI #2 error: {exc})*"}
            return


def run_parallel_pair_stream(
    model1: str,
    model2: str,
    history: list[dict[str, Any]],
    project_root: str,
    think1: bool | str = False,
    think2: bool | str = False,
    num_ctx: int = 16384,
    num_predict1: int = 4096,
    num_predict2: int = 4096,
    cancel_evt: threading.Event | None = None,
) -> Generator[dict[str, Any], None, None]:
    """Stream AI #1 and AI #2 concurrently at the exact same second side-by-side."""
    cancel = cancel_evt or threading.Event()
    sys_msg = {"role": "system", "content": build_system_prompt(project_root, "ask", False, deep_think=False)}
    msgs = [sys_msg, *history]
    ev_q: queue.Queue[dict[str, Any] | None] = queue.Queue()
    ans1_parts: list[str] = []

    yield {"type": "second_start", "model": model2, "mode": "parallel"}

    def worker(slot: int, mdl: str, raw_th: bool | str, npred: int) -> None:
        active_think = _normalize_think(raw_th)
        try:
            for _retry in range(3):
                gen = _stream_ollama_turn(mdl, msgs, active_think, num_ctx, npred, False, cancel)
                try:
                    while True:
                        try:
                            ev_kind, payload = next(gen)
                            if slot == 1:
                                if ev_kind == "token":
                                    ans1_parts.append(payload)
                                ev_q.put({"type": ev_kind, "delta": payload})
                            else:
                                if ev_kind == "token":
                                    ev_q.put({"type": "second_token", "delta": payload})
                        except StopIteration:
                            return
                except urllib.error.HTTPError as err:
                    err_low = err.read().decode("utf-8", errors="replace").lower()
                    if "invalid think value" in err_low or "unexpected reasoning effort" in err_low:
                        active_think = "high" if active_think in ("xhigh", "max") else (True if isinstance(active_think, str) else False)
                        continue
                    if err.code == 400 and "does not support thinking" in err_low and active_think is not False:
                        active_think = False
                        continue
                    err_ev = {"type": "error" if slot == 1 else "second_token", "message" if slot == 1 else "delta": f"Ollama HTTP {err.code}"}
                    ev_q.put(err_ev)
                    return
                except Exception as exc:
                    err_ev = {"type": "error" if slot == 1 else "second_token", "message" if slot == 1 else "delta": f"Error: {exc}"}
                    ev_q.put(err_ev)
                    return
        finally:
            ev_q.put(None)

    t1 = threading.Thread(target=worker, args=(1, model1, think1, num_predict1), daemon=True)
    t2 = threading.Thread(target=worker, args=(2, model2, think2, num_predict2), daemon=True)
    t1.start()
    t2.start()

    done_slots = 0
    while done_slots < 2:
        item = ev_q.get()
        if item is None:
            done_slots += 1
            continue
        yield item

    new_hist = [*history, {"role": "assistant", "content": "".join(ans1_parts)}]
    yield {"type": "done", "history": new_hist}
