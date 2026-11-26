"""Настройки из переменных окружения (файл .env в корне проекта)."""
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from dotenv import load_dotenv


@dataclass(frozen=True)
class Settings:
    bot_token: str
    webapp_url: str = ""       # где лежит студия, например https://user.github.io/sticker-bot/
    public_api_url: str = ""   # как студия достучится до этого сервера, например https://api.example.com
    api_host: str = "127.0.0.1"
    api_port: int = 8080
    init_data_max_age: int = 24 * 3600

    @property
    def cors_origins(self) -> list[str]:
        if not self.webapp_url:
            return []
        u = urlsplit(self.webapp_url)
        return [f"{u.scheme}://{u.netloc}"]

    @property
    def studio_link(self) -> str:
        """Ссылка для кнопки WebApp. Пустая, пока студия не выложена по https."""
        if not self.webapp_url.startswith("https://"):
            return ""
        if not self.public_api_url:
            return self.webapp_url
        sep = "&" if "?" in self.webapp_url else "?"
        return f"{self.webapp_url}{sep}api={self.public_api_url}"


def load_settings() -> Settings:
    load_dotenv()
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit("Нет BOT_TOKEN. Скопируй .env.example в .env и впиши токен от @BotFather.")
    return Settings(
        bot_token=token,
        webapp_url=os.getenv("WEBAPP_URL", "").strip(),
        public_api_url=os.getenv("PUBLIC_API_URL", "").strip().rstrip("/"),
        api_host=os.getenv("API_HOST", "127.0.0.1").strip(),
        api_port=int(os.getenv("API_PORT", "8080")),
    )
