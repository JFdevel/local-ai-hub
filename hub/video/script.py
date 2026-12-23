"""Идея → сценарий фильма (JSON) через локальную LLM со строгой JSON-схемой."""
from __future__ import annotations

import json
import re
import time

from .. import progress
from ..config import CFG
from ..services import llm

LAYOUTS = ["title", "statement", "question", "bullets", "stat", "bars", "compare", "timeline", "steps", "chips",
           "quote", "image", "people"]
CAMERAS = ["push-in", "pull-out", "pan-left", "pan-right", "tilt-up", "static"]
TRANSITIONS = ["cut", "panel", "slide", "zoom", "fade"]
THEMES = ["ink", "volt", "chalk", "ember"]   # темы движка film.html
# макеты, которым нужны пункты items: (минимум, максимум)
NEED_ITEMS = {"bullets": (2, 5), "bars": (2, 6), "compare": (2, 2), "timeline": (2, 6), "steps": (2, 5), "chips": (2, 8)}
INFOGRAPHIC = {"stat", "bars", "compare", "timeline", "steps", "chips", "bullets"}

SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "logline": {"type": "string"},
        "style": {"type": "object", "properties": {
            "theme": {"type": "string", "enum": THEMES}, "mood": {"type": "string"}},
            "required": ["theme", "mood"]},
        "scenes": {"type": "array", "minItems": 3, "items": {"type": "object", "properties": {
            "layout": {"type": "string", "enum": LAYOUTS},
            "narration": {"type": "string"},
            "kicker": {"type": "string"},
            "heading": {"type": "string"},
            "highlight": {"type": "string"},
            "text": {"type": "string"},
            "icon": {"type": "string"},
            "items": {"type": "array", "items": {"type": "object", "properties": {
                "label": {"type": "string"}, "value": {"type": "number"}, "note": {"type": "string"}},
                "required": ["label", "value", "note"]}},
            "value": {"type": "number"}, "prefix": {"type": "string"}, "suffix": {"type": "string"},
            "author": {"type": "string"},
            "image_prompt": {"type": "string"},
            "camera": {"type": "string", "enum": CAMERAS},
            "transition": {"type": "string", "enum": TRANSITIONS},
        # Все поля обязательны: при генерации по схеме модель пропускает необязательные (items, value, image_prompt),
        # и инфографика из плана теряется. Неприменимые поля — пустые: "", [], 0.
        }, "required": ["layout", "narration", "kicker", "heading", "highlight", "text", "icon", "items", "value",
                        "prefix", "suffix", "author", "image_prompt", "camera", "transition"]}},
    },
    "required": ["title", "logline", "style", "scenes"],
}

SYSTEM = """Ты — сценарист и моушн-дизайнер коротких вертикальных видео (Shorts, Reels): научпоп, explainer, факты.
Видео — это живая инфографика: текст, числа, схемы и диаграммы, которые появляются под голос диктора.
По идее пользователя напиши сценарий из сцен.

КАРТИНКА И ГОЛОС — ОДНО ЦЕЛОЕ. Каждую сцену придумывай с того, что зритель ВИДИТ (visual): конкретный предмет,
персонаж, сравнение или метафора («стена из писем с отказами», «резюме, где по одному ставятся галочки», «два брата
за одним столом»). Диктор говорит именно о том, что на экране: слова на экране (заголовок, подписи пунктов) — это
слова, которые он произносит, в том же порядке. Конкретный пример или персонаж лучше абстрактного факта.

ТЕКСТ ДИКТОРА (narration, язык {lang}):
- Хук в первой сцене: вопрос или неожиданный факт, сразу по делу. Никаких «Привет», «Сегодня мы поговорим», «Давайте разберёмся».
- Одна мысль на сцену, 1–2 коротких предложения (8–25 слов). Каждая сцена продвигает историю; сцены связаны
  («но», «поэтому», «и вот», «а теперь»), всё вместе звучит как один связный рассказ, а не список фактов.
- Пиши для уха: простые предложения по 6–14 слов, без канцелярита, без причастных оборотов, без скобок и списков,
  без тире-конструкций «это не X — это Y». Сокращения и символы расшифровывай: «в пять раз», «семьсот нанометров»;
  числа — словами в правильном падеже. Ровный уверенный тон, без восклицаний подряд.
- Финал — вывод или неожиданный поворот, а не «спасибо за просмотр». Если в идее путь «от A до B», последняя сцена — это B.
- Факты: только те, в которых ты уверен. Сомневаешься в детали (дата, цифра, имя) — скажи общее, без неё.
- Проверь грамматику: род, падеж и согласование каждого слова.

ЭКРАН — у каждой сцены:
- kicker — маленькая надпись над заголовком, 2–5 слов в нижнем регистре: о чём сцена («вы спрашиваете»,
  «главная причина», «что происходит внутри»).
- heading — главный текст на экране, 2–7 слов, не повторяет narration дословно. highlight — одно-два слова из heading,
  которые выделить цветом (ключевое слово).
- icon — один подходящий эмодзи (для title, statement, stat), иначе пусто.
- layout — макет; выбирай тот, что лучше всего ПОКАЗЫВАЕТ мысль:
  question — вопрос печатается в поле ввода (хук); title — крупный заголовок (начало или финал);
  statement — одна крупная мысль; stat — одно важное число value + prefix/suffix (%, ×, лет, км) и подпись heading;
  bars — сравнение нескольких величин: items с label и value (2–6 шт., одна единица измерения в suffix);
  compare — два варианта друг против друга: ровно 2 items (label, value, note);
  timeline — события по времени: items, label = год или этап, note = что произошло (2–6 шт.);
  steps — процесс или цепочка причин: items с короткими label (2–5 шт.);
  chips — набор понятий, частей целого, примеров: items с короткими label (2–8 шт., value — если есть число);
  bullets — список свойств или советов: items (2–4 шт., label + note);
  quote — цитата в text + author (только реальная и известная);
  image — картинка-карточка в кадре, когда без фото не понять, как это выглядит.
- Минимум половина сцен — инфографика (stat, bars, compare, timeline, steps, chips, bullets). Числа — только реальные.
- image — не больше {max_images} на весь фильм. image_prompt (НА АНГЛИЙСКОМ) пиши ТОЛЬКО для layout=image: конкретный
  предмет, место, свет, ракурс; без текста в кадре; один сюжет, никаких коллажей, сеток, «до и после».
- Не ставь два одинаковых макета подряд. camera и transition разнообразь (panel — фирменный основной переход, иногда slide/zoom), первая сцена cut.
- style.theme — оформление под настроение темы: ink (тёмная, кислотно-салатовый акцент: наука, техника, факты),
  volt (ярко-синяя, жёлтый акцент: энергичное, новости, лайфхаки), chalk (светлая, красный и синий: история,
  объяснения, «школа»), ember (тёмно-фиолетовая, оранжевый: космос, загадки, драма). mood — 3–5 слов.
- Только обычный текст: никаких HTML-тегов, Markdown, цветов и звёздочек. Ключевое слово выделяется полем highlight.
- Заполняй все поля каждой сцены; если поле макету не нужно — пустая строка, [] или 0. Данные для макета
  (items, value, suffix, image_prompt) обязательны, иначе сцена не покажет инфографику.
- Длительность видео ~{seconds} секунд: ровно {n} сцен."""


CHECK = """Ты — научный редактор коротких познавательных роликов. Тебе дают сценарий в JSON. Проверь каждое утверждение
и каждое число в narration, heading, text, items (label, value, note), value, suffix.
- Неверный факт или число — замени на верное. Если точного числа не знаешь — скажи общо, без числа.
- Убери бессмыслицу, неверные объяснения и очеловечивание явлений («свет устал», «частицы уходят за горизонт»).
- Объяснение должно быть верным по сути, простым и связным: каждая сцена продолжает предыдущую.
- Структуру не меняй: те же сцены в том же порядке, тот же layout, то же число items. Меняй только то, что неверно;
  верное оставь дословно. Числа для stat и bars сохрани (исправь, если неверны).
- highlight — одно-два слова, которые дословно есть в heading.
- Не удлиняй текст: каждая narration — не длиннее исходной (лучше короче), heading — не длиннее 5 слов.
- Только обычный текст, без HTML и Markdown. Язык — тот же. Верни полный исправленный JSON по схеме."""


def fact_check(film: dict, schema: dict, model, ctx: int, budget: int, on_tokens=None) -> dict:
    """Второй проход по готовому сценарию: модель-«редактор» с размышлением проверяет факты и числа."""
    keep = ("title", "logline", "style", "scenes")
    src = json.dumps({k: film[k] for k in keep if k in film}, ensure_ascii=False)
    msgs = [{"role": "system", "content": CHECK}, {"role": "user", "content": src}]
    raw, notes, cut = llm.stream(msgs, model=model, schema=schema, temperature=0.3, think=True, num_ctx=ctx,
                                 think_budget=budget, on_tokens=on_tokens)
    if cut or not raw.strip():          # размышление не уложилось в бюджет — отвечаем по заметкам без размышления
        msgs[1]["content"] += "\n\nТвои заметки по проверке:\n" + notes[-5000:]
        raw, _, _ = llm.stream(msgs, model=model, schema=schema, temperature=0.3, think=False, num_ctx=ctx,
                               on_tokens=on_tokens)
    try:
        fixed = json.loads(raw)
    except json.JSONDecodeError:
        return film
    if len(fixed.get("scenes", [])) != len(film.get("scenes", [])):
        return film                     # редактор сломал структуру — оставляем как было
    # От редактора берём только тексты и числа; макет, картинка, камера и переход — из исходного сценария.
    for old, new in zip(film["scenes"], fixed["scenes"]):
        for key in ("narration", "kicker", "heading", "highlight", "text", "value", "prefix", "suffix", "author"):
            if key not in new:
                continue
            if key == "narration" and len(str(new[key])) > 1.3 * len(str(old.get(key, ""))) + 20:
                continue                     # редактор «расписался» — длина ролика важнее, оставляем исходную
            old[key] = new[key]
        if new.get("items") and len(new["items"]) >= len(old.get("items") or []) - 1:
            old["items"] = new["items"]
    film["title"] = fixed.get("title") or film.get("title")
    film["check_notes"] = notes
    return film


SCREEN = """Ты — моушн-дизайнер коротких вертикальных видео. Сценарий уже написан; тебе дают ОДНУ сцену: что говорит
диктор и какой макет. Заполни только экран этой сцены. Язык надписей — {lang}.
- kicker — маленькая надпись над заголовком, 2–5 слов в нижнем регистре: о чём сцена.
- heading — главный текст на экране, 2–7 слов; не повторяй реплику дословно, скажи суть короче.
- highlight — одно-два слова, которые ДОСЛОВНО есть в heading (ключевое слово).
- Числа и факты — только из реплики диктора и плана ролика. Не выдумывай: нет числа — не ставь его.
- Экран показывает то, что задумано в «На экране задумано», и то, о чём говорит диктор.
- Подписи пунктов (label) — 1–3 слова, это слова из реплики диктора, в порядке их звучания. suffix/prefix — только единица измерения: «%», «×», «км», «лет», «$».
- Обычный текст: без HTML, Markdown и звёздочек. icon — один эмодзи."""

IMAGE_PROMPT = """You write prompts for a photorealistic image generator. Given one scene of a short educational video
(the narrator's line is in Russian), write ONE English prompt of 20–40 words: a concrete subject, setting, light and
camera angle that shows exactly what the viewer must see (it is what the narrator talks about). Name the main object
first; keep it literal and easy to recognise at a glance on a phone. A single shot: no text, no labels, no collage, no split screen,
no diagrams. Return JSON {"image_prompt": "..."}."""


def screen_schema(layout: str) -> dict:
    """Схема экрана для одного макета: только нужные поля — маленькой модели меньше места для фантазии."""
    s = lambda: {"type": "string"}  # noqa: E731
    props = {"kicker": s(), "heading": s(), "highlight": s()}

    def items(fields, lo, hi):
        f = {k: ({"type": "number"} if k == "value" else s()) for k in fields}
        return {"type": "array", "minItems": lo, "maxItems": hi,
                "items": {"type": "object", "properties": f, "required": list(fields)}}
    extra = {
        "title": {"text": s(), "icon": s()}, "statement": {"text": s(), "icon": s()}, "question": {"text": s()},
        "image": {"text": s()},
        "stat": {"value": {"type": "number"}, "prefix": s(), "suffix": s(), "text": s(), "icon": s()},
        "bars": {"items": items(("label", "value"), 2, 6), "suffix": s()},
        "compare": {"items": items(("label", "value", "note"), 2, 2), "suffix": s()},
        "timeline": {"items": items(("label", "note"), 2, 6)},
        "steps": {"items": items(("label",), 2, 5)},
        "chips": {"items": items(("label",), 2, 8)},
        "bullets": {"items": items(("label", "note"), 2, 4)},
        "quote": {"text": s(), "author": s()},
    }.get(layout, {"text": s()})
    props.update(extra)
    return {"type": "object", "properties": props, "required": list(props)}


def outline_schema(n: int, per: float) -> dict:
    # Порядок полей = порядок генерации: сначала что на экране, потом реплика о нём, потом как её сказать.
    sc = {"type": "object", "properties": {
        "layout": {"type": "string", "enum": LAYOUTS},
        "visual": {"type": "string", "minLength": 15, "maxLength": 220},
        "narration": {"type": "string", "minLength": int(max(30, per * 0.5)), "maxLength": 260},   # maxLength режет на полуслове — только с запасом
        "delivery": {"type": "string", "maxLength": 60},
        "camera": {"type": "string", "enum": CAMERAS},
        "transition": {"type": "string", "enum": TRANSITIONS}},
        "required": ["layout", "visual", "narration", "delivery", "camera", "transition"]}
    return {"type": "object", "properties": {
        "title": {"type": "string"}, "logline": {"type": "string"},
        "style": SCHEMA["properties"]["style"],
        "scenes": {"type": "array", "minItems": max(3, n - 1), "maxItems": n + 1, "items": sc}},
        "required": ["title", "logline", "style", "scenes"]}


class _Phases:
    """Прогресс шага «сценарий» по фазам: у каждой фазы доля и ожидаемый объём токенов (или штук)."""

    def __init__(self, parts: dict[str, float]):
        total = sum(parts.values()) or 1
        self.lo, acc = {}, 0.0
        for k, v in parts.items():
            self.lo[k] = (acc / total, v / total)
            acc += v
        self.t0 = time.time()

    def cb(self, name: str, expected: float, label: str, kind_filter: str | None = None):
        lo, part = self.lo[name]

        def f(kind, k):
            if kind_filter and kind != kind_filter:
                return
            self.report(lo + part * min(0.98, k / max(1, expected)), f"{label}: {k} ток")
        return f

    def at(self, name: str, frac: float, detail: str):
        lo, part = self.lo[name]
        self.report(lo + part * frac, detail, force=True)

    def report(self, k: float, detail: str, force: bool = False):
        el = time.time() - self.t0
        self.top = pct = max(100 * k, getattr(self, "top", 0))   # прогресс не откатывается назад (повторная правка)
        progress.report(pct, detail, eta=el / max(pct, 1) * (100 - pct) if pct > 3 else None, force=force)


def write(idea: str, seconds: int = 60, lang: str = "ru", model: str | None = None) -> dict:
    """Идея → сценарий. Роли моделей — llm.role(): plan (размышление и план), outline (сцены и реплики),
    screen (экран каждой сцены отдельно), image_prompt, fact_check. split_tasks = false — по-старому, весь
    сценарий одним JSON от модели plan."""
    n = max(3, round(seconds / 5))
    max_images = max(1, round(n / 4))
    per = seconds * 13 / n                     # ~13 символов русской речи в секунду → длина реплики под длину ролика
    schema = json.loads(json.dumps(SCHEMA))
    schema["properties"]["scenes"].update(minItems=max(3, n - 1), maxItems=n + 1)   # длина фильма — в схеме
    schema["properties"]["scenes"]["items"]["properties"]["narration"].update(minLength=int(max(30, per * 0.5)), maxLength=260)
    system = SYSTEM.format(lang=lang, seconds=seconds, n=n, max_images=max_images) + (
        f"\n- Длина каждой narration — около {int(per)} символов (±30%): иначе ролик выйдет длиннее {seconds} секунд.")
    lc = CFG.get("llm", {})
    think, check, split = lc.get("think_script", False), lc.get("fact_check", True), lc.get("split_tasks", True)
    m_plan = model or llm.role("plan")
    m_outline = model or llm.role("outline")
    m_screen, m_image, m_check = llm.role("screen"), llm.role("image_prompt"), model or llm.role("fact_check")
    ctx = lc.get("script_ctx", 8192)
    budget = lc.get("think_budget", 800)
    exp_plan, exp_json = 160 * n + 250, 240 * n + 150     # ожидаемые объёмы токенов — с запасом
    ph = _Phases({k: v for k, v in {"think": 0.15 if think else 0, "plan": 0.15, "json": 0.2 if split else 0.3,
                                    "screen": 0.25 if split else 0, "images": 0.05 if split else 0,
                                    "check": 0.2 if check else 0}.items() if v})
    progress.report(0, f"модели: план {m_plan}" + (f", экран {m_screen}" if split else ""), force=True)

    ask_plan = (f"Идея: {idea}\n\nСначала только план, без JSON: логлайн, затем {n} пронумерованных шагов. Для каждого: "
                f"что говорит диктор (одна конкретная мысль или факт), какой макет и какие данные на экране (числа, "
                f"пункты, этапы). Где хук и где финал. Отметь факты, в которых не уверен.")
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": ask_plan}]
    notes = ""
    if think:   # Шаг 0: короткое «размышление» — проверить факты и придумать визуал; бюджет токенов ограничен
        _, notes, cut = llm.stream(msgs, model=m_plan, temperature=0.8, think=True, num_ctx=ctx, think_budget=budget,
                                   on_tokens=ph.cb("think", budget, "размышляет", "thinking"))
        if notes:
            msgs[1] = {"role": "user", "content": ask_plan + "\n\nТвои черновые заметки (проверка фактов, идеи "
                                                               "визуала) — используй их:\n" + notes[-6000:]}
    # Шаг 1: план обычным текстом (арка, факты, визуал). Свободный текст модели даётся лучше, чем сразу JSON.
    plan, _, _ = llm.stream(msgs, model=m_plan, temperature=0.8, think=False, num_ctx=ctx,
                            on_tokens=ph.cb("plan", exp_plan, "план"))
    head = [{"role": "system", "content": system}, {"role": "user", "content": f"Идея: {idea}"},
            {"role": "assistant", "content": plan}]
    if split:
        # Шаг 2: только сцены — макет и реплика диктора. Экран заполним по одной сцене.
        raw, _, _ = llm.stream(head + [{"role": "user", "content":
            "Теперь по этому плану — список сцен в JSON. Для каждой: layout; visual — что именно видит зритель, "
            "одно предложение. Для layout=image это фото: конкретный предмет, персонаж или метафора. Для инфографики "
            "движок рисует только текст, числа и фигуры — visual описывает именно их (\"столбики: сон 8 часов против "
            "6\", \"три шага: аденозин → рецептор → усталость\"), без фото и рисунков; narration — реплика диктора ОБ ЭТОМ изображении: 1–2 полных предложения для чтения вслух, "
            "слова с экрана звучат в реплике; delivery — как произнести реплику, 1–4 слова по смыслу (\"с интригой, "
            "вопросительно\", \"спокойно объясняя\", \"с лёгкой иронией\", \"твёрдо, подводя итог\"; без восклицаний "
            "подряд, большинство сцен — ровно и уверенно). Неуверенные факты убери или скажи общо. Сцены связаны в "
            "один рассказ. Заголовки и числа экрана заполним потом по visual. "
            f"Ровно {max_images} сцен(ы) с layout=image — там, где фото показывает то, что словами не объяснить."}],
            schema=outline_schema(n, per), model=m_outline, temperature=0.6, num_ctx=ctx,
            on_tokens=ph.cb("json", 60 * n + 100, "сцены"))
        film = json.loads(raw)
        film = pick_images(film, idea, m_outline, max_images)
        film = fill_screens(film, idea, plan, lang, m_screen, ph)
        film = fill_image_prompts(film, idea, m_image, max_images, ph)
    else:
        # Шаг 2: план → весь сценарий одним JSON.
        raw, _, _ = llm.stream(head + [{"role": "user", "content":
            "Теперь напиши сценарий по этому плану в JSON. Неуверенные факты убери или скажи общо. "
            "Каждая narration — 1–2 полных предложения для чтения вслух, сцены связаны в один рассказ. "
            "Перенеси из плана все данные экрана: items (label, value, note), value и suffix для stat, "
            "image_prompt для image."}],
            schema=schema, model=m_plan, temperature=0.6, num_ctx=ctx, on_tokens=ph.cb("json", exp_json, "JSON"))
        film = json.loads(raw)
    if check:   # Шаг 3: научный редактор проверяет факты и числа
        for sc in film["scenes"]:                    # у сцен должны быть все поля схемы редактора
            for k, v in {"kicker": "", "heading": "", "highlight": "", "text": "", "icon": "", "items": [], "value": 0,
                         "prefix": "", "suffix": "", "author": "", "image_prompt": ""}.items():
                sc.setdefault(k, v)
            for it in sc["items"]:
                it.setdefault("value", 0)
                it.setdefault("note", "")
        cb_t, cb_c = ph.cb("check", budget, "проверка фактов", "thinking"), ph.cb("check", exp_json, "правка", "content")
        film = fact_check(film, schema, m_check, ctx, budget, on_tokens=lambda kind, k: (cb_t if kind == "thinking" else cb_c)(kind, k))
    progress.report(100, f"за {time.time() - ph.t0:.0f} с", force=True)
    if notes:
        film["notes"] = notes
    film["plan"] = plan
    film["models"] = {"plan": m_plan, "outline": m_outline if split else m_plan, "screen": m_screen if split else m_plan,
                      "image_prompt": m_image if split else m_plan, "fact_check": m_check if check else ""}
    return normalize(film, max_images=max_images)


def fill_screens(film: dict, idea: str, plan: str, lang: str, model: str, ph: _Phases | None = None) -> dict:
    """Экран каждой сцены — отдельной маленькой задачей со схемой только под её макет."""
    scenes = film.get("scenes", [])
    sysmsg = SCREEN.format(lang=lang)
    for i, sc in enumerate(scenes):
        if ph:
            ph.at("screen", i / max(1, len(scenes)), f"экран сцены {i + 1}/{len(scenes)}")
        prev = scenes[i - 1]["narration"] if i else "—"
        nxt = scenes[i + 1]["narration"] if i + 1 < len(scenes) else "—"
        ask = (f"Идея ролика: {idea}\n\nПлан ролика (там есть задуманные данные экрана):\n{plan[-5000:]}\n\n"
               f"Сцена {i + 1} из {len(scenes)}, макет {sc['layout']}.\n"
               + (f"На экране задумано: {sc['visual']}\n" if sc.get("visual") else "") +
               f"Диктор говорит: «{sc['narration']}»\n"
               f"Перед этим: «{prev}»\nПосле: «{nxt}»\n\nЗаполни экран этой сцены.")
        try:
            raw = llm.chat([{"role": "system", "content": sysmsg}, {"role": "user", "content": ask}], model=model,
                           schema=screen_schema(sc["layout"]), temperature=0.4, num_ctx=8192)
            sc.update({k: v for k, v in json.loads(raw).items() if k not in ("layout", "narration", "visual", "delivery")})
        except (ValueError, KeyError) as e:
            progress.report(0, f"экран сцены {i + 1}: {e}", force=True)
    return film


PICK = """Ты — режиссёр коротких познавательных видео. Почти весь ролик — инфографика (текст, числа, схемы), но
несколько сцен должны быть ФОТО-кадром: там, где зрителю важно увидеть, как это выглядит. Выбери такие сцены
(не первую) и для каждой опиши кадр-фото по-русски: конкретный предмет, персонаж или метафора, о которых говорит
диктор. Ответ — JSON."""


def pick_images(film: dict, idea: str, model: str, need: int) -> dict:
    """Маленькая модель в общем JSON сцен часто «забывает» картинки — выбираем их отдельной задачей."""
    scenes = film.get("scenes", [])
    have = sum(sc.get("layout") == "image" for sc in scenes)
    if have >= need or len(scenes) < 3:
        return film
    lst = "\n".join(f"{i + 1}. [{sc.get('layout')}] {sc.get('narration', '')}" for i, sc in enumerate(scenes))
    schema = {"type": "object", "properties": {"scenes": {"type": "array", "minItems": need - have, "maxItems": need - have,
              "items": {"type": "object", "properties": {"n": {"type": "integer", "minimum": 2, "maximum": len(scenes)},
                                                         "visual": {"type": "string"}}, "required": ["n", "visual"]}}},
              "required": ["scenes"]}
    try:
        raw = llm.chat([{"role": "system", "content": PICK},
                        {"role": "user", "content": f"Тема: {idea}\nСцены:\n{lst}\n\nНужно фото-сцен: {need - have}."}],
                       model=model, schema=schema, temperature=0.4, num_ctx=8192)
        for x in json.loads(raw)["scenes"]:
            k = int(x["n"]) - 1
            if 0 < k < len(scenes) and scenes[k].get("layout") != "image":
                scenes[k]["layout"], scenes[k]["visual"] = "image", x["visual"].strip()
    except (ValueError, KeyError):
        pass
    return film


def fill_image_prompts(film: dict, idea: str, model: str, max_images: int, ph: _Phases | None = None) -> dict:
    todo = [sc for sc in film.get("scenes", []) if sc.get("layout") == "image"][:max_images]
    for k, sc in enumerate(todo):
        if ph:
            ph.at("images", k / max(1, len(todo)), f"промпт картинки {k + 1}/{len(todo)}")
        ask = (f"Video topic: {idea}\n"
               + (f"What the viewer must see (Russian): {sc['visual']}\n" if sc.get("visual") else "") +
               f"On-screen heading: {sc.get('heading', '')}\nNarrator (Russian): {sc['narration']}")
        try:
            raw = llm.chat([{"role": "system", "content": IMAGE_PROMPT}, {"role": "user", "content": ask}], model=model,
                           schema={"type": "object", "properties": {"image_prompt": {"type": "string"}},
                                   "required": ["image_prompt"]}, temperature=0.5, num_ctx=4096)
            sc["image_prompt"] = json.loads(raw)["image_prompt"].strip()
        except (ValueError, KeyError):
            pass
    return film


PREFIXES = {"$", "€", "₽", "£", "¥", "~", "≈", "+", "−", "-", "×", "x", "до", "от", "<", ">"}
UNITS = {"раз", "лет", "млн", "млрд", "тыс", "мин", "сек", "км/с", "м/с", "км/ч", "года", "дней"}
TAG = re.compile(r"<[^>]{0,200}>")
EMPH = re.compile(r"<(?:span|b|strong|mark|em|i|u)\b[^>]*>(.*?)</(?:span|b|strong|mark|em|i|u)>", re.I | re.S)


def clean(s) -> str:
    """Обычный текст: без HTML-тегов, Markdown-звёздочек и двоеточия в конце."""
    s = TAG.sub("", str(s or ""))
    s = re.sub(r"\*\*?([^*]+)\*\*?", r"\1", s)
    return re.sub(r"\s+", " ", s).strip().rstrip(":").strip()


def _items(raw) -> list[dict]:
    """Пункты → [{label, value?, note?}]; строки старых сценариев тоже принимаются."""
    out = []
    for it in raw or []:
        if isinstance(it, dict):
            d = {"label": clean(it.get("label") or it.get("text") or "")}
            if isinstance(it.get("value"), (int, float)) and it["value"] != 0:   # 0 — «нет числа» из схемы
                d["value"] = it["value"]
            if clean(it.get("note")):
                d["note"] = clean(it["note"])
        else:
            d = {"label": clean(it)}
        d["label"] = re.sub(r"^(?:[•·\-–—*]+|\d{1,2}[.)])\s*", "", d["label"]).strip()
        if d["label"]:
            out.append(d)
    return out


def normalize(film: dict, max_images: int | None = None) -> dict:
    """Чинит то, что LLM могла сделать не так, чтобы движок не падал и макеты имели смысл."""
    st = film.get("style") or {}
    if st.get("theme") not in THEMES:
        st["theme"] = "ink"
    film["style"] = {"theme": st["theme"], "mood": str(st.get("mood", ""))}
    scenes = film.get("scenes", [])
    if max_images is None:
        max_images = max(1, round(len(scenes) / 4))          # как в write()
    prev, images = None, 0
    for i, sc in enumerate(scenes):
        sc["id"] = f"s{i + 1:02d}"
        for key in ("heading", "text", "kicker", "highlight", "narration", "suffix", "prefix", "author", "visual", "delivery"):
            if isinstance(sc.get(key), str):
                if key == "heading" and not str(sc.get("highlight") or "").strip():
                    m = EMPH.search(sc[key])                 # <span style=…>слово</span> → highlight
                    if m:
                        sc["highlight"] = clean(m.group(1))
                sc[key] = clean(sc[key]) if key not in ("suffix", "prefix") else TAG.sub("", sc[key])
        lay = sc.get("layout") if sc.get("layout") in LAYOUTS else "statement"
        sc["items"] = _items(sc.get("items"))
        if lay in ("steps", "chips", "timeline") and len(sc["items"]) <= 2:   # «A → B → C» в одной подписи — это шаги
            parts = [x for x in sc["items"] if re.search(r"\s(?:→|->|—>|⟶)\s", str(x.get("label", "")))]
            if parts:
                labels = [t.strip() for t in re.split(r"\s*(?:→|->|—>|⟶)\s*", parts[0]["label"]) if t.strip()]
                if len(labels) >= 2:
                    sc["items"] = [{"label": t} for t in labels]
        if lay in NEED_ITEMS:
            lo, hi = NEED_ITEMS[lay]
            sc["items"] = sc["items"][:hi]
            if len(sc["items"]) < lo:
                lay = "statement"
            elif lay == "bars" and sum(isinstance(x.get("value"), (int, float)) for x in sc["items"]) < 2:
                lay = "bullets" if len(sc["items"]) <= 4 else "chips"
        if lay == "stat":                                # число должно что-то значить
            v = sc.get("value")
            if not isinstance(v, (int, float)) or v == 0:
                lay = "statement"
            sfx = str(sc.get("suffix") or "").strip()
            if " " in sfx:                               # «км над Землёй» → единица «км», остальное — подпись
                unit, rest = sfx.split(" ", 1)
                if len(unit) <= 3 or unit.lower() in UNITS:
                    sc["suffix"] = unit
                    if not sc.get("text"):
                        sc["text"] = rest
        if lay == "quote" and not (sc.get("text") and sc.get("author")):
            lay = "statement"
        if lay == "image":
            if not (sc.get("image_prompt") or sc.get("image")) or images >= max_images:
                lay = "statement"
            else:
                images += 1
        if lay == prev:
            lay = "statement" if prev != "statement" else "title"
        sc["layout"] = prev = lay
        if lay != "image":
            sc.pop("image_prompt", None)                 # картинки только в сценах-карточках
        for key in ("highlight", "text", "icon", "prefix", "suffix", "author", "image_prompt"):
            if key in sc and not str(sc[key]).strip():  # пустые «заглушки» из схемы
                sc.pop(key)
        if lay not in ("stat",) and sc.get("value") == 0:
            sc.pop("value")
        if lay in ("chips", "steps", "timeline", "bullets"):   # нумерация 1, 2, 3 — не данные
            vals = [x.get("value") for x in sc["items"]]
            if vals and all(isinstance(v, (int, float)) for v in vals) and vals == list(range(1, len(vals) + 1)):
                for x in sc["items"]:
                    x.pop("value", None)
        if sc.get("highlight") and sc.get("heading"):     # выделять можно только слова, которые есть в заголовке
            hw = [w for w in re.findall(r"[\w-]+", sc["heading"].lower().replace("ё", "е"))]
            keep = [w for w in re.findall(r"[\w-]+", sc["highlight"])
                    if any(h[:max(4, len(h) - 2)] == w.lower().replace("ё", "е")[:max(4, len(h) - 2)] for h in hw if len(h) > 2)]
            if keep:
                sc["highlight"] = " ".join(keep)
            else:
                sc.pop("highlight")
        if not sc.get("highlight") and sc.get("heading"):  # без акцента заголовок плоский: берём самое длинное слово
            words = [w for w in re.findall(r"[\w-]+", sc["heading"]) if len(w) >= 5]
            if words:
                sc["highlight"] = max(words, key=len)
        for key in ("prefix", "suffix"):                  # единица измерения, а не пол-фразы: «км», «%», «×», «$»
            u = str(sc.get(key) or "").strip()
            if u and not (len(u) <= 3 or u.lower() in UNITS):
                sc.pop(key)
                if "раз" in u.lower() and key == "prefix" and not sc.get("suffix"):
                    sc["suffix"] = "×"
                elif lay == "stat" and not sc.get("text"):
                    sc["text"] = u
        pre = str(sc.get("prefix") or "").strip()
        if pre and pre not in PREFIXES:                   # «%», «ч», «км» перед числом — это единица после него
            sc.pop("prefix")
            if not str(sc.get("suffix") or "").strip():
                sc["suffix"] = pre
        for x in sc["items"]:                             # «Норма: Норма» — пояснение повторяет подпись
            if str(x.get("note", "")).strip().lower() == str(x.get("label", "")).strip().lower():
                x.pop("note", None)
        if lay == "compare":                              # одинаковые числа у двух вариантов — не данные
            vals = [x.get("value") for x in sc["items"]]
            if len(vals) == 2 and sum(isinstance(v, (int, float)) and v != 0 for v in vals) == 1:
                vals = [0, 0]                             # число только у одного варианта — сравнивать нечего
            if len(vals) == 2 and vals[0] == vals[1]:
                for x in sc["items"]:
                    x.pop("value", None)
        if lay == "stat" and re.sub(r"[\s\d.,%×]+", "", str(sc.get("text", ""))) == "":
            sc.pop("text", None)                          # подпись «10» под числом 10 — повтор
        numbers = lay == "stat" or any(isinstance(x.get("value"), (int, float)) for x in sc["items"])
        if lay not in ("stat", "bars", "compare") or not numbers:   # единицы без чисел на экране не нужны
            sc.pop("suffix", None); sc.pop("prefix", None)
        for key in ("suffix", "prefix"):                  # «%,» → «%»
            if sc.get(key):
                sc[key] = str(sc[key]).strip(" ,.;:")
        sc.setdefault("camera", "push-in")
        sc["transition"] = "cut" if i == 0 else (sc.get("transition") if sc.get("transition") in TRANSITIONS else "panel")
        sc["narration"] = sc.get("narration", "").strip()
        for key in ("heading", "text", "kicker"):        # LLM иногда начинает подпись с маркера списка
            if isinstance(sc.get(key), str):
                sc[key] = re.sub(r"^[\s•·\-–—*]+", "", sc[key]).strip()
        if sc.get("kicker"):
            sc["kicker"] = sc["kicker"][:1].lower() + sc["kicker"][1:]
        if sc.get("icon") and (len(sc["icon"]) > 4 or re.search(r"[A-Za-zА-Яа-я]", sc["icon"])):
            sc.pop("icon")                               # эмодзи, а не слово
    return film
