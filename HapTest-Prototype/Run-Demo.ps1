param([string]$OutputDirectory = '', [string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $PSScriptRoot
try {
    if (-not $OutputDirectory) {
        $OutputDirectory = Join-Path 'out' ('demo-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    }
    & $Python -m haprepair demo --out $OutputDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Demo failed. Inspect the error and saved evidence.' }
    Write-Output ('Report: ' + (Join-Path (Resolve-Path $OutputDirectory) 'report.html'))
} finally {
    Pop-Location
}
