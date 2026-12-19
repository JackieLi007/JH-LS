param([switch]$NoBrowser)

$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$runtimeDirectory = Join-Path $projectRoot 'artifacts\runtime'
New-Item -ItemType Directory -Path $runtimeDirectory -Force | Out-Null

function Test-Endpoint([string]$Address) {
    try {
        $response = Invoke-WebRequest -Uri $Address -UseBasicParsing -TimeoutSec 2
        return $response.StatusCode -eq 200
    } catch {
        # An unauthenticated auth/me response confirms that the login API is ready.
        if ($Address.EndsWith('/api/auth/me') -and $_.Exception.Response) {
            return [int]$_.Exception.Response.StatusCode -eq 401
        }
        return $false
    }
}

function Wait-Endpoint([string]$Address, [string]$Service, [System.Diagnostics.Process]$Process) {
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        if (Test-Endpoint $Address) { return }
        if ($Process.HasExited) { throw "$Service exited. See logs in $runtimeDirectory" }
        Start-Sleep -Milliseconds 250
    }
    throw "$Service did not become ready. See logs in $runtimeDirectory"
}

$backendReady = Test-Endpoint 'http://127.0.0.1:5001/api/auth/me'
if (-not $backendReady) {
    $pythonCandidates = @(
        (Join-Path $projectRoot '.venv\Scripts\python.exe'),
        'D:\Programs\anaconda\envs\ias\python.exe',
        (Join-Path $env:USERPROFILE '.conda\envs\fkg\python.exe'),
        (Get-Command python -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source)
    ) | Where-Object { $_ -and (Test-Path -LiteralPath $_) } | Select-Object -Unique
    $pythonExecutable = $null
    foreach ($candidate in $pythonCandidates) {
        & $candidate -c 'import flask, flask_cors, neo4j, itsdangerous' 2>$null
        if ($LASTEXITCODE -eq 0) { $pythonExecutable = $candidate; break }
    }
    if (-not $pythonExecutable) { throw 'No Python environment with backend dependencies was found. Install requirements.txt first.' }
    $env:FLASK_PORT = '5001'
    $env:FLASK_DEBUG = 'false'
    $env:PYTHONIOENCODING = 'utf-8'
    $backendProcess = Start-Process -FilePath $pythonExecutable -ArgumentList @('-u', '-m', 'backend.app') `
        -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $runtimeDirectory 'project-backend.log') `
        -RedirectStandardError (Join-Path $runtimeDirectory 'project-backend.err')
    Wait-Endpoint 'http://127.0.0.1:5001/api/auth/me' 'Backend' $backendProcess
}

if (-not (Test-Endpoint 'http://127.0.0.1:5173/src/main.ts')) {
    $nodeExecutable = Get-Command node -ErrorAction Stop | Select-Object -ExpandProperty Source
    $viteScript = Join-Path $projectRoot 'node_modules\vite\bin\vite.js'
    if (-not (Test-Path -LiteralPath $viteScript)) { throw 'Frontend dependencies are missing. Run npm install first.' }
    $env:VITE_API_PROXY_TARGET = 'http://127.0.0.1:5001'
    $frontendProcess = Start-Process -FilePath $nodeExecutable `
        -ArgumentList @(('"' + $viteScript + '"'), '--host', '127.0.0.1', '--port', '5173', '--strictPort') `
        -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $runtimeDirectory 'project-frontend.log') `
        -RedirectStandardError (Join-Path $runtimeDirectory 'project-frontend.err')
    Wait-Endpoint 'http://127.0.0.1:5173/src/main.ts' 'Frontend' $frontendProcess
}

if (-not (Test-Endpoint 'http://127.0.0.1:5173/api/auth/me')) {
    throw 'Frontend started, but its backend proxy is unavailable. Check artifacts/runtime/project-frontend.err.'
}
$projectUrl = 'http://127.0.0.1:5173/knowledge-extraction'
Write-Output "Project ready: $projectUrl"
if (-not $NoBrowser) { Start-Process $projectUrl }
