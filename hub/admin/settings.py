"""Настройки для админки: что можно менять, как показать и куда записать.

Правки пишутся в config.local.toml (поверх config.toml), сам config.toml с комментариями не трогаем.
Каждый этап — отдельный процесс, поэтому новые настройки действуют со следующего запуска этапа.
"""
from __future__ import annotations

import tomllib

from ..config import ROOT, load

LOCAL = ROOT / "config.local.toml"

# (ключ, подпись, тип, подсказка). Тип: model | voice | bool | int | float | str | text | choice:a,b
SPEC = [
    ("Модели — кто какую работу делает", [
        ("llm.model", "Модель по умолчанию", "model", "Если у роли пусто — берётся эта"),
        ("llm.roles.plan", "Размышление и план", "model?", "Самая важная роль: факты и структура ролика"),
        ("llm.roles.outline", "Сцены и реплики диктора", "model?", "JSON со сценами и текстом"),
        ("llm.roles.screen", "Экран сцены (по одной)", "model?", "Мелкая задача — подойдёт маленькая быстрая модель"),
        ("llm.roles.image_prompt", "Промпты картинок", "model?", "Мелкая задача"),
        ("llm.roles.fact_check", "Проверка фактов", "model?", "Лучше сильная модель"),
        ("llm.roles.vision", "Зрение (сверка картинок)", "model?", "Модель с vision: qwen3.5:9b-vision (та же 9B + проектор)"),
        ("llm.roles.chat", "Чат и агенты", "model?", ""),
        ("llm.roles.coder", "Код своих сцен", "model?", ""),
    ]),
    ("Сценарий", [
        ("llm.split_tasks", "Мелкими задачами", "bool", "План → сцены → экран каждой сцены отдельно: меньше галлюцинаций"),
        ("llm.think_script", "Размышление перед планом", "bool", "Точнее факты, +30–60 с"),
        ("llm.think_budget", "Бюджет размышления, токенов", "int", "2500 у 9B ≈ 30 с"),
        ("llm.fact_check", "Проверка фактов", "bool", "Второй проход «научного редактора»"),
        ("llm.script_ctx", "Контекст, токенов", "int", "Больше — дольше и больше видеопамяти"),
        ("language", "Язык", "choice:ru,en", ""),
    ]),
    ("Голос", [
        ("tts.voice", "Голос", "voice", "VoxCPM2 — интонация по смыслу и манера каждой сцены (Apache 2.0). Silero — мгновенный, но шипит и только некоммерческий"),
        ("sound.voice_clean", "Очистка голоса", "choice:auto,bright,clean,", "auto: де-эссер и срез шипения для Silero/Qwen, лёгкий шумодав для VoxCPM2; пусто — выкл"),
        ("tts.vox_continuation", "VoxCPM2: продолжать образец", "bool", "Тембр точнее, но манера сцен слабее"),
        ("tts.temperature", "Температура (Qwen3-TTS)", "float", "Ниже 0.5 модель зацикливается; 0.6 — ровно"),
        ("tts.top_p", "top_p (Qwen3-TTS)", "float", ""),
        ("tts.seed", "Seed (Qwen3-TTS)", "int", "Один seed — одна манера между дублями"),
        ("tts.one_take", "Одним дублем (Qwen3-TTS)", "bool", "Весь текст разом, потом нарезка по Whisper"),
        ("tts.instruct", "Манера речи (Qwen3-TTS)", "text", "Только для встроенных голосов Qwen"),
    ]),
    ("Звуковые эффекты", [
        ("sound.sfx", "Эффекты под анимацию", "bool", "Вжух на переходах, чпок пунктов, тики счётчиков, удар заголовка — по таймингам движка"),
        ("sound.sfx_level", "Громкость эффектов, дБ", "float", "От громкости речи: −4 — под голосом, 0 — вровень, −10 — едва слышно"),
    ]),
    ("Видео", [
        ("video.width", "Ширина", "int", "1080×1920 — Shorts/Reels"),
        ("video.height", "Высота", "int", ""),
        ("video.fps", "Кадров в секунду", "int", ""),
        ("video.workers", "Вкладок рендера", "int", "Параллельных вкладок Chrome"),
        ("video.vo_lead", "Пауза перед репликой, с", "float", ""),
        ("video.vo_tail", "Пауза после реплики, с", "float", ""),
        ("video.music", "Фоновая музыка", "str", "Путь к файлу; пусто — без музыки"),
        ("image.style_suffix", "Стиль картинок", "text", "Добавляется к каждому промпту"),
        ("image.check", "Сверять картинки со сценой", "bool", "Зрение смотрит кадр; не про то — перерисовать с исправленным промптом"),
        ("image.check_retries", "Попыток перерисовки", "int", "Каждая ~20 с; остаётся лучший по оценке вариант"),
        ("image.check_min", "Порог совпадения, 0–10", "int", "Ниже — перерисовать. 6 — по теме и понятно"),
    ]),
]
KEYS = {k: t for _, items in SPEC for k, _, t, _ in items}


def get(cfg: dict, key: str):
    cur = cfg
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set(d: dict, key: str, value):
    parts = key.split(".")
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = value


def _coerce(t: str, v):
    t = t.rstrip("?")
    if t == "bool":
        return v in (True, "true", "1", 1, "on")
    if t == "int":
        return int(float(v))
    if t == "float":
        return float(v)
    return str(v)


def local() -> dict:
    try:
        return tomllib.loads(LOCAL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def update(changes: dict) -> dict:
    """changes = {"tts.voice": "silero:baya", ...} → config.local.toml. Возвращает новый эффективный конфиг."""
    data = local()
    for k, v in changes.items():
        if k not in KEYS:
            raise ValueError(f"неизвестная настройка: {k}")
        _set(data, k, _coerce(KEYS[k], v))
    LOCAL.write_text(dumps(data), encoding="utf-8")       # без BOM: tomllib его не принимает
    return load()


def _val(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{s}"'


def dumps(data: dict) -> str:
    """Простой TOML: скаляры и вложенные таблицы (этого хватает для настроек)."""
    out = ["# Личные настройки поверх config.toml (пишет админка: python -m hub admin)", ""]

    def table(d: dict, prefix: str):
        scal = {k: v for k, v in d.items() if not isinstance(v, dict)}
        if prefix and scal:
            out.append(f"[{prefix}]")
        for k, v in scal.items():
            out.append(f"{k} = {_val(v)}")
        if scal:
            out.append("")
        for k, v in d.items():
            if isinstance(v, dict):
                table(v, f"{prefix}.{k}" if prefix else k)
    table(data, "")
    return "\n".join(out).rstrip() + "\n"


def view(cfg: dict) -> list[dict]:
    loc = local()
    return [{"title": title, "items": [{"key": k, "label": label, "type": t, "hint": hint, "value": get(cfg, k),
                                         "local": get(loc, k) is not None} for k, label, t, hint in items]}
            for title, items in SPEC]
