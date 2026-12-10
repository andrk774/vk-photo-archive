"""VK HTTP clients: only documented public search and community messaging APIs.

Never attempt private/closed content or log access tokens.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable

import requests
from dotenv import load_dotenv

load_dotenv()
LOG = logging.getLogger(__name__)
TAG_RE = re.compile(r"^#?([\w]{2,40})$", re.UNICODE)


@dataclass(frozen=True)
class Settings:
    group_id: int
    community_token: str
    search_token: str
    api_version: str = "5.199"
    database_path: str = "data/bot.sqlite3"
    poll_seconds: int = 300
    api_interval_seconds: float = 0.6
    search_page_size: int = 100
    max_pages_per_window: int = 6
    min_window_seconds: int = 3600
    archive_start: str = "2006-01-01"
    send_batch_size: int = 5
    daily_photo_cap: int = 60
    send_interval_seconds: float = 15.0
    send_retry_max_seconds: int = 900
    max_tags_per_user: int = 5

    @classmethod
    def from_env(cls) -> "Settings":
        required = ("VK_GROUP_ID", "VK_COMMUNITY_TOKEN", "VK_SEARCH_TOKEN")
        missing = [key for key in required if not os.getenv(key)]
        if missing:
            raise RuntimeError("Заполни .env: " + ", ".join(missing))
        from datetime import date
        archive_start = os.getenv("ARCHIVE_START_DATE", "2006-01-01")
        if date.fromisoformat(archive_start)>date.today():
            raise ValueError("ARCHIVE_START_DATE не может быть в будущем")
        cfg = cls(
            group_id=int(os.environ["VK_GROUP_ID"]),
            community_token=os.environ["VK_COMMUNITY_TOKEN"],
            search_token=os.environ["VK_SEARCH_TOKEN"],
            api_version=os.getenv("VK_API_VERSION", "5.199"),
            database_path=os.getenv("SQLITE_PATH", "data/bot.sqlite3"),
            poll_seconds=max(60, int(os.getenv("POLL_SECONDS", "300"))),
            api_interval_seconds=max(0.4, float(os.getenv("API_INTERVAL_SECONDS", "0.6"))),
            search_page_size=min(100, max(10, int(os.getenv("SEARCH_PAGE_SIZE", "100")))),
            max_pages_per_window=min(30, max(2, int(os.getenv("MAX_PAGES_PER_WINDOW", "6")))),
            min_window_seconds=max(300, int(os.getenv("MIN_WINDOW_SECONDS", "3600"))),
            archive_start=archive_start,
            send_batch_size=min(10, max(1, int(os.getenv("SEND_BATCH_SIZE", "5")))),
            daily_photo_cap=min(300, max(1, int(os.getenv("MAX_PHOTOS_PER_DAY", "60")))),
            send_interval_seconds=max(3, float(os.getenv("SEND_INTERVAL_SECONDS", "15"))),
            send_retry_max_seconds=max(30, int(os.getenv("SEND_RETRY_MAX_SECONDS", "900"))),
            max_tags_per_user=min(10, max(1, int(os.getenv("MAX_TAGS", "5")))),
        )
        if cfg.search_token == cfg.community_token:
            raise RuntimeError("VK_SEARCH_TOKEN должен отличаться от токена сообщества")
        return cfg


def normalize_tag(raw: str) -> str | None:
    m = TAG_RE.fullmatch(raw.strip().casefold())
    return f"#{m.group(1)}" if m else None


def has_tag(text: str, tag: str) -> bool:
    return bool(re.search(r"(?<![\w])" + re.escape(tag) + r"(?![\w])", (text or "").casefold()))


@dataclass(frozen=True)
class Photo:
    owner_id: int
    photo_id: int
    date: int
    source_url: str
    access_key: str = ""

    @property
    def key(self) -> str:
        return f"{self.owner_id}_{self.photo_id}"

    @property
    def attachment(self) -> str:
        return f"photo{self.key}" + (f"_{self.access_key}" if self.access_key else "")

    @property
    def url(self) -> str:
        return f"https://vk.com/photo{self.key}"


class VkApiError(RuntimeError):
    def __init__(self, method: str, code: int, message: str) -> None:
        self.code = code
        self.method = method
        super().__init__(f"{method}: ошибка VK API {code}: {message[:180]}")


class CommunitySetupError(RuntimeError):
    """A local, credential-free explanation of invalid bot configuration."""


class VKClient:
    def __init__(self, token: str, version: str, *, min_interval: float = 0.5,
                 http: requests.Session | None = None):
        self._token = token
        self._version = version
        self._session = http or requests.Session()
        self._min_interval = min_interval
        self._lock = threading.Lock()
        self._last_call = 0.0

    def call(self, method: str, **params) -> dict:
        with self._lock:
            for attempt in range(4):
                wait = self._min_interval - (time.monotonic() - self._last_call)
                if wait > 0:
                    time.sleep(wait)
                self._last_call = time.monotonic()
                try:
                    response = self._session.post(
                        f"https://api.vk.com/method/{method}",
                        data={"access_token": self._token, "v": self._version, **params},
                        timeout=25,
                    )
                    response.raise_for_status()
                    obj = response.json()
                except (requests.RequestException, ValueError) as exc:
                    if attempt < 3:
                        time.sleep(min(8, 2 ** attempt))
                        continue
                    raise RuntimeError(f"{method}: транспортная ошибка {type(exc).__name__}") from exc
                if "error" not in obj:
                    return obj.get("response", {})
                err = obj["error"]
                code = int(err.get("error_code", -1))
                if code == 6 and attempt < 3:
                    time.sleep(min(8, 2 ** (attempt + 1)))
                    continue
                raise VkApiError(method, code, str(err.get("error_msg", "")))
            raise RuntimeError(f"{method}: превышено число повторов")


class Searcher:
    """Search public indexed images. Exact hashtag matching is rechecked locally.

    Exposes a time-window/page primitive; orchestration and persistence live elsewhere.
    """
    METHODS = ("photos.search", "newsfeed.search")

    def __init__(self, cfg: Settings, client: VKClient | None = None):
        self.cfg = cfg
        self.client = client or VKClient(cfg.search_token, cfg.api_version, min_interval=cfg.api_interval_seconds)

    @staticmethod
    def extract(method: str, response: dict, tag: str, since: int = 0) -> list[Photo]:
        out: list[Photo] = []
        for item in response.get("items", []):
            if not isinstance(item, dict):
                continue
            if method == "photos.search":
                if not has_tag(item.get("text", ""), tag):
                    continue
                candidate = [(item, None, int(item.get("date") or 0))]
            else:
                post_text = item.get("text", "") or ""
                if not has_tag(post_text, tag):
                    # posts with a photo caption carrying the hashtag also count
                    if not any(a.get("type") == "photo" and has_tag(a.get("photo", {}).get("text", ""), tag)
                               for a in item.get("attachments", [])):
                        continue
                source = f"https://vk.com/wall{item.get('owner_id')}_{item.get('id')}"
                candidate = [(a.get("photo", {}), source, int(item.get("date") or 0))
                             for a in item.get("attachments", []) if a.get("type") == "photo"]
            for photo, source, post_date in candidate:
                try:
                    owner = int(photo.get("owner_id", 0))
                    pid = int(photo.get("id", 0))
                    date = post_date or int(photo.get("date") or 0)
                except (TypeError, ValueError):
                    continue
                if owner == 0 or pid <= 0 or (since and date and date < since):
                    continue
                # URL rebuilt from numeric identifiers only; never take a URL from a post as authoritative.
                url = source or f"https://vk.com/photo{owner}_{pid}"
                out.append(Photo(owner, pid, date, url, str(photo.get("access_key", ""))))
        return out

    def search_page(self, method: str, tag: str, start: int, end: int, *,
                    offset: int = 0, cursor: str | None = None) -> dict:
        if method not in self.METHODS:
            raise ValueError("Неподдерживаемый метод поиска")
        args: dict = {
            "q": tag, "count": self.cfg.search_page_size,
            "start_time": start, "end_time": max(start, end - 1),
        }
        if method == "photos.search":
            args.update(sort=0, offset=offset)
        elif cursor:
            args["start_from"] = cursor
        return self.client.call(method, **args)

    def walk_window(self, method: str, tag: str, start: int, end: int,
                    consume: Callable[[list[Photo]], None], *,
                    max_pages: int | None = None) -> tuple[bool, str, int]:
        """Return (finished, reason, page_calls). No exhaustion claims after a page cap.

        Every page is saved before the next request, which tolerates retries and restarts.
        """
        page_size = self.cfg.search_page_size
        max_pages = max_pages or self.cfg.max_pages_per_window
        offset = 0
        cursor: str | None = None
        seen_cursors: set[str] = set()
        seen_first_ids: set[tuple[int, int]] = set()
        for page_idx in range(max_pages):
            data = self.search_page(method, tag, start, end, offset=offset, cursor=cursor)
            items = data.get("items", [])
            if not isinstance(items, list):
                return False, "Ответ VK не содержит список items", page_idx + 1
            first = items[0] if items else {}
            pair = (int(first.get("owner_id") or 0), int(first.get("id") or 0))
            if items and pair in seen_first_ids:
                return False, "Поиск повторил ту же страницу", page_idx + 1
            if items:
                seen_first_ids.add(pair)
            photos = self.extract(method, data, tag, start)
            consume(photos)
            count = len(items)
            if method == "photos.search":
                offset += count
                known_total = data.get("count")
                if known_total is not None:
                    try:
                        total = int(known_total)
                    except (TypeError, ValueError):
                        total = None
                    if total is not None and offset >= total:
                        return True, "", page_idx + 1
                    if total is not None and count == 0 and offset < total:
                        return False, "VK вернул пустую страницу до конца выдачи", page_idx + 1
                if count < page_size:
                    # The total may be approximate; an empty/short page is considered end only
                    # if it doesn't contradict a known larger total.
                    if known_total is not None:
                        try:
                            if int(known_total) > offset:
                                return False, "VK сообщил больше результатов, чем вернул", page_idx + 1
                        except (TypeError, ValueError):
                            pass
                    return True, "", page_idx + 1
            else:
                next_cursor = data.get("next_from")
                if not next_cursor:
                    return True, "", page_idx + 1
                if not isinstance(next_cursor, str) or next_cursor in seen_cursors or next_cursor == cursor:
                    return False, "VK вернул повторный/неправильный курсор", page_idx + 1
                seen_cursors.add(next_cursor)
                cursor = next_cursor
        return False, f"Лимит {max_pages} страниц в одном интервале", max_pages


class Community:
    def __init__(self, cfg: Settings, client: VKClient | None = None):
        self.cfg = cfg
        self.client = client or VKClient(cfg.community_token, cfg.api_version,
                                         min_interval=cfg.api_interval_seconds)
        self.longpoll_http = requests.Session()
        self._longpoll_info = None

    def prepare(self):
        """Check access before any archive, monitor or message worker starts."""
        self._longpoll_info = None
        result = self.client.call("groups.getTokenPermissions")
        permissions = result.get("permissions") if isinstance(result, dict) else None
        if not isinstance(permissions, list):
            raise CommunitySetupError("VK не вернул список прав ключа сообщества. Запуск бота остановлен.")
        granted = {p.get("name") for p in permissions if isinstance(p, dict)
                   and isinstance(p.get("setting"), int) and p["setting"] > 0
                   and isinstance(p.get("name"), str)}
        missing = sorted({"manage", "messages"} - granted)
        if missing:
            raise CommunitySetupError(
                "У ключа сообщества не хватает прав: " + ", ".join(missing) + ". "
                "Создайте ключ с правами «Управление сообществом» (manage) и «Сообщения сообщества» (messages). "
                "Сохраните его в «Токены VK» → «Ключ сообщества» и повторно запустите StartBot.cmd.")
        settings = self.client.call("groups.getLongPollSettings", group_id=self.cfg.group_id)
        if not isinstance(settings, dict) or "is_enabled" not in settings:
            raise CommunitySetupError("VK не вернул состояние Long Poll API. Запуск бота остановлен.")
        if not settings["is_enabled"]:
            raise CommunitySetupError(
                f"Long Poll API выключен у сообщества {self.cfg.group_id}. "
                "Откройте «Работа с API» → «Long Poll API», включите его и сохраните. "
                "Во вкладке «Типы событий» включите «Входящее сообщение» (message_new), затем повторите StartBot.cmd.")
        events = settings.get("events")
        if not isinstance(events, dict) or not events.get("message_new"):
            raise CommunitySetupError(
                "Long Poll API включён, но событие «Входящее сообщение» (message_new) выключено. "
                "Включите его в «Работа с API» → «Long Poll API» → «Типы событий» и сохраните настройки.")
        info = self.client.call("groups.getLongPollServer", group_id=self.cfg.group_id)
        if not isinstance(info, dict) or not all(info.get(k) for k in ("server", "key")) or "ts" not in info:
            raise CommunitySetupError("VK не вернул параметры Long Poll. Проверьте ID сообщества и включение Long Poll API.")
        self._longpoll_info = info

    def send(self, peer_id: int, random_id: int, message: str, attachment: str | None = None):
        args = {"peer_id": peer_id, "random_id": random_id, "message": message}
        if attachment:
            args["attachment"] = attachment
        return self.client.call("messages.send", **args)

    def listen(self):
        def init():
            return self.client.call("groups.getLongPollServer", group_id=self.cfg.group_id)
        if self._longpoll_info is None:
            self.prepare()
        info, self._longpoll_info = self._longpoll_info, None
        server, key, ts = info["server"], info["key"], info["ts"]
        errors = 0
        while True:
            try:
                response = self.longpoll_http.get(
                    server, params={"act": "a_check", "key": key, "ts": ts, "wait": 25}, timeout=35)
                response.raise_for_status()
                payload = response.json()
                errors = 0
            except (requests.RequestException, ValueError) as exc:
                errors += 1
                LOG.warning("Bots Long Poll: %s", type(exc).__name__)
                time.sleep(min(30, errors * 2))
                if errors >= 3:
                    info = init()
                    server, key, ts = info["server"], info["key"], info["ts"]
                    errors = 0
                continue
            failed = payload.get("failed")
            if failed == 1:
                ts = payload["ts"]
                continue
            if failed in (2, 3):
                info = init()
                server, key = info["server"], info["key"]
                if failed == 3:
                    ts = info["ts"]
                continue
            if failed:
                raise RuntimeError(f"Long Poll failed={failed}")
            ts = payload["ts"]
            for update in payload.get("updates", []):
                if update.get("type") == "message_new":
                    obj = update.get("object", {}).get("message", {})
                    if isinstance(obj, dict):
                        yield obj
