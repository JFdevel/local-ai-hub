<#
  Остановить сервисы AI Hub (те, что слушают свои порты).
    .\scripts\stop.ps1                 # всё
    .\scripts\stop.ps1 image admin     # только эти
  Ярлык на рабочем столе «Остановить AI Hub».
#>
param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Services)
if (-not $Services -or $Services -contains "all") { $Services = "admin", "image", "tts", "stt", "vox", "llm" }

$Ports = @{
  admin = 8090; image = 8188; tts = 8020; stt = 8021; vox = 8022; llm = 11434
}

function Stop-Port([int]$Port, [string]$Label) {
  $ids = [System.Collections.Generic.HashSet[int]]::new()
  foreach ($line in (netstat -ano)) {
    if ($line -match "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") { [void]$ids.Add([int]$Matches[1]) }
  }
  if ($ids.Count -eq 0) { "${Label}: не запущен"; return }
  foreach ($procId in $ids) {
    if ($procId -le 4) { continue }
    & taskkill.exe /T /F /PID $procId 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) { "${Label}: остановлен" } else { "${Label}: не удалось остановить процесс $procId" }
  }
}

foreach ($s in $Services) {
  if (-not $Ports.ContainsKey($s)) { "неизвестный сервис: $s (admin, image, tts, stt, vox, llm, all)"; continue }
  Stop-Port $Ports[$s] $s
}
