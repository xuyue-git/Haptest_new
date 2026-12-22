param(
    [ValidateSet('Build','Install')][string]$Action,
    [string]$Source,
    [string]$Artifact,
    [string]$ExpectedSha256,
    [string]$Target = 'emulator-5556',
    [switch]$ClearResearchData
)
$ErrorActionPreference = 'Stop'
$sdkPath = "$env:USERPROFILE\HapTestAndroidSdk"
$researchBundle = 'com.caloriebuddies.androidresearch'
$adbPath = Join-Path $sdkPath 'platform-tools/adb.exe'
if ($Action -eq 'Install') {
    if ($ExpectedSha256 -notmatch '^[a-fA-F0-9]{64}$' -or
        (Get-FileHash -LiteralPath $Artifact -Algorithm SHA256).Hash -ne $ExpectedSha256) {
        throw 'Research APK hash does not match the recorded artifact.'
    }
    $badging = & (Join-Path $sdkPath 'build-tools/36.0.0/aapt2.exe') dump badging $Artifact 2>&1
    $packagePattern = "package: name='" + [regex]::Escape($researchBundle) + "'"
    if ($LASTEXITCODE -ne 0 -or ($badging | Out-String) -notmatch $packagePattern) {
        throw 'Only the disposable Android research package may be installed.'
    }
    & $adbPath -s $Target install -r $Artifact
    if ($LASTEXITCODE -ne 0) { throw 'Research APK installation failed.' }
    & $adbPath -s $Target shell am force-stop $researchBundle
    if ($LASTEXITCODE -ne 0) { throw 'Research package force-stop failed.' }
    if ($ClearResearchData) {
        & $adbPath -s $Target shell pm clear $researchBundle
        if ($LASTEXITCODE -ne 0) { throw 'Research package data reset failed.' }
    }
    & $adbPath -s $Target reverse tcp:8080 tcp:8080
    if ($LASTEXITCODE -ne 0) { throw 'Research backend forwarding failed.' }
    & $adbPath -s $Target shell am start -n "$researchBundle/com.ooproject.MainActivity"
    if ($LASTEXITCODE -ne 0) { throw 'Research activity start failed.' }
    Write-Output 'RESEARCH_APK_INSTALLED'
    exit 0
}
if (-not $Source) { throw 'An isolated Android research source is required.' }
$sourcePath = [IO.Path]::GetFullPath($Source)
if ($sourcePath -match '[^\x20-\x7e]') { throw 'Android research build source must use an ASCII path.' }
$buildScript = Join-Path $sourcePath 'app/build.gradle.kts'
if ((Get-Content -LiteralPath $buildScript -Raw) -notmatch 'applicationId\s*=\s*"com\.caloriebuddies\.androidresearch"') {
    throw 'Only the disposable Android research application may be built.'
}
$env:JAVA_HOME = "$env:USERPROFILE\.jdks\ms-17.0.19"
$gradlePath = Join-Path $sdkPath 'gradle/gradle-8.13/bin/gradle.bat'
& $gradlePath -p $sourcePath --no-daemon --max-workers=1 '-Dorg.gradle.jvmargs=-Xmx512m -Dfile.encoding=UTF-8' '-Dhttp.proxyHost=127.0.0.1' '-Dhttp.proxyPort=7900' '-Dhttps.proxyHost=127.0.0.1' '-Dhttps.proxyPort=7900' :app:assembleDebug
if ($LASTEXITCODE -ne 0) { throw 'Research APK build failed.' }
$apkPath = Join-Path $sourcePath 'app/build/outputs/apk/debug/app-debug.apk'
$record = @{ artifact=$apkPath; sha256=(Get-FileHash -LiteralPath $apkPath -Algorithm SHA256).Hash.ToLower();
             source=$sourcePath; java_home=$env:JAVA_HOME; gradle='8.13'; gradle_heap_mb=512; max_workers=1; sdk=$sdkPath; bundle=$researchBundle;
             created_at=(Get-Date).ToUniversalTime().ToString('o'); scope='Isolated debug research APK; not a production release.' }
$record | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $sourcePath 'research-artifact.json') -Encoding utf8
Write-Output 'RESEARCH_APK_BUILT'
Write-Output $apkPath
