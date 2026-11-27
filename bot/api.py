"""HTTP-сервер для студии: принимает клетки и создаёт набор."""
import json
import logging

from aiogram.exceptions import TelegramAPIError
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from .auth import AuthError, verify_init_data
from .config import Settings
from .stickers import KINDS, MAX_FILE_BYTES, StickerError, Tile, add_to_set, create_set
from .store import SetStore

log = logging.getLogger(__name__)
MAX_TILES = max(k[2] for k in KINDS.values())


def create_app(bot, bot_username: str, settings: Settings, store: SetStore | None = None) -> FastAPI:
    store = store or SetStore()
    app = FastAPI(title="sticker-bot", docs_url=None, redoc_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["POST"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    async def health():
        return {"ok": True}

    @app.post("/api/stickers/upload")
    async def upload(
        init_data: str = Form(""),
        manifest: str = Form(...),
        settings_json: str = Form("{}", alias="settings"),
        title: str = Form(""),
        set_name: str = Form(""),
        tiles: list[UploadFile] = File(...),
    ):
        try:
            user = verify_init_data(settings.bot_token, init_data, settings.init_data_max_age)
        except AuthError as e:
            raise HTTPException(401, str(e)) from None

        try:
            man = json.loads(manifest)
            if not isinstance(man, dict):
                raise ValueError
        except ValueError:
            raise HTTPException(400, "Битый manifest") from None
        if len(tiles) > MAX_TILES:
            raise HTTPException(400, "Слишком много клеток")

        loaded = []
        for i, f in enumerate(tiles):
            data = await f.read(MAX_FILE_BYTES + 1)
            loaded.append(Tile(name=f.filename or f"{i + 1:02d}.png", data=data))

        kind = man.get("type")
        try:
            if set_name:
                link, set_title, total = await add_to_set(bot, bot_username, user.id, set_name, man, loaded)
                store.add(user.id, set_name, set_title, kind, bool(man.get("needs_repainting")))
                text = f"Добавил {len(loaded)} в набор «{set_title}», теперь в нём {total}: {link}"
            else:
                link, name, set_title = await create_set(bot, bot_username, user.id, man, loaded, title)
                store.add(user.id, name, set_title, kind, bool(man.get("needs_repainting")))
                text = f"Набор готов: {link}"
        except StickerError as e:
            raise HTTPException(400, str(e)) from None
        except TelegramAPIError as e:
            log.warning("Telegram отказал при сборке набора для %s: %s", user.id, e)
            if set_name and "STICKERSET_INVALID" in str(e):
                store.remove(user.id, set_name)  # набор удалили в Telegram
                raise HTTPException(400, "Такого набора больше нет, выбери другой или создай новый") from None
            raise HTTPException(502, f"Telegram отказал: {e.message}") from None

        try:
            await bot.send_message(user.id, text)
        except TelegramAPIError as e:  # набор уже собран, ссылку вернём в ответе
            log.warning("Не смог написать пользователю %s: %s", user.id, e)
        return {"ok": True, "link": link, "count": len(loaded)}

    @app.post("/api/stickers/sets")
    async def sets(init_data: str = Form("")):
        """Наборы пользователя, в которые можно дописывать."""
        try:
            user = verify_init_data(settings.bot_token, init_data, settings.init_data_max_age)
        except AuthError as e:
            raise HTTPException(401, str(e)) from None
        return {"sets": store.list(user.id)}

    return app
