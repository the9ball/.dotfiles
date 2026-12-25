#Requires -Version 7
<#
.SYNOPSIS
Upgrades installed winget copies with at most one UAC approval.

.DESCRIPTION
Upgrades user copies in the caller and machine copies in one elevated worker.
In an administrator shell the caller upgrades machine copies in-process.

Each winget run is logged as UTF-8 in a new directory under the temporary
directory. The script prints a per-package summary and the log directory path.

.PARAMETER PackageId
Exact winget package IDs to upgrade. Comma-separated values are also accepted so
the script can be called with `pwsh -File`, which passes each argument as one
string.

.PARAMETER VersionManifest
Optional copy of winget.json with a pinned Version for every requested package.
Each upgrade is limited to that exact version in the winget source.

.PARAMETER TargetCopy
Optional exact copies in PackageId:user or PackageId:machine form. When omitted,
all installed copies of each requested package are considered.

.PARAMETER WorkDirectory
Optional path to a dedicated, empty work directory. The sync wrapper uses this to locate the
worker identity even if the upgrade is interrupted.

.PARAMETER WorkerRequestPath
Internal parameter used by the elevated worker process. Do not pass it directly.

.EXAMPLE
pwsh -NoProfile -File .\Invoke-WingetUpgrade.ps1 -PackageId WinMerge.WinMerge,Microsoft.WindowsTerminal

.OUTPUTS
System.String

.NOTES
Exit Codes:
0 - Every copy succeeded or was skipped.
1 - At least one copy failed, was blocked, or was not run. A batch whose
    completion cannot be confirmed also returns 1 without writing upgrade.state.
2 - Preparation failed or elevation was cancelled, with proof that no copy
    started. If a user copy already ran, the batch instead returns 1.

The work directory's upgrade.state records not-started or completed when the
batch can prove its state. An absent or unreadable record leaves completion
unknown regardless of the exit code.

Trust assumption: the elevated worker runs this script, the current pwsh
executable, and a request file from locations the current user can write to.
Package IDs and pinned versions are validated again in the worker so a changed request cannot add
winget options, but a process running as the same user could still replace these
files. UAC is not a security boundary against such a process.
#>
[CmdletBinding(DefaultParameterSetName = 'Upgrade')]
param(
    [Parameter(ParameterSetName = 'Upgrade')]
    [AllowEmptyString()]
    [string[]] $PackageId,

    [Parameter(ParameterSetName = 'Upgrade')]
    [string] $VersionManifest,

    [Parameter(ParameterSetName = 'Upgrade')]
    [string] $WorkDirectory,

    [Parameter(ParameterSetName = 'Upgrade')]
    [string[]] $TargetCopy,

    [Parameter(Mandatory, ParameterSetName = 'Worker')]
    [string] $WorkerRequestPath
)

function Test-IsAdministrator {
    <#
    .SYNOPSIS
    Returns whether the current process runs with an elevated administrator token.
    #>
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function ConvertTo-ExitCodeText {
    <#
    .SYNOPSIS
    Formats a native exit code as eight-digit unsigned hex text, such as 0x8A15002B.
    .PARAMETER ExitCode
    The exit code as reported by $LASTEXITCODE, which is negative for HRESULTs.
    .OUTPUTS
    System.String
    #>
    param([Parameter(Mandatory)] [long] $ExitCode)

    return '0x{0:X8}' -f ($ExitCode -band 0xFFFFFFFFL)
}

function Get-UpgradeStatus {
    <#
    .SYNOPSIS
    Maps a winget exit code to the status name used in the summary.
    .PARAMETER ExitCodeText
    The exit code formatted by ConvertTo-ExitCodeText.
    .OUTPUTS
    System.String. 'Failed' for any code without a specific meaning here.
    #>
    param([Parameter(Mandatory)] [string] $ExitCodeText)

    switch ($ExitCodeText) {
        '0x00000000' { 'Upgraded' }
        '0x8A15002B' { 'NoUpgradeAvailable' }
        '0x8A150068' { 'BlockedByPin' }
        '0x8A150014' { 'NotInstalled' }
        default { 'Failed' }
    }
}

function Get-NormalizedPackageIds {
    <#
    .SYNOPSIS
    Splits comma-separated values, trims them, and validates every package ID.
    .PARAMETER RawPackageIds
    Package IDs as received from the command line or the worker request.
    .OUTPUTS
    System.String[]. Unique IDs in their original order.
    .NOTES
    Throws when an ID contains characters outside the winget ID pattern, so no
    value can be interpreted as an extra winget option.
    #>
    param([Parameter(Mandatory)] [AllowEmptyString()] [string[]] $RawPackageIds)

    $normalizedIds = [Collections.Generic.List[string]]::new()
    foreach ($rawValue in $RawPackageIds) {
        foreach ($candidateId in ($rawValue -split ',')) {
            $trimmedId = $candidateId.Trim()
            if ($trimmedId -eq '') {
                continue
            }
            if ($trimmedId -notmatch '\A[A-Za-z0-9][A-Za-z0-9._+-]*\z') {
                throw "Invalid winget package ID: '$trimmedId'"
            }
            if ($trimmedId -notin $normalizedIds) {
                $normalizedIds.Add($trimmedId)
            }
        }
    }
    if ($normalizedIds.Count -eq 0) {
        throw 'No package IDs were given.'
    }
    return $normalizedIds.ToArray()
}

function Assert-PinnedVersions {
    <#
    .SYNOPSIS
    Rejects a pinned batch unless every requested ID maps to a numeric version.
    #>
    param([string[]] $Ids, [System.Collections.IDictionary] $Versions)

    foreach ($id in $Ids) {
        if ($null -eq $Versions -or $Versions[$id] -isnot [string] -or $Versions[$id] -notmatch '\A[0-9]+(\.[0-9]+){1,3}\z') {
            throw "Missing or invalid pinned version for '$id'."
        }
    }
}

function New-StagingFile {
    <#
    .SYNOPSIS
    Exclusively creates a uniquely named staging file beside its destination.
    .OUTPUTS
    The exact staging path this call created. Only that path may be removed
    on failure; a leftover whose ownership is unknown is never deleted.
    #>
    param([string] $DestinationPath)

    # [IO.File] resolves relative paths against the process working
    # directory, which can differ from the PowerShell location; resolve
    # first so the returned path is the file actually created.
    $DestinationPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DestinationPath)
    $directory = Split-Path -Parent $DestinationPath
    if (-not $directory) { $directory = '.' }
    $leaf = Split-Path -Leaf $DestinationPath
    for ($attempt = 0; $attempt -lt 100; $attempt++) {
        $candidate = Join-Path $directory "$leaf.$([guid]::NewGuid().ToString('N')).tmp"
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
    param([string] $StagingPath)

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

function Write-WorkerIdentity {
    <#
    .SYNOPSIS
    Records the process to check before a pending synchronization lock can be released.
    #>
    param([string] $WorkDirectory)

    $process = Get-Process -Id $PID
    $identityPath = Join-Path $WorkDirectory 'worker.pid'
    $stagingPath = New-StagingFile $identityPath
    try {
        "$PID $($process.StartTime.ToUniversalTime().Ticks)" | Set-Content -LiteralPath $stagingPath -Encoding utf8
        Move-Item -LiteralPath $stagingPath -Destination $identityPath
    } finally {
        Remove-StagingFile $stagingPath
    }
}


<#
.SYNOPSIS
Pads a D1 version to four numeric components, returning no value for an unreadable version.
#>
function ConvertTo-WingetVersion($Value) {
    if ($Value -isnot [string] -or $Value -notmatch '\A[0-9]+(\.[0-9]+){1,3}\z') { return }
    $parts = ($Value.Split('.') + @('0', '0'))[0..3]
    $normalized = $null
    if ([version]::TryParse(($parts -join '.'), [ref] $normalized)) { return $normalized }
}

<#
.SYNOPSIS
Reads the installed version from exactly one list row with exactly one ID token.
#>
function Read-WingetListVersion([string[]] $Lines, [string] $Id) {
    $headerPattern = '^\s*(?:Name|名前)\s+ID(?<gap>[ \t]+)(?:Version|バージョン)(?:[ \t]+(?:Available|利用可能))?(?:[ \t]+(?:Source|ソース))?[ \t]*$'
    $headers = @($Lines | Select-String -Pattern $headerPattern)
    if ($headers.Count -ne 1) { return }
    $versionOffset = 2 + $headers[0].Matches[0].Groups['gap'].Length

    $pattern = '(?<!\S)' + [regex]::Escape($Id) + '(?!\S)'
    $rows = @($Lines | Where-Object { $_ -imatch $pattern })
    if ($rows.Count -ne 1 -or $rows[0] -match '…') { return }
    $tokens = [regex]::Matches($rows[0], $pattern, 'IgnoreCase')
    if ($tokens.Count -ne 1) { return }
    $version = [regex]::Match($rows[0].Substring($tokens[0].Index + $Id.Length), '^\s+(\S+)')
    # Measure from the ID to avoid depending on the display width of the package name.
    # An empty installed-version cell can leave the available version as the next token.
    if ($Id.Length + $version.Groups[1].Index -ne $versionOffset) { return }
    if ($version.Success -and (ConvertTo-WingetVersion $version.Groups[1].Value)) { $version.Groups[1].Value }
}

<#
.SYNOPSIS
Runs a native winget command with UTF-8 logging and returns its numeric exit code.
#>
function Invoke-WingetCommand([string[]] $Arguments, [string] $LogPath) {
    $winget = (Get-Command winget -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $PSNativeCommandUseErrorActionPreference = $false
    $previousEncoding = [Console]::OutputEncoding
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    try {
        $global:LASTEXITCODE = $null
        & $winget @Arguments *>&1 | Out-File -LiteralPath $LogPath -Encoding utf8
        if ($null -eq $LASTEXITCODE) { throw 'winget did not return an exit code.' }
        return $LASTEXITCODE
    } finally { [Console]::OutputEncoding = $previousEncoding }
}

<#
.SYNOPSIS
Queries both installed scopes and returns their versions and whether the queries were conclusive.
#>
function Get-WingetScope([string] $Id, [string] $LogBase, [switch] $ReadVersions, [scriptblock] $RunWinget = ${function:Invoke-WingetCommand}) {
    $scopes = @{}
    $inconclusive = $false
    foreach ($scope in 'user', 'machine') {
        $log = "$LogBase.scope-$scope.log"
        try {
            $code = & $RunWinget @('list', '--id', $Id, '--exact', '--scope', $scope, '--accept-source-agreements', '--disable-interactivity') $log
            if ($code -eq 0) {
                $scopes[$scope] = if ($ReadVersions) { Read-WingetListVersion (Get-Content -LiteralPath $log) $Id }
            } elseif ($code -ne -1978335212) { $inconclusive = $true }
        } catch {
            Write-Warning "Cannot query '$Id' in scope '$scope': $_"
            $inconclusive = $true
        }
    }
    if ($inconclusive) { $scopes.Clear() }
    return @{ Versions = $scopes; Inconclusive = $inconclusive }
}

<#
.SYNOPSIS
Atomically publishes a result array or a single terminal state file.
#>
function Write-WingetBatchFile([string] $Path, [string] $Content) {
    if (Test-Path -LiteralPath $Path -PathType Container) {
        throw "Cannot publish a file over the directory at $Path"
    }
    $stagingPath = New-StagingFile $Path
    try {
        Set-Content -LiteralPath $stagingPath -Value $Content -Encoding utf8
        Move-Item -LiteralPath $stagingPath -Destination $Path -Force
    } finally {
        Remove-StagingFile $stagingPath
    }
}

<#
.SYNOPSIS
Runs the explicit copies sequentially and saves completed rows after each native exit.
#>
function Invoke-WingetCopyBatch($Copies, $Results, [string] $ResultPath, [scriptblock] $RunWinget) {
    foreach ($copy in $Copies) {
        $id, $scope = $copy.PackageId, $copy.Scope
        $arguments = @('upgrade', '--id', $id, '--exact', '--scope', $scope, '--silent',
            '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements')
        if ($copy.Version) { $arguments += '--version', $copy.Version, '--source', 'winget' }
        Write-Host "upgrading $id ($scope)"
        $logPath = Join-Path (Split-Path -Parent $ResultPath) "$id.$scope.log"
        $code = & $RunWinget $arguments $logPath
        if ($null -eq $code) { throw "No exit code for '$id' ($scope)." }
        $hex = ConvertTo-ExitCodeText $code
        $Results.Add([pscustomobject]@{ PackageId = $id; Scope = $scope; ExitCode = $hex; Status = (Get-UpgradeStatus $hex); Reason = $null })
        Write-WingetBatchFile $ResultPath (ConvertTo-Json -InputObject $Results.ToArray())
    }
}

<#
.SYNOPSIS
Executes only validated machine copies in the elevated worker and publishes machine completion.
#>
function Invoke-ElevatedWorker([string] $RequestPath, [scriptblock] $RunWinget = ${function:Invoke-WingetCommand}) {
    $ErrorActionPreference = 'Stop'
    $directory = Split-Path -Parent $RequestPath
    try {
        Write-WorkerIdentity $directory
        $copies = @(Get-Content -LiteralPath $RequestPath -Raw | ConvertFrom-Json -AsHashtable)
        $ids = @(Get-NormalizedPackageIds -RawPackageIds @($copies.PackageId))
        foreach ($copy in $copies) {
            if ($copy.PackageId -isnot [string] -or $copy.PackageId -notin $ids -or
                $copy.Scope -isnot [string] -or $copy.Scope -cne 'machine' -or
                ($null -ne $copy.Version -and ($copy.Version -isnot [string] -or $copy.Version -notmatch '\A[0-9]+(\.[0-9]+){1,3}\z'))) {
                throw 'Invalid machine copy in the worker request.'
            }
        }
        Invoke-WingetCopyBatch $copies ([Collections.Generic.List[object]]::new()) (Join-Path $directory 'machine-results.json') $RunWinget
        Write-WingetBatchFile (Join-Path $directory 'machine.state') 'completed'
        return 0
    } catch {
        $_ | Out-String | Set-Content -LiteralPath (Join-Path $directory 'worker-error.txt')
        return 1
    }
}

<#
.SYNOPSIS
Starts the elevated PowerShell worker and waits for it to exit.
#>
function Invoke-WingetWorkerProcess([string] $Executable, [string[]] $Arguments) {
    $startInfo = [Diagnostics.ProcessStartInfo]::new()
    $startInfo.FileName = $Executable
    $startInfo.Arguments = $Arguments -join ' '
    $startInfo.UseShellExecute = $true
    $startInfo.Verb = 'runas'
    $startInfo.WindowStyle = [Diagnostics.ProcessWindowStyle]::Minimized

    # Start-Process can discard the underlying Win32 error code needed to identify UAC cancellation.
    $worker = [Diagnostics.Process]::Start($startInfo)
    if ($null -eq $worker) { throw 'The elevated worker did not return a process handle.' }
    try {
        $worker.WaitForExit()
    } finally {
        $worker.Dispose()
    }
}

<#
.SYNOPSIS
Starts the requested machine phase, distinguishing a proven failure to launch from an unknown wait result.
#>
function Start-WingetMachinePhase($Copies, [string] $Directory, [scriptblock] $StartWorker) {
    try {
        $request = Join-Path $Directory 'request.json'
        Write-WingetBatchFile $request (ConvertTo-Json -InputObject @($Copies))
        $executable = (Get-Process -Id $PID -ErrorAction Stop).Path
        # The launcher passes a single command line, so quote both paths.
        $arguments = @('-NoProfile', '-File', "`"$PSCommandPath`"", '-WorkerRequestPath', "`"$request`"")
        Write-WingetBatchFile (Join-Path $Directory 'elevation.state') 'attempted'
    } catch {
        Write-Warning "Cannot prepare the elevated phase: $_"
        Write-WingetBatchFile (Join-Path $Directory 'elevation.state') 'not-needed'
        return 'not-started'
    }
    try {
        $null = & $StartWorker $executable $arguments
        return 'finished'
    } catch {
        Write-Warning "Cannot start or wait for the elevated phase: $_"
        $exception = $_.Exception
        while ($exception -and $exception -isnot [ComponentModel.Win32Exception]) { $exception = $exception.InnerException }
        if ($exception -and $exception.NativeErrorCode -eq 1223) { return 'not-started' }
        return 'pending'
    }
}

<#
.SYNOPSIS
Selects exact installed copies, runs user then machine updates, and publishes only confirmed caller outcomes.
#>
function Invoke-WingetUpgrade {
    param(
        [string[]] $PackageId, [string] $VersionManifest, [string] $WorkDirectory, [string[]] $TargetCopy,
        [scriptblock] $RunWinget = ${function:Invoke-WingetCommand},
        [scriptblock] $StartWorker = ${function:Invoke-WingetWorkerProcess},
        [scriptblock] $IsAdministrator = ${function:Test-IsAdministrator}
    )
    Set-StrictMode -Version Latest
    $ErrorActionPreference = 'Stop'
    try {
        if ($PSBoundParameters.ContainsKey('WorkDirectory')) {
            $directory = Get-Item -LiteralPath $WorkDirectory
            if (-not $directory.PSIsContainer -or @(Get-ChildItem -LiteralPath $directory.FullName -Force).Count) {
                throw 'The supplied work directory must be empty.'
            }
            $WorkDirectory = $directory.FullName
        } else {
            $WorkDirectory = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) "winget-upgrade-$([guid]::NewGuid())")).FullName
        }
    } catch {
        Write-Error -Message $_.Exception.Message -ErrorAction Continue
        return 2
    }
    Write-Host "Logs: $WorkDirectory"
    try {
        $ids = @(Get-NormalizedPackageIds -RawPackageIds $PackageId)
        $versions = @{}
        if ($PSBoundParameters.ContainsKey('VersionManifest')) {
            $manifest = Get-Content -LiteralPath $VersionManifest -Raw | ConvertFrom-Json -AsHashtable
            foreach ($id in $ids) {
                $packages = @($manifest.Sources.Packages | Where-Object PackageIdentifier -eq $id)
                if ($packages.Count -ne 1) { throw "Expected exactly one manifest entry for '$id'." }
                $versions[$id] = $packages[0]['Version']
            }
            Assert-PinnedVersions $ids $versions
        }
        $selected = @{}
        foreach ($target in ($TargetCopy -split ',' | Where-Object { $_ })) {
            if ($target -notmatch '\A([^:]+):(user|machine)\z' -or $Matches[1] -notin $ids) {
                throw "Invalid target copy '$target'. Use PackageId:user or PackageId:machine."
            }
            $selected[$Matches[1]] = @($selected[$Matches[1]] | Where-Object { $_ }) + $Matches[2].ToLowerInvariant()
        }
        if ($PSBoundParameters.ContainsKey('TargetCopy') -and -not $selected.Count) { throw 'No target copies were given.' }
        $administrator = & $IsAdministrator
    } catch {
        if ($WorkDirectory) { Write-WingetBatchFile (Join-Path $WorkDirectory 'upgrade.state') 'not-started' }
        Write-Error -Message $_.Exception.Message -ErrorAction Continue
        return 2
    }
    $results = [Collections.Generic.List[object]]::new()
    $resultPath = Join-Path $WorkDirectory 'result.json'
    $pending = @{ user = [Collections.Generic.List[object]]::new(); machine = [Collections.Generic.List[object]]::new() }
    foreach ($id in $ids) {
        if ($selected.Count -and -not $selected.ContainsKey($id)) { continue }
        $probe = Get-WingetScope $id (Join-Path $WorkDirectory $id) -ReadVersions:($versions.Count -gt 0) -RunWinget $RunWinget
        $scopes = $probe.Versions
        $installScopes = if ($selected.Count) { $selected[$id] } elseif ($scopes.Count) { $scopes.Keys } else { 'unknown' }
        foreach ($scope in ($installScopes | Sort-Object -Unique)) {
            $status = 'NotRun'
            $reason = if ($probe.Inconclusive -or $scope -eq 'unknown') {
                if ($administrator) { 'Run from a non-elevated shell.' } else { 'Cannot determine the installed scope.' }
            } elseif (-not $scopes.ContainsKey($scope)) { 'The copy is absent from the requested scope.' }
                elseif ($administrator -and $scope -eq 'user') { 'Run from a non-elevated shell.' }
            if (-not $reason -and $versions.Count) {
                $installedVersion = ConvertTo-WingetVersion $scopes[$scope]
                $pinnedVersion = ConvertTo-WingetVersion $versions[$id]
                if ($null -eq $installedVersion -or $null -eq $pinnedVersion) { $reason = 'Cannot read the installed or pinned version.' }
                elseif ($installedVersion -gt $pinnedVersion) { $reason = 'The installed version is newer than the pin.' }
                elseif ($installedVersion -eq $pinnedVersion) { $status = 'Skipped'; $reason = 'Already at the pinned version.' }
            }
            if ($reason) {
                $results.Add([pscustomobject]@{ PackageId = $id; Scope = $scope; ExitCode = $null; Status = $status; Reason = $reason })
            } else {
                $pending[$scope].Add(@{ PackageId = $id; Scope = $scope; Version = $versions[$id] })
            }
        }
    }

    $state = 'completed'
    try {
        Write-WingetBatchFile $resultPath (ConvertTo-Json -InputObject $results.ToArray())
        if ($administrator -or -not $pending.machine.Count) {
            Write-WingetBatchFile (Join-Path $WorkDirectory 'elevation.state') 'not-needed'
        }
    } catch {
        Write-Warning "Cannot prepare the batch: $_"
        Write-WingetBatchFile (Join-Path $WorkDirectory 'upgrade.state') 'not-started'
        return 2
    }
    try {
        Invoke-WingetCopyBatch $pending.user $results $resultPath $RunWinget
        if ($pending.machine.Count -and $administrator) {
            Invoke-WingetCopyBatch $pending.machine $results $resultPath $RunWinget
            Write-WingetBatchFile (Join-Path $WorkDirectory 'machine.state') 'completed'
        } elseif ($pending.machine.Count) {
            $phase = Start-WingetMachinePhase $pending.machine $WorkDirectory $StartWorker
            if ($phase -eq 'not-started') {
                foreach ($copy in $pending.machine) {
                    $results.Add([pscustomobject]@{ PackageId = $copy.PackageId; Scope = $copy.Scope; ExitCode = $null
                        Status = 'NotRun'; Reason = 'Elevation was cancelled or could not be prepared.' })
                }
                if (-not $pending.user.Count) { $state = 'not-started' }
            } else {
                $machineResultsPath = Join-Path $WorkDirectory 'machine-results.json'
                $machineResults = @(Get-Content -LiteralPath $machineResultsPath -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json)
                $results.AddRange([object[]] $machineResults)
                if ($phase -ne 'finished' -or $machineResults.Count -ne $pending.machine.Count -or
                    (Get-Content -LiteralPath (Join-Path $WorkDirectory 'machine.state') -ErrorAction SilentlyContinue) -cne 'completed') {
                    $state = 'pending'
                }
            }
            Write-WingetBatchFile $resultPath (ConvertTo-Json -InputObject $results.ToArray())
        }
    } catch {
        Write-Warning "Upgrade completion is unknown: $_"
        $state = 'pending'
    }

    $results | Format-Table PackageId, Scope, Status, ExitCode, Reason -AutoSize | Out-Host
    $workerError = Get-Content -LiteralPath (Join-Path $WorkDirectory 'worker-error.txt') -Raw -ErrorAction SilentlyContinue
    if ($workerError) { Write-Warning $workerError.Trim() }
    if ($state -eq 'pending') { Write-Warning 'Upgrade completion is unknown; keep the logs.'; return 1 }
    Write-WingetBatchFile (Join-Path $WorkDirectory 'upgrade.state') $state
    if ($state -eq 'not-started') { return 2 }
    if (@($results | Where-Object { $_.Status -notin 'Upgraded', 'NoUpgradeAvailable', 'Skipped' }).Count) { return 1 }
    return 0
}

if ($MyInvocation.InvocationName -ne '.') {
    if ($PSCmdlet.ParameterSetName -eq 'Worker') { exit (Invoke-ElevatedWorker $WorkerRequestPath) }
    exit (Invoke-WingetUpgrade @PSBoundParameters)
}
