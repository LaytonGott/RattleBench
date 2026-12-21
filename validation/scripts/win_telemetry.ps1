param(
    [string]$OutCsv,
    [int]$DurationSec = 0,
    [string]$StopFile = ""
)

$ErrorActionPreference = "Continue"

$counters = @(
    '\Processor(_Total)\% Processor Time',
    '\Processor(_Total)\% Interrupt Time',
    '\Processor(_Total)\% DPC Time',
    '\Processor Information(_Total)\% Processor Performance',
    '\Processor Information(_Total)\Processor Frequency',
    '\System\Context Switches/sec',
    '\System\Processor Queue Length',
    '\Memory\Available MBytes'
)

$outDir = Split-Path -Parent $OutCsv
if ($outDir -and -not (Test-Path $outDir)) {
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}

$header = "ts_utc,epoch_ms,cpu_total_pct,cpu_interrupt_pct,cpu_dpc_pct,cpu_perf_pct,cpu_base_freq_mhz,ctx_switches_sec,proc_queue_len,avail_mem_mb"
Set-Content -Path $OutCsv -Value $header -Encoding UTF8

$start = Get-Date
$culture = [System.Globalization.CultureInfo]::InvariantCulture

while ($true) {
    if ($StopFile -and (Test-Path $StopFile)) {
        break
    }
    if ($DurationSec -gt 0 -and ((Get-Date) - $start).TotalSeconds -ge $DurationSec) {
        break
    }
    try {
        $sample = Get-Counter -Counter $counters -SampleInterval 1 -MaxSamples 1 -ErrorAction Stop
        $now = [DateTimeOffset]::UtcNow
        $ts = $now.ToString("yyyy-MM-ddTHH:mm:ss.fffZ", $culture)
        $epochMs = $now.ToUnixTimeMilliseconds()
        $vals = @{}
        foreach ($cs in $sample.CounterSamples) {
            $vals[$cs.Path.ToLowerInvariant()] = $cs.CookedValue
        }
        $getVal = {
            param([string]$suffix)
            foreach ($k in $vals.Keys) {
                if ($k.EndsWith($suffix)) { return $vals[$k] }
            }
            return ""
        }
        $row = @(
            $ts,
            $epochMs,
            ("{0:F3}" -f (& $getVal "\processor(_total)\% processor time")),
            ("{0:F3}" -f (& $getVal "\processor(_total)\% interrupt time")),
            ("{0:F3}" -f (& $getVal "\processor(_total)\% dpc time")),
            ("{0:F3}" -f (& $getVal "\processor information(_total)\% processor performance")),
            ("{0:F1}" -f (& $getVal "\processor information(_total)\processor frequency")),
            ("{0:F1}" -f (& $getVal "\system\context switches/sec")),
            ("{0:F0}" -f (& $getVal "\system\processor queue length")),
            ("{0:F0}" -f (& $getVal "\memory\available mbytes"))
        ) -join ","
        Add-Content -Path $OutCsv -Value $row -Encoding UTF8
    } catch {
        $now = [DateTimeOffset]::UtcNow
        $row = "$($now.ToString('yyyy-MM-ddTHH:mm:ss.fffZ', $culture)),$($now.ToUnixTimeMilliseconds()),,,,,,,,"
        Add-Content -Path $OutCsv -Value $row -Encoding UTF8
        Start-Sleep -Seconds 1
    }
}
