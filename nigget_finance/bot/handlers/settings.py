"""Настройки: курс валют, счета, подкатегории, пользователи, уведомления, резервные копии, журнал аудита."""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import (
    ACCOUNT_KIND_LABEL,
    ROLE_LABEL,
    Account,
    AuditLog,
    Category,
    ExchangeRate,
    Role,
    User,
)
from ...money import ZERO, fmt_money, fmt_number, to_decimal
from ...services import audit, backup, cash, ledger
from ...services import settings as cfg
from ...timeutil import fmt_date, fmt_dt, today
from ..flow import expect, on_input, stop_expect
from ..render import h
from ..ui import BTN_SETTINGS, deny, grid, is_admin, kb, reply

router = Router(name="settings")


@router.message(F.text == BTN_SETTINGS)
async def menu_settings(message: Message, state: FSMContext, user: User) -> None:
    await stop_expect(state)
    await show_settings(message, user)


async def show_settings(event, user: User) -> None:
    buttons = [("💱 Курс валют", "set:rate"), ("🏦 Счета", "set:acc"), ("🗂 Подкатегории", "set:cat"),
               ("🔁 Регулярные платежи", "rec:list:0"), ("🔔 Мои уведомления", "set:mynotify")]
    if is_admin(user):
        buttons += [("👥 Пользователи", "set:users"), ("⏰ Время уведомлений", "set:notify"),
                    ("💾 Резервные копии", "set:backup"), ("📜 Журнал аудита", "set:audit")]
    await reply(event, f"⚙️ <b>Настройки</b>\nВы: {h(user.display)} — {ROLE_LABEL[Role(user.role)]}", grid(buttons, 2))


@router.callback_query(F.data.startswith("set:"))
async def cb_settings(cb: CallbackQuery, state: FSMContext, session: AsyncSession, user: User, bot: Bot) -> None:
    parts = cb.data.split(":")  # type: ignore[union-attr]
    action = parts[1]
    admin_only = {"users", "notify", "backup", "audit", "rate_set", "rate_cbu", "rate_auto", "acc_add", "acc_toggle", "acc_default", "cat_add",
                  "cat_toggle", "user_role", "user_toggle", "user_add", "notify_set", "auto_open", "backup_now", "restore",
                  "restore_ok", "acc_card"}
    if action in admin_only and not is_admin(user):
        return await deny(cb)

    if action == "home":
        return await show_settings(cb, user)

    if action == "rate":
        rates = (await session.scalars(select(ExchangeRate).order_by(ExchangeRate.effective_date.desc(),
                                                                       ExchangeRate.id.desc()).limit(10))).all()
        lines = ["💱 <b>Курс валют</b> (сум за 1 $)", "Используется только для отображения общего эквивалента. "
                 "Исторические операции не пересчитываются.", ""]
        lines += [f"• {fmt_date(r.effective_date)}: {fmt_number(r.rate)}" + (" — ЦБ" if r.author_id is None else " — вручную")
                  for r in rates] or ["Курс не задан."]
        from ...services import rates as rates_srv

        auto = await rates_srv.auto_enabled(session)
        lines += ["", "Автоматически каждое утро с сайта ЦБ Узбекистана (cbu.uz): " + ("<b>включено</b>" if auto else "выключено")]
        rows = []
        if is_admin(user):
            rows = [[("🔄 Загрузить курс ЦБ сейчас", "set:rate_cbu")],
                    [("Выключить автокурс" if auto else "Включить автокурс", "set:rate_auto"),
                     ("✏️ Задать вручную", "set:rate_set")]]
        return await reply(cb, "\n".join(lines), kb(rows + [[("⬅️", "set:home")]]))
    if action == "rate_cbu":
        from ...services import rates as rates_srv

        try:
            r = await rates_srv.update_from_cbu(session, force=True)
        except Exception as e:  # noqa: BLE001 — сеть, сайт ЦБ недоступен
            return await cb.answer(f"Не удалось получить курс ЦБ: {str(e)[:150]}", show_alert=True)
        await session.commit()
        await cb.answer("Курс обновлён" if r else "Курс ЦБ на сегодня уже загружен")
        return await cb_settings_redirect(cb, state, session, user, bot, "rate")
    if action == "rate_auto":
        from ...services import rates as rates_srv

        await cfg.set_value(session, "auto_rate", "0" if await rates_srv.auto_enabled(session) else "1")
        await session.commit()
        return await cb_settings_redirect(cb, state, session, user, bot, "rate")
    if action == "rate_set":
        await expect(state, "rate_input")
        return await reply(cb, "Введите курс: сколько сум за 1 $ (например <code>12 800</code>):", edit=False)

    if action == "acc":
        accounts = await ledger.active_accounts(session, include_inactive=True)
        balances = await ledger.latest_balances(session, today())
        lines = ["🏦 <b>Денежные счета</b>", ""]
        for a in accounts:
            flags = (" ⭐ по умолчанию" if a.is_default else "") + ("" if a.is_active else " 🚫 отключён")
            lines.append(f"• {h(a.name)} — {a.currency}, {ACCOUNT_KIND_LABEL.get(a.kind, a.kind)}: "
                         f"{fmt_money(balances.get(a.id, ZERO), a.currency)}{flags}")
        buttons = [(a.name, f"set:acc_card:{a.id}") for a in accounts] if is_admin(user) else []
        extra = [[("➕ Добавить счёт", "set:acc_add")]] if is_admin(user) else []
        return await reply(cb, "\n".join(lines), grid(buttons, 2, extra + [[("⬅️", "set:home")]]))
    if action == "acc_card":
        a = await session.get(Account, int(parts[2]))
        return await reply(cb, f"Счёт «{h(a.name)}» ({a.currency}, {ACCOUNT_KIND_LABEL.get(a.kind)})", kb([  # type: ignore[union-attr]
            [("⭐ Сделать счётом по умолчанию", f"set:acc_default:{a.id}")],  # type: ignore[union-attr]
            [("🚫 Отключить" if a.is_active else "✅ Включить", f"set:acc_toggle:{a.id}")],  # type: ignore[union-attr]
            [("⬅️", "set:acc")],
        ]))
    if action == "acc_toggle":
        a = await session.get(Account, int(parts[2]))
        a.is_active = not a.is_active  # type: ignore[union-attr]
        await audit.log(session, user.id, "update", "account", a.id, after={"is_active": a.is_active})  # type: ignore[union-attr]
        await cb.answer("Готово")
        return await cb_settings_redirect(cb, state, session, user, bot, "acc")
    if action == "acc_default":
        a = await session.get(Account, int(parts[2]))
        for other in (await session.scalars(select(Account).where(Account.currency == a.currency))).all():  # type: ignore[union-attr]
            other.is_default = other.id == a.id  # type: ignore[union-attr]
        await audit.log(session, user.id, "update", "account", a.id, after={"is_default": True})  # type: ignore[union-attr]
        await cb.answer("Готово")
        return await cb_settings_redirect(cb, state, session, user, bot, "acc")
    if action == "acc_add":
        await expect(state, "account_add")
        return await reply(cb, "Новый счёт. Введите: <code>Название; валюта; тип</code>\n"
                               "Тип: нал / карта / банк / другое.\nПример: <code>Карта Humo; UZS; карта</code>",
                           edit=False)

    if action == "cat":
        cats = (await session.scalars(select(Category).where(Category.group.in_(("other", "income")))
                                      .order_by(Category.group, Category.sort))).all()
        lines = ["🗂 <b>Подкатегории</b>", ""]
        buttons = []
        for c in cats:
            g = "Расход" if c.group == "other" else "Приход"
            lines.append(f"• {g}: {h(c.name)}" + ("" if c.is_active else " 🚫")
                         + (f" — ключевые слова: {h(c.keywords)}" if c.keywords else ""))
            if is_admin(user):
                buttons.append((("🚫 " if c.is_active else "✅ ") + c.name, f"set:cat_toggle:{c.id}"))
        extra = [[("➕ Расход", "set:cat_add:other"), ("➕ Приход", "set:cat_add:income")]] if is_admin(user) else []
        return await reply(cb, "\n".join(lines), grid(buttons, 2, extra + [[("⬅️", "set:home")]]))
    if action == "cat_toggle":
        c = await session.get(Category, int(parts[2]))
        c.is_active = not c.is_active  # type: ignore[union-attr]
        await audit.log(session, user.id, "update", "category", c.id, after={"is_active": c.is_active})  # type: ignore[union-attr]
        await cb.answer("Готово")
        return await cb_settings_redirect(cb, state, session, user, bot, "cat")
    if action == "cat_add":
        await expect(state, "category_add", group=parts[2])
        return await reply(cb, "Введите название подкатегории и, через «;», ключевые слова для распознавания.\n"
                               "Пример: <code>Связь; телефон, интернет, связь</code>", edit=False)

    if action == "mynotify":
        user.notify = not user.notify
        await cb.answer("Уведомления " + ("включены" if user.notify else "выключены"), show_alert=True)
        return

    if action == "users":
        users = (await session.scalars(select(User).order_by(User.id))).all()
        lines = ["👥 <b>Пользователи</b> (доступ только по белому списку Telegram ID)", ""]
        for u in users:
            lines.append(f"• {h(u.display)} — <code>{u.telegram_id}</code> — {ROLE_LABEL[Role(u.role)]}"
                         + ("" if u.is_active else " 🚫"))
        buttons = [(f"{u.display}", f"set:user:{u.id}") for u in users]
        return await reply(cb, "\n".join(lines), grid(buttons, 2, [[("➕ Добавить пользователя", "set:user_add")],
                                                                   [("⬅️", "set:home")]]))
    if action == "user":
        u = await session.get(User, int(parts[2]))
        if not is_admin(user):
            return await deny(cb)
        rows = [[(("✔️ " if u.role == r else "") + ROLE_LABEL[r], f"set:user_role:{u.id}:{r.value}")]  # type: ignore[union-attr]
                for r in Role]
        rows.append([("🚫 Заблокировать" if u.is_active else "✅ Разблокировать", f"set:user_toggle:{u.id}")])  # type: ignore[union-attr]
        rows.append([("⬅️", "set:users")])
        return await reply(cb, f"Пользователь {h(u.display)} (<code>{u.telegram_id}</code>)", kb(rows))  # type: ignore[union-attr]
    if action in ("user_role", "user_toggle"):
        u = await session.get(User, int(parts[2]))
        if u.id == user.id:  # type: ignore[union-attr]
            return await cb.answer("Нельзя менять собственную роль/доступ.", show_alert=True)
        before = {"role": u.role, "is_active": u.is_active}  # type: ignore[union-attr]
        if action == "user_role":
            u.role = parts[3]  # type: ignore[union-attr]
        else:
            u.is_active = not u.is_active  # type: ignore[union-attr]
        await audit.log(session, user.id, "update", "user", u.id, before=before,  # type: ignore[union-attr]
                        after={"role": u.role, "is_active": u.is_active})  # type: ignore[union-attr]
        await cb.answer("Готово")
        return await cb_settings_redirect(cb, state, session, user, bot, "users")
    if action == "user_add":
        await expect(state, "user_add")
        return await reply(cb, "Введите: <code>Telegram_ID роль Имя</code>\n"
                               "Роли: admin (администратор), operator (бухгалтер/оператор), viewer (просмотр).\n"
                               "Пример: <code>123456789 operator Дильноза</code>\n"
                               "Свой ID пользователь может узнать командой /id", edit=False)

    if action == "auto_open":
        on = await cfg.get(session, cash.AUTO_OPEN, "1") != "1"
        await cfg.set_value(session, cash.AUTO_OPEN, "1" if on else "0")
        await audit.log(session, user.id, "update", "setting", None, after={cash.AUTO_OPEN: on})
        action = "notify"
    if action == "notify":
        auto = await cfg.get(session, cash.AUTO_OPEN, "1") == "1"
        o = await cfg.get(session, "open_reminder_time", "09:00")
        c = await cfg.get(session, "close_reminder_time", "20:00")
        b = await cfg.get(session, "backup_time", "23:30")
        r = await cfg.get(session, "repeat_open_reminder_minutes", "60")
        w = await cfg.get(session, "weekly_report_time", "21:00")
        from ..notify import fmt_threshold, thresholds

        limits = fmt_threshold(await thresholds(session))
        return await reply(cb, f"⏰ <b>Уведомления</b> (часовой пояс Asia/Tashkent)\n\n"
                               f"Открытие кассы: <b>{o}</b>, " + ("бот открывает сам и переносит остатки" if auto
                                                                  else "вручную, бот напоминает") + "\n"
                               f"Повтор, если касса не открыта: каждые <b>{r}</b> мин\n"
                               f"Закрытие дня и отчёт: <b>{c}</b>\nРезервная копия: <b>{b}</b>\n"
                               f"PDF за неделю по воскресеньям: <b>{w}</b>\n\n"
                               f"🔔 Администраторы сразу получают сообщение о расходе от <b>{limits}</b>, "
                               "о любой правке или отмене операции и о закрытии дня (кроме своих действий).", kb([
                                   [("Открывать кассу вручную" if auto else "Открывать кассу автоматически",
                                     "set:auto_open")],
                                   [("Открытие", "set:notify_set:open_reminder_time"),
                                    ("Закрытие", "set:notify_set:close_reminder_time")],
                                   [("Повтор (мин)", "set:notify_set:repeat_open_reminder_minutes"),
                                    ("Бэкап", "set:notify_set:backup_time")],
                                   [("Недельный PDF", "set:notify_set:weekly_report_time")],
                                   [("Порог USD", "set:notify_set:alert_usd"), ("Порог UZS", "set:notify_set:alert_uzs")],
                                   [("⬅️", "set:home")],
                               ]))
    if action == "notify_set":
        await expect(state, "notify_time", key=parts[2])
        hint = ("число минут (0 — не повторять)" if parts[2].startswith("repeat")
                else "сумму, начиная с которой расход считается крупным" if parts[2].startswith("alert")
                else "время в формате ЧЧ:ММ")
        return await reply(cb, f"Введите {hint}:", edit=False)

    if action == "backup":
        files = backup.list_backups()[:10]
        lines = ["💾 <b>Резервные копии</b>", ""]
        lines += [f"• {f.name} ({f.stat().st_size // 1024} КБ)" for f in files] or ["Копий пока нет."]
        lines.append("\nДля восстановления отправьте файл .dump с подписью /restore")
        return await reply(cb, "\n".join(lines), kb([[("💾 Создать сейчас", "set:backup_now")], [("⬅️", "set:home")]]))
    if action == "backup_now":
        await cb.answer("Создаю и проверяю копию…")
        from ..scheduler import backup_and_verify

        try:
            path, note = await backup_and_verify()
        except (backup.BackupError, FileNotFoundError) as e:
            return await cb.message.answer(f"⚠️ Ошибка резервного копирования: {h(str(e))}")  # type: ignore[union-attr]
        await audit.log(session, user.id, "backup", "database", None, after={"file": path.name, "check": note})  # type: ignore[attr-defined]
        await cb.message.answer_document(FSInputFile(path), caption=f"💾 Резервная копия {path.name}\n{note}")  # type: ignore[union-attr, attr-defined, arg-type]
        return
    if action == "restore_ok":
        data = await state.get_data()
        path = Path(data.get("restore_path") or "")
        await cb.answer("Восстанавливаю…")
        try:
            await backup.restore_backup(path)
        except (backup.BackupError, FileNotFoundError) as e:
            return await cb.message.answer(f"⚠️ Ошибка восстановления: {h(str(e))}")  # type: ignore[union-attr]
        await state.update_data(restore_path=None)
        await cb.message.answer("✅ База восстановлена из резервной копии. Перед восстановлением сделана "  # type: ignore[union-attr]
                                "страховочная копия текущего состояния.")
        return

    if action == "audit":
        logs = (await session.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(25))).unique().all()
        lines = ["📜 <b>Журнал аудита</b> (последние 25)", ""]
        for a in logs:
            ref = f" /op_{a.entity_id}" if a.entity == "transaction" and a.entity_id else ""
            lines.append(f"• {fmt_dt(a.created_at)} {h(a.user.display if a.user else 'система')}: {a.action} "
                         f"{a.entity}{' #' + str(a.entity_id) if a.entity_id else ''}{ref}"
                         + (f" — {h(a.reason)}" if a.reason else ""))
        return await reply(cb, "\n".join(lines), kb([[("⬅️", "set:home")]]))


async def cb_settings_redirect(cb, state, session, user, bot, action: str) -> None:
    cb_data = cb.model_copy(update={"data": f"set:{action}"})
    await cb_settings(cb_data, state, session, user, bot)


@on_input("rate_input")
async def input_rate(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    v = to_decimal((message.text or "").replace("сум", ""))
    if v is None or v <= 0:
        return await message.answer("Введите число, например 12 800")
    await stop_expect(state)
    r = ExchangeRate(rate=v.quantize(Decimal("0.0001")), effective_date=today(), author_id=user.id)
    session.add(r)
    await session.flush()
    await audit.log(session, user.id, "create", "exchange_rate", r.id, after={"rate": r.rate, "date": r.effective_date})
    await message.answer(f"✅ Курс сохранён: 1 $ = {fmt_number(r.rate)} сум (с {fmt_date(r.effective_date)}).")


KIND_WORDS = {"нал": "cash", "наличные": "cash", "cash": "cash", "карта": "card", "card": "card", "банк": "bank",
              "счет": "bank", "счёт": "bank", "bank": "bank", "другое": "other", "other": "other"}


@on_input("account_add")
async def input_account_add(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    parts = [p.strip() for p in (message.text or "").split(";")]
    if len(parts) < 2:
        return await message.answer("Формат: <code>Название; валюта; тип</code>")
    name, cur = parts[0], parts[1].upper().replace("$", "USD").replace("СУМ", "UZS")
    kind = KIND_WORDS.get(parts[2].lower() if len(parts) > 2 else "другое", "other")
    if cur not in ("USD", "UZS") or not name:
        return await message.answer("Валюта должна быть USD или UZS.")
    if await session.scalar(select(Account.id).where(func.lower(Account.name) == name.lower())):
        return await message.answer("Счёт с таким названием уже есть.")
    await stop_expect(state)
    a = Account(name=name, currency=cur, kind=kind, sort=100)
    session.add(a)
    await session.flush()
    await audit.log(session, user.id, "create", "account", a.id, after={"name": name, "currency": cur, "kind": kind})
    await message.answer(f"✅ Счёт «{h(name)}» ({cur}) добавлен.")


@on_input("category_add")
async def input_category_add(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    name, _, kw = (message.text or "").partition(";")
    name = name.strip()
    if not name:
        return await message.answer("Введите название.")
    if await session.scalar(select(Category.id).where(Category.group == aw["group"], Category.name == name)):
        return await message.answer("Такая подкатегория уже есть.")
    await stop_expect(state)
    c = Category(group=aw["group"], name=name, keywords=",".join(k.strip().lower() for k in kw.split(",") if k.strip()),
                 sort=90)
    session.add(c)
    await session.flush()
    await audit.log(session, user.id, "create", "category", c.id, after={"group": c.group, "name": name})
    await message.answer(f"✅ Подкатегория «{h(name)}» добавлена.")


@on_input("user_add")
async def input_user_add(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[0].isdigit() or parts[1] not in {r.value for r in Role}:
        return await message.answer("Формат: <code>123456789 operator Имя</code>")
    tg_id, role = int(parts[0]), parts[1]
    name = parts[2] if len(parts) > 2 else ""
    await stop_expect(state)
    u = await session.scalar(select(User).where(User.telegram_id == tg_id))
    if u is None:
        u = User(telegram_id=tg_id, role=role, full_name=name, is_active=True)
        session.add(u)
    else:
        u.role, u.is_active = role, True
        if name:
            u.full_name = name
    await session.flush()
    await audit.log(session, user.id, "create", "user", u.id, after={"telegram_id": tg_id, "role": role, "name": name})
    await message.answer(f"✅ Пользователь {h(name or str(tg_id))} добавлен с ролью «{ROLE_LABEL[Role(role)]}».")


@on_input("notify_time")
async def input_notify_time(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    key = aw["key"]
    text = (message.text or "").strip()
    if key.startswith("repeat"):
        if not text.isdigit():
            return await message.answer("Введите число минут.")
        value = text
    elif key.startswith("alert"):
        v = to_decimal(text.lower().replace("$", "").replace("сум", ""))
        if v is None or v <= 0:
            return await message.answer("Введите сумму числом, например 1000 или 10 000 000")
        value = str(v)
    else:
        t = cfg.parse_time(text)
        if t is None:
            return await message.answer("Формат времени: ЧЧ:ММ, например 09:00")
        value = t.strftime("%H:%M")
    await stop_expect(state)
    await cfg.set_value(session, key, value)
    await audit.log(session, user.id, "update", "setting", None, after={key: value})
    await session.commit()
    from ..scheduler import reschedule

    await reschedule()
    await message.answer(f"✅ Сохранено: {value}. Расписание обновлено.")


@router.message(Command("restore"))
@router.message(F.document & F.caption.startswith("/restore"))
async def cmd_restore(message: Message, state: FSMContext, user: User, bot: Bot) -> None:
    if not is_admin(user):
        return await deny(message)
    if message.document is None:
        return await message.answer("Отправьте файл резервной копии (.dump) с подписью /restore")
    path = backup.backup_dir() / f"upload_{message.document.file_unique_id}.dump"
    await bot.download(message.document, destination=path)
    await state.update_data(restore_path=str(path))
    await message.answer("⚠️ <b>Восстановление заменит текущие данные</b> данными из файла "
                         f"{h(message.document.file_name or '')}.\nПеред этим будет создана страховочная копия. Продолжить?",
                         reply_markup=kb([[("✅ Восстановить", "set:restore_ok"), ("❌ Отмена", "set:home")]]))

