#Requires -Version 5.1
$ErrorActionPreference = 'Stop'
$service = (Get-Item -LiteralPath $PSScriptRoot).Parent.Parent.Parent.FullName
. (Join-Path $PSScriptRoot '../common.ps1')
. (Join-Path $PSScriptRoot '../project.ps1')

Get-PythonEnvironment
if ($env:PYTHONPATH -ne $service -or $env:UV_PROJECT_ENVIRONMENT -ne (Join-Path $service '.venv') -or
    $script:Python -ne (Join-Path $service '.venv\Scripts\python.exe')) {
    throw 'Python must use the mounted service root regardless of the caller directory.'
}
if ($script:StatePath -ne (Join-Path $service '.runtime/windows/service.json')) {
    throw 'Windows process records must stay under the mounted service root.'
}
