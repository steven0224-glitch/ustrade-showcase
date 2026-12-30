<#
  setup_opus_intraday.ps1 — opus 페르소나 장중 깨우기 태스크 2종 (VM, 관리자 권한)
  run_opus_intraday.py --slot <ET HH:MM> 을 슬롯별로 띄운다. 슬롯은 personas.PERSONAS["opus"]["llm_intraday"] 에서 산출.
   · 트리거는 UTC 고정(슬롯 ET - 30분, EDT 기준) — 파이썬이 ET 슬롯까지 대기하므로 DST 전환(EST)에도 정확.
   · SYSTEM · 2h 상한 · StartWhenAvailable · 같은 태스크 이중기동 금지(IgnoreNew).
   · paper 전용 — 체결은 PaperBroker, 시세는 yfinance. 실주문 0. 책 락은 일1런과 동일 run.lock.
  사용:  powershell -ExecutionPolicy Bypass -File C:\ustrade\tools\setup_opus_intraday.ps1
  해제:  Get-ScheduledTask ustrade-opus-* | Unregister-ScheduledTask -Confirm:$false
#>
[CmdletBinding()]
param(
  [string]$ProjRoot = (Split-Path $PSScriptRoot -Parent),
  [string]$SharedHome = 'C:\ustrade-data'            # paper_service 와 동일 공유 home(캐시·BASE) — $Home 은 PS 예약변수
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\_pyenv.ps1"
Assert-ProjRoot $ProjRoot

Push-Location $ProjRoot
try { $slots = & $py -c "import personas; print(';'.join(personas.PERSONAS['opus'].get('llm_intraday', [])))"; if ($LASTEXITCODE -ne 0) { throw 'personas 로드 실패' } }
finally { Pop-Location }
if (-not $slots) { throw 'opus.llm_intraday 비어 있음' }

$qRoot = $ProjRoot.Replace("'", "''"); $qPy = $py.Replace("'", "''"); $qHome = $SharedHome.Replace("'", "''")
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
foreach ($slot in ($slots -split ';')) {
  $h, $m = $slot.Split(':') | ForEach-Object { [int]$_ }
  # EDT(UTC-4) 기준 슬롯 30분 전. EST(UTC-5)엔 1시간 30분 전에 떠서 대기(최대 3h 대기 → 충분).
  $trig = (Get-Date -Hour ($h + 4) -Minute $m -Second 0).AddMinutes(-30)
  $trigger = New-ScheduledTaskTrigger -Daily -At $trig.ToString('HH:mm')
  $tag = $slot.Replace(':', '')
  $body = "`$env:USTRADE_HOME='$qHome'; `$env:PYTHONPATH=`$null; Set-Location -LiteralPath '$qRoot'; & '$qPy' run_opus_intraday.py --slot $slot; exit `$LASTEXITCODE"
  $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($body))
  $action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand $encoded"
  Register-ScheduledTask -TaskName "ustrade-opus-$tag" -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
  Write-Host "registered ustrade-opus-$tag  (trigger $($trig.ToString('HH:mm')) UTC → waits for $slot ET)"
}
