param(
    [ValidatePattern('^ins-[a-z0-9]{8,20}$')][string]$InstanceId,
    [ValidatePattern('^\d{1,3}(\.\d{1,3}){3}$')][string]$PublicAddress,
    [switch]$ImportReceipt
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path "$PSScriptRoot\..\..").Path
$registry = Join-Path $root '.local\recovery'
if (!$InstanceId -and !$PublicAddress) {
    $active = Get-Content -LiteralPath "$registry\active.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    $InstanceId = $active.instance
    $PublicAddress = $active.ip
}
if (!$InstanceId -or !$PublicAddress -or $InstanceId -eq 'ins-6y5r8dzc') {
    throw 'The new CVM identity is required.'
}
$directory = Join-Path $registry $InstanceId
$py = Join-Path $root '.venv\Scripts\python.exe'
$ports = @(18000,19000,19531,27018)
function Test-ZhangguiLocalChannel {
    $sockets = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object {
        $_.LocalPort -in $ports -and $_.LocalAddress -in @('127.0.0.1','0.0.0.0','::')
    })
    if (!$sockets.Count) { return $false }
    $owners = @($sockets | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($owners.Count -ne 1 -or $sockets.Count -ne 4 -or
        @($sockets | Where-Object { $_.LocalAddress -ne '127.0.0.1' }).Count) {
        throw 'The channel ports are already in use or only partially bound.'
    }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$($owners[0])"
    if (!$process -or $process.CommandLine -notlike "*deploy/recovery/client.py --instance $InstanceId --host $PublicAddress*") {
        throw 'Ports are owned by an unexpected process. No credentials sent.'
    }
    return $true
}
if (Test-ZhangguiLocalChannel) {
    Write-Host 'Zhanggui TLS client is already running.'
    return
}
$parameters = @('-u','deploy/recovery/client.py','--instance',$InstanceId,'--host',$PublicAddress)
if ($ImportReceipt) {
    if (!(Test-Path -LiteralPath "$directory\result.txt" -PathType Leaf)) {
        throw 'No trusted TAT result file in this deployment directory.'
    }
    $parameters += @('--receipt',".local/recovery/$InstanceId/result.txt")
} elseif (!(Test-Path -LiteralPath "$directory\receipt.txt" -PathType Leaf)) {
    throw 'Import the matching TAT receipt first.'
}
$process = Start-Process -FilePath $py -WorkingDirectory $root -ArgumentList $parameters -WindowStyle Hidden -PassThru -RedirectStandardOutput "$directory\channel.log" -RedirectStandardError "$directory\channel.err"
for ($i=0; $i -lt 40; $i++) {
    if ($process.HasExited) { throw 'Zhanggui TLS client stopped before startup. Check channel.err.' }
    if (Select-String -LiteralPath "$directory\channel.log" -Pattern 'TLS endpoints ready 4' -Quiet) {
        if (Test-ZhangguiLocalChannel) {
            Write-Host 'Zhanggui TLS client ready on four loopback ports.'
            return
        }
    }
    Start-Sleep -Milliseconds 300
}
throw 'TLS client did not become ready in time.'
