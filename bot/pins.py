"""Наборы по доскам: бот сидит в группе, куда пересылаются пины, и сам раскладывает их по наборам.

Каждая доска — свой набор (а когда он заполнится — следующий: «Доска 2», «Доска 3»…).
Доску узнаём по порядку: хэштег или строка «Доска: …» в подписи, название темы форума, название группы.
Набор принадлежит тому, кто включил режим командой /pins в группе.
"""
import asyncio
import io
import json
import logging
import re
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from .imaging import ImagingError, process
from .stickers import KINDS, StickerError, Tile, add_to_set, create_set, set_link
from .store import PrefStore, SetStore

log = logging.getLogger(__name__)
GROUPS = {"group", "supergroup"}
TAG = re.compile(r"#(\w+)")
BOARD_LINE = re.compile(r"^\s*(?:доска|board)\s*[:—-]\s*(.+)$", re.IGNORECASE | re.MULTILINE)
KIND_WORDS = {"emoji": "custom_emoji", "эмодзи": "custom_emoji", "stickers": "regular", "стикеры": "regular"}
KIND_LABEL = {"custom_emoji": "custom emoji", "regular": "стикеры"}

HOWTO = (
    "Готово: картинки из этой группы раскладываю по наборам ({kind}), по одному набору на доску.\n\n"
    "Как я узнаю доску:\n"
    "1. хэштег или строка «Доска: название» в подписи к картинке;\n"
    "2. иначе — название темы, если в группе включены темы;\n"
    "3. иначе — название группы.\n\n"
    "Чтобы я видел картинки, сделай меня администратором группы. "
    "Про каждую картинку не пишу, сообщаю только о новом наборе. "
    "Список наборов: /pins list. Выключить: /pins off."
)


class BoardStore:
    """Какая группа чьи наборы собирает и какой набор у какой доски. JSON-файл; без пути — только в памяти."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self.data: dict[str, dict] = {}
        if self.path and self.path.exists():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.data = {}

    def save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self.path)

    def group(self, chat_id: int) -> dict | None:
        return self.data.get(str(chat_id))

    def bind(self, chat_id: int, owner: int, kind: str) -> dict:
        g = self.data.setdefault(str(chat_id), {"topics": {}, "boards": {}})
        g.update(owner=owner, kind=kind, on=True)
        self.save()
        return g


def board_key(title: str) -> str:
    return " ".join(title.lower().split())


def board_from_caption(text: str | None) -> str | None:
    if not text:
        return None
    m = BOARD_LINE.search(text)
    if m:
        return m.group(1).strip()[:48] or None
    m = TAG.search(text)
    return m.group(1).replace("_", " ").strip()[:48] if m else None


def part_title(board: str, part: int) -> str:
    return board if part <= 1 else f"{board} {part}"


def build_pins_router(sets: SetStore, prefs: PrefStore, boards: BoardStore) -> Router:
    router = Router()
    locks: dict[int, asyncio.Lock] = {}
    albums: dict[str, str] = {}  # подпись стоит только у первой картинки альбома

    def topic_name(message: Message, g: dict) -> str | None:
        if not message.is_topic_message or not message.message_thread_id:
            return None
        tid = str(message.message_thread_id)
        created = getattr(message.reply_to_message, "forum_topic_created", None)
        if created and tid not in g["topics"]:
            g["topics"][tid] = created.name
            boards.save()
        return g["topics"].get(tid)

    def board_of(message: Message, g: dict) -> str:
        board = board_from_caption(message.caption)
        gid = message.media_group_id
        if gid:
            if board:
                if len(albums) > 500:
                    albums.clear()
                albums[gid] = board
            board = board or albums.get(gid)
        return board or topic_name(message, g) or (message.chat.title or "Pins")[:48]

    @router.message(F.chat.type.in_(GROUPS), Command("pins"))
    async def pins(message: Message, command: CommandObject):
        arg = (command.args or "").strip().lower()
        g = boards.group(message.chat.id)
        uid = message.from_user.id
        if g and g.get("on") and g["owner"] != uid:
            await message.reply("Этот режим здесь уже включил другой человек, менять его может только он.")
            return
        if arg == "off":
            if g:
                g["on"] = False
                boards.save()
            await message.reply("Выключил: картинки из этой группы больше не трогаю. Наборы остались.")
        elif arg == "list":
            rows = [f"«{part_title(b['title'], b['part'])}»: {set_link(g['kind'], b['set'])}" for b in (g or {}).get("boards", {}).values()]
            await message.reply("\n".join(rows) if rows else "Наборов из этой группы пока нет.")
        elif arg and arg not in KIND_WORDS:
            await message.reply("Не понял. Варианты: /pins, /pins emoji, /pins stickers, /pins list, /pins off.")
        else:
            kind = KIND_WORDS.get(arg) or (g or {}).get("kind") or "custom_emoji"
            boards.bind(message.chat.id, uid, kind)
            await message.reply(HOWTO.format(kind=KIND_LABEL[kind]))

    @router.message(F.chat.type.in_(GROUPS), F.forum_topic_created | F.forum_topic_edited)
    async def topic_renamed(message: Message):
        g = boards.group(message.chat.id)
        name = getattr(message.forum_topic_created or message.forum_topic_edited, "name", None)
        if g and name and message.message_thread_id:
            g["topics"][str(message.message_thread_id)] = name
            boards.save()

    @router.message(F.chat.type.in_(GROUPS), F.photo | F.document.mime_type.startswith("image/"))
    async def pin(message: Message):
        g = boards.group(message.chat.id)
        if not g or not g.get("on"):
            return
        source = message.photo[-1] if message.photo else message.document
        if (source.file_size or 0) > 15 * 1024 * 1024:
            return
        board = board_of(message, g)  # до очереди: подпись альбома должна запомниться сразу
        async with locks.setdefault(message.chat.id, asyncio.Lock()):
            try:
                await place(message, source, g, board)
            except (TelegramAPIError, StickerError) as e:
                log.warning("Пин из группы %s не добавлен (доска %s): %s", message.chat.id, board, e)
                if not g.get("warned"):  # об отказе говорим один раз, а не под каждой картинкой
                    g["warned"] = True
                    boards.save()
                    await message.reply(
                        f"Не смог добавить картинку в набор: {getattr(e, 'message', e)}\n"
                        "Если набора ещё нет — владельцу нужно один раз написать мне в личку /start."
                    )

    async def retrying(call):
        """Telegram ограничивает частоту: при отказе «подожди N секунд» ждём и повторяем."""
        for _ in range(4):
            try:
                return await call()
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
        return await call()

    async def place(message: Message, source, g: dict, board: str) -> None:
        bot, owner, kind = message.bot, g["owner"], g["kind"]
        p = prefs.get(owner)
        buf = io.BytesIO()
        await bot.download(source, destination=buf)
        try:
            png = await asyncio.to_thread(process, buf.getvalue(), kind, p["remove_bg"], p["outline"], p["improve"], 10, p["smart"])
        except ImagingError as e:
            log.info("Пин пропущен: %s", e)
            return
        me = await bot.me()
        manifest = {"type": kind, "cols": 1, "rows": 1}
        tiles = [Tile(name="01.png", data=png)]
        key = board_key(board)
        entry = g["boards"].get(key)
        if entry:
            try:
                await retrying(lambda: add_to_set(bot, me.username, owner, entry["set"], manifest, tiles))
                g.pop("warned", None)
                return
            except StickerError:
                pass  # набор заполнен: ниже начнём следующую часть
            except TelegramAPIError as e:
                if "STICKERSET_INVALID" not in str(e) and "STICKERS_TOO_MUCH" not in str(e):
                    raise
        part = entry["part"] + 1 if entry else 1
        title = part_title(entry["title"] if entry else board, part)
        link, name, title = await retrying(lambda: create_set(bot, me.username, owner, manifest, tiles, title))
        g["boards"][key] = {"title": entry["title"] if entry else board, "set": name, "part": part}
        g.pop("warned", None)
        boards.save()
        sets.add(owner, name, title, kind)
        await message.reply(f"Новый набор «{title}» ({KIND_LABEL[kind]}, лимит {KINDS[kind][2]}): {link}")

    return router
