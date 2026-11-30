#Requires -Version 7.0
[CmdletBinding()]
param([string] $AssetsRoot = $env:RECOVERY_ASSETS)

$ErrorActionPreference = 'Stop'
if (-not $AssetsRoot) { $AssetsRoot = Join-Path (Split-Path -Parent $PSScriptRoot) '.assets' }
$assets = (Resolve-Path -LiteralPath $AssetsRoot).ProviderPath
$dependencies = Import-Csv -LiteralPath (Join-Path $PSScriptRoot 'dependency-lock.csv')
$issues = foreach ($dependency in $dependencies) {
    $path = Join-Path $assets $dependency.path
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        "Missing: $path"
    } elseif ((Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $dependency.sha256) {
        "SHA-256 mismatch: $path"
    }
}
if ($issues) { throw ($issues -join [Environment]::NewLine) }
"Verified $($dependencies.Count) JARs against the baseline."
