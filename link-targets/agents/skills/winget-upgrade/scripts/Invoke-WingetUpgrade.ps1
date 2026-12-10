#Requires -Version 7
<#
.SYNOPSIS
Upgrades the given winget packages with a single UAC approval.

.DESCRIPTION
Upgrades each package ID one at a time in one elevated PowerShell process, so the
user approves UAC once instead of once per installer. When the caller is already
elevated, the packages are upgraded in-process without another prompt.

Each winget run is logged as UTF-8 in a new directory under the temporary
directory. The script prints a per-package summary and the log directory path.

.PARAMETER PackageId
Exact winget package IDs to upgrade. Comma-separated values are also accepted so
the script can be called with `pwsh -File`, which passes each argument as one
string.

.PARAMETER VersionManifest
Optional copy of winget.json with a pinned Version for every requested package.
Each upgrade is limited to that exact version in the winget source.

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
0 - Every package was upgraded or had no applicable upgrade.
1 - At least one package is BlockedByPin, NotInstalled, or Failed, or the
    elevated worker stopped before finishing every package.
2 - Invalid input, elevation was declined or failed, or the elevated worker did
    not produce any result.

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
    [Parameter(Mandatory, ParameterSetName = 'Upgrade')]
    [AllowEmptyString()]
    [string[]] $PackageId,

    [Parameter(ParameterSetName = 'Upgrade')]
    [string] $VersionManifest,

    [Parameter(ParameterSetName = 'Upgrade')]
    [string] $WorkDirectory,

    [Parameter(Mandatory, ParameterSetName = 'Worker')]
    [string] $WorkerRequestPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$packageIdPattern = '^[A-Za-z0-9][A-Za-z0-9._+-]*$'
$versionPattern = '\A[0-9]+(\.[0-9]+){1,3}\z'
$requestFileName = 'request.json'
$resultFileName = 'result.json'
$workerErrorFileName = 'worker-error.txt'

# winget result codes that this script distinguishes from a generic failure. The
# keys are hex text because PowerShell parses hex literals such as 0x8A15002B as
# negative Int32 values, which would not match the unsigned exit code.
$statusByExitCode = @{
    '0x00000000' = 'Upgraded'
    '0x8A15002B' = 'NoUpgradeAvailable'
    '0x8A150068' = 'BlockedByPin'
    '0x8A150014' = 'NotInstalled'
}
$successStatuses = @('Upgraded', 'NoUpgradeAvailable')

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

    if ($statusByExitCode.ContainsKey($ExitCodeText)) {
        return $statusByExitCode[$ExitCodeText]
    }
    return 'Failed'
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
            if ($trimmedId -notmatch $packageIdPattern) {
                throw "Invalid winget package ID: '$trimmedId'"
            }
            if (-not $normalizedIds.Contains($trimmedId)) {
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
        if ($null -eq $Versions -or $Versions[$id] -isnot [string] -or $Versions[$id] -notmatch $versionPattern) {
            throw "Missing or invalid pinned version for '$id'."
        }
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
    "$PID $($process.StartTime.ToUniversalTime().Ticks)" | Set-Content -LiteralPath "$identityPath.tmp" -Encoding utf8
    Move-Item -LiteralPath "$identityPath.tmp" -Destination $identityPath
}

function Write-UpgradeState {
    <#
    .SYNOPSIS
    Publishes a known batch state atomically in the caller's work directory.
    #>
    param([string] $WorkDirectory, [ValidateSet('not-started', 'completed')] [string] $State)

    $statePath = Join-Path $WorkDirectory 'upgrade.state'
    Set-Content -LiteralPath "$statePath.tmp" -Value $State -Encoding utf8
    Move-Item -LiteralPath "$statePath.tmp" -Destination $statePath
}

function Invoke-PackageUpgrade {
    <#
    .SYNOPSIS
    Runs `winget upgrade` for one exact package ID and logs its output.
    .PARAMETER Winget
    The resolved winget executable.
    .PARAMETER Id
    The validated winget package ID.
    .PARAMETER Version
    The exact pinned version, or an empty value for the normal upgrade mode.
    .PARAMETER LogPath
    The UTF-8 log file that receives the winget output.
    .OUTPUTS
    PSCustomObject with PackageId, ExitCode (hex text), and Status.
    #>
    param(
        [Parameter(Mandatory)] [string] $Winget,
        [Parameter(Mandatory)] [string] $Id,
        [string] $Version,
        [Parameter(Mandatory)] [string] $LogPath
    )

    $wingetArguments = @(
        'upgrade', '--id', $Id, '--exact', '--silent',
        '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements'
    )
    if ($Version) {
        $wingetArguments += '--version', $Version, '--source', 'winget'
    }
    $PSNativeCommandUseErrorActionPreference = $false
    $global:LASTEXITCODE = $null
    & $Winget @wingetArguments *>&1 | Out-File -LiteralPath $LogPath -Encoding utf8
    if ($null -eq $LASTEXITCODE) { throw "winget did not return an exit code for '$Id'." }
    $exitCodeText = ConvertTo-ExitCodeText -ExitCode $LASTEXITCODE
    return [pscustomobject]@{
        PackageId = $Id
        ExitCode = $exitCodeText
        Status = (Get-UpgradeStatus -ExitCodeText $exitCodeText)
    }
}

function Invoke-UpgradeBatch {
    <#
    .SYNOPSIS
    Upgrades packages sequentially and records the results after each package.
    .PARAMETER Ids
    The validated package IDs to upgrade.
    .PARAMETER Versions
    The validated pinned versions by ID, when specified.
    .PARAMETER WorkDirectory
    The directory that receives one log file per package and the result file.
    .OUTPUTS
    PSCustomObject[] produced by Invoke-PackageUpgrade.
    .NOTES
    Rewriting the result file after every package keeps the finished results
    available when a later package stops the batch.
    #>
    param(
        [Parameter(Mandatory)] [string[]] $Ids,
        [System.Collections.IDictionary] $Versions,
        [Parameter(Mandatory)] [string] $WorkDirectory
    )

    # winget writes UTF-8 when its output is redirected. A new elevated console
    # starts with the OEM code page, which garbles that output unless the decoder
    # matches. The console may be shared with the caller, so restore it afterwards.
    try {
        Write-WorkerIdentity -WorkDirectory $WorkDirectory
        $winget = (Get-Command winget -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
        $previousOutputEncoding = [Console]::OutputEncoding
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    }
    catch {
        Write-UpgradeState -WorkDirectory $WorkDirectory -State 'not-started'
        throw
    }
    try {
        $results = [Collections.Generic.List[object]]::new()
        foreach ($id in $Ids) {
            Write-Host "upgrading $id"
            $version = if ($null -ne $Versions) { $Versions[$id] }
            $results.Add((Invoke-PackageUpgrade -Winget $winget -Id $id -Version $version -LogPath (Join-Path $WorkDirectory "$id.log")))
            $resultPath = Join-Path $WorkDirectory $resultFileName
            ConvertTo-Json -InputObject $results.ToArray() -Depth 3 |
                Set-Content -LiteralPath "$resultPath.tmp" -Encoding utf8
            Move-Item -LiteralPath "$resultPath.tmp" -Destination $resultPath -Force
        }
    }
    finally {
        [Console]::OutputEncoding = $previousOutputEncoding
    }
    # A killed worker cannot publish this proof while any package is still running.
    Write-UpgradeState -WorkDirectory $WorkDirectory -State 'completed'
    return $results.ToArray()
}

function Invoke-ElevatedWorker {
    <#
    .SYNOPSIS
    Runs the elevated pass described by a request file.
    .PARAMETER RequestPath
    The request.json file created by the non-elevated caller. Results and logs are
    written next to it, so the request never names arbitrary output paths.
    .NOTES
    The worker window closes when it exits, so any error is written to a file in
    the work directory for the caller to report.
    #>
    param([Parameter(Mandatory)] [string] $RequestPath)

    $workDirectory = Split-Path -Parent $RequestPath
    try {
        $request = Get-Content -LiteralPath $RequestPath -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
        $ids = Get-NormalizedPackageIds -RawPackageIds @($request['packageIds'])
        $versions = $request['versions']
        if ($request.Contains('versions')) {
            Assert-PinnedVersions -Ids $ids -Versions $versions
        }
    }
    catch {
        Write-UpgradeState -WorkDirectory $workDirectory -State 'not-started'
        Set-Content -LiteralPath (Join-Path $workDirectory $workerErrorFileName) -Value ($_ | Out-String) -Encoding utf8
        exit 2
    }
    try {
        Invoke-UpgradeBatch -Ids $ids -Versions $versions -WorkDirectory $workDirectory | Out-Null
    }
    catch {
        Set-Content -LiteralPath (Join-Path $workDirectory $workerErrorFileName) -Value ($_ | Out-String) -Encoding utf8
        exit 1
    }
}

function Start-ElevatedWorker {
    <#
    .SYNOPSIS
    Starts this script elevated for the given IDs and waits for it to exit.
    .PARAMETER Ids
    The validated package IDs.
    .PARAMETER Versions
    The validated pinned versions by ID, when specified.
    .PARAMETER WorkDirectory
    The directory shared with the worker for the request, results, and logs.
    .NOTES
    Shows one UAC prompt. Throws when elevation is declined or fails to start.
    #>
    param(
        [Parameter(Mandatory)] [string[]] $Ids,
        [System.Collections.IDictionary] $Versions,
        [Parameter(Mandatory)] [string] $WorkDirectory
    )

    try {
        $requestPath = Join-Path $WorkDirectory $requestFileName
        $request = @{ packageIds = @($Ids) }
        if ($null -ne $Versions) {
            $request['versions'] = $Versions
        }
        ConvertTo-Json -InputObject $request |
            Set-Content -LiteralPath $requestPath -Encoding utf8
        $pwshPath = (Get-Process -Id $PID).Path
    }
    catch {
        Write-UpgradeState -WorkDirectory $WorkDirectory -State 'not-started'
        throw
    }

    # Start-Process joins the argument list with spaces and does not quote it,
    # so paths that may contain spaces are quoted here.
    $workerArguments = @(
        '-NoProfile', '-File', "`"$PSCommandPath`"",
        '-WorkerRequestPath', "`"$requestPath`""
    )
    try {
        Start-Process -FilePath $pwshPath -ArgumentList $workerArguments -Verb RunAs `
            -WindowStyle Minimized -Wait -ErrorAction Stop | Out-Null
    }
    catch {
        # ERROR_CANCELLED proves ShellExecute did not launch the worker.
        $exception = $_.Exception
        while ($exception -and $exception -isnot [ComponentModel.Win32Exception]) {
            $exception = $exception.InnerException
        }
        if ($exception -and $exception.NativeErrorCode -eq 1223) {
            Write-UpgradeState -WorkDirectory $WorkDirectory -State 'not-started'
        }
        throw
    }
}

if ($PSCmdlet.ParameterSetName -eq 'Worker') {
    Invoke-ElevatedWorker -RequestPath $WorkerRequestPath
    exit 0
}

if ($PSBoundParameters.ContainsKey('WorkDirectory')) {
    try {
        $directory = Get-Item -LiteralPath $WorkDirectory
        if (-not $directory.PSIsContainer -or @(Get-ChildItem -LiteralPath $directory.FullName -Force).Count -ne 0) {
            throw 'The supplied work directory must be empty.'
        }
        $WorkDirectory = $directory.FullName
    }
    catch {
        Write-Error -Message "Cannot use the upgrade work directory: $($_.Exception.Message)" -ErrorAction Continue
        exit 2
    }
}

try {
    $ids = Get-NormalizedPackageIds -RawPackageIds $PackageId
    $versions = $null
    if ($PSBoundParameters.ContainsKey('VersionManifest')) {
        $manifest = Get-Content -LiteralPath $VersionManifest -Raw -Encoding utf8 | ConvertFrom-Json -AsHashtable
        $versions = @{}
        foreach ($id in $ids) {
            # An ambiguous ID cannot select a version for an elevated command.
            $packages = @($manifest.Sources.Packages | Where-Object { $_.PackageIdentifier -eq $id })
            if ($packages.Count -ne 1) {
                throw "Expected exactly one manifest entry for '$id'."
            }
            $versions[$id] = $packages[0]['Version']
        }
        Assert-PinnedVersions -Ids $ids -Versions $versions
    }
}
catch {
    if ($WorkDirectory) { Write-UpgradeState -WorkDirectory $WorkDirectory -State 'not-started' }
    Write-Error -Message $_.Exception.Message -ErrorAction Continue
    exit 2
}

if (-not $WorkDirectory) {
    try {
        $workDirectoryName = 'winget-upgrade-{0:yyyyMMdd-HHmmss}-{1}' -f (Get-Date), [IO.Path]::GetRandomFileName().Replace('.', '')
        $WorkDirectory = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) $workDirectoryName)).FullName
    }
    catch {
        Write-Error -Message "Cannot use the upgrade work directory: $($_.Exception.Message)" -ErrorAction Continue
        exit 2
    }
}

$workerErrorPath = Join-Path $workDirectory $workerErrorFileName
if (Test-IsAdministrator) {
    # Record an error the same way the elevated worker does, so the summary below
    # still reports the packages that finished.
    try {
        Invoke-UpgradeBatch -Ids $ids -Versions $versions -WorkDirectory $workDirectory | Out-Null
    }
    catch {
        Set-Content -LiteralPath $workerErrorPath -Value ($_ | Out-String) -Encoding utf8
    }
}
else {
    try {
        Start-ElevatedWorker -Ids $ids -Versions $versions -WorkDirectory $workDirectory
    }
    catch {
        Write-Error -Message "Elevated upgrade launch or wait failed: $($_.Exception.Message). Logs: $workDirectory" -ErrorAction Continue
        exit 2
    }
}

$resultPath = Join-Path $workDirectory $resultFileName
$results = @()
if (Test-Path -LiteralPath $resultPath -PathType Leaf) {
    $results = @(Get-Content -LiteralPath $resultPath -Raw -Encoding utf8 | ConvertFrom-Json)
}
if ($results.Count -gt 0) {
    Write-Output ($results | Format-Table PackageId, Status, ExitCode -AutoSize | Out-String -Width 200).TrimEnd()
}
Write-Output "Logs: $workDirectory"

# A worker that was closed or killed leaves no error file, so the count of
# results decides whether the run stopped partway.
if ($results.Count -lt $ids.Count) {
    $finishedIds = @($results | ForEach-Object PackageId)
    $missingIds = @($ids | Where-Object { $finishedIds -notcontains $_ })
    Write-Output "The upgrade stopped after $($results.Count) of $($ids.Count) packages. Not run: $($missingIds -join ', ')"
}
if (Test-Path -LiteralPath $workerErrorPath -PathType Leaf) {
    Write-Output 'Error:'
    Write-Output (Get-Content -LiteralPath $workerErrorPath -Raw -Encoding utf8).TrimEnd()
}
if ($results.Count -eq 0) {
    exit 2
}

$unsuccessfulCount = @($results | Where-Object { $successStatuses -notcontains $_.Status }).Count
if ($unsuccessfulCount -gt 0 -or $results.Count -lt $ids.Count) {
    exit 1
}
exit 0
