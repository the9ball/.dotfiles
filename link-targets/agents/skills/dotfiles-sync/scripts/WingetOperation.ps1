<#
.SYNOPSIS
Defines the dotfiles-sync winget stage, locking, and version helpers for dot-sourcing.
#>

<#
.SYNOPSIS
Checks PID and UTC start time. An unreadable process is treated as alive.
.PARAMETER ReadProcess
Optional process lookup used by offline tests. It must return the process or report why lookup failed.
#>
function Get-WingetProcessState([int] $ProcessId, [long] $StartTimeUtcTicks, [scriptblock] $ReadProcess) {
    try {
        $process = if ($ReadProcess) { & $ReadProcess $ProcessId } else { Get-Process -Id $ProcessId -ErrorAction Stop }
    } catch {
        if ($_.FullyQualifiedErrorId -like 'NoProcessFoundForGivenId,*') { return 'exited' }
        return 'unknown (treated as alive)'
    }
    try {
        $startTime = $process.StartTime
        if ($startTime -isnot [datetime]) { return 'unknown (treated as alive)' }
        if ($startTime.ToUniversalTime().Ticks -eq $StartTimeUtcTicks) { return 'alive' }
        return 'exited'
    } catch {
        return 'unknown (treated as alive)'
    }
}

<#
.SYNOPSIS
Reports the lock, its matching outcome, and process evidence for recovery.
.OUTPUTS
The outcome to record for the blocked operation, either not-run or pending.
#>
function Show-PendingWingetOperation(
    [string] $LockPath,
    [scriptblock] $ReadProcess,
    [scriptblock] $ListProcesses = { Get-Process -ErrorAction Stop }
) {
    try {
        $lock = Get-Content -LiteralPath $LockPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
        if ($lock.Kind -notin 'import', 'query', 'align', 'tools' -or
                $lock.OperationId -notmatch '^[0-9a-f-]{36}$' -or $lock.StepDirectory -isnot [string] -or -not $lock.StepDirectory -or
                $lock.ProcessId -isnot [long] -or $lock.ProcessId -le 0 -or $lock.ProcessId -gt [int]::MaxValue -or
                $lock.StartTimeUtcTicks -isnot [long] -or $lock.StartTimeUtcTicks -le 0) {
            throw 'The lock record is incomplete.'
        }
    } catch {
        Write-Warning "Pending winget operation: lock is unavailable or unreadable at $LockPath ($_)"
        return 'pending'
    }

    $ownerState = Get-WingetProcessState $lock.ProcessId $lock.StartTimeUtcTicks $ReadProcess
    Write-Warning "Winget lock: $($lock.Kind) $($lock.OperationId), directory $($lock.StepDirectory), owner $($lock.ProcessId) ($ownerState)"
    if ($ownerState -eq 'alive') { return 'not-run' }

    Write-Warning "Pending winget operation at $LockPath"
    $outcome = Get-Content -LiteralPath (Join-Path $lock.StepDirectory "$($lock.OperationId).exit") -Raw -ErrorAction SilentlyContinue
    if ($outcome -and $outcome.Trim()) { Write-Warning "Recorded outcome: $($outcome.Trim())" }
    $workerState = 'not applicable'
    if ($lock.Kind -eq 'align') {
        $workerState = 'unknown (treated as alive)'
        $identity = Get-Content -LiteralPath (Join-Path $lock.StepDirectory 'worker.pid') -Raw -ErrorAction SilentlyContinue
        if ($identity -match '^([1-9][0-9]{0,9}) ([1-9][0-9]{0,18})\s*$') {
            $workerProcessId = 0
            $workerStartTime = 0L
            if ([int]::TryParse($Matches[1], [ref] $workerProcessId) -and [long]::TryParse($Matches[2], [ref] $workerStartTime)) {
                $workerState = Get-WingetProcessState $workerProcessId $workerStartTime $ReadProcess
            }
        }
    }
    Write-Warning "Elevated worker: $workerState"
    try {
        $processes = @(& $ListProcesses)
        $wingetProcesses = @($processes | Where-Object ProcessName -eq 'winget')
        # Common names provide initial evidence; recovery also requires checking vendor-specific installers.
        $installerProcesses = @($processes | Where-Object { $_.ProcessName -match '^(msiexec|setup|install(er)?|unins[0-9]*|msdeploy)$' })
        Write-Warning "winget.exe: $(if ($wingetProcesses) { $wingetProcesses.Id -join ', ' } else { 'none found' })"
        Write-Warning "Common installers: $(if ($installerProcesses) { $installerProcesses.ProcessName -join ', ' } else { 'none found' })"
    } catch {
        Write-Warning "winget.exe and installer liveness could not be determined ($_)"
        return 'pending'
    }
    if ($ownerState -eq 'exited' -and $workerState -in 'exited', 'not applicable' -and
            -not $wingetProcesses -and -not $installerProcesses) {
        Write-Warning 'Verify all installers for this operation have stopped before asking the user to decide on manual release.'
    }
    return 'pending'
}

<#
.SYNOPSIS
Atomically takes the shared lock and records the wrapper and operation directory.
#>
function Enter-WingetOperation([string] $LockPath, [string] $Kind, [string] $OperationId, [string] $StepDirectory) {
    $stream = $null
    try {
        $null = [IO.Directory]::CreateDirectory((Split-Path -Parent $LockPath))
        $owner = Get-Process -Id $PID -ErrorAction Stop
        $record = @{
            Kind = $Kind
            OperationId = $OperationId
            ProcessId = $PID
            StartTimeUtcTicks = $owner.StartTime.ToUniversalTime().Ticks
            StepDirectory = $StepDirectory
        } | ConvertTo-Json -Compress
        $stream = [IO.File]::Open($LockPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        $bytes = [Text.Encoding]::UTF8.GetBytes($record)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush()
        return 'acquired'
    } catch {
        Write-Warning "Winget operation was not started: $($_.Exception.Message)"
    } finally {
        if ($stream) { $stream.Dispose() }
    }
    Show-PendingWingetOperation -LockPath $LockPath
}

<#
.SYNOPSIS
Publishes the outcome via a same-directory rename, so readers see a complete result.
#>
function Write-WingetOutcome([string] $Path, [string] $Outcome) {
    Set-Content -LiteralPath "$Path.tmp" -Value $Outcome -ErrorAction Stop
    Move-Item -LiteralPath "$Path.tmp" -Destination $Path -ErrorAction Stop
}

<#
.SYNOPSIS
Releases only this operation's lock, once its outcome has been published.
#>
function Exit-WingetOperation([string] $LockPath, [string] $OperationId, [string] $OutcomePath) {
    if (-not (Test-Path -LiteralPath $OutcomePath -PathType Leaf)) {
        Write-Warning "Outcome unavailable. Keeping the winget lock pending at $LockPath."
        return
    }
    try {
        $lock = Get-Content -LiteralPath $LockPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
        if ($lock.OperationId -ne $OperationId) { throw 'The operation ID changed.' }
        Remove-Item -LiteralPath $LockPath -ErrorAction Stop
    } catch {
        Write-Warning "Winget lock was not released at $LockPath ($_)"
    }
}

<#
.SYNOPSIS
Converts a numeric version to four parts or returns no value for an unsupported version.
#>
function ConvertTo-WingetVersion($Value) {
    if ($Value -isnot [string] -or $Value -notmatch '\A[0-9]+(\.[0-9]+){1,3}\z') { return }
    $parts = ($Value.Split('.') + @('0', '0'))[0..3]
    $normalized = $null
    if ([version]::TryParse(($parts -join '.'), [ref] $normalized)) { return $normalized }
}

<#
.SYNOPSIS
Exports installed versions under the lock and returns the reported version strings by ID.
#>
function Get-InstalledWingetVersions([string] $Winget, [string] $ExportPath) {
    $global:LASTEXITCODE = $null
    & $Winget export --output $ExportPath --source winget --include-versions --accept-source-agreements --disable-interactivity *> "$ExportPath.log"
    if ($LASTEXITCODE -ne 0) { throw "winget export failed (exit $LASTEXITCODE). Log: $ExportPath.log" }
    Read-WingetExport -Path $ExportPath
}

<#
.SYNOPSIS
Reads a saved export as a lookup of installed versions, with ambiguous IDs mapped to null.
#>
function Read-WingetExport([string] $Path) {
    $manifest = Get-Content -LiteralPath $Path -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    $installedVersions = @{}
    foreach ($package in $manifest.Sources.Packages) {
        if ($package.PackageIdentifier -isnot [string] -or -not $package.PackageIdentifier) { continue }
        # A duplicate export entry cannot establish a unique installed version.
        if ($installedVersions.ContainsKey($package.PackageIdentifier)) {
            $installedVersions[$package.PackageIdentifier] = $null
        } else {
            $installedVersions[$package.PackageIdentifier] = $package.Version
        }
    }
    return $installedVersions
}

<#
.SYNOPSIS
Runs a stage under the shared lock and records its outcome before releasing the lock.
.PARAMETER Run
The stage block, which receives the operation directory and returns one outcome string.
#>
function Invoke-WingetOperation(
    [string] $LockPath, [string] $Kind, [string] $OperationId,
    [string] $StepDirectory, [scriptblock] $Run
) {
    $operationDirectory = if ($Kind -eq 'align') {
        (New-Item -ItemType Directory -Path (Join-Path $StepDirectory $OperationId) -ErrorAction Stop).FullName
    } else { $StepDirectory }
    $outcomePath = Join-Path $operationDirectory "$OperationId.exit"
    $lockState = Enter-WingetOperation $LockPath $Kind $OperationId $operationDirectory
    if ($lockState -ne 'acquired') {
        Write-WingetOutcome $outcomePath $lockState
        return $lockState
    }
    try {
        $outcome = if (Get-Process -Name winget -ErrorAction SilentlyContinue) { 'not-run' }
            else { & $Run $operationDirectory }
        Write-WingetOutcome $outcomePath $outcome
        return $outcome
    } finally {
        Exit-WingetOperation $LockPath $OperationId $outcomePath
    }
}

<#
.SYNOPSIS
Starts the import with the supplied manifest and waits for its native exit code.
.OUTPUTS
The exit code or start-failed. Standard output, errors, and process identity go to per-operation files.
#>
function Invoke-WingetImport([string] $Winget, [string] $ImportFile, [string] $LogBase) {
    try {
        $arguments = @(
            'import', '--import-file', "`"$ImportFile`"", '--no-upgrade', '--ignore-unavailable',
            '--accept-source-agreements', '--accept-package-agreements', '--disable-interactivity'
        )
        $importProcess = Start-Process -FilePath $Winget -ArgumentList $arguments -NoNewWindow -PassThru `
            -RedirectStandardOutput "$LogBase.import.log" -RedirectStandardError "$LogBase.import.err" -ErrorAction Stop
    } catch {
        "$_" | Set-Content -LiteralPath "$LogBase.start-error" -ErrorAction Stop
        return 'start-failed'
    }
    $null = $importProcess.Handle
    try {
        "$($importProcess.Id) $($importProcess.StartTime.ToUniversalTime().Ticks)" |
            Set-Content -LiteralPath "$LogBase.import.pid" -ErrorAction Stop
    } catch {
        # The lock must still cover the running import when recording its identity fails.
        Write-Warning "Could not record the import process identity ($_)"
    }
    $importProcess.WaitForExit()
    return "$($importProcess.ExitCode)"
}

<#
.SYNOPSIS
Checks one exact package ID and records its list output and exit code.
#>
function Get-WingetPackageCheck([string] $Winget, [string] $PackageId, [string] $LogBase) {
    if ($PackageId -notmatch '\A[A-Za-z0-9][A-Za-z0-9_+-]*(\.[A-Za-z0-9][A-Za-z0-9_+-]*)+\z') {
        throw "Invalid package ID in the fixed winget manifest: '$PackageId'."
    }
    $global:LASTEXITCODE = $null
    & $Winget list --id $PackageId --exact --accept-source-agreements --disable-interactivity *> "$LogBase.list-$PackageId.log"
    [pscustomobject]@{ PackageId = $PackageId; ExitCode = $LASTEXITCODE }
}

<#
.SYNOPSIS
Classifies the packages confirmed installed using the export captured under the operation lock.
#>
function Get-WingetAlignment([object[]] $Packages, [string[]] $ConfirmedIds, [System.Collections.IDictionary] $InstalledVersions) {
    foreach ($package in $Packages) {
        $packageId = $package.PackageIdentifier
        if ($packageId -notin $ConfirmedIds) { continue }
        $pinnedVersion = ConvertTo-WingetVersion $package.Version
        $installedVersion = ConvertTo-WingetVersion $InstalledVersions[$packageId]
        $classification = if ($null -eq $pinnedVersion -or $null -eq $installedVersion) { 'Unknown' }
            elseif ($installedVersion -lt $pinnedVersion) { 'Upgrade' }
            elseif ($installedVersion -gt $pinnedVersion) { 'Ahead' }
            else { 'Match' }
        [pscustomobject]@{
            PackageId = $packageId
            Pinned = $package.Version
            Installed = $InstalledVersions[$packageId]
            Classification = $classification
            InstalledAfter = $null
            Result = $null
            UpgradeStatus = $null
        }
    }
}

<#
.SYNOPSIS
Records the normalized reach result and the independent worker status on each targeted row.
#>
function Set-WingetAlignmentResults(
    [object[]] $Targets, [System.Collections.IDictionary] $InstalledAfter, [string] $ResultPath
) {
    $resultsById = @{}
    if (Test-Path -LiteralPath $ResultPath -PathType Leaf) {
        foreach ($result in (Get-Content -LiteralPath $ResultPath -Raw | ConvertFrom-Json)) {
            $resultsById[$result.PackageId] = $result
        }
    }
    foreach ($target in $Targets) {
        $result = $resultsById[$target.PackageId]
        $target.InstalledAfter = $InstalledAfter[$target.PackageId]
        $pinnedVersion = ConvertTo-WingetVersion $target.Pinned
        $observedVersion = ConvertTo-WingetVersion $target.InstalledAfter
        $target.Result = if ($observedVersion -eq $pinnedVersion) { 'Reached' } else { 'NotReached' }
        # Keep actual reach separate from pin and reboot reasons reported by the worker.
        $target.UpgradeStatus = if ($null -eq $result) { 'NoResult' }
            elseif ($result.ExitCode -in '0x00000669', '0x00000BC2', '0x8A150109', '0x8A15010A', '0x8A15010B') { 'RebootRequired' }
            else { $result.Status }
    }
}
