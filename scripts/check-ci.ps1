#Requires -Version 7.0
<#
.SYNOPSIS
Builds the Linux CI image and checks this repository in a read-only mount.
.DESCRIPTION
Run with PowerShell 7 and Docker's Linux engine. Returns the build exit code
on build failure. Otherwise runs the manual hooks and the instruction test
suite in the container, returning the first nonzero exit code. The test
suite takes about 30 seconds in CI, so it is not part of the manual stage;
through a Windows bind mount it has taken several minutes (288 seconds
measured), with no output until it finishes.
A linked worktree is supported by also mounting the shared Git directory.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$repositoryPath = Split-Path -Parent $PSScriptRoot
$dockerfilePath = Join-Path $repositoryPath 'Dockerfile.ci'
$imageName = 'dotfiles-ci-checks:local'

$gitDirectory = git -C $repositoryPath rev-parse --path-format=absolute --git-dir
if ($LASTEXITCODE -ne 0) {
    throw "Cannot resolve the Git directory of $repositoryPath (exit code: $LASTEXITCODE)"
}
$commonGitDirectory = git -C $repositoryPath rev-parse --path-format=absolute --git-common-dir
if ($LASTEXITCODE -ne 0) {
    throw "Cannot resolve the shared Git directory of $repositoryPath (exit code: $LASTEXITCODE)"
}
$gitDirectory = $gitDirectory.Trim()
$commonGitDirectory = $commonGitDirectory.Trim()

$runArguments = @('--rm', '--mount', "type=bind,source=$repositoryPath,target=/workspace,readonly")
# A linked worktree's .git file points to a host path the container cannot resolve.
# Mount the shared Git directory instead and select the worktree's metadata inside it;
# its commondir entry is relative, so it resolves to the mounted shared directory.
$gitDirectoryFull = [IO.Path]::GetFullPath($gitDirectory)
$commonGitDirectoryFull = [IO.Path]::GetFullPath($commonGitDirectory)
if (-not [string]::Equals($gitDirectoryFull, $commonGitDirectoryFull, [StringComparison]::OrdinalIgnoreCase)) {
    $worktreeGitPath = [IO.Path]::GetRelativePath($commonGitDirectoryFull, $gitDirectoryFull)
    if ([IO.Path]::IsPathRooted($worktreeGitPath) -or $worktreeGitPath.StartsWith('..')) {
        throw "The worktree Git directory $gitDirectoryFull is not inside $commonGitDirectoryFull"
    }
    $runArguments += @(
        '--mount', "type=bind,source=$commonGitDirectoryFull,target=/git-common,readonly",
        '--env', ('GIT_DIR=/git-common/' + $worktreeGitPath.Replace('\', '/')),
        '--env', 'GIT_WORK_TREE=/workspace'
    )
}

docker build --file $dockerfilePath --tag $imageName $repositoryPath
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

docker run @runArguments $imageName
$hooksExitCode = $LASTEXITCODE

# The instruction tests need the container's chezmoi binary and a writable
# temporary directory; the worktree mount stays read-only. They print
# nothing until they finish and can take several minutes through the
# Windows bind mount, so say so before starting them.
Write-Host 'Running the instruction tests in the container; on Windows this can take several minutes with no output until they finish.'
docker run @runArguments $imageName sh scripts/check-instructions.sh test
$instructionExitCode = $LASTEXITCODE

if ($hooksExitCode -ne 0) {
    exit $hooksExitCode
}
exit $instructionExitCode
