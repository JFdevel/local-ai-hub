<#
  Установка компонентов AI Hub. Большие файлы можно скачать вручную в tools\downloads\ (список: DOWNLOADS.md);
  установщик сначала ищет файл там и только потом качает сам.

    .\scripts\setup.ps1 -Core          # venv хаба (playwright, httpx)
    .\scripts\setup.ps1 -Llm           # Ollama (портативная) + Qwen 3.5 9B (GGUF → ollama create)
    .\scripts\setup.ps1 -Image         # ComfyUI portable + Z-Image Turbo
    .\scripts\setup.ps1 -Tts           # Qwen3-TTS сервер (torch cu128)
    .\scripts\setup.ps1 -Stt           # faster-whisper сервер
    .\scripts\setup.ps1 -All
    -NoDownload                        # ничего большого не качать: только из tools\downloads, иначе ошибка
#>
param([switch]$Core, [switch]$Llm, [switch]$Image, [switch]$Tts, [switch]$Vox, [switch]$Stt, [switch]$All, [switch]$NoDownload)
# Continue, а не Stop: в PowerShell 5.1 любая строка stderr у внешней программы (uv, curl, ollama пишут туда
# прогресс) при Stop становится фатальной ошибкой. Ошибки внешних команд ловит Check по коду выхода.
$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$Tools = Join-Path $Root "tools"
$DL = Join-Path $Tools "downloads"
$Models = Join-Path $Tools "models"
New-Item -ItemType Directory -Force $Tools, $DL, $Models | Out-Null
if ($All) { $Core = $Llm = $Image = $Tts = $Vox = $Stt = $true }
$HF = "https://huggingface.co"

function Check($what) { if ($LASTEXITCODE -ne 0) { throw "${what}: ошибка (код $LASTEXITCODE)" } }

# Положить файл в $dst: уже на месте → ничего; лежит в tools\downloads\$rel → перенести; иначе скачать.
function Get-File($url, $dst, $rel, [switch]$Small) {
  if (Test-Path $dst) { Write-Host "  на месте: $(Split-Path -Leaf $dst)"; return }
  New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
  $local = if ($rel) { Join-Path $DL $rel } else { $null }
  if ($local -and -not (Test-Path -LiteralPath $local)) {           # браузер мог сохранить «+» как «%2B»
    $alt = Join-Path $DL ($rel -replace '\+', '%2B')
    if (Test-Path -LiteralPath $alt) { $local = $alt }
  }
  if ($local -and (Test-Path -LiteralPath $local)) { Write-Host "  из downloads: $rel"; Move-Item -LiteralPath $local $dst; return }
  if ($NoDownload -and -not $Small) { throw "нет файла tools\downloads\$rel (см. DOWNLOADS.md)" }
  Write-Host "  ↓ $url"
  curl.exe -L --fail --retry 3 -s -S -o "$dst.part" $url; Check "загрузка $url"
  Move-Item "$dst.part" $dst
}

# Папка модели с Hugging Face: большие веса из downloads, мелкие файлы (конфиги, токенизаторы) — с HF.
function Get-HfModel($repo, $dir, $big) {
  $files = (Invoke-RestMethod "$HF/api/models/$repo/tree/main?recursive=true" -ErrorAction Stop) |
    Where-Object { $_.type -eq "file" -and $_.path -notmatch '^(\.gitattributes|README\.md)$' }
  foreach ($f in $files) {
    $rel = $big[$f.path]
    Get-File "$HF/$repo/resolve/main/$($f.path)" (Join-Path $dir $f.path) $rel -Small:(-not $rel)
  }
}

function Need-Uv {
  if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    $env:PATH = [Environment]::GetEnvironmentVariable("PATH", "User") + ";" + $env:PATH
  }
  if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "→ ставлю uv (менеджер Python-окружений)"
    winget install --id astral-sh.uv -e --accept-source-agreements --accept-package-agreements
    $env:PATH = [Environment]::GetEnvironmentVariable("PATH", "User") + ";" + $env:PATH
  }
  # Python для сервисов храним в проекте, а не в AppData: приложения из MSIX-пакетов (в т.ч. Claude) видят
  # AppData через виртуализацию, и ссылки uv на версии Python там ломаются.
  $env:UV_PYTHON_INSTALL_DIR = Join-Path $Tools "uv-python"
  # Нестабильная сеть до PyPI: больше повторов и меньше одновременных соединений.
  $env:UV_HTTP_RETRIES = "10"; $env:UV_CONCURRENT_DOWNLOADS = "4"; $env:UV_HTTP_TIMEOUT = "120"
}
# uv pip install с повторами: скачанное остаётся в кэше, каждая попытка продолжает с места обрыва.
function Uv-Install($what) {
  for ($i = 1; $i -le 6; $i++) {
    uv pip install @args
    if ($LASTEXITCODE -eq 0) { return }
    Write-Host "  ${what}: попытка $i не удалась, повторяю…"; Start-Sleep 5
  }
  Check $what
}
function New-ServiceVenv($dir) {
  if (-not (Test-Path "$dir\Scripts\python.exe")) {
    if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
    uv venv $dir --python 3.12; Check "uv venv $dir"
  }
}

if ($Core) {
  Write-Host "== Ядро хаба"
  if (-not (Test-Path "$Root\.venv")) { python -m venv "$Root\.venv" }
  & "$Root\.venv\Scripts\python.exe" -m pip install -q -r "$Root\requirements.txt"; Check "pip ядра"
}

if ($Llm) {
  Write-Host "== Локальная LLM (Ollama + Qwen 3.5 9B)"
  # Портативная сборка в tools\ollama: без установщика и UAC.
  $od = Join-Path $Tools "ollama"
  $exe = Join-Path $od "ollama.exe"
  if (-not (Test-Path $exe)) {
    $zip = Join-Path $Tools "ollama-windows-amd64.zip"
    Get-File "https://github.com/ollama/ollama/releases/latest/download/ollama-windows-amd64.zip" $zip "ollama-windows-amd64.zip"
    Write-Host "  распаковка…"
    New-Item -ItemType Directory -Force $od | Out-Null
    tar -xf $zip -C $od; Check "распаковка Ollama"
    Remove-Item $zip
  }
  $up = $false
  try { Invoke-RestMethod http://127.0.0.1:11434/api/version -TimeoutSec 2 | Out-Null; $up = $true } catch {}
  if (-not $up) {
    Start-Process -WindowStyle Hidden $exe -ArgumentList "serve"
    for ($i = 0; $i -lt 30 -and -not $up; $i++) {
      Start-Sleep 1
      try { Invoke-RestMethod http://127.0.0.1:11434/api/version -TimeoutSec 2 | Out-Null; $up = $true } catch {}
    }
  }
  # Реестр ollama.ai может быть недоступен — берём GGUF с Hugging Face и регистрируем модель локально.
  $have = (& $exe list) -match "^qwen3\.5:9b\s"
  if (-not $have) {
    $gguf = Join-Path $Models "Qwen3.5-9B-Q4_K_M.gguf"
    Get-File "$HF/unsloth/Qwen3.5-9B-GGUF/resolve/main/Qwen3.5-9B-Q4_K_M.gguf" $gguf "Qwen3.5-9B-Q4_K_M.gguf"
    $mf = Join-Path $Models "qwen3.5-9b.Modelfile"
    Set-Content -Encoding ascii $mf "FROM $gguf`nPARAMETER num_ctx 16384`nPARAMETER temperature 0.7"
    & $exe create qwen3.5:9b -f $mf; Check "ollama create"
  }
  # Зрение: та же 9B + проектор картинок (0.9 ГБ) — сверяет сгенерированные картинки со сценой.
  if (-not ((& $exe list) -match "^qwen3\.5:9b-vision\s")) {
    $gguf = Join-Path $Models "Qwen3.5-9B-Q4_K_M.gguf"
    $proj = Join-Path $Models "Qwen3.5-9B-mmproj-F16.gguf"
    Get-File "$HF/unsloth/Qwen3.5-9B-GGUF/resolve/main/mmproj-F16.gguf" $proj "Qwen3.5-9B-mmproj-F16.gguf"
    $mf = Join-Path $Models "Modelfile.vision"
    Set-Content -Encoding ascii $mf "FROM $gguf`nFROM $proj`nPARAMETER num_ctx 16384`nPARAMETER temperature 0.7"
    & $exe create qwen3.5:9b-vision -f $mf; Check "ollama create vision"
  }
  # Модель для сценариев (сильнее, но медленнее: ~15 ГБ, треть слоёв на CPU). Только если лежит GGUF:
  # tools\downloads\Qwen3.8-27B-UD-Q4_K_S.gguf или tools\models\ (huggingface.co/unsloth/Qwen3.8-27B-GGUF)
  $have = (& $exe list) -match "^qwen3\.8:27b\s"
  $big = Join-Path $Models "Qwen3.8-27B-UD-Q4_K_S.gguf"
  $dl = Join-Path $DL "Qwen3.8-27B-UD-Q4_K_S.gguf"
  if (-not $have -and (Test-Path $dl) -and -not (Test-Path $big)) { Move-Item $dl $big }
  if (-not $have -and (Test-Path $big)) {
    $mf = Join-Path $Models "qwen3.8-27b.Modelfile"
    Set-Content -Encoding ascii $mf "FROM $big`nPARAMETER num_ctx 16384`nPARAMETER temperature 0.7"
    & $exe create qwen3.8:27b -f $mf; Check "ollama create 27b"
  }
  & $exe list
}

$comfy = Join-Path $Tools "ComfyUI_windows_portable"
if ($Image) {
  Write-Host "== Картинки (ComfyUI + Z-Image Turbo)"
  if (-not (Test-Path "$comfy\python_embeded\python.exe")) {
    $arc = Join-Path $Tools "ComfyUI_windows_portable_nvidia.7z"
    Get-File "https://github.com/Comfy-Org/ComfyUI/releases/latest/download/ComfyUI_windows_portable_nvidia.7z" $arc "ComfyUI_windows_portable_nvidia.7z"
    Write-Host "  распаковка…"
    $7z = "C:\Program Files\7-Zip\7z.exe"
    if (Test-Path $7z) { & $7z x $arc "-o$Tools" -y | Out-Null } else { tar -xf $arc -C $Tools }
    if (-not (Test-Path "$comfy\python_embeded\python.exe")) {
      throw "Не удалось распаковать $arc (поставьте 7-Zip: winget install 7zip.7zip, и запустите снова)"
    }
    Remove-Item $arc
  }
  $m = Join-Path $comfy "ComfyUI\models"
  $z = "$HF/Comfy-Org/z_image_turbo/resolve/main/split_files"
  Get-File "$z/diffusion_models/z_image_turbo_bf16.safetensors" "$m\diffusion_models\z_image_turbo_bf16.safetensors" "z_image_turbo_bf16.safetensors"
  Get-File "$z/text_encoders/qwen_3_4b.safetensors" "$m\text_encoders\qwen_3_4b.safetensors" "qwen_3_4b.safetensors"
  Get-File "$z/vae/ae.safetensors" "$m\vae\ae.safetensors" "ae.safetensors"
  Set-Content -Encoding utf8 (Join-Path $Tools "comfy_path.txt") $comfy
}

if ($Tts) {
  Write-Host "== TTS сервер (Qwen3-TTS)"
  Need-Uv
  $v = "$Root\servers\tts\.venv"
  New-ServiceVenv $v
  $py = "$v\Scripts\python.exe"
  # torch под CUDA 12.8 (RTX 50xx): сначала из downloads, иначе с download.pytorch.org
  $tw = "torch-2.11.0+cu128-cp312-cp312-win_amd64.whl"; $aw = "torchaudio-2.11.0+cu128-cp312-cp312-win_amd64.whl"
  $wh = Join-Path $Tools "wheels"
  Get-File "https://download.pytorch.org/whl/cu128/$($tw -replace '\+','%2B')" "$wh\$tw" $tw
  Get-File "https://download.pytorch.org/whl/cu128/$($aw -replace '\+','%2B')" "$wh\$aw" $aw -Small
  Uv-Install "torch" --python $py "$wh\$tw" "$wh\$aw"
  Uv-Install "зависимости TTS" --python $py -r "$Root\servers\tts\requirements.txt" --torch-backend cu128
  & $py -c "import torch; assert torch.cuda.is_available(), 'torch без CUDA'; print('torch', torch.__version__, torch.cuda.get_device_name(0))"
  Check "проверка torch + CUDA"
  # Модели: общий speech_tokenizer у Base и CustomVoice одинаковый — качается один раз.
  foreach ($kind in "Base", "CustomVoice") {
    $dir = Join-Path $Models "Qwen3-TTS-12Hz-1.7B-$kind"
    $tok = Join-Path $dir "speech_tokenizer\model.safetensors"
    $other = Join-Path $Models "Qwen3-TTS-12Hz-1.7B-$(if ($kind -eq 'Base') {'CustomVoice'} else {'Base'})\speech_tokenizer\model.safetensors"
    if (-not (Test-Path $tok) -and (Test-Path $other)) { New-Item -ItemType Directory -Force (Split-Path $tok) | Out-Null; Copy-Item $other $tok }
    Get-HfModel "Qwen/Qwen3-TTS-12Hz-1.7B-$kind" $dir @{
      "model.safetensors" = "tts-$($kind.ToLower())\model.safetensors"
      "speech_tokenizer/model.safetensors" = "tts-tokenizer\model.safetensors" }
  }
  # Silero v5: нативный русский голос, 147 МБ (лицензия CC BY-NC — только некоммерческое использование)
  Get-File "https://models.silero.ai/models/tts/ru/v5_6_ru.pt" (Join-Path $Models "silero\v5_6_ru.pt") "v5_6_ru.pt" -Small
}

if ($Vox) {
  Write-Host "== VoxCPM2 (голос с интонацией по смыслу, Apache-2.0, ~8 ГБ видеопамяти)"
  Need-Uv
  $v = "$Root\servers\voxcpm\.venv"
  New-ServiceVenv $v
  $py = "$v\Scripts\python.exe"
  $tw = "torch-2.11.0+cu128-cp312-cp312-win_amd64.whl"; $aw = "torchaudio-2.11.0+cu128-cp312-cp312-win_amd64.whl"
  $wh = Join-Path $Tools "wheels"
  Get-File "https://download.pytorch.org/whl/cu128/$($tw -replace '\+','%2B')" "$wh\$tw" $tw
  Get-File "https://download.pytorch.org/whl/cu128/$($aw -replace '\+','%2B')" "$wh\$aw" $aw -Small
  Uv-Install "torch" --python $py "$wh\$tw" "$wh\$aw"
  # без зависимостей: voxcpm тянет gradio, funasr и wetext (kaldifst не собирается на Windows) — для синтеза не нужны
  Uv-Install "voxcpm" --python $py "voxcpm==2.0.3" --no-deps
  Uv-Install "зависимости VoxCPM" --python $py -r "$Root\servers\voxcpm\requirements.txt"
  Get-HfModel "openbmb/VoxCPM2" (Join-Path $Models "VoxCPM2") @{ "model.safetensors" = "voxcpm2\model.safetensors"; "audiovae.pth" = "voxcpm2\audiovae.pth" }
}

if ($Stt) {
  Write-Host "== STT сервер (faster-whisper)"
  Need-Uv
  $v = "$Root\servers\stt\.venv"
  New-ServiceVenv $v
  Uv-Install "зависимости STT" --python "$v\Scripts\python.exe" -r "$Root\servers\stt\requirements.txt"
  Get-HfModel "mobiuslabsgmbh/faster-whisper-large-v3-turbo" (Join-Path $Models "faster-whisper-large-v3-turbo") @{
    "model.bin" = "whisper\model.bin" }
}
Write-Host "`nГотово. Проверка: .\.venv\Scripts\python.exe -m hub doctor"
