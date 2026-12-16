# BOND Standalone End-User Builder & Deployer (C:\Bond + Desktop\Bond)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$py = ".\.venv\Scripts\python.exe"

Write-Host "[1/5] Generating Bond 007 icon..." -ForegroundColor Cyan
& $py generate_icon.py

Write-Host "[2/5] Ensuring PyInstaller is installed..." -ForegroundColor Cyan
$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $py -c "import PyInstaller" 2>$null
$hasPyInstaller = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $prevPref
if (-not $hasPyInstaller) {
    & $py -m pip install -q pyinstaller
}

Write-Host "[3/5] Building standalone dependency-free Bond.exe..." -ForegroundColor Cyan
& $py -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name "Bond" `
    --icon "bond\ui\bond.ico" `
    --add-data "bond\ui\index.html;bond\ui" `
    --add-data "bond\ui\phone.html;bond\ui" `
    --add-data "bond\ui\vr.html;bond\ui" `
    --add-data "bond\ui\bond.ico;bond\ui" `
    --collect-all "webview" `
    --collect-all "segno" `
    --collect-all "onnxruntime" `
    --hidden-import "numpy" `
    --hidden-import "PIL" `
    --hidden-import "PIL.Image" `
    --hidden-import "aiohttp" `
    --hidden-import "serial.tools.list_ports" `
    --hidden-import "bond.paths" `
    --hidden-import "bond.panorama" `
    --hidden-import "bond.depth3d" `
    --hidden-import "bond.protocol" `
    --hidden-import "bond.serial_bridge" `
    --hidden-import "bond.controller" `
    --hidden-import "bond.tunnel" `
    --hidden-import "bond.server" `
    --hidden-import "bond.ui.app" `
    run_bond.py

if (-not (Test-Path "dist\Bond\Bond.exe")) {
    throw "Bond.exe build failed!"
}

function Deploy-BondPackage($targetDir) {
    Write-Host "Deploying clean Bond package to $targetDir ..." -ForegroundColor Green
    Stop-Process -Name "Bond" -Force -ErrorAction SilentlyContinue
    Stop-Process -Name "cloudflared" -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 300
    New-Item -ItemType Directory -Force -Path $targetDir | Out-Null
    New-Item -ItemType Directory -Force -Path "$targetDir\photos" | Out-Null
    New-Item -ItemType Directory -Force -Path "$targetDir\sounds" | Out-Null
    New-Item -ItemType Directory -Force -Path "$targetDir\videos" | Out-Null
    New-Item -ItemType Directory -Force -Path "$targetDir\models" | Out-Null

    # Copy Bond.exe + _internal cleanly while preserving user's photos & sounds
    Copy-Item -Path "dist\Bond\Bond.exe" -Destination "$targetDir\Bond.exe" -Force
    if (Test-Path "$targetDir\_internal") {
        Remove-Item -Path "$targetDir\_internal" -Recurse -Force
    }
    Copy-Item -Path "dist\Bond\_internal" -Destination "$targetDir\_internal" -Recurse -Force

    # Copy clean user guide & Android APK (if built)
    Copy-Item -Path "docs\BAGLANTI_REHBERI.md" -Destination "$targetDir\BAGLANTI_REHBERI.md" -Force
    if (Test-Path "android\app\build\outputs\apk\release\app-release.apk") {
        Copy-Item -Path "android\app\build\outputs\apk\release\app-release.apk" -Destination "$targetDir\Bond.apk" -Force
    }
    $fwDst = "$targetDir\firmware"
    if (Test-Path $fwDst) { Remove-Item -Path $fwDst -Recurse -Force }
    New-Item -ItemType Directory -Force -Path "$fwDst\include","$fwDst\src\robot" | Out-Null
    Copy-Item -Path "firmware\platformio.ini" -Destination "$fwDst\platformio.ini" -Force
    Copy-Item -Path "firmware\include\bond_protocol.h" -Destination "$fwDst\include\bond_protocol.h" -Force
    Copy-Item -Path "firmware\src\robot\*" -Destination "$fwDst\src\robot\" -Force
    if (Test-Path "firmware_bin\bond_robot.bin") {
        Copy-Item -Path "firmware_bin\bond_robot.bin" -Destination "$fwDst\bond_robot.bin" -Force
    }

    # Preserve any existing photos or sounds from dev workspace
    if (Test-Path "photos") {
        Copy-Item -Path "photos\*" -Destination "$targetDir\photos\" -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path "sounds") {
        Copy-Item -Path "sounds\*" -Destination "$targetDir\sounds\" -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path "videos") {
        Copy-Item -Path "videos\*" -Destination "$targetDir\videos\" -Recurse -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path "models\depth_anything_v2_small.onnx") {
        Copy-Item -Path "models\depth_anything_v2_small.onnx" -Destination "$targetDir\models\depth_anything_v2_small.onnx" -Force
    }
    if (Test-Path "cloudflared.exe") {
        Copy-Item -Path "cloudflared.exe" -Destination "$targetDir\cloudflared.exe" -Force
    }
}

Write-Host "[4/5] Deploying master clean copy to C:\Bond..." -ForegroundColor Cyan
Deploy-BondPackage "C:\Bond"

Write-Host "[5/5] Deploying end-user copy to Desktop\Bond and updating BOND shortcut..." -ForegroundColor Cyan
$desktopBond = "$env:USERPROFILE\Desktop\Bond"
Deploy-BondPackage $desktopBond

$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut("$env:USERPROFILE\Desktop\BOND.lnk")
$lnk.TargetPath = "$desktopBond\Bond.exe"
$lnk.WorkingDirectory = $desktopBond
$lnk.IconLocation = "$desktopBond\_internal\bond\ui\bond.ico"
$lnk.Description = "BOND // 007 Recon Robot"
$lnk.Save()

Write-Host "ALL DONE! Bond.exe deployed to C:\Bond and Desktop\Bond!" -ForegroundColor Green
