param(
    [ValidateRange(1,60)][int]$IntervalSeconds = 5,
    [string]$LogRoot = (Join-Path $PSScriptRoot 'logs'),
    [ValidateRange(0,1000000)][int]$StopAfterSamples = 0
)
$ErrorActionPreference = 'Stop'
$session = Join-Path $LogRoot (Get-Date -Format 'yyyyMMdd-HHmmss')
New-Item -ItemType Directory -Path $session -Force | Out-Null
function Save-JsonLine($Name, $Value) {
    # Each call closes the file so earlier samples survive a process or system crash.
    $line = ConvertTo-Json -InputObject $Value -Depth 7 -Compress
    [System.IO.File]::AppendAllText((Join-Path $session $Name), $line + [Environment]::NewLine)
}
function Read-Safely($Name, [scriptblock]$Action) {
    try { & $Action } catch { Save-JsonLine 'logger-errors.jsonl' @{ time=(Get-Date).ToString('o'); source=$Name; error=$_.Exception.Message } }
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$admin = ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
Save-JsonLine 'system.jsonl' @{ time=(Get-Date).ToString('o'); elevated=$admin; intervalSeconds=$IntervalSeconds; computer=$env:COMPUTERNAME }
Read-Safely 'inventory' {
    Save-JsonLine 'system.jsonl' @{
        disks=@(Get-CimInstance Win32_DiskDrive | Select-Object Index,Model,SerialNumber,FirmwareRevision,Size,InterfaceType)
        partitions=@(Get-Partition | Select-Object DiskNumber,PartitionNumber,DriveLetter,Size)
        volumes=@(Get-Volume | Select-Object DriveLetter,FileSystemLabel,HealthStatus,SizeRemaining,Size)
        pagefiles=@(Get-CimInstance Win32_PageFileUsage | Select-Object Name,AllocatedBaseSize,CurrentUsage,PeakUsage)
        gpu=@(Get-CimInstance Win32_VideoController | Select-Object Name,DriverVersion)
    }
}
# Capture recent history, then incrementally collect new records without duplicates.
$lastEvent = 0L
$eventQuery = '*[System[(Level=1 or Level=2 or Level=3 or EventID=1001)]]'
Read-Safely 'initial-events' {
    $recent = @(Get-WinEvent -LogName System -FilterXPath $eventQuery -MaxEvents 200 -ErrorAction SilentlyContinue)
    foreach ($event in ($recent | Sort-Object RecordId)) {
        Save-JsonLine 'events.jsonl' @{ time=$event.TimeCreated.ToString('o'); recordId=$event.RecordId; id=$event.Id; provider=$event.ProviderName; message=$event.Message; xml=$event.ToXml() }
    }
    $newest = Get-WinEvent -LogName System -MaxEvents 1
    $lastEvent = $newest.RecordId
}
Write-Host "Logging to $session" -ForegroundColor Green
Write-Host 'Leave this window open while playing. Press Ctrl+C to stop.'
if (!$admin) { Write-Warning 'Run as administrator for more complete Windows event and storage access.' }
$sampleCount = 0
$nvidiaTool = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
while ($true) {
    $now = (Get-Date).ToString('o')
    Read-Safely 'performance' {
        $cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'"
        $memory = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory
        $disk = @(Get-CimInstance Win32_PerfFormattedData_PerfDisk_PhysicalDisk | Select-Object Name,DiskReadsPersec,DiskWritesPersec,DiskReadBytesPersec,DiskWriteBytesPersec,AvgDisksecPerRead,AvgDisksecPerWrite,CurrentDiskQueueLength,PercentDiskTime)
        $game = @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -match 'Palworld|PalServer' } | Select-Object ProcessName,Id,CPU,WorkingSet64,PrivateMemorySize64,Handles)
        Save-JsonLine 'samples.jsonl' @{ time=$now; cpuPercent=$cpu.PercentProcessorTime; availableMB=$memory.AvailableMBytes; committedBytes=$memory.CommittedBytes; commitLimit=$memory.CommitLimit; pagesPerSec=$memory.PagesPersec; disks=$disk; game=$game }
    }
    Read-Safely 'gpu' {
        $gpu = @(Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_GPUEngine -ErrorAction Stop | Where-Object { $_.UtilizationPercentage -gt 0 } | Select-Object Name,UtilizationPercentage)
        Save-JsonLine 'gpu.jsonl' @{ time=$now; engines=$gpu }
    }
    # CIM formatted latency properties are integers and can round sub-second
    # latencies to zero. PDH cooked values preserve fractional seconds.
    Read-Safely 'disk-latency' {
        $latency = Get-Counter -Counter '\PhysicalDisk(*)\Avg. Disk sec/Read','\PhysicalDisk(*)\Avg. Disk sec/Write' -ErrorAction Stop
        Save-JsonLine 'disk-latency.jsonl' @{ time=(Get-Date).ToString('o'); counters=@($latency.CounterSamples | Select-Object Path,InstanceName,CookedValue,Status) }
    }
    if ($nvidiaTool) {
        Read-Safely 'gpu-sensors' {
            $sensorText = & $nvidiaTool.Source --query-gpu=index,name,temperature.gpu,power.draw,memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits
            if ($LASTEXITCODE -ne 0) { throw 'nvidia-smi sensor query failed.' }
            $sensors = @($sensorText | ConvertFrom-Csv -Header index,name,temperatureC,powerWatts,memoryUsedMiB,memoryTotalMiB,utilizationPercent)
            Save-JsonLine 'gpu-sensors.jsonl' @{ time=(Get-Date).ToString('o'); devices=$sensors }
        }
    }
    Read-Safely 'events' {
        $query = "*[System[EventRecordID > $lastEvent and (Level=1 or Level=2 or Level=3 or EventID=1001)]]"
        $events = @(Get-WinEvent -LogName System -FilterXPath $query -MaxEvents 500 -ErrorAction SilentlyContinue)
        foreach ($event in ($events | Sort-Object RecordId)) {
            Save-JsonLine 'events.jsonl' @{ time=$event.TimeCreated.ToString('o'); recordId=$event.RecordId; id=$event.Id; provider=$event.ProviderName; message=$event.Message; xml=$event.ToXml() }
            $lastEvent = [Math]::Max($lastEvent, $event.RecordId)
        }
    }
    $sampleCount++
    if ($StopAfterSamples -gt 0 -and $sampleCount -ge $StopAfterSamples) { break }
    Start-Sleep -Seconds $IntervalSeconds
}
