"""Создание наборов стикеров и custom emoji из клеток, присланных студией."""
import struct
import time
from dataclasses import dataclass

from aiogram.types import BufferedInputFile, InputSticker

MAX_FILE_BYTES = 512 * 1024
FIRST_BATCH = 50  # createNewStickerSet принимает не больше 50 стикеров
DEFAULT_EMOJI = "🧩"

KINDS = {
    # тип в manifest: (sticker_type в Bot API, сторона в пикселях, лимит набора, ссылка)
    "custom_emoji": ("custom_emoji", 100, 200, "https://t.me/addemoji/"),
    "regular": ("regular", 512, 120, "https://t.me/addstickers/"),
}


class StickerError(Exception):
    pass


@dataclass
class Tile:
    name: str
    data: bytes


def png_size(data: bytes) -> tuple[int, int]:
    """Размер PNG из заголовка IHDR, без Pillow."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise StickerError("Клетка не является PNG")
    return struct.unpack(">II", data[16:24])


def validate(manifest: dict, tiles: list[Tile]) -> tuple[str, bool]:
    """Проверяет манифест и клетки. Возвращает (sticker_type, needs_repainting)."""
    kind = manifest.get("type")
    if kind not in KINDS:
        raise StickerError("Неизвестный тип набора")
    sticker_type, side, limit, _ = KINDS[kind]
    if not tiles:
        raise StickerError("Нет ни одной клетки")
    if len(tiles) > limit:
        raise StickerError(f"Слишком много клеток: {len(tiles)}, в набор влезает {limit}")
    for t in tiles:
        if len(t.data) > MAX_FILE_BYTES:
            raise StickerError(f"{t.name}: файл больше 512 КБ")
        if png_size(t.data) != (side, side):
            raise StickerError(f"{t.name}: нужен размер {side}×{side}")
    repaint = bool(manifest.get("needs_repainting")) and kind == "custom_emoji"
    return sticker_type, repaint


def order_tiles(manifest: dict, tiles: list[Tile]) -> list[Tile]:
    """Ставит клетки в порядке из manifest.order (по рядам, слева направо)."""
    order = [o.get("file") for o in manifest.get("order") or [] if isinstance(o, dict)]
    by_name = {t.name: t for t in tiles}
    if len(order) == len(tiles) and set(order) == set(by_name):
        return [by_name[n] for n in order]
    return tiles


def set_name(user_id: int, bot_username: str, now: float | None = None) -> str:
    """Имя набора: латиница/цифры/подчёркивание, начинается с буквы, кончается на _by_<бот>."""
    stamp = int(time.time() if now is None else now)
    return f"u{user_id}_{stamp}_by_{bot_username}"


def default_title(manifest: dict) -> str:
    what = "Emoji" if manifest.get("type") == "custom_emoji" else "Stickers"
    cols, rows = manifest.get("cols"), manifest.get("rows")
    return f"{what} {cols}×{rows}" if cols and rows and (cols, rows) != (1, 1) else what


def owns_set(name: str, user_id: int, bot_username: str) -> bool:
    """Набор создан этим ботом для этого пользователя (имя вида u<id>_<время>_by_<бот>)."""
    prefix, suffix = f"u{user_id}_", f"_by_{bot_username}"
    middle = name[len(prefix):len(name) - len(suffix)]
    return name.startswith(prefix) and name.endswith(suffix) and middle.isdigit()


def set_link(kind: str, name: str) -> str:
    return KINDS[kind][3] + name


def _sticker(t: Tile) -> InputSticker:
    return InputSticker(sticker=BufferedInputFile(t.data, filename=t.name), format="static", emoji_list=[DEFAULT_EMOJI])


async def add_to_set(bot, bot_username: str, user_id: int, name: str, manifest: dict, tiles: list[Tile]) -> tuple[str, str, int]:
    """Дописывает клетки в уже существующий набор. Возвращает (ссылка, название, сколько стало)."""
    sticker_type, _ = validate(manifest, tiles)
    if not owns_set(name, user_id, bot_username):
        raise StickerError("Это не твой набор")
    tiles = order_tiles(manifest, tiles)
    current = await bot.get_sticker_set(name=name)
    if current.sticker_type != sticker_type:
        raise StickerError("Этот набор другого типа: стикеры и custom emoji нельзя смешивать")
    limit = KINDS[manifest["type"]][2]
    have = len(current.stickers)
    if have + len(tiles) > limit:
        raise StickerError(f"Не влезет: в наборе уже {have}, добавляешь {len(tiles)}, лимит {limit}")
    for t in tiles:
        await bot.add_sticker_to_set(user_id=user_id, name=name, sticker=_sticker(t))
    return set_link(manifest["type"], name), current.title, have + len(tiles)


async def create_set(bot, bot_username: str, user_id: int, manifest: dict, tiles: list[Tile], title: str = "") -> tuple[str, str, str]:
    """Создаёт набор у пользователя. Возвращает (ссылка, имя набора, название)."""
    sticker_type, repaint = validate(manifest, tiles)
    tiles = order_tiles(manifest, tiles)
    name = set_name(user_id, bot_username)
    title = (title.strip() or default_title(manifest))[:64]
    sticker = _sticker

    await bot.create_new_sticker_set(
        user_id=user_id,
        name=name,
        title=title,
        stickers=[sticker(t) for t in tiles[:FIRST_BATCH]],
        sticker_type=sticker_type,
        needs_repainting=repaint or None,
    )
    for t in tiles[FIRST_BATCH:]:
        await bot.add_sticker_to_set(user_id=user_id, name=name, sticker=sticker(t))
    return set_link(manifest["type"], name), name, title
