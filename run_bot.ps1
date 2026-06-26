param(
    [switch]$WithOcr,
    [switch]$Reinstall
)

$ErrorActionPreference = "Stop"

$DepsMarker = if ($WithOcr) { ".\.venv\.deps-ocr-installed" } else { ".\.venv\.deps-installed" }
$RequirementsFile = if ($WithOcr) { "requirements-ocr.txt" } else { "requirements.txt" }

if (-not (Test-Path -LiteralPath ".\.env")) {
    Copy-Item -LiteralPath ".\.env.example" -Destination ".\.env"
    Write-Host "Created .env from .env.example."
    Write-Host "Add TELEGRAM_BOT_TOKEN to .env, then run .\run_bot.ps1 again."
    exit 1
}

if (-not (Test-Path -LiteralPath ".\.venv\Scripts\python.exe")) {
    Write-Host "Creating Python virtual environment..."
    python -m venv .venv
}

if ($Reinstall -or -not (Test-Path -LiteralPath $DepsMarker)) {
    Write-Host "Installing Python dependencies..."
    .\.venv\Scripts\python.exe -m pip install -r $RequirementsFile
    New-Item -ItemType File -Force -Path $DepsMarker | Out-Null
}

Write-Host "Starting Autoreports bot..."
.\.venv\Scripts\python.exe main.py
