"""Обработка картинки, присланной прямо в чат: фон, улучшение, обводка, подгонка под размер стикера.

Те же шаги, что делает студия в браузере, только на стороне бота.
"""
import io

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

from . import cutout

SIDES = {"custom_emoji": 100, "regular": 512}
WORK = {"custom_emoji": 400, "regular": 512}  # эмодзи собираем крупно и уменьшаем: края выходят ровнее
MAX_SOURCE = 1024
PREVIEW_SIDE = 640
MAX_BYTES = 500 * 1024
LUMA = np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)


class ImagingError(Exception):
    pass


def _has_alpha(img: Image.Image) -> bool:
    a = np.asarray(img.getchannel("A"))
    return (a < 250).mean() > 0.01


def remove_background(img: Image.Image, tol: int = 10) -> Image.Image:
    """Убирает однотонный фон заливкой от краёв. Цвет фона — медиана по рамке картинки."""
    a = np.asarray(img).astype(np.int16)
    h, w = a.shape[:2]
    rgb = a[..., :3]
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]])
    bg = np.median(border, axis=0)
    dist = np.sqrt(((rgb - bg) ** 2).sum(axis=2))
    like = dist <= tol / 100 * 441

    # рамка в 1 пиксель соединяет все края: одной заливки хватает на весь фон
    m = np.full((h + 2, w + 2), 255, dtype=np.uint8)
    m[1:-1, 1:-1] = np.where(like, 255, 0)
    mask = Image.fromarray(m, "L").copy()  # fromarray отдаёт картинку «только для чтения»: заливка по ней теряется
    ImageDraw.floodfill(mask, (0, 0), 128)
    keep = Image.fromarray(np.where(np.asarray(mask)[1:-1, 1:-1] == 128, 0, 255).astype(np.uint8), "L")
    keep = keep.filter(ImageFilter.MinFilter(3))  # срезаем светлую кайму по краю рисунка

    out = img.copy()
    out.putalpha(Image.fromarray(np.minimum(np.asarray(keep), np.asarray(img.getchannel("A"))), "L"))
    return out


def drop_edge_scraps(img: Image.Image) -> Image.Image:
    """Убирает обрывки у края (полоска рамки, кусок тени), которые намного меньше самого рисунка."""
    solid = np.asarray(img.getchannel("A")) > 16
    h, w = solid.shape
    mask = Image.fromarray(np.where(solid, 255, 0).astype(np.uint8), "L").copy()
    px = mask.load()
    edge = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(h) for x in (0, w - 1)]
    labels = 0
    for xy in edge:
        if px[xy] == 255 and labels < 200:
            labels += 1
            ImageDraw.floodfill(mask, xy, labels)
    if not labels:
        return img
    m = np.asarray(mask)
    areas = np.bincount(m.ravel(), minlength=256)[1 : labels + 1]
    main = max(int(areas.max()), int((m == 255).sum()))  # самый крупный кусок, у края он или нет
    small = [i + 1 for i, a in enumerate(areas) if a < main * 0.08]
    if not small:
        return img
    alpha = np.asarray(img.getchannel("A")).copy()
    alpha[np.isin(m, small)] = 0
    out = img.copy()
    out.putalpha(Image.fromarray(alpha, "L"))
    return out


def enhance(img: Image.Image) -> Image.Image:
    """Растягивает контраст и чуть усиливает блёклые цвета."""
    a = np.asarray(img).astype(np.float32)
    opaque = a[..., 3] > 24
    if not opaque.any():
        return img
    rgb = a[..., :3]
    lo, hi = np.percentile((rgb @ LUMA)[opaque], [1, 99])
    if hi - lo >= 40:
        rgb = (rgb - lo) * 255 / (hi - lo)
    rgb = np.clip(rgb, 0, 255)
    mx, mn = rgb.max(axis=2), rgb.min(axis=2)
    if (np.where(mx > 0, (mx - mn) / np.maximum(mx, 1), 0)[opaque]).mean() < 0.28:
        lum = (rgb @ LUMA)[..., None]
        rgb = np.clip(lum + (rgb - lum) * 1.3, 0, 255)
    a[..., :3] = rgb
    return Image.fromarray(a.astype(np.uint8), "RGBA")


def fit_square(img: Image.Image, side: int, pad: int) -> Image.Image:
    """Обрезает пустые поля и вписывает рисунок в квадрат целиком, с отступом от краёв."""
    bbox = img.getchannel("A").point(lambda v: 255 if v > 16 else 0).getbbox()
    if not bbox:
        raise ImagingError("После обработки от картинки ничего не осталось: попробуй выключить удаление фона")
    img = img.crop(bbox)
    room = max(1, side - 2 * pad)
    k = min(room / img.width, room / img.height)
    size = (max(1, round(img.width * k)), max(1, round(img.height * k)))
    img = img.resize(size, Image.LANCZOS)
    out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    out.paste(img, ((side - size[0]) // 2, (side - size[1]) // 2))
    return out


def add_outline(img: Image.Image, px: int) -> Image.Image:
    """Белая обводка вокруг рисунка: видно и на тёмной, и на светлой теме."""
    solid = img.getchannel("A").point(lambda v: 255 if v > 40 else 0)
    # расширяем силуэт ровно на px, скругляем углы и оставляем чёткий край без свечения
    grown = solid.filter(ImageFilter.MaxFilter(2 * px + 1))
    grown = grown.filter(ImageFilter.GaussianBlur(px / 2)).point(lambda v: 255 if v > 127 else 0)
    grown = grown.filter(ImageFilter.GaussianBlur(0.8))
    under = Image.new("RGBA", img.size, (255, 255, 255, 0))
    under.putalpha(grown)
    return Image.alpha_composite(under, img)


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def cut_out(data: bytes, model: str = "auto") -> bytes | None:
    """Для студии: вырезает рисунок нейросетью и отдаёт PNG с прозрачным фоном. None, если нейросети нет.

    model — "auto" | "anime" | "general" | "precise" (см. cutout.subject_mask).
    """
    try:
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGBA")
    except Exception:
        raise ImagingError("Не смог прочитать картинку") from None
    img.thumbnail((MAX_SOURCE, MAX_SOURCE), Image.LANCZOS)
    out = cutout.cut(img, model if model in cutout.MODELS else "auto")
    if out is None:
        return None
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return buf.getvalue()


def process(
    data: bytes, kind: str, remove_bg: bool = True, outline: bool = True, improve: bool = True, tol: int = 10,
    smart: bool = True, with_preview: bool = False, notes: list | None = None,
):
    """Готовит одну картинку для набора. Возвращает PNG 100×100 (emoji) или 512×512 (стикер).

    В notes (если передан) попадает "whole", когда нейросеть не смогла отделить персонажа от фона.
    """
    if kind not in SIDES:
        raise ImagingError("Неизвестный тип набора")
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img).convert("RGBA")
    except Exception:
        raise ImagingError("Не смог прочитать картинку") from None
    img.thumbnail((MAX_SOURCE, MAX_SOURCE), Image.LANCZOS)

    if remove_bg and not _has_alpha(img):
        smart_cut = cutout.cut(img) if smart else None
        if smart_cut is not None and smart_cut.info.get("whole") and notes is not None:
            notes.append("whole")
        # нейросеть справляется с цветным и сложным фоном; без неё убираем один цвет от краёв
        img = smart_cut if smart_cut is not None else drop_edge_scraps(remove_background(img, tol))
    if improve:
        img = enhance(img)

    work, side = WORK[kind], SIDES[kind]
    px = max(2, round(work * 0.022)) if outline else 0
    pad = px + round(work * 0.02) if (outline or _has_alpha(img)) else 0
    img = fit_square(img, work, pad)
    if outline:
        img = add_outline(img, px)
    large = img
    if work != side:
        img = img.resize((side, side), Image.LANCZOS)

    out = _png(img)
    if len(out) > MAX_BYTES:  # фотография в PNG бывает тяжелее лимита Telegram
        out = _png(img.quantize(256, method=Image.Quantize.FASTOCTREE))
    if not with_preview:
        return out
    return out, _preview(large)


def _preview(img: Image.Image) -> bytes:
    """Крупная картинка результата на тёмном фоне чата: на ней видно то, что в эмодзи 100 px не разглядеть."""
    img = img.resize((PREVIEW_SIDE, PREVIEW_SIDE), Image.LANCZOS)
    back = Image.new("RGBA", img.size, (14, 22, 33, 255))
    buf = io.BytesIO()
    Image.alpha_composite(back, img).convert("RGB").save(buf, "JPEG", quality=92)
    return buf.getvalue()
