"""Вырезание рисунка нейросетью (IS-Net, вариант для аниме и рисованных персонажей).

Работает на процессоре, без интернета и без платных сервисов. Нужны пакет onnxruntime
и файл модели data/models/isnet-anime.onnx (около 170 МБ; скачивается один раз).
Если чего-то нет, бот работает как раньше — простым удалением однотонного фона.
"""
import logging
import threading
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger(__name__)
MODEL_PATH = Path(__file__).resolve().parent.parent / "data" / "models" / "isnet-anime.onnx"
MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/isnet-anime.onnx"
SIDE = 1024
HAZE_LOW, HAZE_HIGH = 110, 200  # уверенность нейросети: ниже — фон, выше — рисунок
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)

_session = None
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


def subject_mask(img: Image.Image) -> Image.Image | None:
    """Маска рисунка (L, размер как у картинки): 255 — рисунок, 0 — фон. None, если нейросети нет."""
    with _lock:
        session = _load()
        if session is None:
            return None
        rgb = np.asarray(img.convert("RGB").resize((SIDE, SIDE), Image.LANCZOS), dtype=np.float32)
        rgb = rgb / max(float(rgb.max()), 1e-6)
        tensor = ((rgb - MEAN).transpose(2, 0, 1))[None].astype(np.float32)
        pred = session.run(None, {session.get_inputs()[0].name: tensor})[0][0, 0]
    lo, hi = float(pred.min()), float(pred.max())
    pred = (pred - lo) / max(hi - lo, 1e-6)
    mask = Image.fromarray((pred * 255).astype(np.uint8), "L")
    return mask.resize(img.size, Image.LANCZOS)


def cut(img: Image.Image) -> Image.Image | None:
    """Картинка с прозрачным фоном или None, если нейросети нет."""
    mask = subject_mask(img)
    if mask is None:
        return None
    out = img.convert("RGBA")
    # Нейросеть оставляет вокруг рисунка полупрозрачный «туман». Обводка превращает его в белые
    # пятна за пределами персонажа, поэтому край делаем резким: слабое — в ноль, сильное — в 255.
    m = np.asarray(mask).astype(np.float32)
    m = np.clip((m - HAZE_LOW) * 255 / (HAZE_HIGH - HAZE_LOW), 0, 255)
    alpha = np.minimum(m, np.asarray(out.getchannel("A"))).astype(np.uint8)
    out.putalpha(Image.fromarray(alpha, "L"))
    return out
