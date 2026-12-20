"""Testes de callback da confirmação de importação demo (Open Finance).

Valida a integração callback → serviço, sem confiar no dcc.Store:
- confirmação válida
- duplo clique (zero lançamentos, zero saldo)
- conta de outro usuário rejeitada
- sem conta destino selecionada
"""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import dash_bootstrap_components as dbc
import pytest

import callbacks.openfinance_demo_callbacks as demo_callbacks
from database.enums import TransactionStatus
from database.models.account import Account
from services.balance_service import BalanceService


def _patch_runtime(monkeypatch, module, db, user_id):
    monkeypatch.setattr(module, "resolve_user", lambda *a, **kw: user_id)

    @contextmanager
    def session_ctx():
        yield db

    monkeypatch.setattr(module, "get_db_session", session_ctx)


def _account(db, user_id, *, initial="1000.00", name="Conta Real"):
    acc = Account(
        user_id=user_id,
        name=name,
        balance=Decimal(initial),
        initial_balance=Decimal(initial),
        is_active=True,
    )
    db.add(acc)
    db.commit()
    db.refresh(acc)
    return acc


def _build_items():
    """Constrói uma lista de itens de prévia (simula o dcc.Store da prévia)."""
    return [
        {
            "external_id": "OFX-DEMO-20261215-001",
            "date": date(2026, 12, 15),
            "description": "Supermercado Demo",
            "amount": Decimal("-123.45"),
            "transaction_type": "EXPENSE",
            "status": "paid",
            "preview_status": "new",
        },
        {
            "external_id": "OFX-DEMO-20261231-005",
            "date": date(2026, 12, 31),
            "description": "Aluguel Demo",
            "amount": Decimal("-800.00"),
            "transaction_type": "EXPENSE",
            "status": "paid",
            "preview_status": "new",
        },
    ]


def test_callback_confirmacao_valida(db, monkeypatch, sample_user):
    """Callback chama serviço e importa itens elegíveis, atualizando saldo."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Destino")
    _patch_runtime(monkeypatch, demo_callbacks, db, sample_user.id)

    items = _build_items()
    feedback, color, store = demo_callbacks.confirm_demo_import(
        1,
        conta_destino.id,
        [i["external_id"] for i in items],
        {"token": "teste"},
    )

    assert color == "success"
    assert "lançados" in str(feedback)
    saldo = BalanceService(db).get_account_balance(conta_destino.id, sample_user.id)
    # 1000 - 123.45 - 800 = 76.55
    assert saldo == Decimal("76.55")
    assert store["imported"] == 2


def test_callback_duplo_clique_zero_lancamentos(
    db, monkeypatch, sample_user
):
    """Segundo clique com os mesmos IDs cria zero lançamentos e não muda saldo."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Destino")
    _patch_runtime(monkeypatch, demo_callbacks, db, sample_user.id)

    items = _build_items()
    ids = [i["external_id"] for i in items]

    # 1ª confirmação.
    r1 = demo_callbacks.confirm_demo_import(
        1, conta_destino.id, ids, {"token": "teste"}
    )
    saldo_1 = BalanceService(db).get_account_balance(conta_destino.id, sample_user.id)
    assert r1[2]["imported"] == 2

    # 2ª confirmação (duplo clique).
    r2 = demo_callbacks.confirm_demo_import(
        1, conta_destino.id, ids, {"token": "teste"}
    )
    assert r2[2]["imported"] == 0
    saldo_2 = BalanceService(db).get_account_balance(conta_destino.id, sample_user.id)
    assert saldo_2 == saldo_1


def test_callback_sem_conta_destino_rejeitado(db, monkeypatch, sample_user):
    """Sem conta destino selecionada → aviso, nada grava."""
    _patch_runtime(monkeypatch, demo_callbacks, db, sample_user.id)

    items = _build_items()
    feedback, color, _ = demo_callbacks.confirm_demo_import(
        1, None, [i["external_id"] for i in items], {"token": "teste"}
    )
    assert color == "warning"
    assert "conta destino" in str(feedback).lower()


def test_callback_conta_outro_usuario_rejeitada(db, monkeypatch, sample_user):
    """Conta de outro usuário → rejeitada pelo serviço (anti-IDOR)."""
    from database.models.user import User

    outro = User(
        name="Outro",
        email="outro2@email.com",
        password_hash="x",
        is_active=True,
        is_deleted=False,
    )
    db.add(outro)
    db.commit()
    db.refresh(outro)

    conta_outro = _account(db, outro.id, initial="500.00", name="Conta Outro")
    _patch_runtime(monkeypatch, demo_callbacks, db, sample_user.id)

    items = _build_items()
    feedback, color, _ = demo_callbacks.confirm_demo_import(
        1, conta_outro.id, [i["external_id"] for i in items], {"token": "teste"}
    )
    assert color == "danger"
    assert "não encontrada" in str(feedback)

    # Saldo do outro usuário inalterado.
    saldo = BalanceService(db).get_account_balance(conta_outro.id, outro.id)
    assert saldo == Decimal("500.00")

    # Nada gravado para sample_user.
    from database.models.transaction import Transaction

    count = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_([i["external_id"] for i in items]),
        )
        .count()
    )
    assert count == 0
