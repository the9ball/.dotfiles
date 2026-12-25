<#
.SYNOPSIS
Prepares the Cloudflared Windows service so chezmoi apply can follow aqua updates.
.DESCRIPTION
Run once with an explicit PowerShell interpreter as an administrator, from the
same user account that runs chezmoi apply. The script copies the aqua-managed
cloudflared binary to a fixed per-user path, points the service at that path
with automatic self-update disabled, and grants the user the service rights
needed to stop, start, and query it. Re-running is safe.
Use -WhatIf to inspect the operation without administrator privileges or writes.
See docs/windows-cloudflared.md for the background and the accepted risk.
.PARAMETER ServiceName
Name of the existing cloudflared tunnel service.
.PARAMETER UserName
Account that runs chezmoi apply and receives the service control rights.
#>
# The swap uses .NET APIs that Windows PowerShell 5.1 lacks; fail before any change.
#Requires -Version 7
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$ServiceName = 'Cloudflared',
    [string]$UserName = "$env:USERDOMAIN\$env:USERNAME"
)

$ErrorActionPreference = 'Stop'
$repositoryRoot = Split-Path -Parent $PSScriptRoot
$aquaConfig = Join-Path $repositoryRoot 'aqua.yaml'
# Keep this path in sync with run_onchange_after_update-cloudflared-service.ps1.tmpl.
$serviceExecutable = Join-Path $env:LOCALAPPDATA 'cloudflared-service\cloudflared.exe'
# Query config/status, enumerate dependents, start, stop, interrogate, user control, and read control.
# SERVICE_CHANGE_CONFIG (DC) is deliberately excluded so the user cannot repoint the service.
$serviceControlRights = 'CCLCSWRPWPLOCRRC'

function Get-ServiceArguments {
    <#
    .SYNOPSIS
    Returns the service command-line arguments with automatic self-update disabled.
    .PARAMETER PathName
    The current service command line, with or without a quoted executable path.
    .OUTPUTS
    The argument string that follows the executable path.
    #>
    param([string]$PathName)

    # aqua stores the binary inside a directory that also ends in ".exe", so an
    # unquoted path must end at an ".exe" that is followed by whitespace.
    if ($PathName -notmatch '^\s*(?:"(?<executable>[^"]+)"|(?<executable>\S+?\.exe)(?=\s|$))\s*(?<arguments>.*)$') {
        throw "Unexpected service command line: $PathName"
    }
    $arguments = $Matches.arguments.Trim()
    if ($arguments -notmatch '^tunnel\s') {
        throw "The service does not run 'cloudflared tunnel': $arguments"
    }
    # Self-update would rewrite the copied binary behind aqua's pinned version.
    if ($arguments -notmatch '(^|\s)--no-autoupdate(\s|$)') {
        $arguments = $arguments -replace '^tunnel\s+', 'tunnel --no-autoupdate '
    }
    return $arguments
}

function New-StagingFile {
    <#
    .SYNOPSIS
    Exclusively creates a uniquely named staging file beside its destination.
    .OUTPUTS
    The exact staging path this call created. Only that path may be removed
    on failure; a leftover whose ownership is unknown is never deleted.
    #>
    param([string]$DestinationPath)

    # [IO.File] resolves relative paths against the process working
    # directory, which can differ from the PowerShell location; resolve
    # first so the returned path is the file actually created.
    $DestinationPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DestinationPath)
    $directory = Split-Path -Parent $DestinationPath
    if (-not $directory) { $directory = '.' }
    $leaf = Split-Path -Leaf $DestinationPath
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $candidate = Join-Path $directory "$leaf.$([guid]::NewGuid().ToString('N')).new"
        try {
            $stream = [IO.File]::Open($candidate, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
            $stream.Dispose()
            return $candidate
        } catch [IO.IOException] {
            if (-not (Test-Path -LiteralPath $candidate)) { throw }
        }
    }
    throw "Could not create a unique staging file beside $DestinationPath"
}

function Remove-StagingFile {
    <#
    .SYNOPSIS
    Removes exactly the staging file this run created, reporting any leftover.
    #>
    param([string]$StagingPath)

    if (-not (Test-Path -LiteralPath $StagingPath -PathType Leaf)) { return }
    try {
        # This run created the file and owns its cleanup, so a confirmation
        # inherited from the caller must not silently leave it behind.
        # -Confirm:$false does not override -WhatIf, which still only reports.
        Remove-Item -LiteralPath $StagingPath -Force -Confirm:$false -ErrorAction Stop
    } catch {
        Write-Warning "Staging file remains at $StagingPath and was not removed: $_"
        return
    }
    if (-not $WhatIfPreference -and (Test-Path -LiteralPath $StagingPath -PathType Leaf)) {
        Write-Warning "Staging file remains at $StagingPath and was not removed."
    }
}

function Add-ServiceControlEntry {
    <#
    .SYNOPSIS
    Adds the service control ACE for the given SID unless an equal one already exists.
    .PARAMETER UserSid
    Security identifier of the account that receives the rights.
    .NOTES
    Changes the service security descriptor through sc.exe sdset.
    #>
    param([string]$UserSid)

    $securityDescriptor = ((& sc.exe sdshow $ServiceName) -join '').Trim()
    if ($LASTEXITCODE -ne 0 -or -not $securityDescriptor.StartsWith('D:')) {
        throw "Could not read the security descriptor of $ServiceName (exit code: $LASTEXITCODE)"
    }
    $accessControlEntry = "(A;;$serviceControlRights;;;$UserSid)"
    if ($securityDescriptor.Contains($accessControlEntry)) {
        Write-Host "Service control rights for $UserName are already present."
        return
    }
    # The ACE belongs to the DACL, so it must precede an optional SACL ("S:") section.
    $saclIndex = $securityDescriptor.IndexOf('S:')
    $updatedDescriptor = if ($saclIndex -ge 0) {
        $securityDescriptor.Insert($saclIndex, $accessControlEntry)
    } else {
        $securityDescriptor + $accessControlEntry
    }
    if ($PSCmdlet.ShouldProcess($ServiceName, "Grant $serviceControlRights to $UserName")) {
        & sc.exe sdset $ServiceName $updatedDescriptor | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "sc.exe sdset failed (exit code: $LASTEXITCODE)"
        }
    }
}

if (-not $WhatIfPreference) {
    $currentIdentity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $currentPrincipal = [Security.Principal.WindowsPrincipal]::new($currentIdentity)
    if (-not $currentPrincipal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this script in an administrator PowerShell, or use -WhatIf.'
    }
}

$service = Get-CimInstance Win32_Service -Filter "Name='$ServiceName'"
if (-not $service) {
    throw "Service not found: $ServiceName"
}
$serviceArguments = Get-ServiceArguments -PathName $service.PathName
# Embedded quotes in sc.exe binPath= are not passed through consistently across
# PowerShell versions, so only a space-free executable path is accepted.
if ($serviceExecutable.Contains(' ')) {
    throw "The service executable path must not contain spaces: $serviceExecutable"
}
$binaryPath = "$serviceExecutable $serviceArguments"
$userSid = ([Security.Principal.NTAccount]::new($UserName)).Translate(
    [Security.Principal.SecurityIdentifier]).Value

$aqua = (Get-Command aqua -ErrorAction Stop).Source
$sourceExecutable = (& $aqua -c $aquaConfig which cloudflared | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $sourceExecutable -PathType Leaf)) {
    throw "aqua could not resolve an installed cloudflared; run aqua install first (exit code: $LASTEXITCODE)"
}

$sourceHash = (Get-FileHash -LiteralPath $sourceExecutable).Hash
$isBinaryCurrent = (Test-Path -LiteralPath $serviceExecutable -PathType Leaf) -and
    (Get-FileHash -LiteralPath $serviceExecutable).Hash -eq $sourceHash
$originalPathName = $service.PathName
$isCommandLineCurrent = ($originalPathName.Trim() -replace '\s+', ' ') -ieq ($binaryPath -replace '\s+', ' ')

# Granting rights does not depend on the service state, so it stays outside the stopped window.
Add-ServiceControlEntry -UserSid $userSid

# Stopping the service interrupts the tunnel, so it happens only when the binary
# or the command line actually needs to change.
if ($isBinaryCurrent -and $isCommandLineCurrent) {
    Write-Host "$ServiceName already runs the current binary and command line."
    if ((Get-Service -Name $ServiceName).Status -ne 'Running' -and
        $PSCmdlet.ShouldProcess($ServiceName, 'Start service')) {
        Start-Service -Name $ServiceName -Confirm:$false
    }
} else {
    # The backup name is unique to this run, so a stale backup from an earlier
    # run is never touched and can never be mistaken for this run's backup
    # during rollback. The staging file itself is created only inside the
    # ShouldProcess block below, so -WhatIf creates nothing.
    $stagedExecutable = $null
    $previousExecutable = "$serviceExecutable.$([guid]::NewGuid().ToString('N')).old"
    if (-not $isBinaryCurrent -and $PSCmdlet.ShouldProcess($serviceExecutable, "Stage $sourceExecutable beside it")) {
        # Prepare and verify the copy before stopping, so a failed copy leaves the service untouched.
        New-Item -ItemType Directory -Force -Confirm:$false -Path (Split-Path -Parent $serviceExecutable) | Out-Null
        $stagedExecutable = New-StagingFile $serviceExecutable
        try {
            Copy-Item -LiteralPath $sourceExecutable -Destination $stagedExecutable -Force -Confirm:$false
            if ((Get-FileHash -LiteralPath $stagedExecutable).Hash -ne $sourceHash) {
                throw "The staged cloudflared binary does not match $sourceExecutable"
            }
        } catch {
            Remove-StagingFile $stagedExecutable
            throw
        }
    }

    if (-not $isBinaryCurrent -and -not $stagedExecutable -and -not $WhatIfPreference) {
        throw 'Staging the replacement binary was declined; the service was not stopped.'
    }
    $serviceStopped = $false
    $serviceStarted = $false
    $usedReplace = $false
    $binaryReplaced = $false
    $commandLineChanged = $false
    try {
        if ($PSCmdlet.ShouldProcess($ServiceName, 'Stop service')) {
            Stop-Service -Name $ServiceName -Confirm:$false
            $serviceStopped = $true
        }
        if (-not $isBinaryCurrent -and $PSCmdlet.ShouldProcess($serviceExecutable, "Replace with staged copy of $sourceExecutable")) {
            if (Test-Path -LiteralPath $serviceExecutable -PathType Leaf) {
                $usedReplace = $true
                [IO.File]::Replace($stagedExecutable, $serviceExecutable, $previousExecutable)
            } else {
                [IO.File]::Move($stagedExecutable, $serviceExecutable)
            }
            $binaryReplaced = $true
        }
        if (-not $isCommandLineCurrent -and $PSCmdlet.ShouldProcess($ServiceName, "Set binPath to $binaryPath")) {
            & sc.exe config $ServiceName binPath= $binaryPath | Out-Null
            if ($LASTEXITCODE -ne 0) {
                throw "sc.exe config failed (exit code: $LASTEXITCODE)"
            }
            $commandLineChanged = $true
        }
        if ($PSCmdlet.ShouldProcess($ServiceName, 'Start service')) {
            Start-Service -Name $ServiceName -Confirm:$false
            $serviceStarted = $true
        }
    }
    catch {
        # This host may be reached through the tunnel itself, so every failure in the
        # stopped window restores what changed and tries to bring the service back.
        $updateError = $_
        if ($stagedExecutable) { Remove-StagingFile $stagedExecutable }
        $rollbackErrors = @()
        if ($commandLineChanged) {
            try {
                # The CIM method takes the command line verbatim, unlike sc.exe binPath= quoting.
                $restoreResult = Get-CimInstance Win32_Service -Filter "Name='$ServiceName'" |
                    Invoke-CimMethod -MethodName Change -Arguments @{ PathName = $originalPathName } -Confirm:$false
                if ($restoreResult.ReturnValue -ne 0) {
                    throw "Win32_Service.Change returned $($restoreResult.ReturnValue)"
                }
            } catch {
                $rollbackErrors += "restore command line: $_"
            }
        }
        # Only a File.Replace in this run creates a backup worth restoring; the Move path
        # had no previous target, so any .old left there is stale. A partial Replace
        # failure can move the original to the backup and leave the target missing.
        $needsBinaryRestore = $usedReplace -and
            ($binaryReplaced -or -not (Test-Path -LiteralPath $serviceExecutable -PathType Leaf))
        if ($needsBinaryRestore -and (Test-Path -LiteralPath $previousExecutable -PathType Leaf)) {
            try {
                Stop-Service -Name $ServiceName -Confirm:$false -ErrorAction Stop
                [IO.File]::Copy($previousExecutable, $serviceExecutable, $true)
            } catch {
                $rollbackErrors += "restore binary: $_"
            }
        }
        # Restart only a service this run stopped or rolled back, so a stop declined
        # under -Confirm is not overridden by the rollback.
        if ($serviceStopped -or $needsBinaryRestore) {
            try {
                if ((Get-Service -Name $ServiceName).Status -ne 'Running') {
                    Start-Service -Name $ServiceName -Confirm:$false
                }
            } catch {
                $rollbackErrors += "restart service: $_"
            }
        }
        if ($rollbackErrors.Count -gt 0) {
            # Keep this run's backup as recovery material and name its exact
            # path, so it is neither silently accumulated nor guessed at.
            $leftoverNote = ''
            if (Test-Path -LiteralPath $previousExecutable -PathType Leaf) {
                $leftoverNote = " The previous binary remains at $previousExecutable for manual recovery."
            }
            throw "Updating $ServiceName failed: $updateError. Rollback also failed: $($rollbackErrors -join '; ').$leftoverNote"
        }
        # Recovery completed, so this run's backup is no longer needed.
        if ($usedReplace) { Remove-StagingFile $previousExecutable }
        throw "Updating $ServiceName failed and the previous state was restored: $updateError"
    }
    # A declined Replace leaves the staged copy behind; remove exactly the
    # file this run created. After a successful Replace or Move the staged
    # path no longer exists, so this is a no-op then.
    if ($stagedExecutable) { Remove-StagingFile $stagedExecutable }
    if ($binaryReplaced -and $usedReplace) {
        if ($serviceStarted) {
            # The new binary is running, so this run's backup is done.
            Remove-StagingFile $previousExecutable
        } elseif (Test-Path -LiteralPath $previousExecutable -PathType Leaf) {
            Write-Warning "The previous binary remains at $previousExecutable because starting $ServiceName was declined."
        }
    }
}

if (-not $WhatIfPreference) {
    Get-CimInstance Win32_Service -Filter "Name='$ServiceName'" | Select-Object State, PathName | Format-List
    & $serviceExecutable --version
}
