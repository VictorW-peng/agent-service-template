#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../common.ps1')
. (Join-Path $PSScriptRoot '../project.ps1')

# Simulate an owned worker without launching a service or reading local configuration.
$script:listenerLines = "127.0.0.1`n15002`nhttp://127.0.0.1:15002/api/health"
function Assert-PythonReady {}
function Invoke-Tool($File, $Arguments, [switch]$Capture) {
    if ($Arguments -contains 'scripts/service_identity.py') { return 'chat-agent' }
    if ($Arguments -contains 'scripts.listener') { return $script:listenerLines }
}
function Get-OwnedProcess($State) { return $true }
function Get-ServiceProcessId($State, $HealthUrl) { return 12345 }
function Test-ServiceReady($HealthUrl) { return $true }
function Read-State { return $script:record }
function Start-Process { throw 'Repeated start must not launch a worker.' }

$script:record = [pscustomobject]@{
    environment = 'local'
    projectName = 'chat-agent'
    listener = '127.0.0.1 http://127.0.0.1:15002/api/health'
}
if ((Invoke-ProjectAction start local) -ne 'Service ready: PID 12345, local, http://127.0.0.1:15002/api/health') {
    throw 'An unchanged 3-line legacy listener must allow repeated start.'
}
$script:listenerLines = "127.0.0.1`n15002`nhttp://127.0.0.1:15002/api/health`n10"
if ((Invoke-ProjectAction start local) -ne 'Service ready: PID 12345, local, http://127.0.0.1:15002/api/health') {
    throw 'An unchanged 4-line listener must allow repeated start.'
}

function Assert-RestartRequired {
    try { Invoke-ProjectAction start local }
    catch {
        if ($_.Exception.Message -notmatch 'Use restart') { throw }
        return
    }
    throw 'Expected restart guidance for a changed or unknown listener.'
}

foreach ($listener in @(
    '0.0.0.0 http://127.0.0.1:15002/api/health',
    '127.0.0.1 http://127.0.0.1:15003/api/health',
    '127.0.0.1 http://127.0.0.1:15002/API/health'
)) {
    $script:record.listener = $listener
    Assert-RestartRequired
}
$script:record.PSObject.Properties.Remove('listener')
Assert-RestartRequired
