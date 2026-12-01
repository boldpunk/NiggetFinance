"""Тексты карточек: черновик операции, сохранённая операция."""
from __future__ import annotations

from decimal import Decimal
from html import escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db.models import GROUP_LABEL, TX_TYPE_LABEL, AuditLog, Transaction, TxStatus
from ..money import fmt_money, fmt_number
from ..services.draft import TxDraft
from ..services.parser import Directory
from ..services.resolver import KIND_LABEL
from ..services.transactions import NegativeWarning
from ..timeutil import fmt_date, fmt_dt, today


def h(s: str | None) -> str:
    return escape(s or "")


def draft_card(
    d: TxDraft,
    directory: Directory,
    *,
    negative: list[NegativeWarning] | None = None,
    duplicates: list[Transaction] | None = None,
    day_closed: bool = False,
    accrual_text: str = "",
) -> str:
    title = "✏️ <b>Изменение операции #%d</b>" % d.edit_tx_id if d.edit_tx_id else "📝 <b>Операция</b>"
    lines = [title, ""]
    if d.type == "transfer":
        src = directory.account(d.from_account_id)
        dst = directory.account(d.to_account_id)
        a = d.amounts[0]
        if dst and dst.kind == "advance":
            lines.append("Тип: <b>Выдача под отчёт</b> (не расход — деньги остаются у компании)")
        elif src and src.kind == "advance":
            lines.append("Тип: <b>Возврат из подотчёта</b>")
        else:
            lines.append("Тип: Перевод между счетами")
        lines.append(f"Со счёта: {h(src.name if src else '?')} — {fmt_money(a.amount, a.currency or 'USD')}")
        if dst and d.to_amount is not None:
            lines.append(f"На счёт: {h(dst.name)} — {fmt_money(d.to_amount, dst.currency)}")
        if d.exchange_rate:
            lines.append(f"Курс: 1 $ = {fmt_number(d.exchange_rate)} сум")
    else:
        lines.append(f"Тип: {TX_TYPE_LABEL.get(d.type, '?') if d.type else '?'}")
        cat = directory.category(d.category_id)
        if d.group and d.group != "income":
            label = GROUP_LABEL.get(d.group, d.group)
            if d.group == "other" and cat:
                label += f" → {cat.name}"
            lines.append(f"Категория: {h(label)}")
        elif cat:
            lines.append(f"Категория: {h(cat.name)}")
        if d.counterparty_kind and (d.counterparty_name or d.counterparty_id):
            new = " <i>(новый — будет добавлен)</i>" if not d.counterparty_id else ""
            lines.append(f"{KIND_LABEL[d.counterparty_kind]}: <b>{h(d.counterparty_name)}</b>{new}")
        for a in d.amounts:
            acc = directory.account(a.account_id)
            cur = a.currency or "?"
            amount = fmt_money(a.amount, a.currency) if a.currency else fmt_number(a.amount)
            lines.append(f"{cur}: <b>{amount}</b>" + (f" — {h(acc.name)}" if acc else "")
                         + (" <i>(из подотчёта)</i>" if acc and acc.kind == "advance" else ""))
    if d.object:
        lines.append(f"Объект: {h(d.object)}")
    if d.note:
        lines.append(f"Примечание: {h(d.note)}")
    day = d.op_date or today()
    lines.append(f"Дата: {fmt_date(day)}" + (" <i>(задним числом)</i>" if day < today() or d.is_backdated else ""))
    if accrual_text:
        lines.append(f"🔗 Зачёт в долг: {accrual_text}")
    if d.attachments:
        lines.append(f"📎 Прикреплено фото: {len(d.attachments)}")
    warns = []
    if day_closed:
        warns.append("⚠️ День закрыт — операция будет записана задним числом с пересчётом остатков.")
    for w in negative or []:
        warns.append(f"⚠️ Остаток «{h(w.account.name)}» станет отрицательным: {fmt_money(w.balance_after, w.account.currency)}")
    for t in duplicates or []:
        warns.append(f"⚠️ Похожая операция уже есть: #{t.id} от {fmt_date(t.op_date)} (/op_{t.id})")
    if warns:
        lines.append("")
        lines.extend(warns)
    return "\n".join(lines)


def tx_card(tx: Transaction) -> str:
    status = "✅ действует" if tx.status == TxStatus.ACTIVE else "❌ отменена"
    lines = [f"<b>Операция #{tx.id}</b> · {status}", ""]
    lines.append(f"Тип: {TX_TYPE_LABEL.get(tx.type, tx.type)}")
    if tx.category:
        lines.append(f"Категория: {h(GROUP_LABEL.get(tx.category.group, ''))}"
                     + (f" → {h(tx.category.name)}" if tx.category.group in ("other", "income") else ""))
    if tx.employee:
        lines.append(f"Сотрудник: <b>{h(tx.employee.name)}</b>")
    if tx.assembler:
        lines.append(f"Сборщик: <b>{h(tx.assembler.name)}</b>")
    if tx.partner:
        lines.append(f"Партнёр: <b>{h(tx.partner.name)}</b>")
    for i in tx.items:
        sign = "−" if i.direction == "out" else "+"
        lines.append(f"{i.currency}: <b>{sign}{fmt_money(i.amount, i.currency)}</b> — {h(i.account.name)}")
    if tx.exchange_rate:
        lines.append(f"Курс: 1 $ = {fmt_number(tx.exchange_rate)} сум")
    if tx.object:
        lines.append(f"Объект: {h(tx.object)}")
    if tx.note:
        lines.append(f"Примечание: {h(tx.note)}")
    if tx.accrual_id:
        lines.append(f"🔗 Оплата по начислению #{tx.accrual_id}")
    lines.append(f"Дата операции: {fmt_date(tx.op_date)}" + (" <i>(задним числом)</i>" if tx.is_backdated else ""))
    lines.append("")
    lines.append(f"Автор: {h(tx.author.display if tx.author else '—')}, создано {fmt_dt(tx.created_at)}")
    if tx.updated_at:
        lines.append(f"Изменено: {fmt_dt(tx.updated_at)} (версия {tx.version})")
    if tx.status == TxStatus.CANCELLED:
        lines.append(f"Отменена: {fmt_dt(tx.cancelled_at) if tx.cancelled_at else ''}. Причина: {h(tx.cancel_reason)}")
    if tx.raw_text:
        lines.append(f"Исходный текст: <i>{h(tx.raw_text[:200])}</i>")
    if tx.files:
        lines.append(f"📎 Фото чеков: {len(tx.files)}")
    return "\n".join(lines)


ACTION_LABEL = {
    "create": "Создание",
    "create_backdated": "Создание задним числом",
    "update": "Изменение",
    "cancel": "Отмена",
    "link_accrual": "Привязка к долгу",
}


async def tx_history(session: AsyncSession, tx_id: int) -> str:
    logs = (
        await session.scalars(
            select(AuditLog).where(AuditLog.entity == "transaction", AuditLog.entity_id == tx_id).order_by(AuditLog.id)
        )
    ).unique().all()
    lines = [f"<b>История операции #{tx_id}</b>"]
    for a in logs:
        who = a.user.display if a.user else "система"
        lines.append(f"• {fmt_dt(a.created_at)} — {ACTION_LABEL.get(a.action, a.action)} ({h(who)})"
                     + (f": {h(a.reason)}" if a.reason else ""))
        if a.action == "update" and a.before and a.after:
            diffs = []
            for key in ("op_date", "category", "counterparty", "object", "note"):
                if a.before.get(key) != a.after.get(key):
                    diffs.append(f"{key}: {h(str(a.before.get(key)))} → {h(str(a.after.get(key)))}")
            bi = [(i["currency"], i["amount"]) for i in a.before.get("items", [])]
            ai = [(i["currency"], i["amount"]) for i in a.after.get("items", [])]
            if bi != ai:
                diffs.append("суммы: " + ", ".join(f"{fmt_number(Decimal(x))} {c}" for c, x in bi)
                             + " → " + ", ".join(f"{fmt_number(Decimal(x))} {c}" for c, x in ai))
            for dline in diffs:
                lines.append(f"   ◦ {dline}")
    return "\n".join(lines)
