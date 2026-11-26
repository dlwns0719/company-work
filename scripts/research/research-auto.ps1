# research 스킬(daily)을 사람 없이 실행한다 (Windows 작업 스케줄러가 부른다).
#
# 사용: research-auto.ps1 daily [YYYY-MM-DD]
#
# - 주말·records/_system/state/holidays.txt 날짜면 아무것도 하지 않는다 (날짜 인자를 주면 그 검사를 건너뛴다).
# - 그날 보고서(records/research/reports/YYYY-MM-DD.md)가 이미 있으면 건너뛴다.
# - 네트워크 수집(research_collect.py)·영상 정리(research_videos.py)·확정(commit)은 이 스크립트가 하고,
#   claude -p 에는 읽기와 records/research/reports/ 쓰기만 허용한다. 기사 본문(외부 텍스트)을 읽는 에이전트에게
#   웹·셸 도구를 주지 않기 위해서다.
# - 결과 1줄을 Windows 알림으로 보내고, 전체 출력은 records/research/state/auto/ 에 남긴다.
# - 설정은 config/company.example.env → config/company.env 순으로 읽는다. 쓰는 키:
#     REPO_DRIVE      레포가 공유 폴더(UNC)에 있을 때 쓸 드라이브 문자(예: W:). 없으면 이미 연결된 드라이브를 찾는다.
#     CLAUDE_BIN      claude.exe 경로 (기본 %USERPROFILE%\.local\bin\claude.exe)
#     RESEARCH_PYTHON python 경로 (기본 PATH 의 python)
#     RESEARCH_TITLE  알림 제목 (기본 '리서치')
#     RESEARCH_MODEL  평가 모델 (기본 opus)
param(
  [Parameter(Mandatory = $true)][ValidateSet('daily')][string]$Mode,
  [string]$Day = ''
)

$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Cfg = @{}
foreach ($f in 'config\company.example.env', 'config\company.env') {
  $p = Join-Path $Repo $f
  if (Test-Path $p) { foreach ($line in [IO.File]::ReadAllLines($p)) { if ($line -match '^\s*([A-Za-z0-9_]+)=(.*)$') { $Cfg[$Matches[1]] = $Matches[2].Trim() } } }
}
# claude -p 는 작업 폴더가 UNC 경로면 허용 도구(Read·Edit 등)를 모두 거부하므로, 공유 경로에서는 반드시 드라이브 문자로 바꿔 돈다.
if ($Repo -match '^(\\\\[^\\]+\\[^\\]+)(.*)$') {
  $share = $Matches[1]; $rest = $Matches[2]
  $drive = if ($Cfg['REPO_DRIVE']) { $Cfg['REPO_DRIVE'].TrimEnd('\') } else {
    Get-PSDrive -PSProvider FileSystem | Where-Object { $_.DisplayRoot -and $_.DisplayRoot.TrimEnd('\') -ieq $share } |
      Select-Object -First 1 | ForEach-Object { "$($_.Name):" }
  }
  if ($drive) {
    if (-not (Test-Path "$drive\")) { & net use $drive $share /persistent:no | Out-Null }
    if (Test-Path "$drive$rest") { $Repo = "$drive$rest" }
  }
}
foreach ($k in 'CLAUDE_BIN', 'RESEARCH_PYTHON') {
  if (-not [Environment]::GetEnvironmentVariable($k) -and $Cfg[$k]) { [Environment]::SetEnvironmentVariable($k, $Cfg[$k]) }
}
# 실행 결과를 다른 자동 실행과 같은 기록(runs.tsv)에 남긴다. /ops-check 가 읽는다.
function Add-Run([string]$Result, [string]$Detail) {
  $state = Join-Path $Repo 'records\_system\state'
  New-Item -ItemType Directory -Force -Path $state | Out-Null
  $line = "{0}`t{1}`t{2}`t{3}`t{4}`n" -f (Get-Date -Format 'yyyy-MM-dd HH:mm'), $env:COMPUTERNAME, "research-$Mode", $Result, $Detail
  [IO.File]::AppendAllText((Join-Path $state 'runs.tsv'), $line, (New-Object System.Text.UTF8Encoding($false)))
}
$Force = $Day -ne ''
if (-not $Force) { $Day = Get-Date -Format 'yyyy-MM-dd' }
$Claude = if ($env:CLAUDE_BIN) { $env:CLAUDE_BIN } else { Join-Path $env:USERPROFILE '.local\bin\claude.exe' }
$Python = if ($env:RESEARCH_PYTHON) { $env:RESEARCH_PYTHON } else { (Get-Command python -ErrorAction SilentlyContinue).Source }
$Title = if ($Cfg['RESEARCH_TITLE']) { $Cfg['RESEARCH_TITLE'] } else { '리서치' }
$Model = if ($Cfg['RESEARCH_MODEL']) { $Cfg['RESEARCH_MODEL'] } else { 'opus' }
$LogDir = Join-Path $Repo 'records\research\state\auto'
$Marker = '[research-auto]'
[Console]::OutputEncoding = [Text.Encoding]::UTF8  # python -X utf8 출력을 cp949 로 잘못 읽지 않게 한다

function Send-Toast([string]$Head, [string]$Body) {
  try {
    [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
    $xml = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
    $texts = $xml.GetElementsByTagName('text')
    $texts.Item(0).AppendChild($xml.CreateTextNode($Head)) | Out-Null
    $texts.Item(1).AppendChild($xml.CreateTextNode($Body)) | Out-Null
    $app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
  } catch { }
}

function Invoke-Py([string[]]$PyArgs) {
  & $Python -X utf8 -I @PyArgs 2>&1 | ForEach-Object { "$_" } | Add-Content -Path $script:Log -Encoding utf8
  return $LASTEXITCODE
}

# claude.exe 에 인자를 넘긴다. PowerShell 5.1 의 Start-Process 는 인자를 따옴표 없이 이어 붙이므로 직접 감싼다.
function Invoke-Claude([string]$Prompt, [string[]]$Allowed, [string[]]$Denied, [string[]]$Extra, [int]$TimeoutMin) {
  $argv = @('-p', $Prompt, '--setting-sources', 'project', '--permission-mode', 'dontAsk', '--allowedTools') + $Allowed + @('--disallowedTools') + $Denied + $Extra
  $line = ($argv | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join ' '
  $out = "$script:Log.claude"
  $p = Start-Process -FilePath $Claude -ArgumentList $line -WorkingDirectory $Repo -NoNewWindow -PassThru `
    -RedirectStandardOutput $out -RedirectStandardError "$out.err"
  $null = $p.Handle  # 핸들을 잡아 두지 않으면 출력을 돌린 프로세스의 ExitCode 가 비어 나온다
  if (-not $p.WaitForExit($TimeoutMin * 60 * 1000)) {
    try { $p.Kill() } catch { }
    Add-Content -Path $script:Log -Value "시간 초과 (${TimeoutMin}분)" -Encoding utf8
    return 124
  }
  Get-Content $out, "$out.err" -Encoding utf8 -ErrorAction SilentlyContinue | Add-Content -Path $script:Log -Encoding utf8
  return $p.ExitCode
}

try { $null = [datetime]::ParseExact($Day, 'yyyy-MM-dd', $null) } catch {
  Write-Output "날짜 형식 오류: $Day"; exit 2
}
if (-not $Python) { Write-Output 'python 을 찾지 못함 (RESEARCH_PYTHON 으로 지정)'; exit 2 }
if (-not (Test-Path (Join-Path $Repo 'records\research\sources.json'))) {
  Write-Output 'records/research/sources.json 이 없음. guides/research.md §처음 설정 을 따른다'; exit 2
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$script:Log = Join-Path $LogDir "$Day-$Mode.log"
Set-Location $Repo

$Denied = @('Read(./.env)', 'Read(./.env.*)', 'Read(./config/company.env)', 'Agent', 'WebFetch', 'WebSearch', 'NotebookEdit')

if (-not $Force) {
  if ([int](Get-Date $Day).DayOfWeek -in 0, 6) { Write-Output "$Day 주말, 건너뜀"; exit 0 }
  $hol = Join-Path $Repo 'records\_system\state\holidays.txt'
  if ((Test-Path $hol) -and (Select-String -Path $hol -Pattern "^$Day(\s|$)" -Quiet)) { Write-Output "$Day 휴무, 건너뜀"; exit 0 }
}
$Report = Join-Path $Repo "records\research\reports\$Day.md"
if (Test-Path $Report) { Write-Output "records/research/reports/$Day.md 이미 있음, 건너뜀"; exit 0 }
New-Item -ItemType Directory -Force -Path (Join-Path $Repo 'records\research\reports') | Out-Null

if (-not (Test-Path (Join-Path $Repo "records\research\state\collected\$Day.json"))) {
  if ((Invoke-Py @('scripts/research/research_collect.py', 'collect', $Day)) -ne 0) {
    Add-Run 'fail' '수집 단계 실패'
    Send-Toast "$Title 실패 ($Day)" '수집 단계 실패. 로그: records/research/state/auto'
    exit 1
  }
}
# YouTube 채널 새 영상 정리본(records/research/reports/videos/). 채널이 없으면 바로 끝난다. 실패해도 기사 리서치는 계속한다
Invoke-Py @('scripts/research/research_videos.py', 'run', $Day) | Out-Null
$Allowed = @('Read', 'Glob', 'Grep', 'Edit(./records/research/reports/**)')  # Edit 규칙이 Write 까지 덮는다
$rc = Invoke-Claude "/research daily $Day --auto $Marker" $Allowed $Denied @('--model', $Model) 35
$ok = ($rc -eq 0) -and (Test-Path $Report)
if ($ok) { Invoke-Py @('scripts/research/research_collect.py', 'commit', $Day) | Out-Null }

if ($ok) {
  $summary = (Get-Content "$script:Log.claude" -Encoding utf8 -ErrorAction SilentlyContinue | Where-Object { $_.Trim() } | Select-Object -Last 1)
  if ($summary.Length -gt 200) { $summary = $summary.Substring(0, 200) }
  Add-Run 'ok' "$summary"
  Send-Toast "$Title 준비됨 ($Day)" "$summary`nrecords/research/reports/$Day.md"
  exit 0
}
Add-Run 'fail' "종료 코드 $rc"
Send-Toast "$Title 실패 ($Day)" "종료 코드 $rc. 로그: records/research/state/auto/$Day-$Mode.log"
exit 1
