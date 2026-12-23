"""Локальная LLM через Ollama. Чат, структурированный JSON по схеме, выгрузка из видеопамяти.

Ollama также отдаёт OpenAI-совместимый API на /v1 — его можно использовать из любых агентов и пет-проектов:
    base_url="http://127.0.0.1:11434/v1", api_key="ollama"
"""
from __future__ import annotations

import json

import httpx

from ..config import CFG

C = CFG.get("llm", {})
URL = C.get("url", "http://127.0.0.1:11434")


# Роли: какая модель делает какую работу. Пусто — модель по умолчанию ([llm] model). Настраивается в админке.
ROLES = {
    "plan": "Сценарий: размышление и план (сильная модель)",
    "outline": "Сцены и текст диктора (JSON)",
    "screen": "Экран сцены — заголовки и данные, по одной сцене (можно маленькую)",
    "image_prompt": "Промпты для картинок (можно маленькую)",
    "fact_check": "Проверка фактов (сильная модель)",
    "vision": "Зрение: смотрит картинки и сверяет со сценой (нужна модель с vision)",
    "chat": "Чат и агенты",
    "coder": "Код своих сцен",
}


def has_vision(name: str) -> bool:
    try:
        return "vision" in httpx.post(f"{URL}/api/show", json={"model": name}, timeout=10).json().get("capabilities", [])
    except (httpx.HTTPError, ValueError):
        return False


def role(name: str) -> str:
    r = (C.get("roles") or {}).get(name) or ""
    if not r and name in ("plan", "outline", "fact_check"):
        r = C.get("script_model", "")                       # старые настройки
    if not r and name == "coder":
        r = C.get("coder_model", "")
    if not r and name == "vision":                          # та же 9B с проектором картинок (setup.ps1 -Llm)
        r = "qwen3.5:9b-vision"
    return r or C.get("model", "qwen3.5:9b")


def models() -> list[dict]:
    """Модели, установленные в Ollama: [{name, size_gb, params}]."""
    try:
        r = httpx.get(f"{URL}/api/tags", timeout=5)
        r.raise_for_status()
    except httpx.HTTPError:
        return []
    return [{"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1),
             "params": m.get("details", {}).get("parameter_size", "")} for m in r.json().get("models", [])]


def available() -> bool:
    try:
        return httpx.get(f"{URL}/api/version", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def chat(messages: list[dict], model: str | None = None, schema: dict | None = None,
         temperature: float | None = None, think: bool = False, num_ctx: int | None = None) -> str:
    body = {
        "model": model or C.get("model"),
        "messages": messages,
        "stream": False,
        "think": think,
        "options": {"temperature": C.get("temperature", 0.7) if temperature is None else temperature,
                    "num_ctx": num_ctx or C.get("num_ctx", 16384)},
    }
    if schema:
        body["format"] = schema          # structured outputs: ответ строго по JSON-схеме
    r = httpx.post(f"{URL}/api/chat", json=body, timeout=3600)     # большая модель частично на CPU — минуты
    r.raise_for_status()
    return r.json()["message"]["content"]


def stream(messages: list[dict], model: str | None = None, schema: dict | None = None, temperature: float | None = None,
           think: bool = False, num_ctx: int | None = None, on_tokens=None, think_budget: int | None = None):
    """Как chat, но потоком: on_tokens(kind, n) после каждого токена (kind = "thinking" | "content") — для прогресса.
    think_budget — сколько токенов модели можно «думать»; если больше, поток обрывается (cut=True), а продумать
    остальное можно уже без размышления, передав модели её заметки. Возвращает (content, thinking, cut)."""
    body = {
        "model": model or C.get("model"), "messages": messages, "stream": True, "think": think,
        "options": {"temperature": C.get("temperature", 0.7) if temperature is None else temperature,
                    "num_ctx": num_ctx or C.get("num_ctx", 16384)},
    }
    if schema:
        body["format"] = schema
    content, thinking, n = [], [], {"thinking": 0, "content": 0}
    with httpx.stream("POST", f"{URL}/api/chat", json=body, timeout=httpx.Timeout(3600, connect=10)) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            msg = json.loads(line)
            m = msg.get("message") or {}
            for kind, buf in (("thinking", thinking), ("content", content)):
                if m.get(kind):
                    buf.append(m[kind])
                    n[kind] += 1
                    if on_tokens:
                        on_tokens(kind, n[kind])
            if think_budget and n["thinking"] >= think_budget and not content:
                return "", "".join(thinking), True
            if msg.get("done"):
                break
    return "".join(content), "".join(thinking), False


def chat_json(messages: list[dict], schema: dict, **kw) -> dict:
    return json.loads(chat(messages, schema=schema, **kw))


def loaded() -> list[str]:
    try:
        return [m["name"] for m in httpx.get(f"{URL}/api/ps", timeout=3).json().get("models", [])]
    except httpx.HTTPError:
        return []


def unload() -> None:
    """Выгрузить все модели из видеопамяти (keep_alive=0)."""
    for name in loaded():
        try:
            httpx.post(f"{URL}/api/generate", json={"model": name, "keep_alive": 0}, timeout=30)
        except httpx.HTTPError:
            pass
