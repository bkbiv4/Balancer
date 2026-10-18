# Palworld crash logger

Right-click `Start-Logger.cmd` and choose **Run as administrator** before playing.
Leave the console open. Press Ctrl+C when finished. No installation or system settings changes are required.

Each run writes to a timestamped folder in `logs` on the drive containing this script (currently C:, separate from the suspect F: HDD). After a crash, start it again to capture Windows' reboot and crash events. Keep both session folders.

- `samples.jsonl`: CPU load, available memory, memory commit, paging activity, per-disk throughput, latency and queue length, and Palworld process memory/CPU.
- `events.jsonl`: recent and newly logged Windows System warnings/errors, including disk errors, controller resets, hardware errors and crash codes. Full event XML is included.
- `system.jsonl`: disk models and drive-letter mappings, pagefile locations, GPU driver and free space.
- `gpu.jsonl`: active GPU engine utilization when available.
- `gpu-sensors.jsonl`: NVIDIA GPU temperature, power, VRAM usage and overall utilization when nvidia-smi is installed. Unsupported readings appear as N/A. This does not measure CPU or GPU memory-junction temperature.
- `disk-latency.jsonl`: fractional read/write latency in seconds from Windows performance counters. Use these values instead of the integer latency fields in `samples.jsonl`. Counter availability depends on Windows language and configuration.
- `logger-errors.jsonl`: unavailable counters or access errors.

Sampling defaults to five seconds. For two-second sampling, run in an administrator PowerShell:

```powershell
& 'C:\Coding\Balancer\crash-logger\Start-GameLogger.ps1' -IntervalSeconds 2
```

The files are closed after every record to preserve earlier samples; the final seconds can still be lost to Windows or drive write caching. Logs rotate per session but are not automatically deleted. This logger does not install a boot task, generate crash dumps, or collect temperatures/SMART data that Windows does not expose reliably. GPU utilization is per engine, not a single overall GPU percentage. Process CPU is cumulative CPU seconds.

After the next crash, provide the latest two session folders for comparison of disk stalls, memory pressure, GPU activity and Windows events. Back up F: before stress tests or repairs: prior logs already show bad-block errors on that disk.
