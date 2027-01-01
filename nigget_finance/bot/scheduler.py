"""Запланированные уведомления: открытие кассы, повторные напоминания, закрытие дня, резервная копия."""
from __future__ import annotations

import logging
from html import escape
from datetime import datetime, timedelta

from aiogram import Bot
from aiogram.types import FSInputFile
from apscheduler.events import EVENT_JOB_ERROR, JobExecutionEvent
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from ..config import get_settings
from ..db.models import Role, User
from ..db.session import session_scope
from ..services import analytics, backup, cash, ledger
from ..services import settings as cfg
from ..services.transactions import get_cash_day
from ..timeutil import fmt_date, now, today
from .ui import chunks, kb

log = logging.getLogger(__name__)

_scheduler: AsyncIOScheduler | None = None
_bot: Bot | None = None


async def _recipients(roles=(Role.ADMIN, Role.OPERATOR)) -> list[int]:
    async with session_scope() as s:
        rows = (await s.scalars(select(User).where(User.is_active.is_(True), User.notify.is_(True),
                                                   User.role.in_([r.value for r in roles])))).all()
        return [u.telegram_id for u in rows]


async def _send(chat_ids: list[int], text: str, markup=None) -> None:
    assert _bot is not None
    for cid in chat_ids:
        try:
            for i, part in enumerate(chunks(text)):
                await _bot.send_message(cid, part, reply_markup=markup if i == len(chunks(text)) - 1 else None)
        except Exception as e:  # noqa: BLE001 — пользователь мог заблокировать бота
            log.warning("Не удалось отправить уведомление %s: %s", cid, e)


async def auto_open_cash() -> bool:
    """Касса открывается сама: остатки переносятся с прошлого дня, приходит одно сообщение.
    Вызывается в час открытия и при запуске бота, если он в этот час не работал."""
    from ..money import fmt_money

    async with session_scope() as s:
        open_t = await cfg.get_time(s, "open_reminder_time", "09:00")
        close_t = await cfg.get_time(s, "close_reminder_time", "20:00")
        if not open_t <= now().time().replace(second=0, microsecond=0) < close_t:
            return False
        if await cash.auto_open(s, today()) is None:
            return False
        opening = await ledger.opening_balances(s, today())
        rows = [(a.name, fmt_money(opening[a.id][0], a.currency)) for a in await ledger.cash_accounts(s)
                if opening.get(a.id, (0, False))[0]]
    text = (f"☀️ Доброе утро! Касса на {fmt_date(today())} открыта, остатки перенесены.\n"
            + (analytics.ledger_block(rows) if rows else "Остатки нулевые."))
    await _send(await _recipients((Role.ADMIN,)), text + "\nЕсли в кассе другая сумма, исправьте остаток.",
                kb([[("✍️ Исправить остаток", "corr:start")]]))
    await _send(await _recipients((Role.OPERATOR,)), text + "\nЕсли в кассе другая сумма, скажите администратору.")
    return True


async def remind_open(repeat: bool = False) -> None:
    """Автооткрытие; если оно выключено или невозможно — напоминание открыть кассу вручную."""
    if await auto_open_cash():
        return
    async with session_scope() as s:
        cd = await get_cash_day(s, today())
        if cd is not None:
            return
        if repeat:
            open_t = await cfg.get_time(s, "open_reminder_time", "09:00")
            close_t = await cfg.get_time(s, "close_reminder_time", "20:00")
            t = now().time()
            if not (open_t < t < close_t):
                return
    prefix = "⏰ Напоминание: касса ещё не открыта!" if repeat else "☀️ Доброе утро!"
    await _send(await _recipients(),
                f"{prefix}\nОткройте кассу на {fmt_date(today())}: введите остатки USD/UZS или перенесите вчерашние.",
                kb([[("↪️ Перенести остатки", f"cash:carry:{today().isoformat()}")],
                    [("✍️ Ввести остатки", f"cash:enter:{today().isoformat()}")]]))


async def remind_client_debts() -> None:
    """Утром: объекты, по которым прошёл срок оплаты, а клиент ещё должен."""
    from ..money import fmt_money
    from ..services import objects

    async with session_scope() as s:
        rows = await objects.overdue(s, today())
        if not rows:
            return
        lines = ["💰 <b>Пора забрать оплату у клиентов</b>", ""]
        for f in rows:
            debt = " + ".join(fmt_money(d, c) for c in ("USD", "UZS") if (d := f.client_debt(c)) and d > 0)
            client = f" ({f.obj.client_name})" if f.obj.client_name else ""
            lines.append(f"• {f.obj.name}{client}: {debt} — срок был {fmt_date(f.obj.due_date)}")
        buttons = [[(f.obj.name[:40], f"obj:{f.obj.id}")] for f in rows[:10]]
    await _send(await _recipients((Role.ADMIN,)), "\n".join(lines), kb(buttons))


async def remind_recurring() -> None:
    """Утром: регулярные платежи, у которых сегодня срок (аренда, зарплата по графику)."""
    from ..services import recurring

    async with session_scope() as s:
        rows = await recurring.due(s, today())
        items = [(r.id, r.template) for r in rows]
        for r in rows:
            r.last_fired_on = today()
    for rid, template in items:
        await _send(await _recipients(),
                    f"🔁 <b>По графику сегодня</b>\n<code>{escape(template)}</code>\nЗаписать операцию?",
                    kb([[("📝 Записать", f"rec:go:{rid}"), ("⏭ Пропустить", f"rec:skip:{rid}")]]))


async def update_rate() -> None:
    """Утром: курс ЦБ Узбекистана (если автокурс включён)."""
    from ..services import rates

    try:
        async with session_scope() as s:
            await rates.update_from_cbu(s)
    except Exception as e:  # noqa: BLE001 — не мешаем остальной работе бота
        log.warning("Не удалось загрузить курс ЦБ: %s", e)


async def weekly_report() -> None:
    """Воскресенье: PDF за неделю (понедельник–воскресенье) — администраторам."""
    from ..services import exports
    from ..services.analytics import period_for
    from .notify import admin_ids, send

    p = period_for("week")
    p.label = "Неделя"
    async with session_scope() as s:
        pdf = await exports.pdf_report(s, p)
        ids = await admin_ids(s)
    assert _bot is not None
    await send(_bot, ids, f"📄 Отчёт за неделю: {p.title}", document=(pdf, exports.export_filename("week", p, "pdf")))


async def remind_close() -> None:
    async with session_scope() as s:
        cd = await get_cash_day(s, today())
        if cd is not None and cd.status == "closed":
            return
        text = await analytics.daily_report_text(s, today())
    await _send(await _recipients(), "🌙 Конец рабочего дня.\n\n" + text,
                kb([[("✍️ Ввести факт и закрыть", f"cash:actual:{today().isoformat()}")],
                    [("🔒 Закрыть без сверки", f"cash:close:{today().isoformat()}")]]))


async def backup_and_verify() -> tuple[object, str]:
    """Копия + проверка восстановлением во временную базу. Возвращает (путь, текст результата проверки)."""
    path = await backup.make_backup()
    try:
        result = await backup.verify_backup(path)
        note = result.summary()
        log.info("Проверка резервной копии %s: %s", path.name, note)
        if not result.ok:
            log.warning("Расхождение при проверке копии: restored=%s live=%s", result.restored, result.live)
    except Exception as e:  # noqa: BLE001
        log.exception("Резервная копия создана, но проверка восстановления не прошла")
        note = f"⚠️ Копия создана, но проверка восстановления не прошла: {str(e)[:300]}"
    return path, note


async def daily_backup() -> None:
    try:
        path, note = await backup_and_verify()
    except Exception as e:  # noqa: BLE001
        log.exception("Ошибка резервного копирования")
        await _send(await _recipients((Role.ADMIN,)), f"⚠️ Ошибка автоматического резервного копирования: {e}")
        return
    assert _bot is not None
    for cid in await _recipients((Role.ADMIN,)):
        try:
            await _bot.send_document(cid, FSInputFile(path),  # type: ignore[arg-type]
                                     caption=f"💾 Автоматическая резервная копия {path.name}\n{note}",  # type: ignore[attr-defined]
                                     disable_notification=True)
        except Exception as e:  # noqa: BLE001
            log.warning("Не удалось отправить копию %s: %s", cid, e)


async def reschedule() -> None:
    if _scheduler is None:
        return
    tz = get_settings().zone
    async with session_scope() as s:
        open_t = await cfg.get_time(s, "open_reminder_time", "09:00")
        close_t = await cfg.get_time(s, "close_reminder_time", "20:00")
        backup_t = await cfg.get_time(s, "backup_time", "23:30")
        repeat = await cfg.get_int(s, "repeat_open_reminder_minutes", 60)
        weekly_t = await cfg.get_time(s, "weekly_report_time", "21:00")
    _scheduler.remove_all_jobs()
    _scheduler.add_job(remind_open, CronTrigger(hour=open_t.hour, minute=open_t.minute, timezone=tz), id="open")
    _scheduler.add_job(remind_close, CronTrigger(hour=close_t.hour, minute=close_t.minute, timezone=tz), id="close")
    _scheduler.add_job(update_rate, CronTrigger(hour=8, minute=55, timezone=tz), id="rate")
    _scheduler.add_job(remind_recurring, CronTrigger(hour=open_t.hour, minute=open_t.minute, timezone=tz),
                       id="recurring")
    _scheduler.add_job(update_rate, "date", run_date=now() + timedelta(seconds=20), id="rate_start")
    _scheduler.add_job(auto_open_cash, "date", run_date=now() + timedelta(seconds=15), id="open_start")
    _scheduler.add_job(weekly_report, CronTrigger(day_of_week="sun", hour=weekly_t.hour, minute=weekly_t.minute,
                                                  timezone=tz), id="weekly")
    _scheduler.add_job(remind_client_debts, CronTrigger(hour=open_t.hour, minute=open_t.minute, timezone=tz),
                       id="client_debts")
    _scheduler.add_job(daily_backup, CronTrigger(hour=backup_t.hour, minute=backup_t.minute, timezone=tz), id="backup")
    if repeat > 0:
        first = datetime.combine(today(), open_t, tzinfo=tz) + timedelta(minutes=repeat)
        while first < now():
            first += timedelta(minutes=repeat)
        _scheduler.add_job(remind_open, IntervalTrigger(minutes=repeat, start_date=first, timezone=tz),
                           kwargs={"repeat": True}, id="open_repeat")
    log.info("Расписание: открытие %s, закрытие %s, бэкап %s, повтор %s мин", open_t, close_t, backup_t, repeat)


JOB_TITLES = {
    "open": "открытие кассы", "open_start": "открытие кассы", "open_repeat": "повторное напоминание об открытии кассы",
    "close": "напоминание о закрытии дня", "rate": "обновление курса ЦБ", "rate_start": "обновление курса ЦБ",
    "recurring": "напоминание о регулярных платежах", "weekly": "недельный отчёт",
    "client_debts": "напоминание о долгах клиентов", "backup": "резервное копирование",
}


def on_job_error(event: JobExecutionEvent) -> None:
    from . import alerts

    log.error("Задача %s упала", event.job_id, exc_info=event.exception)
    alerts.report_soon(f"Не выполнилась задача по расписанию: {JOB_TITLES.get(event.job_id, event.job_id)}.",
                       event.exception)


async def start(bot: Bot) -> AsyncIOScheduler:
    global _scheduler, _bot
    _bot = bot
    _scheduler = AsyncIOScheduler(timezone=get_settings().zone)
    _scheduler.add_listener(on_job_error, EVENT_JOB_ERROR)
    _scheduler.start()
    await reschedule()
    return _scheduler
