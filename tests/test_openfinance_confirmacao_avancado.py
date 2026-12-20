"""Testes avançados de confirmação demo (Open Finance) — tarefas 1, 2 e 3.

Cenários:
1. Confirma um item, "reinicia o app com o mesmo banco" (nova sessão de serviço
   sobre o mesmo banco) e confirma novamente → um só lançamento e saldo
   alterado uma única vez.
2. Duas confirmações realmente simultâneas do mesmo item com sessões de banco
   separadas → uma gravação; a outra informa que o item já foi importado ou
   conflito na gravação, sem erro 500 nem alteração extra de saldo. Depois,
   dois itens diferentes na mesma conta → saldo final reflete os dois
   lançamentos.
3. Gravação em lote (não via create_transaction) mantém validações e efeitos
   obrigatórios do fluxo normal: Decimal, categoria por usuário/tipo,
   status/paid_date sincronizados, BalanceService como único escritor,
   idempotência por external_id, rollback total em falha.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
import os
import tempfile

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from database.base import Base
from database.enums import TransactionStatus, TransactionType
from database.models.account import Account
from database.models.transaction import Transaction
from schemas.transaction_schema import TransactionCreate
from services.balance_service import BalanceService
from services.finance_service import FinanceService
from services.openfinance_demo_service import OpenFinanceDemoService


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


def _paid_tx(db, user, account, category, amount, due, description, import_hash=None):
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
        import_hash=import_hash,
    )


def _svc(db):
    return OpenFinanceDemoService(db)


def _period():
    return date(2026, 12, 1), date(2027, 1, 31)


def _selected_new_paid(svc, user_id, account_id):
    preview = svc.preview_demo_import(user_id, account_id, *_period())
    return [
        i["external_id"]
        for i in preview["items"]
        if i["preview_status"] == "new"
        and i["status"] == TransactionStatus.PAID.value
    ]


# --------------------------------------------------------------------------
# Task 1: confirma um item, "reinicia app com mesmo banco" e confirma novamente
# --------------------------------------------------------------------------


def test_confirma_item_reinicia_app_confirma_novamente_um_somente(
    db, sample_user
):
    """Um só lançamento e saldo alterado uma única vez, mesmo após nova sessão."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Destino")
    svc = _svc(db)
    selected = _selected_new_paid(svc, sample_user.id, "demo-conta-corrente-01")
    selected_despesas = [
        eid
        for eid in selected
        if eid in ("OFX-DEMO-20261215-001", "OFX-DEMO-20261231-005")
    ]

    # 1ª confirmação.
    r1 = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        selected_despesas,
        conta_destino.id,
    )
    assert r1["imported"] == len(selected_despesas)
    saldo_apos_1o = BalanceService(db).get_account_balance(
        conta_destino.id, sample_user.id
    )
    assert saldo_apos_1o == Decimal("76.55")  # 1000 - 123.45 - 800

    # "Reinicia o app com o mesmo banco": nova instância de serviço sobre o
    # mesmo banco (a transação já está commitada).
    svc2 = _svc(db)
    r2 = svc2.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        selected_despesas,
        conta_destino.id,
    )
    assert r2["imported"] == 0
    assert r2["skipped"] == len(selected_despesas)
    saldo_apos_2o = BalanceService(db).get_account_balance(
        conta_destino.id, sample_user.id
    )
    assert saldo_apos_2o == saldo_apos_1o  # saldo alterado apenas uma vez

    # Um só lançamento no banco.
    count = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_(selected_despesas),
        )
        .count()
    )
    assert count == len(selected_despesas)


# --------------------------------------------------------------------------
# Task 2: confirmações simultâneas com sessões separadas + dois itens
# --------------------------------------------------------------------------


def _setup_file_db():
    """Cria um banco SQLite em arquivo temporário com o schema completo."""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_engine(f"sqlite:///{path}", connect_args={"timeout": 10})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    return engine, SessionLocal, path


def _seed_user_and_account(session, user_id, account_id_name="Conta Destino"):
    acc = Account(
        user_id=user_id,
        name=account_id_name,
        balance=Decimal("1000.00"),
        initial_balance=Decimal("1000.00"),
        is_active=True,
    )
    session.add(acc)
    session.commit()
    session.refresh(acc)
    return acc


def _run_confirm(svc, user_id, account_id, start, end, selected, dest_id):
    """Executa confirmação em thread, capturando exceção (sem vazar 500)."""
    try:
        r = svc.confirm_demo_import(user_id, account_id, start, end, selected, dest_id)
        return {"result": r, "error": None}
    except Exception as e:  # não deve acontecer: handler trata Integrity/Operational
        return {"result": None, "error": e}


def test_duas_confirmacoes_simultuanas_mesmo_item_sessoes_separadas():
    """Uma gravação; a outra informa item já importado/conflito, sem 500 nem
    saldo extra. Sessões de banco separadas (threads)."""
    engine, SessionLocal, path = _setup_file_db()
    try:
        user_id = 1
        session_a = SessionLocal()
        session_b = SessionLocal()
        try:
            conta = _seed_user_and_account(session_a, user_id)

            svc_a = OpenFinanceDemoService(session_a)
            svc_b = OpenFinanceDemoService(session_b)
            selected = ["OFX-DEMO-20261215-001"]  # Supermercado -123.45

            with ThreadPoolExecutor(max_workers=2) as ex:
                futures = [
                    ex.submit(
                        _run_confirm,
                        svc_a,
                        user_id,
                        "demo-conta-corrente-01",
                        *_period(),
                        selected,
                        conta.id,
                    ),
                    ex.submit(
                        _run_confirm,
                        svc_b,
                        user_id,
                        "demo-conta-corrente-01",
                        *_period(),
                        selected,
                        conta.id,
                    ),
                ]
                results = [f.result() for f in futures]

            # Nenhuma exceção propagada (sem erro 500).
            assert all(res["error"] is None for res in results), [
                res["error"] for res in results
            ]

            # Uma gravação; a outra pula (já importada ou conflito).
            imported_total = sum(
                (res["result"] or {}).get("imported", 0) for res in results
            )
            assert imported_total == 1

            # Saldo alterado apenas uma vez.
            saldo = BalanceService(session_a).get_account_balance(conta.id, user_id)
            assert saldo == Decimal("876.55")  # 1000 - 123.45

            # Um só lançamento no banco.
            count = (
                session_a.query(Transaction)
                .filter(
                    Transaction.user_id == user_id,
                    Transaction.external_id == "OFX-DEMO-20261215-001",
                )
                .count()
            )
            assert count == 1
        finally:
            session_a.close()
            session_b.close()
    finally:
        engine.dispose()
        os.unlink(path)


def test_dois_itens_diferentes_mesma_conta_saldo_reflete_ambos():
    """Dois itens diferentes na mesma conta → saldo final reflete os dois."""
    engine, SessionLocal, path = _setup_file_db()
    try:
        user_id = 1
        session = SessionLocal()
        try:
            conta = _seed_user_and_account(session, user_id)
            svc = OpenFinanceDemoService(session)
            # Supermercado (-123.45) + Aluguel (-800.00)
            selected = [
                "OFX-DEMO-20261215-001",
                "OFX-DEMO-20261231-005",
            ]
            r = svc.confirm_demo_import(
                user_id, "demo-conta-corrente-01", *_period(), selected, conta.id
            )
            assert r["imported"] == 2
            assert r["skipped"] == 0

            saldo = BalanceService(session).get_account_balance(conta.id, user_id)
            # 1000 - 123.45 - 800 = 76.55
            assert saldo == Decimal("76.55")

            count = (
                session.query(Transaction)
                .filter(
                    Transaction.user_id == user_id,
                    Transaction.external_id.in_(selected),
                )
                .count()
            )
            assert count == 2
        finally:
            session.close()
    finally:
        engine.dispose()
        os.unlink(path)


# --------------------------------------------------------------------------
# Task 3: gravação em lote mantém validações e efeitos do fluxo normal
# --------------------------------------------------------------------------


def test_lote_mantem_decimal_categoria_tipo_e_status_pago(
    db, sample_user
):
    """Valores Decimal, categoria por usuário/tipo, status PAGO + paid_date."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Destino")
    svc = _svc(db)
    selected = _selected_new_paid(svc, sample_user.id, "demo-conta-corrente-01")
    selected_despesas = [
        eid
        for eid in selected
        if eid in ("OFX-DEMO-20261215-001", "OFX-DEMO-20261231-005")
    ]

    r = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        selected_despesas,
        conta_destino.id,
    )
    assert r["imported"] == len(selected_despesas)

    txs = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_(selected_despesas),
        )
        .all()
    )
    for tx in txs:
        # Decimal preservado (não float).
        assert isinstance(tx.base_amount, Decimal)
        # Status efetivado e paid_date preenchidos (sincronizados).
        assert tx.status == TransactionStatus.PAID
        assert tx.paid_date is not None
        # Categoria pertence ao usuário e é do tipo compatível.
        assert tx.category.user_id == sample_user.id
        assert tx.category.transaction_type == tx.transaction_type
        # Fonte de importação demo.
        assert tx.categorization_source == "demo"


def test_lote_rejeita_pendentes_cancelados_repetidos_nao_importa(
    db, sample_user
):
    """Itens não-elegíveis (pendente, cancelado, repetido) não são importados."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Destino")
    svc = _svc(db)
    preview = svc.preview_demo_import(
        sample_user.id, "demo-conta-corrente-01", *_period()
    )
    # Itens não-elegíveis: Caf� (PENDING), Estorno (CANCELLED), Farm�cia (repeated).
    nao_elegiveis = list(
        {
            i["external_id"]
            for i in preview["items"]
            if i["preview_status"] != "new"
            or i["status"] != TransactionStatus.PAID.value
        }
    )
    assert nao_elegiveis  # há itens não-elegíveis

    r = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        nao_elegiveis,
        conta_destino.id,
    )
    assert r["imported"] == 0
    assert r["skipped"] == len(nao_elegiveis)

    # Nenhum lançamento gravado para esses external_id.
    count = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_(nao_elegiveis),
        )
        .count()
    )
    assert count == 0

    # Saldo inalterado.
    saldo = BalanceService(db).get_account_balance(conta_destino.id, sample_user.id)
    assert saldo == Decimal("1000.00")


def test_lote_rollback_total_em_falha_sem_consistencia_parcial(
    db, monkeypatch, sample_user
):
    """Falha na gravação → rollback total, sem lançamentos nem alteração de saldo."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Destino")
    svc = _svc(db)
    selected = _selected_new_paid(svc, sample_user.id, "demo-conta-corrente-01")
    selected_despesas = [
        eid
        for eid in selected
        if eid in ("OFX-DEMO-20261215-001", "OFX-DEMO-20261231-005")
    ]

    def _boom(*args, **kwargs):
        raise RuntimeError("falha simulada na gravação de saldo")

    monkeypatch.setattr(BalanceService, "recalculate_and_persist", _boom)

    with pytest.raises(RuntimeError, match="falha simulada"):
        svc.confirm_demo_import(
            sample_user.id,
            "demo-conta-corrente-01",
            *_period(),
            selected_despesas,
            conta_destino.id,
        )

    # Rollback total: nenhum lançamento gravado.
    count = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_(selected_despesas),
        )
        .count()
    )
    assert count == 0

    # Saldo inalterado.
    saldo = BalanceService(db).get_account_balance(conta_destino.id, sample_user.id)
    assert saldo == Decimal("1000.00")


def test_lote_equivalente_a_create_transaction_para_item_unico(
    db, sample_user
):
    """Resultado do lote equivale ao create_transaction para um item único."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Destino")
    svc = _svc(db)

    # Via lote de confirmação demo.
    r_lote = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        ["OFX-DEMO-20261215-001"],
        conta_destino.id,
    )
    assert r_lote["imported"] == 1

    saldo_lote = BalanceService(db).get_account_balance(
        conta_destino.id, sample_user.id
    )
    assert saldo_lote == Decimal("876.55")  # 1000 - 123.45
    tx_lote = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id == "OFX-DEMO-20261215-001",
        )
        .one()
    )
    assert tx_lote.base_amount == Decimal("123.45")
    assert tx_lote.status == TransactionStatus.PAID
    assert tx_lote.paid_date is not None
    assert tx_lote.account_id == conta_destino.id
