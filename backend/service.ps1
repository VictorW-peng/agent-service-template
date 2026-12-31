#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
if (!$args.Count) {
    @'
Usage: .\service.ps1 <action> [arguments]
  update [local]                 Sync missing configuration keys without starting the service
  setup [local]                  Configure an independent template checkout and install dependencies (no database)
  check | prepare | db-inspect | db-validate | db-migrate | db-prepare | admin-init <local|test> [-json]  Validate settings or prepare before startup
  install [--refresh-lock]        Install locked dependencies in .venv
  run [local|test]                Run in foreground (Ctrl+C stops the service)
  start | restart [local|test]    Start or restart in background
    Append --show-model-requests to run, start or restart for local debugging only
  stop | status                   Manage the background service
  logs                            Follow .runtime/windows/service.log (Ctrl+C exits)
  test <pytest selectors>         Run selected tests without stopping
  verify | clean                  Run all tests or clear test and analysis caches while stopped
Configuration: .env.local (default) or .env.test. APP_ENV_FILE selects one external file.
Standalone checkouts sync local files on run/start local and prepare on first use.
'@
    exit 0
}
$action = $args[0]
# Windows PowerShell 5.1's Env: provider can hide inherited empty values.
$processKeys = [Environment]::GetEnvironmentVariables().Keys
if ($action -in @('setup','update','install','run','start','restart') -and
    ('FIRST_ADMIN_FILE' -in $processKeys -or 'DATABASE_MIGRATION_CREDENTIAL_FILE' -in $processKeys -or 'AGENT_MIGRATION_INPUT' -in $processKeys)) {
    [Console]::Error.WriteLine('Remove task inputs before installation or service startup.')
    exit 1
}
$arguments = @($args | Select-Object -Skip 1)
. (Join-Path $PSScriptRoot 'scripts/windows/common.ps1')
. (Join-Path $PSScriptRoot 'scripts/windows/project.ps1')

function Stop-InvalidArguments {
    [Console]::Error.WriteLine('Invalid arguments. Run .\service.ps1 for help.')
    exit 2
}

switch -CaseSensitive ($action) {
    { $_ -cin @('setup', 'update') } {
        if ($arguments.Count -gt 1 -or ($arguments.Count -and $arguments[0] -cne 'local') -or
            ('APP_ENV' -in $processKeys -and $env:APP_ENV -cne 'local') -or 'APP_ENV_FILE' -in $processKeys) {
            Stop-InvalidArguments
        }
        Invoke-LocalSetup $action
        exit 0
    }
    { $_ -cin @('check', 'prepare', 'db-inspect', 'db-validate', 'db-migrate', 'db-prepare', 'admin-init') } {
        if ($arguments.Count -lt 1 -or $arguments.Count -gt 2 -or $arguments[0] -cnotin @('local','test') -or
            ($arguments.Count -eq 2 -and $arguments[1] -ine '-json')) { Stop-InvalidArguments }
        $python = Assert-SafePath (Join-Path $script:Venv 'Scripts/python.exe')
        if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
            if ($arguments.Count -eq 2) {
                [Console]::WriteLine((@{protocol=1;service='agent';phase=$action;environment=$arguments[0];status='blocked';code='dependency';missing=@(@{key='python';reason='missing';source='venv';remedy='install'});next='install';databaseState='unverified';adminState='unknown';verified=@()} | ConvertTo-Json -Depth 4 -Compress))
            } else { [Console]::Error.WriteLine('Run .\service.ps1 install first.') }
            exit 1
        }
        $params = @('-E','-B','-X','utf8','-m','app.startup',$action,$arguments[0])
        if ($arguments.Count -eq 2) { $params += '--json' }
        Push-Location -LiteralPath $script:Root
        try {
            & $python @params
            $code = $LASTEXITCODE
        } finally { Pop-Location }
        exit $code
    }
    'test' {
        if (!$arguments.Count) { Stop-InvalidArguments }
        $python = Assert-SafePath (Join-Path $script:Venv 'Scripts/python.exe')
        if (-not (Test-Path -LiteralPath $python)) { throw 'Run .\service.ps1 install first.' }
        exit (Invoke-Tool $python (@('-E', '-X', 'utf8', '-m', 'pytest') + $arguments) -ExitCode)
    }
    'install' {
        if ($arguments.Count -gt 1 -or ($arguments.Count -and $arguments[0] -cne '--refresh-lock')) {
            Stop-InvalidArguments
        }
        Invoke-WindowsAction install -RefreshLock:($arguments.Count -eq 1)
    }
    { $_ -cin @('run', 'start', 'restart') } {
        $target = if ('APP_ENV' -in $processKeys) { $env:APP_ENV } else { 'local' }
        if ($target -cnotin @('local', 'test')) { Stop-InvalidArguments }
        if ($arguments.Count -and $arguments[0] -cin @('local', 'test')) {
            if ('APP_ENV' -in $processKeys -and $target -cne $arguments[0]) { Stop-InvalidArguments }
            $target = $arguments[0]
            $arguments = @($arguments | Select-Object -Skip 1)
        }
        if ($arguments.Count -and ($arguments.Count -ne 1 -or $arguments[0] -cne '--show-model-requests' -or $target -ne 'local')) {
            Stop-InvalidArguments
        }
        if ($action -ne 'restart' -and $target -eq 'local' -and 'APP_ENV_FILE' -notin $processKeys) {
            Invoke-LocalSetup launch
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
