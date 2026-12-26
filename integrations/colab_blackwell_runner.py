"""Auto-shutdown Colab Blackwell GPU runners for Qwen-Image 2.1, Code Any Shape, Kukkiri, and Just Add Z.

Every generated Colab payload wraps GPU execution in:
    try:
        ...
    finally:
        from google.colab import runtime
        runtime.unassign()
so the Blackwell GPU runtime terminates the instant the job completes,
preserving your 20 hours/month Google AI Pro compute quota.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_NOTEBOOK = os.path.join(HERE, "colab_blackwell_qwen_image_21.ipynb")
ALL_IN_ONE_NOTEBOOK = os.path.join(HERE, "colab_blackwell_all_in_one.ipynb")

_UNASSIGN_FINALLY = """finally:
    print("Stopping Colab Blackwell GPU runtime immediately to spare hours...")
    from google.colab import runtime
    runtime.unassign()"""


def build_auto_shutdown_script(
    prompt: str,
    width: int = 1024,
    height: int = 1024,
    reference_images: list[str] | None = None,
    seed: int = 42,
    output_name: str = "qwen_image_21_output.png",
) -> str:
    """Return a self-contained Python cell for Qwen-Image-2.1-Turbo on Blackwell that unassigns on finish."""
    refs = (reference_images or [])[:10]
    return f"""import time, torch
from diffusers import QwenImage21Pipeline
from diffusers.utils import load_image

t0 = time.time()
try:
    pipe = QwenImage21Pipeline.from_pretrained(
        "Qwen/Qwen-Image-2.1-Turbo",
        torch_dtype=torch.bfloat16,
    ).to("cuda")
    kwargs = dict(
        prompt={prompt!r},
        width={int(width)},
        height={int(height)},
        use_kv_cache=True,
        generator=torch.Generator("cpu").manual_seed({int(seed)}),
    )
    refs = {refs!r}
    if refs:
        imgs = [load_image(u).convert("RGBA") for u in refs]
        kwargs["image"] = imgs[0] if len(imgs) == 1 else imgs
    img = pipe(**kwargs).images[0]
    img.save({output_name!r})
    print(f"Done in {{time.time() - t0:.1f}}s -> {{{output_name!r}}}")
    try:
        from google.colab import files
        files.download({output_name!r})
        time.sleep(2.0)
    except Exception:
        pass
{_UNASSIGN_FINALLY}
"""


def build_code_any_shape_script(image_name: str = "input.png") -> str:
    """Return an auto-shutdown Blackwell Colab script for dyfcalid/code-any-shape."""
    return f"""import subprocess, sys, time
from pathlib import Path

t0 = time.time()
try:
    subprocess.check_call(["git", "clone", "-q", "https://github.com/dyfcalid/code-any-shape.git"])
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "-e", "./code-any-shape"])
    subprocess.check_call(["cas", "generate", {image_name!r}])
    py_files = sorted(Path("outputs").glob("*.py"))
    print("Generated GeoFunc scripts:", [str(p) for p in py_files], f"in {{time.time() - t0:.1f}}s")
    try:
        from google.colab import files
        for p in py_files:
            files.download(str(p))
        time.sleep(2.0)
    except Exception:
        pass
{_UNASSIGN_FINALLY}
"""


def build_kukkiri_script(
    input_video: str = "input.mp4",
    output_video: str = "restored.mp4",
    model: str = "kiyo-v4",
    sensitivity: str = "high",
) -> str:
    """Return an auto-shutdown Blackwell Colab script for treehog2/kukkiri."""
    return f"""import subprocess, sys, time

t0 = time.time()
try:
    subprocess.check_call(["git", "clone", "-q", "https://github.com/treehog2/kukkiri.git"])
    subprocess.check_call(["bash", "-lc", "cd kukkiri && ./install.sh"])
    subprocess.check_call([
        "kukkiri", "restore", {input_video!r},
        "-o", {output_video!r},
        "--model", {model!r},
        "--sensitivity", {sensitivity!r},
    ])
    print(f"Kukkiri finished in {{time.time() - t0:.1f}}s -> {{{output_video!r}}}")
    try:
        from google.colab import files
        files.download({output_video!r})
        time.sleep(2.0)
    except Exception:
        pass
{_UNASSIGN_FINALLY}
"""


def build_trellis_script(
    image_path: str = "qwen_logo_cropped.png",
    output_glb: str = "qwen_logo_3d.glb",
    pipeline_type: str = "1536_cascade",
    seed: int = 42,
) -> str:
    """Return an auto-shutdown Blackwell Colab script for microsoft/TRELLIS.2-4B."""
    return f"""import os, subprocess, sys, time
os.environ["OPENCV_IO_ENABLE_OPENEXR"] = "1"
os.environ["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"

t0 = time.time()
try:
    if not os.path.isdir("TRELLIS.2"):
        subprocess.check_call(["git", "clone", "--recursive", "-q", "https://github.com/microsoft/TRELLIS.2.git"])
    subprocess.check_call(["bash", "-lc", "cd TRELLIS.2 && . ./setup.sh --basic --o-voxel --nvdiffrast || pip install -q -r requirements.txt"])
    sys.path.insert(0, os.path.abspath("TRELLIS.2"))

    from PIL import Image
    import o_voxel
    from trellis2.pipelines import Trellis2ImageTo3DPipeline

    pipeline = Trellis2ImageTo3DPipeline.from_pretrained("microsoft/TRELLIS.2-4B")
    pipeline.cuda()

    img = Image.open({image_path!r})
    mesh = pipeline.run(img, seed={int(seed)}, pipeline_type={pipeline_type!r})[0]
    mesh.simplify(16777216)
    glb = o_voxel.postprocess.to_glb(
        vertices=mesh.vertices,
        faces=mesh.faces,
        attr_volume=mesh.attrs,
        coords=mesh.coords,
        attr_layout=mesh.layout,
        voxel_size=mesh.voxel_size,
        aabb=[[-0.5, -0.5, -0.5], [0.5, 0.5, 0.5]],
        decimation_target=1000000,
        texture_size=2048,
        remesh=True,
        verbose=True,
    )
    glb.export({output_glb!r}, extension_webp=True)
    print(f"TRELLIS.2 finished in {{time.time() - t0:.1f}}s -> {{{output_glb!r}}}")
    try:
        from google.colab import files
        files.download({output_glb!r})
        time.sleep(2.5)
    except Exception:
        pass
{_UNASSIGN_FINALLY}
"""


def write_trellis_notebook(
    image_file: str = os.path.join(HERE, "qwen_logo_cropped.png"),
    out_notebook: str = os.path.join(HERE, "colab_blackwell_trellis_qwen_logo.ipynb"),
) -> str:
    """Write a self-contained Blackwell Colab notebook with the cropped image embedded."""
    import base64

    b64 = base64.b64encode(open(image_file, "rb").read()).decode("ascii")
    cell_src = (
        "#@title 2. Run TRELLIS.2-4B on Blackwell, Download qwen_logo_3d.glb & Auto-Shutdown GPU\n"
        "import base64\n"
        f'with open("qwen_logo_cropped.png", "wb") as _f:\n'
        f'    _f.write(base64.b64decode("{b64}"))\n\n'
        + build_trellis_script("qwen_logo_cropped.png", "qwen_logo_3d.glb")
    )
    nb = {
        "nbformat": 4,
        "nbformat_minor": 0,
        "metadata": {
            "colab": {"provenance": [], "gpuType": "RTX_PRO_6000_BLACKWELL"},
            "kernelspec": {"name": "python3", "display_name": "Python 3"},
            "accelerator": "GPU",
        },
        "cells": [
            {
                "cell_type": "markdown",
                "metadata": {},
                "source": [
                    "# TRELLIS.2-4B -> Qwen Logo 3D GLB (Blackwell GPU Auto-Shutdown)\n",
                    "- Cropped `768x768` RGBA Qwen logo is embedded right in Cell 2 (no manual upload needed).\n",
                    "- Exports `qwen_logo_3d.glb`, downloads it, and calls `google.colab.runtime.unassign()` in `finally:` immediately.",
                ],
            },
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {},
                "outputs": [],
                "source": [
                    "#@title 1. Optional HuggingFace Token (if TRELLIS.2 pulls gated dinov3/RMBG)\n",
                    'HF_TOKEN = "" #@param {type:"string"}\n',
                    "import os\n",
                    "if HF_TOKEN:\n",
                    '    os.environ["HF_TOKEN"] = HF_TOKEN\n',
                ],
            },
            {
                "cell_type": "code",
                "execution_count": None,
                "metadata": {},
                "outputs": [],
                "source": [line + "\n" for line in cell_src.splitlines()],
            },
        ],
    }
    with open(out_notebook, "w", encoding="utf-8") as f:
        json.dump(nb, f, indent=2)
    return out_notebook


def colab_mcp_status() -> dict[str, Any]:
    """Check whether colab-mcp is installed and return ready-to-use MCP config."""
    installed = False
    try:
        res = subprocess.run(
            [sys.executable, "-c", "import colab_mcp; print('ok')"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        installed = res.returncode == 0 and "ok" in res.stdout
    except Exception:
        installed = False

    return {
        "colab_mcp_installed": installed,
        "python": sys.executable,
        "notebook_path": DEFAULT_NOTEBOOK,
        "all_in_one_notebook": ALL_IN_ONE_NOTEBOOK,
        "mcp_config_snippet": {
            "colab-mcp": {
                "command": sys.executable,
                "args": ["-m", "colab_mcp"],
                "timeout": 30000,
            }
        },
        "auto_shutdown_rule": "Every job calls google.colab.runtime.unassign() in finally: on completion.",
    }


if __name__ == "__main__":
    print(json.dumps(colab_mcp_status(), indent=2))
