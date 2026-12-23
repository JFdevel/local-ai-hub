"""Звуковые эффекты фильма: синтез на чистом Python (без сэмплов и лицензий) и дорожка по событиям движка.

Движок film.html знает, когда что появляется на экране (пункты привязаны к словам диктора), и отдаёт список
событий window.soundCues() → renders/cues.json: [{kind, t, dur?, pitch?, gain?, pan?, pan2?, n?, i?}].
Здесь каждое событие превращается в короткий звук и кладётся на стерео-дорожку audio/sfx.wav;
audio.mix() сводит её под голос.

Звуки (kind):
  whoosh — переход сцены: шум через полосовой фильтр, частота плывёт вверх-вниз, панорама слева направо
  swish  — короткий «вжух» (карточка влетает, стрелка, склейка)
  soft   — тихий воздух (подзаголовок)
  pop    — «чпок» появления пункта (стикер, карточка, чип); pitch — высота (пункты идут по пентатонике вверх)
  tick   — щелчок (отметка таймлайна)
  count  — счётчик: серия тиков, ускоряющаяся как ease-out анимации числа, высота растёт
  ding   — колокольчик, когда число досчитало
  thud   — мягкий удар (заголовок, картинка приземлилась)
  type   — стук клавиш (вопрос печатается)
"""
from __future__ import annotations

import array
import math
import random
import wave
from pathlib import Path

SR = 48000
TAU = 2 * math.pi

# Базовая громкость видов относительно друг друга (общий уровень — level_db в build_track).
GAIN = {"whoosh": 0.5, "swish": 0.45, "soft": 0.4, "pop": 1.0, "tick": 0.8, "count": 0.6, "ding": 0.7,
        "thud": 0.7, "type": 1.0}


def _n(sec: float) -> int:
    return max(1, int(sec * SR))


def _noise(rnd: random.Random, n: int) -> list[float]:
    return [rnd.uniform(-1, 1) for _ in range(n)]


def pop(pitch=1.0, rnd=None) -> list[float]:
    """Короткий тон с быстрым падением высоты + щелчок атаки."""
    rnd = rnd or random.Random(1)
    n, f0, ph, out = _n(0.14), 430 * pitch, 0.0, []
    for i in range(n):
        t = i / SR
        ph += TAU * f0 * (1 + 1.3 * math.exp(-t / 0.011)) / SR
        a = math.exp(-t / 0.038) * (1 - math.exp(-t / 0.0007))
        out.append(a * (math.sin(ph) + 0.22 * math.sin(2 * ph)) + 0.35 * rnd.uniform(-1, 1) * math.exp(-t / 0.0012))
    return out


def tick(pitch=1.0, rnd=None) -> list[float]:
    rnd = rnd or random.Random(2)
    n, f = _n(0.05), 2300 * pitch
    return [math.exp(-i / SR / 0.007) * math.sin(TAU * f * i / SR) + 0.5 * rnd.uniform(-1, 1) * math.exp(-i / SR / 0.0009)
            for i in range(n)]


def blip(pitch=1.0) -> list[float]:
    """«Цифровой» тик счётчика: синус + немного третьей гармоники."""
    n, f = _n(0.035), 1150 * pitch
    out = []
    for i in range(n):
        t = i / SR
        ph = TAU * f * t
        out.append(math.exp(-t / 0.009) * (1 - math.exp(-t / 0.0004)) * (math.sin(ph) + 0.22 * math.sin(3 * ph)))
    return out


def ding(pitch=1.0) -> list[float]:
    n, f = _n(0.9), 880 * pitch
    parts = [(1.0, 1.0, 0.42), (2.01, 0.42, 0.24), (3.03, 0.22, 0.12), (4.2, 0.1, 0.07)]
    return [(1 - math.exp(-i / SR / 0.0015)) * sum(a * math.exp(-i / SR / d) * math.sin(TAU * f * m * i / SR)
                                                   for m, a, d in parts) / 1.6 for i in range(n)]


def thud(pitch=1.0, rnd=None) -> list[float]:
    """Низкий удар с падением высоты, мягкое насыщение, приглушённый шумовой транзиент."""
    rnd = rnd or random.Random(3)
    n, ph, lp, out = _n(0.42), 0.0, 0.0, []
    for i in range(n):
        t = i / SR
        ph += TAU * (44 + 80 * math.exp(-t / 0.045)) * pitch / SR
        lp += 0.06 * (rnd.uniform(-1, 1) - lp)
        a = math.exp(-t / 0.12) * (1 - math.exp(-t / 0.0015))
        out.append(a * math.tanh(1.7 * math.sin(ph)) + 1.4 * lp * math.exp(-t / 0.012))
    return out


def whoosh(dur=0.6, lo=300.0, hi=2400.0, end=800.0, q=0.9, rnd=None) -> list[float]:
    """Шум через резонансный полосовой фильтр (state variable), центр плывёт lo → hi → end, огибающая-горб."""
    rnd = rnd or random.Random(4)
    n = _n(dur)
    low = band = low2 = band2 = 0.0           # два полосовых фильтра подряд: крутые скаты, «воздух», а не шипение
    out = []
    peak = 0.58
    for i in range(n):
        u = i / n
        if u < peak:
            k = u / peak
            fc = lo * (hi / lo) ** (k * k)
            env = math.sin(math.pi / 2 * k) ** 2
        else:
            k = (u - peak) / (1 - peak)
            fc = hi * (end / hi) ** k
            env = (1 - k) ** 2
        f1 = 2 * math.sin(math.pi * min(fc, SR / 7) / SR)
        x = rnd.uniform(-1, 1)
        low += f1 * band
        band += f1 * (x - low - q * band)
        low2 += f1 * band2
        band2 += f1 * (band - low2 - q * band2)
        out.append(env * band2)
    return out


def key(rnd: random.Random) -> list[float]:
    """Стук клавиши: щелчок + глухой «корпус»."""
    n = _n(0.03)
    low = band = 0.0
    f1 = 2 * math.sin(math.pi * rnd.uniform(2800, 4200) / SR)
    body = rnd.uniform(140, 200)
    out = []
    for i in range(n):
        t = i / SR
        x = rnd.uniform(-1, 1) * math.exp(-t / 0.0045)
        low += f1 * band
        band += f1 * (x - low - 0.7 * band)
        out.append(band * 1.2 + 0.6 * math.exp(-t / 0.01) * math.sin(TAU * body * t))
    return out


def _norm(sig: list[float]) -> list[float]:
    m = max((abs(x) for x in sig), default=0) or 1
    return [x / m for x in sig]


def _ease_out_inv(y: float) -> float:
    """Обратная к ease-out (1 − (1 − k)³): когда анимированное число проходит долю y."""
    return 1 - (1 - y) ** (1 / 3)


def expand(cues: list[dict], seed: int = 7) -> list[tuple]:
    """События движка → элементарные звуки (t, name, pitch, gain, pan, pan2, dur)."""
    rnd = random.Random(seed)
    out = []
    for c in cues:
        kind, t = c.get("kind"), float(c.get("t", 0))
        g = float(c.get("gain", 1)) * GAIN.get(kind, 0.5)
        p = float(c.get("pitch", 1))
        pan = float(c.get("pan", rnd.uniform(-0.25, 0.25)))
        dur = float(c.get("dur", 0) or 0)
        if kind == "count":
            dur = dur or 1.0
            steps = int(max(6, min(22, dur * 15)))
            for j in range(1, steps + 1):
                y = j / steps
                out.append((t + dur * _ease_out_inv(y) * 0.97, "blip", p * (1 + 0.85 * y), g * (0.6 + 0.4 * y), pan, pan, 0))
        elif kind == "type":
            n = int(c.get("n", 10))
            dur = dur or 0.8
            n = max(1, min(n, int(dur * 22)))
            for j in range(n):
                tt = t + dur * (j + rnd.uniform(-0.2, 0.2)) / n
                out.append((tt, "key", 1.0, g * rnd.uniform(0.6, 1.0), pan + rnd.uniform(-0.2, 0.2), None, 0))
        elif kind in ("whoosh", "swish", "soft"):
            d = dur or {"whoosh": 0.6, "swish": 0.26, "soft": 0.32}[kind]
            out.append((t, kind, p, g, pan, float(c.get("pan2", pan)), d))
        elif kind in ("pop", "tick", "ding", "thud"):
            out.append((t, kind, p, g, pan, pan, 0))
    out.sort(key=lambda e: e[0])
    # одинаковые звуки впритык (два элемента разом) — второй тише, совсем рядом — пропускаем
    last: dict[str, float] = {}
    kept = []
    for e in out:
        dt = e[0] - last.get(e[1], -9)
        if dt < 0.025 and e[1] not in ("blip", "key"):
            continue
        if dt < 0.08 and e[1] not in ("blip", "key"):
            e = (*e[:3], e[3] * 0.6, *e[4:])
        last[e[1]] = e[0]
        kept.append(e)
    return kept


def _sound(name: str, pitch: float, dur: float, rnd: random.Random, cache: dict) -> list[float]:
    if name == "key":                         # каждая клавиша своя
        return _norm(key(rnd))
    ck = (name, round(pitch, 3), round(dur, 2))
    if ck not in cache:
        if name == "pop":
            s = pop(pitch)
        elif name == "tick":
            s = tick(pitch)
        elif name == "blip":
            s = blip(pitch)
        elif name == "ding":
            s = ding(pitch)
        elif name == "thud":
            s = thud(pitch)
        elif name == "whoosh":
            s = whoosh(dur, 260 * pitch, 2000 * pitch, 600 * pitch, 0.7, random.Random(len(cache) + 11))
        elif name == "swish":
            s = whoosh(dur, 800 * pitch, 3800 * pitch, 1600 * pitch, 0.8, random.Random(len(cache) + 23))
        else:                                 # soft
            s = whoosh(dur, 1600 * pitch, 4800 * pitch, 2800 * pitch, 0.9, random.Random(len(cache) + 37))
        cache[ck] = _norm(s)
    return cache[ck]


def peak_of(path: Path) -> float:
    """Пик WAV s16 (0..1)."""
    with wave.open(str(path), "rb") as w:
        data = array.array("h", w.readframes(w.getnframes()))
    return (max(max(data, default=0), -min(data, default=0)) / 32768) if data else 0.0


WIN = SR // 10                                # окно громкости 100 мс


def _windows_db(chans: list, n: int, scale: float = 1.0) -> list[float]:
    """Громкость (RMS, дБ) по окнам 100 мс; каналы суммируются по энергии."""
    out = []
    for o in range(0, n - WIN + 1, WIN):
        e = 0.0
        for c in chans:
            e += sum(x * x for x in c[o:o + WIN])
        out.append(10 * math.log10(e * scale * scale / (WIN * len(chans)) + 1e-12))
    return out


def speech_db(path: Path) -> float | None:
    """Медианная громкость речи: RMS окон 100 мс, где голос звучит (тише −45 дБ — паузы)."""
    with wave.open(str(path), "rb") as w:
        ch, data = w.getnchannels(), array.array("h", w.readframes(w.getnframes()))
    mono = data[::ch] if ch > 1 else data
    act = sorted(x for x in _windows_db([mono], len(mono), 1 / 32768) if x > -45)
    return act[len(act) // 2] if act else None


def build_track(cues: list[dict], duration: float, out: Path, ref: Path | None = None, level_db: float = -4.0,
                seed: int = 7) -> Path | None:
    """События → стерео WAV 48 кГц. Громкость: самое громкое событие (RMS 100 мс) = медианная громкость речи
    из ref + level_db (−4 — эффекты под голосом, 0 — вровень). Без голоса — от −24 дБ."""
    events = expand(cues, seed)
    if not events:
        return None
    n = int(duration * SR) + 1
    L = array.array("f", bytes(4 * n))
    R = array.array("f", bytes(4 * n))
    rnd, cache = random.Random(seed + 1), {}
    for t, name, pitch, gain, pan, pan2, dur in events:
        sig = _sound(name, pitch, dur, rnd, cache)
        o = int(t * SR)
        if o >= n:
            continue
        if o < 0:
            sig, o = sig[-o:], 0
        m = min(len(sig), n - o)
        if pan2 is None or pan2 == pan:
            a = (max(-1.0, min(1.0, pan)) + 1) * math.pi / 4
            gl, gr = gain * math.cos(a), gain * math.sin(a)
            for i in range(m):
                L[o + i] += sig[i] * gl
                R[o + i] += sig[i] * gr
        else:                                 # панорама едет (переход «панель» слева направо)
            for i in range(m):
                a = (max(-1.0, min(1.0, pan + (pan2 - pan) * i / m)) + 1) * math.pi / 4
                L[o + i] += sig[i] * gain * math.cos(a)
                R[o + i] += sig[i] * gain * math.sin(a)
    peak = max(max(map(abs, L)), max(map(abs, R))) or 1.0
    loud = max(_windows_db([L, R], n), default=-60)
    base = speech_db(ref) if ref and ref.exists() else None
    k = 10 ** (((base if base is not None else -24) + level_db - loud) / 20)
    k = min(k, 0.97 / peak)                   # без клиппинга
    pcm = array.array("h", bytes(4 * n))
    for i in range(n):
        pcm[2 * i] = max(-32767, min(32767, int(L[i] * k * 32767)))
        pcm[2 * i + 1] = max(-32767, min(32767, int(R[i] * k * 32767)))
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return out
