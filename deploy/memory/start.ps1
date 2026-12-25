param([switch]$NoPanel, [switch]$InferenceOnly, [switch]$GpuAcceptance, [switch]$GpuCapacity,
      [switch]$P26Preview, [switch]$FreshValidation, [switch]$CustomerTrial,
      [switch]$CustomerValidation, [switch]$PairsV2, [switch]$P27Preview, [switch]$P27Check,
      [switch]$P28Check, [switch]$P32Preview)
$ErrorActionPreference='Stop'
if ($P32Preview -and ($InferenceOnly -or $env:ZG_MEMORY_USERS -or $CustomerTrial -or
        $PairsV2 -or $GpuAcceptance -or $GpuCapacity -or $P27Check -or $P28Check -or
        ($env:RAG_QUERY_PROFILE -and $env:RAG_QUERY_PROFILE -cnotin @('p26-subject','p32-combined')))) {
    throw 'P32 preview requires the P26 or P32 single-owner service, separately from other tests.'
}
if ($P28Check -and (!$P27Preview -or $P27Check -or $GpuAcceptance -or $GpuCapacity -or
        $CustomerTrial -or $PairsV2 -or ($env:RAG_QUERY_PROFILE -and $env:RAG_QUERY_PROFILE -cne 'p26-subject'))) {
    throw 'Use -P28Check with -P27Preview and the standard P26 profile, separately from other trials.'
}
if ($P27Check -and (!$P27Preview -or $GpuAcceptance -or $GpuCapacity -or $CustomerTrial -or $PairsV2)) {
    throw 'Use -P27Check with -P27Preview separately from other trials.'
}
if ($P27Preview -and ($InferenceOnly -or $env:ZG_MEMORY_USERS)) {
    throw 'P27 preview requires the full local single-owner service.'
}
if ($PairsV2 -and ($CustomerTrial -or $InferenceOnly -or $GpuAcceptance -or $GpuCapacity)) {
    throw 'Use -PairsV2 with the full stack separately from other trials.'
}
if ($CustomerValidation -and !$CustomerTrial) { throw 'Use -CustomerValidation with -CustomerTrial.' }
if ($CustomerTrial -and ($InferenceOnly -or $GpuAcceptance -or $GpuCapacity)) {
    throw 'Use -CustomerTrial with the full stack separately from other GPU checks.'
}
if ($FreshValidation -and !$GpuCapacity) { throw 'Use -FreshValidation with -GpuCapacity.' }
if ($GpuCapacity -and ($InferenceOnly -or $GpuAcceptance)) {
    throw 'Use -GpuCapacity only with the full stack, separately from -GpuAcceptance.'
}
$old=(Resolve-Path "$PSScriptRoot\..\..").Path
$personal=Join-Path $env:USERPROFILE 'Documents\ChatGPT\studying mermory\memory_assistant'
. "$personal\deploy\env.ps1"
$lab=Join-Path $rt 'zhanggui'
[IO.Directory]::CreateDirectory($lab) | Out-Null
foreach ($port in @(8000,8001,8888)) {
    if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
        throw "Port $port occupied. Stop the previous mode first."
    }
}
if (!$InferenceOnly) {
    if (Test-Path -LiteralPath "$old\.local\recovery\active.json") {
        & "$old\deploy\recovery\connect.ps1"
    }
    & "$old\.venv\Scripts\python.exe" "$PSScriptRoot\check_server.py" --query-only
    if ($LASTEXITCODE -ne 0) {throw 'Check server availability and current public IP before starting customer memory.'}
}
$env:ZG_TEI_SECRET=([guid]::NewGuid().ToString('N')+[guid]::NewGuid().ToString('N'))
$env:PYTHONPATH=$old
$env:ZG_VALIDATE_FRESH=if ($FreshValidation) { '1' } else { '0' }
if (!$env:ZG_MEMORY_USERS) { $env:ZG_MEMORY_LOCAL_OWNER='1' }
if ($InferenceOnly) { $env:ZG_MEMORY_ENABLED='0' } else { $env:ZG_MEMORY_ENABLED='1' }
if ($P26Preview -and !$InferenceOnly -and !$env:ZG_MEMORY_USERS) {
    $env:ZG_P26_PREVIEW='1'
} else { $env:ZG_P26_PREVIEW='0' }
$env:ZG_P27_PREVIEW=if ($P27Preview) { '1' } else { '0' }
$env:ZG_P32_PREVIEW=if ($P32Preview) { '1' } else { '0' }
$serverArgs=@('-u','deploy/memory/server.py')
if ($P28Check) { $serverArgs+='--p28-check' }
if ($P27Check) { $serverArgs+='--p27-check' }
if ($GpuAcceptance) { $serverArgs+='--gpu-acceptance' }
if ($GpuCapacity) { $serverArgs+='--gpu-capacity' }
if ($CustomerTrial) { $serverArgs+='--customer-trial' }
if ($PairsV2) { $serverArgs+='--pairs-v2' }
if ($CustomerValidation) { $serverArgs+='--validate-customer' }
# Scope the default to Zhanggui. Keep the caller's profile for offline tests and the other services.
$previousQueryProfile = $env:RAG_QUERY_PROFILE
$previousManualFirst = $env:ZG_P32_MANUAL_FIRST
$legacyTrial = $P28Check -or $P27Check -or $PairsV2 -or $CustomerTrial -or $GpuAcceptance -or $GpuCapacity
$startupProfile = if ($legacyTrial) { 'p26-subject' } else { 'p32-combined' }
$manualFirst = !$previousQueryProfile -and !$legacyTrial -and !$InferenceOnly
try {
    if (!$env:RAG_QUERY_PROFILE) { $env:RAG_QUERY_PROFILE = $startupProfile }
    $env:ZG_P32_MANUAL_FIRST = if ($manualFirst) { '1' } else { '0' }
    $proc=Start-Process -FilePath "$old\.venv\Scripts\python.exe" -WorkingDirectory $old -ArgumentList $serverArgs -WindowStyle Hidden -RedirectStandardOutput "$lab\server.out" -RedirectStandardError "$lab\server.err" -PassThru
} finally {
    $env:RAG_QUERY_PROFILE = $previousQueryProfile
    $env:ZG_P32_MANUAL_FIRST = $previousManualFirst
}
$proc.Id | Set-Content "$lab\server.pid" -Encoding ascii
$auth=[Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes("hindsight:"+$env:ZG_TEI_SECRET))
$headers=@{Authorization="Basic $auth"}
$base='http://127.0.0.1:8000/internal'
$ready=$false
for($i=0;$i -lt 60;$i++){
    if ($proc.HasExited){throw "Zhanggui exited. Check server.err"}
    try{
        $info=Invoke-RestMethod "$base/embedding/info" -Headers $headers -TimeoutSec 2
        if($info.dimension -eq 1024){$ready=$true; break}
    } catch {}
    Start-Sleep -Seconds 1
}
if(!$ready){throw 'Inference endpoint not ready'}
Write-Host 'Loading BGE-M3 and reranker on the GPU...'
$dense=Invoke-RestMethod "$base/embedding/embed" -Headers $headers -Method Post -ContentType 'application/json' -Body '{"inputs":["test"]}' -TimeoutSec 100
if($dense[0].Count -ne 1024 -and $dense.Count -ne 1024){throw 'Unexpected dimension'}
$rank=Invoke-RestMethod "$base/reranker/rerank" -Headers $headers -Method Post -ContentType 'application/json' -Body '{"query":"test","texts":["test"]}' -TimeoutSec 100
if($rank[0].index -ne 0){throw 'Invalid reranker'}
Write-Host 'Zhanggui http://127.0.0.1:8000/query.html'
if (!$previousQueryProfile) { Write-Host "Query profile: $startupProfile (default)" }
elseif ($previousQueryProfile -ceq 'baseline') { Write-Host 'Query profile: baseline (override)' }
else { Write-Host 'Query profile: RAG_QUERY_PROFILE override' }
if ($manualFirst) { Write-Host 'P32 manual_first: enabled' }
if ($env:ZG_P26_PREVIEW -eq '1') { Write-Host 'P26 preview http://127.0.0.1:8000/p26.html' }
if ($env:ZG_P27_PREVIEW -eq '1') { Write-Host 'P27 preview http://127.0.0.1:8000/p27.html' }
if ($P32Preview) { Write-Host 'P32 preview http://127.0.0.1:8000/p32.html (separate memory)' }
& "$personal\deploy\start.ps1" -NoPanel:$NoPanel
