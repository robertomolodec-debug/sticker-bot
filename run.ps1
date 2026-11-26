# Запуск одной командой: открывает временный https-туннель (localhost.run),
# вписывает его адрес в .env и запускает бота. Ctrl+C останавливает и бота, и туннель.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$envFile = Join-Path $PSScriptRoot '.env'
if (-not (Test-Path $envFile)) { throw 'Нет файла .env. Скопируй .env.example в .env и впиши BOT_TOKEN.' }
$port = 8080
$m = Select-String -Path $envFile -Pattern '^API_PORT=(\d+)' | Select-Object -First 1
if ($m) { $port = [int]$m.Matches[0].Groups[1].Value }

$log = Join-Path $env:TEMP 'sticker-bot-tunnel.log'
$err = Join-Path $env:TEMP 'sticker-bot-tunnel.err'
Remove-Item $log, $err -ErrorAction SilentlyContinue
$sshArgs = @('-T', '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ServerAliveInterval=30', '-o', 'ExitOnForwardFailure=yes',
    '-R', "80:127.0.0.1:$port", 'nokey@localhost.run')
$ssh = Start-Process ssh -ArgumentList $sshArgs -RedirectStandardOutput $log -RedirectStandardError $err -WindowStyle Hidden -PassThru

try {
    $url = $null
    foreach ($i in 1..40) {
        Start-Sleep -Milliseconds 500
        if ($ssh.HasExited) { throw "Туннель не открылся. Подробности: $err" }
        if (Test-Path $log) {
            $hit = Select-String -Path $log -Pattern 'https://[a-z0-9.-]+\.lhr\.life' | Select-Object -Last 1
            if ($hit) { $url = $hit.Matches[0].Value; break }
        }
    }
    if (-not $url) { throw "Туннель не выдал адрес за 20 секунд. Подробности: $log" }
    Write-Host "Туннель: $url"

    $lines = Get-Content $envFile -Encoding UTF8
    if ($lines -match '^PUBLIC_API_URL=') { $lines = $lines -replace '^PUBLIC_API_URL=.*', "PUBLIC_API_URL=$url" }
    else { $lines += "PUBLIC_API_URL=$url" }
    [IO.File]::WriteAllLines($envFile, $lines, (New-Object Text.UTF8Encoding $false))

    Write-Host 'Адрес туннеля новый: отправь боту /start и открой студию новой кнопкой.'
    & (Join-Path $PSScriptRoot '.venv\Scripts\python.exe') -m bot
}
finally {
    if ($ssh -and -not $ssh.HasExited) { Stop-Process -Id $ssh.Id -Force }
}
