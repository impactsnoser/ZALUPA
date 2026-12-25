"""Подключение к базе и модели.

В продакшене используется внешний Postgres (Neon, Supabase, Railway):
переменная DATABASE_URL вида postgresql://user:pass@host/db.

Локально без DATABASE_URL приложение падает обратно на SQLite, чтобы можно
было запускать тесты и разработку без установленного Postgres.
"""

import os
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from gifts import GIFTS

from config import GETGEMS_API_KEY, STARS_PER_TON, WELCOME_STARS

TEST_TELEGRAM_ID = 123456789


def _normalize_url(raw: str) -> str:
    """Приводит строку подключения к формату SQLAlchemy async."""
    url = raw.strip()

    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    elif url.startswith("sqlite:///") and not url.startswith("sqlite+aiosqlite:///"):
        url = "sqlite+aiosqlite:///" + url[len("sqlite:///") :]

    # asyncpg ждёт ssl=... и не понимает channel_binding из Neon/Supabase.
    if url.startswith("postgresql+asyncpg://"):
        base, separator, query = url.partition("?")
        if separator:
            params = dict(parse_qsl(query))
            if "sslmode" in params:
                params["ssl"] = params.pop("sslmode")
            params.pop("channel_binding", None)
            url = base + "?" + urlencode(params)

    return url


def _database_url() -> str:
    raw = os.getenv("DATABASE_URL", "").strip()
    if raw:
        return _normalize_url(raw)

    # На Railway без DATABASE_URL лучше упасть сразу, чем тихо писать в
    # эфемерный SQLite и потерять данные при следующем деплое.
    if any(
        os.getenv(name)
        for name in ("RAILWAY_ENVIRONMENT", "RAILWAY_ENVIRONMENT_NAME", "RAILWAY_PROJECT_ID")
    ):
        raise RuntimeError(
            "DATABASE_URL не задан. Подключите внешний Postgres и добавьте "
            "переменную DATABASE_URL в настройках сервиса."
        )

    sqlite_path = (Path(__file__).parent / "app.db").as_posix()
    return f"sqlite+aiosqlite:///{sqlite_path}"


DATABASE_URL = _database_url()

_engine_kwargs: dict = {"pool_pre_ping": True}
if DATABASE_URL.startswith("postgresql"):
    _engine_kwargs.update(pool_size=10, max_overflow=10)

engine = create_async_engine(DATABASE_URL, **_engine_kwargs)
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(
        BigInteger, unique=True, index=True, nullable=False
    )
    username: Mapped[str | None] = mapped_column(String, nullable=True)
    balance_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Права админа: выдаются в панели или через ADMIN_IDS в переменных.
    is_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Множитель удачи для кейсов (1.0 = обычные шансы).
    luck_multiplier: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    # Доступ к боту (белый список). По умолчанию False — доступ закрыт.
    has_access: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Реферальный код пользователя (уникальный, генерируется при регистрации).
    ref_code: Mapped[str | None] = mapped_column(String, unique=True, index=True, nullable=True)
    # ID пользователя-пригласившего (для реферальной системы).
    referred_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    inventory: Mapped[list["InventoryItem"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    referrals: Mapped[list["User"]] = relationship(
        "User", backref="referrer", remote_side=[id]
    )


class AdminAction(Base):
    """Журнал действий админ-панели: кто, кому и что изменил.

    Храним telegram_id, а не FK на users: владелец из ADMIN_IDS может ещё
    не иметь строки в базе, но его действия всё равно должны попадать в лог.
    """

    __tablename__ = "admin_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_telegram_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    target_telegram_id: Mapped[int | None] = mapped_column(
        BigInteger, index=True, nullable=True
    )
    action: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    detail: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )


class PromoCode(Base):
    """Промокод, созданный админом командой в боте."""

    __tablename__ = "promo_codes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(
        String(64), unique=True, index=True, nullable=False
    )
    amount_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    uses_total: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    uses_left: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # None — код без срока действия (старые коды до появления срока).
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class PromoActivation(Base):
    """Один пользователь может активировать конкретный код только раз."""

    __tablename__ = "promo_activations"
    __table_args__ = (
        UniqueConstraint("promo_id", "user_id", name="uq_promo_activation_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    promo_id: Mapped[int] = mapped_column(
        ForeignKey("promo_codes.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    amount_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Gift(Base):
    __tablename__ = "gifts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    price_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    image_url: Mapped[str | None] = mapped_column(String, nullable=True)
    is_nft: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class InventoryItem(Base):
    __tablename__ = "inventory"
    __table_args__ = (
        Index("ix_inventory_user_id", "user_id"),
        Index("ix_inventory_user_gift", "user_id", "gift_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Подарок из каталога (для стартового подарка и апгрейда).
    gift_id: Mapped[int | None] = mapped_column(ForeignKey("gifts.id"), nullable=True)
    # Приз из кейса, которого нет в каталоге подарков.
    prize_name: Mapped[str | None] = mapped_column(String, nullable=True)
    prize_value_stars: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prize_image_url: Mapped[str | None] = mapped_column(String, nullable=True)
    prize_emoji: Mapped[str | None] = mapped_column(String, nullable=True)
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="inventory")
    gift: Mapped[Gift | None] = relationship()


class TelegramBusinessConnection(Base):
    """Authorized Telegram business account used as the real gift vault."""

    __tablename__ = "telegram_business_connections"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    owner_telegram_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_view_gifts: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_transfer_gifts: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class VaultGift(Base):
    """Зеркало стока банка подарков: каждый реальный подарок в Telegram-аккаунте-банке.

    Каждая строка — один конкретный экземпляр подарка с owned_gift_id.
    Поддерживаются обычные (regular) и коллекционные (unique) подарки.
    """

    __tablename__ = "vault_gifts"
    __table_args__ = (
        Index("ix_vault_gifts_status_base", "status", "base_name"),
        Index("ix_vault_gifts_inventory", "inventory_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owned_gift_id: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)  # "regular" | "unique"
    base_name: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    title: Mapped[str | None] = mapped_column(String, nullable=True)
    model: Mapped[str | None] = mapped_column(String, nullable=True)
    symbol: Mapped[str | None] = mapped_column(String, nullable=True)
    backdrop: Mapped[str | None] = mapped_column(String, nullable=True)
    number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    can_be_transferred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    transfer_star_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_transfer_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String, nullable=False, default="available", index=True
    )
    # available | reserved | delivered | missing
    reserved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    inventory_id: Mapped[int | None] = mapped_column(
        ForeignKey("inventory.id", ondelete="SET NULL"), index=True, nullable=True
    )
    raw_json: Mapped[str | None] = mapped_column(String, nullable=True)
    synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class GiftWithdrawal(Base):
    """Idempotency and audit record for a real Telegram gift transfer."""

    __tablename__ = "gift_withdrawals"
    __table_args__ = (UniqueConstraint("inventory_id", name="uq_gift_withdrawal_inventory"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    inventory_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    vault_gift_id: Mapped[int | None] = mapped_column(
        ForeignKey("vault_gifts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    owned_gift_id: Mapped[str] = mapped_column(String, nullable=False)
    gift_name: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    detail: Mapped[str | None] = mapped_column(String, nullable=True)
    # Служебные поля очереди: сколько попыток и когда следующая.
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class LiveWin(Base):
    """Публичная лента последних выигрышей: реальный ник и приз."""

    __tablename__ = "live_wins"
    __table_args__ = (
        Index("ix_live_wins_user_value", "telegram_id", "value_stars"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, index=True, nullable=False)
    username: Mapped[str | None] = mapped_column(String, nullable=True)
    # case (кейс) | craft (крафт) | upgrade (апгрейд) | game (мины, ракетка, шахта)
    kind: Mapped[str] = mapped_column(String, nullable=False, default="case")
    item_name: Mapped[str] = mapped_column(String, nullable=False)
    value_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    image_url: Mapped[str | None] = mapped_column(String, nullable=True)
    emoji: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Upgrade(Base):
    __tablename__ = "upgrades"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    from_gift_id: Mapped[int | None] = mapped_column(ForeignKey("gifts.id"), nullable=True)
    to_gift_id: Mapped[int] = mapped_column(ForeignKey("gifts.id"), nullable=False)
    chance: Mapped[float] = mapped_column(Float, nullable=False)
    is_win: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WalletTransaction(Base):
    """История движения единого баланса (в звёздах)."""

    __tablename__ = "wallet_transactions"
    __table_args__ = (
        Index("ix_wallet_transactions_user_kind", "user_id", "kind"),
        Index("ix_wallet_transactions_user_label", "user_id", "label"),
        Index("ix_wallet_transactions_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Положительная сумма — пополнение/выигрыш, отрицательная — ставка.
    amount: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String, nullable=False)
    label: Mapped[str | None] = mapped_column(String, nullable=True)
    reference: Mapped[str | None] = mapped_column(String, nullable=True)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AppSetting(Base):
    """Настройки, которые меняются из админ-панели (например, удача кейсов)."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String, nullable=False)


class Payment(Base):
    """Счёт на пополнение: Telegram Stars или перевод TON."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("payload", name="uq_payments_payload"),
        UniqueConstraint("external_id", name="uq_payments_external_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    provider: Mapped[str] = mapped_column(String, nullable=False)  # stars | ton
    amount_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    # Для Stars — количество звёзд, для TON — нанотоны.
    amount_native: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False, default="pending")
    # payload счёта; для TON это же значение служит комментарием к переводу.
    payload: Mapped[str] = mapped_column(String, nullable=False)
    external_id: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MinesSession(Base):
    """Серверная партия в «Мины»: клиент не знает, где мины."""

    __tablename__ = "mines_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    bet_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    return_factor: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    mines_count: Mapped[int] = mapped_column(Integer, nullable=False)
    # Позиции храним строкой "1,7,13": так одинаково работает SQLite и Postgres.
    mine_positions: Mapped[str] = mapped_column(String, nullable=False)
    opened_positions: Mapped[str] = mapped_column(String, nullable=False, default="")
    status: Mapped[str] = mapped_column(String, nullable=False, default="active")
    payout_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class RocketSession(Base):
    """Серверная партия в «Ракетку»: точка падения задаётся на сервере."""

    __tablename__ = "rocket_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    bet_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    return_factor: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    crash_milli: Mapped[int] = mapped_column(Integer, nullable=False)
    cashout_milli: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active")
    payout_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class RocketRound(Base):
    """Общий мультиплеерный раунд «Ракетки». Один на всех игроков."""
    __tablename__ = "rocket_rounds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # waiting (ставки принимаются) → countdown (3 2 1) → flying (ракета летит) → finished
    status: Mapped[str] = mapped_column(String, nullable=False, default="waiting")
    crash_milli: Mapped[int | None] = mapped_column(Integer, nullable=True)
    countdown_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    flying_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RocketBet(Base):
    """Ставка игрока в конкретном раунде."""
    __tablename__ = "rocket_bets"
    __table_args__ = (UniqueConstraint("round_id", "user_id", name="uq_rocket_bet_round_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    round_id: Mapped[int] = mapped_column(
        ForeignKey("rocket_rounds.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    bet_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    # active → won (забрал до краша) / lost (улетела до забора)
    status: Mapped[str] = mapped_column(String, nullable=False, default="active")
    cashout_milli: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payout_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class FreeCaseOpen(Base):
    """Отметка об открытии бесплатного кейса (раз в сутки на кейс)."""

    __tablename__ = "free_case_opens"
    __table_args__ = (
        UniqueConstraint("user_id", "case_id", "day", name="uq_free_case_open_day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # Дата в UTC формата YYYY-MM-DD — один открытий на кейс в сутки.
    day: Mapped[str] = mapped_column(String(10), index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CaseBattle(Base):
    """1v1 case battle. Both drops and winner are resolved atomically on server."""

    __tablename__ = "case_battles"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    creator_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    opponent_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    bet_stars: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="waiting")
    winner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    creator_inventory_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    opponent_inventory_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Giveaway(Base):
    """Розыгрыш внутри бота: один активный, билеты за действия игроков."""

    __tablename__ = "giveaways"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # active → finished (победители выбраны) | cancelled (отменён админом)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active", index=True)
    # Сколько победителей/призовых мест разыгрывается (по умолчанию 30).
    places: Mapped[int] = mapped_column(Integer, nullable=False, default=30, server_default="30")
    # После ends_at билеты больше не начисляются; победителей выбирает админ.
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class GiveawayPrize(Base):
    """NFT-подарок из списка призов розыгрыша.

    Победители получают случайный подарок из этого списка (с повторами).
    place — порядок в списке, gift_id/title/image_url/amount_stars — снимок
    подарка каталога на момент запуска розыгрыша.
    """

    __tablename__ = "giveaway_prizes"
    __table_args__ = (
        UniqueConstraint("giveaway_id", "place", name="uq_giveaway_prize_place"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    giveaway_id: Mapped[int] = mapped_column(
        ForeignKey("giveaways.id", ondelete="CASCADE"), index=True, nullable=False
    )
    place: Mapped[int] = mapped_column(Integer, nullable=False)
    gift_id: Mapped[int | None] = mapped_column(
        ForeignKey("gifts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    image_url: Mapped[str | None] = mapped_column(String, nullable=True)
    amount_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class GiveawayTicket(Base):
    """Один билет участника розыгрыша.

    kind: participation (кнопка «Участвовать»), friend (первое действие
    приглашённого друга), deposit (пополнение от 3 TON в эквиваленте).
    reference — id источника, чтобы одно действие не дало два билета.
    """

    __tablename__ = "giveaway_tickets"
    __table_args__ = (
        UniqueConstraint(
            "giveaway_id", "user_id", "kind", "reference",
            name="uq_giveaway_ticket_source",
        ),
        Index("ix_giveaway_tickets_giveaway_user", "giveaway_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    giveaway_id: Mapped[int] = mapped_column(
        ForeignKey("giveaways.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    reference: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class GiveawayWinner(Base):
    """Победитель розыгрыша и закреплённый за ним NFT-подарок."""

    __tablename__ = "giveaway_winners"
    __table_args__ = (
        UniqueConstraint("giveaway_id", "user_id", name="uq_giveaway_winner_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    giveaway_id: Mapped[int] = mapped_column(
        ForeignKey("giveaways.id", ondelete="CASCADE"), index=True, nullable=False
    )
    # Ссылка на элемент списка призов (для истории); может отсутствовать.
    prize_id: Mapped[int | None] = mapped_column(
        ForeignKey("giveaway_prizes.id", ondelete="SET NULL"), nullable=True
    )
    gift_id: Mapped[int | None] = mapped_column(
        ForeignKey("gifts.id", ondelete="SET NULL"), index=True, nullable=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    username: Mapped[str | None] = mapped_column(String, nullable=True)
    place: Mapped[int] = mapped_column(Integer, nullable=False)
    prize_title: Mapped[str] = mapped_column(String(120), nullable=False)
    prize_image_url: Mapped[str | None] = mapped_column(String, nullable=True)
    amount_stars: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tickets_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


SEED_GIFTS = [
    # name, price_stars, image_url, is_nft
    ("Мишка", 15, "/prizes/classic-bear.png", False),
    ("Сердце", 15, "/prizes/classic-heart.png", False),
    ("Подарок", 50, "/prizes/classic-gift.png", False),
    ("Роза", 25, "/prizes/classic-rose.png", False),
    ("Торт", 50, "/prizes/classic-cake.png", True),
    ("Кубок", 100, "/prizes/classic-cup.png", True),
]


async def _migrate_inventory(connection) -> None:
    """Догоняем схему inventory для баз, созданных до появления призов из кейсов.

    create_all не меняет уже существующие таблицы, поэтому:
    * добавляем колонки prize_* для призов, которых нет в каталоге подарков;
    * снимаем NOT NULL с gift_id: у приза из кейса подарка нет.

    Без второго пункта вставка приза падает с ошибкой NOT NULL, и кейс
    «не открывается» (сервер отвечает 500).
    """
    if connection.dialect.name == "postgresql":
        await connection.execute(
            text(
                """
                ALTER TABLE inventory
                ADD COLUMN IF NOT EXISTS prize_name VARCHAR,
                ADD COLUMN IF NOT EXISTS prize_value_stars INTEGER,
                ADD COLUMN IF NOT EXISTS prize_image_url VARCHAR,
                ADD COLUMN IF NOT EXISTS prize_emoji VARCHAR
                """
            )
        )
        await connection.execute(
            text("ALTER TABLE inventory ALTER COLUMN gift_id DROP NOT NULL")
        )
        return

    # SQLite: ALTER TABLE не умеет IF NOT EXISTS — проверяем колонки вручную.
    rows = (await connection.execute(text("PRAGMA table_info(inventory)"))).all()
    existing = {row[1]: row for row in rows}
    for column, ddl in (
        ("prize_name", "VARCHAR"),
        ("prize_value_stars", "INTEGER"),
        ("prize_image_url", "VARCHAR"),
        ("prize_emoji", "VARCHAR"),
    ):
        if column not in existing:
            await connection.execute(
                text(f"ALTER TABLE inventory ADD COLUMN {column} {ddl}")
            )

    # В старых локальных базах gift_id объявлен NOT NULL. SQLite не умеет
    # менять ограничение через ALTER, поэтому пересобираем таблицу.
    gift_id = existing.get("gift_id")
    if gift_id is None or not gift_id[3]:
        return

    await connection.execute(text("DROP INDEX IF EXISTS ix_inventory_user_id"))
    await connection.execute(text("ALTER TABLE inventory RENAME TO inventory_legacy"))
    await connection.run_sync(lambda sync_conn: InventoryItem.__table__.create(sync_conn))
    columns = ", ".join(column.name for column in InventoryItem.__table__.columns)
    await connection.execute(
        text(f"INSERT INTO inventory ({columns}) SELECT {columns} FROM inventory_legacy")
    )
    await connection.execute(text("DROP TABLE inventory_legacy"))


async def _migrate_users(connection) -> None:
    """Догоняем схему users для баз до появления админ-панели.

    create_all не меняет существующие таблицы, поэтому добавляем колонки
    is_admin, luck_multiplier, ref_code, referred_by вручную. Миграция идемпотентная.
    """
    if connection.dialect.name == "postgresql":
        await connection.execute(
            text(
                """
                ALTER TABLE users
                ADD COLUMN IF NOT EXISTS is_admin BOOLEAN NOT NULL DEFAULT FALSE,
                ADD COLUMN IF NOT EXISTS luck_multiplier DOUBLE PRECISION NOT NULL DEFAULT 1.0,
                ADD COLUMN IF NOT EXISTS ref_code VARCHAR UNIQUE,
                ADD COLUMN IF NOT EXISTS referred_by INTEGER REFERENCES users(id)
                """
            )
        )
    else:
        rows = (await connection.execute(text("PRAGMA table_info(users)"))).all()
        existing = {row[1] for row in rows}
        if "is_admin" not in existing:
            await connection.execute(
                text("ALTER TABLE users ADD COLUMN is_admin BOOLEAN NOT NULL DEFAULT 0")
            )
        if "luck_multiplier" not in existing:
            await connection.execute(
                text("ALTER TABLE users ADD COLUMN luck_multiplier FLOAT NOT NULL DEFAULT 1.0")
            )
        if "ref_code" not in existing:
            await connection.execute(
                text("ALTER TABLE users ADD COLUMN ref_code VARCHAR")
            )
            await connection.execute(
                text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_ref_code ON users(ref_code)")
            )
        if "referred_by" not in existing:
            await connection.execute(
                text("ALTER TABLE users ADD COLUMN referred_by INTEGER REFERENCES users(id)")
            )


async def _migrate_game_return_factor(connection) -> None:
    """Snapshot the global payout factor when a server-side round starts."""
    tables = ("mines_sessions", "rocket_sessions")
    if connection.dialect.name == "postgresql":
        for table in tables:
            await connection.execute(text(
                f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS return_factor DOUBLE PRECISION NOT NULL DEFAULT 1.0"
            ))
        return
    for table in tables:
        rows = (await connection.execute(text(f"PRAGMA table_info({table})"))).all()
        if "return_factor" not in {row[1] for row in rows}:
            await connection.execute(text(
                f"ALTER TABLE {table} ADD COLUMN return_factor FLOAT NOT NULL DEFAULT 1.0"
            ))


async def _migrate_gift_withdrawals(connection) -> None:
    """Догоняем схему очереди выводов: attempts, next_attempt_at, vault_gift_id."""
    if connection.dialect.name == "postgresql":
        await connection.execute(text(
            "ALTER TABLE gift_withdrawals "
            "ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0"
        ))
        await connection.execute(text(
            "ALTER TABLE gift_withdrawals "
            "ADD COLUMN IF NOT EXISTS next_attempt_at TIMESTAMPTZ"
        ))
        await connection.execute(text(
            "ALTER TABLE gift_withdrawals "
            "ADD COLUMN IF NOT EXISTS vault_gift_id INTEGER "
            "REFERENCES vault_gifts(id) ON DELETE SET NULL"
        ))
        return
    rows = (await connection.execute(text("PRAGMA table_info(gift_withdrawals)"))).all()
    existing = {row[1] for row in rows}
    if "attempts" not in existing:
        await connection.execute(text(
            "ALTER TABLE gift_withdrawals ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0"
        ))
    if "next_attempt_at" not in existing:
        await connection.execute(text(
            "ALTER TABLE gift_withdrawals ADD COLUMN next_attempt_at DATETIME"
        ))
    if "vault_gift_id" not in existing:
        await connection.execute(text(
            "ALTER TABLE gift_withdrawals ADD COLUMN vault_gift_id INTEGER"
        ))


async def _migrate_promo_codes(connection) -> None:
    """Догоняем схему промокодов: срок действия появился позже."""
    if connection.dialect.name == "postgresql":
        await connection.execute(text(
            "ALTER TABLE promo_codes ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ"
        ))
        return
    rows = (await connection.execute(text("PRAGMA table_info(promo_codes)"))).all()
    if "expires_at" not in {row[1] for row in rows}:
        await connection.execute(text(
            "ALTER TABLE promo_codes ADD COLUMN expires_at DATETIME"
        ))


async def _migrate_upgrades(connection) -> None:
    """Баланс-ставка апгрейда пишет from_gift_id=NULL.

    В старой прод-схеме колонка была NOT NULL (модель с тех пор стала
    nullable, но create_all существующие колонки не меняет) — из-за этого
    чистый баланс-апгрейд падал с NotNullViolation. DROP NOT NULL в PG
    идемпотентен. На SQLite старые базы не трогаем (ALTER COLUMN нет).
    """
    if connection.dialect.name == "postgresql":
        await connection.execute(
            text("ALTER TABLE upgrades ALTER COLUMN from_gift_id DROP NOT NULL")
        )


async def _migrate_giveaways(connection) -> None:
    """Догоняем схему розыгрыша: призы стали NFT-подарками из списка.

    * giveaways.places — число призовых мест (по умолчанию 30);
    * giveaway_prizes.gift_id — выбранный подарок каталога;
    * giveaway_prizes.image_url — картинка подарка из списка;
    * giveaway_winners.gift_id/prize_image_url — закреплённый подарок;
    * prize_id у победителя больше не обязателен и не уникален: один и тот же
      подарок из списка может достаться нескольким победителям.
    """
    if connection.dialect.name != "postgresql":
        return
    await connection.execute(text(
        "ALTER TABLE giveaways ADD COLUMN IF NOT EXISTS places INTEGER NOT NULL DEFAULT 30"
    ))
    await connection.execute(text(
        "ALTER TABLE giveaway_prizes ADD COLUMN IF NOT EXISTS gift_id INTEGER"
    ))
    await connection.execute(text(
        "ALTER TABLE giveaway_prizes ADD COLUMN IF NOT EXISTS image_url VARCHAR"
    ))
    await connection.execute(text(
        "ALTER TABLE giveaway_winners ADD COLUMN IF NOT EXISTS gift_id INTEGER"
    ))
    await connection.execute(text(
        "ALTER TABLE giveaway_winners ADD COLUMN IF NOT EXISTS prize_image_url VARCHAR"
    ))
    await connection.execute(text(
        "ALTER TABLE giveaway_winners ALTER COLUMN prize_id DROP NOT NULL"
    ))
    await connection.execute(text(
        "ALTER TABLE giveaway_winners DROP CONSTRAINT IF EXISTS uq_giveaway_winner_prize"
    ))


async def init_db() -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await _migrate_inventory(connection)
        await _migrate_users(connection)
        await _migrate_game_return_factor(connection)
        await _migrate_gift_withdrawals(connection)
        await _migrate_promo_codes(connection)
        await _migrate_upgrades(connection)
        await _migrate_giveaways(connection)


async def seed_db() -> None:
    """Идемпотентно синхронизирует каталог и начальные данные."""
    async with SessionLocal() as session:
        async with session.begin():
            # Авто-миграция: добавить колонку has_access если её нет (для PostgreSQL)
            from sqlalchemy import text, inspect
            try:
                result = await session.execute(text("""
                    SELECT column_name FROM information_schema.columns 
                    WHERE table_name = 'users' AND column_name = 'has_access'
                """))
                if not result.scalar():
                    await session.execute(text(
                        "ALTER TABLE users ADD COLUMN has_access BOOLEAN NOT NULL DEFAULT FALSE"
                    ))
                    await session.flush()
                    print("Migration: added has_access column to users")
            except Exception as e:
                # На SQLite или если таблицы ещё нет — игнорируем
                pass

            # Каталог Telegram-подарков нужен для выбора целей апгрейда.
            # Цены в gifts.py указаны в TON; внутренняя валюта хранится в Stars
            # по настроенному курсу проекта. Существующие id и ссылки
            # инвентаря сохраняются: обновляем записи по названию, новые добавляем.
            gifts_by_name = {
                gift.name: gift
                for gift in (await session.scalars(select(Gift))).all()
            }
            for entry in GIFTS:
                gift = gifts_by_name.get(entry["name"])
                price_stars = round(entry["value"] * STARS_PER_TON)
                image_url = f"/prizes/{entry['image']}"
                if gift is None:
                    gift = Gift(
                        name=entry["name"],
                        price_stars=price_stars,
                        image_url=image_url,
                        is_nft=True,
                    )
                    session.add(gift)
                    gifts_by_name[entry["name"]] = gift
                else:
                    # Если Getgems API подключён, не затираем последние
                    # рыночные цены статикой при каждом рестарте: их обновит
                    # фоновый воркер getgems_prices.
                    if not GETGEMS_API_KEY:
                        gift.price_stars = price_stars
                    gift.image_url = image_url
                    gift.is_nft = True

            # Legacy demo gifts remain available for old inventory entries.
            for name, price, image, is_nft in SEED_GIFTS:
                gift = gifts_by_name.get(name)
                if gift is None:
                    session.add(Gift(name=name, price_stars=price, image_url=image, is_nft=is_nft))
                else:
                    # Заменяем устаревшие заглушки example.com локальными PNG.
                    gift.image_url = image
            await session.flush()

            user = await session.scalar(
                select(User).where(User.telegram_id == TEST_TELEGRAM_ID)
            )
            if user is None:
                user = User(
                    telegram_id=TEST_TELEGRAM_ID,
                    username="test_user",
                    balance_stars=WELCOME_STARS,
                )
                session.add(user)
                await session.flush()
                session.add(
                    WalletTransaction(
                        user_id=user.id,
                        amount=WELCOME_STARS,
                        kind="welcome",
                        label="Приветственный баланс",
                        balance_after=WELCOME_STARS,
                    )
                )

            inventory_count = await session.scalar(
                select(func.count())
                .select_from(InventoryItem)
                .where(InventoryItem.user_id == user.id)
            )
            if inventory_count == 0:
                cheapest = await session.scalar(
                    select(Gift).order_by(Gift.price_stars.asc()).limit(1)
                )
                if cheapest is not None:
                    session.add(
                        InventoryItem(user_id=user.id, gift_id=cheapest.id)
                    )

            # Тестовому аккаунту из прошлой версии один раз выдаём стартовый
            # баланс: раньше поле balance_stars не использовалось.
            if user.balance_stars < WELCOME_STARS:
                history_count = await session.scalar(
                    select(func.count())
                    .select_from(WalletTransaction)
                    .where(WalletTransaction.user_id == user.id)
                )
                if history_count == 0:
                    user.balance_stars = WELCOME_STARS
                    session.add(
                        WalletTransaction(
                            user_id=user.id,
                            amount=WELCOME_STARS,
                            kind="welcome",
                            label="Стартовый баланс",
                            balance_after=WELCOME_STARS,
                        )
                    )


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def close_db() -> None:
    await engine.dispose()
