"""Модели базы данных Nigget Finance.

Все денежные значения — NUMERIC (Decimal в Python). float не используется.
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

MONEY = Numeric(18, 2)
RATE = Numeric(18, 4)


class Base(DeclarativeBase):
    pass


class Role(StrEnum):
    ADMIN = "admin"
    OPERATOR = "operator"
    VIEWER = "viewer"


ROLE_LABEL = {Role.ADMIN: "Администратор", Role.OPERATOR: "Бухгалтер/оператор", Role.VIEWER: "Просмотр"}


class TxType(StrEnum):
    EXPENSE = "expense"
    INCOME = "income"
    TRANSFER = "transfer"


TX_TYPE_LABEL = {TxType.EXPENSE: "Расход", TxType.INCOME: "Приход", TxType.TRANSFER: "Перевод"}


class TxStatus(StrEnum):
    ACTIVE = "active"
    CANCELLED = "cancelled"


class CategoryGroup(StrEnum):
    SALARY = "salary"
    PARTNER = "partner"
    ASSEMBLER = "assembler"
    OTHER = "other"
    INCOME = "income"


GROUP_LABEL = {
    CategoryGroup.SALARY: "Зарплата",
    CategoryGroup.PARTNER: "Партнёры",
    CategoryGroup.ASSEMBLER: "Сборщики",
    CategoryGroup.OTHER: "Прочие расходы",
    CategoryGroup.INCOME: "Приход",
}
EXPENSE_GROUPS = (CategoryGroup.SALARY, CategoryGroup.PARTNER, CategoryGroup.ASSEMBLER, CategoryGroup.OTHER)


class Direction(StrEnum):
    IN = "in"
    OUT = "out"


class AccountKind(StrEnum):
    CASH = "cash"
    CARD = "card"
    BANK = "bank"
    OTHER = "other"
    ADVANCE = "advance"  # подотчёт: деньги на руках у сотрудника


ACCOUNT_KIND_LABEL = {
    AccountKind.CASH: "Наличные",
    AccountKind.CARD: "Карта",
    AccountKind.BANK: "Банковский счёт",
    AccountKind.OTHER: "Другое",
    AccountKind.ADVANCE: "Подотчёт",
}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200), default="")
    username: Mapped[str | None] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20), default=Role.OPERATOR)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    notify: Mapped[bool] = mapped_column(Boolean, default=True)

    __table_args__ = (CheckConstraint("role in ('admin','operator','viewer')", name="ck_users_role"),)

    @property
    def display(self) -> str:
        return self.full_name or (f"@{self.username}" if self.username else str(self.telegram_id))


class _PersonMixin(TimestampMixin):
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    aliases: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    @property
    def alias_list(self) -> list[str]:
        return [a.strip() for a in (self.aliases or "").split(",") if a.strip()]


class Employee(_PersonMixin, Base):
    __tablename__ = "employees"
    # оклад в месяц (может быть в обеих валютах); пусто — без фиксированного оклада
    salary_usd: Mapped[Decimal | None] = mapped_column(MONEY)
    salary_uzs: Mapped[Decimal | None] = mapped_column(MONEY)

    def salary(self, currency: str) -> Decimal | None:
        return self.salary_usd if currency == "USD" else self.salary_uzs
    __table_args__ = (Index("ux_employees_name", text("lower(name)"), unique=True),)


class Assembler(_PersonMixin, Base):
    __tablename__ = "assemblers"
    __table_args__ = (Index("ux_assemblers_name", text("lower(name)"), unique=True),)


class Partner(_PersonMixin, Base):
    __tablename__ = "partners"
    __table_args__ = (Index("ux_partners_name", text("lower(name)"), unique=True),)


class Category(TimestampMixin, Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    group: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(200))
    keywords: Mapped[str] = mapped_column(Text, default="")
    is_system: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=100)

    __table_args__ = (
        UniqueConstraint("group", "name", name="ux_categories_group_name"),
        CheckConstraint("\"group\" in ('salary','partner','assembler','other','income')", name="ck_categories_group"),
    )

    @property
    def keyword_list(self) -> list[str]:
        return [a.strip() for a in (self.keywords or "").split(",") if a.strip()]


class Account(TimestampMixin, Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    currency: Mapped[str] = mapped_column(String(3))
    kind: Mapped[str] = mapped_column(String(20), default=AccountKind.CASH)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort: Mapped[int] = mapped_column(Integer, default=100)
    # для подотчётного счёта: чьи это деньги (employee / assembler)
    holder_kind: Mapped[str | None] = mapped_column(String(20))
    holder_id: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        CheckConstraint("currency in ('USD','UZS')", name="ck_accounts_currency"),
        CheckConstraint("kind in ('cash','card','bank','other','advance')", name="ck_accounts_kind"),
    )

    @property
    def is_advance(self) -> bool:
        return self.kind == AccountKind.ADVANCE


class PartnerAccrual(TimestampMixin, Base):
    """Начисление обязательства перед партнёром (не является расходом кассы)."""

    __tablename__ = "partner_accruals"

    id: Mapped[int] = mapped_column(primary_key=True)
    partner_id: Mapped[int] = mapped_column(ForeignKey("partners.id", ondelete="RESTRICT"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    currency: Mapped[str] = mapped_column(String(3))
    accrual_date: Mapped[date] = mapped_column(Date)
    object: Mapped[str] = mapped_column(String(300), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(Text)

    partner: Mapped[Partner] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_accruals_amount_positive"),
        CheckConstraint("currency in ('USD','UZS')", name="ck_accruals_currency"),
        CheckConstraint("status in ('active','cancelled')", name="ck_accruals_status"),
    )


class Client(TimestampMixin, Base):
    """Клиент: телефон и все его объекты (заказы)."""

    __tablename__ = "clients"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    phone: Mapped[str] = mapped_column(String(50), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (Index("ux_clients_name", text("lower(name)"), unique=True),)


class WorkObject(TimestampMixin, Base):
    """Объект / заказ: доходы и расходы по нему, договор с клиентом и его долг."""

    __tablename__ = "objects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id"), index=True)
    client_name: Mapped[str] = mapped_column(String(200), default="")   # копия имени клиента — для отчётов
    client_phone: Mapped[str] = mapped_column(String(50), default="")
    contract_usd: Mapped[Decimal | None] = mapped_column(MONEY)
    contract_uzs: Mapped[Decimal | None] = mapped_column(MONEY)
    due_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="active")
    note: Mapped[str] = mapped_column(Text, default="")
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        Index("ux_objects_name", text("lower(name)"), unique=True),
        CheckConstraint("status in ('active','closed')", name="ck_objects_status"),
    )

    def contract(self, currency: str) -> Decimal | None:
        return self.contract_usd if currency == "USD" else self.contract_uzs


class Transaction(TimestampMixin, Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default=TxStatus.ACTIVE)
    op_date: Mapped[date] = mapped_column(Date, index=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), index=True)
    assembler_id: Mapped[int | None] = mapped_column(ForeignKey("assemblers.id"), index=True)
    partner_id: Mapped[int | None] = mapped_column(ForeignKey("partners.id"), index=True)
    accrual_id: Mapped[int | None] = mapped_column(ForeignKey("partner_accruals.id"), index=True)
    object: Mapped[str] = mapped_column(String(300), default="")
    object_id: Mapped[int | None] = mapped_column(ForeignKey("objects.id"), index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    exchange_rate: Mapped[Decimal | None] = mapped_column(RATE)
    is_backdated: Mapped[bool] = mapped_column(Boolean, default=False)
    raw_text: Mapped[str] = mapped_column(Text, default="")
    source_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    source_message_id: Mapped[int | None] = mapped_column(BigInteger)
    # номер строки в многострочном сообщении (одно сообщение — несколько операций)
    source_line: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)

    items: Mapped[list[TransactionItem]] = relationship(
        back_populates="transaction", cascade="all, delete-orphan", lazy="selectin", order_by="TransactionItem.id"
    )
    category: Mapped[Category | None] = relationship(lazy="joined")
    employee: Mapped[Employee | None] = relationship(lazy="joined")
    assembler: Mapped[Assembler | None] = relationship(lazy="joined")
    partner: Mapped[Partner | None] = relationship(lazy="joined")
    author: Mapped[User | None] = relationship(foreign_keys=[author_id], lazy="joined")
    files: Mapped[list[TransactionFile]] = relationship(
        back_populates="transaction", cascade="all, delete-orphan", lazy="selectin", order_by="TransactionFile.id"
    )

    __table_args__ = (
        UniqueConstraint("source_chat_id", "source_message_id", "source_line", name="ux_transactions_source_message"),
        CheckConstraint("type in ('expense','income','transfer')", name="ck_transactions_type"),
        CheckConstraint("status in ('active','cancelled')", name="ck_transactions_status"),
    )

    @property
    def counterparty(self) -> str:
        for p in (self.employee, self.assembler, self.partner):
            if p is not None:
                return p.name
        return ""

    def total(self, currency: str, direction: str | None = None) -> Decimal:
        return sum(
            (i.amount for i in self.items if i.currency == currency and (direction is None or i.direction == direction)),
            Decimal("0"),
        )


class TransactionItem(Base):
    """Валютная составляющая операции. Одна операция может содержать несколько валют/счетов."""

    __tablename__ = "transaction_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    currency: Mapped[str] = mapped_column(String(3))
    amount: Mapped[Decimal] = mapped_column(MONEY)
    direction: Mapped[str] = mapped_column(String(3))

    transaction: Mapped[Transaction] = relationship(back_populates="items")
    account: Mapped[Account] = relationship(lazy="joined")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_items_amount_positive"),
        CheckConstraint("currency in ('USD','UZS')", name="ck_items_currency"),
        CheckConstraint("direction in ('in','out')", name="ck_items_direction"),
    )


class CashDay(TimestampMixin, Base):
    """Состояние кассового дня: открыт/закрыт."""

    __tablename__ = "cash_days"

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, unique=True)
    status: Mapped[str] = mapped_column(String(20), default="open")
    carried_over: Mapped[bool] = mapped_column(Boolean, default=False)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opened_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (CheckConstraint("status in ('open','closed')", name="ck_cash_days_status"),)


class DailyBalance(TimestampMixin, Base):
    """Остаток счёта на начало дня (история открытий кассы) и итог дня."""

    __tablename__ = "daily_balances"

    id: Mapped[int] = mapped_column(primary_key=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"))
    opening_balance: Mapped[Decimal] = mapped_column(MONEY)
    # True — остаток введён вручную (факт пересчёта кассы), False — перенесён расчётным путём
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    expected_opening: Mapped[Decimal | None] = mapped_column(MONEY)
    closing_calculated: Mapped[Decimal | None] = mapped_column(MONEY)
    closing_actual: Mapped[Decimal | None] = mapped_column(MONEY)
    reason: Mapped[str | None] = mapped_column(Text)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    account: Mapped[Account] = relationship(lazy="joined")

    __table_args__ = (UniqueConstraint("day", "account_id", name="ux_daily_balances_day_account"),)


class ExchangeRate(TimestampMixin, Base):
    """Курс: сколько UZS за 1 USD. История сохраняется, старые операции не пересчитываются."""

    __tablename__ = "exchange_rates"

    id: Mapped[int] = mapped_column(primary_key=True)
    rate: Mapped[Decimal] = mapped_column(RATE)
    effective_date: Mapped[date] = mapped_column(Date, index=True)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (CheckConstraint("rate > 0", name="ck_rates_positive"),)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(50))
    entity: Mapped[str] = mapped_column(String(50))
    entity_id: Mapped[int | None] = mapped_column(Integer)
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)

    user: Mapped[User | None] = relationship(lazy="joined")

    __table_args__ = (Index("ix_audit_entity", "entity", "entity_id"),)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FsmState(Base):
    """Состояние диалога и черновики операций: переживают перезапуск бота."""

    __tablename__ = "fsm_states"

    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    state: Mapped[str | None] = mapped_column(String(200))
    data: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                        onupdate=func.now())


class TransactionFile(TimestampMixin, Base):
    """Фото чека или накладной, прикреплённое к операции (хранится в Telegram по file_id)."""

    __tablename__ = "transaction_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[str] = mapped_column(String(300))
    file_unique_id: Mapped[str] = mapped_column(String(100), default="")
    kind: Mapped[str] = mapped_column(String(20), default="photo")
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    transaction: Mapped[Transaction] = relationship(back_populates="files")


class RecurringPayment(TimestampMixin, Base):
    """Регулярный платёж: аренда, зарплата по графику. Бот напоминает в нужный день и готовит операцию."""

    __tablename__ = "recurring_payments"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    template: Mapped[str] = mapped_column(Text)  # текст операции, как его пишут боту
    day_of_month: Mapped[int | None] = mapped_column(Integer)  # 1–31 (если в месяце меньше дней — последний день)
    weekday: Mapped[int | None] = mapped_column(Integer)  # 0 = понедельник … 6 = воскресенье
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_fired_on: Mapped[date | None] = mapped_column(Date)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    __table_args__ = (
        CheckConstraint("(day_of_month is null) <> (weekday is null)", name="ck_recurring_schedule"),
        CheckConstraint("day_of_month is null or day_of_month between 1 and 31", name="ck_recurring_day"),
        CheckConstraint("weekday is null or weekday between 0 and 6", name="ck_recurring_weekday"),
    )
