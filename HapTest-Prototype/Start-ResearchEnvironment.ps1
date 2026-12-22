param(
    [string]$Target = '127.0.0.1:5555',
    [int]$ViewerPort = 7793,
    [string]$Hvd = 'Mate 70 Pro',
    [string]$DevEcoHome = 'C:\Program Files\Huawei\DevEco Studio',
    [int]$StartupTimeoutSeconds = 600,
    [string]$Output = (Join-Path $env:LOCALAPPDATA 'HapTestResearchEnvironment')
)
$ErrorActionPreference = 'Stop'
$hdc = Join-Path $DevEcoHome 'sdk/default/openharmony/toolchains/hdc.exe'
if ($Target -notmatch '^[A-Za-z0-9_.:-]+$' -or $ViewerPort -lt 1 -or $ViewerPort -gt 65535 -or
    $StartupTimeoutSeconds -lt 1 -or $StartupTimeoutSeconds -gt 900) { throw 'Invalid target, port or startup timeout.' }
New-Item -ItemType Directory -Path $Output -Force | Out-Null
function Device-Ready {
    $targets = & $hdc list targets 2>&1
    return $LASTEXITCODE -eq 0 -and @($targets | Where-Object { $_.Trim() -eq $Target }).Count -eq 1
}
$emulatorStarted = $false
if (-not (Device-Ready)) {
    $running = @(Get-CimInstance Win32_Process -Filter "Name='Emulator.exe'")
    if (-not $running) {
        Start-Process -FilePath (Join-Path $DevEcoHome 'tools/emulator/Emulator.exe') -WindowStyle Hidden `
            -WorkingDirectory (Join-Path $DevEcoHome 'tools/emulator') `
            -ArgumentList @('-hvd',('"'+$Hvd+'"'),'-path',(Join-Path $env:LOCALAPPDATA 'Huawei/Emulator/deployed'),
                            '-imageRoot',(Join-Path $env:LOCALAPPDATA 'Huawei/Sdk')) | Out-Null
        $emulatorStarted = $true
        Write-Output "Starting research emulator: $Hvd"
    }
    $deadline = (Get-Date).AddSeconds($StartupTimeoutSeconds)
    while (-not (Device-Ready)) {
        if ((Get-Date) -ge $deadline) { throw "Device $Target did not become available within the startup timeout." }
        Start-Sleep -Seconds 1
    }
}
$base = "http://127.0.0.1:$ViewerPort"
function Viewer-Ready {
    try {
        $health = Invoke-RestMethod "$base/api/health" -TimeoutSec 2
        $version = Invoke-RestMethod "$base/api/version" -TimeoutSec 2
        return $health.success -eq $true -and $health.data -eq 'ok' -and $version.success -eq $true -and $version.data -eq '0.2.3'
    } catch { return $false }
}
$viewerStarted = $false
if (-not (Viewer-Ready)) {
    if (Get-NetTCPConnection -LocalPort $ViewerPort -State Listen -ErrorAction SilentlyContinue) {
        throw "Port $ViewerPort is occupied by a service that did not pass HapTest health/version checks."
    }
    Start-Process -FilePath 'pwsh.exe' -WindowStyle Hidden -WorkingDirectory $PSScriptRoot `
        -ArgumentList @('-NoProfile','-File',('"'+(Join-Path $PSScriptRoot 'Start-HapTestViewer.ps1')+'"'),
                        '-Port',"$ViewerPort",'-Target',$Target,'-Hdc',('"'+$hdc+'"'),
                        '-Output',('"'+(Join-Path $Output 'viewer')+'"')) `
        -RedirectStandardOutput (Join-Path $Output 'viewer.out.log') -RedirectStandardError (Join-Path $Output 'viewer.err.log') | Out-Null
    $viewerStarted = $true
    $deadline = (Get-Date).AddSeconds(30)
    while (-not (Viewer-Ready)) {
        if ((Get-Date) -ge $deadline) { throw "Viewer did not start; inspect $Output/viewer.err.log" }
        Start-Sleep -Milliseconds 500
    }
}
$record = @{ target=$Target; viewer_url=$base; emulator_started=$emulatorStarted; viewer_started=$viewerStarted;
             checked_at=(Get-Date).ToUniversalTime().ToString('o'); hdc=$hdc }
$record | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Output 'environment.json') -Encoding utf8
Write-Output 'RESEARCH_ENVIRONMENT_READY'
