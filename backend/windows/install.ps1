#Requires -Version 5.1
param([switch]$RefreshLock)
$ErrorActionPreference = 'Stop'
if ($args.Count -eq 1 -and $args[0] -ceq '--refresh-lock') { $RefreshLock = $true }
elseif ($args.Count) { throw 'Unsupported arguments. Use Get-Help for supported parameters.' }
. (Join-Path $PSScriptRoot 'common.ps1')
. (Join-Path $PSScriptRoot 'project.ps1')
Invoke-WindowsAction -Action 'install' -RefreshLock:$RefreshLock
