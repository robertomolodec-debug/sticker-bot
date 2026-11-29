"""Вырезание рисунка нейросетью (IS-Net, вариант для аниме и рисованных персонажей).

Работает на процессоре, без интернета и без платных сервисов. Нужны пакет onnxruntime
и файл модели data/models/isnet-anime.onnx (около 170 МБ; скачивается один раз).
Если чего-то нет, бот работает как раньше — простым удалением однотонного фона.
"""
import logging
import threading
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

log = logging.getLogger(__name__)
MODEL_PATH = Path(__file__).resolve().parent.parent / "data" / "models" / "isnet-anime.onnx"
MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-anime.onnx"
# Точная модель (BiRefNet): видит чёрную одежду на тёмном фоне и сложные сцены, но в несколько раз медленнее
# и требует много памяти. Если файл лежит рядом — пробуем её первой, при отказе работает быстрая IS-Net.
PRECISE_PATH = MODEL_PATH.with_name("birefnet-lite.onnx")
PRECISE_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx"
PRECISE_RETRY_AFTER = 600  # после отказа точной модели столько секунд к ней не обращаемся
# Общая модель (IS-Net DIS general, та же, что «Нейро» в Стирателе): фото, предметы и не-аниме рисунки
# вроде Соника, которых аниме-модель не видит. Файл собран из данных @imgly/background-removal 1.7.0.
GENERAL_PATH = MODEL_PATH.with_name("isnet-general.onnx")
MODELS = ("auto", "anime", "general", "precise")  # что можно попросить у cut()
SIDE = 1024
HAZE_LOW, HAZE_HIGH = 110, 200  # уверенность нейросети: ниже — фон, выше — рисунок
UNIFORM_SPREAD = 28  # насколько цвет фона может гулять, чтобы считать его однотонным
PLAIN_TOL = 30       # насколько цвет должен совпасть с фоном, чтобы считаться фоном
MIN_HOLE_SHARE = 0.0004  # «окно» мельче этой доли картинки не трогаем
HOLE_CONFIDENCE = 250    # средняя уверенность нейросети в области ниже этой — это фон, а не персонаж
SURE = 252          # выше этого нейросеть уверена, что пиксель — персонаж: такие по цвету не вырезаем
CHROMA = 25         # разброс каналов цвета фона больше этого — фон цветной, а не белый/серый/чёрный
EXACT_TOL = 10      # область совпадает с фоном «точно», если её типичное отличие от него меньше этого
MIN_SUBJECT_SHARE =0.03  # нейросеть отметила меньше этой доли кадра — считаем, что персонажа она не нашла
WHOLE_SHARE = 0.93
BIGGEST_PIECE = 0.4   # меньшая доля самого крупного куска значит, что маска рассыпалась
BORDER_CUT_FILL = 0.7   # вырезанное по цвету рамки должно занимать хотя бы такую долю своего залитого силуэта
BORDER_CUT_MAX = 0.85  # вырезание по цвету рамки, оставившее больше, считаем неудачей
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

_session = None
_general = None
_general_failed = False
_precise = None
_precise_retry = 0.0
_failed = False
_lock = threading.Lock()  # модель тяжёлая: картинки идут по одной


def download_model() -> None:
    """Скачивает модель, если её ещё нет."""
    if MODEL_PATH.exists():
        return
    MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    part = MODEL_PATH.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, part)
    part.replace(MODEL_PATH)


def _load():
    global _session, _failed
    if _session is None and not _failed:
        try:
            import onnxruntime as ort

            if not MODEL_PATH.exists():
                raise FileNotFoundError(MODEL_PATH)
            _session = ort.InferenceSession(str(MODEL_PATH), providers=["CPUExecutionProvider"])
        except Exception as e:  # нет пакета или модели: остаёмся на простом способе
            _failed = True
            log.warning("Нейросеть для вырезания недоступна: %s", e)
    return _session


def available() -> bool:
    with _lock:
        return _load() is not None


def _general_mask(img: Image.Image) -> np.ndarray | None:
    """Маска общей модели (0..1) или None, если файла нет."""
    global _general, _general_failed
    if _general_failed or not GENERAL_PATH.exists():
        return None
    try:
        if _general is None:
            import onnxruntime as ort

            _general = ort.InferenceSession(str(GENERAL_PATH), providers=["CPUExecutionProvider"])
        # Препроцессинг как в @imgly/background-removal: (x − 128) / 256, выход уже 0..1.
        rgb = np.asarray(img.convert("RGB").resize((SIDE, SIDE), Image.BILINEAR), dtype=np.float32)
        tensor = ((rgb - 128) / 256).transpose(2, 0, 1)[None].astype(np.float32)
        pred = _general.run(None, {_general.get_inputs()[0].name: tensor})[0][0, 0]
        return np.clip(pred, 0, 1)
    except Exception as e:
        _general_failed = True
        log.warning("Общая модель недоступна: %s", str(e)[:200])
        return None


def _anime_mask(img: Image.Image) -> np.ndarray | None:
    session = _load()
    if session is None:
        return None
    rgb = np.asarray(img.convert("RGB").resize((SIDE, SIDE), Image.LANCZOS), dtype=np.float32)
    rgb = rgb / max(float(rgb.max()), 1e-6)
    tensor = ((rgb - MEAN).transpose(2, 0, 1))[None].astype(np.float32)
    pred = session.run(None, {session.get_inputs()[0].name: tensor})[0][0, 0]
    lo, hi = float(pred.min()), float(pred.max())
    return (pred - lo) / max(hi - lo, 1e-6)


def _precise_mask(img: Image.Image) -> np.ndarray | None:
    """Маска точной модели (BiRefNet) или None, если её нет или ей сейчас не хватило памяти."""
    global _precise, _precise_retry
    if not PRECISE_PATH.exists() or time.monotonic() < _precise_retry:
        return None
    try:
        if _precise is None:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.enable_cpu_mem_arena = False  # иначе модель держит гигабайты памяти между картинками
            options.enable_mem_pattern = False
            _precise = ort.InferenceSession(str(PRECISE_PATH), options, providers=["CPUExecutionProvider"])
        rgb = np.asarray(img.convert("RGB").resize((SIDE, SIDE), Image.LANCZOS), dtype=np.float32) / 255
        tensor = ((rgb - MEAN) / STD).transpose(2, 0, 1)[None].astype(np.float32)
        pred = _precise.run(None, {_precise.get_inputs()[0].name: tensor})[-1][0, 0]
        return 1 / (1 + np.exp(-pred))
    except Exception as e:  # чаще всего не хватило памяти: какое-то время работаем на быстрой модели
        _precise_retry = time.monotonic() + PRECISE_RETRY_AFTER
        log.warning("Точная модель недоступна, вырезаю быстрой: %s", str(e)[:200])
        return None


def subject_mask(img: Image.Image, model: str = "auto") -> Image.Image | None:
    """Маска рисунка (L, размер как у картинки): 255 — рисунок, 0 — фон. None, если нейросети нет.

    model: "precise" (BiRefNet), "anime", "general" или "auto" — точная, если есть, иначе аниме.
    Если выбранной модели нет, берётся следующая доступная.
    """
    order = {
        "auto": (_precise_mask, _anime_mask),
        "precise": (_precise_mask, _anime_mask),
        "anime": (_anime_mask,),
        "general": (_general_mask, _anime_mask),
    }.get(model, (_precise_mask, _anime_mask))
    with _lock:
        pred = None
        for fn in order:
            pred = fn(img)
            if pred is not None:
                break
        if pred is None:
            return None
    mask = Image.fromarray((pred * 255).astype(np.uint8), "L")
    return mask.resize(img.size, Image.LANCZOS)


def _flood(passable: np.ndarray) -> np.ndarray:
    """Что достижимо от краёв картинки, если идти только по разрешённым пикселям."""
    labels, _ = ndimage.label(passable)
    edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    return np.isin(labels, edge[edge > 0])


def _refine_on_plain_background(img: Image.Image, raw: np.ndarray) -> np.ndarray | None:
    """Уточняет маску нейросети, когда фон однотонный. Возвращает альфу или None, если фон пёстрый.

    Нейросеть ошибается в обе стороны: теряет часть персонажа (ногу, ухо) и прихватывает фон
    между ног. На однотонном фоне это поправимо: фон — то, что того же цвета и связано с краем
    картинки; персонаж — всё остальное, что соединено с местами, где нейросеть в нём уверена.
    Сами цвета персонажа не трогаем: белое лицо на белом фоне остаётся, раз нейросеть в нём уверена.
    """
    rgb = np.asarray(img.convert("RGB")).astype(np.int16)
    outside = raw < 30
    if outside.mean() < 0.05:
        return None
    bg = np.median(rgb[outside], axis=0)
    dist = np.sqrt(((rgb - bg) ** 2).sum(axis=2))
    if np.percentile(dist[outside], 90) > UNIFORM_SPREAD:
        return None
    like = dist < PLAIN_TOL
    background = _flood(like & (raw < SURE))  # цвет фона + связь с краем + нейросеть не уверена, что это персонаж
    free = ~background & ~(like & (raw < HAZE_LOW))  # замкнутые «окна», которые нейросеть сама сочла фоном, не возвращаем

    labels, _ = ndimage.label(free)
    sure = np.unique(labels[(raw > 200) & free])  # куски, в которых есть уверенные пиксели персонажа
    subject = np.isin(labels, sure[sure > 0])

    # Замкнутые «окна» цвета фона (между ног, под рукой), которые нейросеть оставила в персонаже.
    # Отличаем их от частей персонажа того же цвета (белое лицо на белом фоне) по уверенности
    # нейросети для всей области: в окнах она заметно ниже, чем в самом рисунке.
    holes, n = ndimage.label(like & subject)
    if n:
        ids = np.arange(1, n + 1)
        area = ndimage.sum(np.ones_like(raw, dtype=np.float32), holes, ids)
        conf = ndimage.mean(raw.astype(np.float32), holes, ids)
        # На цветном фоне замкнутая область точно такого же цвета — почти наверняка фон, даже если
        # нейросеть уверена в обратном. На белом, сером и чёрном так нельзя: это может быть мех или одежда.
        exact = (int(bg.max()) - int(bg.min()) > CHROMA) & (ndimage.median(dist, holes, ids) < EXACT_TOL)
        drop = ids[(area >= raw.size * MIN_HOLE_SHARE) & ((conf < HOLE_CONFIDENCE) | exact)]
        subject &= ~np.isin(holes, drop)
    if subject.sum() < 0.6 * (raw > 128).sum():
        return None  # что-то пошло не так: лучше оставить маску нейросети как есть
    alpha = Image.fromarray(np.where(subject, 255, 0).astype(np.uint8), "L")
    alpha = alpha.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.7))  # без каймы цвета фона
    return np.asarray(alpha)


def _fill_holes(img: Image.Image, raw: np.ndarray, m: np.ndarray) -> np.ndarray:
    """Закрывает дырки, которые нейросеть пробила внутри персонажа на пёстром фоне.

    Дырка — область «фона», со всех сторон окружённая рисунком. Настоящий просвет (фон под рукой)
    от ошибки отличаем по цвету: сравниваем, на что цвета области похожи больше — на то, в чём
    нейросеть уверена как в персонаже, или на то, что она уверенно считает фоном.
    """
    low = raw < HAZE_LOW
    holes, n = ndimage.label(low & ~_flood(low))
    if not n:
        return m
    idx = (np.asarray(img.convert("RGB")) >> 4).astype(np.int32)
    idx = (idx[..., 0] << 8) | (idx[..., 1] << 4) | idx[..., 2]  # цвет, огрублённый до 16 ступеней на канал
    inside, outside = raw > 240, raw < 30
    if not inside.any():
        return m
    eps = 1e-4
    subj = np.log(np.bincount(idx[inside], minlength=4096) / inside.sum() + eps)
    back_all = np.bincount(idx[outside], minlength=4096)
    areas = ndimage.sum(np.ones_like(raw, dtype=np.float32), holes, np.arange(1, n + 1))
    fill = np.zeros(raw.shape, dtype=bool)
    for i in np.argsort(-areas)[:16] + 1:  # крупные дырки; мелочь не видна и не стоит времени
        hole = holes == i
        # Фон оцениваем без самой дырки: иначе она сама себя «узнает» как фон.
        back = back_all - np.bincount(idx[hole & outside], minlength=4096)
        back = np.log(back / max(back.sum(), 1) + eps)
        if (subj - back)[idx[hole]].mean() > 0:
            fill |= hole
    if not fill.any():
        return m
    # Вместе с дыркой закрываем и полупрозрачную кромку вокруг неё, иначе останется бледное кольцо.
    reach = ndimage.binary_dilation(fill, iterations=max(2, round(max(raw.shape) * 0.02)))
    fill = ndimage.binary_propagation(fill, mask=reach & (raw < 235))
    return np.where(fill, 255, m)


def _scattered(kept: np.ndarray) -> bool:
    """Маска рассыпалась на клочки: самый большой кусок меньше половины всего оставленного."""
    labels, n = ndimage.label(kept)
    if n < 2:
        return False
    return ndimage.sum(kept, labels, np.arange(1, n + 1)).max() < BIGGEST_PIECE * kept.sum()


def _cut_by_border(img: Image.Image) -> np.ndarray | None:
    """Вырезает по цвету фона, без нейросети: фон — ровный цвет рамки и всё того же цвета, что связано с краем.

    Нужен для того, что нейросеть за персонажа не считает: пиксель-арт, значки, тёмный рисунок на чёрном.
    """
    rgb = np.asarray(img.convert("RGB")).astype(np.int16)
    h, w = rgb.shape[:2]
    t = max(2, min(h, w) // 50)
    frame = np.concatenate([rgb[:t].reshape(-1, 3), rgb[-t:].reshape(-1, 3), rgb[:, :t].reshape(-1, 3), rgb[:, -t:].reshape(-1, 3)])
    bg = np.median(frame, axis=0)
    if np.percentile(np.sqrt(((frame - bg) ** 2).sum(axis=1)), 90) > UNIFORM_SPREAD:
        return None
    subject = ~_flood(np.sqrt(((rgb - bg) ** 2).sum(axis=2)) < PLAIN_TOL)
    labels, n = ndimage.label(subject)
    if n:
        area = ndimage.sum(subject, labels, np.arange(1, n + 1))
        subject = np.isin(labels, np.flatnonzero(area >= area.max() * 0.02) + 1)  # без мусора и подписей в углу
    if not MIN_SUBJECT_SHARE < subject.mean() < BORDER_CUT_MAX or _scattered(subject):
        return None
    # Рисунок сам цвета фона (чёрный персонаж на чёрном): заливка прошла внутрь, остались одни контуры.
    # Проверяем на уменьшенной маске: если замкнуть щели и залить нутро, площадь вырастает почти вдвое.
    step = max(1, min(h, w) // 128)
    small = subject[::step, ::step]
    solid = ndimage.binary_fill_holes(ndimage.binary_closing(np.pad(small, 12), iterations=10))
    if small.sum() < BORDER_CUT_FILL * solid.sum():
        return None
    alpha = Image.fromarray(np.where(subject, 255, 0).astype(np.uint8), "L")
    return np.asarray(alpha.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.7)))


def cut(img: Image.Image, model: str = "auto") -> Image.Image | None:
    """Картинка с прозрачным фоном или None, если нейросети нет.

    model — см. subject_mask. В режиме "auto", если основная модель персонажа не нашла
    (Соник, предметы — их аниме-модель не видит), пробуем общую модель, и только потом
    вырезание по цвету рамки.
    """
    mask = subject_mask(img, model)
    if mask is None:
        return None
    out = _cut_with_mask(img, mask)
    if out.info.get("whole") and model == "auto" and GENERAL_PATH.exists():
        general = subject_mask(img, "general")
        if general is not None:
            second = _cut_with_mask(img, general, border_fallback=False)
            if not second.info.get("whole"):
                second.info["model"] = "general"
                return second
    return out


def _cut_with_mask(img: Image.Image, mask: Image.Image, border_fallback: bool = True) -> Image.Image:
    out = img.convert("RGBA")
    raw = np.asarray(mask)
    m = _refine_on_plain_background(out, raw)
    busy = m is None
    found = (raw >= HAZE_LOW).mean() >= MIN_SUBJECT_SHARE
    if busy and found:
        # Нейросеть оставляет вокруг рисунка полупрозрачный «туман». Обводка превращает его в белые
        # пятна за пределами персонажа, поэтому край делаем резким: слабое — в ноль, сильное — в 255.
        m = np.clip((raw.astype(np.float32) - HAZE_LOW) * 255 / (HAZE_HIGH - HAZE_LOW), 0, 255)
        m = _fill_holes(out, raw, m)
    given = np.asarray(out.getchannel("A"))
    whole = m is None
    if not whole:
        kept = np.minimum(m, given) > 128
        whole = kept.mean() > WHOLE_SHARE or (busy and _scattered(kept))
    if whole:
        # Нейросеть не нашла персонажа или нашла одни обрывки (крупный план, тёмная картинка, коллаж).
        # Если по краю картинки идёт ровный цвет, вырезаем по нему; иначе картинку не трогаем и сообщаем об этом.
        m = _cut_by_border(out) if border_fallback else None
        if m is None:
            out.info["whole"] = True
            return out
    out.putalpha(Image.fromarray(np.minimum(m, given).astype(np.uint8), "L"))
    out.info["whole"] = False
    return out
