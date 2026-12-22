param([string]$OutputDirectory = '', [string]$Python = 'python', [string]$Model = 'qwen3.5:2b',
      [string]$Suite = 'examples/experiment-cssom-suite.json')
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
$savedProvider = $env:HAPREPAIR_PROVIDER
$savedUrl = $env:HAPREPAIR_API_URL
$savedModel = $env:HAPREPAIR_MODEL
Push-Location $PSScriptRoot
try {
    $env:HAPREPAIR_PROVIDER = 'ollama'
    $env:HAPREPAIR_API_URL = 'http://127.0.0.1:11434/api/chat'
    $env:HAPREPAIR_MODEL = $Model
    & (Join-Path $PSScriptRoot 'Start-ResearchModel.ps1') -Model $Model
    if (-not $OutputDirectory) { $OutputDirectory = Join-Path 'out' ('experiment-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
    & $Python -m haprepair experiment --suite $Suite --out $OutputDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Experiment execution failed. Inspect saved evidence; no previous result was overwritten.' }
    Write-Output ('Report: ' + (Join-Path (Resolve-Path $OutputDirectory) 'report.html'))
} finally {
    $env:HAPREPAIR_PROVIDER = $savedProvider
    $env:HAPREPAIR_API_URL = $savedUrl
    $env:HAPREPAIR_MODEL = $savedModel
    Pop-Location
}
