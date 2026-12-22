param(
    [ValidateSet('Report','TestOriginal','TestRepaired','ReplayOriginal','ReplayRepaired','NativePhone','NativeTablet')]
    [string]$Action = 'Report',
    [ValidateSet('phone','tablet','desktop')][string]$Profile = 'phone',
    [int]$SlowMo = 80,
    [switch]$NoOpen
)
$ErrorActionPreference = 'Stop'
$taskPython = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'
$taskOldPythonPath = $env:PYTHONPATH
$taskOldUtf8 = $env:PYTHONUTF8
$taskOldEncoding = $env:PYTHONIOENCODING
Push-Location $PSScriptRoot
try {
    if (-not (Test-Path -LiteralPath $taskPython)) { throw 'Python3.11 runtime used for qualification is missing.' }
    $env:PYTHONPATH = Join-Path $PSScriptRoot '.tools\playwright-1.60'
    $env:PYTHONUTF8 = '1'
    $env:PYTHONIOENCODING = 'utf-8'
    $taskCandidate = 'out/consistency-flatnotes-repair-01-20261018/source'
    if ($Action -eq 'Report') {
        $taskReport = Join-Path $PSScriptRoot 'TESTING_FIRST_RESULTS_20261018.html'
        if (-not (Test-Path -LiteralPath $taskReport)) { throw 'Saved results entry is missing.' }
        Write-Output $taskReport
        if (-not $NoOpen) { Start-Process -FilePath $taskReport }
        return
    }
    if ($Action.StartsWith('Replay')) {
        $taskRun = if ($Action -eq 'ReplayOriginal') { 'consistency-flatnotes-baseline-v3-20261018' } else { 'consistency-flatnotes-retest-01-20261018' }
        $taskTrace = Join-Path $PSScriptRoot ('out/' + $taskRun + '/' + $Profile + '/trace.zip')
        & $taskPython -m playwright show-trace --host 127.0.0.1 --port 0 $taskTrace
        if ($LASTEXITCODE -ne 0) { throw 'Trace viewer failed; original trace remains intact.' }
        return
    }
    $taskStamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    if ($Action.StartsWith('Native')) {
        $taskDevice = if ($Action -eq 'NativePhone') { 'phone' } else { 'tablet' }
        $taskOutput = 'out/consistency-flatnotes-native-' + $taskDevice + '-visible-' + $taskStamp
        & $taskPython scripts/consistency_native_flatnotes.py --device $taskDevice --launch --source $taskCandidate --out $taskOutput
    } else {
        $taskSource = if ($Action -eq 'TestOriginal') { 'sources/testing-first-flatnotes/working' } else { $taskCandidate }
        $taskOutput = 'out/consistency-flatnotes-visible-' + $Action + '-' + $taskStamp
        & $taskPython scripts/consistency_flatnotes.py --source $taskSource --out $taskOutput --headed --slow-mo $SlowMo --keep-server
    }
    $taskExit = $LASTEXITCODE
    $taskReport = Join-Path $PSScriptRoot ($taskOutput + '/report.html')
    if (Test-Path -LiteralPath $taskReport) {
        $taskResult = Get-Content -LiteralPath ($taskOutput + '/report.json') -Raw | ConvertFrom-Json
        Write-Host ('Observed verdict: ' + $taskResult.verdict + '. CLI execution exit: ' + $taskExit)
        Write-Output $taskReport
        if (-not $NoOpen) { Start-Process -FilePath $taskReport }
    }
    if ($taskExit -ne 0) { throw 'Execution incomplete; inspect the preserved report and logs.' }
} finally {
    Pop-Location
    $env:PYTHONPATH = $taskOldPythonPath
    $env:PYTHONUTF8 = $taskOldUtf8
    $env:PYTHONIOENCODING = $taskOldEncoding
}
