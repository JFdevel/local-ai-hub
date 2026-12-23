"""AI Hub — локальные нейросети и инструменты одной командой.

  python -m hub doctor                         что установлено и запущено
  python -m hub video "идея" [--seconds 60]    видео из идеи (сценарий → картинки → голос → рендер → звук)
  python -m hub video "идея" --script-only     только сценарий (поправить руками, потом resume)
  python -m hub resume projects/<папка>        продолжить проект с места остановки
  python -m hub stage projects/<папка> voice   один этап (script|images|voice|preview|final), --scenes s02,s05
  python -m hub admin                          админ-панель: http://127.0.0.1:8090
  python -m hub from-script file.json          видео из готового сценария
  python -m hub chat "вопрос"                  локальная LLM (без текста — интерактивный чат)
  python -m hub image "prompt" -o out.png      картинка
  python -m hub image-edit "инструкция" -i a.png -i b.png -o out.png   правка/слияние (Qwen-Image 2.1)
  python -m hub tts "текст" -o out.wav         озвучка
  python -m hub stt файл.mp4 [--srt]           видео/аудио → текст
  python -m hub free                           выгрузить все модели из видеопамяти
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import gpu
from .config import CFG, ROOT


def cmd_doctor(a):
    from .services import image, llm, stt, tts
    from .video.render import find_browser
    ok = lambda b: "✔" if b else "✘"  # noqa: E731
    print("Инструменты:")
    for tool in ("ffmpeg", "ffprobe", "ollama", "git", "uv"):
        print(f"  {ok(shutil.which(tool))} {tool}")
    print(f"  {ok(find_browser())} браузер для рендера: {find_browser() or 'не найден'}")
    print(f"\nGPU: {gpu.vram()} MiB (занято, всего)")
    print("\nСервисы:")
    print(f"  {ok(llm.available())} LLM (Ollama)        {llm.URL}  модель: {CFG['llm']['model']}  загружены: {llm.loaded()}")
    print(f"  {ok(image.available())} Картинки (ComfyUI) {image.URL}")
    print(f"  {ok(tts.server_available())} TTS сервер          {tts.URL}  (сейчас движок: {tts.engine()})")
    print(f"  {ok(stt.available())} STT сервер          {stt.URL}")


def _project(folder: str):
    from .video.pipeline import Project
    p = Path(folder)
    if not p.is_absolute():
        p = (Path.cwd() / p) if (Path.cwd() / p).exists() else ROOT / p
    if not (p / "script.json").exists() and not (p / "idea.txt").exists():
        sys.exit(f"Нет проекта в {p}")
    return Project(p)


def cmd_video(a):
    from .services import llm
    from .video import pipeline
    if not llm.available():
        sys.exit("Ollama не запущена: нужна для сценария. Запустите `ollama serve` или используйте from-script.")
    p = pipeline.new_project(a.idea, a.name, seconds=a.seconds, orient=a.orient, lang=a.lang)
    print(f"Проект: {p.dir}")
    stop = "script" if a.script_only else ("stills" if a.stills else None)
    out = pipeline.run(p, a.idea, seconds=a.seconds, draft=a.draft, music=a.music, lang=a.lang, stop_after=stop,
                       orient=a.orient)
    if a.script_only:
        print(f"\nСценарий: {out}\nПоправьте и продолжите: python -m hub resume \"{p.dir}\"")


def cmd_resume(a):
    from .video import pipeline
    p = _project(a.folder)
    stop = "stills" if a.stills else None
    pipeline.run(p, draft=a.draft, music=a.music, stop_after=stop, orient=a.orient)


def cmd_stage(a):
    from .video import pipeline
    p = _project(a.folder)
    scenes = set(x.strip() for x in a.scenes.split(",") if x.strip()) if a.scenes else None
    if a.stage == "status":
        for s, st in pipeline.status(p).items():
            print(f"  {s:8s} {st['state']:5s} {'✔ утверждён' if st['approved'] else '':12s} {st['note']}")
        return
    if a.stage == "approve":
        pipeline.approve(p, a.what)
        return
    out = pipeline.run_stage(p, a.stage, scenes=scenes, force=a.force, draft=a.draft, music=a.music)
    if out:
        print(f"→ {out}")


def cmd_admin(a):
    from .admin.server import serve
    serve(a.host, a.port, open_browser=not a.no_browser)


def cmd_from_script(a):
    from .video import pipeline, script
    src = Path(a.file)
    film = script.normalize(json.loads(src.read_text(encoding="utf-8")))
    if a.orient or "format" not in film:
        film["format"] = pipeline.video_format(a.orient)
    p = pipeline.new_project(film.get("title", src.stem), a.name or pipeline.slug(film.get("title", src.stem)))
    p.save(film)
    print(f"Проект: {p.dir}")
    pipeline.run(p, idea=film.get("logline", film.get("title", "")), draft=a.draft, music=a.music,
                 stop_after="stills" if a.stills else None, orient=a.orient)


def cmd_chat(a):
    from .services import llm
    if a.prompt:
        print(llm.chat([{"role": "user", "content": " ".join(a.prompt)}], model=a.model))
        return
    hist = []
    print(f"Чат с {a.model or CFG['llm']['model']} (пустая строка — выход)")
    while (q := input("> ").strip()):
        hist.append({"role": "user", "content": q})
        ans = llm.chat(hist, model=a.model)
        hist.append({"role": "assistant", "content": ans})
        print(ans, "\n")


def cmd_image(a):
    from .services import image
    gpu.free(keep="image")
    out = image.generate(" ".join(a.prompt), Path(a.out), width=a.width, height=a.height, seed=a.seed)
    print(out)


def cmd_image_edit(a):
    from .services import image
    gpu.free(keep="image")
    out = image.edit(" ".join(a.prompt), [Path(p) for p in a.image], Path(a.out), seed=a.seed)
    print(out)


def cmd_tts(a):
    from .services import tts
    if tts.engine() == "server":
        gpu.free(keep="tts")
    print(tts.synth(" ".join(a.text), Path(a.out), voice=a.voice, instruct=a.instruct))


def cmd_stt(a):
    from .services import stt
    if not stt.available():
        sys.exit("STT сервер не запущен: .\\scripts\\start.ps1 stt")
    gpu.free(keep="stt")
    src = Path(a.file)
    res = stt.transcribe(src, language=a.lang, words=False)
    txt = src.with_suffix(".txt")
    txt.write_text(res["text"], encoding="utf-8")
    print(res["text"][:2000])
    print(f"\n→ {txt}")
    if a.srt:
        srt = src.with_suffix(".srt")
        srt.write_text(stt.to_srt(res), encoding="utf-8")
        print(f"→ {srt}")


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="hub", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("free").set_defaults(fn=lambda a: (gpu.free(), print("видеопамять освобождена", gpu.vram())))

    def video_opts(s):
        s.add_argument("--draft", action="store_true", help="черновик в половину размера")
        s.add_argument("--music", help="фоновая музыка (файл)")
        s.add_argument("--stills", action="store_true", help="остановиться на кадрах-превью сцен")
        g = s.add_mutually_exclusive_group()
        g.add_argument("--vertical", dest="orient", action="store_const", const="vertical", help="9:16 (Shorts, Reels)")
        g.add_argument("--horizontal", dest="orient", action="store_const", const="horizontal", help="16:9 (YouTube)")

    s = sub.add_parser("video", help="видео из идеи")
    s.add_argument("idea")
    s.add_argument("--seconds", type=int, default=60)
    s.add_argument("--name")
    s.add_argument("--lang")
    s.add_argument("--script-only", action="store_true")
    video_opts(s)
    s.set_defaults(fn=cmd_video)

    s = sub.add_parser("resume", help="продолжить проект")
    s.add_argument("folder")
    video_opts(s)
    s.set_defaults(fn=cmd_resume)

    s = sub.add_parser("stage", help="один этап проекта: script | images | voice | preview | final | status | approve")
    s.add_argument("folder")
    s.add_argument("stage", choices=["script", "images", "voice", "preview", "final", "status", "approve"])
    s.add_argument("what", nargs="?", help="для approve: какой этап утвердить")
    s.add_argument("--scenes", help="только эти сцены, через запятую: s02,s05")
    s.add_argument("--force", action="store_true", help="переделать этап целиком")
    s.add_argument("--draft", action="store_true")
    s.add_argument("--music")
    s.set_defaults(fn=cmd_stage)

    s = sub.add_parser("admin", help="админ-панель в браузере")
    s.add_argument("--host", default=CFG.get("admin", {}).get("host", "127.0.0.1"))
    s.add_argument("--port", type=int, default=CFG.get("admin", {}).get("port", 8090))
    s.add_argument("--no-browser", action="store_true")
    s.set_defaults(fn=cmd_admin)

    s = sub.add_parser("from-script", help="видео из готового script.json")
    s.add_argument("file")
    s.add_argument("--name")
    video_opts(s)
    s.set_defaults(fn=cmd_from_script)

    s = sub.add_parser("chat")
    s.add_argument("prompt", nargs="*")
    s.add_argument("--model")
    s.set_defaults(fn=cmd_chat)

    s = sub.add_parser("image")
    s.add_argument("prompt", nargs="+")
    s.add_argument("-o", "--out", default="image.png")
    s.add_argument("--width", type=int)
    s.add_argument("--height", type=int)
    s.add_argument("--seed", type=int)
    s.set_defaults(fn=cmd_image)

    s = sub.add_parser("image-edit", help="правка или слияние картинок через Qwen-Image 2.1")
    s.add_argument("prompt", nargs="+", help="инструкция; в тексте можно ссылаться на <image1> и <image2>")
    s.add_argument("-i", "--image", action="append", required=True, help="первая — холст, вторая — что вклеить")
    s.add_argument("-o", "--out", default="edit.png")
    s.add_argument("--seed", type=int)
    s.set_defaults(fn=cmd_image_edit)

    s = sub.add_parser("tts")
    s.add_argument("text", nargs="+")
    s.add_argument("-o", "--out", default="speech.wav")
    s.add_argument("--voice")
    s.add_argument("--instruct", help="манера речи (для встроенных голосов Qwen3-TTS)")
    s.set_defaults(fn=cmd_tts)

    s = sub.add_parser("stt")
    s.add_argument("file")
    s.add_argument("--lang")
    s.add_argument("--srt", action="store_true")
    s.set_defaults(fn=cmd_stt)

    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
