#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
if (!$args.Count) {
    @'
Usage: .\dev.ps1 <action> [arguments]
  install [--refresh-lock]         Install locked dependencies in .venv-windows
  start | restart [local|test] [--show-model-requests (local only)]
  stop | status | logs            Manage the service or inspect .runtime/windows/
  test <pytest selectors>         Run selected tests without stopping
  verify | clean                  Run all tests or clean outputs while stopped
Configuration: .env.local (default) or .env.test. Copy .env.example to get started.
'@
    exit 0
}
$action = $args[0]
$arguments = @($args | Select-Object -Skip 1)
if ($action -ceq 'test') {
    if (!$arguments.Count) { [Console]::Error.WriteLine('Specify a pytest selection.'); exit 2 }
    . (Join-Path $PSScriptRoot 'windows/common.ps1')
    $python = Assert-SafePath (Join-Path $script:Root '.venv-windows/Scripts/python.exe')
    if (-not (Test-Path -LiteralPath $python)) { throw 'Run .\dev.ps1 install first.' }
    exit (Invoke-Tool $python (@('-E', '-X', 'utf8', '-m', 'pytest') + $arguments) -ExitCode)
}
if ($action -cin @('status', 'logs')) {
    if ($arguments.Count) { throw "Unexpected arguments for $action." }
    . (Join-Path $PSScriptRoot 'windows/common.ps1')
    if ($action -eq 'logs') { Show-ServiceLogs; exit 0 }
    Show-ServiceStatus
    exit 0
}
if ($action -cnotin @('install', 'start', 'restart', 'stop', 'verify', 'clean')) {
    [Console]::Error.WriteLine('Unsupported action. Run .\dev.ps1 for help.')
    exit 2
}
$LASTEXITCODE = 0
& (Join-Path $PSScriptRoot "windows/$action.ps1") @arguments
exit $LASTEXITCODE
