"""Держит публичный https-туннель (serveo через ssh) и обновляет кнопку меню бота.

Запуск:  pythonw -X utf8 -m meshbot.tunnel
Логика:  ssh -R 80:127.0.0.1:8099 serveo.net -> парсим выданный адрес ->
         пишем mesh-bot\\tunnel-url.txt -> setChatMenuButton (web_app) -> следим за ssh,
         при обрыве поднимаем заново.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import subprocess
import sys
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / ".secrets.json"
URL_FILE = ROOT / "tunnel-url.txt"
LOG_FILE = ROOT / "tunnel.log"
PORT = 8099
SSH = r"C:\WINDOWS\System32\OpenSSH\ssh.exe"
URL_RE = re.compile(r"https://[a-z0-9.-]+\.serveousercontent\.com")

logging.basicConfig(filename=str(LOG_FILE), level=logging.INFO, encoding="utf-8",
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tunnel")


def secrets() -> dict:
    return json.loads(SECRETS.read_text(encoding="utf-8"))


def web_key() -> str:
    return secrets().get("web_key", "")


def user_chats() -> list[int]:
    """Все подключённые чаты — каждому своя кнопка меню."""
    try:
        raw = json.loads((ROOT / "users.json").read_text(encoding="utf-8-sig"))
        return [int(k) for k in raw]
    except (OSError, ValueError):
        return []


async def set_menu_button(url: str) -> None:
    """Ставим кнопку меню (слева от поля ввода) на мини-приложение."""
    cfg = secrets()
    api = f"https://api.telegram.org/bot{cfg['tg_bot_token']}/setChatMenuButton"
    payload = {"menu_button": {"type": "web_app", "text": "Дневник",
                               "web_app": {"url": url}}}
    async with aiohttp.ClientSession() as s:
        async with s.post(api, json=payload,
                          timeout=aiohttp.ClientTimeout(total=30)) as r:
            data = await r.json()
        log.info("setChatMenuButton (по умолчанию): %s", data.get("ok"))
        for chat in user_chats():
            try:
                async with s.post(api, json={"chat_id": chat, **payload},
                                  timeout=aiohttp.ClientTimeout(total=30)) as r:
                    d = await r.json()
                log.info("setChatMenuButton chat=%s: %s", chat, d.get("ok"))
            except Exception:  # noqa: BLE001
                log.warning("не смог поставить кнопку чату %s", chat)
    log.info("кнопка меню обновлена: %s", url)
    print(f"кнопка меню обновлена: {url}", flush=True)


async def run_once() -> None:
    """Один цикл: поднять ssh, дождаться адреса, обновить меню, ждать смерти ssh."""
    log.info("поднимаю туннель serveo -> 127.0.0.1:%s", PORT)
    proc = await asyncio.create_subprocess_exec(
        SSH, "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=NUL",
        "-o", "ServerAliveInterval=30", "-o", "ExitOnForwardFailure=yes",
        "-o", "LogLevel=ERROR",
        "-R", f"80:127.0.0.1:{PORT}", "serveo.net",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    url = ""
    try:
        while True:
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=120)
            except asyncio.TimeoutError:
                # serveo молчит — это нормально, туннель жив, просто ждём дальше
                if proc.returncode is not None:
                    log.warning("ssh завершился (code=%s)", proc.returncode)
                    break
                continue
            if not line:
                log.warning("ssh закрылся без адреса")
                break
            text = line.decode("utf-8", "replace").strip()
            if text:
                log.info("ssh: %s", text)
            m = URL_RE.search(text)
            if m and not url:
                url = m.group(0)
                full = f"{url}?k={web_key()}"
                URL_FILE.write_text(url + "\n", encoding="utf-8")
                log.info("адрес туннеля: %s", url)
                try:
                    await set_menu_button(full)
                except Exception:  # noqa: BLE001
                    import traceback
                    log.error("кнопка меню не обновилась:\n%s", traceback.format_exc())
    finally:
        tail = proc.returncode
        if tail is None:
            try:
                tail = await asyncio.wait_for(proc.wait(), timeout=30)
            except asyncio.TimeoutError:
                proc.kill()
                tail = -1
        log.warning("туннель остановился (code=%s)", tail)


async def main() -> None:
    if not SSH or not Path(SSH).exists():
        log.error("нет ssh.exe: %s", SSH)
        return
    log.info("старт: туннель для веб-дневника")
    while True:
        try:
            await run_once()
        except Exception:  # noqa: BLE001
            import traceback
            log.error("ошибка туннеля:\n%s", traceback.format_exc())
        await asyncio.sleep(5)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)

