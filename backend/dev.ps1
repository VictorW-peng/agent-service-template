#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
if (!$args.Count) {
    @'
Usage: .\dev.ps1 <action> [arguments]
  install [--refresh-lock]         Install locked dependencies in .venv
  run [local|test]                Run in foreground (Ctrl+C stops the service)
  start | restart [local|test]    Start or restart in background
    Append --show-model-requests to run, start or restart for local debugging only
  stop | status                   Manage the background service
  logs                            Follow .runtime/windows/service.log (Ctrl+C exits)
  test <pytest selectors>         Run selected tests without stopping
  build [local|test|production]    Archive the workspace in dist/ (default: production)
  verify | clean                  Run all tests or clean outputs while stopped
Configuration: .env.local (default) or .env.test. Copy .env.example to get started.
'@
    exit 0
}
$action = $args[0]
$arguments = @($args | Select-Object -Skip 1)
. (Join-Path $PSScriptRoot 'scripts/windows/common.ps1')
. (Join-Path $PSScriptRoot 'scripts/windows/project.ps1')

function Stop-InvalidArguments {
    [Console]::Error.WriteLine('Invalid arguments. Run .\dev.ps1 for help.')
    exit 2
}

switch -CaseSensitive ($action) {
    'test' {
        if (!$arguments.Count) { Stop-InvalidArguments }
        $python = Assert-SafePath (Join-Path $script:Venv 'Scripts/python.exe')
        if (-not (Test-Path -LiteralPath $python)) { throw 'Run .\dev.ps1 install first.' }
        exit (Invoke-Tool $python (@('-E', '-X', 'utf8', '-m', 'pytest') + $arguments) -ExitCode)
    }
    'install' {
        if ($arguments.Count -gt 1 -or ($arguments.Count -and $arguments[0] -cne '--refresh-lock')) {
            Stop-InvalidArguments
        }
        Invoke-WindowsAction install -RefreshLock:($arguments.Count -eq 1)
    }
    'build' {
        $target = if ($arguments.Count) { $arguments[0] } else { 'production' }
        if ($arguments.Count -gt 1 -or $target -cnotin @('local', 'test', 'production')) { Stop-InvalidArguments }
        Invoke-WindowsAction build -Environment $target
    }
    { $_ -cin @('run', 'start', 'restart') } {
        $target = 'local'
        if ($arguments.Count -and $arguments[0] -cin @('local', 'test')) {
            $target = $arguments[0]
            $arguments = @($arguments | Select-Object -Skip 1)
        }
        if ($arguments.Count -and ($arguments.Count -ne 1 -or $arguments[0] -cne '--show-model-requests' -or $target -ne 'local')) {
            Stop-InvalidArguments
        }
        Invoke-WindowsAction $action -Environment $target -ShowModelRequests:($arguments.Count -eq 1)
    }
    default {
        if ($arguments.Count) { Stop-InvalidArguments }
        switch -CaseSensitive ($action) {
            'status' { Show-ServiceStatus }
            'logs' { Show-ServiceLogs }
            { $_ -cin @('stop', 'verify', 'clean') } { Invoke-WindowsAction $action }
            default { Stop-InvalidArguments }
        }
    }
}
