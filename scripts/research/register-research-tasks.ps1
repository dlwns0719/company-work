# research daily 자동 실행을 Windows 작업 스케줄러에 등록한다 (현재 사용자, 로그온 상태에서만 실행).
#
# 사용: powershell -NoProfile -ExecutionPolicy Bypass -File scripts/research/register-research-tasks.ps1 `
#         [-TaskName research-daily] [-At 08:40] [-Remove]
#
# - 이 파일이 있는 작업 폴더(브랜치)의 research-auto.ps1 daily 를 월~금 -At 시각에 돈다. 최대 3시간.
# - 브랜치마다 작업 폴더가 다르면 -TaskName 을 다르게 준다(예: design-research-daily).
#   같은 Claude 계정의 사용 한도를 나눠 쓰므로, 다른 리서치와 -At 시각을 1시간 이상 떨어뜨린다.
# - PC 가 꺼져 있어 놓친 실행은 켜진 뒤 한 번 돈다 (StartWhenAvailable).
param(
  [string]$TaskName = 'research-daily',
  [string]$At = '08:40',
  [switch]$Remove
)

$Runner = Join-Path $PSScriptRoot 'research-auto.ps1'
$Folder = '\work\'

if ($Remove) {
  Unregister-ScheduledTask -TaskPath $Folder -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  Write-Output "등록 해제 완료: $Folder$TaskName"
  exit 0
}

$arg = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Runner`" daily"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument $arg -WorkingDirectory $env:USERPROFILE
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
  -ExecutionTimeLimit (New-TimeSpan -Hours 3) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At $At

Register-ScheduledTask -TaskPath $Folder -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
  -Principal $principal -Description "리서치 daily ($Runner)" -Force | Out-Null

Get-ScheduledTask -TaskPath $Folder -TaskName $TaskName |
  Select-Object TaskName, State, @{ n = 'NextRun'; e = { (Get-ScheduledTaskInfo $_).NextRunTime } } | Format-Table -AutoSize
