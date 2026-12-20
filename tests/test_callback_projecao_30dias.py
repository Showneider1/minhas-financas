"""Callback do card Saldo Projetado (30 dias) — dashboard-card-projecao.

Garante que o card recebe do serviço e exibe:
- saldo atual, entradas previstas, saídas previstas, saldo projetado
- vencidos em separado
Não recalcula no callback; o serviço é a fonte.
"""

from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal

import dash_bootstrap_components as dbc
import pytest

import callbacks.dashboard_forecast_callback as forecast_callback
from database.enums import TransactionType
from database.models.account import Account
from database.models.category import Category
from schemas.transaction_schema import TransactionCreate
from services.finance_service import FinanceService


def _patch_runtime(monkeypatch, module, db, user_id):
    """Redireciona resolve_user e get_db_session do módulo de callback."""
    monkeypatch.setattr(module, "resolve_user", lambda *a, **kw: user_id)

    @contextmanager
    def session_ctx():
        yield db

    monkeypatch.setattr(module, "get_db_session", session_ctx)


def _account(db, user_id, *, initial="1000.00"):
    acc = Account(
        user_id=user_id,
        name="Conta Projeção",
        balance=Decimal(initial),
        initial_balance=Decimal(initial),
        is_active=True,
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


def _pending_tx(
    db, user, account, category, type_: TransactionType, amount, due, description
):
    return FinanceService(db).create_transaction(
        user_id=user.id,
        transaction_data=TransactionCreate(
            description=description,
            base_amount=Decimal(str(amount)),
            transaction_type=type_,
            category_id=category.id,
            account_id=account.id,
            purchase_date=due,
            due_date=due,
            paid_date=None,  # PENDING
        ),
    )


def test_callback_card_exibe_saldo_atual_entradas_saidas_projetado(
    db, monkeypatch, sample_user
):
    """R$ 1.000 + R$ 200 entrada − R$ 350 saída = R$ 850 projetado."""
    today = date.today()
    account = _account(db, sample_user.id, initial="1000.00")
    inc_cat = _category(db, sample_user.id, TransactionType.INCOME, "Entrada")
    des_cat = _category(db, sample_user.id, TransactionType.EXPENSE, "Saída")

    _pending_tx(
        db,
        sample_user,
        account,
        inc_cat,
        TransactionType.INCOME,
        "200.00",
        today + timedelta(days=5),
        "Entrada prevista",
    )
    _pending_tx(
        db,
        sample_user,
        account,
        des_cat,
        TransactionType.EXPENSE,
        "350.00",
        today + timedelta(days=10),
        "Saída prevista",
    )

    _patch_runtime(monkeypatch, forecast_callback, db, sample_user.id)

    result = forecast_callback.update_forecast(
        start_date=today.isoformat(),
        end_date=(today + timedelta(days=30)).isoformat(),
        _reload=0,
        auth_data={"token": "teste"},
    )

    assert isinstance(result, dbc.Card)
    html_str = str(result)
    assert "Saldo Projetado (30 dias)" in html_str
    assert "R$ 1.000,00" in html_str  # saldo atual
    assert "R$ 850,00" in html_str  # saldo projetado
    assert "R$ 200,00" in html_str  # entradas previstas
    assert "R$ 350,00" in html_str  # saídas previstas


def test_callback_card_exibe_vencidos_em_separado(db, monkeypatch, sample_user):
    """Vencidos aparecem à parte e não compõem o saldo projetado."""
    today = date.today()
    account = _account(db, sample_user.id, initial="1000.00")
    des_cat = _category(db, sample_user.id, TransactionType.EXPENSE, "Saída")

    _pending_tx(
        db,
        sample_user,
        account,
        des_cat,
        TransactionType.EXPENSE,
        "100.00",
        today - timedelta(days=5),
        "Vencido",
    )
    _pending_tx(
        db,
        sample_user,
        account,
        des_cat,
        TransactionType.EXPENSE,
        "250.00",
        today + timedelta(days=8),
        "Próximo",
    )

    _patch_runtime(monkeypatch, forecast_callback, db, sample_user.id)

    result = forecast_callback.update_forecast(
        start_date=today.isoformat(),
        end_date=(today + timedelta(days=30)).isoformat(),
        _reload=0,
        auth_data={"token": "teste"},
    )

    html_str = str(result)
    # Saldo projetado considera apenas os próximos (250), não o vencido (100).
    assert "R$ 750,00" in html_str  # 1000 - 250 (vencido excluído do projetado)
    assert "Vencido" in html_str  # vencido listado à parte
    # O vencido NÃO entra nas saídas previstas (apenas os próximos entram).
    assert "R$ 250,00" in html_str  # saídas previstas = apenas o próximo


def test_callback_card_sem_lancamentos(db, monkeypatch, sample_user):
    """Sem lançamentos pendentes: zeros e saldo atual = projetado."""
    today = date.today()
    account = _account(db, sample_user.id, initial="1000.00")

    _patch_runtime(monkeypatch, forecast_callback, db, sample_user.id)

    result = forecast_callback.update_forecast(
        start_date=today.isoformat(),
        end_date=(today + timedelta(days=30)).isoformat(),
        _reload=0,
        auth_data={"token": "teste"},
    )

    html_str = str(result)
    assert "R$ 1.000,00" in html_str  # saldo atual = projetado
    assert "R$ 0,00" in html_str  # entradas e saídas zeradas
    assert "Nenhum vencido" in html_str
