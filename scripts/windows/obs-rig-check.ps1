# AI Twin OBS rig check (Windows, run in PowerShell). Read-only checks.
$ErrorActionPreference = "Continue"
Write-Host "== AI Twin meeting rig check =="
$obs = Get-Command obs64 -ErrorAction SilentlyContinue
if ($obs) { Write-Host "[OK] OBS found: $($obs.Source)" } else {
  $p = "C:\Program Files\obs-studio\bin\64bit\obs64.exe"
  if (Test-Path $p) { Write-Host "[OK] OBS found: $p" } else { Write-Host "[MISSING] OBS Studio - install from https://obsproject.com" }
}
$audio = Get-PnpDevice -Class AudioEndpoint -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FriendlyName
if ($audio -match "VB-Audio|CABLE") { Write-Host "[OK] VB-CABLE virtual audio present" }
else { Write-Host "[MISSING] VB-CABLE - install from https://vb-audio.com/Cable/ then reboot" }
$cam = Get-PnpDevice -Class Camera -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FriendlyName
if ($cam -match "OBS") { Write-Host "[OK] OBS Virtual Camera present" }
else { Write-Host "[NOTE] OBS Virtual Camera appears after first 'Start Virtual Camera' in OBS" }
Write-Host "Next: open OBS > Start Virtual Camera; in Meet/Zoom/Teams pick OBS Virtual Camera + CABLE Output mic; headphones on."
