param(
    [switch]$WithOcr,
    [switch]$Reinstall
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$DepsMarker = if ($WithOcr) { ".\.venv\.deps-ocr-installed" } else { ".\.venv\.deps-installed" }
$RequirementsFile = if ($WithOcr) { "requirements-ocr.txt" } else { "requirements.txt" }

if (-not (Test-Path -LiteralPath ".\.env")) {
    Copy-Item -LiteralPath ".\.env.example" -Destination ".\.env"
    Write-Host "Создан .env из .env.example. Заполните TELEGRAM_BOT_TOKEN и запустите скрипт снова."
    exit 1
}

if (-not (Test-Path -LiteralPath ".\.venv\Scripts\python.exe")) {
    Write-Host "Создаю виртуальное окружение Python..."
    python -m venv .venv
}

if ($Reinstall -or -not (Test-Path -LiteralPath $DepsMarker)) {
    Write-Host "Устанавливаю зависимости Python..."
    .\.venv\Scripts\python.exe -m pip install -r $RequirementsFile
    New-Item -ItemType File -Force -Path $DepsMarker | Out-Null
}

Write-Host "Запускаю Autoreports bot..."
.\.venv\Scripts\python.exe -u main.py
