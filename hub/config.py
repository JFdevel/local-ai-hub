"""Загрузка config.toml (корень проекта) + config.local.toml поверх него (личные правки, не в git)."""
from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load() -> dict:
    cfg: dict = {}
    for name in ("config.toml", "config.local.toml"):
        p = ROOT / name
        if p.exists():
            cfg = _merge(cfg, tomllib.loads(p.read_text(encoding="utf-8")))
    return cfg


CFG = load()
