#Requires -Version 5.1
param([ValidateSet('local','test','production')][string]$Environment = 'production')
$ErrorActionPreference = 'Stop'
if ($args.Count) { throw 'Unsupported arguments. Use Get-Help for supported parameters.' }
. (Join-Path $PSScriptRoot 'common.ps1')
. (Join-Path $PSScriptRoot 'project.ps1')
Invoke-WindowsAction -Action 'build' -Environment $Environment
