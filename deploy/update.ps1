<#
.SYNOPSIS
    Automatic updater for the iHeal Real-Time System (backend service + Electron UI).

.DESCRIPTION
    Run nightly by the "IhealAutoUpdate" scheduled task (see register-update-task.ps1).

    1. Fetches tags from origin and picks the newest release tag (v*, by version order).
    2. Skips the run if a recording is active/paused or AI tasks are pending/processing.
    3. Backend: if the checkout is not on that tag, stops the service, checks out the tag,
       reinstalls Python requirements if they changed, starts the service and confirms
       /version reports the new commit. On failure it rolls back to the previous commit
       and remembers the tag as failed so it is not retried every night.
    4. UI: if the installed app version differs from frontend/package.json, rebuilds the
       installer and installs it silently.

    With -Force (run on demand by the "IhealForceUpdate" scheduled task), step 2 instead
    stops data collection cleanly, waits until every segment and AI task has finished,
    updates the backend, then reconnects the devices and starts again whatever was
    recording before. Collection is restarted even if the update fails and rolls back.
    Nothing is interrupted when the backend is already up to date.

    A release whose annotated tag message contains [force] (git tag -a v1.2.0 -m "[force] ...")
    is installed the same way by the nightly run, without anyone starting IhealForceUpdate.

    Logs:  %ProgramData%\IhealUpdater\update.log
    State: %ProgramData%\IhealUpdater\failed-tags.txt  (delete a line to retry that tag)

    Tags are fetched over SSH with this machine's deploy key
    (%ProgramData%\IhealUpdater\ssh\deploy_key, created by register-update-task.ps1),
    so no user account or password is involved. The repository's own 'origin' remote
    is not used or changed.

    Runs as SYSTEM from the scheduled task. When run by hand it must be elevated
    (stopping the service, reading the deploy key and the per-machine install need admin).
    Written for Windows PowerShell 5.1.

.PARAMETER CheckOnly
    Report what would be updated without changing anything.

.PARAMETER IgnoreBusy
    Update even if a recording or AI task is active, by stopping the service without
    stopping recording first. Segments in progress are lost; prefer -Force.

.PARAMETER Force
    Update now even during a recording: stop collection cleanly, update, start it again.
    Paused cameras are left stopped, since someone paused them on purpose.

.PARAMETER DrainTimeoutMinutes
    With -Force, how long to wait for segments and AI tasks to finish after recording
    stops. If they do not finish in time, the update is cancelled and collection restarted.
#>
[CmdletBinding()]
param(
    [string]$RepoDir,
    [string]$ServiceName = "CameraRecordingAPI",
    [string]$ApiUrl = "http://127.0.0.1:8000",
    [string]$AppDisplayName = "Camera Recording Tool",
    [string]$TagPattern = "v*",
    [string]$RepoSshUrl = "git@github.com:iheallab/RealTimeSystem_I2CU-ADAPT.git",
    [int]$HealthTimeoutSeconds = 300,
    [int]$DrainTimeoutMinutes = 45,
    [switch]$CheckOnly,
    [switch]$IgnoreBusy,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

# Default to the clone this script is in. Windows PowerShell 5.1 (which the scheduled tasks use)
# only sets $PSScriptRoot once the script body runs, so this cannot be a param() default.
if (-not $RepoDir) { $RepoDir = Split-Path -Parent $PSScriptRoot }

$StateDir = Join-Path $env:ProgramData "IhealUpdater"
$LogFile = Join-Path $StateDir "update.log"
$FailedTagsFile = Join-Path $StateDir "failed-tags.txt"
$DeployKey = Join-Path $StateDir "ssh\deploy_key"
$KnownHosts = Join-Path $StateDir "ssh\known_hosts"
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null

# Authenticate to GitHub with this machine's deploy key; BatchMode fails instead of prompting
$env:GIT_SSH_COMMAND = 'ssh -i "{0}" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="{1}"' -f `
    ($DeployKey -replace "\\", "/"), ($KnownHosts -replace "\\", "/")

# The clone is owned by a user account, so git run as SYSTEM would reject it as "dubious ownership".
# GIT_CONFIG_* counts as command-line config, which git honours for safe.directory.
$env:GIT_CONFIG_COUNT = "1"
$env:GIT_CONFIG_KEY_0 = "safe.directory"
$env:GIT_CONFIG_VALUE_0 = $RepoDir -replace "\\", "/"

function Write-Log {
    param([string]$Message, [string]$Level = "INFO")
    $line = "{0} [{1}] {2}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Level, $Message
    Write-Host $line
    Add-Content -Path $LogFile -Value $line
}

# Runs a native command, logs its output, and throws on a non-zero exit code.
# Windows PowerShell 5.1 turns native stderr into errors under "Stop", so relax it here.
function Invoke-Native {
    param([string]$Exe, [string[]]$Arguments, [string]$WorkDir = $RepoDir, [switch]$AllowFailure)
    Write-Log ("> {0} {1}" -f $Exe, ($Arguments -join " "))
    Push-Location $WorkDir
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & $Exe @Arguments 2>&1 | ForEach-Object { "$_" }
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
        Pop-Location
    }
    foreach ($line in $output) { if ($line) { Add-Content -Path $LogFile -Value "    $line" } }
    if ($exitCode -ne 0 -and -not $AllowFailure) {
        throw "'$Exe $($Arguments -join ' ')' failed with exit code $exitCode"
    }
    return [pscustomobject]@{ ExitCode = $exitCode; Output = $output }
}

function Get-GitValue {
    param([string[]]$Arguments)
    $result = Invoke-Native -Exe "git" -Arguments $Arguments
    return (($result.Output | Where-Object { $_ }) | Select-Object -First 1)
}

function Test-PathChanged {
    param([string]$FromCommit, [string]$ToCommit, [string]$Path)
    $result = Invoke-Native -Exe "git" -Arguments @("diff", "--quiet", $FromCommit, $ToCommit, "--", $Path) -AllowFailure
    return ($result.ExitCode -ne 0)
}

function Get-BusyReason {
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service -or $service.Status -ne "Running") {
        return $null  # Backend is not running, so nothing can be recording
    }

    try {
        $status = Invoke-RestMethod -Uri "$ApiUrl/status" -TimeoutSec 15
    }
    catch {
        return "service is running but $ApiUrl/status did not respond ($($_.Exception.Message))"
    }
    foreach ($name in @("depth_camera", "rgb_camera")) {
        $camera = $status.cameras.$name
        if ($camera -and @("recording", "paused") -contains $camera.recording_status) {
            return "$name is $($camera.recording_status)"
        }
    }

    try {
        $tasks = Invoke-RestMethod -Uri "$ApiUrl/tasks" -TimeoutSec 15
        foreach ($task in $tasks.tasks.PSObject.Properties) {
            if (@("pending", "processing") -contains $task.Value.status) {
                return "AI task $($task.Name) is $($task.Value.status)"
            }
        }
    }
    catch {
        return "could not read $ApiUrl/tasks ($($_.Exception.Message))"
    }
    return $null
}

function Get-ServicePython {
    $key = "HKLM:\SYSTEM\CurrentControlSet\Services\$ServiceName\Parameters"
    $python = (Get-ItemProperty -Path $key -Name Application -ErrorAction Stop).Application
    if (-not (Test-Path $python)) { throw "Service Python not found: $python" }
    return $python
}

function Wait-BackendVersion {
    param([string]$ExpectedCommit)
    $deadline = (Get-Date).AddSeconds($HealthTimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 5
        $service = Get-Service -Name $ServiceName
        if ($service.Status -ne "Running") { continue }
        try {
            $version = Invoke-RestMethod -Uri "$ApiUrl/version" -TimeoutSec 10
            if ($version.commit -eq $ExpectedCommit) { return $true }
            Write-Log "Backend reports commit $($version.commit), expected $ExpectedCommit" "WARN"
            return $false
        }
        catch {
            # Still starting up (cameras and models load before the API accepts requests)
        }
    }
    Write-Log "Backend did not answer $ApiUrl/version within $HealthTimeoutSeconds seconds" "ERROR"
    return $false
}

function Set-BackendCommit {
    param([string]$Commit, [string]$PreviousCommit)
    Invoke-Native -Exe "git" -Arguments @("-c", "advice.detachedHead=false", "checkout", $Commit) | Out-Null
    if (Test-PathChanged -FromCommit $PreviousCommit -ToCommit $Commit -Path "backend/requirements.txt") {
        $python = Get-ServicePython
        Write-Log "backend/requirements.txt changed; installing with $python"
        Invoke-Native -Exe $python -Arguments @("-m", "pip", "install", "-r", "backend\requirements.txt") | Out-Null
    }
}

function Update-Backend {
    param([string]$Tag, [string]$TargetCommit, [string]$CurrentCommit)

    Write-Log "Stopping service $ServiceName"
    Stop-Service -Name $ServiceName -Force

    try {
        Set-BackendCommit -Commit $TargetCommit -PreviousCommit $CurrentCommit
        Write-Log "Starting service $ServiceName"
        Start-Service -Name $ServiceName
        if (Wait-BackendVersion -ExpectedCommit $TargetCommit) {
            Write-Log "Backend updated to $Tag ($TargetCommit)"
            return $true
        }
        throw "new backend did not become healthy"
    }
    catch {
        Write-Log "Backend update to $Tag failed: $($_.Exception.Message). Rolling back to $CurrentCommit" "ERROR"
        Add-Content -Path $FailedTagsFile -Value $Tag
        try {
            Stop-Service -Name $ServiceName -Force -ErrorAction SilentlyContinue
            Set-BackendCommit -Commit $CurrentCommit -PreviousCommit $TargetCommit
            Start-Service -Name $ServiceName
            if (Wait-BackendVersion -ExpectedCommit $CurrentCommit) {
                Write-Log "Rollback succeeded; backend is back on $CurrentCommit"
            }
            else {
                Write-Log "Rollback finished but the backend is not healthy. Manual attention needed." "ERROR"
            }
        }
        catch {
            Write-Log "Rollback failed: $($_.Exception.Message). Manual attention needed." "ERROR"
        }
        return $false
    }
}

# --- Forced update: stop data collection, update, start it again ---------------

function Invoke-Api {
    param([string]$Path, [string]$Method = "Post", [int]$TimeoutSec = 60)
    return Invoke-RestMethod -Method $Method -Uri "$ApiUrl$Path" -TimeoutSec $TimeoutSec
}

# Records what is collecting data now, so exactly that can be started again after the update
function Get-CollectionState {
    $state = [pscustomobject]@{
        Cameras               = @()
        ThunderboardConnected = $false
        ThunderboardStreaming = $false
        ThunderboardCsv       = $false
    }
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service -or $service.Status -ne "Running") {
        return $state  # Backend is not running, so nothing is collecting
    }

    $status = Invoke-Api -Method Get -Path "/status" -TimeoutSec 15
    foreach ($name in @("depth_camera", "rgb_camera")) {
        $camera = $status.cameras.$name
        if (-not $camera) { continue }
        $state.Cameras += [pscustomobject]@{
            Id        = $camera.camera_id
            Connected = ($camera.status -eq "connected")
            Recording = ($camera.recording_status -eq "recording")
            Paused    = ($camera.recording_status -eq "paused")
        }
    }

    try {
        $thunderboard = Invoke-Api -Method Get -Path "/thunderboard/status" -TimeoutSec 15
        $state.ThunderboardConnected = [bool]$thunderboard.connected
        $state.ThunderboardStreaming = [bool]$thunderboard.streaming
        $state.ThunderboardCsv = [bool]$thunderboard.csv_recording
    }
    catch {
        Write-Log "Could not read Thunderboard status ($($_.Exception.Message)); it will not be restarted" "WARN"
    }
    return $state
}

function Format-CollectionState {
    param($State)
    $parts = @()
    foreach ($camera in $State.Cameras) {
        if ($camera.Recording) { $mode = "recording" }
        elseif ($camera.Paused) { $mode = "paused" }
        elseif ($camera.Connected) { $mode = "connected" }
        else { $mode = "disconnected" }
        $parts += "$($camera.Id) $mode"
    }
    if ($State.ThunderboardStreaming -and $State.ThunderboardCsv) { $parts += "Thunderboard streaming to CSV" }
    elseif ($State.ThunderboardStreaming) { $parts += "Thunderboard streaming" }
    elseif ($State.ThunderboardConnected) { $parts += "Thunderboard connected" }
    else { $parts += "Thunderboard disconnected" }
    return ($parts -join ", ")
}

# Stops collection the way the UI's Stop button does, so each camera hands off its
# final segment for zipping, encryption and AI processing
function Stop-DataCollection {
    param($State)
    if (@($State.Cameras | Where-Object { $_.Recording -or $_.Paused }).Count -gt 0) {
        Write-Log "Stopping recording on all cameras"
        Invoke-Api -Path "/stop-all" -TimeoutSec 300 | Out-Null
    }
    if ($State.ThunderboardStreaming) {
        Write-Log "Stopping Thunderboard streaming"
        Invoke-Api -Path "/thunderboard/stop-streaming" -TimeoutSec 60 | Out-Null
    }
}

function Get-BackendBusyReasons {
    try {
        return @((Invoke-Api -Method Get -Path "/busy" -TimeoutSec 15).reasons)
    }
    catch {
        # Backends without /busy: fall back to the recording and AI task check
        $reason = Get-BusyReason
        if ($reason) { return @($reason) }
        return @()
    }
}

# Waits until nothing is recording, finalizing a segment or running an AI task, so stopping
# the service loses no data. Idle must be seen twice in a row, because each camera hands off
# its final segment a moment after recording stops.
function Wait-BackendIdle {
    Start-Sleep -Seconds 10
    $deadline = (Get-Date).AddMinutes($DrainTimeoutMinutes)
    $idleChecks = 0
    $lastReasons = ""
    while ((Get-Date) -lt $deadline) {
        $reasons = @(Get-BackendBusyReasons)
        if ($reasons.Count -eq 0) {
            $idleChecks++
            if ($idleChecks -ge 2) {
                Write-Log "All recording and processing has finished"
                return $true
            }
        }
        else {
            $idleChecks = 0
            $text = $reasons -join "; "
            if ($text -ne $lastReasons) {
                Write-Log "Waiting before stopping the service: $text"
                $lastReasons = $text
            }
        }
        Start-Sleep -Seconds 15
    }
    return $false
}

# Waits for the backend to answer, starting the service if an error left it stopped
function Wait-BackendUp {
    $service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if (-not $service) { return $false }
    if ($service.Status -ne "Running") {
        Write-Log "Starting service $ServiceName"
        try { Start-Service -Name $ServiceName }
        catch {
            Write-Log "Could not start service ${ServiceName}: $($_.Exception.Message)" "ERROR"
            return $false
        }
    }
    $deadline = (Get-Date).AddSeconds($HealthTimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            Invoke-Api -Method Get -Path "/version" -TimeoutSec 10 | Out-Null
            return $true
        }
        catch { Start-Sleep -Seconds 5 }
    }
    return $false
}

# Calls a connect/start endpoint, retrying because devices can need a moment after a restart
function Invoke-ApiStep {
    param([string]$Path, [string]$Description, [int]$TimeoutSec = 120, [int]$Attempts = 3)
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            $result = Invoke-Api -Path $Path -TimeoutSec $TimeoutSec
            # These endpoints report failure as success=false rather than an HTTP error
            if ($result.PSObject.Properties["success"] -and -not $result.success) {
                throw "$($result.message)"
            }
            Write-Log "${Description}: OK"
            return $true
        }
        catch {
            Write-Log "${Description} failed (attempt $attempt of $Attempts): $($_.Exception.Message)" "WARN"
            if ($attempt -lt $Attempts) { Start-Sleep -Seconds 20 }
        }
    }
    Write-Log "${Description} failed" "ERROR"
    return $false
}

# Starts again what was collecting before the update. Paused cameras stay stopped on purpose.
function Restore-DataCollection {
    param($State)
    $toConnect = @($State.Cameras | Where-Object { $_.Connected -or $_.Recording -or $_.Paused })
    $toRecord = @($State.Cameras | Where-Object { $_.Recording })
    if ($toConnect.Count -eq 0 -and -not $State.ThunderboardConnected) {
        Write-Log "No devices were connected before the update; nothing to restart"
        return $true
    }

    Write-Log "Restarting data collection to match: $(Format-CollectionState $State)"
    if (-not (Wait-BackendUp)) {
        Write-Log "Backend is not responding; data collection was NOT restarted. Manual attention needed." "ERROR"
        return $false
    }

    $ok = $true
    foreach ($camera in $toConnect) {
        if (-not (Invoke-ApiStep -Path "/connect/$($camera.Id)" -Description "Connect $($camera.Id)")) { $ok = $false }
    }
    if ($State.ThunderboardConnected) {
        if (-not (Invoke-ApiStep -Path "/thunderboard/connect" -Description "Connect Thunderboard")) { $ok = $false }
    }
    foreach ($camera in $toRecord) {
        if (-not (Invoke-ApiStep -Path "/start/$($camera.Id)" -Description "Start recording on $($camera.Id)")) { $ok = $false }
    }
    if ($State.ThunderboardStreaming) {
        if ($State.ThunderboardCsv) { $csv = "true" } else { $csv = "false" }
        if (-not (Invoke-ApiStep -Path "/thunderboard/start-streaming?save_to_csv=$csv" -Description "Start Thunderboard streaming")) { $ok = $false }
    }
    foreach ($camera in @($State.Cameras | Where-Object { $_.Paused })) {
        Write-Log "$($camera.Id) was paused before the update and is left stopped; press Start in the UI to record again" "WARN"
    }

    # Confirm against the backend's own view rather than trusting the responses
    try {
        $after = Get-CollectionState
        foreach ($camera in $toRecord) {
            $now = $after.Cameras | Where-Object { $_.Id -eq $camera.Id } | Select-Object -First 1
            if (-not ($now -and $now.Recording)) {
                Write-Log "$($camera.Id) is not recording after the update" "ERROR"
                $ok = $false
            }
        }
        if ($State.ThunderboardStreaming -and -not $after.ThunderboardStreaming) {
            Write-Log "Thunderboard is not streaming after the update" "ERROR"
            $ok = $false
        }
        Write-Log "Data collection after update: $(Format-CollectionState $after)"
    }
    catch {
        Write-Log "Could not confirm data collection after the update: $($_.Exception.Message)" "ERROR"
        $ok = $false
    }
    if (-not $ok) { Write-Log "Data collection was NOT fully restarted. Manual attention needed." "ERROR" }
    return $ok
}

function Update-BackendForced {
    param([string]$Tag, [string]$TargetCommit, [string]$CurrentCommit)

    try {
        $state = Get-CollectionState
    }
    catch {
        Write-Log "Forced update cancelled: could not read the current recording state ($($_.Exception.Message))" "ERROR"
        return $false
    }
    Write-Log "Forced update to $Tag. Data collection now: $(Format-CollectionState $state)"

    try {
        Stop-DataCollection -State $state
    }
    catch {
        Write-Log "Forced update cancelled: stopping data collection failed ($($_.Exception.Message))" "ERROR"
        Restore-DataCollection -State $state | Out-Null
        return $false
    }
    if (-not (Wait-BackendIdle)) {
        Write-Log "Forced update cancelled: recording and processing did not finish within $DrainTimeoutMinutes minutes" "ERROR"
        Restore-DataCollection -State $state | Out-Null
        return $false
    }

    $updated = $false
    try {
        $updated = Update-Backend -Tag $Tag -TargetCommit $TargetCommit -CurrentCommit $CurrentCommit
    }
    catch {
        Write-Log "Backend update to $Tag failed unexpectedly: $($_.Exception.Message)" "ERROR"
    }
    # Runs after success, after a rollback and after an unexpected error alike
    $restored = Restore-DataCollection -State $state
    return ($updated -and $restored)
}

function Get-InstalledAppVersion {
    $roots = @(
        "HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )
    $entry = Get-ItemProperty -Path $roots -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -like "$AppDisplayName*" } |
        Select-Object -First 1
    if ($entry) { return $entry.DisplayVersion }
    return $null
}

function Update-Frontend {
    $frontendDir = Join-Path $RepoDir "frontend"
    $packageVersion = (Get-Content (Join-Path $frontendDir "package.json") -Raw | ConvertFrom-Json).version
    $installedVersion = Get-InstalledAppVersion

    if ($installedVersion -eq $packageVersion) {
        Write-Log "UI is up to date ($installedVersion)"
        return
    }
    Write-Log "UI needs update: installed '$installedVersion', repository '$packageVersion'"
    if ($CheckOnly) { return }

    $distDir = Join-Path $frontendDir "dist"
    if (Test-Path $distDir) { Remove-Item -Recurse -Force $distDir }

    $lockTracked = (Invoke-Native -Exe "git" -Arguments @("ls-files", "--error-unmatch", "frontend/package-lock.json") -AllowFailure).ExitCode -eq 0
    if ($lockTracked) {
        Invoke-Native -Exe "npm.cmd" -Arguments @("ci") -WorkDir $frontendDir | Out-Null
    }
    else {
        Invoke-Native -Exe "npm.cmd" -Arguments @("install", "--package-lock=false") -WorkDir $frontendDir | Out-Null
    }
    Invoke-Native -Exe "npm.cmd" -Arguments @("run", "build") -WorkDir $frontendDir | Out-Null
    Invoke-Native -Exe "npx.cmd" -Arguments @("electron-builder", "--win", "--publish", "never") -WorkDir $frontendDir | Out-Null

    $installer = Get-ChildItem -Path $distDir -Filter "*Setup*$packageVersion*.exe" | Select-Object -First 1
    if (-not $installer) { throw "Installer for version $packageVersion not found in $distDir" }

    $running = Get-Process -Name $AppDisplayName -ErrorAction SilentlyContinue
    if ($running) {
        Write-Log "Closing running UI ($($running.Count) process(es))"
        $running | Stop-Process -Force
    }

    Write-Log "Installing $($installer.Name) silently"
    $process = Start-Process -FilePath $installer.FullName -ArgumentList "/S" -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "Installer exited with code $($process.ExitCode)" }

    $newVersion = Get-InstalledAppVersion
    if ($newVersion -ne $packageVersion) { throw "Installed version is '$newVersion' after install, expected '$packageVersion'" }
    Write-Log "UI updated to $newVersion"
}

# Returns the process exit code: 0 = updated, up to date or skipped; 1 = something failed
# True if the release's tag message contains [force] (git tag -a vX.Y.Z -m "[force] ...").
# Only annotated tags count: for a lightweight tag git would read the commit message instead.
function Test-ForcedRelease {
    param([string]$Tag)
    if ((Get-GitValue @("cat-file", "-t", "refs/tags/$Tag")) -ne "tag") {
        return $false
    }
    $message = (Invoke-Native -Exe "git" -Arguments @("tag", "--list", $Tag, "--format=%(contents)")).Output -join "`n"
    return ($message -match '\[force\]')
}

function Invoke-Update {
    if (-not (Test-Path $DeployKey)) {
        throw "Deploy key not found at $DeployKey. Run deploy\register-update-task.ps1 as Administrator."
    }
    Invoke-Native -Exe "git" -Arguments @("fetch", "--force", "--no-write-fetch-head", $RepoSshUrl, "+refs/tags/*:refs/tags/*") | Out-Null

    $latestTag = Get-GitValue @("tag", "--list", $TagPattern, "--sort=-v:refname")
    if (-not $latestTag) {
        Write-Log "No release tags matching '$TagPattern' found; nothing to deploy"
        return 0
    }
    $targetCommit = Get-GitValue @("rev-parse", "$latestTag^{commit}")
    $currentCommit = Get-GitValue @("rev-parse", "HEAD")
    Write-Log "Latest release: $latestTag ($targetCommit); current checkout: $currentCommit"

    $failedTags = @()
    if (Test-Path $FailedTagsFile) { $failedTags = Get-Content $FailedTagsFile }

    $backendNeedsUpdate = ($currentCommit -ne $targetCommit) -and -not ($failedTags -contains $latestTag)
    if (($currentCommit -ne $targetCommit) -and ($failedTags -contains $latestTag)) {
        Write-Log "$latestTag previously failed and is skipped. Remove it from $FailedTagsFile to retry." "WARN"
    }

    # A release marked [force] in its tag message is installed like -Force, even during a recording
    $forced = $Force
    if ($backendNeedsUpdate -and -not $forced -and (Test-ForcedRelease -Tag $latestTag)) {
        Write-Log "$latestTag is marked [force] in its tag message: installing it even if a recording is active"
        $forced = $true
    }

    # A forced update handles a busy backend itself, by stopping collection cleanly and restarting it
    if (-not $IgnoreBusy -and -not $forced) {
        $busy = Get-BusyReason
        if ($busy) {
            Write-Log "Skipping update: $busy"
            return 0
        }
    }

    $exitCode = 0

    if ($backendNeedsUpdate) {
        $dirty = (Invoke-Native -Exe "git" -Arguments @("status", "--porcelain", "--untracked-files=no")).Output | Where-Object { $_ }
        if ($dirty) {
            throw "Repository has local changes to tracked files; refusing to switch versions. Commit or discard them first."
        }
        if ($CheckOnly) {
            Write-Log "Backend would be updated to $latestTag"
            if ($forced) {
                try { Write-Log "Forced: data collection would be stopped and restarted. Now: $(Format-CollectionState (Get-CollectionState))" }
                catch { Write-Log "Forced: could not read the current recording state ($($_.Exception.Message)); a forced update would be cancelled" "WARN" }
            }
        }
        elseif ($forced) {
            if (-not (Update-BackendForced -Tag $latestTag -TargetCommit $targetCommit -CurrentCommit $currentCommit)) {
                $exitCode = 1
            }
        }
        elseif (-not (Update-Backend -Tag $latestTag -TargetCommit $targetCommit -CurrentCommit $currentCommit)) {
            $exitCode = 1
        }
    }
    elseif ($forced) {
        Write-Log "Backend is up to date; data collection was not interrupted"
    }
    else {
        Write-Log "Backend is up to date"
    }

    # The UI is built from whatever is checked out, so it follows the backend, including after a rollback
    Update-Frontend
    return $exitCode
}

# ---------------------------------------------------------------------------

$mutex = New-Object System.Threading.Mutex($false, "Global\IhealAutoUpdate")
if (-not $mutex.WaitOne(0)) {
    Write-Log "Another update is already running; exiting" "WARN"
    exit 0
}

$exitCode = 0
try {
    Write-Log "===== Update check started (repo: $RepoDir, CheckOnly: $CheckOnly, Force: $Force) ====="
    $exitCode = Invoke-Update
}
catch {
    Write-Log $_.Exception.Message "ERROR"
    $exitCode = 1
}
finally {
    Write-Log "===== Update check finished (exit code $exitCode) ====="
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
exit $exitCode
