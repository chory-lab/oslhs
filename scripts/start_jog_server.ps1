# Start the jog server (jog_server.py, port 8420) in its own PowerShell window.
#   .\start_jog_server.ps1              real hardware (the flat server must be running on :50051)
#   .\start_jog_server.ps1 -Simulate    SimulatedGantryClient, no hardware
#   .\start_jog_server.ps1 -Here        run in this window instead of a new one
# Sessions are saved in oslhs.config.JOG_SESSIONS. ADDED 2026-10-30.
param([switch]$Simulate, [switch]$Here)

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot   # (oslhs) repo root
$port = 8420

# already running? then just say where
$busy = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    Write-Host "Jog server already listening on port $port (PID $($busy[0].OwningProcess))."
} else {
    # the sandbox venv if it has the dependencies, else the system Python 3.11
    $python = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path $python)) { $python = $null }
    if ($python) {
        # (Windows PowerShell turns a native program's stderr into errors: check with Continue)
        $ErrorActionPreference = "Continue"
        & $python -c "import pylabrobot, fastapi, uvicorn" 2>&1 | Out-Null
        $ok = ($LASTEXITCODE -eq 0)
        $ErrorActionPreference = "Stop"
        if (-not $ok) { $python = $null }
    }
    if (-not $python) { $python = "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe" }

    $envLine = if ($Simulate) { "`$env:JOG_SIMULATE = '1'; " } else { "" }
    $cmd = "Set-Location '$root'; $envLine& '$python' -m oslhs.webserver.jog_server"
    if ($Here) {
        Invoke-Expression $cmd
        return
    }
    Start-Process powershell.exe -ArgumentList "-NoExit", "-Command", $cmd -WindowStyle Normal
    Write-Host "Starting jog server with $python ..."
    $t0 = Get-Date
    while (-not (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
        if (((Get-Date) - $t0).TotalSeconds -gt 60) { throw "jog server did not start listening on port $port within 60 s; see its window" }
        Start-Sleep -Milliseconds 500
    }
}

$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown" } |
    Select-Object -ExpandProperty IPAddress
Write-Host "Jog server: http://localhost:$port"
foreach ($ip in $ips) { Write-Host "            http://${ip}:$port" }
