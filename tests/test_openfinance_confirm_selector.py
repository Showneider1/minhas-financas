"""Testes do seletor de conta destino e fluxo de checklist da confirmação demo."""

from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

import dash_bootstrap_components as dbc
import pytest

import callbacks.openfinance_demo_callbacks as demo_callbacks
from database.enums import AccountType, TransactionStatus, TransactionType
from database.models.account import Account
from database.models.category import Category
from database.models.transaction import Transaction
from schemas.transaction_schema import TransactionCreate
from services.balance_service import BalanceService
from services.finance_service import FinanceService
from services.openfinance_demo_service import OpenFinanceDemoService


def _patch_runtime(monkeypatch, db, user_id):
    """Redireciona resolve_user e get_db_session do módulo de callback."""
    monkeypatch.setattr(demo_callbacks, "resolve_user", lambda *a, **kw: user_id)

    @contextmanager
    def session_ctx():
        yield db

    monkeypatch.setattr(demo_callbacks, "get_db_session", session_ctx)


def _account(db, user_id, *, initial="1000.00", name="Conta Real", account_type=AccountType.CHECKING):
    acc = Account(
        user_id=user_id,
        name=name,
        balance=Decimal(initial),
        initial_balance=Decimal(initial),
        is_active=True,
        account_type=account_type,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return acc


def _category(db, user_id, type_: TransactionType, name: str):
    cat = Category(
        user_id=user_id,
        name=name,
        transaction_type=type_,
        is_system=False,
    )
    db.add(cat)
    db.commit()
    db.refresh(cat)
    return cat


def _paid_tx(db, user, account, category, amount, due, description):
    return FinanceService(db).create_transaction(
        user_id=user.id,
        transaction_data=TransactionCreate(
            description=description,
            base_amount=Decimal(str(amount)),
            transaction_type=TransactionType.EXPENSE,
            category_id=category.id,
            account_id=account.id,
            purchase_date=due,
            due_date=due,
            paid_date=due,
        ),
    )


def test_load_demo_confirm_accounts_shows_only_user_checking(
    db, monkeypatch, sample_user
):
    """Conta corrente do usuário aparece; cartão e conta de outro usuário não."""
    _patch_runtime(monkeypatch, db, sample_user.id)

    # Conta corrente do usuário (deve aparecer)
    acc_checking = _account(db, sample_user.id, name="Conta Corrente", account_type=AccountType.CHECKING)
    # Cartão do usuário (não deve aparecer)
    _account(db, sample_user.id, name="Cartão Crédito", account_type=AccountType.CREDIT_CARD)

    # Conta de outro usuário (não deve aparecer)
    from database.models.user import User
    outro = User(
        name="Outro", email="outro@selector.com", password_hash="x",
        is_active=True, is_deleted=False,
    )
    db.add(outro)
    db.commit()
    db.refresh(outro)
    _account(db, outro.id, name="Conta Outro", account_type=AccountType.CHECKING)

    options = demo_callbacks.load_demo_confirm_accounts("/importacao", {"token": "teste"})

    labels = [o["label"] for o in options]
    values = [o["value"] for o in options]

    assert acc_checking.name in labels
    assert acc_checking.id in values
    assert "Cartão Crédito" not in labels
    assert "Conta Outro" not in labels


def test_load_demo_confirm_accounts_requires_auth(
    monkeypatch, db, sample_user
):
    """Sem auth_data mostra placeholder de login (nunca contas)."""
    options = demo_callbacks.load_demo_confirm_accounts("/importacao", None)
    assert len(options) == 1
    assert options[0]["value"] == ""
    assert "login" in options[0]["label"].lower()


def test_update_confirm_items_pre_selecs_eligible(
    db, monkeypatch, sample_user, sample_account, sample_category
):
    """Checklist pré-seleciona apenas itens new + PAID e trata data como string."""
    _patch_runtime(monkeypatch, db, sample_user.id)

    # Monta itens como viriam do dcc.Store (datas em string, serialização JSON)
    items = [
        {
            "external_id": "OFX-DEMO-20261215-001",
            "date": "2026-12-15",
            "description": "Supermercado Demo",
            "amount": Decimal("-123.45"),
            "transaction_type": "EXPENSE",
            "status": "PAID",
            "preview_status": "new",
        },
        {
            "external_id": "OFX-DEMO-20261216-002",
            "date": "2026-12-16",
            "description": "Farmácia Demo",
            "amount": Decimal("-45.00"),
            "transaction_type": "EXPENSE",
            "status": "PAID",
            "preview_status": "repeated",
        },
        {
            "external_id": "OFX-DEMO-20261218-004",
            "date": "2026-12-18",
            "description": "Café Demo",
            "amount": Decimal("-4.99"),
            "transaction_type": "EXPENSE",
            "status": "PENDING",
            "preview_status": "new",
        },
    ]

    options, default = demo_callbacks.update_confirm_items(items)

    # Opções contêm todos os itens
    option_values = [o["value"] for o in options]
    assert "OFX-DEMO-20261215-001" in option_values
    assert "OFX-DEMO-20261216-002" in option_values
    assert "OFX-DEMO-20261218-004" in option_values

    # Default seleciona apenas o item new + PAID (Supermercado)
    assert default == ["OFX-DEMO-20261215-001"]

    # O label contém a data formatada corretamente (string tratada)
    labels = [o["label"] for o in options]
    supermercado_label = [l for l in labels if "Supermercado Demo" in l][0]
    assert "15/12/2026" in supermercado_label


def test_update_confirm_summary_counts_import_and_skip(
    db, monkeypatch, sample_user
):
    """Resumo mostra quantas linhas importar e quantas ficarão de fora (com motivo)."""
    _patch_runtime(monkeypatch, db, sample_user.id)

    items = [
        {
            "external_id": "OFX-DEMO-20261215-001",
            "description": "Supermercado Demo",
            "amount": Decimal("-123.45"),
            "preview_status": "new",
            "status": "PAID",
        },
        {
            "external_id": "OFX-DEMO-20261216-002",
            "description": "Farmácia Demo",
            "amount": Decimal("-45.00"),
            "preview_status": "repeated",
            "status": "PAID",
        },
        {
            "external_id": "OFX-DEMO-20261218-004",
            "description": "Café Demo",
            "amount": Decimal("-4.99"),
            "preview_status": "new",
            "status": "PENDING",
        },
    ]

    # Seleciona apenas o Supermercado (elegível)
    result = demo_callbacks.update_confirm_summary(
        ["OFX-DEMO-20261215-001"], items
    )
    html_str = str(result)
    assert "será(ão) importado(s)" in html_str
    assert "1 lançamento(s) será(ão) importado(s)" in html_str
    assert "Todos os selecionados são elegíveis" in html_str

    # Seleciona o repeated e o pending (não elegíveis)
    result2 = demo_callbacks.update_confirm_summary(
        ["OFX-DEMO-20261216-002", "OFX-DEMO-20261218-004"], items
    )
    html_str2 = str(result2)
    assert "ficarão(ão) de fora" in html_str2
    assert "não é nova" in html_str2
    assert "não está efetivada" in html_str2


def test_update_confirm_summary_no_selection(
    db, monkeypatch, sample_user
):
    """Sem seleção mostra mensagem de seleção."""
    _patch_runtime(monkeypatch, db, sample_user.id)

    items = [
        {
            "external_id": "OFX-DEMO-20261215-001",
            "description": "Supermercado Demo",
            "amount": Decimal("-123.45"),
            "preview_status": "new",
            "status": "paid",
        },
    ]
    result = demo_callbacks.update_confirm_summary(None, items)
    html_str = str(result)
    assert "Selecione os itens a importar" in html_str
