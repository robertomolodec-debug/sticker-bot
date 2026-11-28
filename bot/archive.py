"""Наборы из архива Pinterest на этом компьютере: бот сам берёт пины доски с диска и собирает из них наборы.

Источник — соседний проект pinsort: список досок в channel/boards.json, привязка пина к доске
в channel/state.db, картинки в images/<pin_id>.jpg. Оттуда только читаем.
Что уже сделано, помним в data/archive.json, поэтому после остановки работа продолжается с того же места.
"""
import asyncio
import json
import logging
import sqlite3
from pathlib import Path

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from .imaging import ImagingError, process
from .pins import KIND_LABEL, part_title
from .stickers import FIRST_BATCH, KINDS, StickerError, Tile, add_to_set, create_set, set_link
from .store import PrefStore, SetStore

log = logging.getLogger(__name__)
TOP = 20


class Archive:
    def __init__(self, root: str | Path, state_path: str | Path | None = None):
        self.root = Path(root)
        self.state_path = Path(state_path) if state_path else None
        self.state: dict[str, dict] = {}
        if self.state_path and self.state_path.exists():
            try:
                self.state = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self.state = {}

    def save(self) -> None:
        if self.state_path:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.state_path)

    def boards(self) -> list[dict]:
        """Доски из архива, большие первыми. Файл читаем каждый раз: соседний проект его меняет."""
        try:
            rows = json.loads((self.root / "channel" / "boards.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return sorted((b for b in rows if b.get("pins")), key=lambda b: -b["pins"])

    def find(self, query: str) -> list[dict]:
        """Доски по названию: точное совпадение, иначе все, где название содержит запрос."""
        def key(s: str) -> str:
            return " ".join(s.lower().replace('"', "").split())

        q = key(query)
        rows = self.boards()
        return [b for b in rows if key(b["name"]) == q] or [b for b in rows if q and q in key(b["name"])]

    def pins(self, board_id: str) -> list[str]:
        """Пины доски, у которых картинка есть на диске; повторы, найденные автопостером, не берём."""
        db = sqlite3.connect(f"file:{(self.root / 'channel' / 'state.db').as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            rows = db.execute("SELECT pin_id FROM pins WHERE board_id=? AND status!='dup' ORDER BY created", (board_id,)).fetchall()
        finally:
            db.close()
        return [r[0] for r in rows if self.image(r[0]).exists()]

    def image(self, pin_id: str) -> Path:
        return self.root / "images" / f"{pin_id}.jpg"

    def left(self, board: dict) -> int:
        done = len(self.state.get(board["id"], {}).get("done", []))
        return max(board["pins"] - done, 0)


async def _retrying(call, stop: asyncio.Event):
    """Telegram ограничивает частоту: когда просит подождать, ждём столько, сколько сказал."""
    while True:
        try:
            return await call()
        except TelegramRetryAfter as e:
            log.info("Telegram просит подождать %s с", e.retry_after)
            try:
                await asyncio.wait_for(stop.wait(), e.retry_after + 1)
                raise
            except asyncio.TimeoutError:
                pass


async def build_board(bot, archive: Archive, sets: SetStore, prefs: PrefStore, owner: int, board: dict, report, stop: asyncio.Event) -> int:
    """Собирает наборы из одной доски. Возвращает, сколько картинок добавлено за этот запуск."""
    p = prefs.get(owner)
    entry = archive.state.setdefault(board["id"], {"title": board["name"], "kind": p["kind"], "set": None, "part": 0, "count": 0, "done": []})
    kind = entry["kind"]
    limit = KINDS[kind][2]
    manifest = {"type": kind, "cols": 1, "rows": 1}
    me = await bot.me()
    done = set(entry["done"])
    batch: list[tuple[str, Tile]] = []
    added = 0

    async def flush() -> None:
        nonlocal added
        while batch:
            if entry["set"] and entry["count"] < limit:
                pin, tile = batch[0]
                try:
                    await _retrying(lambda: add_to_set(bot, me.username, owner, entry["set"], manifest, [tile]), stop)
                except StickerError:
                    entry["count"] = limit  # набор заполнен: дальше откроем следующую часть
                    continue
                except TelegramAPIError as e:
                    if isinstance(e, TelegramRetryAfter) or ("STICKERSET_INVALID" not in str(e) and "STICKERS_TOO_MUCH" not in str(e)):
                        raise
                    entry["set"] = None
                    continue
                took = 1
                entry["count"] += 1
            else:
                took = min(len(batch), FIRST_BATCH, limit)
                title = part_title(entry["title"], entry["part"] + 1)
                link, name, title = await _retrying(
                    lambda: create_set(bot, me.username, owner, manifest, [t for _, t in batch[:took]], title), stop
                )
                entry.update(set=name, part=entry["part"] + 1, count=took)
                sets.add(owner, name, title, kind)
                await report(f"Новый набор «{title}» ({KIND_LABEL[kind]}): {link}")
                await asyncio.sleep(1.1)  # имя набора строится из секунды: два набора в одну секунду столкнулись бы
            entry["done"] += [pin for pin, _ in batch[:took]]
            del batch[:took]
            added += took
            archive.save()

    for pin in archive.pins(board["id"]):
        if stop.is_set():
            break
        if pin in done:
            continue
        try:
            data = await asyncio.to_thread(archive.image(pin).read_bytes)
            png = await asyncio.to_thread(process, data, kind, p["remove_bg"], p["outline"], p["improve"], 10, p["smart"])
        except (ImagingError, OSError) as e:
            log.info("Пин %s пропущен: %s", pin, e)
            entry["done"].append(pin)
            continue
        batch.append((pin, Tile(name=f"{pin}.png", data=png)))
        if len(batch) >= FIRST_BATCH:
            await flush()
    await flush()
    archive.save()
    return added


def build_archive_router(archive: Archive | None, owner: int, sets: SetStore, prefs: PrefStore) -> Router:
    router = Router()
    queue: list[dict] = []
    stop = asyncio.Event()
    state: dict = {"task": None, "now": None}

    async def worker(bot) -> None:
        async def report(text: str) -> None:
            try:
                await bot.send_message(owner, text)
            except TelegramAPIError:
                pass

        try:
            while queue and not stop.is_set():
                board = state["now"] = queue.pop(0)
                try:
                    added = await build_board(bot, archive, sets, prefs, owner, board, report, stop)
                except (TelegramAPIError, StickerError, sqlite3.Error) as e:
                    log.warning("Доска %s остановлена: %s", board["name"], e)
                    await report(
                        f"Доска «{board['name']}» остановилась: {getattr(e, 'message', e)}\n"
                        "Сделанное сохранено, повтори команду позже — продолжу с того же места."
                    )
                    continue
                if not stop.is_set():
                    entry = archive.state[board["id"]]
                    await report(f"Доска «{board['name']}» готова: добавил {added}, наборов {entry['part']}.")
            if stop.is_set():
                queue.clear()
                await report("Остановил. Сделанное сохранено, продолжить: /boards и название доски.")
            elif state["now"]:
                await report("Очередь досок закончилась.")
        finally:
            state["task"] = state["now"] = None

    def overview() -> str:
        rows = archive.boards()
        lines = [f"В архиве {len(rows)} досок, {sum(b['pins'] for b in rows)} пинов. Самые большие:"]
        for b in rows[:TOP]:
            part = archive.state.get(b["id"], {}).get("part", 0)
            lines.append(f"• {b['name']} — {b['pins']}" + (f" (наборов: {part}, осталось {archive.left(b)})" if part else ""))
        if state["now"]:
            lines.append(f"\nСейчас собираю «{state['now']['name']}», в очереди ещё {len(queue)}.")
        lines.append(
            "\nСобрать наборы: /boards fnaf (можно несколько через запятую) или /boards all — все доски подряд. "
            "Остановить: /boards stop. Тип наборов и обработка берутся из /settings."
        )
        return "\n".join(lines)

    @router.message(F.chat.type == "private", Command("boards"))
    async def boards_cmd(message: Message, command: CommandObject):
        if not archive or message.from_user.id != owner or not archive.boards():
            await message.answer("Архив пинов к этому боту не подключён.")
            return
        arg = (command.args or "").strip()
        if not arg:
            await message.answer(overview())
            return
        if arg.lower() == "stop":
            if state["task"]:
                stop.set()
                await message.answer("Останавливаю после текущей картинки.")
            else:
                await message.answer("Сейчас ничего не собираю.")
            return
        if arg.lower() == "all":
            # Доски, закрытые для автопостера (post: false), подряд не берём — только по названию.
            chosen = [b for b in archive.boards() if b.get("post", True) and archive.left(b)]
        else:
            chosen, unknown = [], []
            for name in filter(None, (n.strip() for n in arg.split(","))):
                found = archive.find(name)
                if len(found) == 1:
                    chosen += found
                elif found:
                    unknown.append(f"«{name}» — подходит несколько: " + ", ".join(b["name"] for b in found[:8]))
                else:
                    unknown.append(f"«{name}» — такой доски в архиве нет")
            if unknown:
                await message.answer("Не начал:\n" + "\n".join(unknown))
                return
        waiting = {b["id"] for b in queue} | ({state["now"]["id"]} if state["now"] else set())
        chosen = [b for b in chosen if b["id"] not in waiting]
        if not chosen:
            await message.answer("Эти доски уже в работе или в них нечего добавлять.")
            return
        queue.extend(chosen)
        kind = prefs.get(owner)["kind"]
        total = sum(archive.left(b) for b in chosen)
        await message.answer(
            f"Взял в работу досок: {len(chosen)}, пинов: {total} ({KIND_LABEL[kind]}, до {KINDS[kind][2]} в наборе). "
            "О каждом новом наборе напишу сюда. Остановить: /boards stop."
        )
        if not state["task"]:
            stop.clear()
            state["task"] = asyncio.create_task(worker(message.bot))

    return router
