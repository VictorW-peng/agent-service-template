#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
if ($env:OS -ne 'Windows_NT') { [Console]::Error.WriteLine('Use bash dev.sh on Linux.'); exit 1 }
if (!$args.Count) {
    @'
Usage: .\dev.ps1 <update|start|restart|status|stop> [local] [--show-model-requests]
  update [local]                        Sync local config and locked dependencies without starting services
  start | restart [local]               Start or restart backend and test-host in background (local only)
  status | stop                         Check or safely stop managed backend and test-host
Test-host ports: test-host/.env.local (defaults 15001 -> 15002). Backend secrets stay in backend/.env.local.
'@
    exit 0
}
foreach ($a in $args) {
    if ([string]::IsNullOrEmpty($a)) { [Console]::Error.WriteLine('Invalid arguments. Run .\dev.ps1 for help.'); exit 2 }
}
$engine = Join-Path $PSScriptRoot 'scripts/template_dev.py'
foreach ($p in @((Join-Path $PSScriptRoot 'scripts'), $engine)) {
    if (-not (Test-Path -LiteralPath $p) -or ((Get-Item -LiteralPath $p -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        [Console]::Error.WriteLine("Missing or unsafe helper: $p"); exit 1
    }
}
$python = Get-Command 'python.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $python) { [Console]::Error.WriteLine('Required tool is missing: python.exe (Python 3.13).'); exit 1 }
& $python.Source -I -B -X utf8 $engine @args
exit $LASTEXITCODE
