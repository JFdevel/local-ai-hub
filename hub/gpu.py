"""Менеджер видеопамяти. 12 ГБ не хватит, чтобы держать LLM + генератор картинок + TTS одновременно,
поэтому перед каждым тяжёлым этапом выгружаем всё остальное."""
from __future__ import annotations

import subprocess

from .services import image, llm, stt, tts

UNLOADERS = {"llm": llm.unload, "image": image.unload, "tts": tts.unload, "stt": stt.unload}


def free(keep: str | None = None) -> None:
    for name, fn in UNLOADERS.items():
        if name != keep:
            fn()


def vram() -> str:
    try:
        return subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader"],
                              capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "n/a"
