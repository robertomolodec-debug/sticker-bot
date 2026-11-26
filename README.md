# Бот стикеров и эмодзи

Отдельный Telegram-бот со своим Mini App. Не связан с SCevilBOT.

- `index.html` — студия стикеров (Mini App): сетка эмодзи, склейка, обработка под тёмную тему, экспорт в ZIP. Работает без сервера.
- `bot/` — бот (aiogram 3) и HTTP-сервер (FastAPI), который принимает клетки из студии и создаёт набор.
- `tests/` — тесты бота.
- `docs/STICKER_BOT_PLAN.md` — план: что готово и что дальше.

## Запуск бота

1. Создай бота в @BotFather и получи токен.
2. Скопируй `.env.example` в `.env` и впиши токен в `BOT_TOKEN`. Файл `.env` в git не попадает.
3. Установи зависимости и запусти:

```
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m bot
```

Без `WEBAPP_URL` бот отвечает на `/start`, но кнопку студии не показывает.

## Чтобы заработала кнопка «→ в бота»

Telegram открывает Mini App только по https, и студия шлёт клетки тоже только на https-адрес:

- `WEBAPP_URL` — где выложен `index.html` (например, GitHub Pages).
- `PUBLIC_API_URL` — https-адрес, по которому снаружи виден этот сервер (хостинг или туннель до порта `API_PORT`).

Сервер проверяет подпись Telegram (`init_data`) и принимает запросы только со страницы студии.

## Тесты

```
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

## Локальный просмотр студии

`python -m http.server 8766` в этой папке, затем открыть http://localhost:8766/.
