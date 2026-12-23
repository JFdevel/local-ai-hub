"""Аудио/видео → текст через локальный сервер servers/stt (faster-whisper large-v3-turbo).
Видео сначала превращается в 16 кГц WAV через ffmpeg. Результат: текст, сегменты и слова с таймингами, .srt.
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import httpx

from ..config import CFG

C = CFG.get("stt", {})
URL = C.get("url", "http://127.0.0.1:8021")


def available() -> bool:
    try:
        return httpx.get(f"{URL}/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def transcribe(path: Path, language: str | None = None, words: bool = True) -> dict:
    with tempfile.TemporaryDirectory() as d:
        wav = Path(d) / "in.wav"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", "16000",
                        str(wav)], check=True)
        with wav.open("rb") as f:
            r = httpx.post(f"{URL}/transcribe", files={"file": ("in.wav", f, "audio/wav")},
                           data={"language": language or "", "words": "1" if words else "0"}, timeout=3600)
    r.raise_for_status()
    return r.json()


def to_srt(result: dict) -> str:
    def ts(x):
        h, r = divmod(x, 3600)
        m, s = divmod(r, 60)
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s % 1) * 1000)):03d}"
    return "\n".join(f"{i}\n{ts(s['start'])} --> {ts(s['end'])}\n{s['text'].strip()}\n"
                     for i, s in enumerate(result.get("segments", []), 1))


def unload() -> None:
    try:
        httpx.post(f"{URL}/unload", timeout=30)
    except httpx.HTTPError:
        pass
