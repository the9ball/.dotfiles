#requires -Version 7.4
<#
.SYNOPSIS
Exercises scoped upgrades with inert winget commands and checks the launcher without starting an elevated process.
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $root 'link-targets/agents/skills/winget-upgrade/scripts/Invoke-WingetUpgrade.ps1')
. (Join-Path $root 'link-targets/agents/skills/dotfiles-sync/scripts/WingetOperation.ps1')

<#
.SYNOPSIS
Fails the current case when its scalar outcome differs.
#>
function Assert-UpgradeValue($Expected, $Actual, [string] $Name) {
    if ($Actual -cne $Expected) { throw "$($Name): expected '$Expected', got '$Actual'." }
}

<#
.SYNOPSIS
Checks localized fixture parsing and rejects rows without an unambiguous installed version.
#>
function Test-WingetListParsing {
    $fixtures = Join-Path $PSScriptRoot 'fixtures/winget-list'
    Assert-UpgradeValue '3.02' (Read-WingetListVersion (Get-Content "$fixtures/list-machine.ja.txt") 'CPUID.CPU-Z') 'Japanese display name with a version'
    Assert-UpgradeValue '2026.23' (Read-WingetListVersion (Get-Content "$fixtures/list-available.ja.txt") 'sourcegit-scm.SourceGit') 'Available is not the installed version'
    # The English fixtures are synthetic; the host captured Japanese output.
    Assert-UpgradeValue '1.0' (Read-WingetListVersion (Get-Content "$fixtures/list-user.en.txt") 'Contoso.App') 'Synthetic English table'
    Assert-UpgradeValue $null (Read-WingetListVersion (Get-Content "$fixtures/list-unknown-header.synthetic.en.txt") 'Contoso.App') 'Reject available-only row with unknown header'
    $header = 'Name ID          Version Source'
    Assert-UpgradeValue '1.0' (Read-WingetListVersion @($header, 'App  Contoso.App 1.0 winget') 'Contoso.App') 'Table without Available'
    foreach ($row in 'Contoso.App 2.0 Contoso.App 1.0 winget', 'App  Contoso.A…  1.0 winget',
        'App  Contoso.App', 'App  Contoso.App > 1.2 winget', 'App  Contoso.App Unknown 1.2 winget', 'App  Contoso.App 1 winget',
        'App  Contoso.App  1.0 winget') {
        Assert-UpgradeValue $null (Read-WingetListVersion @($header, $row) 'Contoso.App') "Reject $row"
    }
    Assert-UpgradeValue $null (Read-WingetListVersion @($header, 'App  Contoso.App 1.0', 'App  Contoso.App 2.0') 'Contoso.App') 'Reject multiple rows'
    Assert-UpgradeValue $null (Read-WingetListVersion @('Name ID          Version Available Source', 'App  Contoso.App         2.0       winget') 'Contoso.App') 'Reject available-only row'
}

<#
.SYNOPSIS
Checks that a real launch failure preserves the Windows error code and leaves machine completion unknown.
#>
function Test-WingetWorkerLaunchFailure([string] $Directory) {
    $missingExecutable = Join-Path $Directory 'missing-worker.exe'
    $win32Exception = $null
    try {
        Invoke-WingetWorkerProcess $missingExecutable @('-NoProfile')
    } catch {
        $win32Exception = $_.Exception
        while ($win32Exception -and $win32Exception -isnot [ComponentModel.Win32Exception]) {
            $win32Exception = $win32Exception.InnerException
        }
    }
    if ($null -eq $win32Exception) { throw 'Missing worker launch did not expose a Win32Exception.' }
    Assert-UpgradeValue 2 $win32Exception.NativeErrorCode 'Missing worker Win32 error code'

    $copies = @(@{ PackageId = 'Contoso.App'; Scope = 'machine'; Version = '2.0' })
    # Substitute only the executable path so the phase catches the real launch error.
    $phase = Start-WingetMachinePhase $copies $Directory {
        param($IgnoredExecutable, $Arguments)
        Invoke-WingetWorkerProcess $missingExecutable $Arguments
    } 3>$null
    Assert-UpgradeValue 'pending' $phase 'Non-cancellation launch failure'
    Assert-UpgradeValue 'attempted' (Get-Content -LiteralPath (Join-Path $Directory 'elevation.state')) 'Missing worker launch attempted'
    Write-Output 'PASS missing worker preserved Win32 error 2 and machine phase stayed pending'
}

<#
.SYNOPSIS
Runs one caller and optional worker against fixture versions and verifies persisted copy outcomes.
#>
function Test-WingetUpgradeCase($Case, [string] $Root, [string] $Manifest) {
    foreach ($optional in 'Admin', 'Pinned', 'Phase', 'Target') {
        if (-not $Case.ContainsKey($optional)) { $Case[$optional] = $null }
    }
    $directory = (New-Item -ItemType Directory -Path (Join-Path $Root $Case.Name)).FullName
    $operationId = [guid]::NewGuid().ToString()
    $copyDirectory = Join-Path $directory $operationId
    $lockPath = Join-Path $directory 'lock.json'
    $trace = [Collections.Generic.List[string]]::new()
    # The mock verifies scope routing and tracks native calls even when a fixture phase aborts.
    $runner = {
        param([string[]] $Arguments, [string] $LogPath)
        $verb, $scope = $Arguments[0], $Arguments[5]
        Assert-UpgradeValue '--scope' $Arguments[4] 'Explicit scope argument'
        Assert-UpgradeValue 'Contoso.App' $Arguments[2] 'Exact target ID'
        $trace.Add("${verb}:$scope")
        if ($verb -eq 'list') {
            $version = $Case.Installed[$scope]
            if ($Case.Phase -eq 'prepare' -and $scope -eq 'machine') {
                $null = New-Item -ItemType Directory -Path (Join-Path $copyDirectory 'request.json')
            }
            if ($version -eq 'error') { return 9 }
            if ($version -eq 'missing') { return -1978335212 }
            @('Name    ID          Version Source', "Contoso Contoso.App $version winget") | Set-Content -LiteralPath $LogPath
            return 0
        }
        if ($Case.Pinned -ne $false) {
            Assert-UpgradeValue '2.0' $Arguments[($Arguments.IndexOf('--version') + 1)] 'Version argument'
            Assert-UpgradeValue 'winget' $Arguments[($Arguments.IndexOf('--source') + 1)] 'Pinned source'
        }
        return 0
    }
    # Replace process creation while still exercising the real elevated-worker entry point.
    $starter = {
        param($Executable, $Arguments)
        $trace.Add('worker')
        switch ($Case.Phase) {
            'cancel' { throw [ComponentModel.Win32Exception]::new(1223) }
            'interrupted' { return }
            'wait-failed' { throw 'Worker exit could not be confirmed.' }
            'missing-completion' {
                $null = Invoke-ElevatedWorker $Arguments[-1].Trim('"') -RunWinget $runner
                Remove-Item -LiteralPath (Join-Path $copyDirectory 'machine.state')
            }
            default { $null = Invoke-ElevatedWorker $Arguments[-1].Trim('"') -RunWinget $runner }
        }
    }
    $parameters = @{ PackageId = 'Contoso.App'; WorkDirectory = $copyDirectory; RunWinget = $runner
        StartWorker = $starter; IsAdministrator = { [bool] $Case.Admin } }
    if ($Case.Pinned -ne $false) { $parameters.VersionManifest = $Manifest }
    if ($Case.Target) { $parameters.TargetCopy = @("Contoso.App:$($Case.Target)") }
    # Exercise the same state gate and lock release used after alignment.
    $outcome = Invoke-WingetOperation $lockPath 'align' $operationId $directory {
        $code = Invoke-WingetUpgrade @parameters
        $code | Set-Content -LiteralPath (Join-Path $directory 'caller.exit')
        switch (Get-WingetUpgradeState $copyDirectory $code) {
            'not-started' { 'start-failed' }
            'completed' { 'completed' }
            default { 'pending' }
        }
    } -ListProcesses {} 3>$null
    Assert-UpgradeValue $Case.Exit (Get-Content (Join-Path $directory 'caller.exit')) "$($Case.Name) exit"
    $expectedOutcome = switch ($Case.State) {
        'not-started' { 'start-failed' }
        'completed' { 'completed' }
        default { 'pending' }
    }
    Assert-UpgradeValue $expectedOutcome $outcome "$($Case.Name) alignment outcome"
    Assert-UpgradeValue ($expectedOutcome -eq 'pending') (Test-Path $lockPath) "$($Case.Name) lock retention"
    Assert-UpgradeValue $Case.State (Get-Content (Join-Path $copyDirectory 'upgrade.state') -ErrorAction SilentlyContinue) "$($Case.Name) state"
    Assert-UpgradeValue $Case.Elevation (Get-Content (Join-Path $copyDirectory 'elevation.state') -ErrorAction SilentlyContinue) "$($Case.Name) elevation"
    Assert-UpgradeValue $Case.Trace (($trace | Select-Object -Skip 2) -join ',') "$($Case.Name) phase order"
    Assert-UpgradeValue 'list:user,list:machine' (($trace | Select-Object -First 2) -join ',') "$($Case.Name) two-sided query"
    $rows = @(Get-Content (Join-Path $copyDirectory 'result.json') -Raw | ConvertFrom-Json)
    $actual = @($rows | ForEach-Object { "$($_.Scope):$($_.Status)" } | Sort-Object) -join ','
    Assert-UpgradeValue $Case.Rows $actual "$($Case.Name) results"
    foreach ($row in ($rows | Where-Object Status -in 'Skipped','NotRun')) {
        if (-not $row.Reason) { throw "$($Case.Name) omitted the reason for $($row.Status)." }
    }
    Assert-UpgradeValue ($Case.Trace -match '(?:^|,)worker,upgrade:machine') (Test-Path (Join-Path $copyDirectory 'worker.pid')) "$($Case.Name) worker identity"
    Assert-UpgradeValue ($Case.Trace -match 'upgrade:machine' -and $Case.Phase -ne 'missing-completion') (Test-Path (Join-Path $copyDirectory 'machine.state')) "$($Case.Name) machine completion"
    Write-Output "PASS $($Case.Name)"
}

<#
.SYNOPSIS
Checks staging cleanup removes only its own file, resolves relative
destinations against the PowerShell location, and warns with the exact
path when removal fails.
#>
function Test-StagingFileCleanup([string] $Directory) {
    $stagingDirectory = (New-Item -ItemType Directory -Path (Join-Path $Directory 'staging')).FullName
    $sentinel = Join-Path $stagingDirectory 'keep.tmp'
    'keep' | Set-Content -LiteralPath $sentinel

    # A relative destination resolves against the PowerShell location, so
    # the returned path is the file actually created there.
    Push-Location $stagingDirectory
    try {
        $stagingPath = New-StagingFile 'result.json'
    } finally {
        Pop-Location
    }
    Assert-UpgradeValue $stagingDirectory (Split-Path -Parent $stagingPath) 'Relative staging destination directory'
    Assert-UpgradeValue $true (Test-Path -LiteralPath $stagingPath -PathType Leaf) 'Staging file created at returned path'
    Remove-StagingFile $stagingPath
    Assert-UpgradeValue $false (Test-Path -LiteralPath $stagingPath) 'Own staging file removed'
    Assert-UpgradeValue $true (Test-Path -LiteralPath $sentinel -PathType Leaf) 'Unrelated file kept'

    # A failure after staging creation removes only this run's file.
    $outcomePath = Join-Path $stagingDirectory 'outcome.json'
    'previous' | Set-Content -LiteralPath $outcomePath
    $publishFailed = $false
    try {
        Write-WingetOutcome $outcomePath 'completed'
    } catch {
        $publishFailed = $true
    }
    Assert-UpgradeValue $true $publishFailed 'Publishing over an existing outcome fails'
    Assert-UpgradeValue 'previous' (Get-Content -LiteralPath $outcomePath) 'Existing outcome kept'
    $leftovers = @(Get-ChildItem -LiteralPath $stagingDirectory -Filter 'outcome.json.*.tmp')
    Assert-UpgradeValue 0 $leftovers.Count 'Failed publish left no staging file'
    Assert-UpgradeValue $true (Test-Path -LiteralPath $sentinel -PathType Leaf) 'Unrelated file kept after failure'

    # A removal failure warns with the exact leftover path and keeps the file.
    $lockedPath = New-StagingFile (Join-Path $stagingDirectory 'locked.json')
    $stream = [IO.File]::Open($lockedPath, [IO.FileMode]::Open, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    try {
        $warnings = @(Remove-StagingFile $lockedPath 3>&1)
    } finally {
        $stream.Dispose()
    }
    Assert-UpgradeValue $true (($warnings -join "`n").Contains($lockedPath)) 'Removal failure warns with exact path'
    Assert-UpgradeValue $true (Test-Path -LiteralPath $lockedPath -PathType Leaf) 'Locked staging file remains'
    Remove-StagingFile $lockedPath
    Assert-UpgradeValue $false (Test-Path -LiteralPath $lockedPath) 'Unlocked staging file removed'
    Write-Output 'PASS staging cleanup removes only its own file and reports leftovers'
}

Test-WingetListParsing
$temporary = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$fixture = Join-Path $temporary "winget-upgrade-test-$([guid]::NewGuid())"
$null = New-Item -ItemType Directory -Path $fixture
try {
    $launchDirectory = (New-Item -ItemType Directory -Path (Join-Path $fixture 'launch-failure')).FullName
    Test-WingetWorkerLaunchFailure $launchDirectory
    Test-StagingFileCleanup $fixture
    $manifestPath = Join-Path $fixture 'winget.json'
    '{"Sources":[{"Packages":[{"PackageIdentifier":"Contoso.App","Version":"2.0"}]}]}' | Set-Content -LiteralPath $manifestPath
    $cases = @(
        @{ Name='single-user'; Installed=@{user='1.0';machine='missing'}; Exit=0; State='completed'; Elevation='not-needed'; Trace='upgrade:user'; Rows='user:Upgraded' },
        @{ Name='single-machine'; Installed=@{user='missing';machine='1.0'}; Exit=0; State='completed'; Elevation='attempted'; Trace='worker,upgrade:machine'; Rows='machine:Upgraded' },
        @{ Name='dual-scope'; Installed=@{user='1.0';machine='1.0'}; Exit=0; State='completed'; Elevation='attempted'; Trace='upgrade:user,worker,upgrade:machine'; Rows='machine:Upgraded,user:Upgraded' },
        @{ Name='dual-latest'; Installed=@{user='Unknown';machine='Unknown'}; Pinned=$false; Exit=0; State='completed'; Elevation='attempted'; Trace='upgrade:user,worker,upgrade:machine'; Rows='machine:Upgraded,user:Upgraded' },
        @{ Name='specific-copy'; Installed=@{user='1.0';machine='1.0'}; Target='machine'; Exit=0; State='completed'; Elevation='attempted'; Trace='worker,upgrade:machine'; Rows='machine:Upgraded' },
        @{ Name='specified-copy-absent'; Installed=@{user='1.0';machine='missing'}; Target='machine'; Exit=1; State='completed'; Elevation='not-needed'; Trace=''; Rows='machine:NotRun' },
        @{ Name='indeterminate'; Installed=@{user='1.0';machine='error'}; Exit=1; State='completed'; Elevation='not-needed'; Trace=''; Rows='unknown:NotRun' },
        @{ Name='absent'; Installed=@{user='missing';machine='missing'}; Exit=1; State='completed'; Elevation='not-needed'; Trace=''; Rows='unknown:NotRun' },
        @{ Name='all-skipped'; Installed=@{user='2.0.0';machine='2.0'}; Exit=0; State='completed'; Elevation='not-needed'; Trace=''; Rows='machine:Skipped,user:Skipped' },
        @{ Name='mixed-no-start'; Installed=@{user='2.0';machine='3.0'}; Exit=1; State='completed'; Elevation='not-needed'; Trace=''; Rows='machine:NotRun,user:Skipped' },
        @{ Name='unreadable'; Installed=@{user='Unknown';machine='missing'}; Exit=1; State='completed'; Elevation='not-needed'; Trace=''; Rows='user:NotRun' },
        @{ Name='machine-skipped'; Installed=@{user='1.0';machine='2.0'}; Exit=0; State='completed'; Elevation='not-needed'; Trace='upgrade:user'; Rows='machine:Skipped,user:Upgraded' },
        @{ Name='admin-dual'; Installed=@{user='1.0';machine='1.0'}; Admin=$true; Exit=1; State='completed'; Elevation='not-needed'; Trace='upgrade:machine'; Rows='machine:Upgraded,user:NotRun' },
        @{ Name='admin-user'; Installed=@{user='1.0';machine='missing'}; Admin=$true; Exit=1; State='completed'; Elevation='not-needed'; Trace=''; Rows='user:NotRun' },
        @{ Name='admin-indeterminate'; Installed=@{user='error';machine='1.0'}; Admin=$true; Exit=1; State='completed'; Elevation='not-needed'; Trace=''; Rows='unknown:NotRun' },
        @{ Name='admin-machine'; Installed=@{user='missing';machine='1.0'}; Admin=$true; Exit=0; State='completed'; Elevation='not-needed'; Trace='upgrade:machine'; Rows='machine:Upgraded' },
        @{ Name='cancel-only-machine'; Installed=@{user='missing';machine='1.0'}; Phase='cancel'; Exit=2; State='not-started'; Elevation='attempted'; Trace='worker'; Rows='machine:NotRun' },
        @{ Name='cancel-after-skip'; Installed=@{user='2.0';machine='1.0'}; Phase='cancel'; Exit=2; State='not-started'; Elevation='attempted'; Trace='worker'; Rows='machine:NotRun,user:Skipped' },
        @{ Name='cancel-after-user'; Installed=@{user='1.0';machine='1.0'}; Phase='cancel'; Exit=1; State='completed'; Elevation='attempted'; Trace='upgrade:user,worker'; Rows='machine:NotRun,user:Upgraded' },
        @{ Name='prepare-without-user'; Installed=@{user='missing';machine='1.0'}; Phase='prepare'; Exit=2; State='not-started'; Elevation='not-needed'; Trace=''; Rows='machine:NotRun' },
        @{ Name='prepare-after-user'; Installed=@{user='1.0';machine='1.0'}; Phase='prepare'; Exit=1; State='completed'; Elevation='not-needed'; Trace='upgrade:user'; Rows='machine:NotRun,user:Upgraded' },
        @{ Name='interrupted-worker'; Installed=@{user='1.0';machine='1.0'}; Phase='interrupted'; Exit=1; State=$null; Elevation='attempted'; Trace='upgrade:user,worker'; Rows='user:Upgraded' },
        @{ Name='results-without-machine-completion'; Installed=@{user='1.0';machine='1.0'}; Phase='missing-completion'; Exit=1; State=$null; Elevation='attempted'; Trace='upgrade:user,worker,upgrade:machine'; Rows='machine:Upgraded,user:Upgraded' },
        @{ Name='unconfirmed-worker-exit'; Installed=@{user='1.0';machine='1.0'}; Phase='wait-failed'; Exit=1; State=$null; Elevation='attempted'; Trace='upgrade:user,worker'; Rows='user:Upgraded' }
    )
    foreach ($case in $cases) { Test-WingetUpgradeCase $case $fixture $manifestPath }
    $invalidDir = (New-Item -ItemType Directory -Path (Join-Path $fixture 'invalid')).FullName
    Assert-UpgradeValue 2 (Invoke-WingetUpgrade -PackageId ':' -WorkDirectory $invalidDir 2>$null) 'Preflight failure'
    Assert-UpgradeValue 'not-started' (Get-Content (Join-Path $invalidDir 'upgrade.state')) 'Preflight state'
} finally {
    if (-not $fixture.StartsWith((Join-Path $temporary 'winget-upgrade-test-'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Unexpected fixture path.' }
    Remove-Item -LiteralPath $fixture -Recurse -Force
}
