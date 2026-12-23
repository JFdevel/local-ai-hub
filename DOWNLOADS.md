# Что скачать вручную

Все файлы кладутся в одну папку **`<repo>/tools/downloads/`**. Имена файлов не меняйте.
Четыре файла с одинаковыми именами кладутся в подпапки, они указаны в колонке «Куда».
Мелкие файлы (конфиги и токенизаторы, по несколько КБ или МБ) и пакеты Python установщик скачает сам.

| # | Что | Ссылка | Размер | Куда (внутри `tools\downloads\`) |
|---|---|---|---|---|
| 1 | Ollama (запуск LLM) | https://github.com/ollama/ollama/releases/download/v0.40.16/ollama-windows-amd64.zip | 1.5 ГБ | `ollama-windows-amd64.zip` |
| 2 | LLM Qwen 3.5 9B (Q4_K_M) | https://huggingface.co/unsloth/Qwen3.5-9B-GGUF/resolve/main/Qwen3.5-9B-Q4_K_M.gguf | 5.3 ГБ | `Qwen3.5-9B-Q4_K_M.gguf` |
| 3 | ComfyUI (картинки) | https://github.com/Comfy-Org/ComfyUI/releases/download/v0.46.0/ComfyUI_windows_portable_nvidia.7z | 1.9 ГБ | `ComfyUI_windows_portable_nvidia.7z` |
| 4 | Z-Image Turbo: модель | https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/diffusion_models/z_image_turbo_bf16.safetensors | 11.5 ГБ | `z_image_turbo_bf16.safetensors` |
| 5 | Z-Image Turbo: текстовый энкодер | https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/text_encoders/qwen_3_4b.safetensors | 7.5 ГБ | `qwen_3_4b.safetensors` |
| 6 | Z-Image Turbo: VAE | https://huggingface.co/Comfy-Org/z_image_turbo/resolve/main/split_files/vae/ae.safetensors | 0.3 ГБ | `ae.safetensors` |
| 7 | PyTorch под CUDA 12.8 (для TTS) | https://download.pytorch.org/whl/cu128/torch-2.11.0%2Bcu128-cp312-cp312-win_amd64.whl | 2.6 ГБ | `torch-2.11.0+cu128-cp312-cp312-win_amd64.whl` |
| 8 | torchaudio (для TTS) | https://download.pytorch.org/whl/cu128/torchaudio-2.11.0%2Bcu128-cp312-cp312-win_amd64.whl | 2 МБ | `torchaudio-2.11.0+cu128-cp312-cp312-win_amd64.whl` |
| 9 | Qwen3-TTS Base (клонирование голоса) | https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base/resolve/main/model.safetensors | 3.7 ГБ | `tts-base\model.safetensors` |
| 10 | Qwen3-TTS CustomVoice (готовые голоса) | https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice/resolve/main/model.safetensors | 3.7 ГБ | `tts-customvoice\model.safetensors` |
| 11 | Qwen3-TTS речевой токенизатор (общий для обеих) | https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base/resolve/main/speech_tokenizer/model.safetensors | 0.65 ГБ | `tts-tokenizer\model.safetensors` |
| 12 | Whisper large-v3-turbo (распознавание речи) | https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo/resolve/main/model.bin | 1.5 ГБ | `whisper\model.bin` |

Всего около 40 ГБ.

Итоговая папка:

```
tools\downloads\
  ollama-windows-amd64.zip
  Qwen3.5-9B-Q4_K_M.gguf
  ComfyUI_windows_portable_nvidia.7z
  z_image_turbo_bf16.safetensors
  qwen_3_4b.safetensors
  ae.safetensors
  torch-2.11.0+cu128-cp312-cp312-win_amd64.whl
  torchaudio-2.11.0+cu128-cp312-cp312-win_amd64.whl
  tts-base\model.safetensors
  tts-customvoice\model.safetensors
  tts-tokenizer\model.safetensors
  whisper\model.bin
```

Браузер может сохранить torch как `torch-2.11.0%2Bcu128-…whl`, тогда замените `%2B` на `+` (установщик примет оба варианта).

После этого установка без загрузок:

```powershell
.\scripts\setup.ps1 -All -NoDownload
```
