"""Команды бота."""
from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from .config import Settings

HELP = (
    "Я делаю наборы стикеров и custom emoji из картинок.\n\n"
    "Открой студию, загрузи картинку, выбери сетку и нажми «→ в бота»: "
    "я соберу набор и пришлю ссылку.\n\n"
    "Отправлять custom emoji в чаты может только пользователь с Premium, видят их все."
)


def build_router(settings: Settings) -> Router:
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

    return router
