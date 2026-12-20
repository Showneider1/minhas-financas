"""Testes da projeção de saldo nos próximos 30 dias (DashboardService)."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from database.enums import TransactionStatus, TransactionType
from database.models.account import Account
from database.models.category import Category
from database.models.transaction import Transaction
from schemas.transaction_schema import TransactionCreate
from services.dashboard_service import DashboardService
from services.finance_service import FinanceService


def _account(db, user_id, *, initial="1000.00", name="Conta Projeção"):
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


def _pending_tx(db, user, account, category, type_: TransactionType, amount, due, description="Pendente"):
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


def _cancelled_tx(db, user, account, category, amount, due, description="Cancelado"):
    tx = FinanceService(db).create_transaction(
        user_id=user.id,
        transaction_data=TransactionCreate(
            description=description,
            base_amount=Decimal(str(amount)),
            transaction_type=TransactionType.EXPENSE,
            category_id=category.id,
            account_id=account.id,
            purchase_date=due,
            due_date=due,
            paid_date=due,  # pago antes de cancelar
        ),
    )
    FinanceService(db).delete_transaction(tx.id, user.id)
    return tx


def test_projecao_30_dias_exemplo(db, sample_user):
    """Saldo R$ 1.000 + entrada pendente R$ 200 − saída pendente R$ 350 = R$ 850."""
    today = date.today()
    account = _account(db, sample_user.id, initial="1000.00")
    inc_cat = _category(db, sample_user.id, TransactionType.INCOME, "Entrada")
    des_cat = _category(db, sample_user.id, TransactionType.EXPENSE, "Saída")

    _pending_tx(db, sample_user, account, inc_cat, TransactionType.INCOME, "200.00", today + timedelta(days=5), "Entrada pendente")
    _pending_tx(db, sample_user, account, des_cat, TransactionType.EXPENSE, "350.00", today + timedelta(days=10), "Saída pendente")

    proj = DashboardService(db).get_projecao_30_dias(sample_user.id)

    assert proj["saldo_atual"] == Decimal("1000.00")
    assert proj["entradas_pendentes"] == Decimal("200.00")
    assert proj["saidas_pendentes"] == Decimal("350.00")
    assert proj["saldo_projetado"] == Decimal("850.00")
    assert len(proj["lancamentos_entradas"]) == 1
    assert len(proj["lancamentos_saidas"]) == 1
    assert proj["lancamentos_entradas"][0].description == "Entrada pendente"
    assert proj["lancamentos_saidas"][0].description == "Saída pendente"


def test_projecao_exclui_transfer_e_cancelado(db, sample_user):
    """TRANSFER e CANCELLED não compõem o total consolidado da projeção."""
    today = date.today()
    account = _account(db, sample_user.id, initial="1000.00")
    des_cat = _category(db, sample_user.id, TransactionType.EXPENSE, "Saída")
    trf_cat = _category(
        db, sample_user.id, TransactionType.TRANSFER, "Transferência"
    )

    # Despesa paga depois cancelada (estorno terminal) — não entra.
    _cancelled_tx(db, sample_user, account, des_cat, "999.00", today + timedelta(days=3), "Cancelada")

    # TRANSFER pendente — não entra (não é vencimento de resultado).
    # Inserido direto porque FinanceService.create_transaction rejeita TRANSFER.
    db.add(
        Transaction(
            user_id=sample_user.id,
            description="Transferência pendente",
            base_amount=Decimal("500.00"),
            transaction_type=TransactionType.TRANSFER,
            category_id=trf_cat.id,
            account_id=account.id,
            destination_account_id=account.id,
            purchase_date=today + timedelta(days=4),
            due_date=today + timedelta(days=4),
            paid_date=None,
            status=TransactionStatus.PENDING,
        )
    )
    db.commit()

    proj = DashboardService(db).get_projecao_30_dias(sample_user.id)

    assert proj["entradas_pendentes"] == Decimal("0.00")
    assert proj["saidas_pendentes"] == Decimal("0.00")
    assert proj["saldo_projetado"] == Decimal("1000.00")
    assert proj["lancamentos_entradas"] == []
    assert proj["lancamentos_saidas"] == []


def test_projecao_diferencia_vencidos_e_proximos(db, sample_user):
    """Vencidos (due < hoje) são listados à parte dos próximos vencimentos."""
    today = date.today()
    account = _account(db, sample_user.id, initial="1000.00")
    des_cat = _category(db, sample_user.id, TransactionType.EXPENSE, "Saída")

    _pending_tx(db, sample_user, account, des_cat, TransactionType.EXPENSE, "100.00", today - timedelta(days=5), "Vencido")
    _pending_tx(db, sample_user, account, des_cat, TransactionType.EXPENSE, "250.00", today + timedelta(days=8), "Próximo")

    proj = DashboardService(db).get_projecao_30_dias(sample_user.id)

    assert len(proj["vencidos"]) == 1
    assert proj["vencidos"][0].description == "Vencido"
    assert len(proj["proximos_vencimentos"]) == 1
    assert proj["proximos_vencimentos"][0].description == "Próximo"
    # Somente os próximos (dentro da janela) compõem o saldo projetado.
    assert proj["saidas_pendentes"] == Decimal("250.00")
    assert proj["saldo_projetado"] == Decimal("750.00")


def test_projecao_virada_do_mes(db, sample_user):
    """Vencimento no mês seguinte (dentro dos 30 dias) entra nos próximos vencimentos."""
    referencia = date(2026, 12, 31)  # último dia do ano/mês
    proximo_mes = date(2027, 1, 5)  # dentro da janela de 30 dias, muda mês e ano
    account = _account(db, sample_user.id, initial="1000.00")
    inc_cat = _category(db, sample_user.id, TransactionType.INCOME, "Entrada")

    _pending_tx(
        db, sample_user, account, inc_cat, TransactionType.INCOME, "300.00",
        proximo_mes, "Entrada janeiro",
    )

    proj = DashboardService(db).get_projecao_30_dias(sample_user.id, reference_date=referencia)

    assert proj["reference_date"] == referencia
    assert proj["horizon"] == date(2027, 1, 30)
    assert len(proj["lancamentos_entradas"]) == 1
    assert proj["lancamentos_entradas"][0].due_date == proximo_mes
    assert proj["entradas_pendentes"] == Decimal("300.00")
    assert proj["saldo_projetado"] == Decimal("1300.00")


def test_projecao_sem_lancamentos_retorna_zeros(db, sample_user):
    account = _account(db, sample_user.id, initial="1000.00")
    proj = DashboardService(db).get_projecao_30_dias(sample_user.id)

    assert proj["saldo_atual"] == Decimal("1000.00")
    assert proj["entradas_pendentes"] == Decimal("0.00")
    assert proj["saidas_pendentes"] == Decimal("0.00")
    assert proj["saldo_projetado"] == Decimal("1000.00")
    assert proj["vencidos"] == []
    assert proj["proximos_vencimentos"] == []
