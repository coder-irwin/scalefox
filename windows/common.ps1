# Scalefox: shared helpers for windows\setup.ps1 and windows\update.ps1 (dot-sourced, never run on its own).
# Rules for every Windows script here: pure ASCII, CRLF line endings, Windows PowerShell 5.1 syntax only
# (no ?: ?? && || ternaries), every path quoted, nothing deleted outside the Scalefox folders, no passwords.

$script:LogFile = $null
$script:AppName = 'Scalefox'
$script:DefaultPort = 5077

function Initialize-Log([string]$Path) {
    $script:LogFile = $Path
    try {
        $dir = Split-Path -Parent $Path
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
    } catch {
        $script:LogFile = $null
    }
}

function Add-ScalefoxLog([string]$Text) {
    if (-not $script:LogFile) { return }
    $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $Text + "`r`n"
    try {
        [System.IO.File]::AppendAllText($script:LogFile, $line, (New-Object System.Text.UTF8Encoding($false)))
    } catch {
        Write-Verbose ('a log that cannot be written must never stop the install or the update: ' + $_.Exception.Message)
    }
}

function Write-Step([int]$N, [int]$Total, [string]$Text) {
    Write-Host ''
    Write-Host ('[' + $N + '/' + $Total + '] ' + $Text) -ForegroundColor Cyan
    Add-ScalefoxLog ('[' + $N + '/' + $Total + '] ' + $Text)
}

function Write-Info([string]$Text) {
    Write-Host ('      ' + $Text)
    Add-ScalefoxLog ('      ' + $Text)
}

function Write-Warn([string]$Text) {
    Write-Host ('      NOTE: ' + $Text) -ForegroundColor Yellow
    Add-ScalefoxLog ('      NOTE: ' + $Text)
}

function Write-Fail([string]$Text) {
    Write-Host ''
    Write-Host ('PROBLEM: ' + $Text) -ForegroundColor Red
    Add-ScalefoxLog ('PROBLEM: ' + $Text)
}

function Get-LocalAppData {
    if ($env:LOCALAPPDATA) { return $env:LOCALAPPDATA.TrimEnd('\') }
    return (Join-Path $env:USERPROFILE 'AppData\Local')
}

function Get-DefaultHome {
    if ($env:SCALEFOX_HOME) { return $env:SCALEFOX_HOME.TrimEnd('\') }
    return (Join-Path (Get-LocalAppData) 'Scalefox')
}

function Get-DefaultData {
    if ($env:SCALEFOX_DATA_DIR) { return $env:SCALEFOX_DATA_DIR.TrimEnd('\') }
    return (Join-Path (Get-LocalAppData) 'ScalefoxData')
}

function Get-LocationNotePath {
    if ($env:SCALEFOX_LOCATION_DIR) { return (Join-Path $env:SCALEFOX_LOCATION_DIR 'install_path.txt') }
    return (Join-Path (Join-Path (Get-LocalAppData) 'Scalefox') 'install_path.txt')
}

function Write-LocationNote([string]$InstallPath, [string]$DataPath) {
    $note = Get-LocationNotePath
    try {
        $dir = Split-Path -Parent $note
        if (-not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Force -Path $dir | Out-Null }
        $text = $InstallPath + "`n" + 'data=' + $DataPath + "`n"
        [System.IO.File]::WriteAllText($note, $text, (New-Object System.Text.UTF8Encoding($false)))
        return $note
    } catch {
        return $null
    }
}

function Test-SamePath([string]$A, [string]$B) {
    if (-not $A -or -not $B) { return $false }
    try {
        $fa = [System.IO.Path]::GetFullPath($A).TrimEnd('\')
        $fb = [System.IO.Path]::GetFullPath($B).TrimEnd('\')
        return ($fa -ieq $fb)
    } catch {
        return $false
    }
}

function Test-PathInside([string]$Child, [string]$Parent) {
    if (-not $Child -or -not $Parent) { return $false }
    try {
        $c = [System.IO.Path]::GetFullPath($Child).TrimEnd('\') + '\'
        $p = [System.IO.Path]::GetFullPath($Parent).TrimEnd('\') + '\'
        return $c.StartsWith($p, [System.StringComparison]::OrdinalIgnoreCase)
    } catch {
        return $false
    }
}

# '' when this folder is a good place to run from, else a plain-English reason with the fix.
function Get-BadLocationReason([string]$Folder, [string[]]$MustHave) {
    if ($Folder -match '\.zip(\\|$)') {
        return ('These files are still inside the ZIP file (' + $Folder + '). Close this window, right-click the ' +
                'downloaded ZIP, choose "Extract All...", open the extracted folder and double-click the file again.')
    }
    $temps = @()
    if ($env:TEMP) { $temps += $env:TEMP }
    if ($env:TMP) { $temps += $env:TMP }
    $temps += (Join-Path (Get-LocalAppData) 'Temp')
    foreach ($t in $temps) {
        if (Test-PathInside $Folder $t) {
            return ('This folder is a temporary folder (' + $Folder + '). Windows deletes such folders. ' +
                    'Usually this means the file was opened straight from the ZIP. Right-click the downloaded ZIP, ' +
                    'choose "Extract All...", pick for example your Downloads folder, open the extracted folder and ' +
                    'double-click the file again.')
        }
    }
    foreach ($m in $MustHave) {
        if (-not (Test-Path -LiteralPath (Join-Path $Folder $m))) {
            return ('This folder is incomplete: ' + $m + ' is missing in ' + $Folder + '. Extract the WHOLE ZIP ' +
                    '(right-click > "Extract All...") and run the file from the extracted folder.')
        }
    }
    return ''
}

# Windows PowerShell 5.1 does not see programs installed while it runs: read PATH again from the registry.
function Update-SessionPath {
    $machine = [System.Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [System.Environment]::GetEnvironmentVariable('Path', 'User')
    $parts = @()
    foreach ($p in @($machine, $user)) { if ($p) { $parts += $p } }
    if ($parts.Count -gt 0) { $env:Path = ($parts -join ';') }
}

# Run a program, show its output, return its exit code. Errors on stderr never stop this script
# (Windows PowerShell 5.1 turns a native program's stderr into errors when ErrorActionPreference is Stop).
function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($Arguments -and $Arguments.Count -gt 0) {
            & $Exe @Arguments | Out-Host
        } else {
            & $Exe | Out-Host
        }
        return $LASTEXITCODE
    } catch {
        Add-ScalefoxLog ('could not run ' + $Exe + ': ' + $_.Exception.Message)
        return 9009
    } finally {
        $ErrorActionPreference = $old
    }
}

# Same, but quiet: $true when the program ran and exited 0.
function Test-Native([string]$Exe, [string[]]$Arguments) {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Exe @Arguments 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $old
    }
}

function Find-Chrome {
    $bases = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Get-LocalAppData))
    foreach ($b in $bases) {
        if (-not $b) { continue }
        $exe = Join-Path $b 'Google\Chrome\Application\chrome.exe'
        if (Test-Path -LiteralPath $exe) { return $exe }
    }
    foreach ($hive in @('HKCU:', 'HKLM:')) {
        $key = $hive + '\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe'
        try {
            $v = (Get-ItemProperty -LiteralPath $key -ErrorAction Stop).'(default)'
            if ($v -and (Test-Path -LiteralPath $v)) { return $v }
        } catch {
            Write-Verbose ('not registered here: ' + $_.Exception.Message)
        }
    }
    return $null
}

# A Python 3.9+ that really runs (the Microsoft Store "python" alias does not): @{Exe=..; Pre=@(..)} or $null.
function Find-Python39 {
    $check = 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)'
    $py = Get-Command 'py' -ErrorAction SilentlyContinue
    if ($py -and (Test-Native $py.Source @('-3', '-c', $check))) { return @{ Exe = $py.Source; Pre = @('-3') } }
    $python = Get-Command 'python' -ErrorAction SilentlyContinue
    if ($python -and (Test-Native $python.Source @('-c', $check))) { return @{ Exe = $python.Source; Pre = @() } }
    return $null
}

function Read-JsonFile([string]$Path) {
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return $null }
        $raw = [System.IO.File]::ReadAllText($Path)
        return ($raw | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Get-AppPort([string]$DataPath) {
    if ($env:SCALEFOX_PORT) { return [int]$env:SCALEFOX_PORT }
    $s = Read-JsonFile (Join-Path $DataPath 'settings.json')
    if ($s -and $s.port) {
        try { return [int]$s.port } catch { return $script:DefaultPort }
    }
    return $script:DefaultPort
}

# The version the app answers on /health ('' when it does not answer).
function Get-HealthVersion([int]$Port, [int]$TimeoutSec) {
    try {
        $r = Invoke-RestMethod -UseBasicParsing -Uri ('http://127.0.0.1:' + $Port + '/health') -TimeoutSec $TimeoutSec
        if ($r.status -eq 'ok') { return [string]$r.version }
    } catch {
        return ''
    }
    return ''
}

function Wait-HealthVersion([int]$Port, [string]$Want, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    $seen = ''
    while ((Get-Date) -lt $deadline) {
        $seen = Get-HealthVersion $Port 5
        if ($seen -and ((Get-PlainVersion $seen) -eq (Get-PlainVersion $Want))) { return $seen }
        Start-Sleep -Seconds 2
    }
    return $seen
}

function Get-PlainVersion([string]$Text) {
    if (-not $Text) { return '' }
    return $Text.Trim().TrimStart('v', 'V')
}

# [version] of '1.2.3' / 'v1.2.3', or $null
function ConvertTo-Version([string]$Text) {
    $plain = Get-PlainVersion $Text
    if ($plain -notmatch '^[0-9]+\.[0-9]+\.[0-9]+$') { return $null }
    return [version]$plain
}

function Get-FolderVersion([string]$Folder) {
    $vf = Join-Path $Folder 'VERSION'
    if (-not (Test-Path -LiteralPath $vf)) { return '' }
    return (Get-PlainVersion ([System.IO.File]::ReadAllText($vf)))
}

# Version that runs now in an install: current.txt (the tag the updater switches), else VERSION.
function Get-InstalledVersion([string]$InstallPath) {
    $cur = Join-Path $InstallPath 'current.txt'
    if (Test-Path -LiteralPath $cur) {
        $tag = Get-PlainVersion ([System.IO.File]::ReadAllText($cur))
        if ($tag -and (Test-Path -LiteralPath (Join-Path $InstallPath ('releases\v' + $tag)))) { return $tag }
    }
    return (Get-FolderVersion $InstallPath)
}

function Test-ScalefoxInstall([string]$Path) {
    if (-not $Path) { return $false }
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $false }
    $hasReleases = Test-Path -LiteralPath (Join-Path $Path 'releases') -PathType Container
    $hasMarker = (Test-Path -LiteralPath (Join-Path $Path 'install-state.json')) -or
                 (Test-Path -LiteralPath (Join-Path $Path 'current.txt'))
    return ($hasReleases -and $hasMarker)
}

# Data folder named in a launcher command line (--data-dir "..."), or ''.
function Get-DataDirFromArguments([string]$Arguments) {
    if ($Arguments -match '--data-dir\s+"([^"]+)"') { return $Matches[1].TrimEnd('\') }
    return ''
}

# Where is Scalefox installed? Location note > desktop shortcut "Start in" > start-at-login entry > folder search.
# Returns @{Path=..; Data=..; How=..} or $null.
function Find-ScalefoxInstall {
    $found = @()
    # 1) the location note the app writes at every start
    $note = Get-LocationNotePath
    if (Test-Path -LiteralPath $note) {
        try {
            $lines = [System.IO.File]::ReadAllLines($note)
            $p = ''
            $d = ''
            if ($lines.Count -gt 0) { $p = $lines[0].Trim() }
            foreach ($l in $lines) { if ($l.StartsWith('data=')) { $d = $l.Substring(5).Trim() } }
            if (Test-ScalefoxInstall $p) { return @{ Path = $p; Data = $d; How = ('location note ' + $note) } }
            if ($p) { $found += ('location note points to ' + $p + ', which is not a Scalefox install') }
        } catch {
            $found += ('location note ' + $note + ' could not be read')
        }
    }
    # 2) a desktop shortcut whose "Start in" is the install folder
    try {
        $desktop = [System.Environment]::GetFolderPath('Desktop')
        $shell = New-Object -ComObject WScript.Shell
        foreach ($lnk in @(Get-ChildItem -LiteralPath $desktop -Filter '*.lnk' -ErrorAction SilentlyContinue)) {
            if ($lnk.Name -notlike 'Scalefox*') { continue }
            $sc = $shell.CreateShortcut($lnk.FullName)
            if (Test-ScalefoxInstall $sc.WorkingDirectory) {
                return @{ Path = $sc.WorkingDirectory.TrimEnd('\'); Data = (Get-DataDirFromArguments $sc.Arguments);
                          How = ('desktop shortcut ' + $lnk.FullName) }
            }
        }
    } catch {
        Write-Verbose ('no desktop or no shortcut support: try the next way: ' + $_.Exception.Message)
    }
    # 3) the start-at-login entry: scheduled task "Scalefox", then the Startup folder
    try {
        $task = Get-ScheduledTask -TaskName 'Scalefox' -ErrorAction Stop
        foreach ($a in @($task.Actions)) {
            if (Test-ScalefoxInstall $a.WorkingDirectory) {
                return @{ Path = $a.WorkingDirectory.TrimEnd('\'); Data = (Get-DataDirFromArguments $a.Arguments);
                          How = 'start-at-login task "Scalefox"' }
            }
        }
    } catch {
        Write-Verbose ('no task (installed without start at login) or no ScheduledTasks module: ' + $_.Exception.Message)
    }
    try {
        $startup = [System.Environment]::GetFolderPath('Startup')
        $shell = New-Object -ComObject WScript.Shell
        foreach ($lnk in @(Get-ChildItem -LiteralPath $startup -Filter 'Scalefox*.lnk' -ErrorAction SilentlyContinue)) {
            $sc = $shell.CreateShortcut($lnk.FullName)
            if (Test-ScalefoxInstall $sc.WorkingDirectory) {
                return @{ Path = $sc.WorkingDirectory.TrimEnd('\'); Data = (Get-DataDirFromArguments $sc.Arguments);
                          How = ('Startup folder entry ' + $lnk.FullName) }
            }
        }
    } catch {
        Write-Verbose ('no Startup folder entry: ' + $_.Exception.Message)
    }
    # 4) the usual folders, then a short search
    $usual = @((Get-DefaultHome), (Join-Path (Get-LocalAppData) 'Scalefox'), (Join-Path $env:USERPROFILE 'Scalefox'))
    foreach ($u in $usual) {
        if (Test-ScalefoxInstall $u) { return @{ Path = $u; Data = ''; How = ('usual folder ' + $u) } }
    }
    foreach ($root in @((Get-LocalAppData), $env:USERPROFILE)) {
        if (-not $root) { continue }
        $hits = @(Get-ChildItem -LiteralPath $root -Filter 'install-state.json' -Recurse -Depth 2 -ErrorAction SilentlyContinue)
        foreach ($h in $hits) {
            if (Test-ScalefoxInstall $h.DirectoryName) {
                return @{ Path = $h.DirectoryName; Data = ''; How = ('folder search under ' + $root) }
            }
        }
    }
    foreach ($f in $found) { Write-Warn $f }
    return $null
}
