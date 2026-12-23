"""Звук фильма: дорожка озвучки по таймлайну, музыка с «приседанием» под голос, мастер −14 LUFS, сведение с видео."""
from __future__ import annotations

import array
import json
import subprocess
import wave
from pathlib import Path

SR = 48000


def probe_duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(json.loads(out)["format"]["duration"])


# Очистка голоса нейросети. Silero и Qwen3-TTS дают «песочные» шипящие: энергия 8–12 кГц на −16 дБ от речи против
# −30…−35 у живой речи и VoxCPM2 (замер scripts/voice_lab.py). Де-эссер + мягкий срез верхов + шумодав пауз.
CLEAN = {"bright": "highpass=f=70,deesser=i=0.45:m=0.5:f=0.5,treble=g=-4:f=9000:t=s:w=0.7,afftdn=nf=-45:nr=20",
         "clean": "highpass=f=70,afftdn=nf=-50:nr=10"}


def to_wav48(src: Path, dst: Path, clean: str = "") -> Path:
    """Любой звук → 48 кГц моно 16 бит, с обрезкой тишины по краям. clean — цепочка фильтров ffmpeg (CLEAN)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    trim = "silenceremove=start_periods=1:start_threshold=-50dB,areverse,silenceremove=start_periods=1:start_threshold=-50dB,areverse"
    af = f"{CLEAN.get(clean, clean)},{trim}" if clean else trim
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-af", af,
                    "-ar", str(SR), "-ac", "1", "-sample_fmt", "s16", str(dst)], check=True)
    return dst


def build_voice_track(clips: list[tuple[float, Path]], duration: float, out: Path) -> Path:
    """Кладёт WAV-клипы (48к моно s16) на тишину длиной duration по смещениям в секундах."""
    buf = array.array("h", bytes(2 * int(duration * SR + SR)))
    for offset, path in clips:
        with wave.open(str(path), "rb") as w:
            data = array.array("h", w.readframes(w.getnframes()))
        o = int(offset * SR)
        n = min(len(data), len(buf) - o)
        buf[o:o + n] = data[:n]
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(buf[: int(duration * SR)].tobytes())
    return out


TARGET = "I=-14:TP=-1.5:LRA=11"


def _measure(path: Path) -> dict:
    """Первый проход loudnorm: замер громкости (для точного второго прохода)."""
    err = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", f"loudnorm={TARGET}:print_format=json",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    return json.loads(err[err.rindex("{"): err.rindex("}") + 1])


def mix(voice: Path | None, music: Path | None, duration: float, out: Path, music_gain_db: float = -16,
        sfx: Path | None = None) -> Path:
    """Голос + музыка (приседает под голос) + звуковые эффекты (sfx.py, уровень задан при сборке дорожки)
    → мастер −14 LUFS / −1.5 dBTP, стерео 48 кГц (двухпроходный loudnorm)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    pre = out.with_name(out.stem + ".pre.wav")
    _mix(voice, music, sfx, duration, pre, music_gain_db, master="anull")
    m = _measure(pre)
    master = (f"loudnorm={TARGET}:measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
              f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(pre), "-af", master, "-ar", str(SR), str(out)],
                   check=True)
    pre.unlink(missing_ok=True)
    return out


# Эффекты: лёгкая «комната» (два коротких отражения), чтобы синтезированные щелчки не звучали стерильно.
SFX_ROOM = "aecho=0.9:0.7:23|41:0.22|0.13"


def _mix(voice, music, sfx, duration, out, music_gain_db, master):
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    fmt = f"aresample={SR},aformat=sample_fmts=fltp:channel_layouts=stereo"
    graph, labels, idx = [], [], 0
    if voice:
        cmd += ["-i", str(voice)]
        graph.append(f"[{idx}:a]{fmt}" + (",asplit=2[v][sc]" if music else "[v]"))
        labels.append("[v]")
        idx += 1
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        fade = f"afade=t=out:st={max(0, duration - 2)}:d=2"
        if voice:
            graph.append(f"[{idx}:a]{fmt},volume={music_gain_db}dB,{fade}[m0]")
            graph.append("[m0][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[m]")
        else:
            graph.append(f"[{idx}:a]{fmt},{fade}[m]")
        labels.append("[m]")
        idx += 1
    if sfx:
        cmd += ["-i", str(sfx)]
        graph.append(f"[{idx}:a]{fmt},{SFX_ROOM}[s]")
        labels.append("[s]")
        idx += 1
    if not labels:
        cmd += ["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo"]
        graph.append(f"[0:a]{master}[a]")
    elif len(labels) == 1:
        graph.append(f"{labels[0]}{master}[a]")
    else:
        graph.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:duration=longest,{master}[a]")
    cmd += ["-filter_complex", ";".join(graph), "-map", "[a]",
            "-t", f"{duration:.3f}", "-ar", str(SR), "-ac", "2", str(out)]
    subprocess.run(cmd, check=True)
    return out


def mux(video: Path, audio: Path, out: Path) -> Path:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-i", str(audio),
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", str(out)],
                   check=True)
    return out


def write_srt(scenes: list[dict], out: Path, per: int = 7) -> Path:
    """Субтитры .srt из таймингов слов сцен (для загрузки на YouTube и т.п.)."""
    def ts(x):
        h, r = divmod(max(0.0, x), 3600)
        m, s = divmod(r, 60)
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{int(round((s % 1) * 1000)):03d}"
    rows, n = [], 1
    for sc in scenes:
        words = sc.get("words") or []
        for i in range(0, len(words), per):
            part = words[i:i + per]
            rows.append(f"{n}\n{ts(sc['start'] + part[0]['s'])} --> {ts(sc['start'] + part[-1]['e'])}\n"
                        f"{' '.join(w['w'] for w in part)}\n")
            n += 1
    out.write_text("\n".join(rows), encoding="utf-8")
    return out
