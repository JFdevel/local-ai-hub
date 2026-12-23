"""Текст → речь. Движки:
  server — локальный сервер servers/tts (Qwen3-TTS: клонирование; Silero: «silero:<голос>»), а голоса «vox:<имя>» —
           сервер servers/voxcpm (VoxCPM2: интонация по смыслу, манера фразы по подсказке)
  sapi   — системный голос Windows (Irina/Pavel): без GPU и скачиваний, запасной вариант для черновиков
  auto   — server, если запущен, иначе sapi
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

import httpx

from ..config import CFG

C = CFG.get("tts", {})
URL = C.get("url", "http://127.0.0.1:8020")
VOX_URL = C.get("vox_url", "http://127.0.0.1:8022")


def is_vox(voice: str | None = None) -> bool:
    return str(voice or C.get("voice", "")).lower().startswith("vox")


def _up(url: str) -> bool:
    try:
        return httpx.get(f"{url}/health", timeout=6).status_code == 200
    except httpx.HTTPError:
        return False


def server_available(voice: str | None = None) -> bool:
    """Сервер того голоса, что выбран (vox:… — VoxCPM2, остальное — основной TTS)."""
    return _up(VOX_URL if is_vox(voice) else URL)


def vox_available() -> bool:
    return _up(VOX_URL)


def engine() -> str:
    e = C.get("engine", "auto")
    if e == "auto":
        return "server" if server_available() else "sapi"
    return e


def synth(text: str, out: Path, voice: str | None = None, language: str | None = None,
          instruct: str | None = None, style: str | None = None) -> Path:
    """style — манера фразы («с удивлением», «твёрдо, подводя итог»); понимает только VoxCPM2."""
    out.parent.mkdir(parents=True, exist_ok=True)
    eng = engine()
    voice = voice or C.get("voice", "default")
    if eng == "server" and is_vox(voice):
        body = {"text": text, "voice": voice, "style": style or None, "seed": C.get("seed", 1234),
                "continuation": bool(C.get("vox_continuation", False))}
        r = httpx.post(f"{VOX_URL}/tts", json=body, timeout=1800)
        r.raise_for_status()
        out.write_bytes(r.content)
        return out
    if eng == "server":
        body = {"text": text, "voice": voice or C.get("voice", "default"),
                "language": language or CFG.get("language", "ru"),
                "instruct": instruct if instruct is not None else (C.get("instruct") or None)}
        for k in ("temperature", "top_p", "seed"):                 # ровность подачи: см. [tts] в config.toml
            if k in C:
                body[k] = C[k]
        r = httpx.post(f"{URL}/tts", json=body, timeout=1800)
        r.raise_for_status()
        out.write_bytes(r.content)
        return out
    return _sapi(text, out, C.get("sapi_voice", "Microsoft Irina Desktop"))


def _sapi(text: str, out: Path, voice: str) -> Path:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8-sig") as f:
        f.write(text)
        txt = f.name
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"try {{ $s.SelectVoice('{voice}') }} catch {{}};"
        f"$s.SetOutputToWaveFile('{out}');"
        f"$s.Speak([IO.File]::ReadAllText('{txt}'));"
        "$s.Dispose()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    Path(txt).unlink(missing_ok=True)
    return out


def unload() -> None:
    for url in (URL, VOX_URL):
        try:
            httpx.post(f"{url}/unload", timeout=30)
        except httpx.HTTPError:
            pass
