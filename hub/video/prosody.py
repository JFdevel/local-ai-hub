"""Объективная оценка ровности озвучки: высота голоса (F0) по фразам.

«Интонация скачет» на слух — это когда соседние фразы начинаются на разной высоте, у них разный темп и разный
размах мелодии. Меряем по каждой фразе (границы — из таймингов слов Whisper):
  med  — средняя высота, полутоны относительно 100 Гц
  span — размах мелодии внутри фразы (90-й − 10-й перцентиль), полутоны
  rate — темп, слогов в секунду (гласные в тексте)
Итоговые числа: разброс med между фразами и средний скачок med между соседними фразами. Чем меньше, тем ровнее.

F0 — алгоритм YIN на numpy (без внешних библиотек).
"""
from __future__ import annotations

import wave

import numpy as np

VOWELS = set("аеёиоуыэюяaeiouy")


def read_mono(path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as w:
        sr, ch, n = w.getframerate(), w.getnchannels(), w.getnframes()
        x = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    return x, sr


def yin(x: np.ndarray, sr: int, fmin=60.0, fmax=400.0, hop=0.01, win=0.04, thresh=0.15) -> np.ndarray:
    """F0 по кадрам (Гц, 0 — нет голоса)."""
    if sr != 16000:                                   # упрощённый ресемплинг: линейная интерполяция
        t = np.arange(0, len(x) / sr, 1 / 16000)
        x = np.interp(t, np.arange(len(x)) / sr, x).astype(np.float32)
        sr = 16000
    W, H = int(win * sr), int(hop * sr)
    tmin, tmax = int(sr / fmax), int(sr / fmin)
    out = []
    for start in range(0, len(x) - W - tmax, H):
        fr = x[start:start + W + tmax]
        if np.sqrt(np.mean(fr[:W] ** 2)) < 0.01:      # тишина
            out.append(0.0)
            continue
        # разностная функция через автокорреляцию
        c2 = np.concatenate([[0.0], np.cumsum(fr.astype(np.float64) ** 2)])
        e_tau = c2[W:W + tmax + 1] - c2[:tmax + 1]
        d = c2[W] + e_tau - 2 * np.correlate(fr, fr[:W], "valid")[:tmax + 1]
        cmnd = np.ones_like(d)
        cs = np.cumsum(d[1:])
        cmnd[1:] = d[1:] * np.arange(1, len(d)) / np.maximum(cs, 1e-9)
        tau = next((t for t in range(tmin, tmax) if cmnd[t] < thresh and cmnd[t] <= cmnd[t + 1]), None)
        out.append(sr / tau if tau else 0.0)
    return np.array(out)


def phrases(words: list[dict]) -> list[tuple[float, float, str]]:
    """Фразы по таймингам слов: конец на . ! ? … или пауза > 0.35 с."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        if w["w"].rstrip().endswith((".", "!", "?", "…")) or not nxt or nxt["s"] - w["e"] > 0.35:
            out.append((cur[0]["s"], cur[-1]["e"], " ".join(x["w"] for x in cur)))
            cur = []
    return out


def analyze(path, words: list[dict]) -> dict:
    x, sr = read_mono(path)
    f0 = yin(x, sr)
    rows = []
    for s, e, text in phrases(words):
        seg = f0[int(s / 0.01):int(e / 0.01)]
        seg = seg[seg > 0]
        if len(seg) < 10:
            continue
        st = 12 * np.log2(seg / 100)
        syl = sum(c in VOWELS for c in text.lower())
        rows.append({"text": text, "med": float(np.median(st)), "span": float(np.percentile(st, 90) - np.percentile(st, 10)),
                     "rate": syl / max(0.3, e - s)})
    if not rows:
        return {"phrases": 0}
    med = np.array([r["med"] for r in rows])
    return {
        "phrases": len(rows),
        "pitch_sd": round(float(med.std()), 2),                       # разброс высоты между фразами, полутоны
        "pitch_jump": round(float(np.abs(np.diff(med)).mean()) if len(med) > 1 else 0.0, 2),   # средний скачок
        "span_sd": round(float(np.std([r["span"] for r in rows])), 2),
        "rate_sd": round(float(np.std([r["rate"] for r in rows])), 2),
        "rows": rows,
    }
