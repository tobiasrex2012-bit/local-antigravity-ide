"""Starlette backend & standalone Windows desktop app launcher for Local Antigravity IDE."""

import argparse
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .agent import OLLAMA_BASE, run_agent_stream
from .tools import GLOBAL_BRAIN_FILE, list_tree, load_brains, project_brain_path, safe_path, tool_run_command, write_brain_file

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
WORKSPACE_DEFAULT = str(BASE_DIR.parent)
APP_STATE_DIR = Path.home() / ".local_antigravity_ide"
STATE_FILE = APP_STATE_DIR / "state.json"

ACTIVE_CANCEL: threading.Event | None = None
ACTIVE_LOCK = threading.Lock()
PENDING_APPROVALS: dict[str, tuple[threading.Event, dict[str, Any]]] = {}


def load_state() -> dict[str, Any]:
    """Load persisted project folders, model scan dirs, and UI state from ~/.local_antigravity_ide/state.json."""
    APP_STATE_DIR.mkdir(parents=True, exist_ok=True)
    default_projects = [WORKSPACE_DEFAULT] if os.path.isdir(WORKSPACE_DEFAULT) else [os.getcwd()]
    default_model_dirs = [
        p for p in [
            str(Path.home() / "Downloads" / "ollama_imports"),
            str(Path.home() / "Downloads"),
            os.path.join(WORKSPACE_DEFAULT, "import_models"),
            os.path.join(WORKSPACE_DEFAULT, "models"),
        ] if os.path.isdir(p)
    ]
    if not STATE_FILE.is_file():
        state = {"projects": default_projects, "active_project": default_projects[0], "model_dirs": default_model_dirs, "ui": {}}
        save_state(state)
        return state
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        projs = [p for p in (data.get("projects") or []) if os.path.isdir(p)] or default_projects
        active = data.get("active_project") if data.get("active_project") in projs else projs[0]
        raw_mdirs = data.get("model_dirs") if isinstance(data.get("model_dirs"), list) else []
        merged_mdirs = []
        for p in raw_mdirs + default_model_dirs:
            ap = os.path.abspath(os.path.expanduser(p))
            if os.path.isdir(ap) and ap not in merged_mdirs:
                merged_mdirs.append(ap)
        ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
        return {"projects": projs, "active_project": active, "model_dirs": merged_mdirs, "ui": ui}
    except Exception:
        return {"projects": default_projects, "active_project": default_projects[0], "model_dirs": default_model_dirs, "ui": {}}


def save_state(state: dict[str, Any]) -> None:
    """Persist project list and active project folder."""
    APP_STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _ollama_get(path: str) -> dict[str, Any]:
    req = urllib.request.Request(f"{OLLAMA_BASE}{path}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=8) as resp:
        return json.loads(resp.read().decode("utf-8"))


def ensure_ollama_running() -> bool:
    """Verify Ollama daemon is reachable, attempting to launch `ollama serve` if needed."""
    try:
        _ollama_get("/api/tags")
        return True
    except Exception:
        pass
    try:
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.Popen(
            ["ollama", "serve"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation,
        )
        for _ in range(20):
            time.sleep(0.4)
            try:
                _ollama_get("/api/tags")
                return True
            except Exception:
                continue
    except Exception:
        pass
    return False


async def api_index(_request: Request) -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


def _slug_model_name(stem: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9._-]+", "-", stem.strip().lower()).strip("-._")
    return s[:64] or "local-gguf-model"


def _extract_quant(fname: str) -> str:
    m = re.search(r"(IQ[0-9]_[A-Z0-9_]+|Q[0-9]_[A-Z0-9_]+|FP16|BF16|F16|F32|MXFP4)", fname, flags=re.I)
    return m.group(1).upper() if m else ""


def scan_local_model_files(dirs: list[str], installed_names: set[str] | None = None, max_depth: int = 3) -> list[dict[str, Any]]:
    """Auto-discover local .gguf / .safetensors / .bin AI model files (>=100 MB) across PC folders."""
    installed_low = {n.lower() for n in (installed_names or set())}
    found: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    skip_dirs = {"node_modules", ".git", "__pycache__", "AppData", "Windows", "venv", ".venv"}
    exts = {".gguf", ".safetensors", ".bin"}

    for root_dir in dirs:
        if not root_dir or not os.path.isdir(root_dir):
            continue
        root_abs = os.path.abspath(root_dir)
        base_depth = root_abs.rstrip(os.sep).count(os.sep)
        for cur, subdirs, files in os.walk(root_abs):
            depth = cur.rstrip(os.sep).count(os.sep) - base_depth
            if depth >= max_depth:
                subdirs[:] = []
            else:
                subdirs[:] = [d for d in subdirs if d not in skip_dirs and not d.startswith(".")]
            for fn in files:
                low = fn.lower()
                if low.endswith((".part", ".crdownload", ".tmp")):
                    continue
                ext = os.path.splitext(low)[1]
                if ext not in exts:
                    continue
                full = os.path.abspath(os.path.join(cur, fn))
                if full in seen_paths:
                    continue
                try:
                    sz = os.path.getsize(full)
                except OSError:
                    continue
                if sz < 100 * 1024 * 1024:  # Skip tiny metadata/vocab bins
                    continue
                seen_paths.add(full)
                stem = os.path.splitext(fn)[0]
                slug = _slug_model_name(stem)
                in_ollama = any(slug in n or n.startswith(slug + ":") for n in installed_low)
                found.append({
                    "name": fn,
                    "suggested_tag": slug,
                    "path": full,
                    "folder": cur,
                    "ext": ext,
                    "size_gb": round(sz / (1024 ** 3), 2),
                    "quant": _extract_quant(fn),
                    "can_import_ollama": (ext == ".gguf"),
                    "in_ollama": in_ollama,
                })
    found.sort(key=lambda x: (x["in_ollama"], -x["size_gb"], x["name"].lower()))
    return found


async def api_models(_request: Request) -> JSONResponse:
    """Return local Ollama models, VRAM usage, AND auto-discovered PC model files."""
    state = load_state()
    model_dirs = state.get("model_dirs", [])
    try:
        tags = _ollama_get("/api/tags").get("models", [])
        ps = _ollama_get("/api/ps").get("models", [])
        loaded_names = {m.get("name"): round((m.get("size_vram") or m.get("size") or 0) / (1024 ** 3), 1) for m in ps}
        models = []
        for m in tags:
            name = m.get("name", "")
            details = m.get("details") or {}
            models.append({
                "name": name,
                "size_gb": round((m.get("size") or 0) / (1024 ** 3), 1),
                "quant": details.get("quantization_level") or "",
                "family": details.get("family") or "",
                "loaded_vram_gb": loaded_names.get(name, 0),
            })
        discovered = await asyncio.to_thread(scan_local_model_files, model_dirs, {m["name"] for m in models})
        return JSONResponse({
            "ok": True,
            "models": models,
            "loaded": loaded_names,
            "model_dirs": model_dirs,
            "discovered": discovered,
        })
    except Exception as exc:
        discovered = await asyncio.to_thread(scan_local_model_files, model_dirs, set())
        return JSONResponse({
            "ok": False,
            "error": str(exc),
            "models": [],
            "loaded": {},
            "model_dirs": model_dirs,
            "discovered": discovered,
        }, status_code=200)


async def api_models_scan(_request: Request) -> JSONResponse:
    """Explicitly rescan all configured PC model folders for .gguf / .safetensors / .bin files."""
    state = load_state()
    model_dirs = state.get("model_dirs", [])
    installed: set[str] = set()
    try:
        installed = {m.get("name", "") for m in _ollama_get("/api/tags").get("models", [])}
    except Exception:
        pass
    discovered = await asyncio.to_thread(scan_local_model_files, model_dirs, installed)
    return JSONResponse({"ok": True, "model_dirs": model_dirs, "discovered": discovered})


async def api_models_dirs_pick(_request: Request) -> JSONResponse:
    """Open native Windows folder picker to add a custom AI models folder to auto-scan."""
    py_code = (
        "import tkinter as tk; from tkinter import filedialog; "
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); "
        "p = filedialog.askdirectory(title='Select Folder Containing Local AI Models (.gguf)'); "
        "print(p or '')"
    )
    proc = await asyncio.to_thread(
        subprocess.run, [sys.executable, "-c", py_code], capture_output=True, text=True, timeout=120
    )
    chosen = (proc.stdout or "").strip()
    if not chosen or not os.path.isdir(chosen):
        return JSONResponse({"ok": False, "cancelled": True, **load_state()})
    folder = os.path.abspath(chosen)
    state = load_state()
    mdirs = state.setdefault("model_dirs", [])
    if folder not in mdirs:
        mdirs.append(folder)
        save_state(state)
    return JSONResponse({"ok": True, "added": folder, "model_dirs": mdirs})


async def api_models_import_gguf(request: Request) -> JSONResponse:
    """Register a discovered local .gguf file straight into Ollama via generated Modelfile."""
    body = await request.json()
    fpath = os.path.abspath((body.get("path") or "").strip())
    if not os.path.isfile(fpath) or not fpath.lower().endswith(".gguf"):
        return JSONResponse({"ok": False, "error": f"Valid .gguf file not found: {fpath}"}, status_code=400)
    tag = _slug_model_name(body.get("name") or Path(fpath).stem)
    modelfile_dir = APP_STATE_DIR / "modelfiles"
    modelfile_dir.mkdir(parents=True, exist_ok=True)
    mf_path = modelfile_dir / f"{tag}.Modelfile"
    mf_path.write_text(f'FROM "{fpath}"\nPARAMETER num_ctx 32768\n', encoding="utf-8")
    proc = await asyncio.to_thread(
        subprocess.run,
        ["ollama", "create", tag, "-f", str(mf_path)],
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        return JSONResponse({"ok": False, "error": (proc.stderr or proc.stdout)[-400:]}, status_code=500)
    return JSONResponse({"ok": True, "model": tag, "modelfile": str(mf_path)})


async def api_unload_models(_request: Request) -> JSONResponse:
    """Unload all active models from Ollama VRAM."""
    try:
        ps = _ollama_get("/api/ps").get("models", [])
        unloaded = []
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for m in ps:
            name = m.get("name")
            if not name:
                continue
            req = urllib.request.Request(
                f"{OLLAMA_BASE}/api/generate",
                data=json.dumps({"model": name, "prompt": "", "keep_alive": 0}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with opener.open(req, timeout=20):
                unloaded.append(name)
        return JSONResponse({"ok": True, "unloaded": unloaded})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


async def api_projects(_request: Request) -> JSONResponse:
    return JSONResponse(load_state())


async def api_projects_add(request: Request) -> JSONResponse:
    body = await request.json()
    folder = os.path.abspath(os.path.expanduser((body.get("path") or "").strip()))
    if not os.path.isdir(folder):
        return JSONResponse({"ok": False, "error": f"Folder not found: {folder}"}, status_code=400)
    state = load_state()
    if folder not in state["projects"]:
        state["projects"].append(folder)
    state["active_project"] = folder
    save_state(state)
    return JSONResponse({"ok": True, **state})


async def api_projects_pick(_request: Request) -> JSONResponse:
    """Open a native Windows folder chooser dialog so users can add any project folder."""
    py_code = (
        "import tkinter as tk; from tkinter import filedialog; "
        "r = tk.Tk(); r.withdraw(); r.attributes('-topmost', True); "
        "p = filedialog.askdirectory(title='Select Project Folder'); "
        "print(p or '')"
    )
    proc = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", py_code],
        capture_output=True,
        text=True,
        timeout=120,
    )
    chosen = (proc.stdout or "").strip()
    if not chosen or not os.path.isdir(chosen):
        return JSONResponse({"ok": False, "cancelled": True, **load_state()})
    folder = os.path.abspath(chosen)
    state = load_state()
    if folder not in state["projects"]:
        state["projects"].append(folder)
    state["active_project"] = folder
    save_state(state)
    return JSONResponse({"ok": True, **state})


async def api_projects_select(request: Request) -> JSONResponse:
    body = await request.json()
    folder = os.path.abspath((body.get("path") or "").strip())
    state = load_state()
    if not os.path.isdir(folder):
        return JSONResponse({"ok": False, "error": "Folder does not exist."}, status_code=400)
    if folder not in state["projects"]:
        state["projects"].append(folder)
    state["active_project"] = folder
    save_state(state)
    return JSONResponse({"ok": True, **state})


async def api_tree(request: Request) -> JSONResponse:
    state = load_state()
    root = request.query_params.get("project") or state["active_project"]
    items = list_tree(root, max_depth=4, max_entries=500)
    return JSONResponse({"ok": True, "root": root, "items": items})


async def api_get_file(request: Request) -> JSONResponse:
    state = load_state()
    rel = request.query_params.get("path") or ""
    try:
        fpath = safe_path(state["active_project"], rel)
        if not os.path.isfile(fpath):
            return JSONResponse({"ok": False, "error": "Not a file"}, status_code=404)
        if os.path.getsize(fpath) > 2_000_000:
            return JSONResponse({"ok": False, "error": "File > 2MB (binary/too large to edit in IDE)"}, status_code=400)
        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        return JSONResponse({"ok": True, "path": rel, "content": content})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_save_file(request: Request) -> JSONResponse:
    state = load_state()
    body = await request.json()
    rel = body.get("path") or ""
    content = body.get("content", "")
    try:
        fpath = safe_path(state["active_project"], rel)
        os.makedirs(os.path.dirname(fpath), exist_ok=True)
        with open(fpath, "w", encoding="utf-8") as f:
            f.write(content)
        return JSONResponse({"ok": True, "path": rel})
    except Exception as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)


async def api_revert_file(request: Request) -> JSONResponse:
    """Restore a file's previous content after an AI edit."""
    return await api_save_file(request)


def _chats_dir() -> Path:
    d = APP_STATE_DIR / "chats"
    d.mkdir(parents=True, exist_ok=True)
    return d


async def api_chats(request: Request) -> JSONResponse:
    """List saved chats (newest first)."""
    project = request.query_params.get("project")
    items = []
    for p in _chats_dir().glob("*.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if project and data.get("project") != project:
                continue
            items.append({
                "id": data.get("id", p.stem),
                "title": data.get("title", "Untitled Chat"),
                "project": data.get("project", ""),
                "updated": data.get("updated", p.stat().st_mtime),
                "history": data.get("history", []),
                "ui_turns": data.get("ui_turns", []),
            })
        except Exception:
            continue
    items.sort(key=lambda x: x.get("updated", 0), reverse=True)
    return JSONResponse({"ok": True, "chats": items[:40]})


def _compact_history(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip large base64 images before saving chat JSON to disk."""
    cleaned = []
    for msg in history or []:
        item = dict(msg)
        if "images" in item:
            item.pop("images", None)
        cleaned.append(item)
    return cleaned


async def api_chats_save(request: Request) -> JSONResponse:
    body = await request.json()
    cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(body.get("id") or ""))
    if not cid:
        return JSONResponse({"ok": False, "error": "Invalid chat id"}, status_code=400)
    record = {
        "id": cid,
        "title": str(body.get("title") or "New Chat")[:80],
        "project": str(body.get("project") or ""),
        "model": str(body.get("model") or ""),
        "updated": time.time(),
        "history": _compact_history(body.get("history") or []),
        "ui_turns": body.get("ui_turns") or [],
    }
    (_chats_dir() / f"{cid}.json").write_text(json.dumps(record), encoding="utf-8")
    return JSONResponse({"ok": True, "id": cid})


async def api_brain_get(_request: Request) -> JSONResponse:
    """Return global and project brain.md contents and paths."""
    state = load_state()
    proj = state["active_project"]
    g_text, p_text = load_brains(proj, max_chars=24000)
    return JSONResponse({
        "ok": True,
        "global_path": GLOBAL_BRAIN_FILE,
        "project_path": project_brain_path(proj),
        "global_content": g_text,
        "project_content": p_text,
    })


async def api_brain_save(request: Request) -> JSONResponse:
    """Save global or project brain.md."""
    state = load_state()
    body = await request.json()
    scope = "global" if body.get("scope") == "global" else "project"
    target = write_brain_file(state["active_project"], scope, body.get("content") or "", mode="replace")
    return JSONResponse({"ok": True, "path": target})


async def api_context_stats(_request: Request) -> JSONResponse:
    """Return aggregate SQLite FTS5 Context Mode savings and recent indexed outputs."""
    from .context_mode import get_context_stats

    state = load_state()
    return JSONResponse(get_context_stats(state["active_project"]))


async def api_state_ui(request: Request) -> JSONResponse:
    """Persist last chat ID, selected model, and open tabs across restarts."""
    state = load_state()
    body = await request.json()
    ui = dict(state.get("ui") or {})
    for key in ("last_chat_id", "selected_model", "selected_model_2", "pair_mode", "selected_think", "confirm_policy", "open_tabs", "active_tab"):
        if key in body:
            ui[key] = body[key]
    state["ui"] = ui
    save_state(state)
    return JSONResponse({"ok": True, "ui": ui})


async def api_chats_delete(request: Request) -> JSONResponse:
    body = await request.json()
    cid = re.sub(r"[^a-zA-Z0-9_-]", "", str(body.get("id") or ""))
    fp = _chats_dir() / f"{cid}.json"
    if cid and fp.is_file():
        fp.unlink()
    return JSONResponse({"ok": True})


async def api_terminal(request: Request) -> JSONResponse:
    state = load_state()
    body = await request.json()
    cmd = (body.get("command") or "").strip()
    if not cmd:
        return JSONResponse({"ok": False, "error": "Empty command"}, status_code=400)
    res = await asyncio.to_thread(tool_run_command, state["active_project"], {"command": cmd, "timeout": 120})
    return JSONResponse({"ok": True, **res})


async def api_chat_stop(_request: Request) -> JSONResponse:
    with ACTIVE_LOCK:
        if ACTIVE_CANCEL is not None:
            ACTIVE_CANCEL.set()
        for evt, box in PENDING_APPROVALS.values():
            box["approved"] = False
            evt.set()
        PENDING_APPROVALS.clear()
    return JSONResponse({"ok": True})


async def api_chat_approve(request: Request) -> JSONResponse:
    """Resolve a pending tool/command confirmation request from the UI."""
    body = await request.json()
    aid = str(body.get("approval_id") or "").strip()
    approved = bool(body.get("approved", False))
    with ACTIVE_LOCK:
        entry = PENDING_APPROVALS.pop(aid, None)
    if not entry:
        return JSONResponse({"ok": False, "error": "Approval request expired or not found."}, status_code=404)
    evt, box = entry
    box["approved"] = approved
    evt.set()
    return JSONResponse({"ok": True, "approved": approved})


def _register_approval(meta: dict[str, Any]) -> tuple[threading.Event, dict[str, Any]]:
    evt = threading.Event()
    box: dict[str, Any] = {"approved": False, **meta}
    with ACTIVE_LOCK:
        PENDING_APPROVALS[meta["id"]] = (evt, box)
    return evt, box


async def api_chat_stream(request: Request) -> StreamingResponse:
    global ACTIVE_CANCEL
    body = await request.json()
    state = load_state()
    project_root = state["active_project"]
    model = (body.get("model") or "").strip()
    model2 = (body.get("model2") or "").strip()
    raw_think2 = body.get("think2", False)
    think2: bool | str = raw_think2 if isinstance(raw_think2, (bool, str)) else bool(raw_think2)
    num_predict2 = max(512, min(16384, int(body.get("num_predict2", 4096))))
    pair_mode = str(body.get("pair_mode") or "review").strip().lower()
    if pair_mode not in ("review", "parallel", "harness2", "team", "ai1", "ai2"):
        pair_mode = "review"
    if pair_mode == "ai2" and not model2:
        return JSONResponse({"ok": False, "error": "Select AI #2 first to talk to AI #2."}, status_code=400)
    history = body.get("history") or []
    mode = body.get("mode") or "agent"
    raw_think = body.get("think", False)
    think: bool | str = raw_think if isinstance(raw_think, (bool, str)) else bool(raw_think)
    deep_think = bool(body.get("deep_think", False))
    confirm_policy = str(body.get("confirm_policy") or "ask").strip().lower()
    if confirm_policy not in ("ask", "safe_tests", "auto_all"):
        confirm_policy = "ask"
    num_ctx = int(body.get("num_ctx", 32768))
    num_predict = max(512, min(32768, int(body.get("num_predict", 8192))))

    if not model:
        return JSONResponse({"ok": False, "error": "Select a local model first."}, status_code=400)

    cancel_evt = threading.Event()
    with ACTIVE_LOCK:
        if ACTIVE_CANCEL is not None:
            ACTIVE_CANCEL.set()
        for evt, box in PENDING_APPROVALS.values():
            box["approved"] = False
            evt.set()
        PENDING_APPROVALS.clear()
        ACTIVE_CANCEL = cancel_evt

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    def worker() -> None:
        try:
            if pair_mode == "parallel" and model2:
                from .agent import run_parallel_pair_stream
                for ev in run_parallel_pair_stream(
                    model1=model,
                    model2=model2,
                    history=history,
                    project_root=project_root,
                    think1=think,
                    think2=think2,
                    num_ctx=min(num_ctx, 16384),
                    num_predict1=num_predict,
                    num_predict2=num_predict2,
                    cancel_evt=cancel_evt,
                ):
                    loop.call_soon_threadsafe(queue.put_nowait, f"data: {json.dumps(ev)}\n\n")
                return

            active_model = model2 if pair_mode == "ai2" else model
            active_think = think2 if pair_mode == "ai2" else think
            active_num_predict = num_predict2 if pair_mode == "ai2" else num_predict
            active_model2 = "" if pair_mode in ("ai1", "ai2") else model2

            final_history = history
            for ev in run_agent_stream(
                model=active_model,
                history=history,
                project_root=project_root,
                mode=mode,
                think=active_think,
                num_ctx=num_ctx,
                num_predict=active_num_predict,
                deep_think=deep_think,
                harness2_lessons=(pair_mode in ("harness2", "team")),
                model2=active_model2,
                think2=think2,
                num_predict2=num_predict2,
                team_mode=(pair_mode == "team"),
                confirm_policy=confirm_policy,
                request_approval_fn=_register_approval,
                cancel_evt=cancel_evt,
            ):
                if ev.get("type") == "done" and ev.get("history"):
                    final_history = ev["history"]
                loop.call_soon_threadsafe(queue.put_nowait, f"data: {json.dumps(ev)}\n\n")

            if model2 and pair_mode not in ("team", "ai1", "ai2") and not cancel_evt.is_set():
                from .agent import run_second_opinion_stream
                for ev2 in run_second_opinion_stream(
                    model=model2,
                    history=final_history,
                    project_root=project_root,
                    think=think2,
                    num_ctx=num_ctx,
                    num_predict=num_predict2,
                    cancel_evt=cancel_evt,
                ):
                    loop.call_soon_threadsafe(queue.put_nowait, f"data: {json.dumps(ev2)}\n\n")
        except Exception as exc:
            err = {"type": "error", "message": str(exc)}
            loop.call_soon_threadsafe(queue.put_nowait, f"data: {json.dumps(err)}\n\n")
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=worker, daemon=True).start()

    async def event_gen():
        while True:
            item = await queue.get()
            if item is None:
                break
            yield item

    return StreamingResponse(event_gen(), media_type="text/event-stream")


app = Starlette(
    routes=[
        Route("/", api_index, methods=["GET"]),
        Route("/api/models", api_models, methods=["GET"]),
        Route("/api/models/scan", api_models_scan, methods=["GET"]),
        Route("/api/models/dirs/pick", api_models_dirs_pick, methods=["POST"]),
        Route("/api/models/import-gguf", api_models_import_gguf, methods=["POST"]),
        Route("/api/models/unload", api_unload_models, methods=["POST"]),
        Route("/api/projects", api_projects, methods=["GET"]),
        Route("/api/projects/add", api_projects_add, methods=["POST"]),
        Route("/api/projects/pick", api_projects_pick, methods=["POST"]),
        Route("/api/projects/select", api_projects_select, methods=["POST"]),
        Route("/api/tree", api_tree, methods=["GET"]),
        Route("/api/file", api_get_file, methods=["GET"]),
        Route("/api/file", api_save_file, methods=["POST"]),
        Route("/api/file/revert", api_revert_file, methods=["POST"]),
        Route("/api/chats", api_chats, methods=["GET"]),
        Route("/api/chats/save", api_chats_save, methods=["POST"]),
        Route("/api/chats/delete", api_chats_delete, methods=["POST"]),
        Route("/api/brain", api_brain_get, methods=["GET"]),
        Route("/api/brain", api_brain_save, methods=["POST"]),
        Route("/api/context-stats", api_context_stats, methods=["GET"]),
        Route("/api/state/ui", api_state_ui, methods=["POST"]),
        Route("/api/terminal", api_terminal, methods=["POST"]),
        Route("/api/chat/stream", api_chat_stream, methods=["POST"]),
        Route("/api/chat/approve", api_chat_approve, methods=["POST"]),
        Route("/api/chat/stop", api_chat_stop, methods=["POST"]),
        Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]
)


def pick_port(preferred: int = 8765) -> int:
    """Use preferred port if free, otherwise ask OS for an open loopback port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex(("127.0.0.1", preferred)) != 0:
            return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def find_app_browser() -> str | None:
    """Locate Edge or Chrome executable for standalone `--app=` desktop window mode."""
    candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    return next((p for p in candidates if os.path.isfile(p)), None)


def launch_desktop_window(url: str) -> subprocess.Popen | None:
    """Open Local Antigravity IDE inside a dedicated frameless app window."""
    exe = find_app_browser()
    if not exe:
        return None
    profile_dir = str(APP_STATE_DIR / "AppProfile")
    os.makedirs(profile_dir, exist_ok=True)
    return subprocess.Popen([
        exe,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--window-size=1540,940",
        "--no-first-run",
        "--no-default-browser-check",
    ])


def ensure_stdio_streams() -> None:
    """Redirect None stdio streams (pythonw.exe) to server.log so uvicorn/prints never fail."""
    APP_STATE_DIR.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        log_file = open(APP_STATE_DIR / "server.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file


def main() -> None:
    ensure_stdio_streams()
    parser = argparse.ArgumentParser(description="Local Antigravity IDE (100% local Ollama models)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-window", action="store_true", help="Serve HTTP only without opening desktop app window")
    args = parser.parse_args()

    ensure_ollama_running()
    port = pick_port(args.port)
    url = f"http://127.0.0.1:{port}/"
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", use_colors=False, log_config=None)
    server = uvicorn.Server(config)

    if not args.no_window:
        def open_when_ready() -> None:
            for _ in range(40):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    if s.connect_ex(("127.0.0.1", port)) == 0:
                        break
                time.sleep(0.15)
            t0 = time.time()
            proc = launch_desktop_window(url)
            if proc is not None:
                proc.wait()
                if (time.time() - t0) > 4.0:
                    server.should_exit = True

        threading.Thread(target=open_when_ready, daemon=True).start()

    print(f"[Local Antigravity IDE] Running at {url}")
    server.run()


if __name__ == "__main__":
    main()
