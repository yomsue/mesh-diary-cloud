# -*- coding: utf-8 -*-
"""Форматирование данных дневника в сообщения Telegram."""
from __future__ import annotations

import html
import re
from datetime import date, datetime, timedelta

from .api import Homework, Lesson, Mark

WD = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
          "августа", "сентября", "октября", "ноября", "декабря"]

KIND = {"NORMAL": "", "REMOTE": " 🌐", "ELECTRONIC": " 💻"}


def _d(iso: str) -> date | None:
    try:
        return datetime.strptime(iso[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def ru_date(iso: str, today: date | None = None) -> str:
    d = _d(iso)
    if not d:
        return iso or "—"
    base = f"{WD[d.weekday()]}, {d.day} {MONTHS[d.month - 1]}"
    t = today or date.today()
    if d == t:
        return "Сегодня, " + base
    if d == t + timedelta(days=1):
        return "Завтра, " + base
    return base


def e(s: str) -> str:
    return html.escape(str(s or ""), quote=False)


_ROOM = re.compile(r"каб\.?\s*([0-9]+[0-9A-Za-zА-Яа-я/\-]*)", re.IGNORECASE)


def room_of(lesson: Lesson) -> str | None:
    for src in (lesson.group, lesson.subject):
        m = _ROOM.search(src or "")
        if m:
            return m.group(1)
    return None


def fmt_day(iso: str, lessons: list[Lesson], title: str | None = None) -> str:
    head = f"<b>📅 {e(title or ru_date(iso))}</b>"
    if not lessons:
        return head + "\n\nЗанятий нет 🎉"
    lines = [head, ""]
    for i, l in enumerate(lessons, 1):
        room = room_of(l)
        line = f"<b>{i}. {l.begin}–{l.end}</b> · {e(l.subject)}{KIND.get(l.kind, '')}"
        if room:
            line += f" — каб. {e(room)}"
        if l.mark:
            line += f"  [{e(l.mark)}]"
        lines.append(line)
        if l.topic and l.topic.strip().lower() != (l.subject or "").strip().lower():
            lines.append(f"      {e(l.topic[:160])}")
    return "\n".join(lines)


def fmt_week(sched: dict[str, list[Lesson]], start: str) -> str:
    d0 = _d(start)
    if not d0:
        return fmt_day(start, sched.get(start, []))
    parts = [f"<b>📅 Неделя {d0.day} {MONTHS[d0.month - 1]} — "
             f"{(d0 + timedelta(days=6)).day} {MONTHS[(d0 + timedelta(days=6)).month - 1]}</b>"]
    for i in range(7):
        day = (d0 + timedelta(days=i)).isoformat()
        lessons = sched.get(day) or []
        if not lessons:
            continue
        parts.append("")
        parts.append(f"<b>▸ {e(ru_date(day))}</b>")
        for l in lessons:
            room = room_of(l)
            row = f"  {l.begin}–{l.end} {e(l.subject)}"
            if room:
                row += f" (каб. {e(room)})"
            parts.append(row)
    if len(parts) == 1:
        parts.append("\nЗанятий на этой неделе нет.")
    return "\n".join(parts)


def _hw_body(h: Homework) -> list[str]:
    out = []
    text = (h.text or "").strip()
    if text:
        out.append(e(text[:400]) + ("…" if len(text) > 400 else ""))
    for m in h.cdz:
        title = m.get("title") or m.get("type_name") or "ЦДЗ"
        out.append(f"🧪 <b>Тест:</b> {e(title[:200])}")
    for u in h.files[:3]:
        out.append(f"📎 {e(u.split('/')[-1][:80])}")
    return out


def fmt_homeworks(items: list[Homework], title: str) -> str:
    if not items:
        return f"<b>📝 {e(title)}</b>\n\nПусто — заданий нет."
    blocks = [f"<b>📝 {e(title)}</b>", f"<i>записей: {len(items)}</i>"]
    for h in items:
        icon = "✅" if h.is_done else "🔴"
        when = f"{_d(h.date).strftime('%d.%m') if _d(h.date) else h.date}"
        subj = e(h.subject)
        t = ""
        if h.task_time and len(h.task_time) >= 16:
            t = f" · к {h.task_time[11:16]}"
        blocks.append("")
        blocks.append(f"{icon} <b>{when}{t}</b> · {subj}")
        for line in _hw_body(h):
            blocks.append("   " + line)
    return "\n".join(blocks)


def fmt_marks(items: list[Mark], title: str) -> str:
    if not items:
        return f"<b>⭐ {e(title)}</b>\n\nОценок нет."
    groups: dict[str, list[Mark]] = {}
    for m in items:
        groups.setdefault(m.subject, []).append(m)
    head = [f"<b>⭐ {e(title)}</b>"]
    vals = [m.value for m in items if m.value.isdigit()]
    if vals:
        head.append(f"<i>оценок: {len(vals)} · средний: {sum(map(int, vals)) / len(vals):.2f}</i>")
    rows = sorted(groups.items(), key=lambda kv: -len(kv[1]))
    for subj, lst in rows:
        marks = " ".join(m.value for m in lst)
        head.append("")
        head.append(f"<b>{e(subj)}</b> — {marks}")
        last = lst[0]
        head.append(f"   <i>{e(last.form)} · {_d(last.date).strftime('%d.%m') if _d(last.date) else last.date}</i>")
    return "\n".join(head)


def fmt_marks_avg(items: list[Mark], title: str) -> str:
    groups: dict[str, list[int]] = {}
    for m in items:
        if m.value.isdigit():
            groups.setdefault(m.subject, []).append(int(m.value))
    if not groups:
        return "<b>⭐ Средний балл</b>\n\nНет числовых оценок."
    total = [v for vs in groups.values() for v in vs]
    lines = [f"<b>⭐ Средний балл — {sum(total) / len(total):.2f}</b>",
             f"<i>оценок: {len(total)}</i>", ""]
    for subj, vs in sorted(groups.items(), key=lambda kv: -sum(kv[1]) / len(kv[1])):
        lines.append(f"{sum(vs) / len(vs):.2f} · {e(subj)} ({len(vs)})")
    return "\n".join(lines)


def fmt_cdz(items: list[Homework], today: date | None = None) -> str:
    t = today or date.today()
    rows = [h for h in items if h.cdz]
    if not rows:
        return "<b>🧪 ЦДЗ</b>\n\nЦифровых домашних заданий не найдено."
    past = [h for h in rows if (_d(h.date) or t) < t and not h.is_done]
    nxt = [h for h in rows if (_d(h.date) or t) >= t]
    lines = [f"<b>🧪 Цифровые домашние задания</b>", f"<i>всего: {len(rows)}</i>"]
    if past:
        lines.append("")
        lines.append("<b>❗ Не сданы (прошедшие):</b>")
        for h in past[:10]:
            title = "; ".join(m.get("title") or m.get("type_name") or "ЦДЗ" for m in h.cdz)
            lines.append(f"• {_d(h.date).strftime('%d.%m')} {e(h.subject)} — {e(title[:120])}")
    if nxt:
        lines.append("")
        lines.append("<b>⏳ Впереди:</b>")
        for h in nxt[:10]:
            title = "; ".join(m.get("title") or m.get("type_name") or "ЦДЗ" for m in h.cdz)
            when = f"{_d(h.date).strftime('%d.%m')}" if _d(h.date) else h.date
            lines.append(f"• {when} {e(h.subject)} — {e(title[:120])}")
    lines.append("")
    lines.append('<a href="https://school.mos.ru/spo/diary/homeworks/homeworks">Открыть дневник →</a>')
    return "\n".join(lines)


def split_text(text: str, limit: int = 3800) -> list[str]:
    """Разбить длинный текст по строкам, не разрывая HTML-теги."""
    if len(text) <= limit:
        return [text]
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit:
            chunks.append(cur.rstrip())
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur.rstrip())
    return chunks
