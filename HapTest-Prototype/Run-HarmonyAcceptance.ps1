param(
    [string]$OutputDirectory = '',
    [string]$Model = 'qwen3.5:2b',
    [int]$Attempts = 2,
    [switch]$PrepareOnly
)
$ErrorActionPreference = 'Stop'
$env:PYTHONIOENCODING = 'utf-8'
Push-Location $PSScriptRoot
try {
    if (-not $OutputDirectory) {
        $OutputDirectory = Join-Path $env:LOCALAPPDATA ('HapTestRuns/harmony-acceptance-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
    }
    $prepare = @'
import json,sys
from pathlib import Path
from haprepair.pipeline import copy_source,tree_hashes,IGNORED_SOURCE_NAMES
from haprepair.evidence import write_json
from haprepair.repair import digest
template=Path(sys.argv[1]).resolve()
config=json.loads(template.read_text(encoding='utf-8'))
original=(template.parent/config['source']).resolve()
output=Path(sys.argv[2]).resolve()
output.mkdir(parents=True,exist_ok=False)
case=output/'case'
copy_source(original,case)
name='src/main/resources/static/css/harmony.css'
css=case/name
before=css.read_bytes()
fault=b'\n.screen { width: 500px; }\n'
if b'.screen {' in before: raise ValueError('Acceptance requires the recorded unmodified research CSS')
css.write_bytes(before+fault)
write_json(output/'setup.json',{'kind':'controlled-width-injection','original_source':str(original),
    'original_source_hashes':tree_hashes(original,IGNORED_SOURCE_NAMES),'original_css_sha256':digest(before),
    'injected_css_sha256':digest(css.read_bytes()),'fault':fault.decode(),
    'note':'One app, one injected rule, two WebView widths on ONE emulator. Not an efficacy benchmark.'})
config.update(source=str(case),verification_files=config['files'],files=[name],editable_files=[name],source_ranges={},
    scenario='controlled-screen-width-two-native-widths',state_token='isolated-width-acceptance-v1',model_timeout_seconds=600)
write_json(output/'manifest.json',config)
print(json.dumps({'manifest':str(output/'manifest.json'),'run':str(output/'repair'),'setup':str(output/'setup.json')}))
'@
    $prepared = & python -c $prepare 'examples/pipeline-harmony-two-widths.json' $OutputDirectory
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create isolated acceptance case.' }
    $paths = $prepared | ConvertFrom-Json
    Write-Output "CONTROLLED_WIDTH_CASE_READY: $($paths.manifest)"
    try {
        if (-not $PrepareOnly) {
            & (Join-Path $PSScriptRoot 'Start-ResearchModel.ps1') -Model $Model
            $identity = @{
                provider='ollama'; requested_model=$Model; recorded_at=(Get-Date).ToUniversalTime().ToString('o')
                ollama=(Invoke-RestMethod 'http://127.0.0.1:11434/api/version' -TimeoutSec 5)
                local_model=@((Invoke-RestMethod 'http://127.0.0.1:11434/api/tags' -TimeoutSec 5).models | Where-Object { $_.name -eq $Model })[0]
            }
            $identity | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path (Split-Path -Parent $paths.setup) 'model-identity.json') -Encoding utf8
            & (Join-Path $PSScriptRoot 'Run-HarmonyRepair.ps1') -Manifest $paths.manifest `
                -OutputDirectory $paths.run -Model $Model -Attempts $Attempts -WriteBack
        }
    } finally {
        $verify = @'
import json,sys
from pathlib import Path
from haprepair.pipeline import tree_hashes,IGNORED_SOURCE_NAMES
from haprepair.evidence import write_json
setup=Path(sys.argv[1]);record=json.loads(setup.read_text(encoding='utf-8'))
unchanged=tree_hashes(Path(record['original_source']),IGNORED_SOURCE_NAMES)==record['original_source_hashes']
write_json(setup.parent/'original-source-check.json',{'unchanged':unchanged})
if not unchanged: raise SystemExit('Original research source changed during acceptance')
print('ORIGINAL_RESEARCH_SOURCE_UNCHANGED')
'@
        & python -c $verify $paths.setup
        if ($LASTEXITCODE -ne 0) { throw 'Original research source integrity check failed.' }
    }
} finally { Pop-Location }
