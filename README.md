# Local Antigravity IDE

**All offline. No cloud. No fake benchmarks. Just truth.**

A standalone, **100% local desktop AI coding IDE** powered exclusively by [Ollama](https://github.com/ollama/ollama) — featuring dual-AI pair modes (including Harness² auto-learning), an automatic PC `.gguf` / `.safetensors` model folder scanner, SQLite FTS5 BM25 Context Mode, persistent Brain memory, live code diffs, safety controls, voice I/O, and **32 built-in agent tools**.

![Local Antigravity IDE Overview](docs/overview.png)

---

## Features

- **100% Offline Desktop App** — Lightweight Python Starlette + Uvicorn backend with a native Edge/Chrome `--app=` window (no browser clutter, no cloud login, `$0/month`).
- **Dual-AI Pair Modes (6 Modes)** — Load a Primary AI + optional Second AI:
  1. `Review` — AI #1 writes code, AI #2 audits it.
  2. `Teamwork` — AI #1 delegates sub-tasks to AI #2.
  3. `Parallel` — Run both models side by side on the same prompt.
  4. `Only AI #1` / `Only AI #2` — Instant single-model runs.
  5. `Harness²` — Distills lessons into `.ultron_lessons/` for future runs.
- **Automatic PC Model Folder Scanner (NEW)** — Scans `Downloads`, `Downloads\ollama_imports`, `import_models`, `models`, and any custom folder picked with the `📂` button for `.gguf` and `.safetensors` files ≥ 100 MB (skips `.part` / `.crdownload` / `.tmp`). Select any unimported `.gguf` inside **Discovered on PC** to auto-generate a `Modelfile` and run `ollama create` in the background.
- **SQLite FTS5 Context Mode** — Large tool outputs are indexed into a local SQLite FTS5 database with BM25 search so models pull only the exact lines they need instead of overflowing context windows.
- **Persistent Brain Memory** — Separate **Project Brain** (`.agents/brain.md`) and **Global Brain** (`~/.local_antigravity_ide/brain.md`) injected into local chats.
- **Safety Controls & Live Diffs** — `Ask Commands`, `Auto Safe Tests`, and `Auto Non-Installers`, plus automatic diff banners with one-click **View Diff / Revert / Keep**.
- **Multimodal & Voice** — Type `@file` mentions, `/` quick commands, `Ctrl-V` paste screenshots to local vision models, plus built-in **Mic** dictation and **Test Voice** read-aloud.

| Auto Model Discovery | Live Diff Banner |
| :---: | :---: |
| ![Auto Model Discovery](docs/model_autodiscover.png) | ![Live Diff Banner](docs/diff_banner.png) |

---

## Quick Start (4 Steps)

1. **Install prerequisites:**
   - [Python 3.10+](https://www.python.org/)
   - [Ollama](https://github.com/ollama/ollama) (with at least one local model pulled, e.g. `ollama pull qwen3-coder:30b` or any model you like)
2. **Install Python packages (only 3!):**
   ```bash
   pip install -r requirements.txt
   ```
3. **Launch the IDE:**
   - Windows: double-click **`open_local_ide.bat`**
   - Or CLI: `python -m local_ide.server` *(add `--no-window --port 8765` to serve HTTP only)*
4. **Start coding offline:**
   - Click **Add Folder** to pick your project.
   - Click **`📂`** next to Refresh to scan extra `.gguf` folders.
   - Choose your Primary AI (and optional Second AI), keep safety on **Ask Commands** while testing, and prompt!

> **Privacy note:** Your local state, chats, and personal `brain.md` stay strictly in `~/.local_antigravity_ide/` on your own machine and are ignored by `.gitignore`. Never commit your personal `brain.md` or `.env`.

---

## All 32 Built-In Tools

| Category | Count | Tools |
| --- | :---: | --- |
| **Core Coding & Files** | 8 | `list_files`, `list_dir`, `read_file`, `write_file`, `edit_file`, `search_code`, `diff_files`, `watch_file` |
| **Dev Workflow** | 5 | `run_command`, `git_ops`, `sql_query`, `http_request`, `update_brain` |
| **Research & Vision** | 4 | `web_search`, `fetch_url`, `inspect_image`, `inspect_video` |
| **FTS5 Context & Sleep** | 4 | `search_context`, `read_context_lines`, `list_contexts`, `sleep_cycle` |
| **Creative · 3D · Voice · Colab** | 11 | `code_any_shape`, `just_add_z`, `dust_sand3d`, `blender_scenario`, `reference_to_game`, `qwen_image_colab`, `trellis_colab`, `kukkiri`, `voicestudio`, `design_skills`, `open_skydive` |

*(Optional creative/3D/voice tools look for upstream clones inside `integrations/` — clone only the ones you want from their official GitHub repos below.)*

---

## Open-Source Credits

Huge thank you to every open-source builder who made projects like this possible offline for free — go star their repos!

- [ollama/ollama](https://github.com/ollama/ollama) — Local LLM hosting on consumer hardware
- [scenario-labs/blender-plugin](https://github.com/scenario-labs/blender-plugin) — Blender plugin workflow integration
- [dyfcalid/code-any-shape](https://github.com/dyfcalid/code-any-shape) — Code-driven 3D shape generation in Python
- [googlecolab/colab-mcp](https://github.com/googlecolab/colab-mcp) — Bridge local workflows to Google Colab GPUs
- [Sandflow-ai/sand3d](https://github.com/Sandflow-ai/sand3d) — Editable procedural 3D programs in Python
- [Sandflow-ai/comfyui-dust](https://github.com/Sandflow-ai/comfyui-dust) — Procedural 3D node workflows for ComfyUI
- [lurkar/just-add-z](https://github.com/lurkar/just-add-z) — 3D rigging, motion & animation tooling
- [VAST-AI-Research/SkinTokens](https://github.com/VAST-AI-Research/SkinTokens) — Automated bone skinning & rigging weights
- [treehog2/kukkiri](https://github.com/treehog2/kukkiri) — Local image & mosaic restoration
- [ThinkFlowLab/openSkydive](https://github.com/ThinkFlowLab/openSkydive) — OpenSkydive simulation integration
- [QwenLM/Qwen-Image-2.1](https://github.com/QwenLM/Qwen-Image-2.1) — Open image generation & editing model
- [huggingface/diffusers](https://github.com/huggingface/diffusers) — Open diffusion pipelines ecosystem
- [Comfy-Org/ComfyUI](https://github.com/Comfy-Org/ComfyUI) — Node-based local image/3D pipeline engine
- [gokayfem/reference-to-game](https://github.com/gokayfem/reference-to-game) — Reference images to playable game prototypes
- [google-labs-code/stitch-skills](https://github.com/google-labs-code/stitch-skills) — Structured UI & design-system agent skills
- [debpalash/VoiceStudio](https://github.com/debpalash/VoiceStudio) — Local voice generation tooling

---

## License

MIT License — see [LICENSE](LICENSE). Third-party integrations linked above keep their own respective licenses.
