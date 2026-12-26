<#
.SYNOPSIS
  Checks that the repository is safe to push. Exits 1 on any finding.

.DESCRIPTION
  1. The working tree is clean (git status --porcelain is empty).
  2. No token environment variables are set in this shell (names only are printed).
  3. Secret scan over the tracked files AND the whole history:
     gitleaks when it is installed, else the built-in patterns below.
  4. Commit author/committer e-mails that are not no-reply addresses.

  Secret values are never printed. A finding shows file, line, rule and a short
  fingerprint (first 12 hex of SHA-256 of the match). A known-harmless match
  (a fake value in a test) is allowed by adding that fingerprint to
  scripts/preflight-allow.txt, one per line, with a comment saying why.

.EXAMPLE
  pwsh scripts/preflight-push.ps1
#>
[CmdletBinding()]
param(
    [switch]$SkipHistory   # scan only the current tracked files (faster); push-to-github.ps1 never uses it
)
$ErrorActionPreference = 'Stop'
$repo = (git rev-parse --show-toplevel 2>$null)
if (-not $repo) { Write-Host 'FAIL: not inside a git repository' -ForegroundColor Red; exit 1 }
Set-Location $repo

$failures = New-Object System.Collections.Generic.List[string]
function Add-Failure([string]$msg) { $script:failures.Add($msg); Write-Host "  FAIL  $msg" -ForegroundColor Red }
function Get-Fingerprint([string]$s) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    $h = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($s))
    -join ($h[0..5] | ForEach-Object { $_.ToString('x2') })
}

$allowFile = Join-Path $repo 'scripts/preflight-allow.txt'
$allow = @{}
if (Test-Path $allowFile) {
    foreach ($l in Get-Content $allowFile) {
        $t = ($l -split '#')[0].Trim()
        if ($t) { $allow[$t] = $true }
    }
}

# ---- 1. clean tree ---------------------------------------------------------
Write-Host '[1/4] working tree'
$dirty = git status --porcelain
if ($dirty) { Add-Failure ("working tree not clean ({0} entries): commit or remove them first" -f @($dirty).Count) }
else { Write-Host '  ok    clean' }

# ---- 2. token env vars -----------------------------------------------------
Write-Host '[2/4] token environment variables'
# CLAUDE* names are flagged only when they look like credentials: Claude Code itself sets
# harmless CLAUDECODE / CLAUDE_CODE_ENTRYPOINT in its own shells.
$envHits = Get-ChildItem env: | Where-Object {
    $_.Value -and (
        $_.Name -match '^(GITHUB_TOKEN|GH_TOKEN|GH_ENTERPRISE_TOKEN|GITHUB_PAT|GIT_TOKEN)$' -or
        $_.Name -match '^(ANTHROPIC|QODER|OPENAI)' -or
        ($_.Name -match '^CLAUDE' -and $_.Name -match 'TOKEN|KEY|SECRET|AUTH|OAUTH'))
} | Select-Object -ExpandProperty Name
if ($envHits) { foreach ($n in $envHits) { Add-Failure "environment variable $n is set (unset it in this shell before pushing)" } }
else { Write-Host '  ok    none set' }

# ---- 3. secret scan --------------------------------------------------------
Write-Host '[3/4] secret scan (tracked files + history)'
$rules = [ordered]@{
    'github-token'    = 'gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}'
    'anthropic-key'   = 'sk-ant-[A-Za-z0-9_\-]{20,}'
    'openai-key'      = 'sk-(proj-)?[A-Za-z0-9]{32,}'
    'aws-key-id'      = '\b(AKIA|ASIA)[0-9A-Z]{16}\b'
    'pem-private-key' = '-----BEGIN ([A-Z]+ )?PRIVATE KEY-----'
    'jwt'             = '\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}'
    'secret-assign'   = '(?i)\b[A-Z0-9_]*(CLIENT_SECRET|ACCESS_TOKEN|REFRESH_TOKEN|API_KEY|GITHUB_TOKEN|PASSWORD|COOKIE_SECRET)\b\s*[=:]\s*["'']?[A-Za-z0-9_\-\.\+/]{16,}'
    'pin-line'        = '^\s*(export\s+)?TOKEN_PAGE_PIN=[^\s#"''$]+'   # .env style: a PIN written down
    'vin'             = '\b(?=[A-HJ-NPR-Z0-9]{17}\b)(?=[A-HJ-NPR-Z0-9]*[0-9])(?=[A-HJ-NPR-Z0-9]*[A-HJ-NPR-Z])[A-HJ-NPR-Z0-9]{17}\b'
    'email'           = '\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b'
}
# Your own words that must never be published (real host names, client id, ...): one regex per line in
# .preflight-private at the repo root. That file is git-ignored, so the words themselves stay local.
$privFile = Join-Path $repo '.preflight-private'
if (Test-Path $privFile) {
    $i = 0
    foreach ($l in Get-Content $privFile) {
        $t = $l.Trim()
        if ($t -and -not $t.StartsWith('#')) { $i++; $rules["private-$i"] = "(?i)$t" }
    }
    Write-Host "  plus $i private pattern(s) from .preflight-private"
}
# e-mail domains that are safe to publish (placeholders and no-reply addresses)
$okEmail = '(@example\.(com|org|net)|@users\.noreply\.github\.com|^noreply@anthropic\.com|@localhost)$'

$seen = @{}
function Test-Text([string]$where, [string]$text) {
    foreach ($r in $rules.Keys) {
        foreach ($m in [regex]::Matches($text, $rules[$r])) {
            $v = $m.Value
            if ($r -eq 'email' -and $v -match $okEmail) { continue }
            $fp = Get-Fingerprint $v
            if ($allow.ContainsKey($fp)) { continue }
            $key = "$r|$fp"
            if ($seen.ContainsKey($key)) { continue }
            $seen[$key] = $true
            Add-Failure ("{0}  rule={1}  fingerprint={2}" -f $where, $r, $fp)
        }
    }
}

$gitleaks = Get-Command gitleaks -ErrorAction SilentlyContinue
if ($gitleaks) {
    Write-Host '  using gitleaks (history and files, values redacted)'
    & gitleaks git --redact --no-banner . ; if ($LASTEXITCODE -ne 0) { Add-Failure 'gitleaks reported leaks (see above)' }
    & gitleaks dir --redact --no-banner . ; if ($LASTEXITCODE -ne 0) { Add-Failure 'gitleaks reported leaks in the working tree' }
    Write-Host '  plus the built-in VIN / PIN / e-mail rules and .preflight-private'
    foreach ($k in @($rules.Keys)) { if ($k -notmatch '^(pin-line|vin|email|private-\d+)$') { $rules.Remove($k) } }
}

# tracked files (current content)
foreach ($f in git ls-files) {
    if ($f -match '\.(png|jpg|jpeg|gif|ico|woff2?|ttf)$') { continue }
    $p = Join-Path $repo $f
    if (-not (Test-Path $p -PathType Leaf)) { continue }
    $n = 0
    foreach ($line in [System.IO.File]::ReadLines($p)) { $n++; Test-Text "${f}:$n" $line }
}

# history: every line ever added, in every commit on every ref
if (-not $SkipHistory) {
    $commit = ''; $file = ''
    git log --all -p --no-color --no-ext-diff --format='commit %H' | ForEach-Object {
        $l = $_
        if ($l.StartsWith('commit ')) { $commit = $l.Substring(7, 10) }
        elseif ($l.StartsWith('+++ ')) { $file = $l.Substring(4) -replace '^b/', '' }
        elseif ($l.StartsWith('+') -and -not $l.StartsWith('+++')) { Test-Text "history $commit ${file}" $l.Substring(1) }
    }
}
if (-not ($failures | Where-Object { $_ -match 'rule=' })) { Write-Host '  ok    no findings' }

# ---- 4. commit identities --------------------------------------------------
Write-Host '[4/4] commit author / committer e-mails (pushed with the history)'
$ids = git log --all --format='%ae%n%ce' | Sort-Object -Unique
$bad = @($ids | Where-Object { $_ -and ($_ -notmatch $okEmail) })
if ($bad.Count) {
    foreach ($e in $bad) {
        $masked = ($e -replace '^(.).*@', '$1***@')
        $fp = Get-Fingerprint $e
        if ($allow.ContainsKey($fp)) { continue }
        Add-Failure "commit identity $masked is a real address (fingerprint=$fp): rewrite or allow it, see docs/SECURITY.md"
    }
} else { Write-Host '  ok    no-reply addresses only' }

Write-Host ''
if ($failures.Count) {
    Write-Host ("PREFLIGHT FAILED: {0} finding(s). Nothing was pushed." -f $failures.Count) -ForegroundColor Red
    exit 1
}
Write-Host 'PREFLIGHT PASSED' -ForegroundColor Green
exit 0
