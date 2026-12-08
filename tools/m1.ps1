#Requires -Version 7.0
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('Build', 'GumTree', 'Soot', 'ChangeSet')]
    [string] $Action,
    [string] $OldSource,
    [string] $NewSource,
    [string[]] $Focus = @(),
    [string[]] $TargetClassPath,
    [string] $ClassName,
    [string] $Method,
    [string] $Request,
    [string] $Report
)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$assets = if ($env:RECOVERY_ASSETS) { $env:RECOVERY_ASSETS } else { Join-Path $repo '.assets' }
$assets = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($assets)
$jdk = if ($env:JAVA_HOME) { $env:JAVA_HOME } else { Join-Path $assets 'tools/jdk17' }
$bin = Join-Path $jdk 'bin'
$m1 = Join-Path $repo 'work/m1'
$classes = Join-Path $m1 'out/classes'
$sootJar = 'work/m1/tools/lib/soot-4.5.0-all.jar'

function Get-ToolClasspath([string] $tool) {
    $dependencies = (Import-Csv -LiteralPath (Join-Path $PSScriptRoot 'dependency-lock.csv')).path
    $paths = foreach ($relativePath in $dependencies) {
        if ($relativePath -like 'work/m1/tools/lib/*' -and
            (($relativePath -eq $sootJar) -eq ($tool -eq 'Soot'))) {
            $path = Join-Path $assets $relativePath
            if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing dependency: $path" }
            $path
        }
    }
    $paths -join [IO.Path]::PathSeparator
}

function Invoke-Jdk([string] $tool, [string[]] $arguments) {
    $command = Join-Path $bin $tool
    if ($IsWindows) { $command += '.exe' }
    if (-not (Test-Path -LiteralPath $command -PathType Leaf)) { throw "Missing JDK executable: $command" }
    & $command @arguments
    if ($LASTEXITCODE -ne 0) { throw "$tool exited with code $LASTEXITCODE" }
}

if ($Action -eq 'Build') {
    if (Test-Path -LiteralPath $classes) { Remove-Item -LiteralPath $classes -Recurse -Force }
    New-Item -ItemType Directory -Path $classes -Force | Out-Null
    $sources = @(Get-ChildItem -LiteralPath (Join-Path $m1 'src/cn/wu/m1/gt') -Filter '*.java' -File |
        ForEach-Object FullName)
    Invoke-Jdk 'javac' (@('--release', '17', '-proc:none', '-encoding', 'UTF-8', '-d', $classes,
        '-cp', (Get-ToolClasspath 'GumTree')) + $sources)
    $sootSources = @(Get-ChildItem -LiteralPath (Join-Path $m1 'src/cn/wu/m1/soot') -Filter '*.java' -File |
        ForEach-Object FullName)
    Invoke-Jdk 'javac' (@('--release', '17', '-proc:none', '-encoding', 'UTF-8', '-d', $classes,
        '-cp', (Get-ToolClasspath 'Soot')) + $sootSources)
    return
}

if (-not (Test-Path -LiteralPath $classes -PathType Container)) { throw 'Run -Action Build first.' }
if (-not $Report) { $Report = Join-Path $m1 "out/reports/$Action.txt" }
$reportPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Report)
$classpath = @($classes, (Get-ToolClasspath $Action)) -join [IO.Path]::PathSeparator
$javaArgs = @('-cp', $classpath, "-Dm1.report=$reportPath")
if ($Action -eq 'GumTree') {
    if (-not $OldSource -or -not $NewSource) { throw 'GumTree requires -OldSource and -NewSource.' }
    $javaArgs += @('cn.wu.m1.gt.GumTreeMin', (Resolve-Path -LiteralPath $OldSource).ProviderPath,
        (Resolve-Path -LiteralPath $NewSource).ProviderPath) + $Focus
} elseif ($Action -eq 'ChangeSet') {
    if (-not $Request) { throw 'ChangeSet requires -Request.' }
    $javaArgs += @('cn.wu.m1.gt.ChangeSet', (Resolve-Path -LiteralPath $Request).ProviderPath, $reportPath)
} else {
    if (-not $TargetClassPath -or -not $ClassName -or -not $Method) {
        throw 'Soot requires -TargetClassPath, -ClassName and -Method.'
    }
    $targetPaths = foreach ($entry in $TargetClassPath) { (Resolve-Path -LiteralPath $entry).ProviderPath }
    $javaArgs += @("-Dm1.repoRoot=$repo", "-Dm1.assetsRoot=$assets",
        'cn.wu.m1.soot.SootMin', ($targetPaths -join [IO.Path]::PathSeparator), $ClassName, $Method)
}
Invoke-Jdk 'java' $javaArgs
