# Measure a Release build in offline watch mode, never the user's normal outbox.
[CmdletBinding()]
param(
    [string]$Agent = '.\build\agent\Release\canarybench-agent.exe',
    [ValidateRange(130, 1800)] [int]$Seconds = 135
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$exe = (Resolve-Path -LiteralPath $Agent).Path
$work = Join-Path ([IO.Path]::GetTempPath()) ('canarybench-' + [guid]::NewGuid().ToString('N'))
$queue = Join-Path $work 'measure.sqlite3'
$log = Join-Path $work 'events.jsonl'
$process = $null
New-Item -ItemType Directory -Path $work | Out-Null
try {
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class CanaryBenchProcessIo {
    [StructLayout(LayoutKind.Sequential)]
    public struct Counters {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GetProcessIoCounters(IntPtr process, out Counters counters);
}
'@
    $process = Start-Process -FilePath $exe -ArgumentList @('--watch', '--queue', "`"$queue`"") `
        -NoNewWindow -PassThru -RedirectStandardError $log
    $clock = [Diagnostics.Stopwatch]::StartNew()
    if ($process.WaitForExit($Seconds * 1000)) {
        throw "Agent exited before the end of the observation window (exit $($process.ExitCode))."
    }
    $process.Refresh()
    $cpu = 100.0 * $process.TotalProcessorTime.TotalSeconds / $clock.Elapsed.TotalSeconds
    $peak = $process.PeakWorkingSet64
    $io = New-Object -TypeName 'CanaryBenchProcessIo+Counters'
    if (-not [CanaryBenchProcessIo]::GetProcessIoCounters($process.Handle, [ref]$io)) {
        throw "Unable to read process I/O counters (error $([Runtime.InteropServices.Marshal]::GetLastWin32Error()))."
    }
    $processWriteBytes = $io.WriteTransferCount
    $process.Kill()
    $process.WaitForExit()

    $samples = @(Get-Content -LiteralPath $log | ForEach-Object { ConvertFrom-Json $_ } |
        Where-Object { $_.event -eq 'queue.enqueued' }).Count
    if ($samples -lt [Math]::Floor($Seconds / 60) -or $peak -le 0) {
        throw 'Insufficient successful observations to assess overhead. Check --dry-run first.'
    }
    $queueBytes = (Get-Item -LiteralPath $queue).Length
    $passed = ($cpu -lt 1.0) -and ($peak -lt 25000000)
    [pscustomobject]@{
        seconds = $Seconds
        observations = $samples
        cpu_pct_one_core = [Math]::Round($cpu, 4)
        peak_working_set_bytes = $peak
        process_write_bytes = $processWriteBytes
        process_write_bytes_per_observation = [Math]::Round([double]$processWriteBytes / $samples, 1)
        queue_bytes = $queueBytes
        queue_bytes_per_observation = [Math]::Round([double]$queueBytes / $samples, 1)
        passed = $passed
    } | ConvertTo-Json
    if (-not $passed) {
        throw 'Agent exceeded the CPU or working set budget.'
    }
} finally {
    if ($null -ne $process) {
        if (-not $process.HasExited) {
            $process.Kill()
            $process.WaitForExit()
        }
        $process.Dispose()
    }
    Remove-Item -Recurse -Force -LiteralPath $work
}
