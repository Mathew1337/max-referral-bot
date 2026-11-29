$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$ticket = docker compose exec -T bot python -c "from admin import desktop_ticket; print(desktop_ticket())"
if ($LASTEXITCODE -ne 0 -or $ticket -notmatch '^[A-Za-z0-9_-]{43}$') { exit 1 }
Start-Process ("http://127.0.0.1:8182/desktop-login?ticket=" + $ticket)
