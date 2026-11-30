#Requires -Version 7.0
[CmdletBinding()]
param(
    [ValidateSet('introduce', 'fix', 'both')] [string] $Pair = 'both',
    [string] $History,
    [ValidateRange(0, 2147483647)] [int] $Depth = 1
)
$ErrorActionPreference = 'Stop'
function Run([string] $Program, [array] $Argv) {
    & $Program @Argv
    if ($LASTEXITCODE -ne 0) { throw "$Program exited with $LASTEXITCODE" }
}
$root = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$assets = if ($env:RECOVERY_ASSETS) { (Resolve-Path -LiteralPath $env:RECOVERY_ASSETS).Path }
          else { Join-Path $root '.assets' }
$jdk = if ($env:JAVA_HOME) { (Resolve-Path -LiteralPath $env:JAVA_HOME).Path }
       else { Join-Path $assets 'tools/jdk17' }
$okio = Join-Path $assets 'work/jars/okio-1.6.0.jar'
if (-not $History) { $History = Join-Path $assets 'work/upstream/okhttp-git' }
$commits = [ordered]@{ introduce = '3b44fa37675c1d68298283ae4b8b45cd5771888d'
                       fix = '51e4e39842596ece3d0d2c327911a7702607cb3e' }
if (-not (Test-Path -LiteralPath $History)) {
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
        Run git @('-C', $History, 'fetch', '--no-tags', '--depth=2', 'https://github.com/square/okhttp.git', $new)
    }
    $out = Join-Path $PSScriptRoot "out/b-history/$name"
    $oldJar = Join-Path $out 'old.jar'
    $newJar = Join-Path $out 'new.jar'
    $build = Join-Path $PSScriptRoot 'build_okhttp_snapshot.py'
    Run python @($build, '--repo', $History, '--ref', $old, '--okio', $okio, '--jdk', $jdk, '--output', $oldJar)
    Run python @($build, '--repo', $History, '--ref', $new, '--okio', $okio, '--jdk', $jdk, '--output', $newJar)
    $oldHooks = Join-Path $root 'work/harness/hooks/okhttp-3.2.0.hooks'
    $newHooks = if ($name -eq 'fix') { Join-Path $root 'work/harness/hooks/okhttp-3.3.0.hooks' } else { $oldHooks }
    Run python @((Join-Path $PSScriptRoot 'analyze_changes.py'), '--repo', $History, '--old', $old, '--new', $new,
        '--old-jar', $oldJar, '--new-jar', $newJar, '--old-classpath', $okio, '--new-classpath', $okio,
        '--old-manifest', (Join-Path $out 'old.manifest.json'), '--new-manifest', (Join-Path $out 'new.manifest.json'),
        '--old-hooks', $oldHooks, '--new-hooks', $newHooks, '--depth', $Depth,
        '--output', (Join-Path $out 'program_analysis.json.gz'))
}
