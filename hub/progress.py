"""Прогресс долгих шагов: «[3/7] озвучка 45% · ~1 мин» в консоли.

Где можно — по факту (токены LLM, кадры рендера). Где нельзя (TTS, генерация картинки) — по времени: ожидаемая
длительность = объём × скорость с прошлых запусков (tools/rates.json, учится сама), процент помечается «≈».
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from contextlib import contextmanager

from .config import ROOT

RATES = ROOT / "tools" / "rates.json"
DEFAULT_RATES = {           # секунд на единицу работы, стартовые значения для RTX 5070
    "tts_char": 0.12,       # секунды на символ текста в пакетной озвучке
    "image": 20.0,          # секунды на картинку
    "llm_token": 0.25,      # секунды на токен большой модели (~4 ток/с)
}
_stage = {"n": 0, "total": 0, "name": ""}
_last = {"t": 0.0, "pct": -100}


def _rates() -> dict:
    try:
        return {**DEFAULT_RATES, **json.loads(RATES.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return dict(DEFAULT_RATES)


def learn(key: str, seconds: float, units: float):
    """Запомнить фактическую скорость (сглаженно), чтобы следующая оценка была точнее."""
    if units <= 0 or seconds <= 0:
        return
    r = _rates()
    r[key] = round(0.5 * r.get(key, seconds / units) + 0.5 * seconds / units, 4)
    try:
        RATES.write_text(json.dumps(r, indent=2), encoding="utf-8")
    except OSError:
        pass


def rate(key: str) -> float:
    return _rates().get(key, 1.0)


STATUS = os.environ.get("HUB_PROGRESS")      # файл, куда админка смотрит за ходом этапа (JSON)
_file = {"t": 0.0}


def _write(pct: float | None, detail: str, eta: float | None, approx: bool, force: bool):
    if not STATUS:
        return
    now = time.time()
    if not force and now - _file["t"] < 1:
        return
    _file["t"] = now
    try:
        tmp = STATUS + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"stage": _stage["name"], "n": _stage["n"], "total": _stage["total"], "pct": pct,
                       "detail": detail, "eta": eta, "approx": approx, "t": now}, f, ensure_ascii=False)
        os.replace(tmp, STATUS)
    except OSError:
        pass


def stage(n: int, total: int, name: str):
    _stage.update(n=n, total=total, name=name)
    _last.update(t=0.0, pct=-100)
    print(f"\n[{n}/{total}] {name}", flush=True)
    _write(0, "", None, False, True)


def _fmt_eta(s: float) -> str:
    return f"~{s:.0f} с" if s < 90 else f"~{s / 60:.0f} мин"


def report(pct: float, detail: str = "", eta: float | None = None, approx: bool = False, force: bool = False):
    """Печатает строку прогресса не чаще раза в 10 с или при шаге ≥10%, чтобы лог оставался читаемым."""
    pct = max(0.0, min(100.0, pct))
    _write(pct, detail, eta, approx, force or pct >= 100)
    now = time.time()
    if not force and pct < 100 and now - _last["t"] < 10 and pct - _last["pct"] < 10:
        return
    _last.update(t=now, pct=pct)
    head = f"[{_stage['n']}/{_stage['total']}] {_stage['name']}" if _stage["total"] else ""
    tail = " · ".join(x for x in [detail, _fmt_eta(eta) if eta and pct < 100 else ""] if x)
    print(f"  {head} {'≈' if approx else ''}{pct:.0f}%" + (f" · {tail}" if tail else ""), flush=True)
    sys.stdout.flush()


@contextmanager
def timed(key: str, units: float, detail: str = "", lo: float = 0, hi: float = 100):
    """Шаг без обратной связи: процент по времени относительно ожидаемого (lo..hi — доля общего прогресса шага).
    По завершении запоминает фактическую скорость."""
    expected = max(1.0, units * rate(key))
    t0 = time.time()
    stop = threading.Event()

    def tick():
        while not stop.wait(5):
            el = time.time() - t0
            k = min(0.97, el / expected)
            report(lo + (hi - lo) * k, detail, eta=max(0.0, expected - el), approx=True)

    th = threading.Thread(target=tick, daemon=True)
    th.start()
    try:
        yield
    finally:
        stop.set()
        th.join(timeout=1)
    learn(key, time.time() - t0, units)
    report(hi, detail, force=True)
