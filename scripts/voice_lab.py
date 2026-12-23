"""Лаборатория голоса: озвучивает один текст в нескольких настройках и меряет ровность интонации.

  servers\\tts\\.venv\\Scripts\\python.exe scripts\\voice_lab.py projects\\gps2\\script.json [имя_варианта ...]

Результат: projects/_voicelab/<вариант>.wav и таблица (меньше — ровнее):
  pitch_sd   — разброс средней высоты фраз, полутоны
  pitch_jump — средний скачок высоты между соседними фразами
  span_sd    — разброс «размаха мелодии» фраз
  rate_sd    — разброс темпа, слогов/с
"""
from __future__ import annotations

import io
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hub" / "video"))
import prosody  # noqa: E402

TTS, STT = "http://127.0.0.1:8020", "http://127.0.0.1:8021"
OUT = ROOT / "projects" / "_voicelab"
CALM = "Calm, confident narrator of a popular science video. Steady medium pace, even intonation, warm voice, not theatrical."

VARIANTS = {
    "ryan_t06": dict(voice="Ryan", temperature=0.6, instruct=CALM),
    "ryan_t03": dict(voice="Ryan", temperature=0.3, instruct=CALM),
    "ryan_noinstr": dict(voice="Ryan", temperature=0.6),
    "aiden_t06": dict(voice="Aiden", temperature=0.6, instruct=CALM),
    "serena_t06": dict(voice="Serena", temperature=0.6, instruct=CALM),
    "clone_anchor": dict(voice="anchor", temperature=0.6),
    "clone_anchor_t03": dict(voice="anchor", temperature=0.3),
}


def synth(text: str, out: Path, **kw) -> float:
    t0 = time.time()
    body = {"text": text, "language": "ru", "top_p": 0.85, "seed": 1234, **kw}
    r = httpx.post(f"{TTS}/tts", json=body, timeout=3600)
    r.raise_for_status()
    out.write_bytes(r.content)
    return time.time() - t0


def words_of(path: Path) -> list[dict]:
    wav16 = path.with_suffix(".16k.wav")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-ar", "16000", "-ac", "1", str(wav16)], check=True)
    with open(wav16, "rb") as f:
        r = httpx.post(f"{STT}/transcribe", files={"file": ("in.wav", f, "audio/wav")},
                       data={"language": "ru", "words": "1"}, timeout=3600)
    wav16.unlink(missing_ok=True)
    r.raise_for_status()
    return [{"w": w["word"].strip(), "s": w["start"], "e": w["end"]} for w in r.json().get("words", []) if w["word"].strip()]


def make_anchor():
    """Опорный образец для клонирования: одна спокойная фраза встроенным голосом. Если в voices/ лежит свой
    образец русской речи — лучше использовать его (VARIANTS → voice="<имя>")."""
    wav, txt = ROOT / "voices" / "anchor.wav", ROOT / "voices" / "anchor.txt"
    if wav.exists():
        return
    text = "Спутники летят высоко над Землёй. Каждый из них постоянно передаёт точное время и своё положение."
    synth(text, wav, voice="Ryan", temperature=0.5, instruct=CALM)
    txt.write_text(text, encoding="utf-8")


def main():
    film = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    text = "\n".join(s["narration"].strip() for s in film["scenes"] if s.get("narration"))
    names = sys.argv[2:] or list(VARIANTS)
    OUT.mkdir(parents=True, exist_ok=True)
    if any(VARIANTS[n]["voice"] == "anchor" for n in names):
        make_anchor()
    rows = []
    for n in names:
        out = OUT / f"{n}.wav"
        took = synth(text, out, **VARIANTS[n]) if not out.exists() else 0
        res = prosody.analyze(out, words_of(out))
        rows.append((n, res, took))
        print(f"{n:18s} фраз {res['phrases']:2d}  pitch_sd {res['pitch_sd']:5.2f}  jump {res['pitch_jump']:5.2f}  "
              f"span_sd {res['span_sd']:5.2f}  rate_sd {res['rate_sd']:5.2f}  ({took:.0f} с)", flush=True)
    (OUT / "report.json").write_text(json.dumps([{"name": n, **{k: v for k, v in r.items() if k != "rows"}, "rows": r.get("rows")}
                                                 for n, r, _ in rows], ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
