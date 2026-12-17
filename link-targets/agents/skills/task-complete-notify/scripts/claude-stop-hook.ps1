#requires -Version 7.4

[CmdletBinding()]
param()

# Reuse the shared sender. Dot-sourcing defines its functions without running its entry point.
. (Join-Path $PSScriptRoot 'codex-stop-hook.ps1')

function Read-HookInput {
    <#
    .SYNOPSIS
    Reads the Claude Code hook input as strictly decoded UTF-8 text within a size and time limit.
    .PARAMETER InputStream
    The caller-owned input stream. It is read to the end but not disposed.
    .PARAMETER MaximumBytes
    Inputs larger than this are still drained so the producer is not cut off,
    but their content is discarded and not parsed.
    .PARAMETER TimeoutMilliseconds
    Total time allowed to reach the end of the input.
    .OUTPUTS
    System.String, or $null when the input is absent, oversized, unreadable,
    contains invalid UTF-8, or does not end within the time limit.
    #>
    param(
        [AllowNull()][IO.Stream]$InputStream,
        [int]$MaximumBytes = 16MB,
        [int]$TimeoutMilliseconds = 3000
    )
    if ($null -eq $InputStream) { return $null }
    $Buffer = [byte[]]::new(65536)
    $Collected = [IO.MemoryStream]::new()
    $Elapsed = [Diagnostics.Stopwatch]::StartNew()
    $Oversized = $false
    try {
        while ($true) {
            $RemainingMilliseconds = $TimeoutMilliseconds - $Elapsed.ElapsedMilliseconds
            if ($RemainingMilliseconds -le 0) { return $null }
            $ReadTask = $InputStream.ReadAsync($Buffer, 0, $Buffer.Length)
            if (-not $ReadTask.Wait([int]$RemainingMilliseconds)) { return $null }
            $ReadCount = $ReadTask.GetAwaiter().GetResult()
            if ($ReadCount -eq 0) { break }
            if ($Collected.Length + $ReadCount -gt $MaximumBytes) { $Oversized = $true }
            if (-not $Oversized) { $Collected.Write($Buffer, 0, $ReadCount) }
        }
        if ($Oversized) { return $null }
        $Utf8Decoder = [Text.UTF8Encoding]::new($false, $true)
        return $Utf8Decoder.GetString($Collected.ToArray())
    }
    catch {
        return $null
    }
    finally {
        $Collected.Dispose()
    }
}

function Get-ClaudeNotificationKind {
    <#
    .SYNOPSIS
    Selects a fixed notification kind for a Claude Code hook event.
    .PARAMETER InputText
    The raw hook input JSON, or $null when it could not be read.
    .OUTPUTS
    System.String. Finished, Failed, NeedsInput, or $null to skip delivery.
    .NOTES
    Missing or unreadable event data falls back to Finished. Only a Stop event
    checks background work. Another hook may continue the turn while work is
    pending, so a later Stop must remain eligible when stop_hook_active is true.
    #>
    param([AllowNull()][string]$InputText)
    if ([string]::IsNullOrWhiteSpace($InputText)) { return 'Finished' }
    try {
        $HookInput = ConvertFrom-Json -InputObject $InputText -AsHashtable -Depth 64 -NoEnumerate -ErrorAction Stop
    }
    catch {
        return 'Finished'
    }

    if ($HookInput -isnot [Collections.IDictionary]) { return 'Finished' }
    $EventName = $HookInput['hook_event_name']
    if ($null -eq $EventName) { return 'Finished' }
    if ($EventName -isnot [string]) { return $null }
    switch -CaseSensitive ($EventName) {
        '' { return 'Finished' }
        'StopFailure' { return 'Failed' }
        'PermissionRequest' { return 'NeedsInput' }
        'Stop' {
            foreach ($FieldName in @('background_tasks', 'session_crons')) {
                $FieldValue = $HookInput[$FieldName]
                if ($FieldValue -is [Collections.IList] -and $FieldValue.Count -gt 0) { return $null }
            }
            return 'Finished'
        }
        default { return $null }
    }
}

function Invoke-ClaudeStopHook {
    <#
    .SYNOPSIS
    Sends the fixed notification for an eligible Claude Code hook event.
    .PARAMETER InputStream
    The Claude Code hook input. Pass $null to treat the input as unavailable.
    .OUTPUTS
    System.String. An empty JSON object with no continuation decision.
    #>
    param([AllowNull()][IO.Stream]$InputStream)
    try {
        $InputText = Read-HookInput -InputStream $InputStream
        $Kind = Get-ClaudeNotificationKind -InputText $InputText
        if ($null -ne $Kind) {
            $null = Invoke-TurnNotification -Source 'Claude' -Kind $Kind
        }
    }
    catch {
        # A notification must never request continuation or change the turn result.
    }
    return '{}'
}

if ($MyInvocation.InvocationName -ne '.') {
    try {
        $InputStream = if ([Console]::IsInputRedirected) { [Console]::OpenStandardInput() } else { $null }
        $Response = Invoke-ClaudeStopHook -InputStream $InputStream
    }
    catch {
        $Response = '{}'
    }
    try { [Console]::Out.WriteLine($Response) }
    catch {
        # A closed output pipe must not produce a secondary hook error.
    }
    exit 0
}
