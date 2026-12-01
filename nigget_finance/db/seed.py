"""Начальное наполнение справочников (идемпотентно)."""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Account, AccountKind, Category, CategoryGroup, Partner, Role, Setting, User

DEFAULT_PARTNERS: list[tuple[str, str]] = [
    ("SPS Service", "sps,спс,sps сервис,спс сервис"),
    ("EMAN", "эман,иман"),
    ("Цех мягкой мебели", "мягк,мягкий,мягкая,мягкой,мягкое,мягкие,мягкому,мягкую,мягкая мебель,мягкой мебели,"
                          "мягкую мебель,мягкий цех,мягкая мебел,юмшоқ,юмшок,yumshoq"),
    ("Покраска", "покраска,покраску,покраски,покраске,покрасчик,покрасчику,малярка"),
    ("Aluframe", "алюфрейм,алюфрем,алюфрейм,aluframe"),
    ("Blum", "блюм,блум"),
    ("HIGOLD", "хайголд,хиголд,higold"),
]

DEFAULT_CATEGORIES: list[tuple[CategoryGroup, str, str, int]] = [
    (CategoryGroup.SALARY, "Заработная плата", "зарплата,зп,з/п,оклад,зарплату,ойлик,маош", 10),
    (CategoryGroup.PARTNER, "Оплата партнёрам", "партнер,партнёр,партнеру,партнёру", 20),
    (CategoryGroup.ASSEMBLER, "Сборщики", "сборщик,сборщику,сборка,сборку,сборщикам,монтаж,установка", 30),
    (CategoryGroup.OTHER, "Обед и питание", "обед,питание,еда,обеды,ужин,завтрак,кофе,чай,столовая,тушлик", 40),
    (CategoryGroup.OTHER, "Транспорт", "транспорт,такси,бензин,топливо,доставка,газ,метан,пропан,перевозка,машина,yandex,яндекс", 41),
    (CategoryGroup.OTHER, "Хозяйственные расходы", "хоз,хозяйственные,хозтовары,хозрасходы,уборка,канцелярия,канцтовары,вода", 42),
    (CategoryGroup.OTHER, "Комиссии", "комиссия,комиссию,комиссии,процент банка,обналичка", 43),
    (CategoryGroup.OTHER, "Возвраты", "возврат клиенту,вернули клиенту", 44),
    (CategoryGroup.OTHER, "Аренда", "аренда,аренду,аренды,ижара,ijara,ижарага", 45),
    (CategoryGroup.OTHER, "Прочее", "прочее,разное", 49),
    (CategoryGroup.INCOME, "Оплата клиента", "оплата клиента,от клиента,клиент,клиента,клиентдан,мижоз,мижоздан,mijoz,предоплата клиента,доплата клиента", 49),
    (CategoryGroup.INCOME, "Пополнение кассы", "пополнение,пополнил,пополнила,пополнили,внесение,внесли", 50),
    (CategoryGroup.INCOME, "Возврат от партнёра", "", 51),
    (CategoryGroup.INCOME, "Возврат от сотрудника", "", 52),
    (CategoryGroup.INCOME, "Прочие поступления", "", 59),
]

DEFAULT_ACCOUNTS: list[tuple[str, str, AccountKind, bool, int]] = [
    ("Наличные USD", "USD", AccountKind.CASH, True, 10),
    ("Наличные UZS", "UZS", AccountKind.CASH, True, 20),
    ("Банковская карта", "UZS", AccountKind.CARD, False, 30),
    ("Банковский счёт", "UZS", AccountKind.BANK, False, 40),
]

DEFAULT_SETTINGS: dict[str, str] = {
    "open_reminder_time": "09:00",
    "close_reminder_time": "20:00",
    "backup_time": "23:30",
    "repeat_open_reminder_minutes": "60",
    "company_name": "NIGGET FINANCE",
    "operator_edit_hours": "24",
    "alert_usd": "1000",
    "alert_uzs": "10000000",
    "weekly_report_time": "21:00",
    "auto_rate": "1",
}


async def seed(session: AsyncSession, admin_ids: list[int] | None = None) -> None:
    for name, aliases in DEFAULT_PARTNERS:
        partner = await session.scalar(select(Partner).where(func.lower(Partner.name) == name.lower()))
        if partner is None:
            session.add(Partner(name=name, aliases=aliases))
        else:
            # дополняем синонимы новыми значениями по умолчанию, не трогая добавленные вручную
            have = partner.alias_list
            missing = [a for a in aliases.split(",") if a and a not in have]
            if missing:
                partner.aliases = ",".join(have + missing)

    for group, name, keywords, sort in DEFAULT_CATEGORIES:
        exists = await session.scalar(select(Category.id).where(Category.group == group, Category.name == name))
        if not exists:
            session.add(Category(group=group, name=name, keywords=keywords, is_system=True, sort=sort))
    # слова про клиента раньше были у «Пополнения кассы» — теперь это «Оплата клиента»
    topup = await session.scalar(select(Category).where(Category.group == CategoryGroup.INCOME,
                                                        Category.name == "Пополнение кассы"))
    if topup is not None:
        kws = [k for k in topup.keyword_list if k not in ("предоплата клиента", "оплата клиента", "от клиента")]
        if kws != topup.keyword_list:
            topup.keywords = ",".join(kws)

    has_accounts = await session.scalar(select(func.count(Account.id)))
    if not has_accounts:
        for name, cur, kind, is_default, sort in DEFAULT_ACCOUNTS:
            session.add(Account(name=name, currency=cur, kind=kind, is_default=is_default, sort=sort))

    for key, value in DEFAULT_SETTINGS.items():
        if await session.get(Setting, key) is None:
            session.add(Setting(key=key, value=value))

    for tg_id in admin_ids or []:
        user = await session.scalar(select(User).where(User.telegram_id == tg_id))
        if user is None:
            session.add(User(telegram_id=tg_id, role=Role.ADMIN, full_name="Администратор"))
        elif user.role != Role.ADMIN or not user.is_active:
            user.role = Role.ADMIN
            user.is_active = True
    await session.flush()
