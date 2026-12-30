<# Register on the existing VM only. Does not enable any live-trading task. #>
[CmdletBinding()]
param(
  [string]$ProjRoot = (Split-Path $PSScriptRoot -Parent),
  [string]$DataHome = 'C:\ustrade-data'
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\_pyenv.ps1"
Assert-ProjRoot $ProjRoot
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltinRole]::Administrator)
if (-not $admin) { throw 'Run this registration script in an administrator PowerShell on the existing VM.' }
# EncodedCommand preserves spaces and non-ASCII paths. Variables below are configuration, not external input.
$qRoot = $ProjRoot.Replace("'", "''")
$qHome = $DataHome.Replace("'", "''")
$qPy = $py.Replace("'", "''")
$body = "`$env:USTRADE_HOME='$qHome'; `$env:PYTHONPATH=`$null; Set-Location -LiteralPath '$qRoot'; & '$qPy' tools/paper_service.py; exit `$LASTEXITCODE"
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($body))
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand $encoded"
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 2)
Push-Location $ProjRoot
try { $names = & $py -c "import personas; print(';'.join(personas.PERSONAS))"; if ($LASTEXITCODE -ne 0) { throw 'Persona registry could not be loaded' } }
finally { Pop-Location }
$existing = [Environment]::GetEnvironmentVariable('USTRADE_PERSONA_HOMES', 'Machine')
$homes = @($existing -split ';' | Where-Object { $_.Trim() })
foreach ($name in ($names -split ';')) {
  $homeDir = "C:\ustrade-paper-$name"
  if ($homes -notcontains $homeDir) { $homes += $homeDir }
}
[Environment]::SetEnvironmentVariable('USTRADE_PERSONA_HOMES', ($homes -join ';'), 'Machine')
Register-ScheduledTask -TaskName 'ustrade-paper-service-v3' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host 'Registered ustrade-paper-service-v3. Existing experiment books preserved; new books use experiment.version().'
