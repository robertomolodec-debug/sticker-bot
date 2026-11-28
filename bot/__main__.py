"""Запуск: python -m bot. Поднимает бота (long polling) и HTTP-сервер для студии в одном процессе."""
import asyncio
import logging
from pathlib import Path

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand, MenuButtonDefault, MenuButtonWebApp, WebAppInfo

from . import cutout
from .api import create_app
from .archive import Archive, build_archive_router
from .config import load_settings
from .handlers import build_router
from .pins import BoardStore, build_pins_router
from .store import PrefStore, SetStore


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    bot = Bot(settings.bot_token)
    me = await bot.get_me()
    logging.info("Бот @%s, студия: %s", me.username, settings.studio_link or "не подключена")

    # Кнопка меню рядом с полем ввода всегда ведёт на актуальный адрес студии,
    # даже если адрес сервера сменился и старые кнопки в чате устарели.
    if settings.studio_link:
        await bot.set_chat_menu_button(
            menu_button=MenuButtonWebApp(text="Studio", web_app=WebAppInfo(url=settings.studio_link))
        )
    else:
        await bot.set_chat_menu_button(menu_button=MenuButtonDefault())

    data = Path(__file__).resolve().parent.parent / "data"
    store, prefs = SetStore(data / "sets.json"), PrefStore(data / "prefs.json")
    await bot.set_my_commands([
        BotCommand(command="start", description="Что я умею и кнопка студии"),
        BotCommand(command="settings", description="Что делать с картинкой из чата"),
        BotCommand(command="boards", description="Наборы из досок Pinterest"),
    ])
    # Нейросеть грузится несколько секунд: делаем это заранее, а не на первой картинке пользователя.
    warmup = asyncio.create_task(asyncio.to_thread(cutout.available))
    warmup.add_done_callback(lambda t: logging.info("Нейросеть для вырезания: %s", "готова" if t.result() else "нет"))
    dp = Dispatcher()
    dp.include_router(build_pins_router(store, prefs, BoardStore(data / "boards.json")))
    archive = Archive(settings.pins_dir, data / "archive.json") if settings.pins_dir else None
    dp.include_router(build_archive_router(archive, settings.pins_owner, store, prefs))
    dp.include_router(build_router(settings, store, prefs))

    server = uvicorn.Server(
        uvicorn.Config(create_app(bot, me.username, settings, store, prefs), host=settings.api_host, port=settings.api_port, log_level="info")
    )
    polling = asyncio.create_task(dp.start_polling(bot, handle_signals=False))
    try:
        await server.serve()  # Ctrl+C останавливает сервер, затем гасим polling
    finally:
        polling.cancel()
        await asyncio.gather(polling, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
