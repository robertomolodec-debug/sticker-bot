"""HTTP-сервер для студии: принимает клетки и создаёт набор."""
import asyncio
import base64
import io
import json
import logging

from aiogram.exceptions import TelegramAPIError
from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from .auth import AuthError, verify_init_data
from .config import Settings
from .handlers import new_title
from .imaging import ImagingError, cut_out
from .stickers import KINDS, MAX_FILE_BYTES, StickerError, Tile, add_to_set, create_set
from .store import PrefStore, SetStore

log = logging.getLogger(__name__)
MAX_LISTED = 30
MAX_CUTOUT_BYTES = 15 * 1024 * 1024
MAX_TILES = max(k[2] for k in KINDS.values())


def create_app(
    bot, bot_username: str, settings: Settings, store: SetStore | None = None, prefs: PrefStore | None = None
) -> FastAPI:
    store = store or SetStore()
    prefs = prefs or PrefStore()
    thumbs: dict[str, str] = {}  # картинки первых стикеров, чтобы не качать их при каждом открытии студии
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
                if not title.strip() and (man.get("cols"), man.get("rows")) in ((1, 1), (None, None)) and kind in KINDS:
                    title = new_title(kind, store.list(user.id))  # одиночные картинки: «Emoji 3», а не десять «Emoji»
                link, name, set_title = await create_set(bot, bot_username, user.id, man, loaded, title)
                store.add(user.id, name, set_title, kind, bool(man.get("needs_repainting")))
                set_name = name
                text = f"Набор готов: {link}"
            prefs.set_last(user.id, kind, set_name)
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

    @app.post("/api/cutout")
    async def cutout_image(init_data: str = Form(""), image: UploadFile = File(...), model: str = Form("auto")):
        """Вырезает рисунок нейросетью для студии. Отдаёт PNG с прозрачным фоном.

        model: auto (точная → аниме → общая, если персонажа не нашли) | anime | general | precise.
        """
        try:
            verify_init_data(settings.bot_token, init_data, settings.init_data_max_age)
        except AuthError as e:
            raise HTTPException(401, str(e)) from None
        data = await image.read(MAX_CUTOUT_BYTES + 1)
        if len(data) > MAX_CUTOUT_BYTES:
            raise HTTPException(400, "Картинка больше 15 МБ")
        try:
            png = await asyncio.to_thread(cut_out, data, model)
        except ImagingError as e:
            raise HTTPException(400, str(e)) from None
        if png is None:
            raise HTTPException(503, "Нейросеть на сервере не установлена")
        return Response(png, media_type="image/png")

    @app.post("/api/stickers/sets")
    async def sets(init_data: str = Form("")):
        """Наборы пользователя, в которые можно дописывать."""
        try:
            user = verify_init_data(settings.bot_token, init_data, settings.init_data_max_age)
        except AuthError as e:
            raise HTTPException(401, str(e)) from None
        described = await asyncio.gather(*(describe(user.id, s) for s in store.list(user.id)[:MAX_LISTED]))
        return {"sets": [s for s in described if s], "last": prefs.get(user.id)["last"]}

    async def describe(user_id: int, s: dict) -> dict | None:
        """Дополняет запись о наборе тем, что знает Telegram: название, размер, картинка первого стикера."""
        try:
            st = await bot.get_sticker_set(name=s["name"])
        except TelegramAPIError as e:
            if "STICKERSET_INVALID" in str(e):
                store.remove(user_id, s["name"])  # набор удалили в Telegram
                return None
            return s
        out = {**s, "title": st.title, "count": len(st.stickers)}
        try:
            first = st.stickers[0]
            key = first.file_unique_id
            if key not in thumbs:
                buf = io.BytesIO()
                await bot.download(first.thumbnail or first, destination=buf)
                raw = buf.getvalue()
                mime = "image/png" if raw[:4] == b"\x89PNG" else "image/webp"
                thumbs[key] = f"data:{mime};base64," + base64.b64encode(raw).decode()
            out["thumb"] = thumbs[key]
        except Exception:  # без картинки список всё равно полезен
            pass
        return out

    return app
