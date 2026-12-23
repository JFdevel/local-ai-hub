"""Локальный TTS-сервер на VoxCPM2 (OpenBMB, Apache-2.0): 2B, 48 кГц, русский, интонация по смыслу текста,
манера фразы по подсказке, голос по описанию, клонирование по образцу.

  POST /tts     {"text", "voice", "style", "seed"}  → audio/wav 48 кГц
                voice: "vox:<имя>" → образец voices/<имя>.wav (+ .txt); style — манера фразы по-русски
                («с удивлением», «твёрдо, подводя итог»): модель слышит её как подсказку и не произносит
  POST /design  {"name", "description", "text"}  → создать голос по описанию и сохранить в voices/<имя>.wav/.txt
  GET  /voices  список голосов
  POST /unload  выгрузить модель из видеопамяти
  GET  /health

Почему так: у каждой сцены своя манера (подсказка), но тембр общий — все сцены клонируются с одного образца.
Видеопамять ~8 ГБ, на RTX 5070 ~2 с на секунду речи. Запуск: scripts/start.ps1 vox
"""
from __future__ import annotations

import gc
import io
import os
import re
import sys
import threading
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
VOICES = ROOT / "voices"
MODEL_DIR = Path(os.environ.get("VOXCPM_MODEL", ROOT / "tools" / "models" / "VoxCPM2"))
sys.path.insert(0, str(ROOT / "servers" / "tts"))
from ru_text import normalize  # noqa: E402  числа → слова: модель сама читает цифры по-русски ненадёжно

os.environ.setdefault("HF_HUB_OFFLINE", "1")
DEFAULT_VOICE = "narrator"
DEFAULT_DESIGN = ("Мужчина средних лет, тёплый бархатный голос диктора научно-популярного канала, "
                  "спокойный, уверенный и вовлечённый")
DEFAULT_SAMPLE = "Поверхность льда всегда покрыта тончайшей жидкой плёнкой, даже если на улице двадцать градусов мороза."

app = FastAPI(title="hub-voxcpm")
_lock = threading.Lock()
_m: dict = {"m": None}


def model():
    if _m["m"] is None:
        from voxcpm import VoxCPM
        if not (MODEL_DIR / "model.safetensors").exists():
            raise HTTPException(503, f"нет модели VoxCPM2: {MODEL_DIR} (scripts/setup.ps1 -Vox)")
        _m["m"] = VoxCPM.from_pretrained(str(MODEL_DIR), load_denoiser=False)
    return _m["m"]


def unload():
    _m["m"] = None
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def clean(text: str) -> str:
    """Скобки в тексте модель приняла бы за подсказку манеры — меняем на запятые."""
    t = normalize(text.strip())
    t = re.sub(r"\s*[()\[\]]\s*", ", ", t)
    return re.sub(r"\s*,\s*,", ",", t).strip(" ,")


def gen(text: str, seed: int | None = None, **kw) -> np.ndarray:
    if seed is not None:
        torch.manual_seed(seed)
        np.random.seed(seed % 2**32)
    return model().generate(text=text, cfg_value=float(os.environ.get("VOXCPM_CFG", 2.0)),
                            inference_timesteps=int(os.environ.get("VOXCPM_STEPS", 10)), **kw)


def wav_bytes(w: np.ndarray, sr: int) -> bytes:
    buf = io.BytesIO()
    sf.write(buf, np.clip(w, -1, 1), sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def design(name: str, description: str = DEFAULT_DESIGN, text: str = DEFAULT_SAMPLE, seed: int = 7) -> Path:
    """Новый голос по описанию: одна фраза, дальше все сцены клонируются с неё (тембр одинаковый)."""
    VOICES.mkdir(exist_ok=True)
    sample = clean(text)
    w = gen(f"({description.strip()}){sample}", seed=seed)
    out = VOICES / f"{name}.wav"
    out.write_bytes(wav_bytes(w, model().tts_model.sample_rate))
    out.with_suffix(".txt").write_text(sample, encoding="utf-8")
    out.with_suffix(".design.txt").write_text(description.strip(), encoding="utf-8")
    return out


def voice_file(voice: str) -> Path:
    name = (voice.split(":", 1)[1] if ":" in voice else voice) or DEFAULT_VOICE
    if name in ("default", ""):
        name = DEFAULT_VOICE
    f = VOICES / f"{name}.wav"
    if not f.exists():
        if name != DEFAULT_VOICE:
            raise HTTPException(404, f"нет образца голоса {f}")
        design(name)
    return f


class Req(BaseModel):
    text: str
    voice: str = "vox:" + DEFAULT_VOICE
    style: str | None = None
    seed: int | None = 1234
    language: str | None = None     # совместимость с /tts основного сервера; язык модель определяет сама
    instruct: str | None = None     # синоним style
    continuation: bool = False      # продолжать образец (точнее тембр, но подсказки манеры слабее)


class Design(BaseModel):
    name: str
    description: str = DEFAULT_DESIGN
    text: str = DEFAULT_SAMPLE
    seed: int = 7


@app.get("/health")
def health():
    return {"ok": True, "loaded": _m["m"] is not None, "cuda": torch.cuda.is_available()}


@app.get("/voices")
def voices():
    names = sorted(p.stem for p in VOICES.glob("*.wav"))
    return {"voices": ["vox:" + n for n in names] or ["vox:" + DEFAULT_VOICE],
            "designed": {p.name.removesuffix(".design.txt"): p.read_text(encoding="utf-8")
                         for p in VOICES.glob("*.design.txt")}}


@app.post("/unload")
def do_unload():
    with _lock:
        unload()
    return {"ok": True}


@app.post("/design")
def do_design(d: Design):
    if not re.fullmatch(r"[\w\-]+", d.name):
        raise HTTPException(400, "имя: буквы, цифры, - и _")
    with _lock:
        f = design(d.name, d.description, d.text, d.seed)
    return Response(f.read_bytes(), media_type="audio/wav")


@app.post("/tts")
def tts(r: Req):
    text = clean(r.text)
    if not text:
        raise HTTPException(400, "пустой текст")
    style = (r.style or r.instruct or "").strip().strip("()")
    with _lock:
        ref = voice_file(r.voice)
        kw = {"reference_wav_path": str(ref)}
        txt = ref.with_suffix(".txt")
        if r.continuation and txt.exists():
            kw.update(prompt_wav_path=str(ref), prompt_text=txt.read_text(encoding="utf-8").strip())
        parts, sr = [], model().tts_model.sample_rate
        # абзацы — отдельные фразы одной манеры; длинные куски модель держит хуже
        for k, para in enumerate(p for p in re.split(r"\n+", text) if p.strip()):
            w = gen((f"({style})" if style else "") + para, seed=None if r.seed is None else r.seed + k, **kw)
            parts += [w, np.zeros(int(sr * 0.25), np.float32)]
        audio = np.concatenate(parts[:-1]) if parts else np.zeros(1, np.float32)
    return Response(wav_bytes(audio, sr), media_type="audio/wav")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("VOXCPM_PORT", 8022)), log_level="warning")
