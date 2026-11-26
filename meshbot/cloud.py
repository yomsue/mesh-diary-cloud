# -*- coding: utf-8 -*-
"""Облачный запуск «всё в одном»: Mini App (aiohttp) + Telegram-бот (long polling).

Зачем: на хостинге без постоянного диска и с одним открытым портом удобно иметь
один процесс. Он поднимает веб на $PORT (Mini App для Telegram) и в том же
asyncio-цикле крутит getUpdates.

Переменные окружения (задаются в панели хостинга, не в файлах):
    TG_BOT_TOKEN             — токен бота от BotFather
    PUBLIC_URL               — публичный https-адрес приложения (для Mini App)
    WEB_KEY                  — ключ доступа к вебу (?k=...), необязателен
    UPSTASH_REDIS_REST_URL   — https://xxx.upstash.io  (хранение users.json)
    UPSTASH_REDIS_REST_TOKEN — токен Upstash
    PORT                     — порт, который даёт хостинг (по умолчанию 8099)

Локальная проверка без облака:
    set TG_BOT_TOKEN=...            (PowerShell: $env:TG_BOT_TOKEN="...")
    research\\.venv\\Scripts\\python.exe -X utf8 -m meshbot.cloud
"""

from __future__ import annotations

import os

# хостинг обычно даёт PORT; webapp читает MESH_WEB_PORT при импорте
os.environ.setdefault("MESH_WEB_PORT", os.environ.get("PORT") or "8099")

import asyncio  # noqa: E402
import logging  # noqa: E402

from aiohttp import web  # noqa: E402

from . import store, webapp  # noqa: E402
from .app import Bot  # noqa: E402

log = logging.getLogger("cloud")


async def serve_web() -> web.AppRunner:
    runner = web.AppRunner(webapp.app(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", webapp.PORT)
    await site.start()
    log.info("веб (Mini App) слушает 0.0.0.0:%s", webapp.PORT)
    print(f"[cloud] веб на :{webapp.PORT}, ключ {webapp.web_key()}", flush=True)
    return runner


async def main() -> None:
    pulled = store.pull()
    log.info("состояние: Upstash %s, файлов подтянуто: %s",
             "включён" if store.configured() else "выключен", pulled)

    runner = await serve_web()
    token = webapp.bot_token()
    if not token:
        log.error("нет TG_BOT_TOKEN — работает только веб")
        print("[cloud] нет TG_BOT_TOKEN, крутится только веб", flush=True)
        await asyncio.Event().wait()
    try:
        await Bot(token).run()
    finally:
        await runner.cleanup()


def main_sync() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n[cloud] остановлено")


if __name__ == "__main__":
    main_sync()
