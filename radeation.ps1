# Windows launcher for the desktop editor. Linux uses ./radeation.
$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    # "py" is the Windows Python launcher, which works when "python" is not on PATH.
    $system = if (Get-Command py -ErrorAction SilentlyContinue) { 'py' } else { 'python' }
    & $system -m venv (Join-Path $PSScriptRoot '.venv')
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
}
$requirements = @(Get-Content (Join-Path $PSScriptRoot 'requirements-qt.txt'))
# Run pip only for lines that its last run did not cover.
$marker = Join-Path $PSScriptRoot '.venv\.requirements-installed'
$installed = @(if (Test-Path $marker) { Get-Content $marker })
if ($requirements | Where-Object { $installed -cnotcontains $_ }) {
    & $python -m pip install $requirements
    if ($LASTEXITCODE) {  # Only the emulator test needs Unicorn. The next start tries again.
        & $python -m pip install ($requirements -notmatch '^unicorn')
        if ($LASTEXITCODE) { exit $LASTEXITCODE }
    } else {
        Set-Content $marker $requirements
    }
}
# Environment changes outlive a script in PowerShell, so restore them afterwards.
$pythonPath, $pythonUtf8 = $env:PYTHONPATH, $env:PYTHONUTF8
try {
    $env:PYTHONPATH = (@($PSScriptRoot, $env:PYTHONPATH) | Where-Object { $_ }) -join ';'
    $env:PYTHONUTF8 = '1'
    & $python -m radeation_qt @args
} finally {
    $env:PYTHONPATH, $env:PYTHONUTF8 = $pythonPath, $pythonUtf8
}
exit $LASTEXITCODE
