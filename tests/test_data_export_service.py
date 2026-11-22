"""LGPD — exportação completa e isolada dos dados do titular."""

from datetime import date
from decimal import Decimal

from database.enums import AccountType, TransactionStatus, TransactionType
from database.models.account import Account
from database.models.category import Category
from database.models.transaction import Transaction
from database.models.user import User
from services.data_export_service import UserDataExportService


def _transaction(db, user_id, account_id, category_id, description):
    tx = Transaction(
        user_id=user_id,
        account_id=account_id,
        category_id=category_id,
        description=description,
        base_amount=Decimal("123.45"),
        transaction_type=TransactionType.EXPENSE,
        purchase_date=date(2026, 3, 10),
        due_date=date(2026, 3, 10),
        paid_date=date(2026, 3, 10),
        status=TransactionStatus.PAID,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return tx


def test_export_contains_all_entities_without_secrets(
    db, sample_user, sample_account, sample_category
):
    _transaction(db, sample_user.id, sample_account.id, sample_category.id, "Mercado")

    data = UserDataExportService(db).build_export(sample_user.id)

    expected_keys = {
        "usuario",
        "contas",
        "categorias",
        "transacoes",
        "cartoes",
        "ativos",
        "operacoes_investimento",
        "cotacoes",
        "orcamentos",
        "metas",
        "contas_agendadas",
        "caixinhas",
        "sessoes_refresh",
        "tokens_reset",
    }
    assert expected_keys <= set(data)
    assert len(data["usuario"]) == 1
    assert len(data["contas"]) == 1
    assert len(data["transacoes"]) == 1
    assert "password_hash" not in data["usuario"][0]
    assert data["transacoes"][0]["base_amount"] == "123.45"
    assert data["transacoes"][0]["paid_date"] == "2026-03-10"


def test_export_is_isolated_by_user(db, sample_user, sample_account, sample_category):
    other = User(
        name="Outro",
        email="outro@ex.com",
        password_hash="hash",
        is_active=True,
        is_deleted=False,
    )
    db.add(other)
    db.commit()
    db.refresh(other)
    other_account = Account(
        user_id=other.id,
        name="Conta alheia",
        account_type=AccountType.CHECKING,
        balance=Decimal("100.00"),
        initial_balance=Decimal("100.00"),
        is_active=True,
        is_deleted=False,
    )
    db.add(other_account)
    db.commit()
    db.refresh(other_account)
    other_category = Category(
        user_id=other.id,
        name="Categoria alheia",
        transaction_type=TransactionType.EXPENSE,
        is_system=False,
    )
    db.add(other_category)
    db.commit()
    db.refresh(other_category)
    _transaction(db, sample_user.id, sample_account.id, sample_category.id, "Minha despesa")
    _transaction(db, other.id, other_account.id, other_category.id, "Despesa alheia")

    data = UserDataExportService(db).build_export(sample_user.id)

    descriptions = [row["description"] for row in data["transacoes"]]
    assert descriptions == ["Minha despesa"]
    assert [row["email"] for row in data["usuario"]] == [sample_user.email]
