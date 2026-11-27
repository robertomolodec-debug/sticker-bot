# Запуск одной командой: открывает временный https-туннель (Cloudflare quick tunnel),
# вписывает его адрес в .env и запускает бота. Если туннель оборвался,
# открывает новый и перезапускает бота. Ctrl+C останавливает всё.
# Нужен cloudflared: winget install Cloudflare.cloudflared
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$envFile = Join-Path $PSScriptRoot '.env'
if (-not (Test-Path $envFile)) { throw 'Нет файла .env. Скопируй .env.example в .env и впиши BOT_TOKEN.' }
$port = 8080
$m = Select-String -Path $envFile -Pattern '^API_PORT=(\d+)' | Select-Object -First 1
if ($m) { $port = [int]$m.Matches[0].Groups[1].Value }

$cloudflared = (Get-Command cloudflared -ErrorAction SilentlyContinue).Source
if (-not $cloudflared) {
    $cloudflared = Get-ChildItem 'C:\Program Files*\cloudflared\cloudflared.exe' -ErrorAction SilentlyContinue |
        Select-Object -First 1 -ExpandProperty FullName
}
if (-not $cloudflared) { throw 'Не найден cloudflared. Установи: winget install Cloudflare.cloudflared' }

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$log = Join-Path $env:TEMP 'sticker-bot-tunnel.log'
$out = Join-Path $env:TEMP 'sticker-bot-tunnel.out'
$tunnelArgs = @('tunnel', '--url', "http://127.0.0.1:$port", '--no-autoupdate')
$tunnel = $null
$bot = $null

function Stop-Child($p) { if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } }

try {
    while ($true) {
        Remove-Item $log, $out -ErrorAction SilentlyContinue
        # cloudflared пишет журнал в stderr
        $tunnel = Start-Process $cloudflared -ArgumentList $tunnelArgs -RedirectStandardOutput $out -RedirectStandardError $log -WindowStyle Hidden -PassThru

        $url = $null
        foreach ($i in 1..60) {
            Start-Sleep -Milliseconds 500
            if ($tunnel.HasExited) { break }
            if (Test-Path $log) {
                $hit = Select-String -Path $log -Pattern 'https://[a-z0-9-]+\.trycloudflare\.com' | Select-Object -First 1
                if ($hit) { $url = $hit.Matches[0].Value; break }
            }
        }
        if (-not $url) {
            Stop-Child $tunnel
            Write-Host "$(Get-Date -Format T) Туннель не открылся, пробую снова через 15 секунд."
            Start-Sleep 15
            continue
        }
        Write-Host "$(Get-Date -Format T) Туннель: $url"

        $lines = Get-Content $envFile -Encoding UTF8
        if ($lines -match '^PUBLIC_API_URL=') { $lines = $lines -replace '^PUBLIC_API_URL=.*', "PUBLIC_API_URL=$url" }
        else { $lines += "PUBLIC_API_URL=$url" }
        [IO.File]::WriteAllLines($envFile, $lines, (New-Object Text.UTF8Encoding $false))

        $bot = Start-Process $python -ArgumentList '-m', 'bot' -NoNewWindow -PassThru

        # Туннель иногда выдаёт адрес, который снаружи так и не начинает работать:
        # проверяем его запросом и, если ответа нет полторы минуты, открываем другой.
        $alive = $false
        foreach ($i in 1..30) {
            Start-Sleep 3
            if ($bot.HasExited -or $tunnel.HasExited) { break }
            try {
                $r = Invoke-WebRequest "$url/api/health" -UseBasicParsing -TimeoutSec 8
                if ($r.StatusCode -eq 200) { $alive = $true; break }
            } catch {}
        }
        if ($alive) {
            Write-Host "$(Get-Date -Format T) Туннель проверен: сервер отвечает снаружи."
            while (-not $bot.HasExited -and -not $tunnel.HasExited) { Start-Sleep 2 }
        }

        if ($bot.HasExited) { Write-Host 'Бот остановился.'; break }
        if ($tunnel.HasExited) { Write-Host "$(Get-Date -Format T) Туннель оборвался, открываю новый и перезапускаю бота." }
        else { Write-Host "$(Get-Date -Format T) Туннель не отвечает снаружи, открываю новый и перезапускаю бота."; Stop-Child $tunnel }
        Stop-Child $bot
        Start-Sleep 2
    }
}
finally {
    Stop-Child $bot
    Stop-Child $tunnel
}
