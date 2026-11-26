"""Веб-версия дневника МЭШ СПО — в оформлении, похожем на «Колледж МЭШ».

Запуск:  pythonw -X utf8 -m meshbot.webapp
Открыть: http://<IP ПК>:8099/?k=<ключ>   (ключ лежит в .secrets.json -> web_key)
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qsl

import aiohttp
from aiohttp import web

from . import store
from .api import AuthError, MeshSpo, Tokens, refresh_tokens, token_left_hours
from .render import WD, room_of

ROOT = Path(__file__).resolve().parent.parent
USERS_FILE = ROOT / "users.json"
SECRETS = ROOT / ".secrets.json"
LOG = ROOT / "webapp.log"
PORT = int(os.environ.get("MESH_WEB_PORT") or 8099)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG, encoding="utf-8"), logging.StreamHandler()],
)
log = logging.getLogger("webapp")


# ------------------------------------------------------------------ данные
def load_users() -> dict[str, dict]:
    try:
        return json.loads(USERS_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


def save_users(raw: dict[str, dict]) -> None:
    USERS_FILE.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    store.push_async("users.json")


def load_owner() -> dict:
    """Первый (основной) пользователь бота."""
    raw = load_users()
    key = sorted(raw, key=lambda k: int(k))[0]
    return raw[key]


def owner_chat() -> str:
    return sorted(load_users(), key=lambda k: int(k))[0]


def bot_token() -> str:
    env = (os.environ.get("TG_BOT_TOKEN") or "").strip()
    if env:
        return env
    try:
        cfg = json.loads(SECRETS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(cfg.get("tg_bot_token") or "")


def web_key() -> str:
    env = (os.environ.get("WEB_KEY") or "").strip()
    if env:
        return env
    try:
        cfg = json.loads(SECRETS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    k = cfg.get("web_key")
    if not k:
        k = secrets.token_urlsafe(12)
        cfg["web_key"] = k
        SECRETS.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        store.push_async(".secrets.json")
    return k


def tg_user_id(init_data: str) -> int:
    """Проверяет подпись initData из Telegram и возвращает user.id (0 — неверно)."""
    token = bot_token()
    if not token or not init_data:
        return 0
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop("hash", "")
    if not got:
        return 0
    check_str = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    want = hmac.new(secret, check_str.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, got):
        log.warning("initData: подпись не совпала")
        return 0
    try:
        return int(json.loads(pairs.get("user") or "{}").get("id") or 0)
    except (ValueError, TypeError):
        return 0



_session: aiohttp.ClientSession | None = None


async def session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40))
    return _session


async def renew(chat_id: str | None = None) -> bool:
    """Продлевает сессию одного пользователя (по умолчанию — владельца)."""
    raw = load_users()
    chat_id = chat_id or owner_chat()
    data = raw.get(chat_id)
    if not data or not data.get("r"):
        return False
    s = await session()
    pair = await refresh_tokens(s, data["r"])
    if not pair:
        log.warning("chat=%s: продление отклонено МЭШ", chat_id)
        return False
    data["a"], data["r"] = pair
    data["login_at"] = time.time()
    raw[chat_id] = data
    save_users(raw)
    log.info("chat=%s: сессия продлена", chat_id)
    return True


async def maybe_renew(chat_id: str) -> None:
    """Обновляем токен только если жить ему осталось меньше 3 часов."""
    data = load_users().get(chat_id) or {}
    left = token_left_hours(data.get("a") or "")
    if left and left > 3:
        return
    await renew(chat_id)


async def mesh_call(fn, chat_id: str | None = None):
    chat_id = chat_id or owner_chat()
    data = load_users().get(chat_id)
    if not data:
        raise web.HTTPForbidden(text="этот аккаунт не подключён к боту — напиши боту /login")
    s = await session()
    try:
        await maybe_renew(chat_id)
        return await fn(s, MeshSpo_from(load_users()[chat_id]))
    except AuthError:
        log.warning("chat=%s: 401 от МЭШ — продлеваю сессию", chat_id)
        if not await renew(chat_id):
            raise web.HTTPUnauthorized(
                text="Сессия МЭШ истекла — открой бота и нажми «🔑 Вход»")
        return await fn(s, MeshSpo_from(load_users()[chat_id]))


def MeshSpo_from(d: dict) -> MeshSpo:  # noqa: N802
    return MeshSpo(Tokens(access=d.get("a") or "", refresh=d.get("r") or "",
                          login_at=float(d.get("login_at") or 0),
                          profile_id=int(d.get("profile_id") or 0),
                          person_uuid=d.get("person_uuid") or "",
                          user_id=int(d.get("user_id") or 0),
                          name=d.get("name") or ""))


# ------------------------------------------------------------------ API
def resolve(request: web.Request) -> str:
    """Кто открыл страницу: chat_id пользователя бота."""
    init = request.headers.get("X-Tg-Init") or request.query.get("tg_init") or ""
    uid = tg_user_id(init)
    if uid and str(uid) in load_users():
        return str(uid)
    if request.query.get("k") == web_key():
        return owner_chat()
    if uid:
        raise web.HTTPForbidden(text="Твой аккаунт не подключён — напиши боту /login")
    raise web.HTTPForbidden(text="нужен ключ доступа")


async def api_schedule(request: web.Request) -> web.Response:
    chat = resolve(request)
    iso = request.query.get("date") or date.today().isoformat()

    async def work(s, mesh):
        sched = await mesh.schedule(s, [iso])
        lessons = sched.get(iso, [])
        # кабинет берём из деталки занятия (в списке его нет)
        async def room(ls):
            if not ls.item_id:
                return ""
            try:
                d = await mesh._get(
                    s, f"/family/web/v1/lesson_schedule_items/{ls.item_id}",
                    {"student_id": mesh.t.profile_id, "type": "OO"})
            except Exception:  # noqa: BLE001
                return ""
            return str((d or {}).get("room_number") or (d or {}).get("room_name") or "")
        rooms = await asyncio.gather(*[room(ls) for ls in lessons])
        return [(ls, r) for ls, r in zip(lessons, rooms)]

    data = await mesh_call(work, chat)
    out = []
    for ls, r in data:
        out.append({
            "time": f"{ls.begin}–{ls.end}" if ls.begin else "",
            "subject": ls.subject or "—",
            "topic": " ".join((ls.topic or "").split()),
            "room": r or room_of(ls) or "",
            "type": ls.kind,
            "mark": ls.mark or "",
        })
    return web.json_response({"date": iso, "weekday": WD[date.fromisoformat(iso).weekday()],
                              "lessons": out})


async def api_homeworks(request: web.Request) -> web.Response:
    chat = resolve(request)
    days = int(request.query.get("days") or 14)
    today = date.today()

    async def work(s, mesh):
        return await mesh.homeworks(s, (today - timedelta(days=30)).isoformat(),
                                   (today + timedelta(days=days)).isoformat())

    items = await mesh_call(work, chat)
    out = []
    for h in items:
        out.append({"date": h.date, "subject": h.subject or "—",
                    "text": (h.text or "").strip()[:400],
                    "cdz": bool(h.cdz), "done": h.is_done,
                    "files": len(h.files or [])})
    out.sort(key=lambda x: (x["date"], x["subject"]))
    return web.json_response({"homeworks": out})


async def api_marks(request: web.Request) -> web.Response:
    chat = resolve(request)
    days = int(request.query.get("days") or 14)
    today = date.today()

    async def work(s, mesh):
        return await mesh.marks(s, (today - timedelta(days=days)).isoformat(),
                                today.isoformat())

    items = await mesh_call(work, chat)
    rows = [{"date": m.date, "subject": m.subject or "—", "value": m.value,
             "form": m.form or "", "comment": m.comment or ""} for m in items]
    rows.sort(key=lambda r: r["date"], reverse=True)
    vals = [int(r["value"]) for r in rows if str(r["value"]).isdigit()]
    avg = round(sum(vals) / len(vals), 2) if vals else 0
    return web.json_response({"marks": rows, "avg": avg, "count": len(rows)})


async def api_health(request: web.Request) -> web.Response:
    chat = resolve(request)
    users = load_users()
    payload = {"ok": True, "user": (users.get(chat) or {}).get("name", "")}
    # ?live=1 — реальный запрос в МЭШ (проверка, что из этого дата-центра
    # school.mos.ru вообще доступен; из Германии/США он иногда не отвечает)
    if request.query.get("live"):
        async def work(s, mesh):
            return await mesh.profile(s)

        try:
            prof = await mesh_call(work, chat)
            payload["mesh"] = "ok"
            payload["profile_id"] = (prof.get("profile") or {}).get("id")
            payload["name"] = (prof.get("child") or {}).get("last_name") or payload["user"]
        except Exception as exc:  # noqa: BLE001
            payload["mesh"] = f"error: {type(exc).__name__}: {exc}"[:300]
    return web.json_response(payload)


# ------------------------------------------------------------------ диагностика
async def api_diag(request: web.Request) -> web.Response:
    """Проверка сети из облака: DNS, TCP, TLS до school.mos.ru.

    Нужна, потому что часть дата-центров не может достучаться до МЭШ.
    """
    import socket
    import ssl
    import time

    out: dict = {"hosts": {}}

    async def check(host: str, port: int = 443) -> dict:
        res: dict = {}
        t0 = time.time()
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
            res["dns_ms"] = round((time.time() - t0) * 1000)
            res["ips"] = sorted({i[4][0] for i in infos})
        except Exception as exc:  # noqa: BLE001
            res["dns"] = f"error: {type(exc).__name__}: {exc}"[:200]
            return res
        ip = res["ips"][0] if res.get("ips") else host
        t1 = time.time()
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, port), 10)
            res["tcp_ms"] = round((time.time() - t1) * 1000)
            writer.close()
        except Exception as exc:  # noqa: BLE001
            res["tcp"] = f"error: {type(exc).__name__}: {exc}"[:200] or "timeout"
            return res
        t2 = time.time()
        ctx = ssl.create_default_context()
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(ip, port, ssl=ctx, server_hostname=host), 15)
            res["tls_ms"] = round((time.time() - t2) * 1000)
            writer.close()
        except Exception as exc:  # noqa: BLE001
            res["tls"] = f"error: {type(exc).__name__}: {exc}"[:200]
        return res

    for host in (request.query.get("hosts") or "school.mos.ru,api.telegram.org,login.mos.ru,api.ipify.org").split(","):
        if host.strip():
            out["hosts"][host.strip()] = await check(host.strip())
    try:
        async with session() as s:
            async with s.get("https://api.ipify.org", timeout=15) as r:
                out["egress_ip"] = (await r.text())[:40]
    except Exception as exc:  # noqa: BLE001
        out["egress_ip"] = f"error: {type(exc).__name__}"
    return web.json_response(out)


# ------------------------------------------------------------------ HTML
PAGE = """<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Колледж МЭШ</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root{
    --bg:#f2f4f8; --card:#fff; --ink:#12141a; --muted:#6b7280;
    --brand:#0f62fe; --brand2:#0b3fb0; --line:#e6e9f0; --ok:#0f9d58; --warn:#e8710a;
  }
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  body{margin:0;background:var(--bg);color:var(--ink);
       font:15px/1.45 -apple-system,"Segoe UI",Roboto,Arial,sans-serif;
       padding-bottom:74px}
  html.tg body{padding-top:var(--tg-top,0px)}
  html.tg nav{padding-bottom:calc(8px + env(safe-area-inset-bottom) + var(--tg-bot,0px))}
  header{background:linear-gradient(135deg,#101a5c,#1e2fa8 60%,#0f62fe);color:#fff;
         padding:14px 16px 12px;position:sticky;top:0;z-index:9;box-shadow:0 2px 14px rgba(16,26,92,.25)}
  .brand{display:flex;align-items:center;gap:10px}
  .logo{width:36px;height:36px;border-radius:10px;background:#fff;color:var(--brand2);
        font-weight:800;font-size:11px;letter-spacing:.3px;display:grid;place-items:center;flex:0 0 auto}
  .ttl{font-weight:700;font-size:16px}
  .sub{font-size:12px;opacity:.8;margin-top:1px}
  .tabs{display:flex;gap:6px;margin-top:12px}
  .tab{flex:1;text-align:center;padding:8px 6px;border-radius:10px;font-size:13px;
       color:#dfe4ff;background:rgba(255,255,255,.10)}
  .tab.on{background:#fff;color:var(--brand2);font-weight:700}
  main{padding:12px 12px 0}
  .card{background:var(--card);border-radius:14px;padding:12px 14px;margin-bottom:10px;
        box-shadow:0 1px 3px rgba(16,26,92,.06)}
  .row{display:flex;gap:10px;align-items:flex-start}
  .time{font-variant-numeric:tabular-nums;font-weight:700;font-size:13px;color:var(--brand);
        min-width:82px}
  .subj{font-weight:650}
  .topic{color:var(--muted);font-size:13px;margin-top:2px}
  .meta{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
  .chip{font-size:12px;padding:2px 8px;border-radius:999px;background:#eef2ff;color:#2a3b8f}
  .chip.gray{background:#f1f3f7;color:#5a6273}
  .chip.ok{background:#e7f6ec;color:#0b6b3a}
  .chip.warn{background:#fdf0e3;color:#a35200}
  .hd{display:flex;justify-content:space-between;align-items:baseline;margin:4px 2px 10px}
  .hd b{font-size:15px}
  .hd span{color:var(--muted);font-size:12px}
  .days{display:flex;gap:6px;overflow:auto;padding:2px 2px 10px;scrollbar-width:none}
  .days::-webkit-scrollbar{display:none}
  .day{flex:0 0 auto;border:1px solid var(--line);background:#fff;border-radius:11px;
       padding:7px 11px;font-size:12px;text-align:center;color:#3b4a6b}
  .day b{display:block;font-size:14px;color:var(--ink)}
  .day.on{background:var(--brand);border-color:var(--brand);color:#fff}
  .day.on b{color:#fff}
  .empty{color:var(--muted);text-align:center;padding:26px 10px}
  .mark{display:flex;align-items:center;gap:10px;padding:9px 0;border-bottom:1px solid var(--line)}
  .mark:last-child{border-bottom:0}
  .mval{width:34px;height:34px;border-radius:10px;display:grid;place-items:center;
        font-weight:800;font-size:15px;background:#eef2ff;color:#20308c}
  .mval.v5{background:#e7f6ec;color:#0b6b3a}
  .mval.v4{background:#e8f1ff;color:#0b4bb3}
  .mval.v3{background:#fdf0e3;color:#a35200}
  .mval.v2{background:#fdeaea;color:#b3261e}
  .mname{font-weight:600}
  .mform{color:var(--muted);font-size:12px}
  .avg{margin-left:auto;font-weight:800;font-size:18px;color:var(--brand2)}
  nav{position:fixed;left:0;right:0;bottom:0;background:#fff;border-top:1px solid var(--line);
      display:flex;padding:8px 6px calc(8px + env(safe-area-inset-bottom));z-index:9}
  nav div{flex:1;text-align:center;font-size:11px;color:var(--muted)}
  nav div.on{color:var(--brand);font-weight:700}
  nav i{display:block;font-size:19px;font-style:normal;margin-bottom:2px}
  .sk{height:14px;border-radius:7px;background:linear-gradient(90deg,#eef1f7,#f7f9fd,#eef1f7);
      background-size:200% 100%;animation:s 1.2s infinite}
  @keyframes s{to{background-position:-200% 0}}
</style></head>
<body>
<header>
  <div class="brand">
    <div class="logo">МЭШ</div>
    <div><div class="ttl">Колледж</div><div class="sub" id="who">дневник студента</div></div>
  </div>
  <div class="tabs">
    <div class="tab on" data-t="sch">Расписание</div>
    <div class="tab" data-t="hw">Задания</div>
    <div class="tab" data-t="mk">Отметки</div>
  </div>
</header>
<main>
  <div id="days" class="days"></div>
  <div id="content"><div class="card"><div class="sk" style="width:70%"></div>
    <div class="sk" style="width:45%;margin-top:8px"></div></div></div>
</main>
<nav>
  <div class="on" data-t="sch"><i>📅</i>Расписание</div>
  <div data-t="hw"><i>📝</i>Задания</div>
  <div data-t="mk"><i>⭐</i>Отметки</div>
</nav>
<script>
// --- Telegram Mini App ---
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
if (tg) {
  try {
    tg.ready(); tg.expand();
    if (tg.setHeaderColor) tg.setHeaderColor('#101a5c');
    if (tg.setBackgroundColor) tg.setBackgroundColor('#f2f4f8');
    if (tg.enableClosingConfirmation) tg.enableClosingConfirmation();
    const top = (tg.contentSafeAreaInset && tg.contentSafeAreaInset.top) || 0;
    const bottom = (tg.contentSafeAreaInset && tg.contentSafeAreaInset.bottom) || 0;
    if (top) document.documentElement.style.setProperty('--tg-top', top + 'px');
    if (bottom) document.documentElement.style.setProperty('--tg-bot', bottom + 'px');
    document.documentElement.classList.add('tg');
  } catch (e) { /* обычный браузер */ }
}
const K = new URLSearchParams(location.search).get('k') || '';
const INIT = (tg && tg.initData) || '';
const WD = ['Вс','Пн','Вт','Ср','Чт','Пт','Сб'];
const MO = ['янв','фев','мар','апр','мая','июн','июл','авг','сен','окт','ноя','дек'];
let tab = 'sch', sel = new Date(new URLSearchParams(location.search).get('date') || new Date());
const iso = d => d.toISOString().slice(0,10);
const esc = s => (s||'').replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
const api = p => fetch(p + (p.includes('?') ? '&' : '?') + 'k=' + encodeURIComponent(K),
  INIT ? {headers: {'X-Tg-Init': INIT}} : {}).then(r => {
  if (!r.ok) return r.text().then(t => { throw new Error(t || r.status); });
  return r.json();
});

function daysBar(){
  const box = document.getElementById('days');
  if (tab !== 'sch') { box.innerHTML = ''; return; }
  let html = '';
  for (let i = -2; i <= 9; i++){
    const d = new Date(); d.setDate(d.getDate() + i);
    const on = iso(d) === iso(sel) ? ' on' : '';
    html += `<div class="day${on}" data-d="${iso(d)}">${WD[d.getDay()]}<b>${d.getDate()} ${MO[d.getMonth()]}</b></div>`;
  }
  box.innerHTML = html;
  box.querySelectorAll('.day').forEach(el => el.onclick = () => { sel = new Date(el.dataset.d); daysBar(); render(); });
}

async function render(){
  const c = document.getElementById('content');
  try{
    if (tab === 'sch'){
      const r = await api('/api/sch?date=' + iso(sel));
      const d = new Date(r.date);
      let h = `<div class="hd"><b>${r.weekday}, ${d.getDate()} ${MO[d.getMonth()]}</b><span>${r.lessons.length} занятий</span></div>`;
      if (!r.lessons.length) h += `<div class="card"><div class="empty">Занятий нет 🎉</div></div>`;
      r.lessons.forEach((l, i) => {
        h += `<div class="card"><div class="row"><div class="time">${esc(l.time)}</div><div style="flex:1">
          <div class="subj">${esc(l.subject)}</div>
          ${l.topic ? `<div class="topic">${esc(l.topic)}</div>` : ''}
          <div class="meta">${l.room ? `<span class="chip">каб. ${esc(l.room)}</span>` : ''}
            ${l.type === 'REMOTE' ? '<span class="chip warn">дистант</span>' : ''}</div>
        </div></div></div>`;
      });
      c.innerHTML = h;
    } else if (tab === 'hw'){
      const r = await api('/api/hw?days=14');
      let h = `<div class="hd"><b>Задания</b><span>${r.homeworks.length}</span></div>`;
      if (!r.homeworks.length) h += `<div class="card"><div class="empty">Заданий нет</div></div>`;
      r.homeworks.forEach(x => {
        h += `<div class="card"><div class="subj">${esc(x.subject)}</div>
          <div class="topic">${esc(x.text || '—')}</div>
          <div class="meta"><span class="chip gray">${x.date.slice(8,10)}.${x.date.slice(5,7)}</span>
          ${x.cdz ? '<span class="chip warn">ЦДЗ</span>' : ''}
          ${x.done ? '<span class="chip ok">сдано</span>' : ''}
          ${x.files ? `<span class="chip gray">файлов: ${x.files}</span>` : ''}</div></div>`;
      });
      c.innerHTML = h;
    } else {
      const r = await api('/api/mk?days=14');
      let h = `<div class="card"><div class="hd"><b>Оценки за 14 дней</b>
        <span>${r.count} · средний <b>${r.avg}</b></span></div>`;
      if (!r.marks.length) h += `<div class="empty">Оценок нет</div>`;
      r.marks.forEach(m => {
        const v = String(m.value);
        h += `<div class="mark"><div class="mval v${v}">${v}</div>
          <div><div class="mname">${esc(m.subject)}</div>
          <div class="mform">${esc(m.form)} · ${m.date.slice(8,10)}.${m.date.slice(5,7)}</div></div></div>`;
      });
      c.innerHTML = h + '</div>';
    }
  } catch (e){
    c.innerHTML = `<div class="card"><div class="empty">Не загрузилось: ${esc(String(e.message||e))}<br>
      <small>Если написано «Сессия МЭШ истекла» — открой бота и нажми «🔑 Вход».</small></div></div>`;
  }
}

document.querySelectorAll('.tab, nav div').forEach(el => el.onclick = () => {
  tab = el.dataset.t;
  document.querySelectorAll('.tab').forEach(x => x.classList.toggle('on', x.dataset.t === tab));
  document.querySelectorAll('nav div').forEach(x => x.classList.toggle('on', x.dataset.t === tab));
  daysBar(); render();
});

api('/api/health').then(r => document.getElementById('who').textContent = r.user || 'дневник студента').catch(()=>{});
daysBar(); render();
</script></body></html>
"""


async def index(request: web.Request) -> web.Response:
    resolve(request)
    return web.Response(text=PAGE, content_type="text/html")


def app() -> web.Application:
    a = web.Application()
    a.router.add_get("/", index)
    a.router.add_get("/api/sch", api_schedule)
    a.router.add_get("/api/hw", api_homeworks)
    a.router.add_get("/api/mk", api_marks)
    a.router.add_get("/api/health", api_health)
    a.router.add_get("/api/diag", api_diag)
    return a


async def serve_probe(host: str = "0.0.0.0") -> web.AppRunner:
    """Поднимает веб программно (для облачного запуска и локальных тестов)."""
    runner = web.AppRunner(app(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, host, PORT)
    await site.start()
    return runner


def main() -> None:
    store.pull()
    log.info("веб-дневник на 0.0.0.0:%s, ключ доступа в .secrets.json", PORT)
    log.info("ссылка: http://127.0.0.1:%s/?k=%s", PORT, web_key())
    web.run_app(app(), host="0.0.0.0", port=PORT, print=None)


if __name__ == "__main__":
    main()



