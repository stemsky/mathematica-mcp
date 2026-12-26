#Requires -Version 5.1
param(
  [int]$Port = 8765,
  [string]$BindHost = '127.0.0.1',
  [string]$EndpointPath = '/mcp',
  [string]$RuntimeDir = '',
  [switch]$Uninstall,
  [switch]$StartNow
)

$ErrorActionPreference = 'Stop'
$TaskName = 'MathematicaMCP-HTTP'
$repo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
if ([string]::IsNullOrWhiteSpace($RuntimeDir)) {
  $RuntimeDir = Join-Path (Split-Path $repo -Parent) 'http-service'
}
$pythonw = Join-Path $repo '.venv\Scripts\pythonw.exe'
$python = Join-Path $repo '.venv\Scripts\python.exe'
$supScript = Join-Path $PSScriptRoot 'http_supervisor.py'
$ctlScript = Join-Path $PSScriptRoot 'http_service_ctl.py'
$startupShortcut = Join-Path ([Environment]::GetFolderPath('Startup')) ($TaskName + '.lnk')

if ($Uninstall) {
  if (Test-Path -LiteralPath $python) {
    & $python $ctlScript stop --runtime-dir $RuntimeDir --port $Port --task-name $TaskName 2>$null | Out-Null
  }
  $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
  }
  if (Test-Path -LiteralPath $startupShortcut) {
    Remove-Item -LiteralPath $startupShortcut -Force -ErrorAction SilentlyContinue
  }
  Write-Output 'UNINSTALLED_AUTO_START (agent configs were not touched)'
  exit 0
}

foreach ($required in @($pythonw, $python, $supScript, $ctlScript)) {
  if (-not (Test-Path -LiteralPath $required)) { throw ('Missing required file: ' + $required) }
}
New-Item -ItemType Directory -Force -Path (Join-Path $RuntimeDir 'logs') | Out-Null

$argString = ('"' + $supScript + '" --runtime-dir "' + $RuntimeDir + '" --host ' + $BindHost + ' --port ' + $Port + ' --path ' + $EndpointPath)
$method = 'TaskScheduler'

try {
  $action = New-ScheduledTaskAction -Execute $pythonw -Argument $argString -WorkingDirectory $repo
  $user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
  $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
  $desc = ('Mathematica MCP Streamable HTTP service on http://' + $BindHost + ':' + $Port + $EndpointPath)
  Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description $desc -Force | Out-Null
  if (Test-Path -LiteralPath $startupShortcut) { Remove-Item -LiteralPath $startupShortcut -Force -ErrorAction SilentlyContinue }
} catch {
  Write-Warning ('Scheduled task registration failed (' + $_.Exception.Message + '); falling back to Startup folder shortcut.')
  $method = 'StartupFolderShortcut'
  $wsh = New-Object -ComObject WScript.Shell
  $sc = $wsh.CreateShortcut($startupShortcut)
  $sc.TargetPath = $pythonw
  $sc.Arguments = $argString
  $sc.WorkingDirectory = $repo
  $sc.WindowStyle = 7
  $sc.Description = 'Mathematica MCP Streamable HTTP service'
  $sc.Save()
}

Write-Output ('REGISTERED_VIA=' + $method)
Write-Output ('RUNTIME_DIR=' + $RuntimeDir)
Write-Output ('TASK_NAME=' + $TaskName)

if ($StartNow) {
  & $python $ctlScript start --runtime-dir $RuntimeDir --port $Port --host $BindHost --path $EndpointPath --task-name $TaskName
  exit $LASTEXITCODE
}