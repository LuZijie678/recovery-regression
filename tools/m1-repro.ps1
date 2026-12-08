#Requires -Version 5.1
<#
.SYNOPSIS
    用已构建的快照复现 M1 的 A+B 静态分析，并与入库归档核对。

.DESCRIPTION
    依次执行三步：
      1. analyze_changes.py   生成 program_analysis.json.gz，打印状态与锚点数
      2. verify_b_evidence.py 与 docs/evidence/m1/b-history 归档逐字段对比
      3. review_anchor.py     展开一个代表性锚点的前向依赖与后向切片

    使用 -InputRoot 下按历史样本命名的目录，默认读取 work/m1/out/okhttp-<pair>/。
    需要从上游 Git 对象重建快照时，改用 work/m1/run_b_history.ps1。

    日志同时写入屏幕和文件，抬头含运行环境与输入 JAR 哈希，便于归档留痕。

.EXAMPLE
    ./tools/m1-repro.ps1

.EXAMPLE
    ./tools/m1-repro.ps1 -Pair both -OutputRoot work/m1/out/repro-demo
#>
[CmdletBinding()]
param(
    [ValidateSet('fix', 'introduce', 'both')]
    [string] $Pair = 'fix',

    # 输出根目录。留空则在 work/m1/out/ 下建带时间戳的目录。
    [string] $OutputRoot,

    # run_b_history.ps1 生成的快照根目录，包含 introduce/ 和 fix/。
    [string] $InputRoot,

    # 调用深度，与 analyze_changes.py 的 --depth 对应。
    [ValidateRange(0, 5)]
    [int] $Depth = 1,

    # 日志路径。留空则写到输出根目录下的 repro.log。
    [string] $Log,

    # JDK 路径。留空则优先用 .assets/tools/jdk17，其次用环境变量 JAVA_HOME。
    [string] $JavaHome,

    # 只跑分析和校验，跳过第 3 步的锚点展开。
    [switch] $SkipReview
)

$ErrorActionPreference = 'Stop'

# 全程锁定 UTF-8：子进程（Python/Soot）可能改动控制台代码页，若在每步之间反复
# 切换 [Console]::OutputEncoding，中文标签会时好时坏。退出前恢复原值。
$previousConsoleEncoding = [Console]::OutputEncoding
$previousPythonEncoding = $env:PYTHONIOENCODING
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'

$repo = Split-Path -Parent $PSScriptRoot
$assets = if ($env:RECOVERY_ASSETS) { $env:RECOVERY_ASSETS } else { Join-Path $repo '.assets' }
$assets = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($assets)

# 锁定项目声明的 JDK 17：归档结果依赖该版本，不能悄悄退回机器上的 JAVA_HOME。
$bundledJdk = Join-Path $assets 'tools/jdk17'
if ($JavaHome) {
    $jdk = $JavaHome
}
elseif (Test-Path -LiteralPath $bundledJdk -PathType Container) {
    $jdk = $bundledJdk
}
elseif ($env:JAVA_HOME) {
    $jdk = $env:JAVA_HOME
}
else {
    throw "找不到 JDK：$bundledJdk 不存在，且未设 JAVA_HOME。可用 -JavaHome 指定。"
}
$jdk = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($jdk)
$m1 = Join-Path $repo 'work/m1'

$pairs = if ($Pair -eq 'both') { @('fix', 'introduce') } else { @($Pair) }

# hook 表按历史样本区分，与 work/m1/run_b_history.ps1 保持一致。
$hooks = @{
    fix       = @{ old = 'okhttp-3.2.0.hooks';       new = 'okhttp-3.3.0-early.hooks' }
    introduce = @{ old = 'okhttp-3.2.0-early.hooks'; new = 'okhttp-3.2.0-early.hooks' }
}

# 每组一个代表性锚点，用于第 3 步；与 docs/evidence/m1/dependence-slicing.md 一致。
$reviews = @{
    fix = @(
        '--side', 'new',
        '--exact-method', 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;ZLokio/Sink;)Lokhttp3/internal/http/HttpEngine;',
        '--line', '361', '--change', 'c28'
    )
    introduce = @(
        '--side', 'new',
        '--exact-method', 'okhttp3.internal.http.HttpEngine#recover(Ljava/io/IOException;Lokio/Sink;)Lokhttp3/internal/http/HttpEngine;',
        '--line', '357', '--change', 'c44'
    )
}

function Resolve-RepoPath([string] $path) {
    if ([IO.Path]::IsPathRooted($path)) { return $path }
    return [IO.Path]::GetFullPath((Join-Path $repo $path))
}

function Get-InputFolder([string] $name) {
    if ($InputRoot) { return (Join-Path (Resolve-RepoPath $InputRoot) $name) }
    return (Join-Path $m1 "out/okhttp-$name")
}

function Get-ShortHash([string] $path) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return 'MISSING' }
    (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.Substring(0, 16).ToLowerInvariant()
}

if (-not $OutputRoot) {
    $OutputRoot = "work/m1/out/repro-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
}
$OutputRoot = Resolve-RepoPath $OutputRoot
if (-not $Log) { $Log = Join-Path $OutputRoot 'repro.log' }
$Log = Resolve-RepoPath $Log

# Keep runtime paths intact. Render repository paths relative to its root and
# refer to external locations by the parameter or environment variable used.
$logRoots = [ordered]@{}
$repoPrefix = $repo.TrimEnd([char[]]'/\') + [IO.Path]::DirectorySeparatorChar
foreach ($root in @(
    @{ Path = $repo; Name = '.' },
    @{ Path = $assets; Name = '<RECOVERY_ASSETS>' },
    @{ Path = $jdk; Name = '<JavaHome or JAVA_HOME>' },
    @{ Path = $OutputRoot; Name = '<OutputRoot>' },
    @{ Path = $Log; Name = '<Log>' },
    @{ Path = $(if ($InputRoot) { Resolve-RepoPath $InputRoot }); Name = '<InputRoot>' }
)) {
    if (-not $root.Path) { continue }
    $fullPath = $root.Path.Replace('/', [IO.Path]::DirectorySeparatorChar)
    if ($logRoots.Contains($fullPath)) { continue }
    $label = if ($fullPath.StartsWith($repoPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        $fullPath.Substring($repoPrefix.Length).Replace('\', '/')
    } else { $root.Name }
    $logRoots[$fullPath] = $label
}
$logPathPrefixes = @($logRoots.Keys | Sort-Object Length -Descending)

function Format-LogText([string] $line) {
    foreach ($prefix in $logPathPrefixes) {
        $pattern = (($prefix -split '[/\\]' | ForEach-Object { [regex]::Escape($_) }) -join '[/\\]')
        $label = $logRoots[$prefix]
        $withSeparator = if ($label -eq '.') { '' } else { $label + '/' }
        $line = $line -ireplace ($pattern + '[/\\]'), $withSeparator.Replace('$', '$$')
        $line = $line -ireplace ($pattern + '(?=$|[\s''"])'), $label.Replace('$', '$$')
    }
    return $line
}

$env:JAVA_HOME = $jdk
$started = Get-Date

# ---------- 前置检查 ----------

$java = Join-Path $jdk 'bin/java'
if ($env:OS -eq 'Windows_NT') { $java += '.exe' }
if (-not (Test-Path -LiteralPath $java -PathType Leaf)) {
    throw "找不到 JDK：$java。请设 JAVA_HOME 或确认 .assets/tools/jdk17 存在。"
}

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw 'PATH 中找不到 python。' }

$missing = @()
foreach ($name in $pairs) {
    $input = Get-InputFolder $name
    foreach ($file in 'change_set.json', 'old.jar', 'new.jar') {
        $path = Join-Path $input $file
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { $missing += $path }
    }
    foreach ($side in 'old', 'new') {
        $path = Join-Path $repo "work/harness/hooks/$($hooks[$name][$side])"
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { $missing += $path }
    }
}
if ($missing.Count -gt 0) {
    $list = ($missing | ForEach-Object { "  $_" }) -join [Environment]::NewLine
    throw ("前置文件缺失，无法复现：" + [Environment]::NewLine + $list +
        [Environment]::NewLine +
        '这些是 Git 忽略的本地产物。重建方法见 work/m1/B-GUIDE.md，' +
        '或先跑 work/m1/run_b_history.ps1 从上游 Git 对象构建快照。')
}

$previousEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$javaVersion = @(& $java -version 2>&1)[0]
$ErrorActionPreference = $previousEap

New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
Set-Content -LiteralPath $Log -Value @(
    'M1 reproduction run'
    "started    : $($started.ToString('yyyy-MM-dd HH:mm:ss zzz'))"
    'path base  : repository root (.)'
    "powershell : $($PSVersionTable.PSVersion)"
    "os         : $([Environment]::OSVersion.VersionString)"
    "git        : $(& git --version)"
    "java       : $javaVersion"
    "java home  : $(Format-LogText $jdk)"
    "python     : $((& $python.Source --version 2>&1))"
    "pairs      : $($pairs -join ', ')"
    "depth      : $Depth"
    "output     : $(Format-LogText $OutputRoot)"
) -Encoding utf8

foreach ($name in $pairs) {
    $input = Get-InputFolder $name
    Add-Content -LiteralPath $Log -Encoding utf8 -Value @(
        "inputs[$name] : old.jar $((Get-ShortHash (Join-Path $input 'old.jar')))  new.jar $((Get-ShortHash (Join-Path $input 'new.jar')))  change_set.json $((Get-ShortHash (Join-Path $input 'change_set.json')))"
    )
}
Add-Content -LiteralPath $Log -Encoding utf8 -Value ''

# ---------- 执行 ----------

function Invoke-Step {
    param(
        [string] $Label,
        [string[]] $Arguments,
        [switch] $AllowFailure
    )

    $displayArgs = foreach ($argument in $Arguments) {
        $shown = Format-LogText $argument
        if ($shown -match '[\s;()<>''&|#]') { "'" + $shown.Replace("'", "''") + "'" }
        else { $shown }
    }
    $display = "python $($displayArgs -join ' ')"
    Write-Host ''
    Write-Host "=== $Label ===" -ForegroundColor Cyan
    Write-Host $display -ForegroundColor DarkGray
    Add-Content -LiteralPath $Log -Encoding utf8 -Value @($display)

    # native 输出经管道回读时按控制台代码页解码，含中文的路径会变成乱码。
    # stderr 在 5.1 下还会变成 ErrorRecord，触发 Stop。解码在脚本开头统一锁定，
    # 这里只固定 Python 自身的输出编码。
    $previousEap = $ErrorActionPreference
    $previousPythonEncoding = $env:PYTHONIOENCODING
    $ErrorActionPreference = 'Continue'
    $env:PYTHONIOENCODING = 'utf-8'
    try {
        $output = & $python.Source @Arguments 2>&1
        $code = $LASTEXITCODE
    }
    finally {
        $env:PYTHONIOENCODING = $previousPythonEncoding
        $ErrorActionPreference = $previousEap
    }

    $lines = @($output | ForEach-Object { Format-LogText "$_" })
    if ($lines.Count -gt 0) {
        # 一次性输出：逐行 Write-Host 会在末行无换行符时把下一行标题粘上来。
        Write-Host ($lines -join [Environment]::NewLine)
        Add-Content -LiteralPath $Log -Encoding utf8 -Value $lines
    }

    if ($code -ne 0 -and -not $AllowFailure) {
        throw "$Label 失败，退出码 $code。详见 $Log"
    }
    return $code
}

$results = @()
$failed = $false

foreach ($name in $pairs) {
    $input = Get-InputFolder $name
    $report = Join-Path $OutputRoot "$name/program_analysis.json.gz"
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $report) | Out-Null

    $code = Invoke-Step -Label "[$name] 1/3 静态分析" -Arguments @(
        (Join-Path $m1 'analyze_changes.py')
        '--change-set', (Join-Path $input 'change_set.json')
        '--old-jar', (Join-Path $input 'old.jar')
        '--new-jar', (Join-Path $input 'new.jar')
        '--old-classpath', (Join-Path $assets 'work/jars/okio-1.6.0.jar')
        '--new-classpath', (Join-Path $assets 'work/jars/okio-1.6.0.jar')
        '--old-hooks', (Join-Path $repo "work/harness/hooks/$($hooks[$name].old)")
        '--new-hooks', (Join-Path $repo "work/harness/hooks/$($hooks[$name].new)")
        '--depth', "$Depth"
        '--output', $report
    )
    $results += [pscustomobject]@{ Pair = $name; Step = '1/3 静态分析'; Code = $code }
    if ($code -ne 0) { $failed = $true; break }

    $code = Invoke-Step -Label "[$name] 2/3 归档比对" -Arguments @(
        (Join-Path $m1 'verify_b_evidence.py')
        '--root', $OutputRoot
        '--pair', $name
        '--mode', 'result'
        '--compare-archive'
    )
    $results += [pscustomobject]@{ Pair = $name; Step = '2/3 归档比对'; Code = $code }
    if ($code -ne 0) { $failed = $true; break }

    if (-not $SkipReview) {
        $code = Invoke-Step -Label "[$name] 3/3 锚点展开" -Arguments (@(
            (Join-Path $m1 'review_anchor.py')
            $report
        ) + $reviews[$name])
        $results += [pscustomobject]@{ Pair = $name; Step = '3/3 锚点展开'; Code = $code }
        if ($code -ne 0) { $failed = $true; break }
    }
}

# ---------- 汇总 ----------

$elapsed = (Get-Date) - $started
$summary = @(
    ''
    'summary'
    "  elapsed : $([math]::Round($elapsed.TotalSeconds, 1)) s"
    "  result  : $(if ($failed) { 'FAILED' } else { 'ALL STEPS EXIT 0' })"
) + @($results | ForEach-Object {
    '  {0,-10} {1,-16} exit {2}' -f $_.Pair, $_.Step, $_.Code
}) + @(
    "  output  : $(Format-LogText $OutputRoot)"
    "  log     : $(Format-LogText $Log)"
)

$summary | ForEach-Object { Write-Host $_ }
Add-Content -LiteralPath $Log -Encoding utf8 -Value $summary

[Console]::OutputEncoding = $previousConsoleEncoding
$env:PYTHONIOENCODING = $previousPythonEncoding

if ($failed) { exit 1 }
exit 0
