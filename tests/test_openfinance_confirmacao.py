"""Testes da confirmação de importação demo (Open Finance).

Cenários:
- confirmação válida (itens new + PAID são importados)
- dois cliques na mesma prévia → zero lançamentos, zero saldo (idempotência)
- nova prévia do mesmo extrato (mesmo resultado)
- falha durante a gravação → rollback total (sem lançamentos, saldo inalterado)
- usuário tentando usar conta de outro usuário → rejeitado
- coincidência com registro manual/CSV fica de fora da confirmação
"""

from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest

from database.enums import TransactionStatus, TransactionType
from database.models.account import Account
from database.models.category import Category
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


def _selected_new_paid(db, sample_user):
    """Retorna (svc, selected_external_ids) com itens new+PAID do período."""
    svc = _svc(db)
    preview = svc.preview_demo_import(sample_user.id, "demo-conta-corrente-01", *_period())
    selected = [
        i["external_id"]
        for i in preview["items"]
        if i["preview_status"] == "new" and i["status"] == TransactionStatus.PAID.value
    ]
    return svc, selected


def test_confirmacao_valida_importa_e_atualiza_saldo(
    db, monkeypatch, sample_user
):
    """Itens new + PAID são importados para a conta destino; saldo atualiza."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Conta Destino")
    svc, selected = _selected_new_paid(db, sample_user)

    # Supermercado (-123.45) + Aluguel (-800.00) + Farmácia? não (repeated).
    # new+PAID: Supermercado (-123.45), Aluguel (-800.00). Salário é INCOME +3000.
    # Vamos selecionar só as despesas para ficar simples.
    selected_despesas = [
        eid
        for eid in selected
        if eid in ("OFX-DEMO-20261215-001", "OFX-DEMO-20261231-005")
    ]

    resultado = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        selected_despesas,
        conta_destino.id,
    )

    assert resultado["imported"] == len(selected_despesas)
    assert resultado["skipped"] == 0
    saldo = BalanceService(db).get_account_balance(conta_destino.id, sample_user.id)
    # 1000 - 123.45 - 800 = 76.55
    assert saldo == Decimal("76.55")
    assert resultado["destination_account"]["balance"] == Decimal("76.55")

    # Lançamentos gravados com external_id durável.
    gravados = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_(selected_despesas),
        )
        .all()
    )
    assert len(gravados) == len(selected_despesas)
    assert all(t.status == TransactionStatus.PAID for t in gravados)
    assert all(t.categorization_source == "demo" for t in gravados)


def test_duplo_clique_mesma_previa_zero_lancamentos_zero_saldo(
    db, monkeypatch, sample_user
):
    """Segunda confirmação dos mesmos IDs cria zero lançamentos e não muda saldo."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Conta Destino")
    svc, selected = _selected_new_paid(db, sample_user)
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
    saldo_apos_1o = BalanceService(db).get_account_balance(
        conta_destino.id, sample_user.id
    )
    assert r1["imported"] == len(selected_despesas)

    # 2ª confirmação (duplo clique) → zero lançamentos novos, saldo inalterado.
    r2 = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        selected_despesas,
        conta_destino.id,
    )
    assert r2["imported"] == 0
    assert r2["skipped"] == len(selected_despesas)
    # Após a 1ª importação, os itens já existem no banco; a prévia os vê como
    # coincidência (não "new") ou duplicidade (external_id), portanto são pulados.
    saldo_apos_2o = BalanceService(db).get_account_balance(
        conta_destino.id, sample_user.id
    )
    assert saldo_apos_2o == saldo_apos_1o

    # Não houve duplicação de linhas.
    count = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_(selected_despesas),
        )
        .count()
    )
    assert count == len(selected_despesas)


def test_nova_previa_mesmo_extrato_mesmo_resultado(
    db, monkeypatch, sample_user
):
    """Recarregar a prévia do mesmo extrato e confirmar dá o mesmo resultado."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Conta Destino")
    svc = _svc(db)

    p1 = svc.preview_demo_import(
        sample_user.id, "demo-conta-corrente-01", *_period()
    )
    p2 = svc.preview_demo_import(
        sample_user.id, "demo-conta-corrente-01", *_period()
    )
    assert len(p1["items"]) == len(p2["items"])
    assert p1["summary"] == p2["summary"]

    selected = [
        i["external_id"]
        for i in p1["items"]
        if i["preview_status"] == "new" and i["status"] == TransactionStatus.PAID.value
    ]
    r1 = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        selected,
        conta_destino.id,
    )
    # Depois de importar, uma nova prévia ainda mostra os itens, mas a confirmação
    # dos mesmos IDs pula todos por duplicidade.
    r2 = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        selected,
        conta_destino.id,
    )
    assert r2["imported"] == 0


def test_falha_durante_gravacao_rollback_total(
    db, monkeypatch, sample_user
):
    """Falha no meio do lote não deixa lançamentos nem altera saldo (rollback)."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Conta Destino")
    svc, selected = _selected_new_paid(db, sample_user)
    selected_despesas = [
        eid
        for eid in selected
        if eid in ("OFX-DEMO-20261215-001", "OFX-DEMO-20261231-005")
    ]

    # Força exceção ao tentar persistir saldo (antes do commit único).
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


def test_usuario_nao_pode_usar_conta_de_outro_usuario(
    db, monkeypatch, sample_user
):
    """Tentar confirmar com conta de outro usuário é rejeitado."""
    from database.models.user import User

    outro = User(
        name="Outro",
        email="outro@email.com",
        password_hash="x",
        is_active=True,
        is_deleted=False,
    )
    db.add(outro)
    db.commit()
    db.refresh(outro)

    conta_outro = _account(db, outro.id, initial="500.00", name="Conta Outro")
    svc, selected = _selected_new_paid(db, sample_user)
    selected_despesas = [
        eid
        for eid in selected
        if eid in ("OFX-DEMO-20261215-001", "OFX-DEMO-20261231-005")
    ]

    with pytest.raises(ValueError, match="não encontrada"):
        svc.confirm_demo_import(
            sample_user.id,
            "demo-conta-corrente-01",
            *_period(),
            selected_despesas,
            conta_outro.id,
        )

    # Saldo da conta do outro usuário inalterado.
    saldo = BalanceService(db).get_account_balance(conta_outro.id, outro.id)
    assert saldo == Decimal("500.00")

    # Nenhum lançamento gravado para o sample_user.
    count = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id.in_(selected_despesas),
        )
        .count()
    )
    assert count == 0


def test_coincidencia_manual_csv_fica_de_fora(
    db, monkeypatch, sample_user, sample_account, sample_category
):
    """Itens com coincidência manual ou CSV ficam de fora da confirmação."""
    conta_destino = _account(db, sample_user.id, initial="1000.00", name="Conta Destino")
    svc = _svc(db)

    # Lançamento real coincidente com "Salário Demo" (item 003).
    _paid_tx(
        db,
        sample_user,
        sample_account,
        sample_category,
        "3000.00",
        date(2026, 12, 17),
        "Salário Demo",
    )

    preview = svc.preview_demo_import(
        sample_user.id, "demo-conta-corrente-01", *_period()
    )
    salario = next(
        i
        for i in preview["items"]
        if i["external_id"] == "OFX-DEMO-20261217-003"
    )
    assert salario["preview_status"] == "manual_match"

    # Tentar confirmar o Salário Demo → fica de fora (não é "new").
    resultado = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        ["OFX-DEMO-20261217-003"],
        conta_destino.id,
    )
    assert resultado["imported"] == 0
    assert resultado["skipped"] == 1
    assert "não é nova" in resultado["skipped_details"][0]["reason"]

    # Nenhum lançamento gravado para esse external_id.
    count = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.external_id == "OFX-DEMO-20261217-003",
        )
        .count()
    )
    assert count == 0



def test_saldo_persistido_sincronizado_apos_confirmacao(db, sample_user):
    """Regression: Account.balance (cache) deve coincidir com o calculado apos confirmar.

    Defeito anterior: sessao com autoflush=False; a soma nao via as transacoes
    pendentes e persistia saldo desatualizado (0) mesmo gravando o lancamento.
    """
    conta = _account(db, sample_user.id, initial="1000.00", name="Destino")
    svc = _svc(db)
    r = svc.confirm_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        *_period(),
        ["OFX-DEMO-20261215-001"],  # Supermercado -123.45
        conta.id,
    )
    assert r["imported"] == 1

    db.refresh(conta)
    calculado = BalanceService(db).get_account_balance(conta.id, sample_user.id)
    assert calculado == Decimal("876.55")
    # O cache persistido precisa coincidir com o calculado.
    assert conta.balance == calculado
    assert BalanceService(db).reconcile(sample_user.id)["ok"] is True

