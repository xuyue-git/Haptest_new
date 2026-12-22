param(
    [ValidateSet('Build','Install')][string]$Action,
    [string]$Source = "$env:USERPROFILE\DevEcoStudioProjects\HapTestCalorieFunctionalApi20",
    [ValidateSet('portrait','landscape')][string]$Orientation = 'portrait',
    [ValidateRange(50,100)][int]$WebWidthPercent = 100,
    [string]$Output,
    [string]$Artifact,
    [string]$ExpectedSha256,
    [string]$Hdc = 'C:\Program Files\Huawei\DevEco Studio\sdk\default\openharmony\toolchains\hdc.exe',
    [string]$Target = '127.0.0.1:5555'
)
$ErrorActionPreference = 'Stop'
if ($Action -eq 'Install') {
    if ($ExpectedSha256 -notmatch '^[a-fA-F0-9]{64}$' -or
        (Get-FileHash -LiteralPath $Artifact -Algorithm SHA256).Hash -ne $ExpectedSha256) {
        throw 'Research HAP hash does not match the recorded artifact.'
    }
    $result = & $Hdc -t $Target install -r $Artifact 2>&1
    if ($LASTEXITCODE -ne 0 -or ($result | Out-String) -notmatch 'successfully') { throw "Research HAP installation failed: $result" }
    Write-Output 'RESEARCH_HAP_INSTALLED'
    exit 0
}
if (-not $Output -or (Test-Path -LiteralPath $Output)) { throw 'Choose a new ASCII output directory.' }
$Output = [IO.Path]::GetFullPath($Output)
if ($Output -match '[^\x20-\x7e]') { throw 'HAP build output must use an ASCII path.' }
New-Item -ItemType Directory -Path $Output -Force | Out-Null
$Output = & python -c 'import sys; from pathlib import Path; print(Path(sys.argv[1]).resolve())' $Output
if ($LASTEXITCODE -ne 0) { throw 'Cannot resolve the physical build directory.' }
$work = Join-Path $Output 'work'
New-Item -ItemType Directory -Path $work -Force | Out-Null
foreach ($name in @('AppScope','entry','hvigor','build-profile.json5','hvigorfile.ts','oh-package.json5','Build-Harmony.ps1')) {
    $inputPath = Join-Path $Source $name
    if (Test-Path -LiteralPath $inputPath -PathType Container) {
        & python -c 'import sys; from pathlib import Path; from haprepair.pipeline import copy_source; copy_source(Path(sys.argv[1]),Path(sys.argv[2]))' $inputPath (Join-Path $work $name)
        if ($LASTEXITCODE -ne 0) { throw 'Research HAP source copy failed.' }
    } else { Copy-Item -LiteralPath $inputPath -Destination (Join-Path $work $name) }
}
$modulePath = Join-Path $work 'entry/src/main/module.json5'
$module = Get-Content -LiteralPath $modulePath -Raw | ConvertFrom-Json
$module.module.abilities[0].orientation = $Orientation
$module | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $modulePath -Encoding utf8
if ($WebWidthPercent -ne 100) {
    $indexPath = Join-Path $work 'entry/src/main/ets/pages/Index.ets'
    $index = (Get-Content -LiteralPath $indexPath -Raw).Replace("`r`n","`n")
    $needle = "        .width('100%')`n        .height('100%')`n      if (this.failed)"
    if (($index.Split($needle)).Count -ne 2) { throw 'Expected one research Web component.' }
    $index.Replace($needle,"        .width('$WebWidthPercent%')`n        .height('100%')`n      if (this.failed)") | Set-Content -LiteralPath $indexPath -Encoding utf8
}
& pwsh.exe -NoProfile -File (Join-Path $work 'Build-Harmony.ps1')
if ($LASTEXITCODE -ne 0) { throw 'Research HAP build failed.' }
$artifactPath = Join-Path $Output ($Orientation + '-' + $WebWidthPercent + '.hap')
Copy-Item -LiteralPath (Join-Path $work 'entry/build/default/outputs/default/entry-default-unsigned.hap') -Destination $artifactPath
$record = @{ artifact=$artifactPath; sha256=(Get-FileHash -LiteralPath $artifactPath -Algorithm SHA256).Hash.ToLower();
             orientation=$Orientation; web_width_percent=$WebWidthPercent; source=$Source; build_source=$work; created_at=(Get-Date).ToUniversalTime().ToString('o');
             scope='Research wrapper configuration; not a distinct device or injected application defect.' }
$record | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $Output 'artifact.json') -Encoding utf8
Write-Output $artifactPath
