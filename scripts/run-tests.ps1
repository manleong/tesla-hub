<#
.SYNOPSIS
  Runs the 8 lyrics test suites, the deploy script syntax check and the static compose check.

.EXAMPLE
  pwsh scripts/run-tests.ps1                                  # python from PATH (or .venv\)
  pwsh scripts/run-tests.ps1 -Python ..\.venv-multi\Scripts\python.exe
#>
[CmdletBinding()]
param([string]$Python = '')
$ErrorActionPreference = 'Stop'
$repo = (git rev-parse --show-toplevel 2>$null)
if (-not $repo) { $repo = Split-Path -Parent $PSScriptRoot }
Set-Location $repo
if (-not $Python) {
    $venv = Join-Path $repo '.venv\Scripts\python.exe'
    $Python = if (Test-Path $venv) { $venv } else { 'python' }
}
$env:DISABLE_MXM_WARMUP = '1'
$failed = @()
$suites = 'auth', 'candidate_filter', 'cjk_matching', 'login_gate', 'security_hardening', 'token_page', 'fleet'
foreach ($s in $suites) {
    $out = & $Python "services/lyrics/tests/run_${s}_test.py" 2>&1
    if ($LASTEXITCODE -eq 0) { Write-Host "  pass  $s" -ForegroundColor Green } else { $failed += $s; Write-Host "  FAIL  $s" -ForegroundColor Red; $out | Select-Object -Last 15 | Write-Host }
}
$out = & node services/lyrics/tests/run_lyrics_sync_test.js 2>&1
if ($LASTEXITCODE -eq 0) { Write-Host '  pass  lyrics_sync (node)' -ForegroundColor Green } else { $failed += 'lyrics_sync'; $out | Select-Object -Last 15 | Write-Host }

$sh = Get-Command sh -ErrorAction SilentlyContinue
if (-not $sh -and (Test-Path 'C:\Program Files\Git\bin\sh.exe')) { $sh = 'C:\Program Files\Git\bin\sh.exe' }
if ($sh) {
    foreach ($f in Get-ChildItem deploy -Filter *.sh) {
        & $sh -n $f.FullName
        if ($LASTEXITCODE -eq 0) { Write-Host "  pass  sh -n $($f.Name)" -ForegroundColor Green } else { $failed += "sh -n $($f.Name)" }
    }
} else { Write-Host '  skip  sh -n (no sh found)' -ForegroundColor Yellow }

& $Python scripts/check-compose.py
if ($LASTEXITCODE -eq 0) { Write-Host '  pass  compose (static)' -ForegroundColor Green } else { $failed += 'compose' }
if (Get-Command docker -ErrorAction SilentlyContinue) {
    $tmpEnv = $false
    if (-not (Test-Path .env)) { Copy-Item .env.example .env; $tmpEnv = $true }
    docker compose config -q
    if ($LASTEXITCODE -eq 0) { Write-Host '  pass  docker compose config' -ForegroundColor Green } else { $failed += 'docker compose config' }
    if ($tmpEnv) { Remove-Item .env }
} else { Write-Host '  skip  docker compose config (docker not installed)' -ForegroundColor Yellow }

if ($failed) { Write-Host "FAILED: $($failed -join ', ')" -ForegroundColor Red; exit 1 }
Write-Host 'ALL PASSED' -ForegroundColor Green
