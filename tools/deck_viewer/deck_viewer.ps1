# Build the deck viewer from the current deck model + newest jog session and open it in the browser.
#   .\deck_viewer.ps1                       newest jog session
#   .\deck_viewer.ps1 -Session <path.jsonl> a specific session
#   .\deck_viewer.ps1 -NoOpen               build only
param([string]$Session = "", [switch]$NoOpen)

$py = "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe"
if (-not (Test-Path $py)) { $py = "python" }
$argv = @("$PSScriptRoot\build_deck_viewer.py")
if ($Session) { $argv += @("--session", $Session) }
if (-not $NoOpen) { $argv += "--open" }
& $py @argv
