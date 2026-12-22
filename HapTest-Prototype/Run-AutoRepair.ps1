param(
    [string]$Manifest = 'examples/pipeline-web.json',
    [string]$OutputDirectory = '',
    [string]$Model = 'qwen3.5:2b',
    [ValidateSet('source-and-evidence', 'source-and-diagnosis')][string]$Mode = 'source-and-diagnosis',
    [int]$Attempts = 2,
    [switch]$WriteBack
)
$ErrorActionPreference = 'Stop'
$savedProvider = $env:HAPREPAIR_PROVIDER
$savedUrl = $env:HAPREPAIR_API_URL
$savedModel = $env:HAPREPAIR_MODEL
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $PSScriptRoot
try {
    $env:HAPREPAIR_PROVIDER = 'ollama'
    $env:HAPREPAIR_API_URL = 'http://127.0.0.1:11434/api/chat'
    $env:HAPREPAIR_MODEL = $Model
    & (Join-Path $PSScriptRoot 'Start-ResearchModel.ps1') -Model $Model
    if (-not $OutputDirectory) { $OutputDirectory = Join-Path 'out' ('auto-repair-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
    $arguments = @('-m', 'haprepair', 'auto-repair', $Manifest, '--out', $OutputDirectory,
                   '--mode', $Mode, '--attempts', [string]$Attempts)
    if ($WriteBack) { $arguments += '--write-back' }
    & python @arguments
    if ($LASTEXITCODE -ne 0) { throw "Automatic repair did not pass. Inspect $OutputDirectory/report.html" }
    $status = (Get-Content -LiteralPath (Join-Path $OutputDirectory 'run.json') -Raw | ConvertFrom-Json).status
    Write-Output "Result: $status; $OutputDirectory/report.html"
} finally {
    $env:HAPREPAIR_PROVIDER = $savedProvider
    $env:HAPREPAIR_API_URL = $savedUrl
    $env:HAPREPAIR_MODEL = $savedModel
    Pop-Location
}
