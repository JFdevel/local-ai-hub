"""Генерация картинок через API ComfyUI.

Workflow — JSON в формате API (в ComfyUI: Workflow → Export (API)). В нём строки-плейсхолдеры:
{{prompt}}, {{negative}}, {{seed}}, {{width}}, {{height}} — подставляются перед отправкой.
Так можно поменять модель (Z-Image, FLUX, SDXL…) без изменения кода: просто другой workflow-файл.
"""
from __future__ import annotations

import json
import random
import time
import uuid
from pathlib import Path

import httpx

from ..config import CFG, ROOT

C = CFG.get("image", {})
URL = C.get("url", "http://127.0.0.1:8188")


def available() -> bool:
    try:
        return httpx.get(f"{URL}/system_stats", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def _fill(node, values: dict):
    if isinstance(node, dict):
        return {k: _fill(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [_fill(v, values) for v in node]
    if isinstance(node, str) and node.startswith("{{") and node.endswith("}}"):
        return values.get(node[2:-2], node)                  # целое значение → с правильным типом (int для seed)
    if isinstance(node, str):
        for k, v in values.items():
            node = node.replace("{{" + k + "}}", str(v))
        return node
    return node


def _run(wf: dict, out: Path, timeout: int) -> Path:
    client = str(uuid.uuid4())
    r = httpx.post(f"{URL}/prompt", json={"prompt": wf, "client_id": client}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"ComfyUI отклонил workflow: {r.text[:500]}")
    pid = r.json()["prompt_id"]
    t0 = time.time()
    while time.time() - t0 < timeout:
        h = httpx.get(f"{URL}/history/{pid}", timeout=30).json()
        if pid in h:
            entry = h[pid]
            if entry.get("status", {}).get("status_str") == "error":
                msgs = entry["status"].get("messages", [])
                raise RuntimeError(f"ComfyUI: ошибка генерации {msgs or entry['status']}")
            for node in entry.get("outputs", {}).values():
                for img in node.get("images", []):
                    data = httpx.get(f"{URL}/view", params=img, timeout=120).content
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(data)
                    return out
        time.sleep(1)
    raise TimeoutError("ComfyUI не вернул картинку вовремя")


def generate(prompt: str, out: Path, width: int | None = None, height: int | None = None,
             seed: int | None = None, negative: str = "", workflow: str | None = None, timeout: int = 600) -> Path:
    wf_path = ROOT / (workflow or C.get("workflow", "workflows/z_image_turbo.json"))
    wf = json.loads(wf_path.read_text(encoding="utf-8"))
    wf.pop("_comment", None)
    values = {"prompt": prompt, "negative": negative, "seed": seed if seed is not None else random.randint(0, 2**31),
              "width": width or C.get("width", 1344), "height": height or C.get("height", 768)}
    return _run(_fill(wf, values), out, timeout)


def upload(path: Path) -> str:
    """Кладёт файл в input ComfyUI и возвращает имя для LoadImage."""
    with path.open("rb") as f:
        r = httpx.post(f"{URL}/upload/image", files={"image": (path.name, f, "application/octet-stream")},
                       data={"overwrite": "true", "type": "input"}, timeout=120)
    if r.status_code != 200:
        raise RuntimeError(f"ComfyUI не принял картинку: {r.text[:300]}")
    body = r.json()
    sub = body.get("subfolder") or ""
    return f"{sub}/{body['name']}" if sub else body["name"]


def edit(prompt: str, images: list[Path], out: Path, seed: int | None = None, timeout: int = 900) -> Path:
    """Правка или слияние через Qwen-Image 2.1. Первая картинка — холст, остальные — референсы (<image1>, <image2>)."""
    if not images:
        raise ValueError("нужна хотя бы одна картинка")
    wf = json.loads((ROOT / "workflows/qwen_image_21_edit.json").read_text(encoding="utf-8"))
    wf.pop("_comment", None)
    names = [upload(Path(p)) for p in images[:2]]
    if len(names) < 2:
        wf.pop("6", None)
        wf["7"]["inputs"].pop("images.image_2", None)
    values = {"prompt": prompt, "image1": names[0], "image2": names[1] if len(names) > 1 else "",
              "seed": seed if seed is not None else random.randint(0, 2**31)}
    return _run(_fill(wf, values), out, timeout)


def unload() -> None:
    try:
        httpx.post(f"{URL}/free", json={"unload_models": True, "free_memory": True}, timeout=30)
    except httpx.HTTPError:
        pass
