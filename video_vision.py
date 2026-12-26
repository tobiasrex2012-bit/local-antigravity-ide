"""Optimized Video-to-Vision Analyzer for Qwen3-VL / Qwen3.8-Flash-Next.

Extracts evenly-spaced keyframes via ffmpeg (resized to max 480px wide,
stitched into 4x2 contact-sheet grids) + optional Whisper audio transcript,
and queries huihui_ai/qwen3-vl-abliterated:8b (or :30b via --quality).

Usage:
    python video_vision.py <video_or_url> [prompt] [--frames 16] [--quality]
"""

from __future__ import annotations

import argparse
import base64
import glob
import json
import os
import subprocess
import tempfile
import urllib.request

from PIL import Image, ImageDraw

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_MODEL = "huihui_ai/qwen3-vl-abliterated:8b"
QUALITY_MODEL = "huihui_ai/qwen3-vl-abliterated:30b"


def get_duration(video_path: str) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", video_path],
        capture_output=True,
        text=True,
    )
    try:
        return max(0.5, float(res.stdout.strip()))
    except Exception:
        return 10.0


def extract_keyframes(video_path: str, out_dir: str, num_frames: int = 16) -> list[str]:
    num_frames = max(8, num_frames)
    dur = get_duration(video_path)
    fps = max(0.1, num_frames / dur)
    pattern = os.path.join(out_dir, "frame_%03d.jpg")
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", video_path,
            "-vf", f"fps={fps:.4f},scale='min(480,iw)':-2",
            "-frames:v", str(num_frames), "-q:v", "4", pattern,
        ],
        check=True,
    )
    return sorted(glob.glob(os.path.join(out_dir, "frame_*.jpg")))


def make_contact_sheets(frame_paths: list[str], out_dir: str, per_sheet: int = 8) -> list[str]:
    """Stitch frames into 4x2 contact-sheet grids (4-6x faster for Ollama vision)."""
    sheets: list[str] = []
    for s_idx in range(0, len(frame_paths), per_sheet):
        chunk = frame_paths[s_idx : s_idx + per_sheet]
        imgs = [Image.open(p).convert("RGB") for p in chunk]
        tw, th = imgs[0].size
        cols = min(4, len(imgs))
        rows = (len(imgs) + cols - 1) // cols
        canvas = Image.new("RGB", (cols * tw, rows * th), (15, 15, 18))
        draw = ImageDraw.Draw(canvas)
        for idx, im in enumerate(imgs):
            if im.size != (tw, th):
                im = im.resize((tw, th), Image.Resampling.LANCZOS)
            r, c = divmod(idx, cols)
            x, y = c * tw, r * th
            canvas.paste(im, (x, y))
            label = f"#{s_idx + idx + 1}"
            draw.rectangle([x + 4, y + 4, x + 36, y + 22], fill=(0, 0, 0))
            draw.text((x + 8, y + 6), label, fill=(255, 230, 100))
        out_p = os.path.join(out_dir, f"sheet_{len(sheets) + 1}.jpg")
        canvas.save(out_p, "JPEG", quality=85)
        sheets.append(out_p)
    return sheets


def transcribe_audio(video_path: str, out_dir: str) -> str:
    """Extract 16kHz mono WAV and transcribe speech if faster_whisper or whisper is installed."""
    wav_path = os.path.join(out_dir, "audio.wav")
    res = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-vn", "-ac", "1", "-ar", "16000", wav_path],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not os.path.isfile(wav_path) or os.path.getsize(wav_path) < 1000:
        return "(No audio track found in video.)"
    try:
        from faster_whisper import WhisperModel
        wm = WhisperModel("base", device="cpu", compute_type="int8")
        try:
            segs, _ = wm.transcribe(wav_path, beam_size=3)
        except TypeError:
            # Newer PyAV dropped the metadata_errors kwarg used internally by faster-whisper:
            # decode the WAV ourselves with numpy and pass raw samples instead.
            import numpy as np
            import wave
            with wave.open(wav_path, "rb") as wf:
                raw = wf.readframes(wf.getnframes())
            audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            segs, _ = wm.transcribe(audio, beam_size=3)
        lines = [f"[{s.start:05.1f}s - {s.end:05.1f}s] {s.text.strip()}" for s in segs if s.text.strip()]
        return "\n".join(lines) or "(Silence / no speech detected.)"
    except ImportError:
        pass
    try:
        import whisper
        wm = whisper.load_model("base")
        out = wm.transcribe(wav_path)
        return (out.get("text") or "").strip() or "(Silence / no speech detected.)"
    except ImportError:
        return "(Audio hearing disabled: run `pip install faster-whisper` to enable speech transcription.)"


def download_url(url: str, out_dir: str) -> str:
    """Download YouTube/TikTok video at <=480p via yt-dlp into out_dir."""
    out_tmpl = os.path.join(out_dir, "dl_video.%(ext)s")
    cmd = [
        "yt-dlp", "-q", "--no-warnings",
        "-f", "bv*[height<=480]+ba/b[height<=480]/b",
        "--merge-output-format", "mp4",
        "-o", out_tmpl, url,
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"yt-dlp failed (run `pip install yt-dlp` if missing): {res.stderr.strip()}")
    files = sorted(glob.glob(os.path.join(out_dir, "dl_video.*")))
    if not files:
        raise RuntimeError("yt-dlp did not produce a video file.")
    return files[0]


def analyze_video(video_or_url: str, prompt: str, num_frames: int = 16, model: str = DEFAULT_MODEL, with_audio: bool = True) -> str:
    is_url = video_or_url.startswith(("http://", "https://"))
    if not is_url and not os.path.isfile(video_or_url):
        raise FileNotFoundError(f"Video not found: {video_or_url}")
    with tempfile.TemporaryDirectory() as tmp:
        video_path = download_url(video_or_url, tmp) if is_url else video_or_url
        audio_txt = transcribe_audio(video_path, tmp) if with_audio else ""
        frames = extract_keyframes(video_path, tmp, num_frames=num_frames)
        if not frames:
            raise RuntimeError("No frames extracted from video.")
        sheets = make_contact_sheets(frames, tmp, per_sheet=8)
        b64_imgs = [base64.b64encode(open(f, "rb").read()).decode("ascii") for f in sheets]
        full_prompt = (
            f"{prompt}\n\n"
            f"(Note: {len(frames)} sequential keyframes are arranged left-to-right, top-to-bottom as #1..#{len(frames)} across {len(sheets)} grid image(s).)"
        )
        if audio_txt:
            full_prompt += f"\n\n[Audio Transcript]\n{audio_txt}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": full_prompt, "images": b64_imgs}],
            "stream": False,
            "think": False,
            "options": {"temperature": 0.2, "num_ctx": 32768, "num_predict": 2048},
        }
        req = urllib.request.Request(
            OLLAMA_URL,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=300) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # Surface Ollama's error message (e.g. context too small for N frames)
            detail = e.read().decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"Ollama HTTP {e.code}: {detail}") from e
        vis_txt = (data.get("message") or {}).get("content", "").strip()
        if audio_txt:
            return f"=== AUDIO TRANSCRIPT ===\n{audio_txt}\n\n=== VISUAL ANALYSIS ===\n{vis_txt}"
        return vis_txt


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("video", help="Path to video file (.mp4, .mov, .mkv, etc.)")
    ap.add_argument("prompt", nargs="?", default="Describe what happens in this video frame by frame, including any text, objects, and errors.")
    ap.add_argument("--frames", type=int, default=16)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--quality", action="store_true", help="Use 30B vision model instead of fast 8B")
    args = ap.parse_args()
    mdl = QUALITY_MODEL if args.quality else args.model
    print(analyze_video(args.video, args.prompt, num_frames=args.frames, model=mdl))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
