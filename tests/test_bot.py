import hashlib
import hmac
import json
import struct
import time
import zlib
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from bot.api import create_app
from bot.auth import AuthError, verify_init_data
from bot.config import Settings
from bot.stickers import StickerError, Tile, order_tiles, png_size, set_name, validate
from bot.store import SetStore

TOKEN = "123456:TEST-TOKEN-not-real"
USER_ID = 4242


def make_init_data(token=TOKEN, auth_date=None, user_id=USER_ID):
    pairs = {
        "auth_date": str(int(auth_date if auth_date is not None else time.time())),
        "query_id": "AAE",
        "user": json.dumps({"id": user_id, "first_name": "T"}, separators=(",", ":")),
    }
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def make_png(w, h):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    raw = b"".join(b"\x00" + b"\x00\x00\x00\x00" * w for _ in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


class FakeBot:
    def __init__(self):
        self.created = None
        self.added = []
        self.messages = []

    async def create_new_sticker_set(self, **kw):
        self.created = kw

    async def add_sticker_to_set(self, **kw):
        self.added.append(kw)

    async def send_message(self, chat_id, text):
        self.messages.append((chat_id, text))

    async def get_sticker_set(self, name):
        from types import SimpleNamespace
        return SimpleNamespace(title="Old set", sticker_type=self.existing_type, stickers=[None] * self.existing_count)

    existing_type = "custom_emoji"
    existing_count = 3


# ---------- auth ----------

def test_init_data_ok():
    assert verify_init_data(TOKEN, make_init_data()).id == USER_ID


def test_init_data_wrong_token():
    with pytest.raises(AuthError):
        verify_init_data(TOKEN, make_init_data(token="999:OTHER"))


def test_init_data_tampered_user():
    forged = make_init_data().replace("4242", "1111")
    with pytest.raises(AuthError):
        verify_init_data(TOKEN, forged)


def test_init_data_expired_and_empty():
    with pytest.raises(AuthError):
        verify_init_data(TOKEN, make_init_data(auth_date=time.time() - 2 * 86400))
    with pytest.raises(AuthError):
        verify_init_data(TOKEN, "")


# ---------- stickers ----------

def test_png_size():
    assert png_size(make_png(100, 100)) == (100, 100)
    with pytest.raises(StickerError):
        png_size(b"GIF89a" + b"\x00" * 40)


def test_validate():
    emoji = {"type": "custom_emoji", "needs_repainting": True}
    assert validate(emoji, [Tile("a.png", make_png(100, 100))]) == ("custom_emoji", True)
    assert validate({"type": "regular", "needs_repainting": True}, [Tile("a.png", make_png(512, 512))]) == ("regular", False)
    with pytest.raises(StickerError):
        validate(emoji, [Tile("a.png", make_png(512, 512))])  # не тот размер
    with pytest.raises(StickerError):
        validate({"type": "regular"}, [Tile("a.png", make_png(512, 512))] * 121)  # сверх лимита
    with pytest.raises(StickerError):
        validate({"type": "video"}, [Tile("a.png", make_png(100, 100))])


def test_order_and_name():
    tiles = [Tile("02.png", b"b"), Tile("01.png", b"a")]
    man = {"order": [{"file": "01.png"}, {"file": "02.png"}]}
    assert [t.name for t in order_tiles(man, tiles)] == ["01.png", "02.png"]
    assert order_tiles({"order": [{"file": "zz.png"}]}, tiles) == tiles
    name = set_name(77, "my_bot", now=1000)
    assert name == "u77_1000_by_my_bot" and name[0].isalpha() and len(name) <= 64


# ---------- api ----------

def client(bot):
    return TestClient(create_app(bot, "my_bot", Settings(bot_token=TOKEN, webapp_url="https://x.github.io/app/")))


def post(c, n=6, init=None, side=100, kind="custom_emoji", **extra):
    names = [f"{i + 1:02d}.png" for i in range(n)]
    manifest = {"type": kind, "needs_repainting": False, "cols": 3, "rows": 2, "order": [{"file": x} for x in names]}
    return c.post(
        "/api/stickers/upload",
        data={"init_data": make_init_data() if init is None else init, "manifest": json.dumps(manifest), "settings": "{}", **extra},
        files=[("tiles", (x, make_png(side, side), "image/png")) for x in names],
    )


def test_upload_creates_set():
    bot = FakeBot()
    r = post(client(bot))
    assert r.status_code == 200, r.text
    assert r.json()["link"].startswith("https://t.me/addemoji/u4242_")
    assert bot.created["user_id"] == USER_ID
    assert bot.created["sticker_type"] == "custom_emoji"
    assert bot.created["name"].endswith("_by_my_bot")
    assert bot.created["title"] == "Emoji 3×2"
    assert len(bot.created["stickers"]) == 6
    assert bot.messages and bot.messages[0][0] == USER_ID


def test_upload_batches_over_50():
    bot = FakeBot()
    assert post(client(bot), n=64).status_code == 200
    assert len(bot.created["stickers"]) == 50 and len(bot.added) == 14


def test_upload_rejects_bad_auth_and_bad_size():
    bot = FakeBot()
    assert post(client(bot), init="").status_code == 401
    assert post(client(bot), init=make_init_data(token="999:OTHER")).status_code == 401
    assert post(client(bot), side=64).status_code == 400
    assert bot.created is None


def test_sets_are_listed_and_extended():
    bot = FakeBot()
    c = client(bot)
    assert post(c, title="Мои").status_code == 200
    sets = c.post("/api/stickers/sets", data={"init_data": make_init_data()}).json()["sets"]
    assert bot.created["title"] == "Мои"
    assert len(sets) == 1 and sets[0]["type"] == "custom_emoji" and sets[0]["count"] == 3
    assert c.post("/api/stickers/sets", data={"init_data": ""}).status_code == 401

    name = sets[0]["name"]
    r = post(c, n=2, set_name=name)
    assert r.status_code == 200, r.text
    assert len(bot.added) == 2 and all(a["name"] == name for a in bot.added)
    assert "теперь в нём 5" in bot.messages[-1][1]


def test_add_to_set_refusals():
    bot = FakeBot()
    c = client(bot)
    assert post(c, n=1, set_name="u1111_1000_by_my_bot").status_code == 400  # чужой набор
    assert post(c, n=1, set_name="somebody_else_pack").status_code == 400
    mine = f"u{USER_ID}_1000_by_my_bot"
    assert post(c, n=1, side=512, kind="regular", set_name=mine).status_code == 400  # другой тип
    bot.existing_count = 199
    assert post(c, n=2, set_name=mine).status_code == 400  # не влезет
    assert bot.added == [] and bot.created is None


def test_store_persists(tmp_path):
    path = tmp_path / "data" / "sets.json"
    SetStore(path).add(1, "u1_5_by_b", "A", "regular")
    s = SetStore(path)
    s.add(1, "u1_6_by_b", "B", "custom_emoji", True)
    assert [x["name"] for x in SetStore(path).list(1)] == ["u1_6_by_b", "u1_5_by_b"]
    s.remove(1, "u1_5_by_b")
    assert [x["title"] for x in SetStore(path).list(1)] == ["B"] and SetStore(path).list(2) == []


def test_last_set_is_remembered_and_titles_are_numbered():
    bot = FakeBot()
    c = client(bot)
    names = ["01.png"]
    one = {"type": "custom_emoji", "cols": 1, "rows": 1, "order": [{"file": "01.png"}]}
    send = lambda: c.post(  # noqa: E731
        "/api/stickers/upload",
        data={"init_data": make_init_data(), "manifest": json.dumps(one), "settings": "{}"},
        files=[("tiles", (n, make_png(100, 100), "image/png")) for n in names],
    )
    assert send().status_code == 200 and bot.created["title"] == "Emoji 1"
    assert send().status_code == 200 and bot.created["title"] == "Emoji 2"
    r = c.post("/api/stickers/sets", data={"init_data": make_init_data()}).json()
    assert r["last"]["custom_emoji"] == bot.created["name"]
    assert r["sets"][0]["count"] == 3 and r["sets"][0]["title"] == "Old set"  # из Telegram, не из памяти


def test_imaging_cuts_background_and_keeps_subject():
    from io import BytesIO

    from PIL import Image, ImageDraw

    from bot.imaging import process

    src = Image.new("RGB", (600, 400), "white")
    d = ImageDraw.Draw(src)
    d.ellipse((20, 100, 560, 300), fill=(225, 228, 235), outline="black", width=3)  # светлое внутри контура
    d.rectangle((592, 0, 599, 399), fill=(150, 150, 150))  # обрывок рамки у правого края: должен исчезнуть
    buf = BytesIO()
    src.save(buf, "JPEG", quality=80)

    for kind, side in (("custom_emoji", 100), ("regular", 512)):
        out = Image.open(BytesIO(process(buf.getvalue(), kind, smart=False))).convert("RGBA")
        assert out.size == (side, side)
        assert out.getpixel((1, 1))[3] == 0 and out.getpixel((side // 2, 2))[3] == 0  # фон убран
        r, g, b, a = out.getpixel((side // 2, side // 2))
        assert a == 255 and min(r, g, b) > 200  # светлая заливка осталась
        box = out.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox()
        assert box[0] >= 1 and box[2] <= side - 1  # рисунок с обводкой не упирается в края
        # фон вырезан по форме овала: углы его рамки прозрачные, а не белый прямоугольник
        assert out.getpixel((box[0] + 2, box[1] + 2))[3] == 0 and out.getpixel((box[2] - 3, box[3] - 3))[3] == 0
        assert (box[3] - box[1]) < side * 0.6  # овал шире, чем выше: белых полей сверху и снизу нет

    plain = Image.open(BytesIO(process(buf.getvalue(), "regular", remove_bg=False, outline=False))).convert("RGBA")
    assert plain.getpixel((256, 256))[3] == 255 and plain.getpixel((5, 256))[3] == 255  # фон на месте


def test_prefs_persist(tmp_path):
    from bot.store import PrefStore

    path = tmp_path / "prefs.json"
    p = PrefStore(path)
    assert p.get(1)["remove_bg"] is True and p.get(1)["kind"] == "custom_emoji"
    p.set(1, "outline", False)
    p.set_last(1, "regular", "u1_5_by_b")
    again = PrefStore(path).get(1)
    assert again["outline"] is False and again["last"] == {"regular": "u1_5_by_b"}
    p.set_last(1, "regular", None)
    assert PrefStore(path).get(1)["last"] == {}


def test_chat_settings_let_you_pick_a_set():
    import asyncio
    from types import SimpleNamespace

    from bot.handlers import build_router
    from bot.store import PrefStore

    store, prefs = SetStore(), PrefStore()
    store.add(USER_ID, "u4242_1_by_my_bot", "A", "custom_emoji")
    store.add(USER_ID, "u4242_2_by_my_bot", "B", "regular")
    router = build_router(Settings(bot_token=TOKEN, webapp_url="https://x.github.io/app/"), store, prefs)
    handlers = {h.callback.__name__: h.callback for h in router.callback_query.handlers}

    class Query:
        def __init__(self, data):
            self.data, self.from_user, self.bot, self.answers = data, SimpleNamespace(id=USER_ID), FakeBot(), []
            self.message = SimpleNamespace(edit_text=self.edit)

        async def edit(self, text, reply_markup=None):
            self.text, self.buttons = text, [b for row in reply_markup.inline_keyboard for b in row]

        async def answer(self, text=None):
            self.answers.append(text)

    q = Query("p:pick")
    asyncio.run(handlers["change_setting"](q))
    data = [b.callback_data for b in q.buttons]
    assert data == ["s:u4242_1_by_my_bot", "s:", "p:back"]  # только наборы текущего типа
    assert q.buttons[0].text == "Old set · 3 шт."

    asyncio.run(handlers["pick_set"](Query("s:u4242_1_by_my_bot")))
    assert prefs.get(USER_ID)["last"] == {"custom_emoji": "u4242_1_by_my_bot"}
    asyncio.run(handlers["pick_set"](Query("s:u4242_2_by_my_bot")))  # набор другого типа не выбрать
    assert prefs.get(USER_ID)["last"] == {"custom_emoji": "u4242_1_by_my_bot"}
    asyncio.run(handlers["pick_set"](Query("s:")))
    assert prefs.get(USER_ID)["last"] == {}


def test_pins_from_a_group_go_to_one_set_per_board(tmp_path):
    import asyncio
    import io
    from types import SimpleNamespace

    from PIL import Image

    from bot.pins import BoardStore, board_from_caption, build_pins_router
    from bot.store import PrefStore

    assert board_from_caption("красиво #bakugan_art") == "bakugan art"
    assert board_from_caption("Доска: FNAF\nописание") == "FNAF"
    assert board_from_caption("просто текст") is None

    buf = io.BytesIO()
    art = Image.new("RGB", (120, 120), (255, 255, 255))
    art.paste((200, 30, 30), (30, 30, 90, 90))
    art.save(buf, "PNG")
    picture = buf.getvalue()

    class Bot(FakeBot):
        def __init__(self):
            super().__init__()
            self.sets = {}

        async def me(self):
            return SimpleNamespace(username="my_bot")

        async def download(self, source, destination):
            destination.write(picture)

        async def create_new_sticker_set(self, **kw):
            self.sets[kw["name"]] = {"title": kw["title"], "n": len(kw["stickers"])}

        async def add_sticker_to_set(self, **kw):
            self.sets[kw["name"]]["n"] += 1

        async def get_sticker_set(self, name):
            return SimpleNamespace(title=self.sets[name]["title"], sticker_type="custom_emoji", stickers=[None] * self.sets[name]["n"])

    bot, sets, prefs = Bot(), SetStore(), PrefStore()
    prefs.set(USER_ID, "smart", False)
    path = tmp_path / "boards.json"
    router = build_pins_router(sets, prefs, BoardStore(path))
    handlers = {h.callback.__name__: h.callback for h in router.message.handlers}
    replies = []

    def message(caption=None, user=USER_ID, **extra):
        async def reply(text):
            replies.append(text)
        base = dict(
            chat=SimpleNamespace(id=-100, title="Пины", type="supergroup"), from_user=SimpleNamespace(id=user), bot=bot,
            caption=caption, media_group_id=None, is_topic_message=False, message_thread_id=None, reply_to_message=None,
            photo=[SimpleNamespace(file_size=1000)], document=None, reply=reply,
        )
        return SimpleNamespace(**{**base, **extra})

    asyncio.run(handlers["pin"](message("#fnaf")))
    assert not bot.sets  # режим не включён: картинки в группе не трогаем

    asyncio.run(handlers["pins"](message(), SimpleNamespace(args=None)))
    asyncio.run(handlers["pins"](message(user=7), SimpleNamespace(args="off")))
    assert "другой человек" in replies[-1]

    import bot.stickers as stickers
    clock = iter(range(1000, 2000))
    stickers.time.time, real = (lambda: next(clock)), stickers.time.time
    try:
        asyncio.run(handlers["pin"](message("#fnaf")))
        asyncio.run(handlers["pin"](message("Доска: Fnaf")))  # та же доска, другой регистр
        asyncio.run(handlers["pin"](message("#bakugan", media_group_id="g1")))
        asyncio.run(handlers["pin"](message(media_group_id="g1")))  # вторая картинка альбома без подписи
        asyncio.run(handlers["pin"](message()))  # без подписи и темы: по названию группы
        topic = dict(is_topic_message=True, message_thread_id=5,
                     reply_to_message=SimpleNamespace(forum_topic_created=SimpleNamespace(name="Арты")))
        asyncio.run(handlers["pin"](message(**topic)))
    finally:
        stickers.time.time = real

    assert sorted((s["title"], s["n"]) for s in bot.sets.values()) == [("bakugan", 2), ("fnaf", 2), ("Арты", 1), ("Пины", 1)]
    assert sum("Новый набор" in r for r in replies) == 4  # про добавление в готовый набор молчим
    assert len(sets.list(USER_ID)) == 4
    assert set(BoardStore(path).group(-100)["boards"]) == {"fnaf", "bakugan", "пины", "арты"}

    full = next(name for name, s in bot.sets.items() if s["title"] == "fnaf")
    bot.sets[full]["n"] = 200  # набор заполнен: следующая картинка открывает вторую часть
    stickers.time.time = lambda: 5000
    try:
        asyncio.run(handlers["pin"](message("#fnaf")))
    finally:
        stickers.time.time = real
    assert any(s["title"] == "fnaf 2" for s in bot.sets.values())


def test_cors_only_for_studio_origin():
    c = client(FakeBot())
    pre = {"Access-Control-Request-Method": "POST"}
    ok = c.options("/api/stickers/upload", headers={"Origin": "https://x.github.io", **pre})
    bad = c.options("/api/stickers/upload", headers={"Origin": "https://evil.example", **pre})
    assert ok.headers.get("access-control-allow-origin") == "https://x.github.io"
    assert "access-control-allow-origin" not in bad.headers


def test_boards_from_the_archive_become_sets(tmp_path):
    import asyncio
    import sqlite3
    from types import SimpleNamespace

    from PIL import Image

    import bot.stickers as stickers
    from bot.archive import Archive, build_archive_router, build_board
    from bot.store import PrefStore

    root = tmp_path / "pinsort"
    (root / "channel").mkdir(parents=True)
    (root / "images").mkdir()
    boards = [{"id": "b1", "name": "fnaf", "pins": 3, "post": True}, {"id": "b2", "name": "Sonic", "pins": 1, "post": True}]
    (root / "channel" / "boards.json").write_text(json.dumps(boards), encoding="utf-8")
    db = sqlite3.connect(root / "channel" / "state.db")
    db.execute("CREATE TABLE pins(pin_id TEXT, board_id TEXT, created TEXT, status TEXT)")
    rows = [("1", "b1", "a", "queued"), ("2", "b1", "b", "posted"), ("3", "b1", "c", "dup"), ("4", "b1", "d", "queued"), ("5", "b2", "e", "queued")]
    db.executemany("INSERT INTO pins VALUES(?,?,?,?)", rows)
    db.commit()
    db.close()
    art = Image.new("RGB", (120, 120), (255, 255, 255))
    art.paste((200, 30, 30), (30, 30, 90, 90))
    for pin in "1235":  # у пина 4 картинки на диске нет
        art.save(root / "images" / f"{pin}.jpg")

    class Bot(FakeBot):
        def __init__(self):
            super().__init__()
            self.sets = {}

        async def me(self):
            return SimpleNamespace(username="my_bot")

        async def create_new_sticker_set(self, **kw):
            self.sets[kw["name"]] = {"title": kw["title"], "n": len(kw["stickers"])}

        async def add_sticker_to_set(self, **kw):
            self.sets[kw["name"]]["n"] += 1

        async def get_sticker_set(self, name):
            return SimpleNamespace(title=self.sets[name]["title"], sticker_type="custom_emoji", stickers=[None] * self.sets[name]["n"])

    bot, sets, prefs = Bot(), SetStore(), PrefStore()
    prefs.set(USER_ID, "smart", False)
    archive = Archive(root, tmp_path / "archive.json")
    assert archive.pins("b1") == ["1", "2"]
    assert [b["name"] for b in archive.find("FNAF")] == ["fnaf"]

    notes = []

    async def report(text):
        notes.append(text)

    async def run(board):
        return await build_board(bot, archive, sets, prefs, USER_ID, board, report, asyncio.Event())

    clock = iter(range(1000, 2000))
    stickers.time.time, real = (lambda: next(clock)), stickers.time.time
    try:
        assert asyncio.run(run(boards[0])) == 2
        assert asyncio.run(run(boards[0])) == 0  # повторный запуск ничего не дублирует
        (root / "images" / "4.jpg").write_bytes((root / "images" / "1.jpg").read_bytes())
        assert asyncio.run(run(boards[0])) == 1  # новый пин дописывается в тот же набор
        name = Archive(root, tmp_path / "archive.json").state["b1"]["set"]
        bot.sets[name]["n"] = 200  # набор заполнен
        archive.state["b1"]["done"].remove("1")
        assert asyncio.run(run(boards[0])) == 1
    finally:
        stickers.time.time = real
    assert sorted((s["title"], s["n"]) for s in bot.sets.values()) == [("fnaf", 200), ("fnaf 2", 1)]
    assert len(notes) == 2 and len(sets.list(USER_ID)) == 2

    router = build_archive_router(archive, USER_ID, sets, prefs)
    cmd = router.message.handlers[0].callback
    answers = []

    async def answer(text):
        answers.append(text)

    asyncio.run(cmd(SimpleNamespace(from_user=SimpleNamespace(id=7), answer=answer, bot=bot), SimpleNamespace(args="fnaf")))
    assert "не подключён" in answers[-1]  # чужому человеку архив не отдаём
    asyncio.run(cmd(SimpleNamespace(from_user=SimpleNamespace(id=USER_ID), answer=answer, bot=bot), SimpleNamespace(args=None)))
    assert "fnaf — 3 (наборов: 2" in answers[-1]
    asyncio.run(cmd(SimpleNamespace(from_user=SimpleNamespace(id=USER_ID), answer=answer, bot=bot), SimpleNamespace(args="bakugan")))
    assert "нет" in answers[-1]
