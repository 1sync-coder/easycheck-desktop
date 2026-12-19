# Builds dist\EasyCheck.exe and dist\EasyCheck-Setup-<version>.exe for Windows, using the live
# EasyCheck service. Needs Python 3.10+ and Inno Setup 6.3+.
#   powershell -ExecutionPolicy Bypass -File build.ps1
# The installer isn't code-signed: Windows SmartScreen warns about it until it is.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
if (-not (Test-Path .venv)) { & $python -m venv .venv }
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -q --upgrade pip
& $python -m pip install -q -r requirements.txt pyinstaller
if ($LASTEXITCODE) { throw "Installing the packages failed." }

$iscc = @($env:ISCC, (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") |
        Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $iscc) { throw "Install Inno Setup 6.3 or newer from jrsoftware.org first." }

$version = & $python -c "from version import VERSION; print(VERSION)"
$config = Get-Content service_config.json -Raw | ConvertFrom-Json
$config.api_url = "https://api.easycheckapp.com"
$config.site_url = "https://easycheckapp.com"
New-Item -ItemType Directory -Force build\release | Out-Null
[IO.File]::WriteAllText("$PSScriptRoot\build\release\service_config.json", ($config | ConvertTo-Json))

& $python -m unittest discover -s tests
if ($LASTEXITCODE) { throw "The tests failed." }
& $python -m PyInstaller --noconfirm --clean --onefile --windowed --name EasyCheck --icon icon.ico `
  --add-data "build\release\service_config.json;." easycheck.py
if ($LASTEXITCODE) { throw "The build failed." }
& $iscc /Q "/DAppVersion=$version" "/FEasyCheck-Setup-$version" installer.iss
if ($LASTEXITCODE) { throw "The installer failed." }
Write-Host "Made dist\EasyCheck-Setup-$version.exe"
(Get-FileHash "dist\EasyCheck-Setup-$version.exe" -Algorithm SHA256).Hash.ToLower()
