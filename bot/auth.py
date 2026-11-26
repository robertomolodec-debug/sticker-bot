"""Проверка, что запрос из студии действительно пришёл от пользователя Telegram."""
import time

from aiogram.utils.web_app import WebAppUser, safe_parse_webapp_init_data


class AuthError(Exception):
    pass


def verify_init_data(token: str, init_data: str, max_age: int = 24 * 3600, now: float | None = None) -> WebAppUser:
    """Сверяет подпись initData (HMAC по токену бота) и возвращает пользователя."""
    if not init_data:
        raise AuthError("Открой студию кнопкой из бота")
    try:
        data = safe_parse_webapp_init_data(token, init_data)
    except ValueError:
        raise AuthError("Подпись Telegram не сошлась") from None
    age = (time.time() if now is None else now) - data.auth_date.timestamp()
    if age > max_age:
        raise AuthError("Сессия устарела, открой студию заново")
    if data.user is None:
        raise AuthError("В данных Telegram нет пользователя")
    return data.user
