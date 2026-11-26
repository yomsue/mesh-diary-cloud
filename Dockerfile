# Облачный образ «МЭШ Дневник»: Mini App + Telegram-бот в одном процессе.
#
# Локальная сборка/запуск (если появится Docker):
#   docker build -t mesh-diary .
#   docker run -p 8099:8099 -e PORT=8099 -e TG_BOT_TOKEN=... \
#     -e PUBLIC_URL=https://ваш-адрес -e UPSTASH_REDIS_REST_URL=... \
#     -e UPSTASH_REDIS_REST_TOKEN=... mesh-diary
#
# Хостинги обычно сами собирают этот Dockerfile (Mistral Studio / Koyeb / Render
# и т.п.). Порт берётся из переменной PORT, которую даёт хостинг.

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=7860 \
    MESH_WEB_PORT=7860

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY meshbot ./meshbot

EXPOSE 7860

CMD ["python", "-X", "utf8", "-m", "meshbot.cloud"]
