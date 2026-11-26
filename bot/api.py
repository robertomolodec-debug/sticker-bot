"""HTTP-сервер для студии: принимает клетки и создаёт набор."""
import json
import logging

from aiogram.exceptions import TelegramAPIError
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from .auth import AuthError, verify_init_data
from .config import Settings
from .stickers import KINDS, MAX_FILE_BYTES, StickerError, Tile, create_set

log = logging.getLogger(__name__)
MAX_TILES = max(k[2] for k in KINDS.values())


def create_app(bot, bot_username: str, settings: Settings) -> FastAPI:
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

        try:
            link = await create_set(bot, bot_username, user.id, man, loaded, title)
        except StickerError as e:
            raise HTTPException(400, str(e)) from None
        except TelegramAPIError as e:
            log.warning("Telegram отказал при создании набора для %s: %s", user.id, e)
            raise HTTPException(502, f"Telegram отказал: {e.message}") from None

        try:
            await bot.send_message(user.id, f"Набор готов: {link}")
        except TelegramAPIError as e:  # набор уже создан, ссылку вернём в ответе
            log.warning("Не смог написать пользователю %s: %s", user.id, e)
        return {"ok": True, "link": link, "count": len(loaded)}

    return app
