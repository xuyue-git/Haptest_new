param(
    [Parameter(Mandatory)][string]$Hdc,
    [Parameter(Mandatory)][string]$Target,
    [ValidateRange(1024,65535)][int]$Port = 8080
)
$ErrorActionPreference = 'Stop'
$pattern = '(?m)^' + [regex]::Escape($Target) + '\s+tcp:' + $Port + '\s+tcp:' + $Port + '\s+\[Reverse\]\s*$'
$tasks = (& $Hdc -t $Target fport ls | Out-String)
if ($LASTEXITCODE -ne 0 -or $tasks -match '(?i)\[fail\]|error:') { throw 'Research forwarding failed: cannot list mappings.' }
if ($tasks -notmatch $pattern) {
    $created = (& $Hdc -t $Target rport "tcp:$Port" "tcp:$Port" | Out-String)
    if ($LASTEXITCODE -ne 0 -or $created -notmatch '\bOK\b' -or $created -match '(?i)\[fail\]|error:') {
        throw "Research forwarding failed: $created"
    }
    $tasks = (& $Hdc -t $Target fport ls | Out-String)
    if ($LASTEXITCODE -ne 0 -or $tasks -notmatch $pattern) { throw 'Research forwarding failed: mapping not observed.' }
}
'RESEARCH_FORWARD_READY exact reverse mapping verified'
