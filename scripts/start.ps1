<#
  Запуск локальных сервисов. Уже слушающий порт не поднимается второй раз.
    .\scripts\start.ps1 all                # всё и студия в браузере: http://127.0.0.1:8090
    .\scripts\start.ps1 image tts          # только нужные
    .\scripts\start.ps1 admin              # только студия
  Ярлык на рабочем столе «AI Hub» вызывает этот скрипт с all.
  Остановка: .\scripts\stop.ps1  или ярлык «Остановить AI Hub».
#>
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Services)
$Root = Split-Path -Parent $PSScriptRoot
if (-not $Services -or $Services -contains "all") { $Services = "llm", "image", "tts", "vox", "stt", "admin" }

function Test-Up([int]$Port) {
  $c = New-Object System.Net.Sockets.TcpClient
  try { $c.Connect("127.0.0.1", $Port); return $true } catch { return $false } finally { $c.Dispose() }
}
function Start-Py($label, $python, $ArgList) {
  if (-not (Test-Path -LiteralPath $python)) { "${label}: нет $python"; return $false }
  Start-Process -WorkingDirectory $Root $python -ArgumentList $ArgList
  return $true
}

$startedAdmin = $false
foreach ($s in $Services) {
  switch ($s) {
    "llm" {
      if (Test-Up 11434) { "llm: уже запущена → http://127.0.0.1:11434"; continue }
      $exe = Join-Path $Root "tools\ollama\ollama.exe"
      if (-not (Test-Path $exe)) { $exe = "ollama" }
      $env:OLLAMA_FLASH_ATTENTION = "1"      # меньше памяти на контекст → больше слоёв большой модели на GPU
      $env:OLLAMA_KV_CACHE_TYPE = "q8_0"
      Start-Process -WindowStyle Hidden $exe -ArgumentList "serve"
      "llm: ollama serve → http://127.0.0.1:11434"
    }
    "image" {
      if (Test-Up 8188) { "image: уже запущена → http://127.0.0.1:8188"; continue }
      $comfy = Get-Content (Join-Path $Root "tools\comfy_path.txt") -ErrorAction SilentlyContinue
      if (-not $comfy -or -not (Test-Path "$comfy\python_embeded\python.exe")) {
        "image: ComfyUI не установлен (setup.ps1 -Image)"; continue
      }
      Start-Process -WorkingDirectory $comfy "$comfy\python_embeded\python.exe" `
        -ArgumentList "-s", "ComfyUI\main.py", "--listen", "127.0.0.1", "--port", "8188", "--windows-standalone-build"
      "image: ComfyUI → http://127.0.0.1:8188"
    }
    "tts" {
      if (Test-Up 8020) { "tts: уже запущена → http://127.0.0.1:8020"; continue }
      if (Start-Py "tts" "$Root\servers\tts\.venv\Scripts\python.exe" @("servers\tts\server.py")) {
        "tts: http://127.0.0.1:8020"
      }
    }
    "stt" {
      if (Test-Up 8021) { "stt: уже запущена → http://127.0.0.1:8021"; continue }
      if (Start-Py "stt" "$Root\servers\stt\.venv\Scripts\python.exe" @("servers\stt\server.py")) {
        "stt: http://127.0.0.1:8021"
      }
    }
    "vox" {
      if (Test-Up 8022) { "vox: уже запущена → http://127.0.0.1:8022"; continue }
      if (Start-Py "vox" "$Root\servers\voxcpm\.venv\Scripts\python.exe" @("servers\voxcpm\server.py")) {
        "vox: VoxCPM2 → http://127.0.0.1:8022"
      }
    }
    "admin" {
      if (Test-Up 8090) { "admin: уже запущена → http://127.0.0.1:8090" }
      else {
        if (Start-Py "admin" "$Root\.venv\Scripts\python.exe" @("-m", "hub", "admin", "--no-browser")) {
          $startedAdmin = $true
          "admin: студия → http://127.0.0.1:8090"
        }
      }
    }
    default { "неизвестный сервис: $s (llm, image, tts, vox, stt, admin, all)" }
  }
}

if ($Services -contains "admin") {
  if ($startedAdmin) { Start-Sleep -Seconds 2 }   # студия ещё открывает порт
  Start-Process "http://127.0.0.1:8090"
}
