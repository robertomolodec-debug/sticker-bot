"""Память о наборах пользователей: Bot API не умеет отдавать список наборов, поэтому бот ведёт его сам."""
import json
import threading
from pathlib import Path


PREF_DEFAULTS = {
    "kind": "custom_emoji",  # что делать из картинки, присланной в чат: custom_emoji или regular
    "remove_bg": True,
    "smart": True,  # вырезать нейросетью, а не по цвету фона
    "outline": True,
    "improve": True,
    "last": {},  # последний набор каждого типа: в него дописываем по умолчанию
}


class PrefStore:
    """Настройки пользователей в JSON-файле. Без пути хранит только в памяти (для тестов)."""

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        if self._path and self._path.exists():
            try:
                self._data = json.loads(self._path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                self._data = {}

    def get(self, user_id: int) -> dict:
        with self._lock:
            saved = self._data.get(str(user_id), {})
            return {**PREF_DEFAULTS, **saved, "last": dict(saved.get("last", {}))}

    def set(self, user_id: int, key: str, value) -> None:
        with self._lock:
            self._data.setdefault(str(user_id), {})[key] = value
            self._save()

    def set_last(self, user_id: int, kind: str, name: str | None) -> None:
        """Запоминает набор, в который дописывать дальше; None — следующий раз начать новый."""
        with self._lock:
            last = self._data.setdefault(str(user_id), {}).setdefault("last", {})
            if name:
                last[kind] = name
            else:
                last.pop(kind, None)
            self._save()

    def _save(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self._path)


class SetStore:
    """Список наборов по пользователям в JSON-файле. Без пути хранит только в памяти (для тестов)."""

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._data: dict[str, list[dict]] = {}
        if self._path and self._path.exists():
            try:
                self._data = json.loads(self._path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                self._data = {}

    def _save(self) -> None:
        if not self._path:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self._path)

    def list(self, user_id: int) -> list[dict]:
        with self._lock:
            return [dict(s) for s in self._data.get(str(user_id), [])]

    def add(self, user_id: int, name: str, title: str, kind: str, repaint: bool = False) -> None:
        """Добавляет набор или обновляет запись о нём; свежие наборы идут первыми."""
        with self._lock:
            sets = [s for s in self._data.get(str(user_id), []) if s.get("name") != name]
            sets.insert(0, {"name": name, "title": title, "type": kind, "repaint": bool(repaint)})
            self._data[str(user_id)] = sets
            self._save()

    def remove(self, user_id: int, name: str) -> None:
        with self._lock:
            sets = self._data.get(str(user_id), [])
            kept = [s for s in sets if s.get("name") != name]
            if len(kept) != len(sets):
                self._data[str(user_id)] = kept
                self._save()
