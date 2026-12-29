$script:Venv = Join-Path $script:Root '.venv'

function Invoke-LocalSetup([string]$Mode) {
    $engine = Join-Path $script:Root 'scripts/setup_local.py'
    if ($Mode -eq 'launch') {
        if (!(Test-Path -LiteralPath $engine -PathType Leaf)) { return }
        if (!(Test-Path -LiteralPath (Join-Path $script:Root '.git')) -and
            !(Test-Path -LiteralPath (Join-Path $script:Root '../.git'))) { return }
        foreach ($level in @('.', '..', '../..')) {
            if (Test-Path -LiteralPath (Join-Path $script:Root "$level/project-manifest.json")) { return }
        }
        if (!(Test-Path -LiteralPath (Join-Path $script:Root '.startup/setup-local.pending')) -and
            (Test-Path -LiteralPath (Join-Path $script:Root '.env.local') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $script:Root '.env.test') -PathType Leaf) -and
            (Test-Path -LiteralPath (Join-Path $script:Root '.env.production') -PathType Leaf)) { return }
    }
    if ('FIRST_ADMIN_PASSWORD' -in [Environment]::GetEnvironmentVariables().Keys) {
        throw 'Remove task inputs before local setup.'
    }
    $python = Require-Tool 'python.exe'
    $engine = Assert-SafePath $engine
    Push-Location -LiteralPath $script:Root
    try {
        & $python -I -B -X utf8 $engine $Mode
        $code = $LASTEXITCODE
    } finally { Pop-Location }
    if ($code -ne 0) { exit $code }
}

function Get-PythonEnvironment {
    $script:Python = Assert-SafePath (Join-Path $script:Venv 'Scripts/python.exe')
    $env:UV_PROJECT_ENVIRONMENT = $script:Venv
    $env:PYTHONPATH = $script:Root
    $env:PYTHONUTF8 = '1'
    $env:UV_NO_PYTHON_DOWNLOADS = '1'
    $script:Uv = Require-Tool 'uv.exe'
}

function Assert-PythonReady {
    if (-not (Test-Path -LiteralPath $script:Python)) { throw 'Run .\service.ps1 install first.' }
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
        Invoke-Tool $script:Uv @('lock', '--check', '--offline')
        if ($Action -ne 'install') { Assert-PythonReady }
    }
    switch ($Action) {
        'install' { Install-Python }
        'verify' { Invoke-Tool $script:Python @('-m', 'pytest', '-q') }
        { $_ -in @('run', 'start', 'restart') } {
            $env:APP_ENV = $Environment
            $debugArgs = @()
            if ($ShowModelRequests) { $debugArgs += '--show-model-requests' }
            $details = @((Invoke-Tool $script:Python (@('-m', 'scripts.listener') + $debugArgs) -Capture) -split "\r?\n")
            if ($details.Count -lt 3 -or $details.Count -gt 4) { throw 'Invalid listener configuration.' }
            $shutdownSeconds = 10.0
            if ($details.Count -eq 4) {
                $parsed = 0.0
                if (-not [double]::TryParse($details[3], [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$parsed) -or
                    [double]::IsNaN($parsed) -or [double]::IsInfinity($parsed) -or $parsed -lt 1 -or $parsed -gt 60) {
                    throw 'Invalid listener configuration.'
                }
                $shutdownSeconds = $parsed
            }
            $argsList = @('-u', '-m', 'app.serve', '--host', $details[0], '--port', $details[1]) + $debugArgs
            if ($Action -eq 'run') {
                # Inherit the console so Python receives Ctrl+C and streams both outputs.
                & $script:Python @argsList
                exit $LASTEXITCODE
            }
            $projectName = Invoke-Tool $script:Python @('-I', 'scripts/service_identity.py') -Capture
            if ($Action -eq 'restart') { Stop-OwnedService }
            Start-OwnedService $script:Python $argsList $details[0] $details[1] $details[2] $Environment $projectName $shutdownSeconds
        }
        'clean' {
            Remove-Outputs @('.pytest_cache', '.ruff_cache', '.mypy_cache')
            Write-Output 'Test and analysis caches removed.'
        }
        default { throw 'Unsupported action.' }
    }
}
