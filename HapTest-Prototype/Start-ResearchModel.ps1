param([string]$Model = 'qwen3.5:2b')
$ErrorActionPreference = 'Stop'
$base = 'http://127.0.0.1:11434'
$version = $null
try { $version = Invoke-RestMethod "$base/api/version" -TimeoutSec 3 } catch { }

if (-not $version) {
    $exe = Join-Path $PSScriptRoot '.tools/ollama/v0.34.4/ollama.exe'
    if (-not (Test-Path -LiteralPath $exe)) { throw 'Local Ollama 0.34.4 is missing; see EXPERIMENT_20260928.md.' }
    New-Item -ItemType Directory -Path (Join-Path $PSScriptRoot 'out') -Force | Out-Null
    $logBase = Join-Path $PSScriptRoot ('out/ollama-serve-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    $savedParallel = $env:OLLAMA_NUM_PARALLEL
    $savedLoaded = $env:OLLAMA_MAX_LOADED_MODELS
    try {
        $env:OLLAMA_NUM_PARALLEL = '1'
        $env:OLLAMA_MAX_LOADED_MODELS = '1'
        Start-Process -FilePath $exe -ArgumentList @('serve') -WorkingDirectory (Split-Path -Parent $exe) `
            -WindowStyle Hidden -RedirectStandardOutput ($logBase + '.out.log') `
            -RedirectStandardError ($logBase + '.err.log') | Out-Null
    } finally {
        $env:OLLAMA_NUM_PARALLEL = $savedParallel
        $env:OLLAMA_MAX_LOADED_MODELS = $savedLoaded
    }
    for ($attempt = 0; $attempt -lt 30 -and -not $version; $attempt++) {
        Start-Sleep -Milliseconds 500
        try { $version = Invoke-RestMethod "$base/api/version" -TimeoutSec 3 } catch { }
    }
    if (-not $version) { throw "Ollama did not start; inspect $logBase.err.log" }
}

$models = Invoke-RestMethod "$base/api/tags" -TimeoutSec 10
$match = @($models.models | Where-Object { $_.name -eq $Model })
if ($match.Count -ne 1) { throw "Model $Model is not installed in the running Ollama service." }
if ($Model -eq 'qwen3.5:2b' -and $match[0].digest -ne '324d162be6ca5629ae4517c8710434d0bd2d665bc94dbad46e9af8fbf8a2f0df') {
    throw 'qwen3.5:2b digest differs from the recorded research model.'
}
Write-Output "Ollama $($version.version); model $Model; digest $($match[0].digest)"
