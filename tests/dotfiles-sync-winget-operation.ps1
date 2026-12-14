#requires -Version 7.4
<#
.SYNOPSIS
Exercises dotfiles-sync winget helpers with isolated file and process fixtures.
#>
$ErrorActionPreference = 'Stop'
$repositoryDirectory = Split-Path -Parent $PSScriptRoot
. (Join-Path $repositoryDirectory 'link-targets/agents/skills/winget-upgrade/scripts/Invoke-WingetUpgrade.ps1')
. (Join-Path $repositoryDirectory 'link-targets/agents/skills/dotfiles-sync/scripts/WingetOperation.ps1')

<#
.SYNOPSIS
Fails the regression run when an observed value differs from its expected value.
#>
function Assert-Equal($Expected, $Actual, [string] $Case) {
    if ($Actual -cne $Expected) { throw "$($Case): expected '$Expected', got '$Actual'." }
}

<#
.SYNOPSIS
Checks the normalized version format, all alignment classes, and confirmation after updating.
#>
function Test-WingetAlignment([string] $Directory) {
    Assert-Equal '2.42.6.0' (ConvertTo-WingetVersion '2.42.6').ToString() 'Three-part normalization'
    Assert-Equal '3.2.0.0' (ConvertTo-WingetVersion '3.02').ToString() 'Two-part normalization'
    Assert-Equal $null (ConvertTo-WingetVersion '7') 'One-component version'
    Assert-Equal $null (ConvertTo-WingetVersion '1.2147483648') 'Version component overflow'
    $exportPath = Join-Path $Directory 'export.json'
    @'
{"Sources":[{"Packages":[
  {"PackageIdentifier":"Test.Match","Version":"2.42.6.0"},
  {"PackageIdentifier":"Test.Upgrade","Version":"1.2"},
  {"PackageIdentifier":"Test.Ahead","Version":"3.0"},
  {"PackageIdentifier":"Test.Invalid","Version":"2.3-beta"},
  {"PackageIdentifier":"Test.Duplicate","Version":"1.0"},
  {"PackageIdentifier":"Test.Duplicate","Version":"2.0"},
  {"PackageIdentifier":"Test.Unconfirmed","Version":"1.0"}
]}]}
'@ | Set-Content -LiteralPath $exportPath
    $cases = [ordered]@{
        'Test.Match' = 'Match'
        'Test.Upgrade' = 'Upgrade'
        'Test.Ahead' = 'Ahead'
        'Test.Invalid' = 'Unknown'
        'Test.Missing' = 'Unknown'
        'Test.Duplicate' = 'Unknown'
    }
    $packages = foreach ($packageId in ($cases.Keys + @('Test.Unconfirmed'))) {
        [pscustomobject]@{ PackageIdentifier = $packageId; Version = '2.42.6' }
    }
    $installed = Read-WingetExport $exportPath
    # A single-scope copy uses the export version even when list reports another version.
    $singleScope = {
        param($Arguments, $LogPath)
        if ($Arguments[5] -eq 'machine') { return -1978335212 }
        $packageId = $Arguments[2]
        @("Name ID$(' ' * ($packageId.Length - 1))Version Source", "App  $packageId 9.9 winget") |
            Set-Content -LiteralPath $LogPath
        return 0
    }
    $classified = @(Get-WingetAlignment $packages $cases.Keys $installed $Directory -RunWinget $singleScope)
    Assert-Equal $cases.Count $classified.Count 'Confirmed packages only'
    foreach ($row in $classified) {
        Assert-Equal $cases[$row.PackageId] $row.Classification $row.PackageId
    }

    $target = $classified | Where-Object Classification -eq 'Upgrade'
    $resultPath = Join-Path $Directory 'result.json'
    '[{"PackageId":"Test.Upgrade","Scope":"user","Status":"BlockedByPin","ExitCode":"0x8A150068"}]' | Set-Content -LiteralPath $resultPath
    Set-WingetAlignmentResults @($target) @{ 'Test.Upgrade:user' = '1.2.0' } $resultPath
    Assert-Equal 'NotReached' $target.Result 'Pin prevented reaching the target'
    Assert-Equal 'BlockedByPin' $target.UpgradeStatus 'Pin status is preserved'
    '[{"PackageId":"Test.Upgrade","Scope":"user","Status":"Failed","ExitCode":"0x8A150109"}]' | Set-Content -LiteralPath $resultPath
    Set-WingetAlignmentResults @($target) @{} $resultPath
    Assert-Equal 'NotReached' $target.Result 'Missing version after update'
    Assert-Equal 'RebootRequired' $target.UpgradeStatus 'Reboot reason is distinct'
    Set-WingetAlignmentResults @($target) @{ 'Test.Upgrade:user' = '2.42.6.0' } $resultPath
    Assert-Equal 'Reached' $target.Result 'Normalized match after update'

    $dualScope = {
        param($Arguments, $LogPath)
        $version = if ($Arguments[5] -eq 'user') { '1.0' } else { $machineVersion }
        $packageId = $Arguments[2]
        @("Name ID$(' ' * ($packageId.Length - 1))Version Source", "App  $packageId $version winget") |
            Set-Content -LiteralPath $LogPath
        return 0
    }
    foreach ($exportVersions in @(@('2.42.6'), @('1.0', '3.0'))) {
        $exportRows = @($exportVersions | ForEach-Object { @{ PackageIdentifier = 'Test.Upgrade'; Version = $_ } })
        @{ Sources = @(@{ Packages = $exportRows }) } | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $exportPath
        foreach ($machineVersion in '3.0', 'Unknown') {
            $dual = @(Get-WingetAlignment @($packages[1]) @('Test.Upgrade') (Read-WingetExport $exportPath) $Directory -RunWinget $dualScope)
            $older = @($dual | Where-Object Classification -eq 'Upgrade')
            Assert-Equal 2 $dual.Count 'Dual-scope classification'
            Assert-Equal 1 $older.Count 'Exactly the older copy is selected'
            Assert-Equal 'user' $older[0].Scope 'Newer or unreadable machine copy is excluded'
            $machine = $dual | Where-Object Scope -eq 'machine'
            Assert-Equal $(if ($machineVersion -eq 'Unknown') { 'Unknown' } else { 'Ahead' }) $machine.Classification 'Machine classification'
        }
    }
    $post = Get-WingetScopedVersions @('Test.Upgrade', 'Test.Upgrade') $Directory -RunWinget $dualScope
    Assert-Equal '1.0' $post['Test.Upgrade:user'] 'Read scoped reach evidence'
    '[{"PackageId":"Test.Upgrade","Scope":"machine","Status":"Skipped","Reason":"already pinned"},{"PackageId":"Test.Upgrade","Scope":"user","Status":"NotRun","Reason":"absent"}]' |
        Set-Content -LiteralPath $resultPath
    Set-WingetAlignmentResults $dual @{ 'Test.Upgrade:user' = '2.42.6' } $resultPath
    Assert-Equal 'NotReached' ($dual | Where-Object Scope -eq 'user').Result 'NotRun cannot borrow another result or scope'
    Assert-Equal 'absent' ($dual | Where-Object Scope -eq 'user').Reason 'Retain NotRun reason'
    Assert-Equal 'Match' $machine.Classification 'Skipped records a match at upgrade time'
    Assert-Equal 'Skipped' $machine.UpgradeStatus 'Retain skipped worker status'
    Assert-Equal 'already pinned' $machine.Reason 'Retain skipped worker reason'
    Assert-Equal 'NotReached' $machine.Result 'Skipped needs confirmation for its own scope'
    Set-WingetAlignmentResults $dual @{ 'Test.Upgrade:machine' = '3.0' } $resultPath
    Assert-Equal 'NotReached' $machine.Result 'Skipped copy differs from the pin'
    Set-WingetAlignmentResults $dual @{ 'Test.Upgrade:machine' = '2.42.6.0' } $resultPath
    Assert-Equal 'Reached' $machine.Result 'Skipped copy confirmed at the normalized pin'
}

<#
.SYNOPSIS
Checks exclusive acquisition, operation ownership, and outcome-before-release.
#>
function Test-WingetLock([string] $Directory) {
    $lockPath = Join-Path $Directory 'lock.json'
    $firstId = [guid]::NewGuid().ToString()
    $otherId = [guid]::NewGuid().ToString()
    $outcomePath = Join-Path $Directory "$firstId.exit"
    Assert-Equal 'acquired' (Enter-WingetOperation $lockPath 'import' $firstId $Directory) 'Take the first lock'
    $lockHash = (Get-FileHash -LiteralPath $lockPath).Hash
    $record = Get-Content -LiteralPath $lockPath -Raw | ConvertFrom-Json
    Assert-Equal $firstId $record.OperationId 'Recorded operation'
    Assert-Equal $PID $record.ProcessId 'Recorded owner'
    Assert-Equal $Directory $record.StepDirectory 'Recorded step directory'
    $secondAttempt = Enter-WingetOperation $lockPath 'query' $otherId $Directory 3>$null
    Assert-Equal 'not-run' $secondAttempt 'Refuse double acquisition while the holder is alive'
    Assert-Equal $lockHash (Get-FileHash -LiteralPath $lockPath).Hash 'Second acquisition leaves the lock intact'
    Assert-Equal $false (Exit-WingetOperation $lockPath $firstId $outcomePath 3>$null) 'Missing outcome prevents release'
    Assert-Equal $true (Test-Path -LiteralPath $lockPath) 'Leave the lock until an outcome exists'
    Write-WingetOutcome $outcomePath '0'
    Assert-Equal '0' (Get-Content -LiteralPath $outcomePath) 'Recorded outcome'
    Assert-Equal $false (Exit-WingetOperation $lockPath $otherId $outcomePath 3>$null) 'Wrong owner prevents release'
    Assert-Equal $true (Test-Path -LiteralPath $lockPath) 'An unrelated operation cannot release the lock'
    Assert-Equal $lockHash (Get-FileHash -LiteralPath $lockPath).Hash 'Wrong-ID release leaves the lock intact'
    Assert-Equal $true (Exit-WingetOperation $lockPath $firstId $outcomePath) 'Successful release is reported'
    Assert-Equal $false (Test-Path -LiteralPath $lockPath) 'The operation releases its own lock'
}

<#
.SYNOPSIS
Checks reports for live, ended, and unknown owners and elevated workers without launching processes.
#>
function Test-WingetPendingReport([string] $Directory) {
    $lockPath = Join-Path $Directory 'pending.json'
    $operationId = [guid]::NewGuid().ToString()
    $otherId = [guid]::NewGuid().ToString()
    $owner = Get-Process -Id $PID
    $record = @{
        Kind = 'query'
        OperationId = $operationId
        ProcessId = $PID
        StartTimeUtcTicks = $owner.StartTime.ToUniversalTime().Ticks
        StepDirectory = $Directory
    }
    $record | ConvertTo-Json | Set-Content -LiteralPath $lockPath
    $live = @(Show-PendingWingetOperation $lockPath -ListProcesses {} 3>&1)
    Assert-Equal 'not-run' $live[-1] 'Live owner response'
    Assert-Equal $true (($live -join ' ') -match '\(alive\)') 'Live owner report'

    $record.StartTimeUtcTicks--
    $record | ConvertTo-Json | Set-Content -LiteralPath $lockPath
    Write-WingetOutcome (Join-Path $Directory "$operationId.exit") 'completed'
    Write-WingetOutcome (Join-Path $Directory "$otherId.exit") 'unrelated-outcome'
    $ended = @(Show-PendingWingetOperation $lockPath -ListProcesses {} 3>&1)
    Assert-Equal 'pending' $ended[-1] 'Ended owner response'
    Assert-Equal $true (($ended -join ' ') -match 'Recorded outcome: completed') 'Only the matching outcome is reported'
    Assert-Equal $false (($ended -join ' ') -match 'unrelated-outcome') 'Ignore another operation outcome'
    Assert-Equal $true (Test-Path -LiteralPath $lockPath) 'No automatic reclamation'

    $record.Kind = 'align'
    $record | ConvertTo-Json | Set-Content -LiteralPath $lockPath
    $unreadable = @(Show-PendingWingetOperation $lockPath -ListProcesses {} 3>&1)
    Assert-Equal 'pending' $unreadable[-1] 'Unreadable elevated worker response'
    Assert-Equal $true (($unreadable -join ' ') -match 'Elevated worker: unknown \(treated as alive\)') 'Unreadable worker is assumed alive'
    Assert-Equal $false (($unreadable -join ' ') -match 'manual release') 'Unreadable worker prevents manual release advice'

    $elevationPath = Join-Path $Directory 'elevation.state'
    'not-needed' | Set-Content -LiteralPath $elevationPath
    $notNeeded = @(Show-PendingWingetOperation $lockPath -ListProcesses {} 3>&1)
    Assert-Equal $true (($notNeeded -join ' ') -match 'Elevated worker: not applicable') 'No worker for not-needed'
    'attempted' | Set-Content -LiteralPath $elevationPath
    $noPid = @(Show-PendingWingetOperation $lockPath -ListProcesses {} 3>&1)
    Assert-Equal $true (($noPid -join ' ') -match 'Elevated worker: unknown \(treated as alive\)') 'Missing PID after elevation'
    $workerId = $PID + 1
    "$workerId $($record.StartTimeUtcTicks)" | Set-Content -LiteralPath (Join-Path $Directory 'worker.pid')
    # Simulate a visible worker whose process identity cannot be inspected.
    $readProcess = {
        param($processId)
        if ($processId -eq $workerId) { throw [UnauthorizedAccessException]::new('Start time denied') }
        Get-Process -Id $processId -ErrorAction Stop
    }
    "attempted`nnot-needed" | Set-Content -LiteralPath $elevationPath
    $malformed = @(Show-PendingWingetOperation $lockPath -ListProcesses {} 3>&1)
    Assert-Equal $true (($malformed -join ' ') -match 'Elevated worker: unknown \(treated as alive\)') 'Malformed elevation state is unknown'
    'attempted' | Set-Content -LiteralPath $elevationPath
    $denied = @(Show-PendingWingetOperation $lockPath -ReadProcess $readProcess -ListProcesses {} 3>&1)
    Assert-Equal 'pending' $denied[-1] 'Worker access denied response'
    Assert-Equal $true (($denied -join ' ') -match 'Elevated worker: unknown \(treated as alive\)') 'Worker access denied is assumed alive'
    Assert-Equal $false (($denied -join ' ') -match 'manual release') 'Worker access denied prevents manual release advice'
}

<#
.SYNOPSIS
Checks that a partial batch cannot be classified complete from its numeric exit code.
#>
function Test-WingetWorkerCompletion([string] $Directory) {
    Assert-Equal 'pending' (Get-WingetUpgradeState $Directory 1) 'Partial failure without completion'
    Assert-Equal 'pending' (Get-WingetUpgradeState $Directory 2) 'No results without start evidence'
    Assert-Equal 'pending' (Get-WingetUpgradeState $Directory 0) 'Success exit alone is insufficient'
    $statePath = Join-Path $Directory 'upgrade.state'
    'not-started' | Set-Content -LiteralPath $statePath
    Assert-Equal 'not-started' (Get-WingetUpgradeState $Directory 2) 'Confirmed pre-start failure'
    Assert-Equal 'pending' (Get-WingetUpgradeState $Directory 1) 'Conflicting pre-start evidence'
    'completed' | Set-Content -LiteralPath $statePath
    Assert-Equal 'completed' (Get-WingetUpgradeState $Directory 1) 'Completed batch with a per-package failure'
    Assert-Equal 'pending' (Get-WingetUpgradeState $Directory $null) 'Missing wrapper exit code'
}

<#
.SYNOPSIS
Checks retention and process reporting after a worker interruption or lock removal error.
#>
function Test-WingetStageRecovery([string] $Directory) {
    $interruptedLock = Join-Path $Directory 'interrupted.lock'
    $interruptedId = [guid]::NewGuid().ToString()
    # Simulate an installer that is still visible after the batch returns without a completion record.
    $installer = { [pscustomobject]@{ ProcessName = 'msiexec'; Id = 1234 } }
    $interrupted = @(Invoke-WingetOperation $interruptedLock 'align' $interruptedId $Directory {
        param($operationDirectory)
        'attempted' | Set-Content -LiteralPath (Join-Path $operationDirectory 'elevation.state')
        $worker = Get-Process -Id $PID
        "$PID $($worker.StartTime.ToUniversalTime().Ticks)" | Set-Content -LiteralPath (Join-Path $operationDirectory 'worker.pid')
        '[{"PackageId":"Test.Partial","Status":"Upgraded"}]' | Set-Content -LiteralPath (Join-Path $operationDirectory 'result.json')
        Get-WingetUpgradeState $operationDirectory 1
    } -ListProcesses $installer 3>&1)
    $interruptedDirectory = Join-Path $Directory $interruptedId
    $interruptedOutcome = Join-Path $interruptedDirectory "$interruptedId.exit"
    Assert-Equal 'pending' $interrupted[-1] 'Interrupted stage response'
    Assert-Equal 'pending' (Read-WingetOutcome $interruptedOutcome) 'Interrupted stage outcome'
    Assert-Equal $true (Test-Path -LiteralPath $interruptedLock) 'Interrupted stage keeps its lock'
    Assert-Equal $true (($interrupted -join ' ') -match 'Elevated worker: alive') 'Reports worker liveness'
    Assert-Equal $true (($interrupted -join ' ') -match 'winget.exe: none found') 'Reports winget liveness'
    Assert-Equal $true (($interrupted -join ' ') -match 'Common installers: msiexec') 'Reports installer liveness'

    $retainedLock = Join-Path $Directory 'retained.lock'
    $retainedId = [guid]::NewGuid().ToString()
    $retained = @(Invoke-WingetOperation $retainedLock 'align' $retainedId $Directory {
        param($operationDirectory)
        'worker identity evidence' | Set-Content -LiteralPath (Join-Path $operationDirectory 'worker.pid')
        return 'completed'
    } -ListProcesses {} -RemoveLock { throw [UnauthorizedAccessException]::new('Cannot remove the lock') } 3>&1)
    $retainedDirectory = Join-Path $Directory $retainedId
    $retainedOutcome = Join-Path $retainedDirectory "$retainedId.exit"
    Assert-Equal 'pending' $retained[-1] 'Release failure propagates to the wrapper'
    Assert-Equal 'completed' (Get-Content -LiteralPath $retainedOutcome) 'Release failure preserves the recorded outcome'
    Assert-Equal 'pending' (Read-WingetOutcome $retainedOutcome) 'Release failure takes precedence when reading the outcome'
    Assert-Equal $true (Test-Path -LiteralPath $retainedLock) 'Release failure retains the lock'
    Assert-Equal $true (Test-Path -LiteralPath (Join-Path $retainedDirectory 'worker.pid')) 'Release failure retains worker evidence'
    Assert-Equal $true (($retained -join ' ') -match 'Winget lock was not released') 'Reports failed release'
}

$temporaryDirectory = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$fixtureRoot = [IO.Path]::GetFullPath((Join-Path $temporaryDirectory ('dotfiles-winget-' + [guid]::NewGuid().ToString('N'))))
if (-not $fixtureRoot.StartsWith((Join-Path $temporaryDirectory 'dotfiles-winget-'), [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Fixture must stay inside the OS temporary directory.'
}
$null = New-Item -ItemType Directory -Path $fixtureRoot
try {
    Test-WingetAlignment $fixtureRoot
    Write-Output 'PASS winget version normalization, classification and reach'
    Test-WingetLock $fixtureRoot
    Write-Output 'PASS winget lock acquisition, ownership and release'
    Test-WingetPendingReport $fixtureRoot
    Write-Output 'PASS winget pending reports and conservative worker liveness'
    Test-WingetWorkerCompletion $fixtureRoot
    Test-WingetStageRecovery $fixtureRoot
    Write-Output 'PASS interrupted worker and failed release preserve lock evidence'
} finally {
    Remove-Item -LiteralPath $fixtureRoot -Recurse -Force
}
