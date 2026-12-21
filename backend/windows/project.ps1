function Get-PythonEnvironment {
    $script:Venv = Join-Path $script:Root '.venv-windows'
    $script:Python = Assert-SafePath (Join-Path $script:Venv 'Scripts/python.exe')
    $env:UV_PROJECT_ENVIRONMENT = $script:Venv
    $env:PYTHONPATH = $script:Root
    $env:PYTHONUTF8 = '1'
    $env:UV_NO_PYTHON_DOWNLOADS = '1'
    $script:Uv = Require-Tool 'uv.exe'
}

function Assert-PythonReady {
    if (-not (Test-Path -LiteralPath $script:Python)) { throw 'Run windows/install.ps1 first.' }
    Invoke-Tool $script:Python @('-c', 'import sys; assert sys.platform == "win32" and sys.version_info[:2] == (3,13)')
}

function Install-Python {
    if ((Test-Path -LiteralPath $script:Venv) -and -not (Test-Path -LiteralPath $script:Python)) { throw 'Incompatible Windows virtual environment; preserve it and choose a fresh directory.' }
    if (-not (Test-Path -LiteralPath $script:Python)) {
        Invoke-Tool $script:Uv @('venv', '--python', '3.13', '--no-python-downloads', $script:Venv)
    }
    Assert-PythonReady
    $requirements = Join-Path $script:Runtime 'requirements.windows.txt'
    $export = @('export', '--quiet', '--offline', '--frozen', '--all-groups', '--no-emit-project', '--no-header', '--no-annotate', '--format', 'requirements.txt', '--output-file', $requirements)
    Invoke-Tool $script:Uv $export
    if (Select-String -LiteralPath $requirements -Pattern '://| @ |^-e |^[./~]|^--' -Quiet) { throw 'Only hashed registry dependencies are supported.' }
    # Synchronize only from the committed lock export; never resolve or upgrade dependencies here.
    $syncArgs = @('pip', 'sync', '--python', $script:Python, '--require-hashes', $requirements)
    $wheels = Join-Path $script:Root 'wheels'
    if (Test-Path -LiteralPath $wheels) { $syncArgs += @('--no-index', '--find-links', $wheels) }
    Invoke-Tool $script:Uv $syncArgs
    Invoke-Tool $script:Uv @('pip', 'check', '--python', $script:Python)
    Write-Output 'Windows Python dependencies installed from uv.lock.'
}

function Invoke-ProjectAction([string]$Action, [string]$Environment, [switch]$ShowModelRequests, [switch]$RefreshLock) {
    if ($Action -ne 'clean') {
        Get-PythonEnvironment
        if ($RefreshLock) { Invoke-Tool $script:Uv @('lock') }
        if ($Action -ne 'build') { Invoke-Tool $script:Uv @('lock', '--check', '--offline') }
        if ($Action -ne 'install') { Assert-PythonReady }
    }
    switch ($Action) {
        'install' { Install-Python }
        'verify' { Invoke-Tool $script:Python @('-m', 'pytest', '-q') }
        'build' { Invoke-Tool $script:Python @('scripts/build_artifact.py', $Environment) }
        { $_ -in @('start', 'restart') } {
            $env:APP_ENV = $Environment
            $debugArgs = @()
            if ($ShowModelRequests) { $debugArgs += '--show-model-requests' }
            $details = (Invoke-Tool $script:Python (@('-m', 'scripts.listener') + $debugArgs) -Capture) -split "\r?\n"
            if (@($details).Count -ne 3) { throw 'Invalid listener configuration.' }
            $argsList = @('-m', 'app.serve', '--host', $details[0], '--port', $details[1]) + $debugArgs
            $projectName = Invoke-Tool $script:Python @('-I', 'scripts/template.py', 'project-name') -Capture
            if ($Action -eq 'restart') { Stop-OwnedService }
            Start-OwnedService $script:Python $argsList $details[0] $details[1] $details[2] $Environment $projectName
        }
        'clean' {
            Remove-Outputs @('dist', '.pytest_cache', '.ruff_cache', '.mypy_cache')
            Write-Output 'Build/check outputs removed. Configuration, virtual environment and runtime retained.'
        }
        default { throw 'Unsupported action.' }
    }
}

function Invoke-Launch([string]$Action, [string]$Environment, [object[]]$Extra, [switch]$ShowModelRequests) {
    if ($Environment -ceq '--show-model-requests') {
        $Environment = 'local'
        $ShowModelRequests = $true
    }
    if ($Extra.Count -eq 1 -and $Extra[0] -ceq '--show-model-requests') {
        $ShowModelRequests = $true
    } elseif ($Extra.Count) { exit 2 }
    if ($Environment -cnotin @('local', 'test') -or ($ShowModelRequests -and $Environment -ne 'local')) {
        [Console]::Error.WriteLine('Expected local or test. Production is externally managed.')
        exit 2
    }
    Invoke-WindowsAction -Action $Action -Environment $Environment -ShowModelRequests:$ShowModelRequests
}
