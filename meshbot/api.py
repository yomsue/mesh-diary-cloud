# -*- coding: utf-8 -*-
"""МЭШ СПО (колледж) API — данные дневника + вход по QR.

Проверенные вживую эндпоинты (ноябрь 2026), заголовки сняты с реальной страницы
https://school.mos.ru/spo/diary/schedules/day/ :
    authorization: Bearer <aupd_token>
    profile-id: 3897377            (student_profile_id СПО-подсистемы)
    profile-type: student
    x-mes-subsystem: familyspow
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from html import unescape
from typing import Any

import aiohttp

BASE = "https://school.mos.ru"
API = BASE + "/api/profeducation"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36 Edg/158.0.0.0")
ROOT = Path(__file__).resolve().parent.parent
TOKENS = ROOT / "tokens.json"

# МЭШ пускает только российские IP. В облаке за границей запросы к school.mos.ru
# не проходят (TCP-таймаут), поэтому там поднимается xray с RU-узлом, а сюда
# передаётся MESH_PROXY=http://127.0.0.1:1080 — все запросы к МЭШ идут через него.
PROXY = (os.environ.get("MESH_PROXY") or "").strip() or None


class AuthError(Exception):
    """Токен не принят (401) — нужен повторный вход."""


def jwt_exp(token: str) -> float:
    """exp (unix) из JWT без проверки подписи. 0.0, если не получилось."""
    try:
        import base64

        body = token.split(".")[1]
        body += "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(body))
        return float(data.get("exp") or 0.0)
    except Exception:  # noqa: BLE001
        return 0.0


def token_left_hours(access: str) -> float:
    """Сколько часов осталось жить access-токену (0 — неизвестно/истёк)."""
    exp = jwt_exp(access)
    return max(0.0, (exp - time.time()) / 3600) if exp else 0.0


def _task_time(raw: str | None) -> str | None:
    """'2026-11-24T08:30:00' -> '2026-11-24 08:30'; полночь -> только дата."""
    if not raw:
        return None
    txt = str(raw)[:16].replace("T", " ")
    return txt[:-5].strip() if txt.endswith(" 00:00") else txt


@dataclass
class Tokens:
    access: str = ""
    refresh: str = ""
    login_at: float = 0.0
    profile_id: int = 3897377
    person_uuid: str = ""
    user_id: int = 0
    name: str = ""

    @classmethod
    def load(cls) -> "Tokens":
        if TOKENS.exists():
            d = json.loads(TOKENS.read_text(encoding="utf-8"))
            return cls(access=d.get("a") or d.get("access", ""),
                       refresh=d.get("r") or d.get("refresh", ""),
                       login_at=d.get("login_at", 0.0),
                       profile_id=d.get("profile_id", 3897377),
                       person_uuid=d.get("person_uuid", ""),
                       user_id=d.get("user_id", 0),
                       name=d.get("name", ""))
        return cls()

    def save(self) -> None:
        TOKENS.write_text(json.dumps({
            "a": self.access, "r": self.refresh, "login_at": self.login_at,
            "profile_id": self.profile_id, "person_uuid": self.person_uuid,
            "user_id": self.user_id, "name": self.name,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(TOKENS, 0o600)
        except OSError:
            pass

    @property
    def valid_for_hours(self) -> float:
        return max(0.0, 24.0 - (time.time() - self.login_at) / 3600)


@dataclass
class Lesson:
    day: str
    begin: str
    end: str
    subject: str
    topic: str | None
    group: str | None
    lesson_id: int
    item_id: int | None
    kind: str = "NORMAL"
    mark: str | None = None


@dataclass
class Homework:
    date: str
    subject: str
    text: str
    task_time: str | None
    is_done: bool
    materials: list[dict] = field(default_factory=list)
    homework_id: int | None = None
    entry_id: int | None = None

    @property
    def cdz(self) -> list[dict]:
        return [m for m in self.materials if str(m.get("type", "")).startswith("test")]

    @property
    def files(self) -> list[str]:
        out = []
        for m in self.materials:
            for u in (m.get("urls") or []):
                if u.get("url"):
                    out.append(u["url"])
        return out


@dataclass
class Mark:
    date: str
    subject: str
    value: str
    form: str
    comment: str = ""


class MeshSpo:
    """Клиент дневника колледжа (СПО)."""

    def __init__(self, tokens: Tokens | None = None):
        self.t = tokens or Tokens.load()

    # ---------------------------------------------------------------- http
    def _base_headers(self) -> dict[str, str]:
        """Заголовки без Profile-Id — нужны для «узнать, кто я» после входа."""
        return {
            "Authorization": f"Bearer {self.t.access}",
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "User-Agent": UA,
            "Referer": "https://school.mos.ru/spo/diary/schedules/day/",
            "X-Mes-Subsystem": "familyspow",
        }

    def _headers(self) -> dict[str, str]:
        return dict(self._base_headers(), **{
            "Profile-Id": str(self.t.profile_id),
            "Profile-Type": "student",
        })

    async def discover(self, s: aiohttp.ClientSession) -> dict:
        """Узнать профиль по свежему токену: id СПО, ФИО, person uuid.

        Работает БЕЗ заголовка Profile-Id — проверено: МЭШ сам берёт профиль
        из токена. Именно так новый пользователь получает свой student_id.
        """
        async with s.get(API + "/family/web/v1/profile", headers=self._base_headers(), proxy=PROXY,
                         cookies={"aupd_token": self.t.access}, timeout=40) as r:
            if r.status == 401:
                raise AuthError("МЭШ отклонил токен (401)")
            r.raise_for_status()
            d = await r.json()
        prof = (d or {}).get("profile") or {}
        name = " ".join(x for x in (prof.get("last_name"), prof.get("first_name"),
                                    prof.get("middle_name")) if x)
        person = ""
        try:
            async with s.get(BASE + "/v1/oauth/userinfo",
                             headers={"Authorization": f"Bearer {self.t.access}",
                                      "Accept": "application/json", "User-Agent": UA},
                             timeout=30) as r:
                if r.status == 200:
                    u = await r.json(content_type=None)
                    person = u.get("person_id") or ""
                    name = name or u.get("name") or ""
        except Exception:  # noqa: BLE001
            pass
        if prof.get("id"):
            self.t.profile_id = int(prof["id"])
        if prof.get("user_id"):
            self.t.user_id = int(prof["user_id"])
        self.t.name = name or self.t.name
        self.t.person_uuid = person or self.t.person_uuid
        return {"profile_id": self.t.profile_id, "name": self.t.name,
                "user_id": self.t.user_id, "person_uuid": self.t.person_uuid.upper()}


    async def _get(self, session: aiohttp.ClientSession, path: str,
                   params: dict[str, Any] | None = None) -> Any:
        async with session.get(API + path, params=params, headers=self._headers(), proxy=PROXY,
                               cookies={"aupd_token": self.t.access}, timeout=40) as r:
            if r.status == 401:
                raise AuthError("МЭШ отклонил токен (401)")
            r.raise_for_status()
            return await r.json()

    # ---------------------------------------------------------------- data
    async def profile(self, s: aiohttp.ClientSession) -> dict:
        d = await self._get(s, "/family/web/v1/profile")
        prof = (d or {}).get("profile") or {}
        children = (d or {}).get("children") or []
        child = children[0] if children else {}
        self.t.profile_id = prof.get("id") or self.t.profile_id
        self.t.user_id = prof.get("user_id") or self.t.user_id
        self.t.name = " ".join(x for x in (child.get("last_name"), child.get("first_name"),
                                          child.get("middle_name")) if x) or self.t.name
        return {"profile": prof, "child": child}

    async def schedule(self, s: aiohttp.ClientSession, dates: list[str]) -> dict[str, list[Lesson]]:
        d = await self._get(s, "/family/web/v1/schedule/short",
                            {"student_id": self.t.profile_id, "dates": ",".join(dates)})
        out: dict[str, list[Lesson]] = {}
        for day in (d or {}).get("payload") or []:
            date = day.get("date") or ""
            rows = []
            for l in day.get("lessons") or []:
                rows.append(Lesson(
                    day=date,
                    begin=(l.get("begin_time") or "")[:5],
                    end=(l.get("end_time") or "")[:5],
                    subject=l.get("subject_name") or l.get("group_name") or "—",
                    topic=l.get("lesson_name"),
                    group=l.get("group_name"),
                    lesson_id=l.get("lesson_id") or 0,
                    item_id=l.get("schedule_item_id"),
                    kind=l.get("lesson_type") or "NORMAL",
                    mark=(l.get("evaluation") or {}).get("value") if isinstance(l.get("evaluation"), dict) else None,
                ))
            rows.sort(key=lambda x: x.begin)
            out[date] = rows
        return out

    async def homeworks(self, s: aiohttp.ClientSession, frm: str, to: str) -> list[Homework]:
        d = await self._get(s, "/family/web/v1/homeworks",
                            {"from": frm, "to": to, "student_id": self.t.profile_id})
        out = []
        for h in (d or {}).get("payload") or []:
            out.append(Homework(
                date=h.get("date") or "",
                subject=h.get("subject_name") or "—",
                text=(h.get("homework") or h.get("description") or "").strip(),
                task_time=_task_time(h.get("lesson_date_time")),
                is_done=bool(h.get("is_done")),
                materials=h.get("materials") or [],
                homework_id=h.get("homework_id"),
                entry_id=h.get("homework_entry_id"),
            ))
        out.sort(key=lambda x: (x.date, x.task_time or ""))
        # МЭШ отдаёт одно и то же ДЗ по каждой группе — убираем дубли
        seen: set[tuple[str, str, str]] = set()
        uniq: list[Homework] = []
        for h in out:
            key = (h.date, h.subject, (h.text or "")[:120])
            if key in seen:
                continue
            seen.add(key)
            uniq.append(h)
        return uniq

    async def marks(self, s: aiohttp.ClientSession, frm: str, to: str) -> list[Mark]:
        d = await self._get(s, "/family/web/v1/marks",
                            {"student_id": self.t.profile_id, "from": frm, "to": to})
        out = []
        for m in (d or {}).get("payload") or []:
            out.append(Mark(
                date=m.get("date") or "",
                subject=m.get("subject_name") or "—",
                value=str(m.get("value") or ""),
                form=m.get("control_form_name") or "",
                comment=(m.get("comment") or "").strip(),
            ))
        out.sort(key=lambda x: x.date, reverse=True)
        return out


# ------------------------------------------------------------------ refresh
REFRESH_URL = BASE + "/v3/token/refresh"


async def refresh_tokens(session: aiohttp.ClientSession,
                         refresh_token: str) -> tuple[str, str] | None:
    """Продлевает пару токенов. None — если refresh отозван (нужен QR).

    aupd_token живёт 24 часа, aupd_refresh_token — 30 дней (проверено по JWT).
    Каждое продление выдаёт НОВУЮ пару, старую нужно сразу забыть.
    """
    if not refresh_token:
        return None
    async with session.post(
        REFRESH_URL,
        data={},
        proxy=PROXY,
        cookies={"aupd_refresh_token": refresh_token},
        headers={"User-Agent": UA, "Origin": BASE,
                 "Referer": BASE + "/diary/schedules/day",
                 "Accept": "application/json, text/plain, */*"},
        timeout=40,
    ) as r:
        if r.status not in (200, 201):
            return None
        try:
            d = await r.json(content_type=None)
        except Exception:  # noqa: BLE001
            return None
    access = (d or {}).get("access_token")
    refresh = (d or {}).get("refresh_token")
    if access and refresh:
        return access, refresh
    return None


# ------------------------------------------------------------------ QR login
async def qr_start(session: aiohttp.ClientSession) -> tuple[bytes, str, int]:
    """Начать вход по QR. Возвращает (png, ссылка на подтверждение, unix-время).

    Ссылка = https://login.mos.ru/qr/mm/?code=… — её можно открыть на том же
    телефоне (МЭШ откроет подтверждение входа), не сканируя QR.
    """
    async with session.get(BASE + "/v3/auth/sudir/login", headers={"User-Agent": UA}, proxy=PROXY,
                           allow_redirects=True) as r:
        html = await r.text()
    m = re.search(r"url=([^\"'>]+)", html, re.IGNORECASE)
    if not m:
        raise AuthError("МЭШ не вернул ссылку авторизации — попробуйте позже")
    async with session.get(unescape(m.group(1)), headers={"User-Agent": UA, "Referer": BASE + "/"}, proxy=PROXY,
                           allow_redirects=True) as r:
        await r.read()
    data = await _qr_pull(session)
    if data.get("command") != "showQRCode":
        raise AuthError(f"МЭШ не создал QR-код (command={data.get('command')})")
    link, expires = data.get("link"), data.get("expires")
    if not isinstance(link, str) or not isinstance(expires, int):
        raise AuthError("МЭШ вернул некорректные данные QR-кода")
    import segno
    from io import BytesIO
    buf = BytesIO()
    segno.make_qr(link, error="m", boost_error=False).save(buf, kind="png", scale=8)
    return buf.getvalue(), link, expires


async def _qr_pull(session: aiohttp.ClientSession) -> dict:
    async with session.get("https://login.mos.ru/sps/login/methods/headless/qrCode/pull",
                           proxy=PROXY,
                           headers={"User-Agent": UA, "Accept": "application/json, text/javascript, */*; q=0.01",
                                    "X-Requested-With": "XMLHttpRequest"}, timeout=30) as r:
        return await r.json(content_type=None)


async def qr_wait(session: aiohttp.ClientSession, expires: int,
                  poll_s: float = 1.5) -> tuple[str, str]:
    """Ждать подтверждения QR в приложении МЭШ. Возвращает (aupd_token, refresh)."""
    while time.time() < expires:
        data = await _qr_pull(session)
        cmd = data.get("command")
        if cmd == "needComplete":
            break
        if cmd == "needRefresh":
            raise AuthError("QR-код нужно обновить (needRefresh) — нажмите «Вход» ещё раз")
        if cmd not in ("showQRCode", "askForConfirm"):
            raise AuthError(f"Неожиданное состояние QR-входа: {cmd}")
        await _sleep(poll_s)
    else:
        raise AuthError("Срок действия QR-кода истёк — нажмите «Вход» ещё раз")

    headers = {"User-Agent": UA, "Origin": "https://login.mos.ru"}
    origin = session.cookie_jar.filter_cookies(_url("https://login.mos.ru/sps/login/methods/password")).get("origin")
    if origin is not None and "|" in origin.value:
        headers["Referer"] = "https://login.mos.ru/sps/login/methods/password?bo=" + origin.value.split("|", 1)[1]

    async with session.post("https://login.mos.ru/sps/login/methods/qrCode/complete", proxy=PROXY,
                            headers=headers, data={}, allow_redirects=True) as r:
        await r.read()
    if r.url.path.startswith("/sps/login/methods2/"):
        raise AuthError("Mos ID требует второй фактор (СМС). Войдите в браузере и обновите токен вручную.")

    tok = ref = None
    for rr in (*r.history, r):
        tok = rr.cookies.get("aupd_token") or tok
        ref = rr.cookies.get("aupd_refresh_token") or ref
    for c in session.cookie_jar:
        if c.key == "aupd_token":
            tok = c.value
        elif c.key == "aupd_refresh_token":
            ref = c.value
    if not tok or not ref:
        raise AuthError("МЭШ не вернул токены после QR-входа")
    return tok, ref


def _url(u: str):
    from yarl import URL
    return URL(u)


async def _sleep(sec: float):
    import asyncio
    await asyncio.sleep(sec)

