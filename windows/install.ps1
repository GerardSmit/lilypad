param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
$sourceRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$installRoot = Join-Path $env:LOCALAPPDATA 'Programs\Lilypad'
$appRoot = Join-Path $installRoot 'source'
$venvPython = Join-Path $installRoot 'venv\Scripts\python.exe'
$pythonw = Join-Path $installRoot 'venv\Scripts\pythonw.exe'
if ((Test-Path -LiteralPath $installRoot) -and !(Test-Path -LiteralPath (Join-Path $installRoot '.lilypad-source-install'))) {
    throw "Another installation already occupies $installRoot."
}
New-Item -ItemType Directory -Force -Path $installRoot,$appRoot | Out-Null
New-Item -ItemType File -Force -Path (Join-Path $installRoot '.lilypad-source-install') | Out-Null
if (!(Test-Path -LiteralPath $venvPython)) {
    & $Python -m venv (Join-Path $installRoot 'venv')
    if ($LASTEXITCODE) { throw 'Creating the Lilypad Python environment failed.' }
}
& $venvPython -m pip install --disable-pip-version-check -r (Join-Path $PSScriptRoot 'requirements.txt')
if ($LASTEXITCODE) { throw 'Installing the Qt runtime failed.' }
foreach ($dir in 'assets','bin','shell','src','windows') {
    Copy-Item -LiteralPath (Join-Path $sourceRoot $dir) -Destination $appRoot -Recurse -Force -Exclude '__pycache__','*.pyc'
}
Copy-Item -LiteralPath (Join-Path $sourceRoot 'README.md') -Destination $appRoot -Force
$detector = Join-Path $appRoot 'windows\bin\lilypad-regions.exe'
New-Item -Force -ItemType Directory -Path (Split-Path $detector) | Out-Null
& clang.exe -O2 -std=c17 -DLILYPAD_WINDOWS_PIPE -D_CRT_SECURE_NO_WARNINGS (Join-Path $appRoot 'src\lilypad-regions.c') -o $detector
if ($LASTEXITCODE) { throw 'Compiling the original region detector failed.' }
$iconPath = Join-Path $appRoot 'windows\lilypad.ico'
$logoPath = Join-Path $appRoot 'assets\logo.svg'
& $venvPython -c 'import sys; from PySide6.QtGui import QGuiApplication, QIcon; app = QGuiApplication([]); sys.exit(0 if QIcon(sys.argv[1]).pixmap(64, 64).save(sys.argv[2]) else 1)' $logoPath $iconPath
if ($LASTEXITCODE) { throw 'Creating the Start menu icon failed.' }
$menuPath = Join-Path ([Environment]::GetFolderPath('Programs')) 'Lilypad.lnk'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($menuPath)
if ((Test-Path -LiteralPath $menuPath) -and $link.TargetPath -ne $pythonw) {
    throw 'Another application already uses the Lilypad Start shortcut.'
}
$link.TargetPath = $pythonw
$link.Arguments = '"' + (Join-Path $appRoot 'bin\lilypad') + '" region'
$link.WorkingDirectory = $appRoot
$link.IconLocation = $iconPath + ',0'
$link.Description = 'Use the Lilypad picker on the Windows desktop'
$link.Save()
$bashDir = Join-Path $env:USERPROFILE '.local\bin'
$bashCommand = Join-Path $bashDir 'lilypad'
$originalCommand = Join-Path $env:USERPROFILE '.local\share\lilypad\bin\lilypad'
$wrapperText = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'lilypad')).Replace("`r`n", "`n")
$installWrapper = !(Test-Path -LiteralPath $bashCommand)
if (!$installWrapper -and !((Get-Item -LiteralPath $bashCommand).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
    $currentText = [IO.File]::ReadAllText($bashCommand)
    $installWrapper = $currentText -eq $wrapperText -or
        ((Test-Path -LiteralPath $originalCommand) -and $currentText -eq [IO.File]::ReadAllText($originalCommand))
}
if ($installWrapper -and (!(Test-Path -LiteralPath $bashCommand) -or $currentText -cne $wrapperText)) {
    New-Item -ItemType Directory -Force -Path $bashDir | Out-Null
    $tempWrapper = Join-Path $bashDir ([guid]::NewGuid().ToString())
    [IO.File]::WriteAllText($tempWrapper, $wrapperText, (New-Object Text.UTF8Encoding($false)))
    if (Test-Path -LiteralPath $bashCommand) {
        [IO.File]::Replace($tempWrapper, $bashCommand, (Join-Path $installRoot 'previous-command.sh'))
    } else {
        [IO.File]::Move($tempWrapper, $bashCommand)
    }
}
Write-Output "Installed upstream Lilypad with Windows support in $installRoot"
