<#
.SYNOPSIS
  Copies the deployable files of a commit to the NAS project folder. Dry run unless -Apply.

.DESCRIPTION
  Copies ONLY tracked files, exactly as committed (LF line endings), and only what the NAS runs:
    docker-compose.yml, services/lyrics/** (without tests/), deploy/*.sh (Task Scheduler scripts).
  -IncludeDev also copies the tests and examples: services/lyrics/tests/**, .env.example,
    config/allowed-cars.example.txt, deploy/README.md, deploy/nginx.conf.example
    (use it on a first install to get .env.example).
  -IncludeBili also copies services/bili/**.
  It never writes, renames or deletes .env, config\allowed-cars.txt (or anything else in config\
  except the example file), tesla-private\ or data\, and never deletes anything: files on the NAS
  under services\lyrics\ and deploy\ that are not in the deploy set are listed as "extra" and left alone.
  Uncommitted edits are not deployed (it copies -Ref, default HEAD) and are reported.

  The target folder must already exist. Give it with -Target, or set it once in your PowerShell
  profile:  $env:TESLA_HUB_NAS_PATH = '<drive>:\<project folder>'

  Safety checks before -Apply:
  - when the NAS compose file still mounts an absolute data path, the NAS .env must set
    LYRICS_DATA_DIR to an absolute /volume... path (an empty value or a relative one would start
    the new compose with an empty ./data/lyrics: every screen signed out);
  - from the NAS .env only key names and the LYRICS_DATA_DIR value are read; nothing is printed.

.EXAMPLE
  pwsh scripts/deploy-to-nas.ps1 -Target '\\nas\docker\tesla-hub'          # dry run: what would change
  pwsh scripts/deploy-to-nas.ps1 -Target '\\nas\docker\tesla-hub' -Apply   # copy
  pwsh scripts/deploy-to-nas.ps1 -Apply      # with $env:TESLA_HUB_NAS_PATH set
  pwsh scripts/deploy-to-nas.ps1 -Target '\\nas\docker\tesla-hub' -IncludeDev -Apply   # first install: + examples, tests
#>
[CmdletBinding()]
param(
    [string]$Target = $env:TESLA_HUB_NAS_PATH,
    [string]$Ref = 'HEAD',
    [switch]$Apply,
    [switch]$IncludeBili,
    [switch]$IncludeDev
)
$ErrorActionPreference = 'Stop'
$repo = (git rev-parse --show-toplevel 2>$null)
if (-not $repo) { throw 'Run this inside the tesla-hub git repository.' }
$repo = (Resolve-Path $repo).Path
Set-Location $repo
if ([string]::IsNullOrWhiteSpace($Target)) { throw 'No target folder. Pass -Target <NAS project folder> or set $env:TESLA_HUB_NAS_PATH (for example in your PowerShell profile).' }
if (-not (Test-Path $Target -PathType Container)) { throw "Target folder not found: $Target (create it first, e.g. in File Station, and check the NAS share is mapped)" }
$Target = (Resolve-Path $Target).Path
if ($Target.TrimEnd('\') -ieq $repo.TrimEnd('\')) { throw 'Target is the repository itself.' }
$sha = (git rev-parse --short "$Ref^{commit}").Trim()
if ($LASTEXITCODE -ne 0) { throw "Unknown ref: $Ref" }

$parts = @('docker-compose\.yml', 'services/lyrics/(?!tests/).+', 'deploy/[^/]+\.sh')
if ($IncludeDev) { $parts += @('\.env\.example', 'config/allowed-cars\.example\.txt', 'services/lyrics/tests/.+', 'deploy/.+') }
if ($IncludeBili) { $parts += 'services/bili/.+' }
$include = '^(' + ($parts -join '|') + ')$'
function Test-Protected([string]$p) {
    $p = $p -replace '\\', '/'
    if ($p -eq 'config/allowed-cars.example.txt') { return $false }   # the one example file deployed into config/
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
    $extraDirs = @('services\lyrics', 'deploy') + @(if ($IncludeBili) { 'services\bili' })
    $extra = foreach ($dir in $extraDirs) {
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
    $dataDir = $null   # value of LYRICS_DATA_DIR (last one wins, like compose); never printed
    $envPath = Join-Path $Target '.env'
    if (Test-Path $envPath) {
        foreach ($line in Get-Content $envPath) {
            if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$') {
                $envKeys += $Matches[1]
                if ($Matches[1] -eq 'LYRICS_DATA_DIR') { $dataDir = $Matches[2].Trim().Trim('"', "'").Trim() }
            }
        }
    }
    $dataDirOk = $dataDir -match '^/volume[0-9]+/\S'
    $oldCompose = Join-Path $Target 'docker-compose.yml'
    $absData = (Test-Path $oldCompose) -and (Select-String -Path $oldCompose -Pattern '^\s*-\s*/[^:]+:/data\b' -Quiet)
    $blockers = @()
    if ($absData -and ($null -eq $dataDir)) {
        $blockers += 'The NAS compose mounts an absolute data path but the NAS .env has no LYRICS_DATA_DIR. Add LYRICS_DATA_DIR=<that path> to .env first (docs/MIGRATE-NAS-LAYOUT.md step 2).'
    }
    elseif ($absData -and -not $dataDirOk) {
        $blockers += 'The NAS compose mounts an absolute data path but LYRICS_DATA_DIR in the NAS .env is empty or not an absolute /volume... path. Set it to exactly the path left of ":/data" in the old docker-compose.yml.'
    }
    $warnings = @()
    foreach ($k in 'LYRICS_HOSTS', 'TOKEN_PAGE_PIN') {
        if ((Test-Path $envPath) -and ($envKeys -notcontains $k)) { $warnings += "NAS .env has no $k (see .env.example)." }
    }
    if (-not $absData -and -not $dataDirOk -and (Test-Path $envPath)) { $warnings += 'LYRICS_DATA_DIR in the NAS .env is missing, empty or relative: the data (Tesla tokens) stays in ./data/lyrics inside the project folder. Prefer an absolute /volume... path outside the SMB share (docs/SETUP-NAS.md).' }
    if (-not (Test-Path $envPath)) { $warnings +='No .env in the target folder: copy .env.example to .env (deploy with -IncludeDev to get it) and fill it in before building.' }
    if (Test-Path (Join-Path $Target 'lyrics')) { $warnings += 'Old layout folder lyrics\ is still there. It is not used by the new compose; remove it after the migration (docs/MIGRATE-NAS-LAYOUT.md).' }

    Write-Host ''
    foreach ($r in $rows | Where-Object State -ne 'same') { Write-Host ("  {0,-8} {1}" -f $r.State, $r.Path) }
    foreach ($e in $extra) { Write-Host ("  {0,-8} {1}  (not in the deploy set; left as is)" -f 'extra', $e) -ForegroundColor DarkGray }
    $c = $rows | Group-Object State -AsHashTable -AsString
    Write-Host ''
    Write-Host ("Summary: {0} new, {1} changed, {2} same, {3} extra (kept). Protected and never touched: .env, config\ (except allowed-cars.example.txt), tesla-private\, data\." -f `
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
