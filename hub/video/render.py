"""Детерминированный рендер film.html в MP4: headless Chrome (Playwright) → JPEG-кадры → ffmpeg.

Страница отдаётся с фиктивного http-origin (http://film.local/), все запросы обслуживаются с диска,
поэтому картинки не «пачкают» canvas и toDataURL работает.
Параллельно: N вкладок рендерят свои диапазоны кадров в сегменты, затем склейка без перекодирования.
"""
from __future__ import annotations

from .. import progress as hub_progress

import asyncio
import base64
import json
import mimetypes
import shutil
import subprocess
import time
from pathlib import Path

from playwright.async_api import async_playwright

ENGINE_DIR = Path(__file__).parent / "engine"
ORIGIN = "http://film.local"
ENCODE = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
          "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart"]

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def find_browser() -> str | None:
    for c in CHROME_CANDIDATES:
        if Path(c).exists():
            return c
    return None


def web_film(film: dict, project: Path) -> dict:
    """Пути к картинкам из проекта → URL на фиктивном origin."""
    film = json.loads(json.dumps(film))
    for sc in film["scenes"]:
        img = sc.get("image")
        if img and not str(img).startswith(("http://", "https://", "data:")):
            p = (project / img).resolve()
            sc["image"] = f"{ORIGIN}/project/{p.relative_to(project.resolve()).as_posix()}" if p.exists() else None
    return film


async def _route(route, project: Path):
    url = route.request.url
    rel = url[len(ORIGIN) + 1:].split("?")[0]
    if rel.startswith("engine/"):
        path = ENGINE_DIR / rel[len("engine/"):]
    elif rel.startswith("project/"):
        path = project / rel[len("project/"):]
    else:
        return await route.continue_()       # шрифты/CDN — из сети
    if not path.exists():
        return await route.fulfill(status=404, body="not found")
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    await route.fulfill(status=200, body=path.read_bytes(), headers={"content-type": ctype})


async def _open(browser, film: dict, project: Path):
    page = await browser.new_page(viewport={"width": 800, "height": 450})
    page.on("console", lambda m: m.type in ("warning", "error") and print(f"  [page {m.type}] {m.text}"))
    page.on("pageerror", lambda e: print(f"  [page error] {e}"))
    await page.route(f"{ORIGIN}/**", lambda r: _route(r, project))
    await page.add_init_script(f"window.FILM = {json.dumps(film, ensure_ascii=False)};")
    await page.goto(f"{ORIGIN}/engine/film.html?capture=1")
    meta = await page.evaluate("window.READY")
    return page, meta


async def _render_range(browser, film, project, start, end, out: Path, fps, quality, progress):
    page, _ = await _open(browser, film, project)
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(fps),
                           "-c:v", "mjpeg", "-i", "-", *ENCODE, str(out)], stdin=subprocess.PIPE)
    try:
        for i in range(start, end):
            url = await page.evaluate(f"window.captureFrame({i}, 'image/jpeg', {quality})")
            ff.stdin.write(base64.b64decode(url.split(",", 1)[1]))
            progress[0] += 1
    finally:
        ff.stdin.close()
        ff.wait()
        await page.close()
    if ff.returncode != 0:
        raise RuntimeError(f"ffmpeg failed on segment {out.name}")


async def _render(film, project, out, workers, quality, frames_only):
    browser_path = find_browser()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            executable_path=browser_path, headless=True,
            args=["--enable-gpu", "--ignore-gpu-blocklist", "--use-angle=d3d11", "--enable-unsafe-swiftshader"])
        page, meta = await _open(browser, film, project)
        renderer = await page.evaluate(
            "(() => { const g = document.createElement('canvas').getContext('webgl');"
            " const e = g && g.getExtension('WEBGL_debug_renderer_info');"
            " return e ? g.getParameter(e.UNMASKED_RENDERER_WEBGL) : 'unknown'; })()")
        total = meta["frames"] if frames_only is None else len(frames_only)
        print(f"  кадров {meta['frames']} · {meta['fps']} fps · {meta['width']}x{meta['height']} · GPU: {renderer}")

        if frames_only is not None:            # отдельные стоп-кадры для превью
            out.mkdir(parents=True, exist_ok=True)
            for i in frames_only:
                url = await page.evaluate(f"window.captureFrame({i}, 'image/jpeg', 0.9)")
                (out / f"frame_{i:05d}.jpg").write_bytes(base64.b64decode(url.split(",", 1)[1]))
            await page.close()
            await browser.close()
            return meta
        # звуковые события (пункты, счётчики, переходы) — с теми же таймингами, что и анимация
        meta["cues"] = await page.evaluate("window.soundCues ? window.soundCues() : []")
        await page.close()

        n = meta["frames"]
        workers = max(1, min(workers, n // 30 or 1))
        seg_dir = out.parent / f".{out.stem}-segments"
        shutil.rmtree(seg_dir, ignore_errors=True)
        seg_dir.mkdir(parents=True)
        bounds = [round(n * k / workers) for k in range(workers + 1)]
        segs = [seg_dir / f"seg{k:02d}.mp4" for k in range(workers)]
        progress = [0]
        t0 = time.time()

        async def report():
            while progress[0] < total:
                await asyncio.sleep(5)
                done = progress[0]
                el = time.time() - t0
                eta = el / done * (total - done) if done else 0
                hub_progress.report(100 * done / total, f"{done}/{total} кадров", eta=eta)

        rep = asyncio.create_task(report())
        await asyncio.gather(*[
            _render_range(browser, film, project, bounds[k], bounds[k + 1], segs[k], meta["fps"], quality, progress)
            for k in range(workers)])
        rep.cancel()
        await browser.close()

    lst = seg_dir / "list.txt"
    lst.write_text("".join(f"file '{s.name}'\n" for s in segs), encoding="utf-8")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", str(out)], check=True)
    shutil.rmtree(seg_dir, ignore_errors=True)
    print(f"  готово за {time.time() - t0:.0f} с → {out}")
    return meta


def render(film: dict, project: Path, out: Path, workers: int = 3, quality: float = 0.92) -> dict:
    """Рендер всего фильма в MP4 (без звука)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    return asyncio.run(_render(web_film(film, project), project, out, workers, quality, None))


def stills(film: dict, project: Path, out_dir: Path, frames: list[int]) -> dict:
    """Отдельные кадры в JPEG (превью сцен)."""
    return asyncio.run(_render(web_film(film, project), project, out_dir, 1, 0.9, frames))
