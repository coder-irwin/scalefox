# Scalefox for Windows: install or repair from THIS unzipped folder. Started by "Setup (Windows).bat".
# Installs only what is missing (Google Chrome: winget first, Google's signed installer as the fallback; Python:
# a private Python 3.12 via the checksum-pinned uv, never touching any other Python), builds the app's Python
# environment, checks that it imports and answers, creates the desktop link and start at login, opens the app.
# Running it again repairs. Your data (%LOCALAPPDATA%\ScalefoxData) is never touched. No admin rights needed.
param(
    [switch]$NoStartup,
    [switch]$NoBrowser,
    [int]$Port = 0,
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Rest
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
. (Join-Path $PSScriptRoot 'common.ps1')

$Here = (Split-Path -Parent $PSScriptRoot).TrimEnd('\')
$Total = 7
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
Initialize-Log (Join-Path (Join-Path (Get-DefaultData) 'logs') 'setup.log')
Add-ScalefoxLog ('==== Scalefox setup started from ' + $Here + ' ====')

function Stop-Setup([string]$Why) {
    Write-Fail $Why
    Write-Host ''
    Write-Host ('Nothing you saved was changed. The full log is in ' + $script:LogFile)
    exit 1
}

try {
    Write-Host ''
    Write-Host 'Scalefox setup' -ForegroundColor Green
    Write-Host '=============='

    # ------------------------------------------------------------------------------------------------ 1
    Write-Step 1 $Total 'Checking this folder'
    $bad = Get-BadLocationReason $Here @('VERSION', 'installer\install.py', 'updater\update.py', 'windows\setup.ps1')
    if ($bad) { Stop-Setup $bad }
    $Version = Get-FolderVersion $Here
    if (-not (ConvertTo-Version $Version)) { Stop-Setup ('The VERSION file in ' + $Here + ' does not hold a version like 1.2.3.') }
    $InstallPath = Get-DefaultHome
    $DataPath = Get-DefaultData
    if ((Test-PathInside $Here $InstallPath) -or (Test-PathInside $Here $DataPath)) {
        Stop-Setup ('This folder is inside the Scalefox program or data folder. Extract the downloaded ZIP to another ' +
                    'place, for example your Downloads folder, and run "Setup (Windows).bat" from there.')
    }
    Write-Info ('Scalefox version in this folder: ' + $Version)
    Write-Info ('Program folder: ' + $InstallPath)
    Write-Info ('Data folder:    ' + $DataPath + '  (kept on every repair and update)')

    # ------------------------------------------------------------------------------------------------ 2
    Write-Step 2 $Total 'Checking Windows'
    if (-not [System.Environment]::Is64BitOperatingSystem) { Stop-Setup 'Scalefox needs 64-bit Windows 10 or 11.' }
    $os = [System.Environment]::OSVersion.Version
    if ($os.Major -lt 10) { Stop-Setup ('Scalefox needs Windows 10 or 11 (this is Windows ' + $os + ').') }
    Write-Info ('Windows ' + $os + ', PowerShell ' + $PSVersionTable.PSVersion)
    try {
        $drive = (Get-Item -LiteralPath (Get-LocalAppData)).PSDrive
        $freeGb = [math]::Round($drive.Free / 1GB, 1)
        Write-Info ('Free space on ' + $drive.Name + ': ' + $freeGb + ' GB')
        if ($drive.Free -lt 2GB) { Stop-Setup ('Only ' + $freeGb + ' GB is free on drive ' + $drive.Name + ': Scalefox needs about 2 GB. Free some space and run setup again.') }
    } catch {
        Write-Warn 'Could not read the free disk space; continuing.'
    }

    # ------------------------------------------------------------------------------------------------ 3
    Write-Step 3 $Total 'Checking Google Chrome'
    $chrome = Find-Chrome
    if ($chrome) {
        Write-Info ('Found: ' + $chrome)
    } else {
        $wg = Get-Command 'winget' -ErrorAction SilentlyContinue
        if ($wg) {
            Write-Info 'Google Chrome is missing: installing it with winget (1-3 minutes) ...'
            $rc = Invoke-Native $wg.Source @('install', '--id', 'Google.Chrome', '--exact', '--silent', '--scope', 'user',
                                             '--accept-package-agreements', '--accept-source-agreements')
            Add-ScalefoxLog ('winget exit ' + $rc)
            Update-SessionPath
            $chrome = Find-Chrome
        } else {
            Write-Info 'winget is not available on this PC.'
        }
        if ($chrome) {
            Write-Info ('Installed: ' + $chrome)
        } else {
            Write-Info "Next the installer downloads Google's own Chrome installer (it checks Google's signature first)."
        }
    }

    # ------------------------------------------------------------------------------------------------ 4
    Write-Step 4 $Total 'Checking Python'
    $py = Find-Python39
    if ($py) {
        Write-Info ('Using the Python already on this PC: ' + $py.Exe + ' ' + ($py.Pre -join ' '))
    } else {
        Write-Info 'No Python 3.9+ here: the installer gets its own private Python 3.12 (other programs are not affected).'
    }

    # ------------------------------------------------------------------------------------------------ 5
    Write-Step 5 $Total 'Installing Scalefox (program files, Python packages, desktop link, start at login)'
    $source = $Here
    if (Test-Path -LiteralPath (Join-Path $Here '.git')) {
        # a git checkout: install exactly this folder's code, not the newest git tag
        $source = Join-Path (Get-LocalAppData) 'ScalefoxSetup\source'
        Write-Info ('Copying the code (without .git) to ' + $source)
        $rc = Invoke-Native 'robocopy' @($Here, $source, '/MIR', '/XD', '.git', 'node_modules', '__pycache__', '.venv', 'venv',
                                         '/NFL', '/NDL', '/NJH', '/NJS', '/NP')
        if ($rc -ge 8) { Stop-Setup ('Could not copy the code to ' + $source + ' (robocopy exit ' + $rc + ').') }
    }
    $installArgs = @('--source', $source, '--tag', ('v' + $Version), '--no-browser')
    if ($NoStartup) { $installArgs += '--no-autostart' }
    if ($Port -gt 0) { $installArgs += @('--port', [string]$Port) }
    if ($Rest) { $installArgs += $Rest }
    Add-ScalefoxLog ('install.py ' + ($installArgs -join ' '))
    if ($py) {
        $rc = Invoke-Native $py.Exe ($py.Pre + @((Join-Path $Here 'installer\install.py')) + $installArgs)
    } else {
        $rc = Invoke-Native 'powershell.exe' (@('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                                               (Join-Path $Here 'installer\bootstrap_windows.ps1')) + $installArgs)
    }
    if ($rc -ne 0) {
        Stop-Setup ('The installer stopped (exit ' + $rc + '). The reason is printed above and in ' +
                    (Join-Path $InstallPath 'installer.log') + '. Fix it and run "Setup (Windows).bat" again: it repairs.')
    }

    # ------------------------------------------------------------------------------------------------ 6
    Write-Step 6 $Total 'Checking that Scalefox works'
    $tag = 'v' + $Version
    $venvPy = Join-Path $InstallPath ('venv-' + $tag + '\Scripts\python.exe')
    if (-not (Test-Path -LiteralPath $venvPy)) { $venvPy = Join-Path $InstallPath 'venv\Scripts\python.exe' }
    if (Test-Path -LiteralPath $venvPy) {
        $ok = Test-Native $venvPy @('-c', 'import flask, waitress, selenium, openpyxl, pandas, requests')
        if (-not $ok) { Stop-Setup ('The Python packages of Scalefox do not load (' + $venvPy + '). Run "Setup (Windows).bat" again.') }
        Write-Info 'Python packages load: OK'
    } else {
        Write-Warn ('No app Python found at ' + $venvPy + '; relying on the health check.')
    }
    $appPort = Get-AppPort $DataPath
    $seen = Wait-HealthVersion $appPort $Version 120
    if ((Get-PlainVersion $seen) -ne $Version) {
        if ($seen) { Stop-Setup ('Scalefox answers on port ' + $appPort + ' but reports version ' + $seen + ', not ' + $Version + '.') }
        Stop-Setup ('Scalefox does not answer on http://127.0.0.1:' + $appPort + ' . See ' + (Join-Path $DataPath 'logs') + '.')
    }
    Write-Info ('Scalefox ' + $seen + ' answers on http://127.0.0.1:' + $appPort)

    # ------------------------------------------------------------------------------------------------ 7
    Write-Step 7 $Total 'Finishing'
    $note = Write-LocationNote $InstallPath $DataPath
    if ($note) { Write-Info ('Location note: ' + $note) } else { Write-Warn 'Could not write the location note.' }
    if (-not $NoBrowser) {
        try {
            Start-Process ('http://127.0.0.1:' + $appPort + '/')
            Write-Info 'Opened Scalefox in your browser.'
        } catch {
            Write-Warn ('Open http://127.0.0.1:' + $appPort + ' in your browser.')
        }
    }
    Write-Host ''
    Write-Host ('DONE: Scalefox ' + $Version + ' is installed and running: http://127.0.0.1:' + $appPort) -ForegroundColor Green
    Write-Host 'Use the "Scalefox" link on the desktop to open it. It starts by itself when you log in.'
    Write-Host 'Sign in to your store accounts yourself in Account Setup; Scalefox never asks for passwords here.'
    Add-ScalefoxLog ('==== setup finished OK: ' + $Version + ' on port ' + $appPort + ' ====')
    exit 0
} catch {
    Stop-Setup ('Unexpected error: ' + $_.Exception.Message)
}
