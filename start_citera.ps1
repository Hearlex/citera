param(
    [switch]$Http,
    [string]$PublicHost = "",
    [int]$Port = 0
)

$ErrorActionPreference = "Stop"

if ($Http) {
    $env:CITERA_HTTPS = "0"
    if ($Port -eq 0) { $Port = 8000 }
} else {
    $env:CITERA_HTTPS = "1"
    if ($Port -eq 0) { $Port = 8443 }
}

$env:CITERA_PORT = "$Port"
if ($PublicHost -ne "") {
    $env:CITERA_PUBLIC_HOST = $PublicHost
}

# Restart after a crash (exit code other than 0, e.g. a native crash in the GPU libraries) so a
# long analysis queue keeps going; unfinished songs are queued again on start. Ctrl+C stops it.
while ($true) {
    Write-Host "Starting Citera..." -ForegroundColor Yellow
    $ErrorActionPreference = "Continue"
    uv run python -m backend.main
    $code = $LASTEXITCODE
    $ErrorActionPreference = "Stop"
    if ($code -eq 0) { break }
    Write-Host "Citera stopped unexpectedly (exit code $code); restarting in 5 s. See logs/crash.log." -ForegroundColor Red
    Start-Sleep -Seconds 5
}
