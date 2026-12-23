"""Локальный STT-сервер на faster-whisper (MIT): аудио → текст с таймингами слов. 99 языков, русский хорошо.

  POST /transcribe  multipart: file, language (пусто = автоопределение), words (1/0) → {text, language, segments, words}
  POST /unload
  GET  /health
Модель: STT_MODEL (по умолчанию large-v3-turbo, ~1.6 ГБ, ~3 ГБ видеопамяти в float16).
Запуск: scripts/start.ps1 stt
"""
from __future__ import annotations

import gc
import os
import site
import tempfile
import threading
import wave
from pathlib import Path

import numpy as np

# CUDA-библиотеки (cuBLAS 12 / cuDNN 9) для CTranslate2 на Windows: из pip-пакетов nvidia-*, если они есть,
# иначе из torch в окружении TTS (там те же DLL, не надо качать ещё гигабайт).
_dirs = [Path(sp) / sub for sp in site.getsitepackages()
         for sub in ("nvidia/cublas/bin", "nvidia/cudnn/bin", "nvidia/cuda_nvrtc/bin")]
_dirs.append(Path(__file__).resolve().parents[1] / "tts" / ".venv" / "Lib" / "site-packages" / "torch" / "lib")
for p in _dirs:
    if p.exists():
        os.add_dll_directory(str(p))
        os.environ["PATH"] = str(p) + os.pathsep + os.environ["PATH"]

from fastapi import FastAPI, File, Form, UploadFile  # noqa: E402
from faster_whisper import WhisperModel  # noqa: E402

_LOCAL = Path(__file__).resolve().parents[2] / "tools" / "models" / "faster-whisper-large-v3-turbo"
MODEL = os.environ.get("STT_MODEL") or (str(_LOCAL) if (_LOCAL / "model.bin").exists() else "large-v3-turbo")
app = FastAPI(title="hub-stt")
_lock = threading.Lock()
_m: dict = {"m": None}


def model() -> WhisperModel:
    if _m["m"] is None:
        _m["m"] = WhisperModel(MODEL, device="cuda", compute_type="float16")
    return _m["m"]


@app.get("/health")
def health():
    return {"ok": True, "model": MODEL, "loaded": _m["m"] is not None}


@app.post("/unload")
def unload():
    with _lock:
        _m["m"] = None
        gc.collect()
    return {"ok": True}


def _read_wav16k(path: str):
    """WAV 16 кГц моно 16 бит → float32 numpy (так присылает хаб). Другие форматы → None (декодирует faster-whisper)."""
    try:
        with wave.open(path, "rb") as w:
            if w.getframerate() != 16000 or w.getnchannels() != 1 or w.getsampwidth() != 2:
                return None
            data = w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return None
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


@app.post("/transcribe")
async def transcribe(file: UploadFile = File(...), language: str = Form(""), words: str = Form("1")):
    with tempfile.NamedTemporaryFile(delete=False, suffix=Path(file.filename or "a.wav").suffix) as f:
        f.write(await file.read())
        path = f.name
    try:
        audio = _read_wav16k(path)
        audio = path if audio is None else audio       # WAV 16 кГц моно читаем сами: свежий PyAV ломает faster-whisper
        with _lock:
            segs, info = model().transcribe(audio, language=language or None, word_timestamps=words == "1",
                                            vad_filter=True, beam_size=5)
            segments, all_words = [], []
            for s in segs:
                segments.append({"start": s.start, "end": s.end, "text": s.text})
                for w in (s.words or []):
                    all_words.append({"word": w.word, "start": w.start, "end": w.end, "p": w.probability})
    finally:
        os.unlink(path)
    return {"text": " ".join(s["text"].strip() for s in segments), "language": info.language,
            "segments": segments, "words": all_words}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", 8021)))
