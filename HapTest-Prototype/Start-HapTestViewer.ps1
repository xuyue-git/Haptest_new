param([int]$Port = 7789, [string]$Target = '',
      [string]$Hdc = 'C:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe',
      [string]$Output = (Join-Path $env:LOCALAPPDATA 'HapTestViewer'))
$ErrorActionPreference = 'Stop'
$viewer = Join-Path $PSScriptRoot 'scripts/start-haptest-viewer.js'
if (-not (Test-Path -LiteralPath (Join-Path $PSScriptRoot '.tools/haptest/node_modules/haptest'))) { throw 'Local HapTest is missing. See DEVICE_PIPELINE.md.' }
if (-not (Test-Path -LiteralPath $Hdc)) { throw 'Pass -Hdc with the installed HDC executable.' }
$Output = [IO.Path]::GetFullPath($Output)
if ($Output -match '[^\x20-\x7e]') { throw 'HapTest 0.2.3 requires an ASCII output path on Windows.' }
$savedPath = $env:PATH
Push-Location $PSScriptRoot
try {
    $env:PATH = (Split-Path -Parent $Hdc) + [IO.Path]::PathSeparator + $savedPath
    if ($Target) {
        $agent = & $Hdc -t $Target shell ls /data/local/tmp/agent.so 2>&1
        if ($agent -match 'No such file') {
            $arch = & $Hdc -t $Target shell file /system/bin/uitest
            $agentName = if ($arch -match 'x86-64') { 'uitest_agent_v1.0.8.x86_64_so' } else { 'uitest_agent_v1.0.8.so' }
            $agentPath = Join-Path $PSScriptRoot ".tools/haptest/node_modules/haptest/res/uitest/$agentName"
            if (-not (Test-Path -LiteralPath $agentPath)) { throw 'HapTest UI agent is missing locally.' }
            New-Item -ItemType Directory -Path $Output -Force | Out-Null
            $stagedAgent = Join-Path $Output $agentName
            Copy-Item -LiteralPath $agentPath -Destination $stagedAgent -Force
            $send = & $Hdc -t $Target file send $stagedAgent /data/local/tmp/agent.so 2>&1
            $sendExit = $LASTEXITCODE
            if ($sendExit -ne 0 -or ($send | Out-String) -match '(?i)\[fail\]|error opening file|no such file') {
                throw 'Unable to install HapTest UI agent.'
            }
            $installed = & $Hdc -t $Target shell ls /data/local/tmp/agent.so 2>&1
            if ($LASTEXITCODE -ne 0 -or $installed -match 'No such file') { throw 'HapTest UI agent was not found on device.' }
        }
    }
    & node $viewer $Output "$Port" $Target
    if ($LASTEXITCODE -ne 0) { throw 'HapTest viewer exited with an error.' }
} finally {
    $env:PATH = $savedPath
    Pop-Location
}
