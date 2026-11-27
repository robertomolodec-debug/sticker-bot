"""Команды бота."""
import re

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from .config import Settings
from .stickers import owns_set
from .store import SetStore

SET_LINK = re.compile(r"t\.me/(?:addemoji|addstickers)/(\w+)")

HELP = (
    "Я делаю наборы стикеров и custom emoji из картинок.\n\n"
    "Открой студию, загрузи картинку, выбери сетку и нажми «→ в бота»: "
    "я соберу набор и пришлю ссылку.\n\n"
    "В студии можно выбрать, куда отправить: в новый набор или в один из уже собранных. "
    "Если старого набора нет в списке, пришли мне ссылку на него.\n\n"
    "Отправлять custom emoji в чаты может только пользователь с Premium, видят их все."
)


def build_router(settings: Settings, store: SetStore | None = None) -> Router:
    store = store or SetStore()
    router = Router()

    def studio_keyboard() -> InlineKeyboardMarkup | None:
        link = settings.studio_link
        if not link:
            return None
        return InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Открыть студию", web_app=WebAppInfo(url=link))]]
        )

    @router.message(CommandStart())
    @router.message(Command("help"))
    async def start(message: Message):
        kb = studio_keyboard()
        text = HELP if kb else HELP + "\n\nСтудия ещё не подключена: в .env не задан WEBAPP_URL."
        await message.answer(text, reply_markup=kb)

    @router.message(F.text.regexp(SET_LINK).as_("m"))
    async def remember_set(message: Message, m: re.Match):
        """Ссылка на свой набор: запоминаем его, чтобы в студии можно было в него дописывать."""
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
        await message.answer(f"Запомнил набор «{st.title}». Открой студию заново — он появится в списке «Куда отправить».")

    return router
