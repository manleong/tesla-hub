<#
.SYNOPSIS
  Copies the deployable files of a commit to the NAS project folder. Dry run unless -Apply.

.DESCRIPTION
  Copies ONLY tracked files, exactly as committed (LF line endings), from these paths:
    docker-compose.yml, .env.example, services/lyrics/**, deploy/**
  It never writes, renames or deletes .env, config\, tesla-private\ or data\, and never deletes
  anything: files on the NAS that are not in the repo are listed as "extra" and left alone.
  Uncommitted edits are not deployed (it copies -Ref, default HEAD) and are reported.

  Safety checks before -Apply:
  - the NAS .env must define LYRICS_DATA_DIR when the NAS compose file still mounts an absolute
    data path (otherwise the new compose would start with an empty ./data/lyrics);
  - only key NAMES of the NAS .env are read, never values.

.EXAMPLE
  pwsh scripts/deploy-to-nas.ps1                 # dry run: what would change
  pwsh scripts/deploy-to-nas.ps1 -Apply          # copy
  pwsh scripts/deploy-to-nas.ps1 -Target '\\nas\share\tesla-hub' -Ref v1.0.0
#>
[CmdletBinding()]
param(
    [string]$Target = 'Y:\Docker Project\tesla-hub',
    [string]$Ref = 'HEAD',
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
$repo = (git rev-parse --show-toplevel 2>$null)
if (-not $repo) { throw 'Run this inside the tesla-hub git repository.' }
$repo = (Resolve-Path $repo).Path
Set-Location $repo
if (-not (Test-Path $Target -PathType Container)) { throw "Target folder not found: $Target (is the NAS share mapped?)" }
$Target = (Resolve-Path $Target).Path
if ($Target.TrimEnd('\') -ieq $repo.TrimEnd('\')) { throw 'Target is the repository itself.' }
$sha = (git rev-parse --short "$Ref^{commit}").Trim()
if ($LASTEXITCODE -ne 0) { throw "Unknown ref: $Ref" }

$include = '^(docker-compose\.yml|\.env\.example|services/lyrics/.+|deploy/.+)$'
function Test-Protected([string]$p) {
    $p = $p -replace '\\', '/'
    return ($p -eq '.env') -or ($p -match '^\.env\.(?!example$)') -or ($p -match '^(config|tesla-private|data)(/|$)')
}

$files = @(git ls-tree -r --name-only $Ref | Where-Object { $_ -match $include })
foreach ($f in $files) { if (Test-Protected $f) { throw "Refusing: protected path in the deploy list: $f" } }
if (-not $files.Count) { throw "No deployable files in $Ref" }

Write-Host "tesla-hub deploy  ref=$Ref ($sha)  target=$Target  mode=$(if ($Apply) {'APPLY'} else {'dry run'})"
$dirty = git status --porcelain -- docker-compose.yml .env.example services/lyrics deploy
if ($dirty) { Write-Host "  note: uncommitted changes exist under the deploy paths; they are NOT deployed (only $sha is)." -ForegroundColor Yellow }

# Extract the committed files (byte-exact blobs) to a temp folder
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("tesla-hub-deploy-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tmp | Out-Null
try {
    $tar = Join-Path $tmp 'a.tar'
    git archive --format=tar -o $tar $Ref -- @files
    if ($LASTEXITCODE -ne 0) { throw 'git archive failed' }
    $src = Join-Path $tmp 'src'; New-Item -ItemType Directory -Path $src | Out-Null
    tar -xf $tar -C $src
    if ($LASTEXITCODE -ne 0) { throw 'tar extract failed' }

    $rows = foreach ($f in $files) {
        $s = Join-Path $src ($f -replace '/', '\')
        $d = Join-Path $Target ($f -replace '/', '\')
        $state = 'new'
        if (Test-Path $d -PathType Leaf) {
            $state = if ((Get-FileHash $s).Hash -eq (Get-FileHash $d).Hash) { 'same' } else { 'changed' }
        }
        [pscustomobject]@{ State = $state; Path = $f; Src = $s; Dst = $d }
    }
    $known = @{}; foreach ($f in $files) { $known[$f] = $true }
    $extra = foreach ($dir in 'services\lyrics', 'deploy') {
        $root = Join-Path $Target $dir
        if (Test-Path $root) {
            Get-ChildItem $root -Recurse -File | ForEach-Object {
                $rel = $_.FullName.Substring($Target.TrimEnd('\').Length + 1) -replace '\\', '/'
                if (-not $known.ContainsKey($rel) -and $rel -notmatch '/__pycache__/') { $rel }
            }
        }
    }

    # Safety: data path
    $envKeys = @()
    $envPath = Join-Path $Target '.env'
    if (Test-Path $envPath) { $envKeys = @(Get-Content $envPath | ForEach-Object { if ($_ -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=') { $Matches[1] } }) }
    $oldCompose = Join-Path $Target 'docker-compose.yml'
    $absData = (Test-Path $oldCompose) -and (Select-String -Path $oldCompose -Pattern '^\s*-\s*/[^:]+:/data\b' -Quiet)
    $blockers = @()
    if ($absData -and ($envKeys -notcontains 'LYRICS_DATA_DIR')) {
        $blockers += 'The NAS compose mounts an absolute data path but the NAS .env has no LYRICS_DATA_DIR. Add LYRICS_DATA_DIR=<that path> to .env first (docs/MIGRATE-NAS-LAYOUT.md step 2).'
    }
    $warnings = @()
    foreach ($k in 'LYRICS_HOSTS', 'TOKEN_PAGE_PIN') {
        if ((Test-Path $envPath) -and ($envKeys -notcontains $k)) { $warnings += "NAS .env has no $k (see .env.example)." }
    }
    if (-not (Test-Path $envPath)) { $warnings += 'No .env in the target folder: copy .env.example to .env and fill it in before building.' }
    if (Test-Path (Join-Path $Target 'lyrics')) { $warnings += 'Old layout folder lyrics\ is still there. It is not used by the new compose; remove it after the migration (docs/MIGRATE-NAS-LAYOUT.md).' }

    Write-Host ''
    foreach ($r in $rows | Where-Object State -ne 'same') { Write-Host ("  {0,-8} {1}" -f $r.State, $r.Path) }
    foreach ($e in $extra) { Write-Host ("  {0,-8} {1}  (not in the repo; left as is)" -f 'extra', $e) -ForegroundColor DarkGray }
    $c = $rows | Group-Object State -AsHashTable -AsString
    Write-Host ''
    Write-Host ("Summary: {0} new, {1} changed, {2} same, {3} extra (kept). Protected and never touched: .env, config\, tesla-private\, data\." -f `
        @($c['new']).Where({ $_ }).Count, @($c['changed']).Where({ $_ }).Count, @($c['same']).Where({ $_ }).Count, @($extra).Where({ $_ }).Count)
    foreach ($w in $warnings) { Write-Host "  warning: $w" -ForegroundColor Yellow }
    foreach ($b in $blockers) { Write-Host "  BLOCKED: $b" -ForegroundColor Red }

    if (-not $Apply) { Write-Host 'Dry run: nothing was written. Add -Apply to copy.'; if ($blockers) { exit 2 }; exit 0 }
    if ($blockers) { Write-Host 'Nothing was written.' -ForegroundColor Red; exit 2 }

    $n = 0
    foreach ($r in $rows | Where-Object State -ne 'same') {
        $rel = $r.Dst.Substring($Target.TrimEnd('\').Length + 1)
        if (Test-Protected $rel) { throw "Refusing to write protected path $rel" }
        New-Item -ItemType Directory -Force -Path (Split-Path $r.Dst) | Out-Null
        Copy-Item -LiteralPath $r.Src -Destination $r.Dst -Force
        if ((Get-FileHash $r.Src).Hash -ne (Get-FileHash $r.Dst).Hash) { throw "Copy check failed: $rel" }
        $n++
    }
    Write-Host "Copied $n file(s), each hash-checked. Deployed commit: $sha" -ForegroundColor Green
    Write-Host 'Next: Container Manager > Project tesla-hub > Build (or Stop, then Build), then run deploy/add-lyrics-address.sh as root.'
}
finally {
    Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
}
