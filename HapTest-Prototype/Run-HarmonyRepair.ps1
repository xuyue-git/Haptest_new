param(
    [string]$Manifest = 'examples/pipeline-harmony-two-widths.json',
    [string]$OutputDirectory = '',
    [string]$Model = 'qwen3.5:2b',
    [int]$Attempts = 2,
    [switch]$WriteBack
)
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $config = Get-Content -LiteralPath $Manifest -Raw | ConvertFrom-Json
    $target = @($config.targets | Where-Object { $_.platform -eq 'harmony' })[0]
    if (-not $target) { throw 'The manifest needs a Harmony target.' }
    & (Join-Path $PSScriptRoot 'Start-ResearchEnvironment.ps1') -Target $target.target -ViewerPort ([uri]$target.viewer_url).Port
    & (Join-Path $PSScriptRoot 'Run-AutoRepair.ps1') -Manifest $Manifest -OutputDirectory $OutputDirectory -Model $Model -Attempts $Attempts -WriteBack:$WriteBack
} finally { Pop-Location }
