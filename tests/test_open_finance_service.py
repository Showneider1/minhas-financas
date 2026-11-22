"""OpenFinanceService.sync — cliente mockado, banco :memory:, zero chamadas HTTP."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from database.enums import TransactionStatus, TransactionType
from database.models.account import Account
from database.models.transaction import Transaction
from services.balance_service import BalanceService
from services.open_finance_service import OpenFinanceService

TODAY = date(2026, 11, 22)
EXT = "acc-ext-1"
EXT2 = "acc-ext-2"


class FakeClient:
    """Transporte de teste: devolve payloads pré-definidos, sem rede."""

    def __init__(self, responses: dict):
        self.responses = responses
        self.calls: list[tuple[str, object]] = []

    def list_transactions(self, account_external_id, from_date=None):
        self.calls.append((account_external_id, from_date))
        return self.responses.get(account_external_id, {"transactions": []})


def _connection(account_map: dict, **overrides):
    connection = {
        "provider": "pluggy",
        "consent_id": "consent-mock",
        "account_map": account_map,
        "consent_expires_at": (TODAY + timedelta(days=30)).isoformat(),
    }
    connection.update(overrides)
    return connection


def _account_payload(transactions, *, ext=EXT, balance="5000.00"):
    return {
        "account": {"externalId": ext, "type": "checking", "currency": "BRL", "balance": balance},
        "transactions": transactions,
    }


def _tx(tx_id, *, amount="-100.00", type_="DEBIT", effective=None, **extra):
    tx = {
        "id": tx_id,
        "date": "2026-11-10",
        "amount": amount,
        "type": type_,
        "description": "Compra no débito",
    }
    if effective is not None:
        tx["effectiveDate"] = effective
    tx.update(extra)
    return tx


@pytest.fixture
def second_account(db, sample_user):
    account = Account(
        user_id=sample_user.id,
        name="Conta B",
        balance=Decimal("5000.00"),
        initial_balance=Decimal("5000.00"),
        is_active=True,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def test_sync_imports_one_transaction_without_using_aggregator_balance(
    db, sample_user, sample_account, sample_category
):
    client = FakeClient(
        {EXT: _account_payload([_tx("tx-1", effective="2026-11-15")], balance="999999.99")}
    )
    service = OpenFinanceService(db, client, today=TODAY)

    result = service.sync(sample_user.id, _connection({EXT: sample_account.id}))

    assert result["imported"] == 1
    assert result["skipped"] == 0
    assert result["errors"] == []
    assert client.calls == [(EXT, None)]

    tx = db.query(Transaction).filter(Transaction.user_id == sample_user.id).one()
    assert tx.external_id == "ofb:pluggy:acc-ext-1:tx-1"
    assert len(tx.import_hash) == 64
    assert tx.categorization_source == "ofb"
    assert tx.transaction_type == TransactionType.EXPENSE
    assert tx.base_amount == Decimal("100.00")
    assert tx.purchase_date == date(2026, 11, 10)
    assert tx.paid_date == date(2026, 11, 15)
    assert tx.status == TransactionStatus.PAID

    db.refresh(sample_account)
    # Saldo vem APENAS do BalanceService; 999999.99 do agregador nunca é escrito.
    assert sample_account.balance == Decimal("4900.00")
    assert sample_account.initial_balance == Decimal("5000.00")
    assert BalanceService(db).get_account_balance(sample_account.id, sample_user.id) == Decimal(
        "4900.00"
    )
    assert result["balance_divergences"][0]["aggregator_balance"] == "999999.99"
    assert result["balance_divergences"][0]["computed_balance"] == "4900.00"


def test_sync_dedups_and_promotes_pending_to_paid(db, sample_user, sample_account, sample_category):
    client = FakeClient(
        {EXT: _account_payload([_tx("tx-1", effective="2026-12-01")], balance="5000.00")}
    )
    service = OpenFinanceService(db, client, today=TODAY)
    connection = _connection({EXT: sample_account.id})

    first = service.sync(sample_user.id, connection)
    assert first["imported"] == 1
    pending = db.query(Transaction).filter(Transaction.user_id == sample_user.id).one()
    assert pending.status == TransactionStatus.PENDING
    assert pending.paid_date is None

    # Agregador informa que a transação liquidou agora.
    client.responses[EXT] = _account_payload([_tx("tx-1", effective="2026-11-18")])
    second = service.sync(sample_user.id, connection)

    assert second["imported"] == 0
    assert second["skipped"] == 0
    assert second["promoted"] == 1
    db.refresh(pending)
    assert pending.status == TransactionStatus.PAID
    assert pending.paid_date == date(2026, 11, 18)
    db.refresh(sample_account)
    assert sample_account.balance == Decimal("4900.00")

    # Terceira execução é idempotente (já PAID).
    third = service.sync(sample_user.id, connection)
    assert third["promoted"] == 0
    assert third["skipped"] == 1


def test_sync_skips_ambiguous_pix_without_merchant(
    db, sample_user, sample_account, sample_category
):
    client = FakeClient(
        {EXT: _account_payload([_tx("pix-1", type_="PIX", effective="2026-11-15")])}
    )
    service = OpenFinanceService(db, client, today=TODAY)

    result = service.sync(sample_user.id, _connection({EXT: sample_account.id}))

    assert result["imported"] == 0
    assert result["unresolved"] == [{"transactionId": "pix-1", "motivo": "unresolved_transfer"}]
    assert db.query(Transaction).filter(Transaction.user_id == sample_user.id).count() == 0
    db.refresh(sample_account)
    assert sample_account.balance == Decimal("5000.00")


def test_sync_internal_transfer_moves_both_balances_without_income_expense(
    db, sample_user, sample_account, second_account
):
    client = FakeClient(
        {
            EXT: _account_payload(
                [_tx("out", amount="-200.00", transferId="trf-1", effective="2026-11-12")],
                ext=EXT,
            ),
            EXT2: _account_payload(
                [_tx("in", amount="200.00", transferId="trf-1", effective="2026-11-12")],
                ext=EXT2,
            ),
        }
    )
    service = OpenFinanceService(db, client, today=TODAY)

    result = service.sync(
        sample_user.id, _connection({EXT: sample_account.id, EXT2: second_account.id})
    )

    assert result["imported"] == 1
    assert result["errors"] == []
    tx = db.query(Transaction).filter(Transaction.user_id == sample_user.id).one()
    assert tx.transaction_type == TransactionType.TRANSFER
    assert tx.external_id == "ofb:pluggy:acc-ext-1:out"
    assert tx.categorization_source == "ofb"
    assert tx.destination_account_id == second_account.id
    assert (
        db.query(Transaction)
        .filter(Transaction.transaction_type.in_([TransactionType.INCOME, TransactionType.EXPENSE]))
        .count()
        == 0
    )

    db.refresh(sample_account)
    db.refresh(second_account)
    assert sample_account.balance == Decimal("4800.00")
    assert second_account.balance == Decimal("5200.00")


def test_sync_aborts_on_expired_consent_without_calling_client(
    db, sample_user, sample_account, sample_category
):
    client = FakeClient({})
    service = OpenFinanceService(db, client, today=TODAY)

    result = service.sync(
        sample_user.id,
        _connection(
            {EXT: sample_account.id},
            consent_expires_at=(TODAY - timedelta(days=1)).isoformat(),
        ),
    )

    assert result["errors"] == [{"error": "consent_expired"}]
    assert result["imported"] == 0
    assert client.calls == []


def test_sync_ignores_account_not_owned_by_user(db, sample_user, sample_account, db_engine):
    from database.models.user import User

    other = User(name="Outro", email="outro@email.com", password_hash="hash", is_active=True)
    db.add(other)
    db.commit()
    db.refresh(other)
    client = FakeClient({EXT: _account_payload([_tx("tx-1")])})
    service = OpenFinanceService(db, client, today=TODAY)

    result = service.sync(other.id, _connection({EXT: sample_account.id}))

    assert result["imported"] == 0
    assert result["errors"] and result["errors"][0]["accountExternalId"] == EXT
    assert client.calls == []
