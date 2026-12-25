$ErrorActionPreference='Stop'
$personal=Join-Path $env:USERPROFILE 'Documents\ChatGPT\studying mermory\memory_assistant'
. "$personal\deploy\env.ps1"
$lab=Join-Path $rt 'zhanggui'
if (!(Test-Path -LiteralPath "$lab\server.pid")) {throw 'No managed shared process'}
$idValue=[int](Get-Content "$lab\server.pid")
$server=Get-CimInstance Win32_Process -Filter "ProcessId=$idValue"
if ($server -and $server.CommandLine -notlike '*deploy/memory/server.py*'){throw 'Unexpected process'}
if ($server){
    & "$personal\deploy\stop.ps1"
    $child=Get-CimInstance Win32_Process -Filter "ParentProcessId=$idValue" | Where-Object {$_.CommandLine -like '*deploy/memory/server.py*'} | Select-Object -First 1
    $target=if($child){$child.ProcessId}else{$idValue}
    Set-Content "$lab\stop" -Value $target -Encoding ascii
    Wait-Process -Id $idValue -Timeout 75 -ErrorAction SilentlyContinue
    if(Get-Process -Id $idValue -ErrorAction SilentlyContinue){throw 'Server still stopping'}
}
Remove-Item -LiteralPath "$lab\server.pid"
