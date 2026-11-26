# -*- coding: utf-8 -*-
"""Минимальный клиент Telegram Bot API (long polling, aiohttp)."""
from __future__ import annotations

import asyncio
import json
import socket
from typing import Any

import aiohttp

# РКН/ТСПУ иногда отдаёт «мёртвый» IP для api.telegram.org (напр. 149.154.166.110).
# Если обычный DNS не отвечает — ходим на прибитые рабочие IP (SNI остаётся api.telegram.org).
PINNED_IPS = [
    "149.154.167.220",
    "149.154.167.151",
    "149.154.175.50",
    "91.108.56.130",
    "95.161.76.100",
]


class TgError(Exception):
    pass


class _PinnedResolver(aiohttp.abc.AbstractResolver):
    def __init__(self, ip: str):
        self.ip = ip

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET):
        return [{
            "hostname": host, "host": self.ip, "port": port,
            "family": socket.AF_INET, "proto": 0, "flags": 0,
        }]

    async def close(self) -> None:
        pass


class Tg:
    def __init__(self, token: str):
        self.base = f"https://api.telegram.org/bot{token}"
        self.s: aiohttp.ClientSession | None = None
        self.ip: str | None = None  # запомненный рабочий IP

    async def __aenter__(self) -> "Tg":
        self.s = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90))
        return self

    async def __aexit__(self, *exc) -> None:
        if self.s:
            await self.s.close()

    async def _post(self, url: str, json_data: dict | None = None,
                    form: aiohttp.FormData | None = None,
                    form_factory: Any = None) -> dict:
        """POST с обходом «отравленного» DNS: сначала обычный, потом через прибитые IP."""
        def build() -> dict[str, Any]:
            if form_factory is not None:
                return {"data": form_factory()}
            return {"json": json_data} if form is None else {"data": form}

        attempts: list[str | None] = [self.ip, None] + [ip for ip in PINNED_IPS if ip != self.ip]
        last_err: Exception | None = None
        for ip in attempts:
            if ip is None:
                try:
                    async with self.s.post(url, **build()) as r:
                        return await r.json(content_type=None)
                except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                    last_err = e
                    continue
            timeout = aiohttp.ClientTimeout(total=90)
            conn = aiohttp.TCPConnector(resolver=_PinnedResolver(ip))
            try:
                async with aiohttp.ClientSession(timeout=timeout, connector=conn) as s2:
                    async with s2.post(url, **build()) as r:
                        payload = await r.json(content_type=None)
                self.ip = ip
                return payload
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                last_err = e
                continue
        raise TgError(f"сеть недоступна: {last_err}")

    async def call(self, method: str, **params: Any) -> Any:
        assert self.s is not None
        # None-параметры Telegram не понимает
        data = {k: v for k, v in params.items() if v is not None}
        payload: dict | None = None
        for _ in range(2):
            try:
                payload = await self._post(f"{self.base}/{method}", json_data=data)
                break
            except TgError:
                await asyncio.sleep(1)
        if payload is None:
            raise TgError(f"{method}: сеть недоступна")
        if not payload.get("ok"):
            raise TgError(f"{method}: {payload.get('description')} ({payload.get('error_code')})")
        return payload.get("result")

    # ------------------------------------------------------------- updates
    async def get_updates(self, offset: int | None = None, timeout: int = 50) -> list[dict]:
        r = await self.call("getUpdates", offset=offset, timeout=timeout,
                            allowed_updates=["message", "callback_query"])
        return r or []

    async def me(self) -> dict:
        return await self.call("getMe")

    # ------------------------------------------------------------- sending
    async def send(self, chat_id: int, text: str, keyboard: dict | None = None,
                   preview: bool = False) -> dict:
        return await self.call("sendMessage", chat_id=chat_id, text=text,
                               parse_mode="HTML", reply_markup=keyboard,
                               disable_web_page_preview=not preview,
                               link_preview_options=None if preview else {"is_disabled": True})

    async def send_photo(self, chat_id: int, png: bytes, caption: str = "",
                         keyboard: dict | None = None) -> dict:
        assert self.s is not None

        def form_factory() -> aiohttp.FormData:
            form = aiohttp.FormData()
            form.add_field("chat_id", str(chat_id))
            if caption:
                form.add_field("caption", caption)
                form.add_field("parse_mode", "HTML")
            if keyboard:
                form.add_field("reply_markup", json.dumps(keyboard))
            form.add_field("photo", png, filename="qr.png", content_type="image/png")
            return form

        payload = await self._post(f"{self.base}/sendPhoto", form_factory=form_factory)
        if not payload.get("ok"):
            raise TgError(f"sendPhoto: {payload.get('description')}")
        return payload["result"]

    async def edit(self, chat_id: int, message_id: int, text: str,
                   keyboard: dict | None = None) -> None:
        try:
            await self.call("editMessageText", chat_id=chat_id, message_id=message_id,
                            text=text, parse_mode="HTML", reply_markup=keyboard)
        except TgError:
            pass  # "message is not modified" и прочее — не критично

    async def answer_cb(self, cb_id: str, text: str = "") -> None:
        try:
            await self.call("answerCallbackQuery", callback_query_id=cb_id, text=text or None)
        except TgError:
            pass

    async def typing(self, chat_id: int) -> None:
        try:
            await self.call("sendChatAction", chat_id=chat_id, action="typing")
        except TgError:
            pass
