#!/bin/sh
# Точка входа контейнера: поднимаем xray с российским узлом и запускаем приложение.
set -e

if [ -n "$XRAY_CONFIG_B64" ]; then
  mkdir -p /tmp/xray
  printf '%s' "$XRAY_CONFIG_B64" | base64 -d > /tmp/xray/config.json
  echo "xray: конфиг $(wc -c < /tmp/xray/config.json) байт"
  /usr/local/bin/xray run -c /tmp/xray/config.json > /tmp/xray/xray.log 2>&1 &
  XRAY_PID=$!
  sleep 3
  if ! kill -0 "$XRAY_PID" 2>/dev/null; then
    echo "xray: НЕ запустился, последние строки лога:"
    tail -n 20 /tmp/xray/xray.log || true
  else
    echo "xray: запущен (pid $XRAY_PID)"
    # проверим, что прокси реально отвечает
    if curl -fsS --max-time 15 -x http://127.0.0.1:1080 https://api.ipify.org > /tmp/xray/egress.txt 2>/dev/null; then
      echo "xray: egress $(cat /tmp/xray/egress.txt)"
    else
      echo "xray: прокси не ответил при проверке egress (продолжаем)"
    fi
  fi
fi

export MESH_PROXY="${MESH_PROXY:-http://127.0.0.1:1080}"
echo "запуск приложения, MESH_PROXY=$MESH_PROXY, PORT=${PORT:-7860}"
exec python -X utf8 -m meshbot.cloud
