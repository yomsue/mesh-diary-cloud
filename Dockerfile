# Облачный образ «МЭШ Дневник»: xray (RU-узел) + Mini App + Telegram-бот.
#
# Почему xray: МЭШ (school.mos.ru) отвечает только российским IP — из Франкфурта,
# Орегона и других зарубежных сетей TCP-соединение просто не устанавливается
# (проверено через check-host.net: 12 из 12 зарубежных узлов не достучались).
# Поэтому в контейнере поднимается xray с российским узлом из подписки, а Python
# ходит в МЭШ через локальный http-прокси 127.0.0.1:1080 (env MESH_PROXY).
#
# Переменные окружения:
#   TG_BOT_TOKEN            — токен бота (BotFather)
#   PUBLIC_URL              — публичный https-адрес сервиса (нужен для webhook и Mini App)
#   WEB_KEY                 — ключ доступа к Mini App (?k=...)
#   WEBHOOK_SECRET          — необязательно; по умолчанию sha256("mesh-diary:"+token)[:24]
#   UPSTASH_REDIS_REST_URL  — Upstash Redis REST URL (хранение users.json/.secrets.json)
#   UPSTASH_REDIS_REST_TOKEN
#   XRAY_CONFIG_B64         — base64 JSON-конфига xray (RU-узел, http-inbound 1080)
#   MESH_PROXY              — по умолчанию http://127.0.0.1:1080

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=7860 \
    MESH_WEB_PORT=7860 \
    MESH_PROXY=http://127.0.0.1:1080 \
    XRAY_VERSION=26.11.9

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl unzip ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Xray-core (официальный релиз XTLS/Xray-core, linux-64)
RUN curl -fsSL -o /tmp/xray.zip \
      "https://github.com/XTLS/Xray-core/releases/download/v${XRAY_VERSION}/Xray-linux-64.zip" \
 && unzip -q /tmp/xray.zip -d /usr/local/bin \
 && chmod +x /usr/local/bin/xray \
 && rm -f /tmp/xray.zip \
 && /usr/local/bin/xray version | head -1

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY meshbot ./meshbot
RUN chmod +x ./meshbot/start.sh

EXPOSE 7860

CMD ["./meshbot/start.sh"]

