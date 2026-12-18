<#
.SYNOPSIS
    One-time setup for automatic updates: creates this machine's GitHub deploy key and
    registers the nightly "IhealAutoUpdate" scheduled task that runs deploy\update.ps1.

.DESCRIPTION
    Run once per deployed machine from an elevated (Administrator) PowerShell:

        powershell -ExecutionPolicy Bypass -File deploy\register-update-task.ps1

    1. Creates an SSH key in %ProgramData%\IhealUpdater\ssh (readable only by SYSTEM and
       Administrators), unless one already exists.
    2. Shows the public key to add to GitHub as a read-only deploy key, then verifies that
       the repository can be reached with it.
    3. Registers the task to run daily as SYSTEM. No user password is needed or stored.
    4. Registers "IhealForceUpdate", which never runs on a schedule. Start it to install the
       newest release right away: it stops data collection, updates, and starts it again.

    Do not register this on a development machine: the updater checks out release tags
    and would move your working copy off your branch.

.PARAMETER Time
    Daily run time (24h, local time). Default 02:00.

.PARAMETER Unregister
    Remove both scheduled tasks. The deploy key is kept; delete it from GitHub and from
    %ProgramData%\IhealUpdater\ssh to revoke this machine's access.
#>
[CmdletBinding()]
param(
    [string]$Time = "02:00",
    [string]$TaskName = "IhealAutoUpdate",
    [string]$ForceTaskName = "IhealForceUpdate",
    [string]$RepoSshUrl = "git@github.com:iheallab/RealTimeSystem_I2CU-ADAPT.git",
    [string]$RepoSettingsUrl = "https://github.com/iheallab/RealTimeSystem_I2CU-ADAPT/settings/keys",
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this script from an elevated (Administrator) PowerShell."
}

if ($Unregister) {
    foreach ($name in @($TaskName, $ForceTaskName)) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $name -Confirm:$false
            Write-Host "Removed scheduled task '$name'."
        }
    }
    return
}

$updateScript = Join-Path $PSScriptRoot "update.ps1"
if (-not (Test-Path $updateScript)) { throw "update.ps1 not found next to this script: $updateScript" }

$sshDir = Join-Path $env:ProgramData "IhealUpdater\ssh"
$keyPath = Join-Path $sshDir "deploy_key"
$knownHostsPath = Join-Path $sshDir "known_hosts"

# --- 1. Deploy key ---------------------------------------------------------

if (-not (Test-Path $sshDir)) {
    New-Item -ItemType Directory -Force -Path $sshDir | Out-Null
}
# Only SYSTEM (S-1-5-18) and Administrators (S-1-5-32-544) may read the private key
& icacls.exe $sshDir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Failed to restrict permissions on $sshDir" }

if (Test-Path $keyPath) {
    Write-Host "Using existing deploy key: $keyPath"
}
else {
    $sshKeygen = Get-Command ssh-keygen.exe -ErrorAction SilentlyContinue
    if (-not $sshKeygen) {
        # Fall back to the ssh-keygen bundled with Git for Windows
        $gitExe = (Get-Command git.exe -ErrorAction Stop).Source
        $bundled = Join-Path (Split-Path -Parent (Split-Path -Parent $gitExe)) "usr\bin\ssh-keygen.exe"
        if (-not (Test-Path $bundled)) { throw "ssh-keygen.exe not found. Install Git for Windows or the Windows OpenSSH client." }
        $sshKeygen = Get-Item $bundled
    }
    $keygenPath = if ($sshKeygen.Source) { $sshKeygen.Source } else { $sshKeygen.FullName }

    # Start-Process passes the empty passphrase (-N "") intact on both Windows PowerShell and PowerShell 7
    $comment = "ihealupdater@$env:COMPUTERNAME"
    $keygen = Start-Process -FilePath $keygenPath -NoNewWindow -Wait -PassThru `
        -ArgumentList "-q -t ed25519 -N `"`" -C `"$comment`" -f `"$keyPath`""
    if ($keygen.ExitCode -ne 0 -or -not (Test-Path "$keyPath.pub")) { throw "ssh-keygen failed (exit code $($keygen.ExitCode))" }
    Write-Host "Created deploy key: $keyPath"
}

# --- 2. Register the key on GitHub and verify access ------------------------

$publicKey = (Get-Content "$keyPath.pub" -Raw).Trim()
try { Set-Clipboard -Value $publicKey } catch { }

Write-Host ""
Write-Host "Add this public key to GitHub as a deploy key (it has been copied to the clipboard):" -ForegroundColor Cyan
Write-Host ""
Write-Host "    $publicKey"
Write-Host ""
Write-Host "  1. Open $RepoSettingsUrl"
Write-Host "  2. Click 'Add deploy key'"
Write-Host "  3. Title: $env:COMPUTERNAME"
Write-Host "  4. Paste the key. Leave 'Allow write access' UNCHECKED"
Write-Host "  5. Click 'Add key'"
Write-Host ""

$keyForSsh = $keyPath -replace "\\", "/"
$knownHostsForSsh = $knownHostsPath -replace "\\", "/"
$env:GIT_SSH_COMMAND = "ssh -i `"$keyForSsh`" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=`"$knownHostsForSsh`""

while ($true) {
    $answer = Read-Host "Press Enter once the key is added (or type 'skip' to register the task without verifying)"
    if ($answer -eq "skip") {
        Write-Warning "Access not verified. Updates will fail until the deploy key is added on GitHub."
        break
    }

    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $output = & git.exe ls-remote --tags $RepoSshUrl 2>&1 | ForEach-Object { "$_" }
    $exitCode = $LASTEXITCODE
    $ErrorActionPreference = $previousPreference

    if ($exitCode -eq 0) {
        Write-Host "GitHub access verified with the deploy key." -ForegroundColor Green
        break
    }
    Write-Warning "Could not reach the repository with the deploy key:"
    $output | ForEach-Object { Write-Host "    $_" }
}

# --- 3. Scheduled task (runs as SYSTEM, no password) --------------------------

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$updateScript`"" `
    -WorkingDirectory (Split-Path -Parent $PSScriptRoot)

$trigger = New-ScheduledTaskTrigger -Daily -At $Time

$taskPrincipal = New-ScheduledTaskPrincipal -UserId "S-1-5-18" -LogonType ServiceAccount -RunLevel Highest

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

Register-ScheduledTask `
    -TaskName $TaskName `
    -Description "Installs new tagged releases of the iHeal Real-Time System (deploy\update.ps1). Log: %ProgramData%\IhealUpdater\update.log" `
    -Action $action `
    -Trigger $trigger `
    -Principal $taskPrincipal `
    -Settings $settings `
    -Force | Out-Null

# On-demand forced update. Running it as a task (not in a console) means closing the window
# or dropping a remote session cannot interrupt it while data collection is stopped.
$forceAction = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$updateScript`" -Force" `
    -WorkingDirectory (Split-Path -Parent $PSScriptRoot)

# Longer limit: waiting for AI processing to finish can take up to -DrainTimeoutMinutes (45)
$forceSettings = New-ScheduledTaskSettingsSet `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

Register-ScheduledTask `
    -TaskName $ForceTaskName `
    -Description "Installs the newest release now, even during a recording: stops data collection, updates, and starts it again (deploy\update.ps1 -Force). Log: %ProgramData%\IhealUpdater\update.log" `
    -Action $forceAction `
    -Principal $taskPrincipal `
    -Settings $forceSettings `
    -Force | Out-Null

Write-Host ""
Write-Host "Registered '$TaskName' to run daily at $Time as SYSTEM." -ForegroundColor Green
Write-Host "Registered '$ForceTaskName' (runs only when started)." -ForegroundColor Green
Write-Host "Preview:   powershell -ExecutionPolicy Bypass -File `"$updateScript`" -CheckOnly"
Write-Host "Run now:   Start-ScheduledTask -TaskName $TaskName"
Write-Host "Force now: Start-ScheduledTask -TaskName $ForceTaskName   (stops and restarts data collection)"
Write-Host "Log:       $env:ProgramData\IhealUpdater\update.log"
