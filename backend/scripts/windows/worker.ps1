param([Parameter(Mandatory = $true)][ValidatePattern('^[a-f0-9]{32}$')][string]$Token)
. (Join-Path $PSScriptRoot 'common.ps1')
# A private Windows Job Object owns the entire process tree. Killing the worker or
# closing the job also closes its children, without selecting processes by name.
$job = $null
try {
    Add-Type -Path (Join-Path $PSScriptRoot 'process-job.cs')
    $specPath = Assert-SafePath (Join-Path $script:Runtime ($Token + '.json'))
    $spec = Get-Content -Encoding UTF8 -LiteralPath $specPath -Raw | ConvertFrom-Json
    if ($spec.root -ne $script:Root) { throw 'Worker root mismatch.' }
    # Do not create children before the controller has durably recorded ownership.
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    $recorded = $false
    do {
        if (Test-Path -LiteralPath $script:StatePath) {
            $state = Read-State
            if ($state.token -ne $Token -or $state.processId -ne $PID) { throw 'Worker identity mismatch.' }
            $recorded = $true; break
        }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    if (-not $recorded) { throw 'Controller did not record process ownership.' }
    $job = New-Object TemplateProcessJob
    $log = Assert-SafePath (Join-Path $script:Runtime 'service.log')
    $job.Start($spec.file, [string[]]$spec.arguments, $script:Root, $log)
    $budgets = Get-ShutdownBudgets $state
    $stop = Assert-SafePath (Join-Path $script:Runtime ($Token + '.stop'))
    while ($job.IsRunning()) {
        if (Test-Path -LiteralPath $stop) { $job.Stop($budgets.InnerWaitMs); break }
        Start-Sleep -Milliseconds 150
    }
} catch {
    # Do not dump command arguments or environment values, which may contain credentials.
    Add-Content -LiteralPath (Join-Path $script:Runtime 'worker.log') -Value ('{0:u} Worker failed: {1}' -f [DateTime]::UtcNow, $_.Exception.GetType().Name)
    exit 1
} finally { if ($job) { $job.Dispose() } }
