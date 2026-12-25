# Run from a dedicated PowerShell process. No preview overrides or persistent credentials.
param([ValidateSet('p26-subject','p32-combined','p33-combined','p33-local')][string[]]$Profiles=@('p26-subject','p32-combined','p33-combined'),
      [switch]$ResumeMemory26,[switch]$MemoryOnly,[switch]$PreviewControl,
      [switch]$ReleaseCheck,[switch]$VerifyDefault)
$ErrorActionPreference='Stop'
$repo=(Resolve-Path -LiteralPath "$PSScriptRoot\..\..").Path
$personal=Join-Path $env:USERPROFILE 'Documents\ChatGPT\studying mermory\memory_assistant'
. "$personal\deploy\env.ps1"
$labDir=Join-Path $rt 'zhanggui'
$serverFile=Join-Path $labDir 'server.pid'
$python=Join-Path $repo '.venv\Scripts\python.exe'
if ($env:ZG_MEMORY_USERS -or $env:ZG_P32_TRIAL_RUN) { throw 'Use an isolated terminal.' }
if (@($Profiles|Select-Object -Unique).Count -ne $Profiles.Count) {throw 'Duplicate profile.'}
if ($VerifyDefault -and !$ReleaseCheck) {throw 'Default verification is for release checks only.'}
if ($ReleaseCheck) {
    if ($PreviewControl -or $ResumeMemory26) {throw 'Do not mix acceptance batches.'}
    if (!$PSBoundParameters.ContainsKey('Profiles')) {$Profiles=@('p32-combined')}
    if (@($Profiles | Where-Object { $_ -notin 'p32-combined','p33-local' }).Count) {throw 'Unsupported release profile.'}
    if ($VerifyDefault -and ($Profiles.Count -ne 1 -or $Profiles[0] -ne 'p32-combined')) {throw 'Expected P32 default.'}
} elseif ($Profiles -contains 'p33-local') {throw 'Use -ReleaseCheck for p33-local.'}
elseif (!(Test-Path -LiteralPath "$repo\outputs\retrieval_eval\p33_acceptance\continuation.json")) {throw 'Complete formal comparison first.'}
if (!$IsWindows -or $PSVersionTable.PSVersion.Major -lt 7) {throw 'Use PowerShell 7 on the test machine.'}

function Get-ZhangguiTestHash([string]$value) {
    [Convert]::ToHexString([System.Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($value))).ToLowerInvariant()
}

function Stop-ZhangguiTrialStack {
    # No control panel is launched here. Never stop any unrelated panel or recycled PID.
    . "$personal\deploy\stop.ps1" -AppOnly
    Stop-MemoryService 'engine' 'deploy/engine.py' 8888
    if (!(Test-Path -LiteralPath $serverFile)) {return}
    $launcher=[int](Get-Content -LiteralPath $serverFile)
    $instance=Get-CimInstance Win32_Process -Filter "ProcessId=$launcher"
    if ($instance) {
        if (($instance.CommandLine -notlike '*deploy/memory/server.py*') -or
            ($instance.CommandLine -notlike "*$repo*")) {throw 'Server launcher changed.'}
        $workers=@(Get-CimInstance Win32_Process -Filter "ParentProcessId=$launcher" |
            Where-Object {$_.CommandLine -like '*deploy/memory/server.py*'})
        if ($workers.Count -gt 1) {throw 'Unexpected worker count.'}
        $targetProcess=if($workers.Count){$workers[0].ProcessId}else{$launcher}
        Set-Content -LiteralPath "$labDir\stop" -Value $targetProcess -Encoding ascii
        Wait-Process -Id $launcher -Timeout 75 -ErrorAction SilentlyContinue
        if (Get-Process -Id $launcher -ErrorAction SilentlyContinue) {throw 'Query service still running.'}
    }
    if ([int](Get-Content -LiteralPath $serverFile) -ne $launcher) {throw 'Stale stop file.'}
    Remove-Item -LiteralPath $serverFile
}

Push-Location -LiteralPath $repo
try {
    $env:BGE_M3_DEVICE='cuda:0'
    $env:RERANKER_DEVICE='cuda:0'
    $env:BGE_M3_USE_FP16='true'
    $env:RERANKER_USE_FP16='true'
    $env:RERANKER_BATCH_SIZE='2'
    $env:ANSWER_LLM_TEMPERATURE='0'
    $env:INTENT_LLM_TEMPERATURE='0'
    if($PreviewControl -and ($MemoryOnly -or $ResumeMemory26)){throw 'Run the preview control separately.'}
    if($PreviewControl){$Profiles=@('p26-subject')}
    foreach($armName in $Profiles){
        foreach($file in @($serverFile,"$rt\app.pid","$rt\engine.pid")){
            if(Test-Path -LiteralPath $file){throw 'Managed services already present.'}
        }
        if(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object {$_.LocalPort -in 8000,8001,8888,9999}){
            throw 'Existing service, aborting.'
        }
        $batch=[guid]::NewGuid().ToString('N')
        if($PreviewControl){
            $env:ZG_P32_TRIAL_RUN=$batch
            $env:RAG_QUERY_PROFILE='p26-subject'
            Write-Host '[P33] starting isolated preview control'
            try {
                & "$PSScriptRoot\start.ps1" -P32Preview -NoPanel
                $env:PYTHONPATH=$repo
                & $python -u -m kb.eval.manual_audit.phase33_control
                if ($LASTEXITCODE -ne 0){throw 'Preview control incomplete.'}
            } finally {
                $env:ZG_P32_TRIAL_RUN=$null
                $env:RAG_QUERY_PROFILE=$null
                if(Test-Path -LiteralPath $serverFile) { Stop-ZhangguiTrialStack }
                Write-Host '[P33] stopped isolated preview control'
            }
            continue
        }
        $manual=[Convert]::ToHexString([System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
        $memory=[Convert]::ToHexString([System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)).ToLowerInvariant()
        $mapping=@{}
        $mapping[(Get-ZhangguiTestHash $manual)]="accept_$batch/manual"
        $mapping[(Get-ZhangguiTestHash $memory)]="accept_$batch/memory"
        $env:ZG_MEMORY_USERS=$mapping | ConvertTo-Json -Compress
        $env:RAG_QUERY_PROFILE=if ($VerifyDefault) {$null} else {$armName}
        $env:ZG_ACCEPT_MEMORY_ONLY=if ($MemoryOnly -or ($ResumeMemory26 -and $armName -eq 'p26-subject')) {'1'} else {'0'}
        $env:ZG_MEMORY_LOCAL_OWNER='0'
        Write-Host "[P33] starting $armName"
        try {
            if ($VerifyDefault) {
                $startup = & "$PSScriptRoot\start.ps1" -NoPanel 6>&1 | ForEach-Object { $_.ToString() }
                if ($startup -notcontains 'Query profile: p32-combined (default)' -or
                    $startup -notcontains 'P32 manual_first: enabled') {throw 'Default not confirmed.'}
                Write-Host '[P34] verified startup default'
                $env:RAG_QUERY_PROFILE=$armName
            } else {
                & "$PSScriptRoot\start.ps1" -NoPanel
            }
            $env:PYTHONPATH=$repo
            $env:ZG_ACCEPT_MANUAL=$manual
            $env:ZG_ACCEPT_MEMORY=$memory
            $env:ZG_ACCEPT_RUN=$batch
            if ($ReleaseCheck) {
                $env:ZG_VERIFY_DEFAULT=if ($VerifyDefault) {'1'} else {'0'}
                $env:ZG_P32_MANUAL_FIRST=$env:ZG_VERIFY_DEFAULT
                & $python -u -m kb.eval.manual_audit.phase34_release
            } else {
                & $python -u -m kb.eval.manual_audit.phase33_live
            }
            if ($LASTEXITCODE -ne 0) {throw 'Incomplete HTTP acceptance.'}
        } finally {
            $env:ZG_ACCEPT_MANUAL=$null
            $env:ZG_ACCEPT_MEMORY=$null
            $env:ZG_ACCEPT_RUN=$null
            $env:ZG_VERIFY_DEFAULT=$null
            $env:ZG_P32_MANUAL_FIRST=$null
            $env:ZG_MEMORY_USERS=$null
            $env:RAG_QUERY_PROFILE=$null
            if(Test-Path -LiteralPath $serverFile) { Stop-ZhangguiTrialStack }
            Write-Host "[P33] stopped $armName"
        }
    }
} finally { Pop-Location }
