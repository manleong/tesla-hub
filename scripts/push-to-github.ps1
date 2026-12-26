<#
.SYNOPSIS
  Runs the preflight, then pushes main to the existing 'origin' remote. Never creates a remote.

.DESCRIPTION
  Works for both publishing choices in docs/PUBLISHING.md:
    (a) a GitHub fork of lyp04/tesla-hub,  (b) a standalone repository.
  Create the remote yourself first (docs/PUBLISHING.md), then run this script.
  Only the branch 'main' is pushed; no other branch, no tags, no --force.

.EXAMPLE
  pwsh scripts/push-to-github.ps1
#>
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$repo = (git rev-parse --show-toplevel 2>$null)
if (-not $repo) { throw 'Run this inside the tesla-hub git repository.' }
Set-Location $repo

$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne 'main') { Write-Host "FAIL: on branch '$branch'; switch to main first." -ForegroundColor Red; exit 1 }

$origin = (git remote get-url origin 2>$null)
if (-not $origin) {
    Write-Host 'No remote named origin. Nothing was pushed.' -ForegroundColor Yellow
    Write-Host 'Create it first, see docs/PUBLISHING.md, for example:'
    Write-Host '  (a) fork:       gh repo fork lyp04/tesla-hub --clone=false   then   git remote add origin https://github.com/<you>/tesla-hub.git'
    Write-Host '  (b) standalone: gh repo create <you>/tesla-hub --private --source . --remote origin'
    exit 1
}

& pwsh -NoProfile -File (Join-Path $repo 'scripts/preflight-push.ps1')
if ($LASTEXITCODE -ne 0) { Write-Host 'Preflight failed: nothing was pushed.' -ForegroundColor Red; exit 1 }

Write-Host "Pushing main to origin ($origin) ..."
git push -u origin main
exit $LASTEXITCODE
