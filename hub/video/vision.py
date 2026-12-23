"""Зрение: модель смотрит готовую картинку и сверяет её со сценой.

Картинку рисует одна модель по промпту, который написала другая, — смысл по дороге теряется («молекулы» → капли на
стекле). Поэтому после генерации: описание того, что реально видно → оценка, показывает ли кадр то, о чём говорит
диктор → если нет, исправленный промпт и перерисовка.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

from ..services import llm

DESCRIBE = ("Опиши по-русски в 1–2 предложениях, что изображено: главный объект, сцена, что бросается в глаза. "
            "Только то, что действительно видно.")

JUDGE = """Ты — редактор коротких познавательных видео. Сцена: картинка на экране и голос диктора одновременно.
Тебе дают: что задумано показать, что говорит диктор, промпт, по которому рисовали, и описание того, что получилось.
Оцени match от 0 до 10: зритель за секунду поймёт, что картинка — про то, о чём говорит диктор? problem — по-русски, одно предложение.
10 — показан именно этот предмет/явление; 6 — по теме и понятно, хотя не буквально; 3 — по теме, но про другое;
0 — не связано или нелепо (уродливые руки, лишний текст, коллаж — тоже 0–3).
Если match < 6 — напиши новый английский промпт (20–40 слов, один кадр, главный объект первым, без текста в кадре),
который исправит проблему. Ответ — JSON."""

SCHEMA = {"type": "object", "properties": {
    "match": {"type": "integer", "minimum": 0, "maximum": 10},
    "problem": {"type": "string"},
    "image_prompt": {"type": "string"}},
    "required": ["match", "problem", "image_prompt"]}


def model() -> str | None:
    m = llm.role("vision")
    return m if llm.has_vision(m) else None


def describe(img: Path, m: str) -> str:
    b = base64.b64encode(img.read_bytes()).decode()
    return llm.chat([{"role": "user", "content": DESCRIBE, "images": [b]}], model=m, temperature=0.2, num_ctx=4096).strip()


def check(sc: dict, img: Path, m: str, idea: str = "") -> dict:
    """→ {"desc", "match", "problem", "image_prompt"}"""
    desc = describe(img, m)
    ask = (f"Тема ролика: {idea}\nЗадумано показать: {sc.get('visual') or sc.get('heading', '')}\n"
           f"Диктор говорит: «{sc.get('narration', '')}»\nПромпт: {sc.get('image_prompt', '')}\nПолучилось: {desc}")
    try:
        v = json.loads(llm.chat([{"role": "system", "content": JUDGE}, {"role": "user", "content": ask}], model=m,
                                schema=SCHEMA, temperature=0.2, num_ctx=4096))
    except (ValueError, KeyError):
        v = {"match": 10, "problem": "", "image_prompt": ""}
    v["desc"] = desc
    return v
