# Put the liveness watch's schedule under version control.
#
# 2026-11-14. The task had been registered BY HAND in August, and nothing in
# this repository knew what window it covered. It turned out to be 09:00 to
# 23:30 - so the probe that exists because a dead token went unnoticed for
# nine days in July was itself switched off at 05:05 that morning, when a dead
# token went unnoticed for four hours.
#
# Worse than the gap: the gap was INVISIBLE. `Watch-Hokage.ps1` is in git and
# says nothing about when it runs, and liveness_probe.py carried MARKET_OPEN
# and MARKET_CLOSE that had no connection to the trigger actually installed.
# Two numbers, no link, and the only copy that mattered lived in a Task
# Scheduler database nobody reads.
#
# So the window now comes FROM THE PROBE. This script asks liveness_probe.py
# for WATCH_START and WATCH_END and builds the trigger from the answer, which
# means the schedule cannot drift from the code without a test noticing
# (tests/unit/tools/test_liveness_probe.py holds the two together).
#
# IT CHANGES ONLY THE TRIGGER of an existing task, and registers the task from
# scratch only when it is absent. Re-running it is safe.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\ops\Register-LivenessWatch.ps1
#
# Must run elevated if the task is registered for a different principal.

$ErrorActionPreference = 'Stop'

$TaskName = 'Hokage Liveness Watch'
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Python = 'C:\Users\anant\AppData\Local\Python\pythoncore-3.14-64\python.exe'
$Watcher = Join-Path $Root 'Watch-Hokage.ps1'

if (-not (Test-Path $Watcher)) { throw "missing $Watcher" }
if (-not (Test-Path $Python)) { throw "missing $Python" }

# ---- the window, asked of the probe rather than restated here -------------
$probe = Join-Path $Root 'tools\ops\liveness_probe.py'
$env:PYTHONIOENCODING = 'utf-8'
$window = & $Python -c @"
import importlib.util, sys
spec = importlib.util.spec_from_file_location('lp', r'$probe')
lp = importlib.util.module_from_spec(spec)
sys.modules['lp'] = lp
spec.loader.exec_module(lp)
print(lp.WATCH_START.strftime('%H:%M'), lp.WATCH_END.strftime('%H:%M'))
"@
if ($LASTEXITCODE -ne 0) { throw "could not read the window from $probe" }

$parts = ($window -join ' ').Trim() -split '\s+'
if ($parts.Count -ne 2) { throw "unexpected window from the probe: '$window'" }
$start = [datetime]::ParseExact($parts[0], 'HH:mm', $null)
$end = [datetime]::ParseExact($parts[1], 'HH:mm', $null)
$duration = $end - $start
if ($duration.TotalMinutes -le 0) { throw "window does not run forwards: $window" }

"window from the probe: {0} to {1}  ({2:N2}h)" -f $parts[0], $parts[1], $duration.TotalHours

# ---- the trigger ----------------------------------------------------------
# Every 15 minutes across the window. Fifteen is load-bearing: `assess` needs
# three consecutive bad checks before it says anything, so the interval sets
# how long an outage lasts before the commander hears - 45 minutes at this
# spacing, and the pre-open window is sized to fit that in before 09:00.
$trigger = New-ScheduledTaskTrigger -Daily -At $start
$trigger.Repetition = (New-ScheduledTaskTrigger -Once -At $start `
    -RepetitionInterval (New-TimeSpan -Minutes 15) `
    -RepetitionDuration $duration).Repetition

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Set-ScheduledTask -TaskName $TaskName -Trigger $trigger | Out-Null
    "updated the trigger on '$TaskName' (action and principal untouched)"
}
else {
    # StartWhenAvailable: a missed window must still run once the machine is
    # back, because the thing this probe reports on is the machine going away.
    # It does NOT wake the machine - a watchdog that powers up a laptop at
    # 07:00 to say nothing is worse than the silence.
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' `
        -Argument ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}"' -f $Watcher) `
        -WorkingDirectory $Root
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
        -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $TaskName -Action $action `
        -Trigger $trigger -Settings $settings -Force | Out-Null
    "registered '$TaskName' from scratch"
}

$t = Get-ScheduledTask -TaskName $TaskName
"installed: {0} every {1} for {2}" -f `
    ([datetime]$t.Triggers[0].StartBoundary).ToString('HH:mm'), `
    $t.Triggers[0].Repetition.Interval, `
    $t.Triggers[0].Repetition.Duration
Get-ScheduledTaskInfo -TaskName $TaskName | Format-List LastRunTime, NextRunTime
