#Requires -Version 5.1
param([string]$Environment = 'local', [switch]$ShowModelRequests)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'common.ps1')
. (Join-Path $PSScriptRoot 'project.ps1')
Invoke-Launch -Action 'start' -Environment $Environment -Extra $args -ShowModelRequests:$ShowModelRequests
