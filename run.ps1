# Запуск одной командой: открывает временный https-туннель (localhost.run),
# вписывает его адрес в .env и запускает бота. Если туннель оборвался,
# открывает новый и перезапускает бота. Ctrl+C останавливает всё.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$envFile = Join-Path $PSScriptRoot '.env'
if (-not (Test-Path $envFile)) { throw 'Нет файла .env. Скопируй .env.example в .env и впиши BOT_TOKEN.' }
$port = 8080
$m = Select-String -Path $envFile -Pattern '^API_PORT=(\d+)' | Select-Object -First 1
if ($m) { $port = [int]$m.Matches[0].Groups[1].Value }

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$log = Join-Path $env:TEMP 'sticker-bot-tunnel.log'
$err = Join-Path $env:TEMP 'sticker-bot-tunnel.err'
$sshArgs = @('-T', '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ServerAliveInterval=30', '-o', 'ExitOnForwardFailure=yes',
    '-R', "80:127.0.0.1:$port", 'nokey@localhost.run')
$ssh = $null
$bot = $null

function Stop-Child($p) { if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } }

try {
    while ($true) {
        Remove-Item $log, $err -ErrorAction SilentlyContinue
        $ssh = Start-Process ssh -ArgumentList $sshArgs -RedirectStandardOutput $log -RedirectStandardError $err -WindowStyle Hidden -PassThru

        $url = $null
        foreach ($i in 1..40) {
            Start-Sleep -Milliseconds 500
            if ($ssh.HasExited) { break }
            if (Test-Path $log) {
                $hit = Select-String -Path $log -Pattern 'https://[a-z0-9.-]+\.lhr\.life' | Select-Object -Last 1
                if ($hit) { $url = $hit.Matches[0].Value; break }
            }
        }
        if (-not $url) {
            Stop-Child $ssh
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
        while (-not $bot.HasExited -and -not $ssh.HasExited) { Start-Sleep 2 }

        if ($bot.HasExited) { Write-Host 'Бот остановился.'; break }
        Write-Host "$(Get-Date -Format T) Туннель оборвался, открываю новый и перезапускаю бота."
        Stop-Child $bot
        Start-Sleep 2
    }
}
finally {
    Stop-Child $bot
    Stop-Child $ssh
}
