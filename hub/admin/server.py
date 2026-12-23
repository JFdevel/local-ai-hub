"""Админ-панель AI Hub: проекты по этапам с подтверждением, правка сценария, картинок и голоса, настройки моделей.

  python -m hub admin            → http://127.0.0.1:8090

Только стандартная библиотека (PyPI на этом ПК ненадёжен). Каждый этап запускается отдельным процессом
`python -m hub stage …`: свежие настройки, можно остановить, падение не роняет панель. Видеокарта одна, поэтому
одновременно идёт одна задача. Ход этапа — из файла прогресса (hub/progress.py, HUB_PROGRESS) и лога.
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from .. import gpu
from ..config import ROOT, load
from ..services import image, llm, stt, tts
from ..video import pipeline, script
from . import settings

STATIC = Path(__file__).parent / "static"
ENGINE = ROOT / "hub" / "video" / "engine" / "film.html"
SERVICES = {"llm": ("LLM · Ollama", llm.available), "image": ("Картинки · ComfyUI", image.available),
            "tts": ("Голос · TTS", lambda: tts._up(tts.URL)), "vox": ("Голос · VoxCPM2", tts.vox_available),
            "stt": ("Распознавание · Whisper", stt.available)}


def log(msg: str):
    print(f"[admin] {msg}", flush=True)


# ── задачи ──────────────────────────────────────────────────────────────────

class Jobs:
    """Одна задача за раз: `python -m hub stage <проект> <этап>` в отдельном процессе."""

    def __init__(self):
        self.lock = threading.Lock()
        self.cur: dict | None = None
        self.history: list[dict] = []
        self.seq = 0

    def busy(self) -> bool:
        return bool(self.cur and self.cur["status"] == "running")

    def start(self, project: pipeline.Project, stage: str, scenes: list[str] | None = None, force=False,
              then: list[str] | None = None) -> dict:
        with self.lock:
            if self.busy():
                raise RuntimeError(f"уже идёт: {self.cur['project']} · {self.cur['stage']}")
            self.seq += 1
            logs = project.dir / "logs"
            logs.mkdir(exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            job = {"id": self.seq, "project": project.id, "stage": stage, "scenes": scenes or [], "force": force,
                   "status": "running", "started": time.time(), "ended": None, "code": None,
                   "log": str(logs / f"{stamp}-{stage}.log"), "progress_file": str(project.dir / ".progress.json"),
                   "then": then or []}
            Path(job["progress_file"]).unlink(missing_ok=True)
            cmd = [sys.executable, "-m", "hub", "stage", str(project.dir), stage]
            if scenes:
                cmd += ["--scenes", ",".join(scenes)]
            if force:
                cmd.append("--force")
            env = {**os.environ, "HUB_PROGRESS": job["progress_file"], "PYTHONIOENCODING": "utf-8",
                   "PYTHONUNBUFFERED": "1"}
            out = open(job["log"], "w", encoding="utf-8")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            job["proc"] = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT,
                                           creationflags=flags)
            job["_out"] = out
            self.cur = job
            threading.Thread(target=self._wait, args=(job,), daemon=True).start()
            log(f"старт {project.id} · {stage} {scenes or ''}")
            return self.public(job)

    def _wait(self, job: dict):
        code = job["proc"].wait()
        job["_out"].close()
        if job["status"] == "running":
            job["status"] = "done" if code == 0 else "error"
        job.update(code=code, ended=time.time())
        p = pipeline.Project(pipeline.PROJECTS / job["project"])
        m = p.meta()
        m["last_job"] = {k: job[k] for k in ("stage", "status", "code", "started", "ended", "log")}
        if job["status"] == "error":
            m["last_job"]["error"] = tail(job["log"], 12)
        p.save_meta(m)
        with self.lock:
            self.history.insert(0, self.public(job))
            del self.history[30:]
        log(f"конец {job['project']} · {job['stage']}: {job['status']} ({code})")
        if job["status"] == "done" and job["then"]:          # цепочка: «утвердить и дальше»
            nxt, rest = job["then"][0], job["then"][1:]
            try:
                self.start(p, nxt, then=rest)
            except RuntimeError as e:
                log(str(e))

    def cancel(self) -> bool:
        job = self.cur
        if not self.busy():
            return False
        job["status"] = "cancelled"
        job["then"] = []
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(job["proc"].pid)], capture_output=True)   # с Chrome и ffmpeg
        return True

    @staticmethod
    def public(job: dict | None) -> dict | None:
        if not job:
            return None
        out = {k: v for k, v in job.items() if not k.startswith("_") and k != "proc"}
        try:
            out["progress"] = json.loads(Path(job["progress_file"]).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out["progress"] = None
        out["tail"] = tail(job["log"], 8)
        out["elapsed"] = round((job["ended"] or time.time()) - job["started"], 1)
        return out


def tail(path: str, n: int) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace").replace("\r", "\n")
    except OSError:
        return ""
    lines = [x for x in text.split("\n") if x.strip() and "SoX" not in x and "flash-attn" not in x]
    return "\n".join(lines[-n:])


JOBS = Jobs()
PHOTO_DIR = ROOT / "studio" / "photos"
_photo = {"running": False, "lock": threading.Lock()}


def gpu_held() -> str | None:
    if JOBS.busy():
        return "идёт задача видео — дождитесь её"
    if _photo["running"]:
        return "сейчас рисуется фото — дождитесь"
    return None


# ── проекты ─────────────────────────────────────────────────────────────────

def project(pid: str) -> pipeline.Project:
    if not re.fullmatch(r"[\w.\-]+", pid) or pid.startswith("_"):
        raise KeyError(pid)
    p = pipeline.Project(pipeline.PROJECTS / pid)
    if not p.dir.is_dir():
        raise KeyError(pid)
    return p


def _url(p: pipeline.Project, rel: str) -> str | None:
    f = p.dir / rel
    return f"/files/{p.id}/{rel}?v={int(f.stat().st_mtime)}" if f.exists() else None


def _thumb(p: pipeline.Project) -> str | None:
    for rel in ("review/001.jpg", "review/002.jpg"):
        if (p.dir / rel).exists():
            return _url(p, rel)
    imgs = sorted((p.dir / "assets").glob("*.png")) if (p.dir / "assets").exists() else []
    return _url(p, imgs[0].relative_to(p.dir).as_posix()) if imgs else None


def list_projects() -> list[dict]:
    out = []
    if not pipeline.PROJECTS.exists():
        return out
    for d in pipeline.PROJECTS.iterdir():
        if not d.is_dir() or d.name.startswith(("_", ".")):
            continue
        p = pipeline.Project(d)
        if not p.script.exists() and not (d / "idea.txt").exists():
            continue
        m = p.meta()
        title = ""
        if p.script.exists():
            try:
                title = p.load().get("title", "")
            except ValueError:
                pass
        mtime = max((f.stat().st_mtime for f in (p.script, p.meta_file, d / "idea.txt") if f.exists()), default=0)
        out.append({"id": p.id, "title": title or m.get("idea", p.id)[:80], "idea": m.get("idea", ""),
                    "created": m.get("created", ""), "mtime": mtime, "status": pipeline.status(p),
                    "thumb": _thumb(p), "running": bool(JOBS.busy() and JOBS.cur["project"] == p.id)})
    return sorted(out, key=lambda x: -x["mtime"])


def project_view(p: pipeline.Project) -> dict:
    m = p.meta()
    film = p.load() if p.script.exists() else None
    files = {"images": {}, "voice": {}, "frames": {}}
    if film:
        for k, sc in enumerate(film.get("scenes", []), 1):
            if sc.get("image"):
                files["images"][sc["id"]] = _url(p, sc["image"])
            files["voice"][sc["id"]] = _url(p, f"audio/vo/{sc['id']}.wav")
            files["frames"][sc["id"]] = _url(p, f"review/{k:03d}.jpg")
        mp4 = pipeline.final_path(p, film)
        files["final"] = _url(p, mp4.name)
        files["srt"] = _url(p, mp4.with_suffix(".srt").name)
    files["sheet"] = _url(p, "review/sheet.jpg")
    job = JOBS.public(JOBS.cur) if JOBS.cur and JOBS.cur["project"] == p.id else None
    return {"id": p.id, "meta": m, "film": film, "status": pipeline.status(p), "files": files, "job": job,
            "voice_ok": {sc["id"]: pipeline._voice_ok(p, sc) for sc in (film or {}).get("scenes", [])},
            "image_ok": {sc["id"]: pipeline._image_ok(p, sc) for sc in (film or {}).get("scenes", [])
                         if sc.get("layout") == "image"}}


def save_script(p: pipeline.Project, film: dict):
    if not isinstance(film, dict) or not isinstance(film.get("scenes"), list) or not film["scenes"]:
        raise ValueError("в сценарии должны быть сцены")
    used = set()
    for sc in film["scenes"]:                               # id сцен стабильны: к ним привязаны голос и картинки
        if not sc.get("id") or sc["id"] in used:
            k = 1
            while f"s{k:02d}" in used or any(s.get("id") == f"s{k:02d}" for s in film["scenes"]):
                k += 1
            sc["id"] = f"s{k:02d}"
        used.add(sc["id"])
        if sc.get("layout") not in script.LAYOUTS:
            sc["layout"] = "statement"
    old = p.load() if p.script.exists() else {}
    for key in ("format", "duration", "plan", "notes", "check_notes", "models"):
        if key in old and key not in film:
            film[key] = old[key]
    p.save(film)


def rewrite_scene(p: pipeline.Project, sid: str, instruction: str) -> dict:
    """Переписать одну сцену по указанию (модель роли outline), экран — заново (модель роли screen)."""
    film = p.load()
    idx = next(i for i, s in enumerate(film["scenes"]) if s["id"] == sid)
    sc = film["scenes"][idx]
    ctx = "\n".join(f"{i + 1}. [{s['layout']}] {s.get('narration', '')}" for i, s in enumerate(film["scenes"]))
    schema = {"type": "object", "properties": {"layout": {"type": "string", "enum": script.LAYOUTS},
                                               "visual": {"type": "string"}, "narration": {"type": "string"},
                                               "delivery": {"type": "string"}},
              "required": ["layout", "visual", "narration", "delivery"]}
    raw = llm.chat([{"role": "system", "content": "Ты редактор сценариев коротких познавательных видео. Перепиши одну "
                     "сцену по указанию автора. visual — что зритель видит на экране (конкретный предмет, персонаж, "
                     "метафора); narration — реплика диктора об этом изображении, 1–2 коротких предложения для чтения "
                     "вслух, связана с соседними сценами, только проверенные факты, числа словами; delivery — как "
                     "произнести, 1–4 слова по смыслу. Верни JSON."},
                    {"role": "user", "content": f"Тема: {film.get('title', '')}\nВсе сцены:\n{ctx}\n\nПерепиши сцену "
                     f"{idx + 1}. Указание: {instruction or 'сделай лучше'}"}],
                   model=llm.role("outline"), schema=schema, temperature=0.6)
    new = json.loads(raw)
    sc["layout"] = new["layout"] if new.get("layout") in script.LAYOUTS else sc["layout"]
    sc["narration"] = new["narration"].strip()
    for k in ("visual", "delivery"):
        if str(new.get(k, "")).strip():
            sc[k] = new[k].strip()
    if sc["layout"] == "image" and sc.get("image_prompt") and new.get("visual"):
        sc.pop("image_prompt")                  # картинка должна показать новый visual — промпт пишем заново
    tmp = {"scenes": [sc]}
    script.fill_screens(tmp, film.get("title", ""), film.get("plan", ""), p.meta().get("lang", "ru"), llm.role("screen"))
    if sc["layout"] == "image" and not sc.get("image_prompt"):
        script.fill_image_prompts(tmp, film.get("title", ""), llm.role("image_prompt"), 1)
    film["scenes"][idx] = script.normalize({"scenes": [sc]})["scenes"][0] | {"id": sid}
    p.save(film)
    return film["scenes"][idx]


def preview_html(p: pipeline.Project) -> str:
    """film.html с внедрённым сценарием: живой предпросмотр без рендера (картинки — из /files/<проект>/)."""
    film = p.load()
    film.setdefault("format", pipeline.video_format(p.meta().get("orient")))
    html = ENGINE.read_text(encoding="utf-8")
    inject = (f'<base href="/files/{p.id}/">\n<script>window.FILM = '
              f'{json.dumps(film, ensure_ascii=False).replace("</", "<\\/")};</script>\n')
    return html.replace("<script>", inject + "<script>", 1)


# ── сервисы и настройки ─────────────────────────────────────────────────────

_svc_cache = {"t": 0.0, "v": None}


def services(fresh=False) -> dict:
    if fresh or time.time() - _svc_cache["t"] > 4 or not _svc_cache["v"]:
        res = {}
        for k, (label, fn) in SERVICES.items():
            try:
                ok = bool(fn())
            except Exception:  # noqa: BLE001
                ok = False
            res[k] = {"label": label, "ok": ok}
        used, total = 0, 0
        m = re.match(r"\s*(\d+)\s*MiB,\s*(\d+)\s*MiB", gpu.vram())
        if m:
            used, total = int(m.group(1)), int(m.group(2))
        _svc_cache.update(t=time.time(), v={"services": res, "vram": {"used": used, "total": total}})
    return _svc_cache["v"]


def start_service(name: str):
    if name not in SERVICES:
        raise KeyError(name)
    subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                      str(ROOT / "scripts" / "start.ps1"), name], cwd=ROOT,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _svc_cache["t"] = 0


def voices() -> list[dict]:
    # VoxCPM2 клонирует любой образец из voices/; narrator создаётся по описанию при первом запуске
    names = sorted({f.stem for f in (ROOT / "voices").glob("*.wav")} | {"narrator"})
    out = [{"id": f"vox:{n}", "label": f"{n} — VoxCPM2" + (" (диктор по описанию)" if n == "narrator" else ", клон"),
            "group": "VoxCPM2 (интонация по смыслу, Apache 2.0)"} for n in names]
    try:
        v = httpx.get(f"{tts.URL}/voices", timeout=3).json()
        out += [{"id": s, "label": f"{s.split(':')[1]} — Silero, русский", "group": "Silero (нативный русский)"}
                for s in v.get("silero", [])]
        out += [{"id": s, "label": s, "group": "Qwen3-TTS (встроенные)"} for s in v.get("builtin", [])]
        out += [{"id": s, "label": f"{s} — клон из voices/", "group": "Свои образцы"} for s in v.get("cloned", [])]
    except (httpx.HTTPError, ValueError):
        pass
    out.append({"id": "default", "label": "default (Ryan)", "group": "Qwen3-TTS (встроенные)"})
    return out


def settings_view() -> dict:
    cfg = load()
    return {"groups": settings.view(cfg), "models": llm.models(), "voices": voices(),
            "roles": llm.ROLES, "local_file": str(settings.LOCAL)}


# ── HTTP ────────────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = "hub-admin"

    def log_message(self, fmt, *args):            # тихо: панель опрашивает сервер каждую секунду
        pass

    # ответы
    def send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, data, code: int = 200):
        self.send(code, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def error(self, code: int, msg: str):
        self.json({"error": msg}, code)

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8"))

    def file(self, path: Path):
        if not path.is_file():
            return self.error(404, "нет файла")
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        size = path.stat().st_size
        rng = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        with open(path, "rb") as f:
            if rng and (rng.group(1) or rng.group(2)):        # перемотка видео и звука в браузере
                a = int(rng.group(1)) if rng.group(1) else max(0, size - int(rng.group(2)))
                b = int(rng.group(2)) if rng.group(1) and rng.group(2) else size - 1
                b = min(b, size - 1)
                f.seek(a)
                data = f.read(b - a + 1)
                self.send_response(206)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Range", f"bytes {a}-{b}/{size}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            data = f.read()
        self.send(200, data, ctype, {"Accept-Ranges": "bytes"})

    # маршруты
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_PUT(self):
        self.route("PUT")

    def do_DELETE(self):
        self.route("DELETE")

    def route(self, method: str):
        u = urlparse(self.path)
        path, q = unquote(u.path), parse_qs(u.query)
        try:
            for (m, rx), fn in ROUTES:
                if m == method:
                    mt = re.fullmatch(rx, path)
                    if mt:
                        return fn(self, *mt.groups(), q=q)
            self.error(404, f"нет такого адреса: {path}")
        except KeyError as e:
            self.error(404, f"не найдено: {e}")
        except (ValueError, RuntimeError) as e:
            self.error(400, str(e))
        except (ConnectionError, BrokenPipeError):
            pass
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.error(500, f"{type(e).__name__}: {e}")


def r_static(h, name="index.html", q=None):
    name = name or "index.html"
    f = (STATIC / name).resolve()
    if STATIC.resolve() not in f.parents or not f.is_file():
        return h.error(404, "нет файла")
    h.file(f)


def r_files(h, pid, rel, q=None):
    p = project(pid)
    f = (p.dir / rel).resolve()
    if p.dir.resolve() not in f.parents:
        return h.error(403, "вне проекта")
    h.file(f)


def r_preview(h, pid, q=None):
    h.send(200, preview_html(project(pid)).encode("utf-8"), "text/html; charset=utf-8")


def r_state(h, q=None):
    h.json({**services(), "job": JOBS.public(JOBS.cur), "history": JOBS.history[:10]})


def r_projects(h, q=None):
    h.json(list_projects())


def r_project_new(h, q=None):
    b = h.body()
    idea = str(b.get("idea", "")).strip()
    if len(idea) < 5:
        raise ValueError("опишите идею подробнее")
    orient = b.get("orient") if b.get("orient") in ("vertical", "horizontal") else None
    name = pipeline.slug(b["name"]) if b.get("name") else None
    p = pipeline.new_project(idea, name, seconds=int(b.get("seconds") or 60), orient=orient)
    job = None
    if b.get("start", True):
        held = gpu_held()
        if held:
            raise RuntimeError(held)
        if not llm.available():
            raise RuntimeError("Ollama не запущена — запустите LLM на вкладке «Сервисы»")
        job = JOBS.start(p, "script")
    h.json({"id": p.id, "job": job})


def r_project(h, pid, q=None):
    h.json(project_view(project(pid)))


def r_project_delete(h, pid, q=None):
    p = project(pid)
    if JOBS.busy() and JOBS.cur["project"] == pid:
        raise RuntimeError("сначала остановите задачу проекта")
    trash = pipeline.PROJECTS / "_trash"
    trash.mkdir(exist_ok=True)
    dest = trash / f"{pid}-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.move(str(p.dir), str(dest))                      # не удаляем насовсем — в корзину
    h.json({"ok": True, "trash": str(dest)})


def r_meta(h, pid, q=None):
    p = project(pid)
    b = h.body()
    m = p.meta()
    for k in ("idea", "seconds", "orient"):
        if k in b:
            m[k] = int(b[k]) if k == "seconds" else b[k]
    p.save_meta(m)
    if "idea" in b:
        (p.dir / "idea.txt").write_text(m["idea"], encoding="utf-8")
    h.json(project_view(p))


def r_script(h, pid, q=None):
    p = project(pid)
    if JOBS.busy() and JOBS.cur["project"] == pid and JOBS.cur["stage"] in ("script", "images", "voice"):
        raise RuntimeError("этап ещё идёт — сохраните после него")
    save_script(p, h.body().get("film"))
    h.json(project_view(p))


def r_run(h, pid, q=None):
    held = gpu_held()
    if held and not JOBS.busy():
        raise RuntimeError(held)
    p = project(pid)
    b = h.body()
    stage = b.get("stage")
    if stage not in pipeline.STAGE_IDS:
        raise ValueError(f"этап: {', '.join(pipeline.STAGE_IDS)}")
    need = {"script": "llm", "images": "image", "voice": "tts"}.get(stage)
    if need and not services(fresh=True)["services"][need]["ok"] and not (stage == "voice"):
        raise RuntimeError(f"сервис «{SERVICES[need][0]}» не запущен")
    then = [s for s in b.get("then", []) if s in pipeline.STAGE_IDS]
    job = JOBS.start(p, stage, scenes=b.get("scenes") or None, force=bool(b.get("force")), then=then)
    h.json({"job": job})


def r_approve(h, pid, q=None):
    p = project(pid)
    b = h.body()
    stage = b.get("stage")
    if stage not in pipeline.STAGE_IDS:
        raise ValueError("нет такого этапа")
    pipeline.approve(p, stage, bool(b.get("value", True)))
    job = None
    if b.get("next") and b.get("value", True):
        i = pipeline.STAGE_IDS.index(stage)
        st = pipeline.status(p)
        nxt = next((s for s in pipeline.STAGE_IDS[i + 1:] if st[s]["state"] != "done"), None)
        if nxt:
            job = JOBS.start(p, nxt)
    h.json({"job": job, "status": pipeline.status(p)})


def r_rewrite(h, pid, sid, q=None):
    p = project(pid)
    held = gpu_held()
    if held:
        raise RuntimeError(held)
    b = h.body()
    h.json({"scene": rewrite_scene(p, sid, str(b.get("instruction", ""))), "view": project_view(p)})


def r_cancel(h, q=None):
    h.json({"ok": JOBS.cancel()})


def r_log(h, pid, q=None):
    p = project(pid)
    logs = sorted((p.dir / "logs").glob("*.log")) if (p.dir / "logs").exists() else []
    h.json({"logs": [{"name": f.name, "text": tail(str(f), int(q.get("n", ["300"])[0]))} for f in logs[-5:]][::-1]})


def r_settings(h, q=None):
    h.json(settings_view())


def r_settings_save(h, q=None):
    settings.update(h.body().get("changes", {}))
    h.json(settings_view())


def r_service_start(h, name, q=None):
    start_service(name)
    h.json({"ok": True})


def _photo_items() -> list:
    f = PHOTO_DIR / "index.json"
    if not f.is_file():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _decode_image(data: str) -> bytes:
    raw_b64 = data.split(",", 1)[1] if data.strip().startswith("data:") and "," in data[:80] else data
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except Exception as e:
        raise ValueError("не удалось прочитать прикреплённое фото") from e
    if not 32 <= len(raw) <= 15_000_000:
        raise ValueError("фото пустое или больше 15 МБ")
    if not (raw.startswith(b"\x89PNG") or raw.startswith(b"\xff\xd8") or (raw.startswith(b"RIFF") and b"WEBP" in raw[:16])):
        raise ValueError("нужен файл PNG, JPEG или WebP")
    return raw


def r_photo_list(h, q=None):
    h.json({"items": _photo_items(), "running": _photo["running"]})


def r_photo_make(h, q=None):
    held = gpu_held()
    if held:
        raise RuntimeError(held)
    if not _photo["lock"].acquire(blocking=False):
        raise RuntimeError("сейчас рисуется фото — дождитесь")
    _photo["running"] = True
    rid = None
    paths: list[Path] = []
    try:
        b = h.body()
        prompt = str(b.get("prompt", "")).strip()
        if len(prompt) < 2:
            raise ValueError("напишите, что нарисовать или как изменить фото")
        if not image.available():
            raise RuntimeError("ComfyUI не запущен — включите его на вкладке «Сервисы»")
        attached = b.get("images") or []
        if not isinstance(attached, list) or len(attached) > 2:
            raise ValueError("можно прикрепить не больше двух фото")
        gpu.free(keep="image")
        PHOTO_DIR.mkdir(parents=True, exist_ok=True)
        rid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        refs: list[str] = []
        for i, img in enumerate(attached, 1):
            raw = _decode_image(str((img or {}).get("data", "")))
            ext = ".jpg" if raw.startswith(b"\xff\xd8") else ".webp" if raw.startswith(b"RIFF") else ".png"
            rel = f"refs/{rid}-{i}{ext}"
            dest = PHOTO_DIR / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            refs.append(rel)
            paths.append(dest)
        out = PHOTO_DIR / f"{rid}.png"
        if paths:
            image.edit(prompt, paths, out)
            mode = "edit"
        else:
            image.generate(prompt, out)
            mode = "generate"
        item = {"id": rid, "prompt": prompt, "mode": mode, "out": f"{rid}.png", "refs": refs, "created": time.time()}
        items = [item, *_photo_items()][:40]
        (PHOTO_DIR / "index.json").write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        h.json(item)
    except Exception:
        if rid:
            for pth in [*paths, PHOTO_DIR / f"{rid}.png"]:
                pth.unlink(missing_ok=True)
        raise
    finally:
        _photo["running"] = False
        _photo["lock"].release()


def r_studio_file(h, rel, q=None):
    root = PHOTO_DIR.resolve()
    f = (root / rel).resolve()
    if f != root and root not in f.parents:
        return h.error(403, "вне студии")
    h.file(f)


def r_free(h, q=None):
    held = gpu_held()
    if held:
        raise RuntimeError(held)
    gpu.free()
    _svc_cache["t"] = 0
    h.json(services(fresh=True))


ROUTES = [
    (("GET", r"/"), r_static),
    (("GET", r"/static/([\w.\-]+)"), r_static),
    (("GET", r"/files/([\w.\-]+)/(.+)"), r_files),
    (("GET", r"/preview/([\w.\-]+)"), r_preview),
    (("GET", r"/api/state"), r_state),
    (("GET", r"/api/projects"), r_projects),
    (("POST", r"/api/projects"), r_project_new),
    (("GET", r"/api/projects/([\w.\-]+)"), r_project),
    (("DELETE", r"/api/projects/([\w.\-]+)"), r_project_delete),
    (("PUT", r"/api/projects/([\w.\-]+)/meta"), r_meta),
    (("PUT", r"/api/projects/([\w.\-]+)/script"), r_script),
    (("POST", r"/api/projects/([\w.\-]+)/run"), r_run),
    (("POST", r"/api/projects/([\w.\-]+)/approve"), r_approve),
    (("POST", r"/api/projects/([\w.\-]+)/scenes/([\w]+)/rewrite"), r_rewrite),
    (("GET", r"/api/projects/([\w.\-]+)/logs"), r_log),
    (("POST", r"/api/jobs/cancel"), r_cancel),
    (("GET", r"/api/settings"), r_settings),
    (("PUT", r"/api/settings"), r_settings_save),
    (("POST", r"/api/services/(\w+)/start"), r_service_start),
    (("POST", r"/api/gpu/free"), r_free),
    (("GET", r"/api/photo"), r_photo_list),
    (("POST", r"/api/photo"), r_photo_make),
    (("GET", r"/studio/(.+)"), r_studio_file),
]


def serve(host: str = "127.0.0.1", port: int = 8090, open_browser: bool = True):
    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    srv = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}"
    print(f"Админ-панель: {url}  (Ctrl+C — выход)", flush=True)
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        JOBS.cancel()
        srv.server_close()
