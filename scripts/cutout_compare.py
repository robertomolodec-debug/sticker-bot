"""Сравнение моделей вырезания на картинках-примерах (по умолчанию regression-набор Стирателя).

Для каждой картинки прогоняет bot.cutout.cut() с model = anime / general / precise / auto
и собирает сетку: оригинал | модели… (на шахматке). Пишет <dir>/cutout-compare.jpg и время.
Запуск из корня sticker-bot:  .venv\\Scripts\\python scripts\\cutout_compare.py [папка]
"""
import pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from PIL import Image, ImageDraw
from bot import cutout

src = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else r"C:\New folder\magic-eraser\testcases")
names = [p for p in sorted(src.glob("*.jpg")) if ".ref" not in p.name and not p.stem.startswith(("compare", "anime", "cutout"))]
models = ["anime", "general", "precise", "auto"]
S, G = 260, 8

def checker():
    b = Image.new("RGB", (S, S), "#3a3a3a"); d = ImageDraw.Draw(b)
    for y in range(0, S, 12):
        for x in range(0, S, 12):
            if (x + y) // 12 % 2: d.rectangle([x, y, x + 11, y + 11], fill="#2a2a2a")
    return b

def cell(im):
    c = checker(); im = im.copy(); im.thumbnail((S, S))
    c.paste(im, ((S - im.width) // 2, (S - im.height) // 2), im if im.mode == "RGBA" else None)
    return c

grid = Image.new("RGB", ((len(models) + 1) * (S + G) + G, 30 + len(names) * (S + G) + G), "#0a0908")
d = ImageDraw.Draw(grid)
for i, t in enumerate(["original"] + models):
    d.text((G + i * (S + G) + 6, 10), t, fill="#e7e5e4")
for r, p in enumerate(names):
    img = Image.open(p).convert("RGB")
    y = 30 + r * (S + G)
    grid.paste(cell(img), (G, y))
    for i, m in enumerate(models):
        t = time.time(); out = cutout.cut(img, m); dt = time.time() - t
        tag = "WHOLE" if out.info.get("whole") else out.info.get("model", "")
        print(f"{p.stem:14s} {m:8s} {dt:5.1f}s {tag}")
        c = cell(out)
        if out.info.get("whole"):
            ImageDraw.Draw(c).text((6, 6), "whole (not cut)", fill="#f87171")
        grid.paste(c, (G + (i + 1) * (S + G), y))
grid.save(src / "cutout-compare.jpg", quality=88)
print("saved", src / "cutout-compare.jpg")
