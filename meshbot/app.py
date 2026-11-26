# -*- coding: utf-8 -*-
"""МЭШ Дневник — Telegram-бот для дневников колледжа (СПО). До 10 аккаунтов.

Запуск:  run.cmd   (или research\\.venv\\Scripts\\python.exe -X utf8 -m meshbot.app)

Каждый пользователь подключает СВОЙ аккаунт МЭШ входом по QR-коду
и видит только свой дневник. Владелец бота — тот, кто его запустил.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import traceback
from datetime import date, timedelta
from pathlib import Path

import aiohttp

from . import store
from .api import (AuthError, Homework, MeshSpo, Tokens, qr_start, qr_wait,
                  refresh_tokens, token_left_hours)
from .render import (fmt_cdz, fmt_day, fmt_homeworks, fmt_marks, fmt_marks_avg,
                     fmt_week, split_text)
from .tg import Tg, TgError

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / ".secrets.json"
USERS_FILE = ROOT / "users.json"
LOG = ROOT / "bot.log"

MAX_USERS = 10


def _lan_ip() -> str:
    """Адрес в домашней сети (пропускает tun0 от VPN и APIPA 169.254.*)."""
    import ipaddress
    import socket

    cands: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            cands.append(info[4][0])
    except OSError:
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.0.1", 80))
        cands.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass

    good = []
    for ip in cands:
        try:
            a = ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if a.is_loopback or a.is_link_local or a.is_unspecified:
            continue
        if ip.startswith("172.19."):  # tun0 (VPN)
            continue
        good.append(ip)
    good.sort(key=lambda x: (not x.startswith("192.168."), not x.startswith("10."), x))
    return good[0] if good else "127.0.0.1"


def _web_url() -> str:
    """Ссылка на веб-версию дневника (та же сеть / с телефона)."""
    try:
        key = json.loads(SECRETS.read_text(encoding="utf-8")).get("web_key") or ""
    except (OSError, ValueError):
        key = ""
    return f"http://{_lan_ip()}:8099/?k={key}" if key else ""


def _public_url() -> str:
    """Публичный https-адрес мини-приложения.

    В облаке (Mistral Studio, любой контейнер) адрес приходит из PUBLIC_URL.
    На ПК — из mesh-bot\\tunnel-url.txt (serveo-туннель).
    """
    env_url = (os.environ.get("PUBLIC_URL") or "").strip().rstrip("/")
    if env_url.startswith("https://"):
        try:
            key = json.loads(SECRETS.read_text(encoding="utf-8")).get("web_key") or ""
        except (OSError, ValueError):
            key = ""
        if not key:
            return env_url
        sep = "&" if "?" in env_url else "?"
        return f"{env_url}{sep}k={key}"
    if (ROOT / "NO_TUNNEL").exists():
        return ""            # туннель выключен — Mini App недоступен
    try:
        url = (ROOT / "tunnel-url.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if not url.startswith("https://"):
        return ""
    sep = "&" if "?" in url else "?"
    try:
        key = json.loads(SECRETS.read_text(encoding="utf-8")).get("web_key") or ""
    except (OSError, ValueError):
        key = ""
    return f"{url}{sep}k={key}" if key else ""


WEB_URL = _web_url()
MINI_URL = _public_url()

logging.basicConfig(filename=str(LOG), level=logging.INFO, encoding="utf-8",
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("meshbot")

MAIN_KB = {"keyboard": [
    [{"text": "📅 Расписание"}, {"text": "📝 Домашнее задание"}],
    [{"text": "🧪 ЦДЗ"}, {"text": "⭐ Отметки"}],
    [{"text": "🔑 Вход"}, {"text": "ℹ️ Помощь"}],
], "resize_keyboard": True, "is_persistent": True}


def intro(name: str = "") -> str:
    who = f"\n👤 {name}" if name else ""
    return (
        "👋 <b>МЭШ Дневник</b> — твой дневник колледжа в Telegram."
        f"{who}\n\n"
        "📅 расписание и кабинеты\n"
        "📝 что задали\n"
        "🧪 ЦДЗ и что не сдано\n"
        "⭐ оценки и средний балл\n\n"
        "🔒 каждый видит только свой дневник · 👀 только чтение\n"
        "⏳ вход по QR, продлевается сам"
    )


def welcome(count: int) -> str:
    return (
        "👋 <b>МЭШ Дневник</b> — бот для дневника колледжа.\n\n"
        f"Подключено <b>{count} из {MAX_USERS}</b>. Хочешь свой дневник — жми "
        "<b>🔑 Вход</b> и отсканируй QR в приложении МЭШ "
        "(Профиль → Вход по QR-коду)."
    )


FULL = (
    f"🙁 <b>Все {MAX_USERS} мест заняты</b> — бот работает на домашнем компьютере "
    "и рассчитан на 10 студентов. Если кто-то отключится, место освободится."
)

HELP = (
    "<b>Что умею</b>\n"
    "📅 /today · /tomorrow · /week — расписание\n"
    "📝 /hw — домашнее задание\n"
    "🧪 /cdz — цифровые ДЗ и что не сдано\n"
    "⭐ /marks — оценки за 14 дней и средний балл\n"
    "👤 /me — какой аккаунт подключён\n"
    "🔑 /login — войти по QR, если сессия истекла\n\n"
    "<i>Только чтение: в дневник ничего не отправляю.</i>"
)



# ------------------------------------------------------------------ реестр
def _tok(d: dict) -> Tokens:
    return Tokens(access=d.get("a") or "", refresh=d.get("r") or "",
                  login_at=float(d.get("login_at") or 0),
                  profile_id=int(d.get("profile_id") or 0),
                  person_uuid=d.get("person_uuid") or "",
                  user_id=int(d.get("user_id") or 0),
                  name=d.get("name") or "")


def load_users() -> dict[int, Tokens]:
    """Пользователи бота: chat_id -> токены его аккаунта МЭШ."""
    for path in (USERS_FILE, USERS_FILE.with_suffix(".json.bak")):
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig"))
            reg = {int(k): _tok(v) for k, v in raw.items() if isinstance(v, dict)}
            if path is not USERS_FILE:
                log.warning("users.json битый — восстановил из %s", path.name)
            return reg
        except (OSError, ValueError):
            log.error("не читается %s:\n%s", path.name, traceback.format_exc())
    # миграция со старого одиночного tokens.json
    try:
        t = Tokens.load()
        chat = int(json.loads(SECRETS.read_text(encoding="utf-8")).get("chat_id") or 0)
        if chat and t.access:
            return {chat: t}
    except (OSError, ValueError):
        pass
    return {}


def save_users(reg: dict[int, Tokens]) -> None:
    data = {str(k): {"a": v.access, "r": v.refresh, "login_at": v.login_at,
                     "profile_id": v.profile_id, "person_uuid": v.person_uuid,
                     "user_id": v.user_id, "name": v.name}
            for k, v in reg.items()}
    text = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        if USERS_FILE.exists():
            USERS_FILE.replace(USERS_FILE.with_suffix(".json.bak"))
    except OSError:
        pass
    USERS_FILE.write_text(text, encoding="utf-8")
    try:
        USERS_FILE.chmod(0o600)
    except OSError:
        pass
    store.push_async("users.json")


def kb_schedule() -> dict:
    def ik(rows):
        return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                    for row in rows]}
    today = date.today()
    rows = [[("Сегодня", "sch:today"), ("Завтра", "sch:tomorrow"), ("Неделя", "sch:week")]]
    days = [(today + timedelta(days=i)) for i in range(2, 9)]
    rows.append([(_wd(d), f"sch:date:{d.isoformat()}") for d in days[:3]])
    rows.append([(_wd(d), f"sch:date:{d.isoformat()}") for d in days[3:6]])
    rows.append([(_wd(d), f"sch:date:{d.isoformat()}") for d in days[6:]])
    return ik(rows)


def kb_homework() -> dict:
    def ik(rows):
        return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                    for row in rows]}
    return ik([
        [("Ближайшие 7 дней", "hw:7"), ("14 дней", "hw:14")],
        [("❗ Не сдано", "hw:missed"), ("🧪 Только ЦДЗ", "hw:cdz")],
    ])


def kb_marks() -> dict:
    def ik(rows):
        return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row]
                                    for row in rows]}
    return ik([
        [("14 дней", "mk:14"), ("Месяц", "mk:31")],
        [("Средний балл", "mk:avg")],
    ])


def _wd(d: date) -> str:
    from .render import WD
    return f"{WD[d.weekday()]} {d.day:02d}.{d.month:02d}"


class Bot:
    def __init__(self, token: str):
        self.tg = Tg(token)
        self.reg: dict[int, Tokens] = load_users()
        self.s: aiohttp.ClientSession | None = None
        self._login_lock = asyncio.Lock()
        self._greeted: dict[int, float] = {}
        self._logins: dict[int, asyncio.Task] = {}

    # ------------------------------------------------------------- сессия
    async def session(self) -> aiohttp.ClientSession:
        if self.s is None or self.s.closed:
            self.s = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        return self.s

    def mesh(self, chat_id: int) -> MeshSpo:
        return MeshSpo(self.reg[chat_id])

    async def as_user(self, chat_id: int, fn):
        """Запрос к МЭШ от имени этого пользователя; при 401 — продлить/вход."""
        s = await self.session()
        try:
            return await fn(s, self.mesh(chat_id))
        except AuthError:
            log.warning("chat=%s: 401 от МЭШ, пробую продлить сессию", chat_id)
            if await self.renew(chat_id, force=True):
                s = await self.session()
                try:
                    return await fn(s, self.mesh(chat_id))
                except AuthError:
                    pass
            log.warning("chat=%s: продление не помогло, вход по QR", chat_id)
            await self.login(chat_id)
            s = await self.session()
            return await fn(s, self.mesh(chat_id))

    async def renew(self, chat_id: int, force: bool = False) -> bool:
        """Продлить пару токенов (сессия до 30 дней).

        Refresh-токен одноразовый, поэтому без нужды его не тратим:
        продлеваем только если access-токену осталось меньше 3 часов
        (или force=True, когда МЭШ уже ответил 401).
        """
        t = self.reg.get(chat_id)
        if not t:
            return False
        if not force and not t.refresh:
            return False
        if not force:
            left = token_left_hours(t.access)
            if left > 3:
                log.info("chat=%s: токен ещё жив (%0.1f ч) — продление не нужно", chat_id, left)
                return True
        try:
            s = await self.session()
            pair = await refresh_tokens(s, t.refresh)
        except Exception:  # noqa: BLE001
            log.warning("chat=%s: ошибка продления:\n%s", chat_id, traceback.format_exc())
            return False
        if not pair:
            log.warning("chat=%s: продление отклонено МЭШ (refresh отозван)", chat_id)
            return False
        t.access, t.refresh = pair
        t.login_at = time.time()
        save_users(self.reg)
        log.info("chat=%s: сессия продлена до %s", chat_id,
                 time.strftime("%d.%m %H:%M", time.localtime(time.time() + 24 * 3600)))
        return True

    async def refresh_loop(self) -> None:
        """Каждые 6 часов продлеваем токены всех пользователей."""
        warned: set[int] = set()
        while True:
            await asyncio.sleep(6 * 3600)
            for chat_id in list(self.reg):
                try:
                    if await self.renew(chat_id):
                        warned.discard(chat_id)
                        continue
                except Exception:  # noqa: BLE001
                    log.error("refresh loop:\n%s", traceback.format_exc())
                if chat_id not in warned:
                    warned.add(chat_id)
                    try:
                        await self.tg.send(chat_id, "🔑 <b>Сессия МЭШ истекла</b>\n\n"
                                                    "Продлить не удалось — нужен повторный вход "
                                                    "по QR. Нажми «🔑 Вход».")
                    except Exception:  # noqa: BLE001
                        pass

    async def login(self, chat_id: int) -> None:
        async with self._login_lock:
            new_user = chat_id not in self.reg
            if new_user and len(self.reg) >= MAX_USERS:
                await self.tg.send(chat_id, FULL)
                return
            jar = aiohttp.CookieJar(unsafe=True)
            async with aiohttp.ClientSession(cookie_jar=jar,
                                             timeout=aiohttp.ClientTimeout(total=90)) as s:
                png, link, expires = await qr_start(s)
                until = time.strftime("%H:%M", time.localtime(expires))
                await self.tg.send_photo(
                    chat_id, png,
                    caption=("<b>🔑 Вход в МЭШ</b>\n\n"
                             "Сканируй QR из приложения МЭШ (Профиль → Вход по QR-коду) "
                             f"— или нажми кнопку ниже, если телефон один. Ждём до <b>{until}</b>."),
                    keyboard={"inline_keyboard": [[
                        {"text": "🌐 Открыть ссылку для входа", "url": link}]]})
                if new_user:
                    await self.tg.send(chat_id, "После подтверждения я пришлю меню 👇", MAIN_KB)
                tok, ref = await qr_wait(s, expires)
                t = Tokens(access=tok, refresh=ref, login_at=time.time(),
                           profile_id=self.reg[chat_id].profile_id if not new_user else 0)
                mesh = MeshSpo(t)
                info = await mesh.discover(s)
                if not t.profile_id:
                    raise AuthError("МЭШ не вернул профиль — возможно, это не аккаунт СПО")
                self.reg[chat_id] = t
                save_users(self.reg)
                who = info.get("name") or "без имени"
                log.info("chat=%s: вход выполнен, профиль %s (%s), всего пользователей %s",
                         chat_id, t.profile_id, who, len(self.reg))
                await self.tg.send(
                    chat_id, f"✅ <b>Готово!</b> Подключён дневник: <b>{who}</b>.\n\n"
                             "Сессия продлевается автоматически (до 30 дней). "
                             "Кнопки внизу 👇", MAIN_KB)

    # ------------------------------------------------------------- меню
    def _kick_login(self, chat_id: int) -> None:
        """Вход в фоне: остальные сообщения и кнопки продолжают работать."""
        task = self._logins.get(chat_id)
        if task and not task.done():
            log.info("chat=%s: вход уже идёт", chat_id)
            return
        self._logins[chat_id] = asyncio.create_task(self._login_bg(chat_id))

    async def _login_bg(self, chat_id: int) -> None:
        try:
            await self.login(chat_id)
        except asyncio.CancelledError:
            raise
        except AuthError as exc:
            await self.tg.send(chat_id, f"⚠️ Не удалось войти: {exc}")
        except Exception:  # noqa: BLE001
            log.error("login error:\n%s", traceback.format_exc())
            await self.tg.send(chat_id, "⚠️ Вход не удался. Попробуй ещё раз.")
        finally:
            self._logins.pop(chat_id, None)
    async def show_schedule(self, chat_id: int, spec: str,
                            edit: tuple[int, int] | None = None) -> None:
        today = date.today()

        async def work(s, mesh):
            if spec == "week":
                start = today
                dates = [(start + timedelta(days=i)).isoformat() for i in range(7)]
                sched = await mesh.schedule(s, dates)
                return fmt_week(sched, start.isoformat())
            iso = {"today": today.isoformat(),
                   "tomorrow": (today + timedelta(days=1)).isoformat()}.get(spec)
            if iso is None and spec.startswith("date:"):
                iso = spec.split(":", 1)[1]
            iso = iso or today.isoformat()
            sched = await mesh.schedule(s, [iso])
            return fmt_day(iso, sched.get(iso, []))

        await self.tg.typing(chat_id)
        text = await self.as_user(chat_id, work)
        await self._out(chat_id, text, kb_schedule(), edit)

    async def show_homework(self, chat_id: int, spec: str,
                            edit: tuple[int, int] | None = None) -> None:
        today = date.today()

        async def work(s, mesh):
            frm = (today - timedelta(days=30)).isoformat()
            to = (today + timedelta(days=30)).isoformat()
            return await mesh.homeworks(s, frm, to)

        await self.tg.typing(chat_id)
        items: list[Homework] = await self.as_user(chat_id, work)
        if spec == "7":
            to = (today + timedelta(days=7)).isoformat()
            rows = [h for h in items if today.isoformat() <= h.date <= to]
            text = fmt_homeworks(rows, "на 7 дней вперёд")
        elif spec == "14":
            to = (today + timedelta(days=14)).isoformat()
            rows = [h for h in items if h.date <= to]
            text = fmt_homeworks(rows, "за 30 дней и на 14 вперёд")
        elif spec == "missed":
            rows = [h for h in items if not h.is_done and h.date < today.isoformat()]
            text = fmt_homeworks(rows[-25:], "❗ не сдано (прошедшие)")
        elif spec == "cdz":
            text = fmt_cdz(items)
        else:
            rows = [h for h in items if h.date >= today.isoformat()][:15]
            text = fmt_homeworks(rows, "ближайшее")
        await self._out(chat_id, text, kb_homework(), edit)

    async def show_marks(self, chat_id: int, spec: str,
                         edit: tuple[int, int] | None = None) -> None:
        today = date.today()
        days = 31 if spec == "31" else 14

        async def work(s, mesh):
            return await mesh.marks(s, (today - timedelta(days=days)).isoformat(),
                                    today.isoformat())

        await self.tg.typing(chat_id)
        items = await self.as_user(chat_id, work)
        if spec == "avg":
            text = fmt_marks_avg(items, "средний балл")
        else:
            text = fmt_marks(items, f"оценки за {days} дн.")
        await self._out(chat_id, text, kb_marks(), edit)

    async def _out(self, chat_id: int, text: str, kb: dict | None,
                   edit: tuple[int, int] | None) -> None:
        parts = split_text(text)
        if edit:
            await self.tg.edit(chat_id, edit[1], parts[0], kb)
            for extra in parts[1:]:
                await self.tg.send(chat_id, extra)
        else:
            await self.tg.send(chat_id, parts[0], kb)
            for extra in parts[1:]:
                await self.tg.send(chat_id, extra)

    async def _me(self, chat_id: int) -> None:
        t = self.reg[chat_id]
        left = max(0.0, 24.0 - (time.time() - t.login_at) / 3600)
        await self.tg.send(
            chat_id,
            f"👤 <b>Подключённый аккаунт</b>\n\n"
            f"Имя: <b>{t.name or '—'}</b>\n"
            f"Профиль СПО: <code>{t.profile_id or '—'}</code>\n"
            f"Пользователей в боте: <b>{len(self.reg)}</b> из {MAX_USERS}\n"
            f"Сессия обновится через ~{left:.0f} ч (дальше — автоматически).",
            MAIN_KB)

    # ------------------------------------------------------------- роутинг
    async def on_message(self, msg: dict) -> None:
        chat_id = msg["chat"]["id"]
        text = (msg.get("text") or "").strip()
        who = msg.get("from") or {}
        log.info("входящее: chat=%s user=%s @%s text=%r", chat_id, who.get("id"),
                 who.get("username"), text[:60])
        registered = chat_id in self.reg
        if not registered:
            if len(self.reg) >= MAX_USERS:
                await self._greet_once(chat_id, FULL, 60)
                return
            if text.startswith("/login") or text == "🔑 Вход":
                self._kick_login(chat_id)
                return
            await self._greet_once(chat_id, welcome(len(self.reg)), 20)
            return
        if not text:
            return
        if text in ("/start", "/menu"):
            await self.tg.send(chat_id, intro(self.reg[chat_id].name), MAIN_KB)
            await self._web_hint(chat_id)
        elif text.startswith("/me"):
            await self._me(chat_id)
        elif text.startswith("/today") or text == "📅 Расписание":
            await self.show_schedule(chat_id, "today")
        elif text.startswith("/tomorrow"):
            await self.show_schedule(chat_id, "tomorrow")
        elif text.startswith("/week"):
            await self.show_schedule(chat_id, "week")
        elif text.startswith("/hw") or text == "📝 Домашнее задание":
            await self.show_homework(chat_id, "7")
        elif text.startswith("/cdz") or text == "🧪 ЦДЗ":
            await self.show_homework(chat_id, "cdz")
        elif text.startswith("/marks") or text == "⭐ Отметки":
            await self.show_marks(chat_id, "14")
        elif text.startswith("/login") or text == "🔑 Вход":
            self._kick_login(chat_id)
        elif text in ("/help", "ℹ️ Помощь"):
            await self.tg.send(chat_id, HELP, MAIN_KB)
        else:
            await self.tg.send(chat_id, "Не понял. Кнопки внизу 👇", MAIN_KB)

    async def _web_hint(self, chat_id: int) -> None:
        """Кнопка на мини-приложение дневника (открывается внутри Telegram)."""
        if MINI_URL:
            await self.tg.send(
                chat_id, "📱 <b>Дневник приложением</b> — открывается прямо в Telegram: "
                         "расписание, задания и отметки на одном экране.",
                {"inline_keyboard": [[{"text": "📱 Открыть дневник", "web_app": {"url": MINI_URL}}]]})
            return
        if not WEB_URL:
            return
        await self.tg.send(
            chat_id, "🌐 <b>Веб-версия дневника</b> — оформление как в «Колледже»: "
                     "расписание, задания, отметки на одном экране.",
            {"inline_keyboard": [[{"text": "🌐 Открыть веб-версию", "url": WEB_URL}]]})

    async def set_menu_button(self) -> None:
        """Кнопка меню (слева от поля ввода) -> мини-приложение с дневником.

        ВАЖНО: Telegram хранит кнопку отдельно «по умолчанию» и «для чата».
        Раньше мы ставили per-chat вручную, поэтому default не перекрывал
        старое значение — теперь ставим и default, и каждому известному чату.
        """
        targets: list[int | None] = [None] + list(self.reg)
        if not MINI_URL:
            for chat_id in targets:
                params: dict = {"menu_button": {"type": "commands"}}
                if chat_id is not None:
                    params["chat_id"] = chat_id
                try:
                    await self.tg.call("setChatMenuButton", **params)
                except TgError as exc:
                    log.warning("setChatMenuButton(%s): %s", chat_id, exc)
            log.info("кнопка меню: команды (Mini App недоступен)")
            return
        for chat_id in targets:
            params = {"menu_button": {"type": "web_app", "text": "Дневник",
                                      "web_app": {"url": MINI_URL}}}
            if chat_id is not None:
                params["chat_id"] = chat_id
            try:
                await self.tg.call("setChatMenuButton", **params)
            except TgError as exc:
                log.warning("setChatMenuButton(%s): %s", chat_id, exc)
        log.info("кнопка меню: мини-приложение %s (чатов: %s)", MINI_URL, len(self.reg))

    async def _greet_once(self, chat_id: int, text: str, every: float) -> None:
        now = time.time()
        if now - self._greeted.get(chat_id, 0) < every:
            return
        self._greeted[chat_id] = now
        log.info("chat=%s: незнакомый чат, отправляю приветствие", chat_id)
        await self.tg.send(chat_id, text)

    async def on_callback(self, cb: dict) -> None:
        chat_id = cb["message"]["chat"]["id"]
        message_id = cb["message"]["message_id"]
        data = cb.get("data") or ""
        await self.tg.answer_cb(cb["id"])
        if chat_id not in self.reg:
            log.info("chat=%s: callback %r от неподключённого чата", chat_id, data[:20])
            return
        edit = (chat_id, message_id)
        try:
            if data.startswith("sch:"):
                await self.show_schedule(chat_id, data[4:], edit)
            elif data.startswith("hw:"):
                await self.show_homework(chat_id, data[3:], edit)
            elif data.startswith("mk:"):
                await self.show_marks(chat_id, data[3:], edit)
        except AuthError as exc:
            await self.tg.send(chat_id, f"⚠️ {exc}. Нажми «🔑 Вход».")
        except Exception:
            log.error("callback error:\n%s", traceback.format_exc())
            await self.tg.send(chat_id, "⚠️ Что-то пошло не так, попробуй ещё раз.")

    # ------------------------------------------------------------- цикл
    async def startup(self) -> None:
        """Общая часть запуска: проверка бота, продление сессий, кнопка меню."""
        me = await self.tg.me()
        log.info("бот @%s запущен, пользователей: %s/%s", me.get("username"),
                 len(self.reg), MAX_USERS)
        print(f"Бот @{me.get('username')} запущен. "
              f"Пользователей: {len(self.reg)}/{MAX_USERS}", flush=True)
        for chat_id in list(self.reg):
            try:
                await self.renew(chat_id)
            except Exception:  # noqa: BLE001
                log.error("старт, renew %s:\n%s", chat_id, traceback.format_exc())
        await self.set_menu_button()
        self._bg = asyncio.create_task(self.refresh_loop())

    async def dispatch(self, update: dict) -> None:
        """Обработка одного апдейта Telegram (общая для polling и webhook)."""
        try:
            if "message" in update:
                await self.on_message(update["message"])
            elif "callback_query" in update:
                await self.on_callback(update["callback_query"])
        except Exception:
            log.error("update error:\n%s", traceback.format_exc())

    async def run(self) -> None:
        import socket
        guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            guard.bind(("127.0.0.1", 47621))
            guard.listen(1)
        except OSError:
            print("Бот уже запущен (порт 47621 занят). Второй экземпляр не нужен.", flush=True)
            return
        async with self.tg:
            await self.startup()
            offset = None
            while True:
                try:
                    updates = await self.tg.get_updates(offset)
                except TgError as exc:
                    log.warning("getUpdates: %s", exc)
                    await asyncio.sleep(3)
                    continue
                for u in updates:
                    offset = u["update_id"] + 1
                    await self.dispatch(u)

    async def run_webhook(self, public_url: str, secret: str) -> None:
        """Режим webhook: Telegram сам шлёт апдейты на наш https-адрес.

        Нужен облачным хостингам, которые «засыпают» без входящего трафика.
        """
        import socket
        guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            guard.bind(("127.0.0.1", 47621))
            guard.listen(1)
        except OSError:
            log.warning("порт 47621 занят — похоже, уже работает другой экземпляр")
        async with self.tg:
            await self.startup()
            url = public_url.rstrip("/") + "/tg/" + secret
            try:
                await self.tg.call("setWebhook", url=url, secret_token=secret,
                                   allowed_updates=["message", "callback_query"])
                log.info("webhook установлен: %s", url)
            except TgError as exc:
                log.error("setWebhook: %s", exc)
            await asyncio.Event().wait()


def main() -> None:
    store.pull()          # в облаке подтягиваем состояние из Upstash до чтения users.json
    token = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    if not token:
        secrets = json.loads(SECRETS.read_text(encoding="utf-8"))
        token = secrets["tg_bot_token"]
    bot = Bot(token)
    try:
        asyncio.run(bot.run())
    except KeyboardInterrupt:
        print("\nостановлено")


if __name__ == "__main__":
    main()

