#Requires -Version 7.0
[CmdletBinding()]
param(
    [ValidateSet('introduce', 'fix', 'both')] [string] $Pair = 'both',
    [string] $History,
    [string] $OutputRoot = (Join-Path $PSScriptRoot 'out/b-history'),
    [ValidateRange(0, 2147483647)] [int] $Depth = 1,
    [switch] $Offline,
    [switch] $Archive
)
$ErrorActionPreference = 'Stop'
function Run([string] $Program, [array] $Argv) {
    & $Program @Argv
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with $LASTEXITCODE" }
}
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$OutputRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputRoot)
$assets = if ($env:RECOVERY_ASSETS) { (Resolve-Path -LiteralPath $env:RECOVERY_ASSETS).Path }
          else { Join-Path $root '.assets' }
$jdk = if ($env:JAVA_HOME) { (Resolve-Path -LiteralPath $env:JAVA_HOME).Path }
       else { Join-Path $assets 'tools/jdk17' }
$okio = Join-Path $assets 'work/jars/okio-1.6.0.jar'
if (-not $History) { $History = Join-Path $assets 'work/upstream/okhttp-git' }
$commits = [ordered]@{ introduce = '3b44fa37675c1d68298283ae4b8b45cd5771888d'
                       fix = '51e4e39842596ece3d0d2c327911a7702607cb3e' }
if (-not (Test-Path -LiteralPath $History)) {
    if ($Offline) { throw "Offline OkHttp repository missing at $History" }
    Run git @('init', '--quiet', $History)
}
# For an existing path verify the exact repository root before writing any Git objects.
$History = (Resolve-Path -LiteralPath $History).Path
$gitRoot = & git -C $History rev-parse --show-toplevel
if ($LASTEXITCODE -ne 0 -or (Resolve-Path -LiteralPath $gitRoot).Path -ne $History) {
    throw "Expected an OkHttp repository at $History"
}
foreach ($name in $commits.Keys) {
    if ($Pair -ne 'both' -and $Pair -ne $name) { continue }
    $new = $commits[$name]
    $old = "$new^"
    & git -C $History cat-file -e "$old^{commit}" 2>$null
    if ($LASTEXITCODE -ne 0) {
        if ($Offline) { throw "Offline OkHttp repository lacks $old" }
        Run git @('-C', $History, 'fetch', '--no-tags', '--depth=2', 'https://github.com/square/okhttp.git', $new)
    }
    $out = Join-Path $OutputRoot $name
    $oldJar = Join-Path $out 'old.jar'
    $newJar = Join-Path $out 'new.jar'
    $build = Join-Path $PSScriptRoot 'build_okhttp_snapshot.py'
    $oldManifest = Join-Path $out 'old.manifest.json'
    $newManifest = Join-Path $out 'new.manifest.json'
    $oldPending = Join-Path $out ([IO.Path]::GetRandomFileName())
    $newPending = Join-Path $out ([IO.Path]::GetRandomFileName())
    try {
        Run python @($build, '--repo', $History, '--ref', $old, '--okio', $okio, '--jdk', $jdk,
            '--output', $oldJar, '--manifest-output', $oldPending)
        Run python @($build, '--repo', $History, '--ref', $new, '--okio', $okio, '--jdk', $jdk,
            '--output', $newJar, '--manifest-output', $newPending)
        [IO.File]::Move($oldPending, $oldManifest, $true)
        [IO.File]::Move($newPending, $newManifest, $true)
    } finally {
        foreach ($pending in @($oldPending, $newPending)) {
            if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending }
        }
    }
    $changeSet = Join-Path $out 'change_set.json'
    $manifestArgs = @('--old-manifest', $oldManifest, '--new-manifest', $newManifest)
    $jarArgs = @('--old-jar', $oldJar, '--new-jar', $newJar, '--old-classpath', $okio, '--new-classpath', $okio)
    Run python (@((Join-Path $PSScriptRoot 'change_set.py'), '--repo', $History, '--old', $old, '--new', $new,
        '--output', $changeSet) + $jarArgs + $manifestArgs)
    $oldHookName = if ($name -eq 'introduce') { 'okhttp-3.2.0-early.hooks' } else { 'okhttp-3.2.0.hooks' }
    $oldHooks = Join-Path $root "work/harness/hooks/$oldHookName"
    $newHooks = if ($name -eq 'fix') { Join-Path $root 'work/harness/hooks/okhttp-3.3.0-early.hooks' } else { $oldHooks }
    $report = Join-Path $out 'program_analysis.json.gz'
    Run python (@((Join-Path $PSScriptRoot 'analyze_changes.py'), '--change-set', $changeSet,
        '--old-hooks', $oldHooks, '--new-hooks', $newHooks, '--depth', $Depth, '--output', $report) + $jarArgs)
    if ($Archive) {
        Run python @((Join-Path $PSScriptRoot 'verify_b_evidence.py'), '--pair', $name, '--mode', 'archive',
            '--root', (Split-Path -Parent $out), '--history', $History, '--artifacts', '--okio', $okio)
        $destination = Join-Path $root "docs/evidence/m1/b-history/$name/program_analysis.json.gz"
        $staged = Join-Path (Split-Path -Parent $destination) ([IO.Path]::GetRandomFileName())
        try {
            [IO.File]::Copy($report, $staged)
            [IO.File]::Move($staged, $destination, $true)
        } finally {
            if (Test-Path -LiteralPath $staged) { Remove-Item -LiteralPath $staged }
        }
        Write-Output "Archived $destination"
    }
}
