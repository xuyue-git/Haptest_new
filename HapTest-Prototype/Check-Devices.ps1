param([string]$Hdc = 'C:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe')
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $output = 'out/device-check-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.json'
    python -m haprepair doctor --hdc $Hdc --out $output
    $result = Get-Content -LiteralPath $output -Raw | ConvertFrom-Json
    $result.devices | ConvertTo-Json -Depth 5
    if (-not $result.ready) { Write-Output 'Device prerequisites are incomplete; this is not a device acceptance pass.' }
} finally { Pop-Location }
