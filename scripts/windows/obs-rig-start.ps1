# AI Twin OBS rig start (Windows). Launches OBS; operator clicks Start Virtual Camera.
param([string]$MeetingUrl = "")
$obs = "C:\Program Files\obs-studio\bin\64bit\obs64.exe"
if (-not (Test-Path $obs)) { Write-Host "OBS not found. Run obs-rig-check.ps1 first."; exit 1 }
Start-Process $obs -WorkingDirectory (Split-Path $obs)
Write-Host "OBS launched. Click 'Start Virtual Camera', confirm avatar scene + CABLE Input monitoring."
if ($MeetingUrl) {
  Write-Host "Opening meeting link in default browser (join as: AI Representative - disclosed AI)"
  Start-Process $MeetingUrl
}
