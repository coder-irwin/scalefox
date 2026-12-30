# Scalefox for Windows: update an installed Scalefox from THIS newly downloaded and unzipped folder.
# Started by "Update (Windows).bat". No internet needed. The update itself is done by Scalefox's own updater
# (updater\update.py, the same one the in-app Update button uses): it waits while an order is running, backs up
# the data, copies the program files of the new version next to the old one, installs its Python packages, tests
# it on a spare port, stops the app, switches, starts it and checks the version. ANY failure puts the old version
# back automatically and starts it again. Your data is never replaced.
param(
    [int]$WaitBusyMinutes = 30,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
. (Join-Path $PSScriptRoot 'common.ps1')

$Here = (Split-Path -Parent $PSScriptRoot).TrimEnd('\')
$Total = 7
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

function Stop-Update([string]$Why) {
    Write-Fail $Why
    Write-Host ''
    if ($script:LogFile) { Write-Host ('The log is in ' + $script:LogFile) }
    exit 1
}

try {
    Write-Host ''
    Write-Host 'Scalefox update' -ForegroundColor Green
    Write-Host '==============='

    # ------------------------------------------------------------------------------------------------ 1
    Write-Step 1 $Total 'Checking this new folder'
    $bad = Get-BadLocationReason $Here @('VERSION', 'updater\update.py', 'installer\launcher.py', 'windows\update.ps1')
    if ($bad) { Stop-Update $bad }
    $NewVersion = Get-FolderVersion $Here
    if (-not (ConvertTo-Version $NewVersion)) { Stop-Update ('The VERSION file in ' + $Here + ' does not hold a version like 1.2.3.') }
    Write-Info ('New version in this folder: ' + $NewVersion)

    # ------------------------------------------------------------------------------------------------ 2
    Write-Step 2 $Total 'Finding your Scalefox install'
    $inst = Find-ScalefoxInstall
    if (-not $inst) {
        Stop-Update ('No Scalefox install was found on this PC. To install Scalefox for the first time, double-click ' +
                     '"Setup (Windows).bat" in this folder instead.')
    }
    $InstallPath = $inst.Path
    $DataPath = $inst.Data
    if (-not $DataPath) { $DataPath = Get-DefaultData }
    Initialize-Log (Join-Path (Join-Path $DataPath 'logs') 'update.log')
    Add-ScalefoxLog ('==== update script started from ' + $Here + ' ====')
    if ((Test-PathInside $Here $InstallPath) -or (Test-PathInside $Here $DataPath)) {
        Stop-Update ('This folder is inside the installed Scalefox. Extract the NEW download to another place, for ' +
                     'example your Downloads folder, and run "Update (Windows).bat" from there.')
    }
    $OldVersion = Get-InstalledVersion $InstallPath
    Write-Info ('Found by:       ' + $inst.How)
    Write-Info ('Program folder: ' + $InstallPath)
    Write-Info ('Data folder:    ' + $DataPath)
    Write-Info ('Version:        ' + $OldVersion + '  ->  ' + $NewVersion)

    # ------------------------------------------------------------------------------------------------ 3
    Write-Step 3 $Total 'Comparing versions'
    $old = ConvertTo-Version $OldVersion
    $new = ConvertTo-Version $NewVersion
    if ($old -and ($new -eq $old)) {
        Write-Info ('Scalefox ' + $OldVersion + ' is already installed. Nothing to do.')
        Add-ScalefoxLog 'already up to date'
        exit 0
    }
    if ($old -and ($new -lt $old)) {
        Stop-Update ('This folder holds an OLDER version (' + $NewVersion + ') than the installed one (' + $OldVersion +
                     '). Download the newest Scalefox, or use the in-app Update button.')
    }
    Write-Info ('Updating ' + $OldVersion + ' -> ' + $NewVersion)

    # ------------------------------------------------------------------------------------------------ 4
    Write-Step 4 $Total 'Getting ready'
    $candidates = @((Join-Path $InstallPath 'launcher-venv\Scripts\python.exe'))
    if ($OldVersion) { $candidates += (Join-Path $InstallPath ('venv-v' + $OldVersion + '\Scripts\python.exe')) }
    $candidates += (Join-Path $InstallPath 'venv\Scripts\python.exe')
    # the install's private Python itself (when Smart App Control blocks the venv launchers)
    foreach ($pp in @(Get-ChildItem -LiteralPath (Join-Path $InstallPath 'python') -Filter 'python.exe' -Recurse -Depth 3 -ErrorAction SilentlyContinue)) {
        $candidates += $pp.FullName
    }
    $Python = $null
    $PyPre = @()
    foreach ($c in $candidates) {
        if ((Test-Path -LiteralPath $c) -and (Test-Native $c @('-c', 'import sys'))) { $Python = $c; break }
    }
    if (-not $Python) {
        $found = Find-Python39
        if ($found) { $Python = $found.Exe; $PyPre = $found.Pre }
    }
    if (-not $Python) {
        Stop-Update ('The Python of the installed Scalefox does not start. Run "Setup (Windows).bat" from this folder ' +
                     'instead: it repairs the install and keeps your data.')
    }
    Write-Info ('Python for the updater: ' + $Python)
    $appPort = Get-AppPort $DataPath
    $running = Get-HealthVersion $appPort 5
    if ($running) { Write-Info ('Scalefox ' + $running + ' is running on port ' + $appPort + '.') } else { Write-Info ('Scalefox is not running now (port ' + $appPort + ').') }

    # ------------------------------------------------------------------------------------------------ 5
    Write-Step 5 $Total 'Updating (waits for a running order, backs up, installs, tests; undoes itself on any problem)'
    Write-Info 'This takes 2-10 minutes. Do not close this window.'
    $env:SCALEFOX_HOME = $InstallPath
    $env:SCALEFOX_DATA_DIR = $DataPath
    $updArgs = $PyPre + @((Join-Path $Here 'updater\update.py'), '--apply', '--from-folder', $Here,
                          '--wait-busy', [string]($WaitBusyMinutes * 60))
    Add-ScalefoxLog ('updater: ' + $Python + ' ' + ($updArgs -join ' '))
    $rc = Invoke-Native $Python $updArgs
    Add-ScalefoxLog ('updater exit ' + $rc)
    if ($rc -eq 2) {
        Stop-Update ('The update did not start (reason above): nothing was changed and Scalefox ' + $OldVersion +
                     ' keeps running. If an order is still running, run "Update (Windows).bat" again when it is done.')
    }
    if ($rc -eq 1) {
        Stop-Update ('The update to ' + $NewVersion + ' failed and was undone automatically: Scalefox ' + $OldVersion +
                     ' is running again with your data as before. The reason is above and in the log.')
    }
    if ($rc -ne 0) {
        Stop-Update ('The update failed and could not be fully undone (exit ' + $rc + '). Run "Setup (Windows).bat" ' +
                     'from this folder: it repairs the install and keeps your data. Then send the logs from the app.')
    }

    # ------------------------------------------------------------------------------------------------ 6
    Write-Step 6 $Total 'Checking the new version'
    $appPort = Get-AppPort $DataPath
    $seen = Wait-HealthVersion $appPort $NewVersion 180
    if ((Get-PlainVersion $seen) -ne $NewVersion) {
        Stop-Update ('The updater finished, but the app on port ' + $appPort + ' reports "' + $seen + '" instead of ' +
                     $NewVersion + '. Restart the PC; if it stays like this, run "Setup (Windows).bat" from this folder.')
    }
    Write-Info ('Scalefox ' + $seen + ' answers on http://127.0.0.1:' + $appPort)

    # ------------------------------------------------------------------------------------------------ 7
    Write-Step 7 $Total 'Finishing'
    $note = Write-LocationNote $InstallPath $DataPath
    if ($note) { Write-Info ('Location note: ' + $note) }
    if (-not $NoBrowser) {
        try { Start-Process ('http://127.0.0.1:' + $appPort + '/') } catch { Write-Warn ('Open http://127.0.0.1:' + $appPort) }
    }
    Write-Host ''
    Write-Host ('DONE: Scalefox is updated ' + $OldVersion + ' -> ' + $NewVersion + ' and running. Your data is as before.') -ForegroundColor Green
    Write-Host 'You can delete this downloaded folder now.'
    Add-ScalefoxLog ('==== update script finished OK: ' + $OldVersion + ' -> ' + $NewVersion + ' ====')
    exit 0
} catch {
    Stop-Update ('Unexpected error: ' + $_.Exception.Message)
}
