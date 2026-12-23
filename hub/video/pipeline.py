"""Конвейер «идея → видео». Каждый шаг пишет результат в папку проекта и пропускается, если результат уже есть,
поэтому можно остановиться, поправить script.json руками и продолжить (hub video resume <папка>).

  1. script   идея → script.json (локальная LLM)
  2. images   image_prompt сцен → assets/sNN.png (ComfyUI)        — пропускается, если ComfyUI не запущен
  3. voice    narration → audio/vo/sNN.wav (Qwen3-TTS или голос Windows)
  4. timing   длительности сцен по озвучке, слова для субтитров (Whisper — если запущен, иначе по длине слов)
  5. render   film.html → renders/picture.mp4 (headless Chrome → ffmpeg) + renders/cues.json (звуковые события)
  6. sound    голос + музыка + эффекты (sfx.py) → мастер −14 LUFS
  7. final    <название>.mp4 + .srt
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from .. import gpu
from .. import progress
from ..config import CFG, ROOT
from ..services import image, llm, stt, tts
from . import audio, render, script, sfx

VO_LEAD = CFG.get("video", {}).get("vo_lead", 0.2)    # пауза перед репликой в сцене, с
VO_TAIL = CFG.get("video", {}).get("vo_tail", 0.45)    # после реплики (для Shorts темп плотнее)
MIN_SCENE = 2.5


def slug(text: str) -> str:
    tr = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                  "a b v g d e e zh z i y k l m n o p r s t u f h ts ch sh sch _ y _ e yu ya".split()))
    tr["ъ"] = tr["ь"] = ""
    s = "".join(tr.get(c, c) for c in text.lower())
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:40] or "film"


def log(msg: str):
    print(f"▸ {msg}", flush=True)


PROJECTS = ROOT / CFG.get("video", {}).get("projects_dir", "projects")


class Project:
    """Папка проекта: idea.txt, project.json (параметры и утверждения этапов), script.json (сценарий и тайминг),
    assets/ (картинки), audio/ (голос), review/ (кадры-превью), renders/, <название>.mp4."""

    def __init__(self, folder: Path):
        self.dir = folder
        self.script = folder / "script.json"
        self.meta_file = folder / "project.json"

    @property
    def id(self) -> str:
        return self.dir.name

    def load(self) -> dict:
        return json.loads(self.script.read_text(encoding="utf-8"))

    def save(self, film: dict):
        tmp = self.script.with_suffix(".tmp")                # атомарно: админка читает файл, пока этап пишет
        tmp.write_text(json.dumps(film, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.script)

    def meta(self) -> dict:
        try:
            m = json.loads(self.meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            m = {}
        if "idea" not in m and (self.dir / "idea.txt").exists():
            m["idea"] = (self.dir / "idea.txt").read_text(encoding="utf-8")
        m.setdefault("seconds", 60)
        m.setdefault("approved", {})
        return m

    def save_meta(self, m: dict):
        self.meta_file.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")


def new_project(idea: str, name: str | None = None, seconds: int = 60, orient: str | None = None,
                lang: str | None = None) -> Project:
    folder = PROJECTS / (name or slug(idea))
    n = 2
    while folder.exists():
        folder = PROJECTS / f"{name or slug(idea)}-{n}"
        n += 1
    folder.mkdir(parents=True)
    (folder / "idea.txt").write_text(idea, encoding="utf-8")
    p = Project(folder)
    import time
    p.save_meta({"idea": idea, "seconds": seconds, "orient": orient, "lang": lang or CFG.get("language", "ru"),
                 "created": time.strftime("%Y-%m-%d %H:%M"), "approved": {}})
    return p


# ── шаги ────────────────────────────────────────────────────────────────────

def video_format(orient: str | None = None) -> dict:
    """Размер кадра: config.toml [video] (по умолчанию 9:16 для Shorts/Reels); orient = vertical | horizontal."""
    v = CFG.get("video", {})
    w, h = v.get("width", 1080), v.get("height", 1920)
    if orient == "vertical":
        w, h = min(w, h), max(w, h)
    elif orient == "horizontal":
        w, h = max(w, h), min(w, h)
    return {"w": w, "h": h, "fps": v.get("fps", 30)}


def step_script(p: Project, idea: str, seconds: int, lang: str, force=False, orient: str | None = None) -> dict:
    if p.script.exists() and not force:
        return p.load()
    log("сценарий: пишет локальная LLM…")
    film = script.write(idea, seconds=seconds, lang=lang)
    film["format"] = video_format(orient)
    p.save(film)
    log(f"сценарий готов: «{film['title']}», сцен {len(film['scenes'])} → {p.script}")
    return film


def _image_ok(p: Project, s: dict) -> bool:
    """Картинка есть и нарисована по текущему image_prompt (правка промпта → перерисовать только эту сцену)."""
    if not s.get("image") or not (p.dir / s["image"]).exists():
        return False
    return s.get("image_for", s.get("image_prompt")) == s.get("image_prompt")


def step_images(p: Project, film: dict, force=False, scenes: set | None = None) -> dict:
    todo = [s for s in film["scenes"] if s.get("layout") == "image" and s.get("image_prompt")
            and (force or (scenes and s["id"] in scenes) or not _image_ok(p, s))]
    if not todo:
        return film
    if not image.available():
        log("картинки: ComfyUI не запущен — сцены будут с генеративным фоном (запустите ComfyUI и сделайте resume)")
        return film
    gpu.free(keep="image")
    vertical = film["format"]["h"] > film["format"]["w"]
    size = (896, 1152) if vertical else (1152, 896)          # картинка — карточка в кадре, а не фон: 4:5 / 5:4
    suffix = CFG.get("image", {}).get("style_suffix", "")
    mood = film.get("style", {}).get("mood", "")
    from . import vision
    vm = vision.model() if CFG.get("image", {}).get("check", True) and llm.available() else None
    tries = int(CFG.get("image", {}).get("check_retries", 2)) if vm else 0
    need = int(CFG.get("image", {}).get("check_min", 6))        # оценка зрения 0–10, ниже — перерисовать
    span = 100 / (1 + tries)                                  # доля прогресса на первый проход
    best: dict[str, tuple[int, Path, str]] = {}

    def draw(batch, lo, hi, reseed):
        gpu.free(keep="image")
        for i, sc in enumerate(batch, 1):
            log(f"картинка {i}/{len(batch)}: {sc['id']}")
            out = p.dir / "assets" / f"{sc['id']}.png"
            prompt = ", ".join(x for x in [sc["image_prompt"], mood, suffix] if x)
            seed = sc.get("image_seed") or 1000 + int(re.sub(r"\D", "", sc["id"]) or 0)
            if reseed or (scenes and sc["id"] in scenes):   # «перерисовать» — новый вариант, а не тот же кадр
                seed = sc["image_seed"] = (seed * 7919 + 13) % 2_000_000_000
            a, b = lo + (hi - lo) * (i - 1) / len(batch), lo + (hi - lo) * i / len(batch)
            with progress.timed("image", 1, f"картинка {i}/{len(batch)}", a, b):
                image.generate(prompt, out, width=size[0], height=size[1], seed=seed)
            sc["image"] = out.relative_to(p.dir).as_posix()
            sc["image_for"] = sc["image_prompt"]
            p.save(film)

    def look(batch, lo, hi):
        """Зрение сверяет кадр со сценой; лучший вариант каждой сцены сохраняется в assets/<id>.best.png."""
        gpu.free(keep="llm")
        bad = []
        for i, sc in enumerate(batch):
            progress.report(lo + (hi - lo) * i / len(batch), f"проверка картинки {sc['id']}", force=True)
            img = p.dir / sc["image"]
            v = vision.check(sc, img, vm, p.meta().get("idea", ""))
            sc["image_check"] = {"match": v["match"], "desc": v["desc"], "problem": v.get("problem", "")}
            log(f"  {sc['id']}: совпадение {v['match']}/10 — {v['desc'][:90]}")
            if sc["id"] not in best or v["match"] > best[sc["id"]][0]:
                keep = img.with_suffix(".best.png")
                keep.write_bytes(img.read_bytes())
                best[sc["id"]] = (v["match"], keep, sc["image_prompt"], dict(sc["image_check"]))
            if v["match"] < need and v.get("image_prompt", "").strip():
                sc["image_prompt"] = v["image_prompt"].strip()
                bad.append(sc)
        p.save(film)
        return bad

    draw(todo, 0, span, False)
    batch, pos = todo, span
    for t in range(tries):
        step = (100 - span) / tries
        batch = look(batch, pos, pos + step / 2)
        if not batch:
            break
        log(f"  перерисовываю ({t + 1}/{tries}): {', '.join(sc['id'] for sc in batch)}")
        draw(batch, pos + step / 2, pos + step, True)
        pos += step
    else:
        if tries and batch:
            look(batch, pos, 100)
    for sc in todo:                                   # после всех попыток — лучший по оценке вариант
        if sc["id"] in best:
            m, keep, prompt, chk = best[sc["id"]]
            if sc.get("image_check", {}).get("match", 0) < m:
                (p.dir / sc["image"]).write_bytes(keep.read_bytes())
                sc["image_prompt"] = sc["image_for"] = prompt
                sc["image_check"] = chk
            keep.unlink(missing_ok=True)
    p.save(film)
    return film


def _clean() -> str:
    """Фильтр голоса: [sound] voice_clean = "auto" | "bright" | "clean" | "" (выкл) | своя цепочка ffmpeg."""
    v = CFG.get("sound", {}).get("voice_clean", "auto")
    if v == "auto":
        return "clean" if tts.is_vox() else "bright"
    return v or ""


def _voice_ok(p: Project, sc: dict) -> bool:
    if tts.is_vox() and (sc.get("vo_style") or "") != (sc.get("delivery") or ""):
        return False                                  # VoxCPM2 говорит с манерой сцены — сменили манеру, переозвучить
    return sc.get("vo_text") == sc.get("narration", "").strip() and (p.dir / "audio" / "vo" / f"{sc['id']}.wav").exists()


def step_voice(p: Project, film: dict, force=False, only: set | None = None) -> dict:
    eng = tts.engine()
    scenes = [sc for sc in film["scenes"] if sc.get("narration", "").strip()]
    todo = [sc for sc in scenes if force or (only and sc["id"] in only) or not _voice_ok(p, sc)]
    if not todo:
        return film
    if eng == "server":
        gpu.free(keep="tts")
    # Одним заходом: у каждого отдельного запроса к TTS своя интонация и темп, поэтому сцены идут кусками по 2–3
    # пакетом с одним seed, а потом режутся по таймингу слов из Whisper (см. _voice_one_take).
    # Если переозвучить нужно меньше половины сцен (правка руками) — только их, чтобы не ждать весь дубль.
    voice = str(CFG.get("tts", {}).get("voice", ""))
    # Silero ровный сам по себе и мгновенный — сцены озвучиваются по отдельности, без дубля и проверки Whisper.
    # VoxCPM2 — тоже по сценам: у каждой своя манера (delivery), а тембр общий — с одного образца голоса.
    one_take = (eng == "server" and not voice.lower().startswith(("silero", "vox"))
                and CFG.get("tts", {}).get("one_take", True) and len(scenes) > 1
                and len(todo) * 2 > len(scenes) and stt.available())
    log(f"озвучка: движок {eng}" + (", одним дублем" if one_take else ""))
    if one_take:
        try:
            _voice_one_take(p, scenes)
            return _mark_voiced(p, film, scenes)
        except Exception as e:  # noqa: BLE001
            log(f"  один дубль не удался ({e}), озвучиваю по сценам")
            if eng == "server":
                gpu.free(keep="tts")
    for k, sc in enumerate(todo):
        raw = p.dir / "audio" / "vo" / "raw" / f"{sc['id']}.wav"
        with progress.timed("tts_char_single", len(sc["narration"]), f"сцена {sc['id']}",
                            100 * k / len(todo), 100 * (k + 1) / len(todo)):
            tts.synth(sc["narration"].strip(), raw, style=sc.get("delivery"))
        audio.to_wav48(raw, p.dir / "audio" / "vo" / f"{sc['id']}.wav", _clean())
        sc["vo_text"] = sc["narration"].strip()
        sc["vo_style"] = sc.get("delivery") or ""
        p.save(film)
    return film


def _mark_voiced(p: Project, film: dict, scenes: list[dict]) -> dict:
    for sc in scenes:
        sc["vo_text"] = sc["narration"].strip()
    p.save(film)
    return film


def _voice_one_take(p: Project, scenes: list[dict]):
    """Озвучка «одним заходом»: сцены идут абзацами одного запроса, сервер пакует их в куски по 2–3 сцены и
    генерирует пакетом с одним seed. Дальше Whisper размечает слова, дубль режется по сценам, а сцены, которые модель
    проглотила или исказила, переозвучиваются по одной."""
    import wave
    vo = p.dir / "audio" / "vo"
    raw = vo / "raw" / "take.wav"
    texts = [sc["narration"].strip() for sc in scenes]
    with progress.timed("tts_char", sum(len(t) for t in texts), f"{len(texts)} сцен, {sum(len(t) for t in texts)} символов",
                        0, 85):
        tts.synth("\n".join(texts), raw)
    take = audio.to_wav48(raw, vo / "take.wav", _clean())
    gpu.free(keep="stt")
    progress.report(88, "проверка Whisper", force=True)
    res = stt.transcribe(take, language=CFG.get("language"))
    heard = [{"w": w["word"].strip(), "s": w["start"], "e": w["end"]} for w in res.get("words", []) if w["word"].strip()]
    flags: list[bool] = []
    words = _align_words(" ".join(texts), heard, flags)
    if not words:
        raise RuntimeError("Whisper не распознал речь")
    counts = [len(t.split()) for t in texts]
    spans, ok, i = [], [], 0
    for c in counts:
        spans.append((words[i]["s"], words[i + c - 1]["e"]))
        ok.append(sum(flags[i:i + c]) >= 0.6 * c)        # сцена прозвучала, если узнано ≥60% её слов
        i += c
    with wave.open(str(take), "rb") as w:
        sr, data = w.getframerate(), w.readframes(w.getnframes())
    mids = [(spans[k][1] + spans[k + 1][0]) / 2 for k in range(len(spans) - 1)]
    redo = []
    for k, sc in enumerate(scenes):
        if not ok[k]:
            redo.append(sc)
            continue
        a = max(mids[k - 1] if k else 0.0, spans[k][0] - 0.3)
        b = min(mids[k] if k < len(mids) else spans[k][1] + 0.4, spans[k][1] + 0.4)   # без хвостов и мусора
        part = vo / "raw" / f"{sc['id']}.wav"
        with wave.open(str(part), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes(data[int(a * sr) * 2:int(b * sr) * 2])
        audio.to_wav48(part, vo / f"{sc['id']}.wav")          # и обрезка тишины по краям
    if redo:
        log(f"  переозвучиваю отдельно: {', '.join(sc['id'] for sc in redo)}")
        gpu.free(keep="tts")
        for k, sc in enumerate(redo):
            part = vo / "raw" / f"{sc['id']}.wav"
            progress.report(90 + 10 * k / len(redo), f"переозвучка {sc['id']}", force=True)
            tts.synth(sc["narration"].strip(), part)
            audio.to_wav48(part, vo / f"{sc['id']}.wav", _clean())


def _proportional_words(text: str, t0: float, dur: float) -> list[dict]:
    words = text.split()
    total = sum(len(w) + 1 for w in words) or 1
    out, pos = [], 0
    for w in words:
        s = t0 + pos / total * dur
        pos += len(w) + 1
        out.append({"w": w, "s": round(s, 3), "e": round(t0 + pos / total * dur, 3)})
    return out


def _norm(w: str) -> str:
    return re.sub(r"[^\wё]+", "", w.lower().replace("ё", "е"))


def _align_words(text: str, heard: list[dict], flags: list | None = None) -> list[dict]:
    """Слова сценария + время из Whisper. Whisper ошибается в написании («AirPanet», «60 -х»), поэтому на экран идёт
    текст сценария, а от распознавания берём только тайминг: совпавшие слова — якоря, остальные — между якорями
    пропорционально длине."""
    import difflib
    words = text.split()
    if not heard or not words:
        return []
    a, b = [_norm(w) for w in words], [_norm(h["w"]) for h in heard]
    times: list[tuple[float, float] | None] = [None] * len(words)
    for blk in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            h = heard[blk.b + k]
            times[blk.a + k] = (h["s"], h["e"])
    if flags is not None:                                   # какие слова сценария реально прозвучали
        flags[:] = [t is not None for t in times]
    start, end = heard[0]["s"], heard[-1]["e"]
    i = 0
    while i < len(words):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(words) and times[j] is None:
            j += 1
        t0 = times[i - 1][1] if i > 0 else start
        t1 = times[j][0] if j < len(words) else end
        t1 = max(t1, t0 + 0.05 * (j - i))
        total = sum(len(w) + 1 for w in words[i:j])
        pos = 0
        for k in range(i, j):
            s = t0 + (t1 - t0) * pos / total
            pos += len(words[k]) + 1
            times[k] = (s, t0 + (t1 - t0) * pos / total)
        i = j
    return [{"w": w, "s": round(s, 3), "e": round(e, 3)} for w, (s, e) in zip(words, times)]


def step_timing(p: Project, film: dict) -> dict:
    use_stt = stt.available()
    if use_stt:
        gpu.free(keep="stt")
    log("тайминг: " + ("слова по Whisper" if use_stt else "слова пропорционально (Whisper не запущен)"))
    t = 0.0
    for i, sc in enumerate(film["scenes"]):
        progress.report(100 * i / len(film["scenes"]), f"сцена {sc['id']}")
        vo = p.dir / "audio" / "vo" / f"{sc['id']}.wav"
        if vo.exists():
            stamp = f"{sc.get('vo_text', '')}|{vo.stat().st_mtime_ns}"
            if sc.get("timed_for") == stamp and sc.get("words") and sc.get("vo_duration"):
                sc["duration"] = round(max(MIN_SCENE, VO_LEAD + sc["vo_duration"] + VO_TAIL), 3)
                sc["start"] = round(t, 3)                    # озвучка не менялась — тайминг слов тот же
                t += sc["duration"]
                continue
            d = audio.probe_duration(vo)
            sc["vo_offset"], sc["vo_duration"] = VO_LEAD, round(d, 3)
            sc["duration"] = round(max(MIN_SCENE, VO_LEAD + d + VO_TAIL), 3)
            sc["timed_for"] = stamp
            words = None
            if use_stt:
                try:
                    res = stt.transcribe(vo, language=CFG.get("language"))
                    heard = [{"w": w["word"].strip(), "s": VO_LEAD + w["start"], "e": VO_LEAD + w["end"]}
                             for w in res.get("words", []) if w["word"].strip()]
                    words = _align_words(sc["narration"], heard)
                except Exception as e:  # noqa: BLE001
                    log(f"  whisper не справился со сценой {sc['id']}: {e}")
            sc["words"] = words or _proportional_words(sc["narration"], VO_LEAD, d)
        else:
            sc["duration"] = sc.get("duration") or 4.0
            sc["words"] = []
        sc["start"] = round(t, 3)
        t += sc["duration"]
    film["duration"] = round(t, 3)
    p.save(film)
    log(f"длительность фильма {t:.1f} с")
    return film


def step_render(p: Project, film: dict, draft=False) -> Path:
    v = CFG.get("video", {})
    f = json.loads(json.dumps(film))
    if draft:                                   # черновик: половина размера
        f["format"] = {**f["format"], "w": f["format"]["w"] // 2, "h": f["format"]["h"] // 2}
    out = p.dir / "renders" / ("draft.mp4" if draft else "picture.mp4")
    log(f"рендер {'черновика' if draft else 'финала'}: {f['format']['w']}x{f['format']['h']}")
    meta = render.render(f, p.dir, out, workers=v.get("workers", 3))
    (p.dir / "renders" / "cues.json").write_text(json.dumps(meta.get("cues", []), ensure_ascii=False), encoding="utf-8")
    return out


def step_stills(p: Project, film: dict) -> Path:
    fps = film["format"]["fps"]
    frames = [int((sc["start"] + sc["duration"] * 0.7) * fps) for sc in film["scenes"]]
    out = p.dir / "review"
    shutil.rmtree(out, ignore_errors=True)
    render.stills(film, p.dir, out, frames)
    for n, f in enumerate(sorted(out.glob("frame_*.jpg")), 1):   # подряд для ffmpeg tile
        f.rename(out / f"{n:03d}.jpg")
    vertical = film["format"]["h"] > film["format"]["w"]
    cols = (min(6, len(frames)) if vertical else (2 if len(frames) <= 6 else 3))
    rows = -(-len(frames) // cols)
    sheet = out / "sheet.jpg"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out / "%03d.jpg"),
                    "-vf", f"scale={360 if vertical else 640}:-1,tile={cols}x{rows}", "-frames:v", "1", str(sheet)],
                   check=True)
    log(f"кадры сцен → {sheet}")
    return sheet


def step_sound(p: Project, film: dict, music: str | None) -> Path:
    clips = [(sc["start"] + sc.get("vo_offset", VO_LEAD), p.dir / "audio" / "vo" / f"{sc['id']}.wav")
             for sc in film["scenes"] if (p.dir / "audio" / "vo" / f"{sc['id']}.wav").exists()]
    dur = film["duration"]
    voice = audio.build_voice_track(clips, dur, p.dir / "audio" / "voice.wav") if clips else None
    music = music or CFG.get("video", {}).get("music") or None
    mpath = Path(music) if music else None
    if mpath and not mpath.is_absolute():
        mpath = ROOT / mpath
    snd = CFG.get("sound", {})
    fx, cues_path = None, p.dir / "renders" / "cues.json"
    if snd.get("sfx", True) and cues_path.exists():
        cues = json.loads(cues_path.read_text(encoding="utf-8"))
        fx = sfx.build_track(cues, dur, p.dir / "audio" / "sfx.wav", ref=voice,
                             level_db=float(snd.get("sfx_level", -4)), seed=film.get("seed", 7))
        log(f"эффекты: {len(cues)} событий, уровень {snd.get('sfx_level', -4)} дБ от громкости речи")
    log("звук: голос" + (" + музыка" if mpath else "") + (" + эффекты" if fx else "") + " → мастер −14 LUFS")
    return audio.mix(voice, mpath if mpath and mpath.exists() else None, dur, p.dir / "audio" / "mix.wav", sfx=fx)


def step_final(p: Project, film: dict, picture: Path, mixwav: Path) -> Path:
    name = slug(film.get("title", "film"))
    out = p.dir / f"{name}.mp4"
    audio.mux(picture, mixwav, out)
    audio.write_srt(film["scenes"], p.dir / f"{name}.srt")
    return out


def final_path(p: Project, film: dict) -> Path:
    path = p.dir / f"{slug(film.get('title', 'film'))}.mp4"
    old = p.dir / f"{slug(film.get('title', 'film').replace('ь', '_').replace('ъ', '_'))}.mp4"   # до 20.11: ь → «-»
    return old if not path.exists() and old.exists() else path


# ── этапы с подтверждением ──────────────────────────────────────────────────
# Каждый этап запускается отдельно (hub stage <папка> <этап>), пишет результат в папку проекта и переделывает
# только устаревшее: правка заголовка не трогает картинки и голос, правка реплики — только голос этой сцены,
# правка image_prompt — только эту картинку. Утверждение этапа хранится в project.json и сбрасывается,
# когда этап или что-то до него переделан.

STAGES = [
    ("script", "Сценарий"),
    ("images", "Картинки"),
    ("voice", "Озвучка"),
    ("preview", "Превью"),
    ("final", "Видео"),
]
STAGE_IDS = [s for s, _ in STAGES]


def status(p: Project) -> dict:
    """Состояние этапов: {stage: {state: none|done|stale, approved: bool, note}}. stale — результат есть, но
    сценарий после него менялся (или изменился этап раньше)."""
    m = p.meta()
    out = {s: {"state": "none", "approved": False, "note": ""} for s in STAGE_IDS}
    if not p.script.exists():
        return out
    film = p.load()
    t_script = p.script.stat().st_mtime
    out["script"]["state"] = "done"
    out["script"]["note"] = f"{len(film.get('scenes', []))} сцен"
    imgs = [s for s in film["scenes"] if s.get("layout") == "image" and s.get("image_prompt")]
    bad = [s["id"] for s in imgs if not _image_ok(p, s)]
    out["images"]["state"] = "done" if not bad else ("stale" if len(bad) < len(imgs) else "none")
    out["images"]["note"] = (f"{len(imgs)} шт." if not bad else f"нужно: {', '.join(bad)}") if imgs else "не нужны"
    voiced = [s for s in film["scenes"] if s.get("narration", "").strip()]
    bad = [s["id"] for s in voiced if not _voice_ok(p, s)]
    timed = all(s.get("start") is not None and s.get("words") is not None for s in film["scenes"])
    out["voice"]["state"] = "done" if not bad and timed else ("stale" if len(bad) < len(voiced) else "none")
    out["voice"]["note"] = f"{film.get('duration', 0):.0f} с" if not bad and timed else f"нужно: {', '.join(bad) or 'тайминг'}"
    sheet = p.dir / "review" / "sheet.jpg"
    if sheet.exists():
        out["preview"]["state"] = "done" if sheet.stat().st_mtime >= t_script else "stale"
    mp4 = final_path(p, film)
    if mp4.exists():
        out["final"]["state"] = "done" if mp4.stat().st_mtime >= t_script else "stale"
        out["final"]["note"] = f"{mp4.stat().st_size / 1e6:.0f} МБ"
    upstream_ok = True
    for s in ("script", "images", "voice", "final"):  # превью — необязательная проверка сбоку, видео от неё не зависит
        st = out[s]
        if st["state"] != "done" or not upstream_ok:
            if st["state"] == "done":
                st["state"] = "stale"
            upstream_ok = False
        if s == "voice" and out["preview"]["state"] == "done" and not upstream_ok:
            out["preview"]["state"] = "stale"
    for s in STAGE_IDS:
        out[s]["approved"] = bool(m["approved"].get(s)) and out[s]["state"] == "done"
    return out


def approve(p: Project, stage: str, value: bool = True):
    m = p.meta()
    m["approved"][stage] = value
    p.save_meta(m)


def _reset_approvals(p: Project, stage: str):
    m = p.meta()
    for s in STAGE_IDS[STAGE_IDS.index(stage):]:
        m["approved"].pop(s, None)
    p.save_meta(m)


def run_stage(p: Project, stage: str, scenes: set | None = None, force: bool = False,
              draft: bool = False, music: str | None = None) -> Path | None:
    """Один этап. scenes — переделать только эти сцены (картинки/голос), force — переделать этап целиком."""
    m = p.meta()
    k = STAGE_IDS.index(stage) + 1
    progress.stage(k, len(STAGE_IDS), dict(STAGES)[stage])
    _reset_approvals(p, stage)
    if stage == "script":
        film = step_script(p, m["idea"], m.get("seconds", 60), m.get("lang") or CFG.get("language", "ru"),
                           force=force, orient=m.get("orient"))
        return p.script
    film = p.load()
    if m.get("orient") and film.get("format") != video_format(m["orient"]):
        film["format"] = video_format(m["orient"])
        p.save(film)
    if stage == "images":
        step_images(p, film, force=force, scenes=scenes)
        return None
    if stage == "voice":
        film = step_voice(p, film, force=force, only=scenes)
        step_timing(p, film)
        return None
    if status(p)["voice"]["state"] != "done":             # превью и видео — только по готовой озвучке
        raise RuntimeError("сначала нужна озвучка (этап «Озвучка»)")
    gpu.free()                                             # видеопамять — браузеру
    if stage == "preview":
        return step_stills(p, film)
    picture = step_render(p, film, draft=draft)
    mixwav = step_sound(p, film, music)
    out = step_final(p, film, picture, mixwav)
    log(f"ГОТОВО: {out}")
    return out


def run(p: Project, idea: str | None = None, seconds: int = 60, draft: bool = False, music: str | None = None,
        lang: str | None = None, stop_after: str | None = None, orient: str | None = None) -> Path | None:
    """Весь конвейер подряд (CLI). stop_after = script | images | voice | stills | preview."""
    m = p.meta()
    m.update({k: v for k, v in {"idea": idea, "seconds": seconds if not p.script.exists() else m.get("seconds"),
                                "lang": lang, "orient": orient}.items() if v})
    p.save_meta(m)
    if not p.script.exists():
        run_stage(p, "script")
    stop_after = {"stills": "preview"}.get(stop_after, stop_after)
    if stop_after == "script":
        return p.script
    out = None
    for s in ("images", "voice", "preview" if stop_after == "preview" else "final"):
        out = run_stage(p, s, draft=draft, music=music)
        if s == stop_after:
            break
    return out
