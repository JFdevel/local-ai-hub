"""Локальный TTS-сервер на Qwen3-TTS (Apache-2.0): русский и ещё 9 языков, клонирование голоса по образцу 3–10 с.

  POST /tts     {"text", "voice", "language", "instruct"}  → audio/wav
  GET  /voices  список голосов
  POST /unload  выгрузить модель из видеопамяти
  GET  /health

Голоса для клонирования: voices/<имя>.wav + voices/<имя>.txt (точная расшифровка образца).
Без файла голоса — встроенный спикер модели CustomVoice (voice = имя спикера, напр. "Ryan"; "default" → TTS_SPEAKER).
Запуск: scripts/start.ps1 tts
"""
from __future__ import annotations

import gc
import io
import os
import re
import threading
from pathlib import Path

import numpy as np
import soundfile as sf
import torch
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel
from qwen_tts import Qwen3TTSModel

ROOT = Path(__file__).resolve().parents[2]
VOICES = ROOT / "voices"
MODELS = ROOT / "tools" / "models"


def _model_id(env: str, name: str) -> str:
    """Локальная папка tools/models/<name>, если она есть (setup.ps1 -Tts), иначе репозиторий Hugging Face."""
    local = MODELS / name
    return os.environ.get(env) or (str(local) if (local / "config.json").exists() else f"Qwen/{name}")


BASE_ID = _model_id("TTS_BASE", "Qwen3-TTS-12Hz-1.7B-Base")
CUSTOM_ID = _model_id("TTS_CUSTOM", "Qwen3-TTS-12Hz-1.7B-CustomVoice")
SPEAKER = os.environ.get("TTS_SPEAKER", "Ryan")
LANGS = {"ru": "Russian", "en": "English", "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "de": "German",
         "fr": "French", "pt": "Portuguese", "es": "Spanish", "it": "Italian"}

app = FastAPI(title="hub-tts")
_lock = threading.Lock()
_model: dict = {"id": None, "m": None}
_prompts: dict = {}


def model(repo: str) -> Qwen3TTSModel:
    if _model["id"] != repo:
        unload()
        _model["m"] = Qwen3TTSModel.from_pretrained(repo, device_map="cuda:0", dtype=torch.bfloat16,
                                                    attn_implementation="sdpa")
        _model["id"] = repo
    return _model["m"]


def unload():
    _model.update(id=None, m=None)
    _silero["m"] = None
    _prompts.clear()
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


SILERO_FILE = MODELS / "silero" / os.environ.get("SILERO_MODEL", "v5_6_ru.pt")
SILERO_SPEAKERS = ["baya", "xenia", "kseniya", "aidar", "eugene"]
_silero: dict = {"m": None}


def silero():
    """Silero TTS (CC BY-NC 4.0 — только некоммерческое использование): нативный русский, ударения сам,
    ~0.3 с на минуту речи на GPU, ~150 МБ видеопамяти. Цифры не читает — текст проходит ru_text.normalize."""
    if _silero["m"] is None:
        if not SILERO_FILE.exists():
            raise HTTPException(503, f"нет модели Silero: {SILERO_FILE} (scripts/setup.ps1 -Silero)")
        m = torch.package.PackageImporter(str(SILERO_FILE)).load_pickle("tts_models", "model")
        m.to(torch.device("cuda" if torch.cuda.is_available() else "cpu"))
        _silero["m"] = m
    return _silero["m"]


def silero_tts(text: str, speaker: str, sr: int = 48000) -> tuple[np.ndarray, int]:
    from ru_text import normalize
    m = silero()
    out = []
    for para in sentences(text, 800):                       # у Silero предел ~1000 символов на вызов
        a = m.apply_tts(text=normalize(para), speaker=speaker, sample_rate=sr)
        out += [a.detach().cpu().numpy().astype(np.float32), np.zeros(int(sr * 0.3), dtype=np.float32)]
    return np.concatenate(out), sr


def sentences(text: str, limit: int = 400) -> list[str]:
    """Текст → куски для пакетной генерации. Абзацы (\n — границы сцен) упаковываются в куски до limit символов,
    длинный абзац режется по фразам. Каждый кусок модель озвучивает заново (своя интонация), поэтому стыки только
    между сценами. Длиннее ~500 символов модель к концу «сыплется»: глотает фразы и генерирует мусор."""
    paras = []
    for para in [x.strip() for x in text.split("\n") if x.strip()]:
        if len(para) <= limit:
            paras.append(para)
            continue
        cur = ""
        for s in re.split(r"(?<=[.!?…])\s+", para):
            if cur and len(cur) + len(s) > limit:
                paras.append(cur)
                cur = s
            else:
                cur = f"{cur} {s}".strip()
        if cur:
            paras.append(cur)
    parts, cur = [], ""
    for para in paras:
        if cur and len(cur) + len(para) + 1 > limit:
            parts.append(cur)
            cur = para
        else:
            cur = f"{cur} {para}".strip()
    return parts + ([cur] if cur else [])


class Req(BaseModel):
    text: str
    voice: str = "default"
    language: str = "ru"
    instruct: str | None = None
    temperature: float = 0.6       # по умолчанию у модели 0.9: живее, но интонация «скачет» от фразы к фразе
    top_p: float = 0.85
    seed: int | None = 1234        # один seed → один и тот же «характер» подачи между дублями
    max_chars: int = 400


@app.get("/health")
def health():
    return {"ok": True, "loaded": _model["id"], "cuda": torch.cuda.is_available()}


@app.get("/voices")
def voices():
    cloned = sorted(p.stem for p in VOICES.glob("*.wav"))
    return {"cloned": cloned, "builtin_default": SPEAKER,
            "builtin": ["Serena", "Ryan", "Aiden", "Vivian", "Uncle_Fu", "Ono_Anna", "Sohee", "Eric", "Dylan"],
            "silero": [f"silero:{s}" for s in SILERO_SPEAKERS] if SILERO_FILE.exists() else []}


@app.post("/unload")
def do_unload():
    with _lock:
        unload()
    return {"ok": True}


def squeeze(x: np.ndarray, sr: int, max_pause: float = 0.7, keep: float = 0.45) -> np.ndarray:
    """Убирает «зависшую» тишину. В пакете короткий кусок генерируется до лимита самого длинного, и модель
    иногда дописывает десятки секунд тишины: хвост обрезаем, внутренние паузы длиннее max_pause сжимаем до keep."""
    hop = int(sr * 0.02)
    n = len(x) // hop
    if n < 5:
        return x
    rms = np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(axis=1))
    voiced = rms > max(0.006, rms.max() * 0.02)
    if not voiced.any():
        return x
    last = int(np.nonzero(voiced)[0][-1])
    out, run_start = [], None
    for i in range(last + 1):
        if voiced[i]:
            if run_start is not None:                      # конец паузы
                run = i - run_start
                take = run if run * 0.02 <= max_pause else int(keep / 0.02)
                out.append(x[run_start * hop:(run_start + take) * hop])
                run_start = None
            out.append(x[i * hop:(i + 1) * hop])
        elif run_start is None:
            run_start = i
    out.append(x[(last + 1) * hop:(last + 1) * hop + int(sr * 0.15)])   # короткий естественный хвост
    return np.concatenate(out)


@app.post("/tts")
def tts(r: Req):
    lang = LANGS.get(r.language, r.language)
    chunks = sentences(r.text, r.max_chars)
    if not chunks:
        raise HTTPException(400, "пустой текст")
    if r.voice.lower().startswith("silero"):                   # «silero» или «silero:<спикер>»
        spk = r.voice.split(":", 1)[1] if ":" in r.voice else "baya"
        if spk not in SILERO_SPEAKERS:
            raise HTTPException(400, f"спикер Silero: {', '.join(SILERO_SPEAKERS)}")
        with _lock:
            audio, sr = silero_tts(r.text, spk)
        buf = io.BytesIO()
        sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
        return Response(buf.getvalue(), media_type="audio/wav")
    wav_ref = VOICES / f"{r.voice}.wav"
    # Лимит длины по тексту: ~15 символов русской речи в секунду, 12 кадров кодека в секунду, запас ×2.
    # Без него модель изредка «не замолкает» и генерирует до 4096 кадров (~6 минут звука и десятки минут ожидания).
    limit = int(min(4096, max(240, max(len(c) for c in chunks) / 15 * 12 * 2 + 120)))
    gen = dict(temperature=r.temperature, top_p=r.top_p, subtalker_temperature=r.temperature, subtalker_top_p=r.top_p,
               max_new_tokens=limit)
    with _lock:
        if r.seed is not None:
            torch.manual_seed(r.seed)
            torch.cuda.manual_seed_all(r.seed)
        if wav_ref.exists():                                   # клонирование голоса
            m = model(BASE_ID)
            if r.voice not in _prompts:
                txt = VOICES / f"{r.voice}.txt"
                _prompts[r.voice] = m.create_voice_clone_prompt(
                    ref_audio=str(wav_ref), ref_text=txt.read_text(encoding="utf-8").strip() if txt.exists() else None,
                    x_vector_only_mode=not txt.exists())
            wavs, sr = m.generate_voice_clone(text=chunks, language=[lang] * len(chunks),
                                              voice_clone_prompt=_prompts[r.voice], **gen)
        else:                                                  # встроенный спикер
            m = model(CUSTOM_ID)
            spk = SPEAKER if r.voice in ("default", "", None) else r.voice
            kw = {"instruct": [r.instruct] * len(chunks)} if r.instruct else {}
            wavs, sr = m.generate_custom_voice(text=chunks, language=[lang] * len(chunks),
                                               speaker=[spk] * len(chunks), **kw, **gen)
    gap = np.zeros(int(sr * 0.25), dtype=np.float32)
    audio = np.concatenate([np.concatenate([squeeze(np.asarray(w, dtype=np.float32).reshape(-1), sr), gap]) for w in wavs])
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
    return Response(buf.getvalue(), media_type="audio/wav")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", 8020)))
