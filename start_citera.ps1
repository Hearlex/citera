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

Write-Host "Starting Citera..." -ForegroundColor Yellow
uv run python -m backend.main
