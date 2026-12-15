# Call translator setup: Python env, packages, Whisper models, VB-Cable check, desktop shortcuts.
# Safe to run again at any time (it only adds what is missing).

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
$env:PYTHONWARNINGS = "ignore"

function Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }

# 1. Python
Step "Checking Python"
$python = $null
foreach ($v in @("3.11", "3.12", "3.10")) {
    try { $p = & py "-$v" -c "import sys; print(sys.executable)" 2>$null; if ($LASTEXITCODE -eq 0 -and $p) { $python = $p.Trim(); break } } catch {}
}
if (-not $python) {
    try { $p = & python -c "import sys; print(sys.executable) if (3,10) <= sys.version_info[:2] <= (3,12) else None" 2>$null; if ($p -and $p.Trim() -ne "None") { $python = $p.Trim() } } catch {}
}
if (-not $python) {
    Write-Host "Python 3.10-3.12 not found. Install Python 3.11 from https://www.python.org/downloads/ (tick 'Add to PATH') and run SETUP.bat again." -ForegroundColor Red
    exit 1
}
Write-Host "Using $python"

# 2. Virtual environment + packages
Step "Installing packages (first time takes a few minutes)"
$venvPy = Join-Path $here ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) { & $python -m venv (Join-Path $here ".venv") }
& $venvPy -m pip install -q --upgrade pip
& $venvPy -m pip install -q -r (Join-Path $here "requirements.txt")
if ($LASTEXITCODE -ne 0) { Write-Host "Package install failed." -ForegroundColor Red; exit 1 }

# 2b. Your own voice in English (optional feature): PyTorch for the processor, and the voice converter model
Step "Installing what your own voice needs (once, about 300 MB)"
& $venvPy -c "import torch" 2>$null
if ($LASTEXITCODE -ne 0) { & $venvPy -m pip install -q torch --index-url https://download.pytorch.org/whl/cpu }
$model = Join-Path $here "voz_propia\modelo"
New-Item -ItemType Directory -Force $model | Out-Null
foreach ($f in @("config.json", "checkpoint.pth")) {
    $target = Join-Path $model $f
    if (-not (Test-Path $target)) {
        Write-Host "  downloading $f ..."
        Invoke-WebRequest "https://huggingface.co/myshell-ai/OpenVoiceV2/resolve/main/converter/$f" -OutFile $target -UseBasicParsing
    }
}

# 3. Whisper models (download now so the first call starts fast)
Step "Downloading speech models (once)"
$cfg = Get-Content (Join-Path $here "config.json") -Raw | ConvertFrom-Json
$models = @($cfg.spanish_model, $cfg.english_model) | Select-Object -Unique
foreach ($m in $models) {
    Write-Host "  $m ..."
    & $venvPy -c "from faster_whisper import WhisperModel; WhisperModel('$m', device='cpu', compute_type='int8')"
    if ($LASTEXITCODE -ne 0) { Write-Host "Could not download model $m." -ForegroundColor Red; exit 1 }
}

# 4. Desktop shortcuts
Step "Creating desktop shortcuts"
$desktop = [Environment]::GetFolderPath("Desktop")
$shell = New-Object -ComObject WScript.Shell
$links = @(
    @{ Name = "Traductor - Panel"; Target = ".venv\Scripts\pythonw.exe"; Args = "panel.py"; Icon = "$env:SystemRoot\System32\SndVol.exe,0" },
    @{ Name = "Traductor ON-OFF"; Target = "TRADUCTOR_ON_OFF.bat"; Icon = "$env:SystemRoot\System32\SndVol.exe,0" },
    @{ Name = "Traductor - Cerrar"; Target = "DESACTIVAR.bat"; Icon = "$env:SystemRoot\System32\shell32.dll,27" },
    @{ Name = "Traductor - Configurar"; Target = "config.json"; Icon = "$env:SystemRoot\System32\imageres.dll,109" }
)
foreach ($l in $links) {
    $lnk = $shell.CreateShortcut((Join-Path $desktop "$($l.Name).lnk"))
    $lnk.TargetPath = Join-Path $here $l.Target
    $lnk.Arguments = [string]$l.Args
    $lnk.WorkingDirectory = $here
    $lnk.IconLocation = $l.Icon
    $lnk.Save()
    Write-Host "  $($l.Name)"
}

# 5. Device check (VB-Cable, mic, headphones)
Step "Checking audio devices"
& $venvPy (Join-Path $here "iniciar.py") --comprobar
if ($LASTEXITCODE -ne 0) {
    Write-Host "`nSetup finished, but fix the item(s) above before using the translator." -ForegroundColor Yellow
    exit 1
}

Write-Host "`nSetup complete. Use the 'Traductor - Panel' icon on your desktop." -ForegroundColor Green
