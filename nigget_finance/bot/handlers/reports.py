"""Отчёты, аналитика, графики, выгрузки, история операций и поиск."""
from __future__ import annotations

import re
from html import escape

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ...db.models import GROUP_LABEL, User
from ...money import ZERO
from ...services import analytics, exports, transactions
from ...services.analytics import Period, period_for, share
from ...timeutil import fmt_date, parse_date
from ..flow import expect, on_input, stop_expect
from ..ui import BTN_ANALYTICS, BTN_HISTORY, BTN_REPORTS, chunks, grid, kb, periods_kb, reply

router = Router(name="reports")

PAGE = 20


async def _send_long(event: Message | CallbackQuery, text: str, markup=None) -> None:
    parts = chunks(text)
    msg = event.message if isinstance(event, CallbackQuery) else event
    if isinstance(event, CallbackQuery):
        await event.answer()
    for i, p in enumerate(parts):
        await msg.answer(p, reply_markup=markup if i == len(parts) - 1 else None)  # type: ignore[union-attr]


def parse_period(text: str) -> Period | None:
    found = re.findall(r"\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?|\d{4}-\d{2}-\d{2}", text)
    if len(found) != 2:
        return None
    a, b = parse_date(found[0]), parse_date(found[1])
    if a is None or b is None:
        return None
    if a > b:
        a, b = b, a
    return Period(a, b, "Период")


async def resolve_period(cb: CallbackQuery, state: FSMContext, code: str, target: str) -> Period | None:
    """Период из кода кнопки; для произвольного — просим ввести даты."""
    if code == "custom":
        await expect(state, "custom_period", target=target)
        await reply(cb, "Введите период: <code>01.03.2026 - 31.03.2026</code>")
        return None
    if code in analytics.PERIOD_LABEL:  # «prev_week» тоже содержит «_» — сначала именованные периоды
        return period_for(code)
    return Period.decode(code)


def export_kb(p: Period):
    enc = p.encode()
    return kb([[("📊 Excel", f"exp:xlsx:{enc}"), ("🖼 PNG", f"exp:png:{enc}"), ("📄 PDF", f"exp:pdf:{enc}")]])


# ----------------------------------------------------------------- отчёты


@router.message(F.text == BTN_REPORTS)
async def menu_reports(message: Message, state: FSMContext) -> None:
    await stop_expect(state)
    await message.answer("📑 <b>Отчёты.</b> Выберите период:", reply_markup=periods_kb("rep"))


async def send_report(event, session: AsyncSession, p: Period) -> None:
    text = await analytics.period_report_text(session, p.start, p.end, daily=p.start == p.end, title=p.label)
    await _send_long(event, text, export_kb(p))


@router.callback_query(F.data.startswith("rep:"))
async def cb_report(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    p = await resolve_period(cb, state, cb.data.split(":", 1)[1], "rep")  # type: ignore[union-attr]
    if p:
        await send_report(cb, session, p)


@router.callback_query(F.data.startswith("exp:"))
async def cb_export(cb: CallbackQuery, session: AsyncSession, user: User) -> None:
    _, fmt, enc = cb.data.split(":", 2)  # type: ignore[union-attr]
    p = Period.decode(enc)
    p.label = "Период"
    await cb.answer("Формирую файл…")
    msg = cb.message
    if fmt == "xlsx":
        data = await exports.excel_report(session, p)
        await msg.answer_document(BufferedInputFile(data, exports.export_filename("report", p, "xlsx")),  # type: ignore[union-attr]
                                  caption=f"📊 Excel: {p.title}")
    elif fmt == "pdf":
        data = await exports.pdf_report(session, p)
        await msg.answer_document(BufferedInputFile(data, exports.export_filename("report", p, "pdf")),  # type: ignore[union-attr]
                                  caption=f"📄 PDF: {p.title}")
    elif fmt == "png":
        data = await exports.chart_png(session, "summary", p)
        await msg.answer_photo(BufferedInputFile(data, "summary.png"), caption=f"🖼 Сводка: {p.title}",  # type: ignore[union-attr]
                               reply_markup=grid([(label, f"chq:{k}:{enc}") for k, label in exports.CHART_KINDS
                                                  if k != "summary"], 2))


@router.callback_query(F.data.startswith("chq:"))
async def cb_chart_quick(cb: CallbackQuery, session: AsyncSession) -> None:
    _, kind, enc = cb.data.split(":", 2)  # type: ignore[union-attr]
    p = Period.decode(enc)
    await cb.answer("Строю график…")
    png = await exports.chart_png(session, kind, p)
    await cb.message.answer_photo(BufferedInputFile(png, f"{kind}.png"),  # type: ignore[union-attr]
                                  caption=f"{exports.CHART_LABEL[kind]}: {fmt_date(p.start)} — {fmt_date(p.end)}")


@on_input("custom_period")
async def input_custom_period(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    p = parse_period(message.text or "")
    if p is None:
        return await message.answer("Не понял период. Пример: <code>01.03.2026 - 31.03.2026</code>")
    await stop_expect(state)
    target = aw["target"]
    if target == "rep":
        await send_report(message, session, p)
    elif target.startswith("anp:"):
        await send_analytics(message, session, target.split(":", 1)[1], p)
    elif target.startswith("chp:"):
        await send_chart(message, session, target.split(":", 1)[1], p)
    elif target == "his":
        await send_history(message, session, p, 0)


# ----------------------------------------------------------------- аналитика


@router.message(F.text == BTN_ANALYTICS)
async def menu_analytics(message: Message, state: FSMContext) -> None:
    await stop_expect(state)
    await message.answer("📈 <b>Аналитика</b>", reply_markup=grid([
        ("🗂 По категориям", "an:cat"), ("🤝 По партнёрам", "an:par"),
        ("👷 По сотрудникам", "an:emp"), ("🔧 По сборщикам", "an:asm"),
        ("🏗 По объектам", "an:obj"), ("💰 Долги клиентов", "objdebts:0"),
        ("📊 Графики", "an:charts"), ("💳 Долги партнёрам", "debt:list"),
    ], 2))


@router.callback_query(F.data.startswith("an:"))
async def cb_analytics(cb: CallbackQuery) -> None:
    kind = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    if kind == "charts":
        return await reply(cb, "Выберите график:", grid([(label, f"ch:{k}") for k, label in exports.CHART_KINDS], 2))
    await reply(cb, "Выберите период:", periods_kb(f"anp:{kind}"))


@router.callback_query(F.data.startswith("anp:"))
async def cb_analytics_period(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    _, kind, code = cb.data.split(":", 2)  # type: ignore[union-attr]
    p = await resolve_period(cb, state, code, f"anp:{kind}")
    if p:
        await send_analytics(cb, session, kind, p)


def _period_head(title: str, p: Period) -> list[str]:
    return [f"<b>{title}</b>", f"{escape(p.label)} · {fmt_date(p.start)} — {fmt_date(p.end)}", ""]


def _share_line(label: str, t: dict, total: dict) -> str:
    """«Партнёры — −1 300 $ (72%) · −12 450 000 сум (100%)»: сумма со знаком и доля в своей валюте."""
    parts = [f"{analytics.signed(t[c], c, '−')} ({share(t[c], total[c])})" for c in ("USD", "UZS") if t.get(c)]
    return f"{label} — " + " · ".join(parts)


async def send_analytics(event, session: AsyncSession, kind: str, p: Period) -> None:
    if kind == "obj":
        from .objects import objects_report_text

        return await _send_long(event, await objects_report_text(session, p), export_kb(p))
    lines: list[str] = []
    tot = await analytics.totals(session, p.start, p.end)
    if kind == "cat":
        lines += _period_head("Расходы по категориям", p)
        groups = await analytics.by_group(session, p.start, p.end)
        for g, t in groups.items():
            lines.append(_share_line(f"<b>{GROUP_LABEL[g]}</b>", t, tot))
            if g == "other":
                for gg, name, tt, cnt in await analytics.by_category(session, p.start, p.end):
                    if gg == "other":
                        lines.append(f"    {escape(name)} — {analytics.fmt_out(tt)} ({cnt})")
        if not groups:
            lines.append("<i>Расходов за период нет</i>")
        else:
            lines += ["", "<b>Всего расходов</b>",
                      analytics.ledger_block([(c, analytics.signed(v, c, "−")) for c, v in tot.items() if v])]
    elif kind in ("par", "emp", "asm"):
        person = {"par": "partner", "emp": "employee", "asm": "assembler"}[kind]
        title = {"par": "Выплаты партнёрам", "emp": "Выплаты сотрудникам", "asm": "Выплаты сборщикам"}[kind]
        rows = await analytics.by_person(session, person, p.start, p.end)
        lines += _period_head(title, p)
        total: dict = {}
        for _name, t, _cnt in rows:
            for c, v in t.items():
                total[c] = total.get(c, ZERO) + v
        for i, (name, t, cnt) in enumerate(rows, 1):
            lines.append(_share_line(f"{i}. {escape(name)}", t, total) + f" · {cnt} опер.")
        if not rows:
            lines.append("<i>Выплат за период нет</i>")
        else:
            lines += ["", analytics.ledger_block([(c, analytics.signed(v, c, "−")) for c, v in total.items() if v],
                                                 None)]
        if person == "partner" and rows:
            monthly = await analytics.by_person_monthly(session, "partner", p.start, p.end)
            months = sorted({m for v in monthly.values() for m in v})
            if len(months) > 1:
                lines += ["", "<b>Динамика по месяцам</b>"]
                for name, _t, _c in rows[:10]:
                    lines.append(f"{escape(name)}: " + "; ".join(
                        f"{m[5:]}.{m[2:4]} {analytics.fmt_out(monthly[name][m])}" for m in months if m in monthly[name]))
    await _send_long(event, "\n".join(lines), export_kb(p))


@router.callback_query(F.data.startswith("ch:"))
async def cb_chart_kind(cb: CallbackQuery) -> None:
    kind = cb.data.split(":", 1)[1]  # type: ignore[union-attr]
    await reply(cb, f"{exports.CHART_LABEL[kind]} — выберите период:", periods_kb(f"chp:{kind}"))


@router.callback_query(F.data.startswith("chp:"))
async def cb_chart_period(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    _, kind, code = cb.data.split(":", 2)  # type: ignore[union-attr]
    p = await resolve_period(cb, state, code, f"chp:{kind}")
    if p:
        await cb.answer("Строю график…")
        await send_chart(cb.message, session, kind, p)


async def send_chart(message: Message, session: AsyncSession, kind: str, p: Period) -> None:
    png = await exports.chart_png(session, kind, p)
    await message.answer_photo(BufferedInputFile(png, f"{kind}.png"), caption=f"{exports.CHART_LABEL[kind]}: {p.title}")


# ----------------------------------------------------------------- история и поиск


@router.message(F.text == BTN_HISTORY)
async def menu_history(message: Message, state: FSMContext) -> None:
    await stop_expect(state)
    await message.answer(
        "📜 <b>История операций.</b> Выберите период или найдите операцию.\n"
        "Открыть операцию: <code>/op_123</code>. Запись задним числом: /backdate",
        reply_markup=periods_kb("his", [[("🔎 Поиск по имени, партнёру, сумме, дате", "hsearch:0")]]),
    )


@router.callback_query(F.data.startswith("his:"))
async def cb_history(cb: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    p = await resolve_period(cb, state, cb.data.split(":", 1)[1], "his")  # type: ignore[union-attr]
    if p:
        await send_history(cb, session, p, 0)


@router.callback_query(F.data.startswith("hisp:"))
async def cb_history_page(cb: CallbackQuery, session: AsyncSession) -> None:
    _, enc, page = cb.data.split(":", 2)  # type: ignore[union-attr]
    await send_history(cb, session, Period.decode(enc), int(page), edit=True)


async def send_history(event, session: AsyncSession, p: Period, page: int, edit: bool = False) -> None:
    total = await transactions.count_transactions(session, p.start, p.end, include_cancelled=True)
    txs = await transactions.list_transactions(session, p.start, p.end, include_cancelled=True, limit=PAGE,
                                               offset=page * PAGE)
    pages = max(1, (total + PAGE - 1) // PAGE)
    lines = [f"<b>История операций · {fmt_date(p.start)} — {fmt_date(p.end)}</b>",
             f"Всего {total} · страница {page + 1} из {pages}", ""]
    for tx in txs:
        lines.append(analytics.tx_line(tx, with_date=True) + f"  /op_{tx.id}")
    if not txs:
        lines.append("<i>Операций нет</i>")
    nav = []
    if page > 0:
        nav.append(("⬅️", f"hisp:{p.encode()}:{page - 1}"))
    if page + 1 < pages:
        nav.append(("➡️", f"hisp:{p.encode()}:{page + 1}"))
    rows = [nav] if nav else []
    rows.append([("📊 Excel за период", f"exp:xlsx:{p.encode()}")])
    await reply(event, "\n".join(lines), kb(rows), edit=edit)


@router.callback_query(F.data == "hsearch:0")
async def cb_search(cb: CallbackQuery, state: FSMContext) -> None:
    await expect(state, "search")
    await reply(cb, "🔎 Введите имя, партнёра, объект, сумму (например <code>450000</code>) или дату (<code>12.03.2026</code>):",
                edit=False)


@on_input("search")
async def input_search(message: Message, state: FSMContext, session: AsyncSession, user: User, aw: dict) -> None:
    await stop_expect(state)
    await do_search(message, session, message.text or "")


async def do_search(message: Message, session: AsyncSession, query: str) -> None:
    txs = await transactions.search_transactions(session, query, 40)
    lines = [f"<b>Поиск: {escape(query)}</b>", f"Найдено: {len(txs)}", ""]
    for tx in txs:
        lines.append(analytics.tx_line(tx, with_date=True) + f"  /op_{tx.id}")
    if not txs:
        lines.append("<i>Ничего не найдено</i>")
    await _send_long(message, "\n".join(lines))


@router.message(F.text.startswith("/find"))
async def cmd_find(message: Message, session: AsyncSession) -> None:
    query = (message.text or "").removeprefix("/find").strip()
    if not query:
        return await message.answer("Использование: <code>/find Aluframe</code>")
    await do_search(message, session, query)

