param(
    [ValidateSet('Build','Start','Stop')][string]$Action = 'Build',
    [string]$Source = '.', [string]$Artifact = '',
    [string]$Runtime = (Join-Path $env:LOCALAPPDATA 'HapTestResearchBackend'),
    [string]$JavaHome = 'C:\Program Files\Huawei\DevEco Studio\jbr',
    [ValidateRange(1024,65535)][int]$Port = 8080
)
$ErrorActionPreference = 'Stop'
$Source = [IO.Path]::GetFullPath($Source)
$Runtime = [IO.Path]::GetFullPath($Runtime)
$java = Join-Path $JavaHome 'bin/java.exe'
if ($Action -eq 'Build') {
    if (-not (Test-Path -LiteralPath (Join-Path $Source 'pom.xml'))) { throw 'Backend pom.xml missing.' }
    $env:JAVA_HOME = $JavaHome
    $env:MAVEN_OPTS = '-Xms64m -Xmx512m'
    Push-Location $Source
    try {
        & (Join-Path $Source 'mvnw.cmd') -o -DskipTests package
        if ($LASTEXITCODE -ne 0) { throw 'Backend Maven build failed.' }
    } finally { Pop-Location }
    exit 0
}

New-Item -ItemType Directory -Path $Runtime -Force | Out-Null
$marker = Join-Path $Runtime 'process.json'
if (Test-Path -LiteralPath $marker) {
    $saved = Get-Content -LiteralPath $marker -Raw -Encoding UTF8 | ConvertFrom-Json
    if ((-not ($saved.pid -is [int]) -and -not ($saved.pid -is [long])) -or
        $saved.pid -le 0 -or $saved.pid -gt [int]::MaxValue) { throw 'Process ownership mismatch: invalid saved PID.' }
    $existing = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $saved.pid)
    if ($existing) {
        try { $savedCreated = ([datetime]$saved.created_at).ToUniversalTime().Ticks }
        catch { throw 'Process ownership mismatch: invalid saved creation time.' }
        if ($existing.CreationDate.ToUniversalTime().Ticks -ne $savedCreated -or $existing.ExecutablePath -ne $saved.executable -or
            -not $saved.artifact -or $existing.CommandLine.IndexOf($saved.artifact, [StringComparison]::OrdinalIgnoreCase) -lt 0) {
            throw 'Process ownership mismatch: refusing to stop a different process.'
        }
        Stop-Process -Id $saved.pid
        Wait-Process -Id $saved.pid -Timeout 10 -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $marker
}
if ($Action -eq 'Stop') { 'Research backend stopped.'; exit 0 }

# An occupied port without our process identity must never trigger a kill.
$probe = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
try { $probe.Start() } catch { throw 'Backend port is occupied by an unmanaged process.' }
finally { $probe.Stop() }
$Artifact = [IO.Path]::GetFullPath($Artifact)
$index = Join-Path $Source 'src/main/resources/static/index.html'
if (-not (Test-Path -LiteralPath $Artifact) -or -not (Test-Path -LiteralPath $index)) {
    throw 'Backend artifact or source index.html missing.'
}
if ($Runtime -match '[^\x20-\x7e]') { throw 'Java research runtime needs an ASCII path on Windows.' }
# The Windows Java launcher lost non-ASCII absolute JAR arguments in this environment.
$sourceArtifact = $Artifact
$Artifact = Join-Path $Runtime 'backend.jar'
$builtHash = (Get-FileHash -LiteralPath $sourceArtifact -Algorithm SHA256).Hash
if ($sourceArtifact -ne $Artifact) { Copy-Item -LiteralPath $sourceArtifact -Destination $Artifact -Force }
if ((Get-FileHash -LiteralPath $Artifact -Algorithm SHA256).Hash -ne $builtHash) { throw 'Staged backend does not match the fresh build.' }
$stamp = Get-Date -Format 'yyyyMMdd-HHmmssfff'
$outLog = Join-Path $Runtime ("server-$stamp.out.log")
$errLog = Join-Path $Runtime ("server-$stamp.err.log")
$child = Start-Process -FilePath $java -ArgumentList @('-Xms64m','-Xmx512m','-jar',('"' + $Artifact + '"'),("--server.port=$Port")) `
    -WorkingDirectory $Runtime -WindowStyle Hidden -RedirectStandardOutput $outLog -RedirectStandardError $errLog -PassThru
try {
    $deadline = (Get-Date).AddSeconds(45)
    $healthy = $false
    while ((Get-Date) -lt $deadline) {
        $child.Refresh()
        if ($child.HasExited) { throw "Backend exited before readiness; see $errLog" }
        try { $healthy = (Invoke-WebRequest "http://127.0.0.1:$Port/api/health" -UseBasicParsing -TimeoutSec 2).Content.Trim() -eq 'ok' }
        catch { $healthy = $false }
        if ($healthy) { break }
        Start-Sleep -Milliseconds 500
    }
    if (-not $healthy) { throw "Backend health timed out; see $outLog" }
    $served = Join-Path $Runtime 'served-index.html'
    Invoke-WebRequest "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 5 -OutFile $served
    $sourceHash = (Get-FileHash -LiteralPath $index -Algorithm SHA256).Hash
    if ((Get-FileHash -LiteralPath $served -Algorithm SHA256).Hash -ne $sourceHash) { throw 'Served page does not match built source.' }
    $owner = Get-NetTCPConnection -LocalPort $Port -State Listen
    if ($child.Id -notin $owner.OwningProcess) { throw 'Backend listener ownership mismatch.' }
    $identity = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $child.Id)
    [ordered]@{pid=$child.Id; created_at=$identity.CreationDate.ToUniversalTime().ToString('o');
        executable=$identity.ExecutablePath; artifact=$Artifact; source_artifact=$sourceArtifact; artifact_sha256=$builtHash;
        page_sha256=$sourceHash; port=$Port; stdout=$outLog; stderr=$errLog} |
        ConvertTo-Json | Set-Content -LiteralPath $marker -Encoding UTF8
    'RESEARCH_BACKEND_READY page matches source'
} catch {
    $child.Refresh()
    if (-not $child.HasExited) { $child.Kill(); $child.WaitForExit() }
    throw
}
