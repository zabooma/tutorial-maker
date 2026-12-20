# One-time setup on Windows: a Python venv (Pillow, Playwright), a second venv
# for Kokoro TTS with its model files, and a check for ffmpeg.
#   powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = 'Continue'
$Dir = $PSScriptRoot
$Minor = 'import sys; print(sys.version_info[1])'

# The first command that runs a Python 3 with a minor version in the range.
# (A plain "python" may be the Microsoft Store placeholder, so it is run to check.)
function Find-Python($Candidates, [int]$Min, [int]$Max) {
  foreach ($c in $Candidates) {
    $exe, $rest = $c
    $rest = @($rest | Where-Object { $_ })
    if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
    $v = & $exe @rest -c $Minor 2>$null
    if ($LASTEXITCODE -eq 0 -and "$v" -match '^\d+$' -and [int]"$v" -ge $Min -and [int]"$v" -le $Max) {
      return , @($c)
    }
  }
}

function New-Venv($Python, $Path, $Requirements) {
  $exe, $rest = $Python
  $rest = @($rest | Where-Object { $_ })
  if (Test-Path $Path) { Remove-Item -Recurse -Force $Path }
  & $exe @rest -m venv $Path | Out-Host
  if ($LASTEXITCODE -ne 0) { return $false }
  & "$Path\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r $Requirements | Out-Host
  return ($LASTEXITCODE -eq 0)
}

$py = Find-Python @(@('py', '-3'), @('python'), @('python3')) 10 99
if (-not $py) {
  Write-Host 'error: Python 3.10 or later not found (winget install Python.Python.3.13)'
  exit 1
}
if (-not (New-Venv $py "$Dir\.venv" "$Dir\requirements.txt")) {
  Write-Host 'error: could not set up .venv'
  exit 1
}
# Headless Chromium for app capture (reuses a cached copy when the version matches).
& "$Dir\.venv\Scripts\python.exe" -m playwright install chromium-headless-shell | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Host 'warning: could not install Chromium for app capture' }

# Kokoro TTS in its own venv: it lags new Python releases, so use the newest
# Python it supports (override with TM_TTS_PYTHON).
if ($env:TM_TTS_PYTHON) { $candidates = @(, @($env:TM_TTS_PYTHON)) }
else { $candidates = @(@('py', '-3.13'), @('py', '-3.12'), @('py', '-3.11'), @('py', '-3.10'), @('python'), @('python3')) }
$ttsPy = Find-Python $candidates 10 13
if ($ttsPy -and (New-Venv $ttsPy "$Dir\.venv-tts" "$Dir\requirements-tts.txt")) {
  # Voice model, about 350 MB, downloaded once into models\ (or $env:TM_MODELS).
  $env:PYTHONPATH = $Dir
  $env:PYTHONUTF8 = '1'
  & "$Dir\.venv-tts\Scripts\python.exe" -m tutorialmaker.voiceover --download
  if ($LASTEXITCODE -ne 0) { Write-Host 'warning: could not download the Kokoro model files; voiceover will not work' }
} else {
  if (Test-Path "$Dir\.venv-tts") { Remove-Item -Recurse -Force "$Dir\.venv-tts" }
  Write-Host 'warning: could not install Kokoro (needs Python 3.10-3.13; set TM_TTS_PYTHON); voiceover will not work'
}
foreach ($tool in 'ffmpeg', 'ffprobe') {
  if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
    Write-Host "warning: $tool not found (winget install Gyan.FFmpeg, then open a new terminal)"
  }
}
Write-Host "Ready. Start with: $Dir\bin\tutorial-maker.cmd serve --open"
exit 0
