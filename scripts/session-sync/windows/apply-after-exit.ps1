<#
Claude 데스크톱 앱이 꺼진 뒤에 session_sync.py apply 를 돌리고 앱을 다시 켠다 (Windows 전용).

앱이 켜져 있는 동안에는 목록 파일 갱신·보관 목록 합치기를 할 수 없다. 앱 안의 세션에서 이 스크립트를 부르면
1회성 예약 작업이 떠서 앱과 무관하게 기다린다. 앱을 끄면 그 대화도 끊기지만 예약 작업은 살아남는다.

사용:
    powershell -ExecutionPolicy Bypass -File scripts/session-sync/windows/apply-after-exit.ps1 [-Kill] [-ApplyArgs "..."]

    -Kill        예약 작업이 30초 뒤 앱을 직접 끈다. 없으면 사용자가 트레이에서 "종료"할 때까지 기다린다(최대 -TimeoutMin 분).
                 창을 X 로 닫으면 앱이 트레이에 남아 꺼지지 않는다.
    -ApplyArgs   apply 에 넘길 인자. 예: "--sources copilot --only 1a2b3c4d"
    -TimeoutMin  앱이 꺼지기를 기다리는 시간. 기본 10. 넘기면 아무것도 바꾸지 않고 끝난다.

- 앱과 CLI 는 실행 파일 이름이 같다(claude.exe). 설치 경로로 앱만 가린다.
- 결과는 <Claude 설정 폴더>\session-sync\runs.log 와 apply-last.log 에 남는다.
- 끝나면 예약 작업을 스스로 지운다.
#>
param(
    [switch]$Run,
    [switch]$Kill,
    [string]$ApplyArgs = '',
    [int]$TimeoutMin = 10
)

$ErrorActionPreference = 'Continue'
$here     = Split-Path -Parent $MyInvocation.MyCommand.Path
$engine   = Join-Path (Split-Path -Parent $here) 'session_sync.py'
$cfg      = if ($env:CLAUDE_CONFIG_DIR) { $env:CLAUDE_CONFIG_DIR } else { Join-Path $env:USERPROFILE '.claude' }
$stateDir = Join-Path $cfg 'session-sync'
$log      = Join-Path $stateDir 'runs.log'
$last     = Join-Path $stateDir 'apply-last.log'
$taskName = 'ClaudeSessionSync'

New-Item -ItemType Directory -Force $stateDir | Out-Null
function Write-Log($m) { Add-Content -Path $log -Value ("{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) -Encoding UTF8 }
function Get-App { Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*\WindowsApps\Claude_*' -or $_.Path -like '*\AnthropicClaude\*' } }

if (-not $Run) {
    $self = $MyInvocation.MyCommand.Path
    $arg  = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$self`" -Run -TimeoutMin $TimeoutMin"
    if ($Kill) { $arg += ' -Kill' }
    if ($ApplyArgs) { $arg += " -ApplyArgs `"$ApplyArgs`"" }
    $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg
    $trig   = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1)
    $set    = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes ($TimeoutMin + 15))
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trig -Settings $set -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Write-Log "wait: task registered (kill=$($Kill.IsPresent) args='$ApplyArgs')"
    if ($Kill) { Write-Output "registered $taskName; the app will be closed in about 30 seconds" }
    else { Write-Output "registered $taskName; quit the Claude app from the tray within $TimeoutMin minutes" }
    exit 0
}

# 앱을 다시 켤 때 쓸 AppID 는 앱이 살아 있을 때 미리 찾아 둔다.
$appId = (Get-StartApps | Where-Object { $_.AppID -like 'Claude_*!Claude' -or $_.AppID -like '*AnthropicClaude*' -or $_.Name -eq 'Claude' } | Select-Object -First 1).AppID

if ($Kill) {
    Start-Sleep -Seconds 30
    $p = @(Get-App)
    Write-Log "wait: closing desktop app ($($p.Count) processes)"
    $p | Stop-Process -Force -ErrorAction SilentlyContinue
}
Write-Log "wait: waiting for desktop app to exit (max $TimeoutMin min)"
$deadline = (Get-Date).AddMinutes($TimeoutMin)
while ((Get-Date) -lt $deadline -and (Get-App)) { Start-Sleep -Seconds 3 }

if (Get-App) {
    Write-Log 'wait: timeout, app still running; nothing changed'
} else {
    Start-Sleep -Seconds 3
    # 엔진 출력은 UTF-8 이다. PowerShell 을 거치면 한글이 깨지므로 파일로 바로 받는다.
    $py = if (Get-Command py -ErrorAction SilentlyContinue) { @('py', '-3') } else { @('python') }
    $argLine = (@($py | Select-Object -Skip 1) + @('-I', "`"$engine`"", 'apply') + @($ApplyArgs)) -join ' '
    $proc = Start-Process -FilePath $py[0] -ArgumentList $argLine.Trim() -NoNewWindow -Wait -PassThru -RedirectStandardOutput $last -RedirectStandardError "$last.err"
    Write-Log "wait: apply exit=$($proc.ExitCode) (output: $last)"
    if ($appId) { Start-Process "shell:AppsFolder\$appId"; Write-Log 'wait: app relaunched' }
    else { Write-Log 'wait: AppID not found; start the app by hand' }
}
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
Write-Log 'wait: task removed'
