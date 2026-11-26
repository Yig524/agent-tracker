$ErrorActionPreference = "Stop"
$workDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath("Desktop")
$lnkPath = Join-Path $desktop "Agent Tracker.lnk"

$realPy = (& python -c "import sys, os; p = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'); print(p if os.path.exists(p) else sys.executable)").Trim()
if (-not $realPy -or -not (Test-Path $realPy)) {
    throw "Could not locate pythonw.exe / python.exe"
}

$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($lnkPath)
$shortcut.TargetPath = $realPy
$shortcut.Arguments = "`"$workDir\app.py`""
$shortcut.WorkingDirectory = $workDir
$shortcut.Description = "Agent Tracker - 多端项目活动统计"
$shortcut.IconLocation = "$env:SystemRoot\System32\SHELL32.dll,21"
$shortcut.Save()

Write-Output "Created shortcut: $lnkPath -> $realPy `"$workDir\app.py`""
