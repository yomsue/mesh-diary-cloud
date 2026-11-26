"""Хранилище состояния бота: локальные файлы + зеркало в Upstash Redis.

Зачем: на бесплатном облачном хостинге (Mistral Studio / Koyce / любой контейнер)
нет постоянного диска — после перезапуска контейнер теряет users.json и
.secrets.json. Upstash даёт REST-API без клиента и без карты, поэтому:

  * при старте  — pull(): забираем файлы из Upstash в локальную папку;
  * после save  — push(): отправляем изменённый файл в Upstash.

Если переменные UPSTASH_REDIS_REST_URL / UPSTASH_REDIS_REST_TOKEN не заданы,
всё работает как раньше — только локальные файлы (ПК, локальный запуск).

Переменные окружения:
  UPSTASH_REDIS_REST_URL   — https://xxx.upstash.io
  UPSTASH_REDIS_REST_TOKEN — токен с правами записи
  MESH_STORE_PREFIX        — префикс ключей (по умолчанию "mesh:")
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ("users.json", ".secrets.json")
PREFIX = os.environ.get("MESH_STORE_PREFIX") or "mesh:"

log = logging.getLogger("store")


def configured() -> bool:
    return bool(os.environ.get("UPSTASH_REDIS_REST_URL")
                and os.environ.get("UPSTASH_REDIS_REST_TOKEN"))


def _cmd(command: list) -> object:
    url = os.environ["UPSTASH_REDIS_REST_URL"].rstrip("/")
    token = os.environ["UPSTASH_REDIS_REST_TOKEN"]
    body = json.dumps(command, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if payload.get("error"):
        raise RuntimeError(payload["error"])
    return payload.get("result")


def pull() -> bool:
    """Забирает файлы из Upstash (если там что-то есть) в локальную папку."""
    if not configured():
        log.info("Upstash не настроен — работаем на локальных файлах")
        return False
    pulled = 0
    for name in FILES:
        try:
            value = _cmd(["GET", PREFIX + name])
        except (urllib.error.URLError, RuntimeError, OSError) as exc:
            log.warning("pull %s: %s", name, exc)
            continue
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            json.loads(value)          # страховка: не портим локальный файл мусором
        except ValueError:
            log.warning("pull %s: в Upstash не JSON, пропускаю", name)
            continue
        try:
            (ROOT / name).write_text(value, encoding="utf-8")
            pulled += 1
        except OSError as exc:
            log.warning("pull %s: запись не удалась: %s", name, exc)
    log.info("Upstash: подтянуто файлов — %s", pulled)
    return pulled > 0


def push(name: str) -> bool:
    """Отправляет локальный файл в Upstash."""
    if not configured():
        return False
    path = ROOT / name
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        log.warning("push %s: чтение не удалось: %s", name, exc)
        return False
    try:
        _cmd(["SET", PREFIX + name, text])
        return True
    except (urllib.error.URLError, RuntimeError, OSError) as exc:
        log.warning("push %s: %s", name, exc)
        return False


def push_async(*names: str) -> None:
    """То же, что push(), но в фоновом потоке (не тормозим event loop)."""
    if not configured():
        return
    todo = names or FILES

    def worker() -> None:
        for name in todo:
            push(name)

    threading.Thread(target=worker, daemon=True).start()


def snapshot() -> dict:
    """Отладочная сводка для /секрет-страницы: что лежит в Upstash."""
    if not configured():
        return {"configured": False}
    out: dict = {"configured": True, "files": {}}
    for name in FILES:
        try:
            value = _cmd(["GET", PREFIX + name])
            out["files"][name] = len(value) if isinstance(value, str) else 0
        except (urllib.error.URLError, RuntimeError, OSError) as exc:
            out["files"][name] = f"ошибка: {exc}"
    return out
