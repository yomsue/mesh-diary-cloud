# mesh-diary-cloud

Облачная сборка бота «МЭШ Дневник»: Telegram-бот (long polling) + Mini App
(aiohttp) в одном контейнере. Состояние (`users.json`, `.secrets.json`)
хранится в Upstash Redis, секреты передаются через переменные окружения.

## Переменные окружения

| Переменная | Назначение |
|---|---|
| `TG_BOT_TOKEN` | токен бота от BotFather |
| `PUBLIC_URL` | публичный https-адрес приложения (для Mini App) |
| `WEB_KEY` | ключ доступа к вебу (`?k=...`) |
| `UPSTASH_REDIS_REST_URL` | `https://xxx.upstash.io` |
| `UPSTASH_REDIS_REST_TOKEN` | токен Upstash |
| `PORT` | порт, который даёт хостинг |

## Запуск

```
docker build -t mesh-diary .
docker run -p 8099:8099 -e PORT=8099 -e TG_BOT_TOKEN=... mesh-diary
```

Секретов и данных дневника в репозитории нет — они приходят только из env.
