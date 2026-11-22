"""Idempotência real de pay_invoice: duas sessões competindo pela mesma fatura."""

import hashlib
from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from database.base import Base
from database.enums import AccountType, TransactionStatus, TransactionType
from database.models.account import Account
from database.models.category import Category
from database.models.transaction import Transaction
from database.models.user import User
from services.balance_service import BalanceService
from services.credit_card_service import CreditCardService


def test_pay_invoice_race_returns_committed_winner(tmp_path):
    """O perdedor da corrida recebe o winner já commitado, sem segundo débito."""
    db_path = tmp_path / "race.db"
    engine = create_engine(
        f"sqlite:///{db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    with engine.begin() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    setup = SessionLocal()
    user = User(
        name="Corrida",
        email="corrida@ex.com",
        password_hash="hash",
        is_active=True,
        is_deleted=False,
    )
    source = Account(
        user_id=1,
        name="Origem",
        account_type=AccountType.CHECKING,
        balance=Decimal("10000.00"),
        initial_balance=Decimal("10000.00"),
        is_active=True,
        is_deleted=False,
    )
    category = Category(
        user_id=1,
        name="Despesa",
        transaction_type=TransactionType.EXPENSE,
        is_system=False,
    )
    setup.add_all([user, source, category])
    setup.commit()
    setup.refresh(user)
    setup.refresh(source)

    card = CreditCardService(setup).create_credit_card(
        user_id=user.id,
        name="Cartão Corrida",
        credit_limit=Decimal("5000.00"),
        closing_day=3,
        due_day=10,
    )
    CreditCardService(setup).register_purchase(
        user_id=user.id,
        credit_card_id=card.id,
        amount=Decimal("400.00"),
        purchase_date=date(2030, 9, 4),
        description="Compra única",
        category_id=category.id,
        installments=1,
    )
    user_id, source_id, card_id = user.id, source.id, card.id
    setup.close()

    key = "inv:" + hashlib.sha256(f"{user_id}:{card_id}:10:2030".encode()).hexdigest()[:32]
    winner_ids = []

    def inject_winner(session, flush_context, instances):
        """No flush do perdedor, o vencedor comita a fatura em outra sessão."""
        if winner_ids:
            return
        winner_session = SessionLocal()
        try:
            winner = CreditCardService(winner_session).pay_invoice(
                user_id=user_id,
                credit_card_id=card_id,
                month=10,
                year=2030,
                source_account_id=source_id,
                payment_date=date(2030, 10, 10),
            )
            winner_ids.append(winner.id)
        finally:
            winner_session.close()

    loser = SessionLocal()
    event.listen(loser, "before_flush", inject_winner)
    try:
        result = CreditCardService(loser).pay_invoice(
            user_id=user_id,
            credit_card_id=card_id,
            month=10,
            year=2030,
            source_account_id=source_id,
            payment_date=date(2030, 10, 10),
        )
    finally:
        loser.close()

    assert winner_ids, "o vencedor não chegou a comitar"
    assert result.id == winner_ids[0]

    verify = SessionLocal()
    try:
        payments = (
            verify.query(Transaction)
            .filter(
                Transaction.client_transfer_id == key,
                Transaction.user_id == user_id,
            )
            .all()
        )
        assert len(payments) == 1
        purchases = (
            verify.query(Transaction)
            .filter(
                Transaction.credit_card_id == card_id,
                Transaction.user_id == user_id,
                Transaction.status == TransactionStatus.PAID,
            )
            .all()
        )
        assert len(purchases) == 1
        assert BalanceService(verify).get_account_balance(source_id, user_id) == Decimal("9600.00")
    finally:
        verify.close()
        engine.dispose()
