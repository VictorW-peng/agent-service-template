#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../common.ps1')
. (Join-Path $PSScriptRoot '../project.ps1')

function Assert-Equal($Actual, $Expected, [string]$Message) {
    if ($Actual -ne $Expected) {
        throw "$Message (expected=$Expected, actual=$Actual)"
    }
}

function Assert-Throws([scriptblock]$Action, [string]$Message) {
    $threw = $false
    try { & $Action }
    catch { $threw = $true }
    if (-not $threw) { throw $Message }
}

# 1. Get-ShutdownBudgets default, fractional, max (60s), and invalid values.
$defaultFromNull = Get-ShutdownBudgets $null
Assert-Equal $defaultFromNull.GraceSeconds 10 'Default null GraceSeconds'
Assert-Equal $defaultFromNull.InnerWaitMs 25000 'Default null InnerWaitMs'
Assert-Equal $defaultFromNull.OuterWaitSeconds 35 'Default null OuterWaitSeconds'

$defaultMissing = Get-ShutdownBudgets ([pscustomobject]@{ environment = 'local' })
Assert-Equal $defaultMissing.GraceSeconds 10 'Missing field GraceSeconds'
Assert-Equal $defaultMissing.InnerWaitMs 25000 'Missing field InnerWaitMs'
Assert-Equal $defaultMissing.OuterWaitSeconds 35 'Missing field OuterWaitSeconds'

$fractional = Get-ShutdownBudgets ([pscustomobject]@{ shutdownSeconds = 2.5 })
Assert-Equal $fractional.GraceSeconds 3 'Fractional 2.5 GraceSeconds'
Assert-Equal $fractional.InnerWaitMs 10500 'Fractional 2.5 InnerWaitMs'
Assert-Equal $fractional.OuterWaitSeconds 21 'Fractional 2.5 OuterWaitSeconds'

$minBudget = Get-ShutdownBudgets ([pscustomobject]@{ shutdownSeconds = 1 })
Assert-Equal $minBudget.GraceSeconds 1 'Min 1s GraceSeconds'
Assert-Equal $minBudget.InnerWaitMs 7000 'Min 1s InnerWaitMs'
Assert-Equal $minBudget.OuterWaitSeconds 17 'Min 1s OuterWaitSeconds'

$fractionalLow = Get-ShutdownBudgets ([pscustomobject]@{ shutdownSeconds = 1.5 })
Assert-Equal $fractionalLow.GraceSeconds 2 'Fractional 1.5 GraceSeconds'
Assert-Equal $fractionalLow.InnerWaitMs 8500 'Fractional 1.5 InnerWaitMs'
Assert-Equal $fractionalLow.OuterWaitSeconds 19 'Fractional 1.5 OuterWaitSeconds'

$maxBudget = Get-ShutdownBudgets ([pscustomobject]@{ shutdownSeconds = 60 })
Assert-Equal $maxBudget.GraceSeconds 60 'Max 60s GraceSeconds'
Assert-Equal $maxBudget.InnerWaitMs 125000 'Max 60s InnerWaitMs'
Assert-Equal $maxBudget.OuterWaitSeconds 135 'Max 60s OuterWaitSeconds'

foreach ($bad in @(0, 0.5, 0.999, -1, 60.5, 61, 'abc', $true, [double]::NaN, [double]::PositiveInfinity)) {
    Assert-Throws { $null = Get-ShutdownBudgets ([pscustomobject]@{ shutdownSeconds = $bad }) } "Invalid shutdownSeconds '$bad' must throw."
}

# 2. project.ps1 parses 4-line and legacy 3-line listener output and rejects invalid 4th line.
$script:capturedShutdown = $null
$script:listenerOutput = "127.0.0.1`n15002`nhttp://127.0.0.1:15002/api/health`n60"
function Assert-PythonReady {}
function Invoke-Tool($File, $Arguments, [switch]$Capture) {
    if ($Arguments -contains 'scripts/service_identity.py') { return 'chat-agent' }
    if ($Arguments -contains 'scripts.listener') { return $script:listenerOutput }
}
function Start-OwnedService($File, $Arguments, $BindHost, $Port, $HealthUrl, $Environment, $ProjectName, $ShutdownSeconds = 10) {
    $script:capturedShutdown = $ShutdownSeconds
}

Invoke-ProjectAction start local
Assert-Equal $script:capturedShutdown 60 '4-line listener must pass 60s shutdownSeconds to Start-OwnedService'

$script:capturedShutdown = $null
$script:listenerOutput = "127.0.0.1`n15002`nhttp://127.0.0.1:15002/api/health"
Invoke-ProjectAction start local
Assert-Equal $script:capturedShutdown 10 '3-line legacy listener stub must default shutdownSeconds to 10'

foreach ($badLine in @('0', '0.5', '0.999', '61', '-5', 'not-a-number')) {
    $script:listenerOutput = "127.0.0.1`n15002`nhttp://127.0.0.1:15002/api/health`n$badLine"
    Assert-Throws { Invoke-ProjectAction start local } "Invalid listener 4th line '$badLine' must be rejected."
}

# 3. Start-OwnedService persists shutdownSeconds in service.json and Stop-OwnedService reads it.
. (Join-Path $PSScriptRoot '../common.ps1')
$null = [IO.Directory]::CreateDirectory($script:Runtime)
$fakeCreated = [DateTime]::UtcNow
$script:lastToken = ''
function Get-NetTCPConnection { return $null }
function Start-Process { return [pscustomobject]@{ Id = $PID } }
function Get-CimInstance($ClassName, $Filter) {
    return [pscustomobject]@{
        CreationDate = $fakeCreated
        CommandLine = (Join-Path $PSScriptRoot '../worker.ps1') + ' ' + $script:lastToken
        ExecutablePath = 'C:\fake\powershell.exe'
    }
}
function Get-OwnedProcess($State) {
    $script:lastToken = $State.token
    return [pscustomobject]@{ ProcessId = $State.processId }
}
function Test-ServiceReady($HealthUrl) { return $true }
function Show-ServiceReadiness($State, $HealthUrl, [switch]$Ready) { Write-Output 'Service ready' }

$null = Start-OwnedService 'C:\fake\python.exe' @('-m', 'app.serve') '127.0.0.1' 15999 'http://127.0.0.1:15999/api/health' 'local' 'chat-agent' 45.5
$persisted = Read-State
Assert-Equal ([double]$persisted.shutdownSeconds) 45.5 'service.json must persist shutdownSeconds'
$persistedBudgets = Get-ShutdownBudgets $persisted
Assert-Equal $persistedBudgets.GraceSeconds 46 'Persisted GraceSeconds'
Assert-Equal $persistedBudgets.InnerWaitMs 96500 'Persisted InnerWaitMs'
Assert-Equal $persistedBudgets.OuterWaitSeconds 107 'Persisted OuterWaitSeconds'

# Stop-OwnedService uses OuterWaitSeconds from Get-ShutdownBudgets and cleans up state.
$script:stopChecks = 0
function Get-OwnedProcess($State) {
    $script:stopChecks++
    if ($script:stopChecks -le 2) { return [pscustomobject]@{ ProcessId = $State.processId } }
    return $null
}
$null = Stop-OwnedService
if (Test-Path -LiteralPath $script:StatePath) { throw 'Stop-OwnedService must remove service.json after stop.' }

# 4. worker.ps1 wires Get-ShutdownBudgets InnerWaitMs into TemplateProcessJob.Stop(waitMs).
$workerSource = Get-Content -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot '../worker.ps1') -Raw
if ($workerSource -notmatch 'Get-ShutdownBudgets' -or $workerSource -notmatch '\.Stop\([^)]*InnerWaitMs') {
    throw 'worker.ps1 must pass Get-ShutdownBudgets InnerWaitMs into TemplateProcessJob.Stop(waitMs).'
}

# 5. TemplateProcessJob.Stop(int waitMs = 4000) compiles, exposes waitMs with default 4000, and stops a real child job.
Add-Type -Path (Join-Path $PSScriptRoot '../process-job.cs')
$stopMethod = [TemplateProcessJob].GetMethod('Stop')
$params = $stopMethod.GetParameters()
Assert-Equal $params.Count 1 'TemplateProcessJob.Stop must accept 1 parameter'
Assert-Equal $params[0].Name 'waitMs' 'TemplateProcessJob.Stop parameter name must be waitMs'
Assert-Equal $params[0].ParameterType ([int]) 'TemplateProcessJob.Stop waitMs must be Int32'
Assert-Equal $params[0].DefaultValue 4000 'TemplateProcessJob.Stop default waitMs must remain 4000'

$logPath = Join-Path $script:Runtime 'job-test.log'
$cmdExe = Join-Path $env:SystemRoot 'System32\cmd.exe'
$job = New-Object TemplateProcessJob
try {
    $job.Start($cmdExe, @('/c', 'ping -n 30 127.0.0.1 >nul'), $script:Root, $logPath)
    if (-not $job.IsRunning()) { throw 'TemplateProcessJob child should be running.' }
    $job.Stop(200)
    if ($job.IsRunning()) { throw 'TemplateProcessJob child must stop after Stop(200).' }
} finally {
    $job.Dispose()
    if (Test-Path -LiteralPath $logPath) { Remove-Item -LiteralPath $logPath -Force }
}

# Verify default Stop() overload works with zero arguments as well.
$jobDefault = New-Object TemplateProcessJob
try {
    $jobDefault.Start($cmdExe, @('/c', 'exit 0'), $script:Root, $logPath)
    $jobDefault.Stop()
    if ($jobDefault.IsRunning()) { throw 'TemplateProcessJob child must stop after default Stop().' }
} finally {
    $jobDefault.Dispose()
    if (Test-Path -LiteralPath $logPath) { Remove-Item -LiteralPath $logPath -Force }
}

# 6. Assert-NoConflictingRecord detects Linux .wait-seconds records.
$waitConflict = Join-Path $script:Root '.runtime/demo.wait-seconds'
Write-Utf8 $waitConflict '35'
try {
    Assert-Throws { Assert-NoConflictingRecord } 'Assert-NoConflictingRecord must flag Linux .wait-seconds record.'
} finally {
    Remove-Item -LiteralPath $waitConflict -Force
}
