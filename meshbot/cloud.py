# -*- coding: utf-8 -*-
"""Облачный запуск «всё в одном»: Mini App (aiohttp) + Telegram-бот.

Зачем: на хостинге без постоянного диска и с одним открытым портом удобно иметь
один процесс. Он поднимает веб на $PORT (Mini App для Telegram) и принимает
апдейты Telegram.

Два режима работы бота:
    * webhook  — если задан PUBLIC_URL: Telegram сам шлёт апдейты на
                 <PUBLIC_URL>/tg/<secret>, поэтому «засыпающий» хостинг
                 (Render free) просыпается от каждого сообщения;
    * polling  — если PUBLIC_URL не задан: обычный getUpdates.

Переменные окружения (задаются в панели хостинга, не в файлах):
    TG_BOT_TOKEN             — токен бота от BotFather
    PUBLIC_URL               — публичный https-адрес приложения
    WEBHOOK_SECRET           — секрет пути вебхука (необязателен, генерится)
    WEB_KEY                  — ключ доступа к вебу (?k=...), необязателен
    UPSTASH_REDIS_REST_URL   — https://xxx.upstash.io  (хранение users.json)
    UPSTASH_REDIS_REST_TOKEN — токен Upstash
    PORT                     — порт, который даёт хостинг (по умолчанию 8099)

Локальная проверка без облака:
    $env:TG_BOT_TOKEN="..."
    research\\.venv\\Scripts\\python.exe -X utf8 -m meshbot.cloud
"""

from __future__ import annotations

import os

# хостинг обычно даёт PORT; webapp читает MESH_WEB_PORT при импорте
os.environ.setdefault("MESH_WEB_PORT", os.environ.get("PORT") or "8099")

import asyncio  # noqa: E402
import hashlib  # noqa: E402
import logging  # noqa: E402

from aiohttp import web  # noqa: E402

from . import store, webapp  # noqa: E402
from .app import Bot  # noqa: E402

log = logging.getLogger("cloud")


def webhook_secret(token: str) -> str:
    """Секрет для пути вебхука: из env или детерминированно из токена."""
    return (os.environ.get("WEBHOOK_SECRET")
            or hashlib.sha256(("mesh-diary:" + token).encode()).hexdigest()[:24])


def add_webhook_route(app: web.Application, bot: Bot, secret: str) -> None:
    """Маршрут, куда Telegram присылает апдейты."""

    async def tg_update(request: web.Request) -> web.Response:
        if request.match_info.get("secret") != secret:
            raise web.HTTPForbidden(text="bad secret")
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token", "") != secret:
            raise web.HTTPForbidden(text="bad header")
        try:
            update = await request.json()
        except Exception:  # noqa: BLE001
            raise web.HTTPBadRequest(text="bad json")
        log.info("вебхук: апдейт %s", update.get("update_id"))
        asyncio.create_task(bot.dispatch(update))  # отвечаем Telegram сразу
        return web.json_response({"ok": True})

    app.router.add_post("/tg/{secret}", tg_update)
    log.info("маршрут вебхука: POST /tg/%s", secret)


async def serve_web(app: web.Application | None = None) -> web.AppRunner:
    runner = web.AppRunner(app or webapp.app(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", webapp.PORT)
    await site.start()
    log.info("веб (Mini App) слушает 0.0.0.0:%s", webapp.PORT)
    print(f"[cloud] веб на :{webapp.PORT}", flush=True)
    return runner


async def main() -> None:
    pulled = store.pull()
    log.info("состояние: Upstash %s, файлов подтянуто: %s",
             "включён" if store.configured() else "выключен", pulled)

    token = webapp.bot_token()
    public = (os.environ.get("PUBLIC_URL") or "").strip().rstrip("/")
    bot = Bot(token) if token else None

    app = webapp.app()
    secret = webhook_secret(token) if token else ""
    if bot and public:
        add_webhook_route(app, bot, secret)

    runner = await serve_web(app)
    if bot is None:
        log.error("нет TG_BOT_TOKEN — работает только веб")
        print("[cloud] нет TG_BOT_TOKEN, крутится только веб", flush=True)
        await asyncio.Event().wait()
        return
    try:
        if public:
            log.info("режим webhook, публичный адрес: %s", public)
            await bot.run_webhook(public, secret)
        else:
            log.info("режим polling (PUBLIC_URL не задан)")
            await bot.run()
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
