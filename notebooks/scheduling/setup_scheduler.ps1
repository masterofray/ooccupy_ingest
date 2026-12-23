<#
.SYNOPSIS
  Registers a Windows Task Scheduler job that wakes WSL Ubuntu 24.04 and runs
  run_colab.sh every 2 hours automatically.

.EXAMPLE
  # Register the 2-hour scheduled task:
  powershell -ExecutionPolicy Bypass -File .\setup_wsl_scheduler.ps1 -ColabUrl "https://colab.research.google.com/drive/YOUR_NOTEBOOK_ID"

  for the example:
  https://colab.research.google.com/drive/1m5F7HMfB241a8OXF4ElwDND4-CVF1Njh

.EXAMPLE
  # Test the task immediately:
  powershell -ExecutionPolicy Bypass -File .\setup_wsl_scheduler.ps1 -RunNow

.EXAMPLE
  # Remove the scheduled task:
  powershell -ExecutionPolicy Bypass -File .\setup_wsl_scheduler.ps1 -Unregister
#>

param(
    [string]$TaskName      = "OOccupy_Colab_Runner",
    [string]$Distro        = "Ubuntu-24.04",
    [string]$WslUser       = "",
    [string]$ScriptPathWsl = "",
    [string]$ColabUrl      = "https://colab.research.google.com/drive/1m5F7HMfB241a8OXF4ElwDND4-CVF1Njh",
    [int]$IntervalHours    = 2,
    [switch]$RunNow,
    [switch]$Unregister
)

$ErrorActionPreference = "Stop"

if ($Unregister) {
    if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
        Write-Host "[OK] Removed scheduled task: $TaskName" -ForegroundColor Green
    } else {
        Write-Host "[INFO] Task not found: $TaskName" -ForegroundColor Yellow
    }
    exit 0
}

if ($RunNow) {
    Write-Host "[INFO] Starting WSL distro '$Distro' and triggering task '$TaskName'..." -ForegroundColor Cyan
    wsl.exe -d $Distro -- bash -lc "echo WSL is awake" | Out-Host
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "[OK] Task triggered. Check ~/colab_runner.log inside WSL." -ForegroundColor Green
    exit 0
}

# 1. Wake up WSL and verify it responds
Write-Host "[1/4] Waking up WSL distro '$Distro'..." -ForegroundColor Cyan
wsl.exe -d $Distro -- bash -lc "echo WSL_OK" | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "Failed to wake WSL distro '$Distro'. Run 'wsl -l -v' to verify the exact distro name."
}

# 2. Auto-detect WSL username and default script path if not supplied
if ([string]::IsNullOrWhiteSpace($WslUser)) {
    $WslUser = (wsl.exe -d $Distro -- whoami).Trim()
}
if ([string]::IsNullOrWhiteSpace($ScriptPathWsl)) {
    $ScriptPathWsl = "/home/$WslUser/colab-runner/run_colab.sh"
}

Write-Host "[2/4] Detected WSL user: $WslUser | Script: $ScriptPathWsl" -ForegroundColor Cyan

# Check that run_colab.sh exists inside WSL
wsl.exe -d $Distro -- test -f "$ScriptPathWsl"
if ($LASTEXITCODE -ne 0) {
    Write-Warning "run_colab.sh was not found at '$ScriptPathWsl' yet. Make sure you copy run_colab.sh and run_colab.py there before the first run."
}

# 3. Build Windows Task Scheduler action & triggers
# Note: wsl.exe automatically starts the distro if it is stopped or asleep!
$WslArgs = "-d $Distro -- env COLAB_NOTEBOOK_FILE='ooccupy_agentic_vllm.ipynb' COLAB_URL='$ColabUrl' bash '$ScriptPathWsl'"
$Action = New-ScheduledTaskAction -Execute "wsl.exe" -Argument $WslArgs

# Trigger: start 2 minutes from now and repeat every $IntervalHours hours indefinitely
$StartTime = (Get-Date).AddMinutes(2)
$Trigger = New-ScheduledTaskTrigger -Once -At $StartTime `
    -RepetitionInterval (New-TimeSpan -Hours $IntervalHours) `
    -RepetitionDuration ([TimeSpan]::MaxValue)

# Settings: run even on battery, wake only when logged in, avoid overlapping runs
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

# Principal: current Windows user (Interactive required for WSLg DISPLAY=:0)
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

# 4. Register task (replaces existing one with same name)
Write-Host "[3/4] Registering scheduled task '$TaskName' (every $IntervalHours hours)..." -ForegroundColor Cyan
Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Wakes WSL $Distro and executes Google Colab Run All via Playwright every $IntervalHours hours." `
    -Force | Out-Null

Write-Host "[4/4] Done!" -ForegroundColor Green
Write-Host "  Task Name : $TaskName"
Write-Host "  Distro    : $Distro"
Write-Host "  Script    : $ScriptPathWsl"
Write-Host "  Interval  : Every $IntervalHours hour(s)"
Write-Host "  First Run : $StartTime"
Write-Host ""
Write-Host "To test right now, run:" -ForegroundColor Yellow
Write-Host "  powershell -ExecutionPolicy Bypass -File .\setup_wsl_scheduler.ps1 -RunNow"
