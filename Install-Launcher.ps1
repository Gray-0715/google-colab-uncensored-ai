# Run from an extracted folder on the destination Windows PC.
$ErrorActionPreference = 'Stop'
$installRoot = $PSScriptRoot
$python = Join-Path $installRoot 'venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    py -3.12 -m venv (Join-Path $installRoot 'venv')
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 could not create the environment.' }
}
& $python -m pip install -r (Join-Path $installRoot 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }

$programs = [Environment]::GetFolderPath('Programs')
$shortcutPath = Join-Path $programs 'Muse Colab.lnk'
$entry = Join-Path $installRoot 'workspace\colab_gpu_tray.py'
$icon = Join-Path $installRoot 'workspace\colab_gpu.ico'
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($shortcutPath)
$link.TargetPath = Join-Path $installRoot 'venv\Scripts\pythonw.exe'
$link.Arguments = '"' + $entry + '"'
$link.WorkingDirectory = Join-Path $installRoot 'workspace'
$link.IconLocation = "$icon,0"
$link.Description = 'Muse Colab launcher'
$link.Save()
Write-Host "Created $shortcutPath"
