param([string]$Output = ('out/pipeline-demo-' + (Get-Date -Format 'yyyyMMdd-HHmmss')))
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    python -X utf8 scripts/pipeline_demo.py --out $Output
    if ($LASTEXITCODE -ne 0) { throw 'Pipeline demonstration failed; inspect saved report.' }
} finally { Pop-Location }
