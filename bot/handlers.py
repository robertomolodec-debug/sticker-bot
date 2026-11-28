"""Команды бота и работа прямо в чате: прислал картинку — получил стикер в наборе."""
import asyncio
import io
import logging
import re
from collections import defaultdict

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from .config import Settings
from .imaging import ImagingError, process
from .stickers import StickerError, Tile, add_to_set, create_set, owns_set
from .store import PrefStore, SetStore

log = logging.getLogger(__name__)
SET_LINK = re.compile(r"t\.me/(?:addemoji|addstickers)/(\w+)")
MAX_PICK = 12
KIND_LABEL ={"custom_emoji": "custom emoji", "regular": "стикеры"}
TOGGLES = {"remove_bg": "Убирать фон", "smart": "Вырезать нейросетью", "outline": "Белая обводка", "improve": "Авто-улучшение"}

HELP = (
    "Я делаю наборы стикеров и custom emoji из картинок.\n\n"
    "Быстро: просто пришли мне картинку. Я уберу фон, добавлю обводку и положу её в твой набор. "
    "Что именно делать и в какой набор класть — в /settings.\n\n"
    "Точнее: открой студию. Там есть сетка из кусочков, склейка, ручные ползунки и превью.\n\n"
    "Если старого набора нет в списке, пришли мне ссылку на него.\n\n"
    "Наборы по доскам: добавь меня администратором в группу, куда пересылаются пины, и напиши там /pins. "
    "Каждая доска станет отдельным набором. Наборы из архива досок на компьютере: /boards.\n\n"
    "Отправлять custom emoji в чаты может только пользователь с Premium, видят их все."
)


def new_title(kind: str, sets: list[dict]) -> str:
    """Название нового набора с номером, чтобы наборы не назывались одинаково."""
    what = "Emoji" if kind == "custom_emoji" else "Stickers"
    return f"{what} {sum(1 for s in sets if s.get('type') == kind) + 1}"


def build_router(settings: Settings, store: SetStore | None = None, prefs: PrefStore | None = None) -> Router:
    store = store or SetStore()
    prefs = prefs or PrefStore()
    router = Router()
    locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)  # картинки одного человека идут по очереди

    def studio_keyboard() -> InlineKeyboardMarkup | None:
        link = settings.studio_link
        if not link:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Открыть студию", web_app=WebAppInfo(url=link))]]
        )

    def settings_view(user_id: int) -> tuple[str, InlineKeyboardMarkup]:
        p = prefs.get(user_id)
        kind = p["kind"]
        current = next((s for s in store.list(user_id) if s["name"] == p["last"].get(kind)), None)
        target = f"«{current['title']}»" if current else "новый набор"
        text = (
            "Что делать с картинкой, присланной в чат:\n\n"
            f"Тип: {KIND_LABEL[kind]}\n"
            + "".join(f"{label}: {'да' if p[key] else 'нет'}\n" for key, label in TOGGLES.items())
            + f"Куда класть: {target}"
        )
        rows = [[InlineKeyboardButton(text=f"Тип: {KIND_LABEL[kind]} (сменить)", callback_data="p:kind")]]
        rows += [
            [InlineKeyboardButton(text=f"{'✅' if p[key] else '⬜'} {label}", callback_data=f"p:{key}")]
            for key, label in TOGGLES.items()
        ]
        rows.append([InlineKeyboardButton(text=f"Куда класть: {target} (выбрать)", callback_data="p:pick")])
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    async def picker_view(bot, user_id: int) -> tuple[str, InlineKeyboardMarkup]:
        """Список наборов текущего типа: в какой класть картинки из чата."""
        p = prefs.get(user_id)
        kind = p["kind"]
        mine = [s for s in store.list(user_id) if s["type"] == kind][:MAX_PICK]

        async def label(s: dict) -> str | None:
            try:
                st = await bot.get_sticker_set(name=s["name"])
            except TelegramAPIError as e:
                if "STICKERSET_INVALID" in str(e):
                    store.remove(user_id, s["name"])  # набор удалили в Telegram
                    return None
                return s["title"]
            return f"{st.title} · {len(st.stickers)} шт."

        labels = await asyncio.gather(*(label(s) for s in mine))
        current = p["last"].get(kind)
        rows = [
            [InlineKeyboardButton(text=("✅ " if s["name"] == current else "") + text, callback_data=f"s:{s['name']}")]
            for s, text in zip(mine, labels) if text
        ]
        rows.append([InlineKeyboardButton(text=("✅ " if not current else "") + "＋ Новый набор", callback_data="s:")])
        rows.append([InlineKeyboardButton(text="← Назад", callback_data="p:back")])
        text = f"В какой набор класть картинки из чата (тип: {KIND_LABEL[kind]})?"
        if len(rows) == 2:
            text += "\n\nНаборов этого типа я пока не знаю. Пришли ссылку на свой набор, и он появится здесь."
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    @router.message(CommandStart())
    @router.message(Command("help"))
    async def start(message: Message):
        kb = studio_keyboard()
        text = HELP if kb else HELP + "\n\nСтудия ещё не подключена: в .env не задан WEBAPP_URL."
        await message.answer(text, reply_markup=kb)

    @router.message(Command("settings"))
    async def show_settings(message: Message):
        text, kb = settings_view(message.from_user.id)
        await message.answer(text, reply_markup=kb)

    @router.callback_query(F.data.startswith("p:"))
    async def change_setting(query: CallbackQuery):
        uid, key = query.from_user.id, query.data[2:]
        p = prefs.get(uid)
        if key == "kind":
            prefs.set(uid, "kind", "regular" if p["kind"] == "custom_emoji" else "custom_emoji")
        elif key in TOGGLES:
            prefs.set(uid, key, not p[key])
        text, kb = await picker_view(query.bot, uid) if key == "pick" else settings_view(uid)
        try:
            await query.message.edit_text(text, reply_markup=kb)
        except TelegramAPIError:
            pass
        await query.answer()

    @router.callback_query(F.data.startswith("s:"))
    async def pick_set(query: CallbackQuery):
        uid, name = query.from_user.id, query.data[2:]
        kind = prefs.get(uid)["kind"]
        if name and not any(s["name"] == name and s["type"] == kind for s in store.list(uid)):
            await query.answer("Этого набора больше нет в списке")
            return
        prefs.set_last(uid, kind, name or None)
        text, kb = settings_view(uid)
        try:
            await query.message.edit_text(text, reply_markup=kb)
        except TelegramAPIError:
            pass
        await query.answer("Следующая картинка откроет новый набор" if not name else "Кладу сюда")

    @router.message(F.text.regexp(SET_LINK).as_("m"))
    async def remember_set(message: Message, m: re.Match):
        """Ссылка на свой набор: запоминаем его, чтобы в него можно было дописывать."""
        name = m.group(1)
        me = await message.bot.me()
        if not owns_set(name, message.from_user.id, me.username):
            await message.answer("Дописывать можно только в наборы, которые я собрал для тебя.")
            return
        try:
            st = await message.bot.get_sticker_set(name=name)
        except TelegramAPIError:
            await message.answer("Не нашёл такой набор: возможно, он удалён.")
            return
        kind = "custom_emoji" if st.sticker_type == "custom_emoji" else "regular"
        store.add(message.from_user.id, name, st.title, kind)
        prefs.set_last(message.from_user.id, kind, name)
        await message.answer(f"Запомнил набор «{st.title}». Теперь картинки типа «{KIND_LABEL[kind]}» кладу в него.")

    @router.message(F.chat.type == "private", F.photo | F.document.mime_type.startswith("image/"))
    async def picture(message: Message):
        """Картинка в чат: обрабатываем по настройкам и кладём в текущий набор."""
        uid, bot = message.from_user.id, message.bot
        source = message.photo[-1] if message.photo else message.document
        if (source.file_size or 0) > 15 * 1024 * 1024:
            await message.reply("Файл слишком большой, пришли картинку до 15 МБ.")
            return
        # Сразу отвечаем, что картинка принята: обработка идёт несколько секунд, и молчание выглядит как поломка.
        try:
            status = await message.reply("⏳ Принял, обрабатываю…" if not locks[uid].locked() else "⏳ Принял, в очереди…")
        except TelegramAPIError:
            status = None
        try:
            await handle(message, source)
        finally:
            if status:
                try:
                    await status.delete()
                except TelegramAPIError:
                    pass

    async def handle(message: Message, source) -> None:
        uid, bot = message.from_user.id, message.bot
        async with locks[uid]:
            p = prefs.get(uid)
            kind = p["kind"]
            try:
                buf = io.BytesIO()
                notes: list[str] = []
                await bot.download(source, destination=buf)
                png, preview = await asyncio.to_thread(
                    process, buf.getvalue(), kind, p["remove_bg"], p["outline"], p["improve"], 10, p["smart"], True, notes
                )
            except ImagingError as e:
                await message.reply(str(e))
                return
            except TelegramAPIError as e:
                await message.reply(f"Не смог скачать картинку: {e.message}")
                return

            async def show(text: str) -> None:
                """Ответ с крупной картинкой результата: в самом эмодзи 100 px мелочей не разглядеть."""
                if "whole" in notes:
                    text += "\n\nОтделить персонажа от фона на этой картинке не получилось, оставил её целиком."
                try:
                    await message.reply_photo(BufferedInputFile(preview, filename="preview.jpg"), caption=text)
                except TelegramAPIError:
                    await message.reply(text)

            me = await bot.me()
            manifest = {"type": kind, "cols": 1, "rows": 1}
            tiles = [Tile(name="01.png", data=png)]
            target = p["last"].get(kind)
            try:
                if target:
                    try:
                        link, title, total = await add_to_set(bot, me.username, uid, target, manifest, tiles)
                        store.add(uid, target, title, kind)
                        await show(f"Добавил в «{title}», теперь в нём {total}: {link}")
                        return
                    except StickerError:
                        pass  # набор полон или другого типа: ниже начнём новый
                    except TelegramAPIError as e:
                        if "STICKERSET_INVALID" not in str(e):
                            raise
                        store.remove(uid, target)  # набор удалили в Telegram
                link, name, title = await create_set(bot, me.username, uid, manifest, tiles, new_title(kind, store.list(uid)))
                store.add(uid, name, title, kind)
                prefs.set_last(uid, kind, name)
                await show(f"Новый набор «{title}»: {link}\nСледующие картинки кладу в него. Настройки: /settings")
            except StickerError as e:
                await message.reply(str(e))
            except TelegramAPIError as e:
                log.warning("Telegram отказал при добавлении картинки для %s: %s", uid, e)
                await message.reply(f"Telegram отказал: {e.message}")

    return router
