"""Fluxo Dash: despesa paga → saldo → cancelamento (nível de callback).

Valida o caminho tela → callback → serviço sem renderização de browser:
- conta com saldo inicial R$ 1.000,00
- cadastra despesa paga de R$ 123,45
- confere saldo R$ 876,55 e extrato com o lançamento
- cancela e confere saldo R$ 1.000,00 + status CANCELLED

Limite documentado: não há utilitários de browser full (dash.testing/selenium)
no projeto. A validação é feita nos callbacks (mesma infra dos testes
test_ui_*.py existentes), não na renderização visual da tela.
"""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import dash_bootstrap_components as dbc
import pytest

import callbacks.extrato_callbacks as extrato_callbacks
import callbacks.transactions_callbacks as transaction_callbacks
from database.enums import TransactionStatus, TransactionType
from database.models.account import Account
from database.models.transaction import Transaction
from services.balance_service import BalanceService


def _patch_runtime(monkeypatch, module, db, user_id):
    """Redireciona resolve_user e get_db_session de um módulo de callback."""
    monkeypatch.setattr(module, "resolve_user", lambda *a, **kw: user_id)

    @contextmanager
    def session_ctx():
        yield db

    monkeypatch.setattr(module, "get_db_session", session_ctx)


def _salvar_despesa(db, monkeypatch, user, account, category, *, valor="123,45", pago=True):
    _patch_runtime(monkeypatch, transaction_callbacks, db, user.id)
    hoje = date.today()
    return transaction_callbacks.salvar_transacao(
        n_clicks=1,
        auth_data={"token": "teste"},
        edit_id=None,
        tipo="EXPENSE",
        metodo="CONTA",
        valor=valor,
        descricao="Supermercado",
        categoria_id=str(category.id),
        conta_id=str(account.id),
        cartao_id=None,
        conta_origem_id=None,
        conta_destino_id=None,
        data_compra=hoje.isoformat(),
        data_vencimento=hoje.isoformat(),
        data_pagamento=hoje.isoformat() if pago else None,
        pago=pago,
        parcela_atual=1,
        total_parcelas=1,
        cartao_parcelas=1,
        reload_counter=0,
    )


def _extrato_do_mes(db, monkeypatch, user, account, category):
    _patch_runtime(monkeypatch, extrato_callbacks, db, user.id)
    hoje = date.today()
    return extrato_callbacks.update_extrato(
        month=hoje.month,
        year=hoje.year,
        search=None,
        acc_id=str(account.id),
        cat_id=str(category.id),
        type_="EXPENSE",
        status="ALL",
        _reload=0,
        page=1,
        auth_data={"token": "teste"},
    )


def _cancelar(db, monkeypatch, user, tx_id):
    _patch_runtime(monkeypatch, extrato_callbacks, db, user.id)
    return extrato_callbacks.confirmar_del(1, tx_id, {"token": "teste"}, 0)


def _ultima_transacao(db, user, account):
    return (
        db.query(Transaction)
        .filter(Transaction.user_id == user.id, Transaction.account_id == account.id)
        .order_by(Transaction.id.desc())
        .first()
    )


def test_fluxo_despesa_paga_saldo_e_cancelamento(
    db, monkeypatch, sample_user, sample_category
):
    # Conta com saldo inicial R$ 1.000,00.
    account = Account(
        user_id=sample_user.id,
        name="Conta Fluxo",
        balance=Decimal("1000.00"),
        initial_balance=Decimal("1000.00"),
        is_active=True,
    )
    db.add(account)
    db.commit()
    db.refresh(account)

    bal = BalanceService(db)
    assert bal.get_account_balance(account.id, sample_user.id) == Decimal("1000.00")

    # 1) Cadastra despesa paga de R$ 123,45 via callback (tela → serviço).
    alerta, _reload, modal_aberto = _salvar_despesa(
        db, monkeypatch, sample_user, account, sample_category, valor="123,45", pago=True
    )
    assert isinstance(alerta, dbc.Alert)
    assert alerta.color == "success"
    assert "criado com sucesso" in str(alerta.children)
    assert modal_aberto is False

    tx = _ultima_transacao(db, sample_user, account)
    assert tx is not None
    assert tx.transaction_type == TransactionType.EXPENSE
    assert tx.status == TransactionStatus.PAID
    assert tx.base_amount == Decimal("123.45")
    assert tx.paid_date is not None

    # Saldo depois da despesa paga: 1000,00 - 123,45 = 876,55.
    assert bal.get_account_balance(account.id, sample_user.id) == Decimal("876.55")

    # Extrato exibe o lançamento.
    table, _cards, count, _pagination = _extrato_do_mes(
        db, monkeypatch, sample_user, account, sample_category
    )
    assert "1 lançamento(s) encontrado(s)" in count
    assert "Supermercado" in str(table)

    # 2) Cancela o lançamento pago.
    result = _cancelar(db, monkeypatch, sample_user, tx.id)
    assert result[0] is False  # modal de confirmação fechado

    db.refresh(tx)
    assert tx.status == TransactionStatus.CANCELLED

    # Saldo volta ao inicial (estorno terminal, sem compensatório duplo).
    assert bal.get_account_balance(account.id, sample_user.id) == Decimal("1000.00")
