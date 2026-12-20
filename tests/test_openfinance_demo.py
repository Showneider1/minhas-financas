"""Testes da prévia de extrato Open Finance (modo de demonstração).

Validações:
- extrato repetido (ID repetido na mesma origem/conta)
- itens paginados sem omissões
- valores em centavos
- datas na virada do mês
- pendentes vs efetivados
- falha da fonte sem sucesso parcial
- isolamento entre dois usuários fictícios
- prévia não altera saldo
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


def _account(db, user_id, *, initial="1000.00", name="Conta Corrente"):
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


def _pending_tx(db, user, account, category, amount, due, description):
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
            paid_date=None,
        ),
    )


def _svc(db):
    return OpenFinanceDemoService(db)


def test_demo_accounts_return_checking_brl(db, sample_user):
    svc = _svc(db)
    accounts = svc.get_demo_accounts(sample_user.id)
    assert len(accounts) == 1
    assert accounts[0]["account_type"] == "CHECKING"
    assert accounts[0]["currency"] == "BRL"
    assert accounts[0]["balance"] == Decimal("1000.00")


def test_demo_preview_new_repeated_and_manual_match(
    db, monkeypatch, sample_user, sample_account, sample_category
):
    """Nova, ID repetido e coincidência manual são diferenciadas."""
    # Lançamento real no banco com mesma data/valor/descrição do item 003.
    _paid_tx(
        db,
        sample_user,
        sample_account,
        sample_category,
        "3000.00",
        date(2026, 12, 17),
        "Salário Demo",
    )

    data = _svc(db).preview_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        date(2026, 12, 1),
        date(2026, 12, 31),
    )

    items = data["items"]
    by_ext = {i["external_id"]: i for i in items}

    # Item 001: nova (sem correspondente no banco).
    assert by_ext["OFX-DEMO-20261215-001"]["preview_status"] == "new"

    # Item 002 (duas linhas): ID repetido na mesma origem/conta.
    repeated = [i for i in items if i["preview_status"] == "repeated"]
    assert len(repeated) == 2
    assert all(i["external_id"] == "OFX-DEMO-20261216-002" for i in repeated)

    # Item 003: coincidência manual (mesma data/valor/desc de lançamento real).
    assert by_ext["OFX-DEMO-20261217-003"]["preview_status"] == "manual_match"

    # Resumo coerente.
    assert data["summary"]["total"] == len(items)
    assert data["summary"]["new"] >= 1
    assert data["summary"]["repeated"] == 2
    assert data["summary"]["manual_match"] >= 1


def test_demo_centavos_e_status(db, sample_user, sample_account):
    """Valor em centavos preservado e status pendente/efetivado/cancelado."""
    data = _svc(db).preview_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        date(2026, 12, 1),
        date(2027, 1, 31),
    )
    by_ext = {i["external_id"]: i for i in data["items"]}

    # Centavos preservados (sem float).
    assert by_ext["OFX-DEMO-20261218-004"]["amount"] == Decimal("-4.99")
    assert by_ext["OFX-DEMO-20261218-004"]["status"] == TransactionStatus.PENDING.value
    assert by_ext["OFX-DEMO-20261218-004"]["preview_status"] == "new"

    # Efetivado.
    assert by_ext["OFX-DEMO-20261215-001"]["status"] == TransactionStatus.PAID.value

    # Cancelado na origem.
    assert by_ext["OFX-DEMO-20261220-007"]["status"] == TransactionStatus.CANCELLED.value


def test_demo_virada_do_mes(db, sample_user, sample_account):
    """Datas na virada do mês (31/12/2026 e 01/01/2027) entram no período."""
    data = _svc(db).preview_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        date(2026, 12, 30),
        date(2027, 1, 2),
    )
    ext_ids = {i["external_id"] for i in data["items"]}
    assert "OFX-DEMO-20261231-005" in ext_ids
    assert "OFX-DEMO-20270101-006" in ext_ids


def test_demo_paginacao_sem_omissoes(db, sample_user, sample_account):
    """Todos os itens aparecem em alguma página (sem omissões)."""
    svc = _svc(db)
    data = svc.preview_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        date(2026, 12, 1),
        date(2027, 1, 31),
    )
    all_items = data["items"]
    assert len(all_items) == len(svc.DEMO_TRANSACTIONS)

    seen = set()
    page = 1
    while True:
        page_items, pagination = svc.paginate(all_items, page)
        for it in page_items:
            seen.add(it["external_id"])
        if not pagination["has_next"]:
            break
        page += 1
        if page > 50:  # segurança contra loop infinito
            break

    assert seen == {it["external_id"] for it in all_items}


def test_demo_fonte_invalida_sem_sucesso_parcial(db, sample_user, sample_account):
    """Conta inexistente → erro, sem itens (sem sucesso parcial)."""
    with pytest.raises(ValueError):
        _svc(db).preview_demo_import(
            sample_user.id,
            "conta-inexistente",
            date(2026, 12, 1),
            date(2026, 12, 31),
        )


def test_demo_isolamento_usuarios(
    db, sample_user, sample_account, sample_category
):
    """Dois usuários fictícios veem lançamentos reais isolados (coincidência)."""
    # Cria segundo usuário e conta.
    from database.models.user import User

    other = User(
        name="Outro Demo",
        email="outro-demo@email.com",
        password_hash="x",
        is_active=True,
        is_deleted=False,
    )
    db.add(other)
    db.commit()
    db.refresh(other)

    other_acc = Account(
        user_id=other.id,
        name="Conta Outro Demo",
        balance=Decimal("2000.00"),
        initial_balance=Decimal("2000.00"),
        is_active=True,
    )
    db.add(other_acc)
    db.commit()
    db.refresh(other_acc)

    other_cat = _category(db, other.id, TransactionType.EXPENSE, "Cat Outro")
    # Lançamento real do OUTRO usuário, mas NÃO coincidente com o item 003
    # (descrição/valor diferentes). Valida isolamento: o outro usuário não
    # deve ver a coincidência do sample_user.
    _paid_tx(
        db,
        other,
        other_acc,
        other_cat,
        "150.00",
        date(2026, 12, 17),
        "Outra Compra Demo",
    )

    # sample_user não tem lançamento coincidente → item 003 é "new".
    data_user = _svc(db).preview_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        date(2026, 12, 1),
        date(2026, 12, 31),
    )
    by_user = {i["external_id"]: i for i in data_user["items"]}
    assert by_user["OFX-DEMO-20261217-003"]["preview_status"] == "new"

    # Para testar isolamento de coincidência real, adicionamos lançamento ao
    # sample_user e verificamos que só ele vê a coincidência.
    _paid_tx(
        db,
        sample_user,
        sample_account,
        sample_category,
        "3000.00",
        date(2026, 12, 17),
        "Salário Demo",
    )
    data_user2 = _svc(db).preview_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        date(2026, 12, 1),
        date(2026, 12, 31),
    )
    by_user2 = {i["external_id"]: i for i in data_user2["items"]}
    assert by_user2["OFX-DEMO-20261217-003"]["preview_status"] == "manual_match"

    # Outro usuário (mesmas fixtures demo) não vê coincidência do sample_user.
    data_other = _svc(db).preview_demo_import(
        other.id,
        "demo-conta-corrente-01",
        date(2026, 12, 1),
        date(2026, 12, 31),
    )
    by_other = {i["external_id"]: i for i in data_other["items"]}
    assert by_other["OFX-DEMO-20261217-003"]["preview_status"] == "new"


def test_demo_previa_nao_altera_saldo(db, sample_user):
    """Abrir/atualizar a prévia não muda o saldo da conta."""
    account = _account(db, sample_user.id, initial="1000.00")
    bal = BalanceService(db)
    saldo_antes = bal.get_account_balance(account.id, sample_user.id)
    assert saldo_antes == Decimal("1000.00")

    # Várias prévias (consulta somente leitura).
    for _ in range(3):
        _svc(db).preview_demo_import(
            sample_user.id,
            "demo-conta-corrente-01",
            date(2026, 12, 1),
            date(2027, 1, 31),
        )

    saldo_depois = bal.get_account_balance(account.id, sample_user.id)
    assert saldo_depois == Decimal("1000.00")

    # Nenhum lançamento foi gravado.
    assert (
        db.query(Transaction)
        .filter(Transaction.external_id.like("OFX-DEMO-%"))
        .count()
        == 0
    )


def test_demo_csv_match_via_import_hash(
    db, monkeypatch, sample_user, sample_account, sample_category
):
    """Lançamento com import_hash (prévia CSV) → csv_match."""
    _paid_tx(
        db,
        sample_user,
        sample_account,
        sample_category,
        "3000.00",
        date(2026, 12, 17),
        "Salário Demo",
    )
    # Marca o lançamento real como proveniente de importação CSV.
    tx = (
        db.query(Transaction)
        .filter(
            Transaction.user_id == sample_user.id,
            Transaction.description == "Salário Demo",
        )
        .first()
    )
    tx.import_hash = "import-csv-demo-hash"
    db.commit()

    data = _svc(db).preview_demo_import(
        sample_user.id,
        "demo-conta-corrente-01",
        date(2026, 12, 1),
        date(2026, 12, 31),
    )
    by_ext = {i["external_id"]: i for i in data["items"]}
    assert by_ext["OFX-DEMO-20261217-003"]["preview_status"] == "csv_match"
