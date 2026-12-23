"""Проба VoxCPM2 на русском: обычный синтез, голос по описанию, манера по смыслу фразы, клон.

servers\\voxcpm\\.venv\\Scripts\\python.exe scripts\\voxcpm_lab.py
Результат — projects/_voicelab/vox_*.wav
"""
import sys
import time
from pathlib import Path

import numpy as np
import soundfile as sf

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "servers" / "tts"))
from ru_text import normalize  # noqa: E402

from voxcpm import VoxCPM  # noqa: E402

OUT = ROOT / "projects" / "_voicelab"
OUT.mkdir(parents=True, exist_ok=True)

LINES = [
    ("вопрос, с искренним любопытством", "Почему по льду так легко поскользнуться, даже в сильный мороз?"),
    ("уверенно, объясняя", "Поверхность льда всегда покрыта тончайшей жидкой плёнкой, даже если на улице минус двадцать."),
    ("с лёгкой иронией, опровергая миф", "Давление конька тут ни при чём: ниже минус десяти градусов оно уже ничего не объясняет."),
    ("оживлённо", "Зато трение нагревает поверхность, и скольжение становится ещё быстрее."),
    ("загадочно, медленнее", "Молекулы на границе ведут себя хаотично, почти как в обычной воде."),
    ("твёрдо, подводя итог", "Лёд скользкий из-за своего строения, а не просто от воды."),
]
VOICE = "Мужчина средних лет, тёплый бархатный голос диктора научно-популярного канала, спокойный и вовлечённый"


def main():
    t = time.time()
    m = VoxCPM.from_pretrained(str(ROOT / "tools" / "models" / "VoxCPM2"), load_denoiser=False)
    sr = m.tts_model.sample_rate
    print(f"загрузка {time.time() - t:.1f} с, sr={sr}", flush=True)

    def gen(text, **kw):
        t0 = time.time()
        w = m.generate(text=text, cfg_value=2.0, inference_timesteps=10, **kw)
        dt = time.time() - t0
        print(f"  {len(w) / sr:5.1f} с аудио за {dt:5.1f} с: {text[:70]}", flush=True)
        return w

    gap = np.zeros(int(sr * 0.35), np.float32)

    def save(name, parts):
        a = np.concatenate([np.concatenate([p, gap]) for p in parts])
        sf.write(OUT / f"{name}.wav", a, sr)
        print(f"→ {name}.wav {len(a) / sr:.1f} с", flush=True)

    # 1. Голос по описанию: эталонная фраза, потом ею клонируем остальное — тембр одинаковый во всех сценах.
    ref_text = normalize(LINES[1][1])
    ref = gen(f"({VOICE}){ref_text}")
    sf.write(OUT / "vox_ref.wav", ref, sr)

    # 2. Весь текст одним куском (модель сама подбирает интонацию по контексту), тем же голосом.
    whole = " ".join(normalize(s) for _, s in LINES)
    save("vox_whole", [gen(whole, reference_wav_path=str(OUT / "vox_ref.wav"))])

    # 3. По фразам с манерой по смыслу.
    save("vox_styled", [gen(f"({st}){normalize(s)}", reference_wav_path=str(OUT / "vox_ref.wav")) for st, s in LINES])

    # 4. По фразам, продолжение эталона (prompt + текст): максимальное сходство тембра.
    save("vox_cont", [gen(normalize(s), prompt_wav_path=str(OUT / "vox_ref.wav"), prompt_text=ref_text,
                          reference_wav_path=str(OUT / "vox_ref.wav")) for _, s in LINES])


if __name__ == "__main__":
    main()
