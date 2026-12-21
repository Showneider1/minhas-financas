"""
Serviço de demonstração Open Finance — prévia de extrato (modo demo).

Dados locais por fixtures fictícias. Características:
- Não acessa banco externo.
- Não usa credenciais bancárias, login de internet banking ou conectores live.
- Não grava lançamentos.
- Não altera saldo (saldo de consulta é obtido somente de leitura).
- Não exige migração.
- Limite da demonstração: conta corrente em BRL.
- Normalização: conta, identificador da transação na origem, data, descrição,
  status, moeda e valor em Decimal (sem conversão intermediária para float).

A prévia consulta lançamentos já existentes no banco (somente leitura,
filtrados por user_id — anti-IDOR) apenas para detecção de coincidência
com lançamento manual ou importação CSV prévia. Não descarta nem vincula
automaticamente por data e valor.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from database.enums import TransactionStatus, TransactionType
from database.models.category import Category
from database.models.transaction import Transaction
from services.account_service import AccountService
from services.balance_service import BalanceService
from utils.money import to_money2

CURRENCY = "BRL"
PAGE_SIZE = 10

ZERO = Decimal("0.00")


def _normalize_description(description: str) -> str:
    """Normaliza descrição para detecção de coincidência (sem PII)."""
    return " ".join((description or "").casefold().split())


def _money(value: Any) -> Decimal:
    """Assegura Decimal em valores monetários (rejeita float/bool)."""
    return to_money2(value, where="openfinance.demo.amount")


class OpenFinanceDemoService:
    """Prévia de extrato bancário em modo de demonstração (fixtures locais)."""

    # ------------------------------------------------------------------
    # Fixtures locais: contas corrente em BRL (modo demonstração).
    # ------------------------------------------------------------------
    DEMO_ACCOUNTS = [
        {
            "account_id": "demo-conta-corrente-01",
            "name": "Conta Corrente Demo",
            "account_type": "CHECKING",
            "currency": CURRENCY,
            "balance": Decimal("1000.00"),
        }
    ]

    # ------------------------------------------------------------------
    # Fixtures locais: transações da origem bancária (modo demonstração).
    # external_id é o identificador da transação na origem bancária fictícia.
    # ------------------------------------------------------------------
    DEMO_TRANSACTIONS = [
        # Transação nova (não há correspondente no banco do usuário).
        {
            "external_id": "OFX-DEMO-20261215-001",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2026, 12, 15),
            "description": "Supermercado Demo",
            "amount": Decimal("-123.45"),
            "transaction_type": TransactionType.EXPENSE,
            "status": TransactionStatus.PAID,
        },
        # ID repetido na mesma origem/conta (mesmo external_id duas vezes).
        {
            "external_id": "OFX-DEMO-20261216-002",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2026, 12, 16),
            "description": "Farmácia Demo",
            "amount": Decimal("-45.00"),
            "transaction_type": TransactionType.EXPENSE,
            "status": TransactionStatus.PAID,
        },
        {
            "external_id": "OFX-DEMO-20261216-002",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2026, 12, 16),
            "description": "Farmácia Demo",
            "amount": Decimal("-45.00"),
            "transaction_type": TransactionType.EXPENSE,
            "status": TransactionStatus.PAID,
        },
        # Coincidência possível com lançamento manual/CSV (data+valor+desc).
        {
            "external_id": "OFX-DEMO-20261217-003",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2026, 12, 17),
            "description": "Salário Demo",
            "amount": Decimal("3000.00"),
            "transaction_type": TransactionType.INCOME,
            "status": TransactionStatus.PAID,
        },
        # Valor em centavos.
        {
            "external_id": "OFX-DEMO-20261218-004",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2026, 12, 18),
            "description": "Café Demo",
            "amount": Decimal("-4.99"),
            "transaction_type": TransactionType.EXPENSE,
            "status": TransactionStatus.PENDING,
        },
        # Data na virada do mês (último dia de dezembro).
        {
            "external_id": "OFX-DEMO-20261231-005",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2026, 12, 31),
            "description": "Aluguel Demo",
            "amount": Decimal("-800.00"),
            "transaction_type": TransactionType.EXPENSE,
            "status": TransactionStatus.PAID,
        },
        # Data na virada do mês (primeiro dia de janeiro).
        {
            "external_id": "OFX-DEMO-20270101-006",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2027, 1, 1),
            "description": "Salário Janeiro Demo",
            "amount": Decimal("3000.00"),
            "transaction_type": TransactionType.INCOME,
            "status": TransactionStatus.PENDING,
        },
        # Cancelado na origem (não deve ser efetivado).
        {
            "external_id": "OFX-DEMO-20261220-007",
            "origin_account": "demo-conta-corrente-01",
            "date": date(2026, 12, 20),
            "description": "Estorno Demo",
            "amount": Decimal("-50.00"),
            "transaction_type": TransactionType.EXPENSE,
            "status": TransactionStatus.CANCELLED,
        },
    ]

    def __init__(self, db: Session):
        self.db = db

    # ------------------------------------------------------------------
    # Contas
    # ------------------------------------------------------------------
    def get_demo_accounts(self, user_id: int) -> list[dict[str, Any]]:
        """Lista contas de demonstração disponíveis (somente leitura)."""
        # Modo demo: as mesmas contas fictícias para qualquer usuário autenticado.
        # O isolamento entre usuários é garantido pelo filtro user_id nas
        # consultas de lançamentos reais (detecção de coincidência).
        return [
            {
                "account_id": acc["account_id"],
                "name": acc["name"],
                "account_type": acc["account_type"],
                "currency": acc["currency"],
                "balance": _money(acc["balance"]),
            }
            for acc in self.DEMO_ACCOUNTS
        ]

    # ------------------------------------------------------------------
    # Prévia de importação
    # ------------------------------------------------------------------
    def preview_demo_import(
        self,
        user_id: int,
        account_id: str,
        start_date: date,
        end_date: date,
    ) -> dict[str, Any]:
        """Pré-visualiza extrato demo sem gravar nem alterar saldo.

        Retorna contas, itens pagináveis e resumo. Cada item traz
        `preview_status`: "new" | "repeated" | "manual_match" | "csv_match".
        """
        account = next(
            (a for a in self.DEMO_ACCOUNTS if a["account_id"] == account_id), None
        )
        if not account:
            raise ValueError("Conta de demonstração não encontrada.")

        # Filtra transações demo pelo período e conta origem.
        items = [
            t
            for t in self.DEMO_TRANSACTIONS
            if t["origin_account"] == account_id
            and start_date <= t["date"] <= end_date
        ]

        # Detecta IDs repetidos na mesma origem/conta.
        external_id_counts: dict[str, int] = {}
        for t in items:
            external_id_counts[t["external_id"]] = (
                external_id_counts.get(t["external_id"], 0) + 1
            )

        # Índice de lançamentos reais do usuário (somente leitura,
        # anti-IDOR: filtra por user_id). Usado só para coincidência.
        real_tx = (
            self.db.query(Transaction)
            .filter(
                Transaction.user_id == user_id,
                Transaction.account_id.isnot(None),
            )
            .all()
        )
        real_index: dict[tuple[date, Decimal, str], list[Transaction]] = {}
        for tx in real_tx:
            key = (
                tx.purchase_date or tx.due_date,
                _money(abs(tx.base_amount)),
                _normalize_description(tx.description),
            )
            real_index.setdefault(key, []).append(tx)

        preview_items: list[dict[str, Any]] = []
        for t in items:
            external_id = t["external_id"]
            repeated = external_id_counts[external_id] > 1

            # Coincidência com lançamento real (manual ou CSV prévio).
            key = (
                t["date"],
                _money(abs(t["amount"])),
                _normalize_description(t["description"]),
            )
            matches = real_index.get(key, [])

            if repeated:
                preview_status = "repeated"
                match_reason = "ID repetido na mesma origem/conta"
            elif matches:
                if any(m.import_hash for m in matches):
                    preview_status = "csv_match"
                    match_reason = "Coincidência com importação CSV prévia"
                else:
                    preview_status = "manual_match"
                    match_reason = "Coincidência com lançamento manual"
            else:
                preview_status = "new"
                match_reason = None

            preview_items.append(
                {
                    "external_id": external_id,
                    "origin_account": t["origin_account"],
                    "date": t["date"],
                    "description": t["description"],
                    "amount": _money(t["amount"]),
                    "currency": CURRENCY,
                    "transaction_type": t["transaction_type"].value,
                    "status": t["status"].value,
                    "preview_status": preview_status,
                    "match_reason": match_reason,
                    "matched_tx_ids": [m.id for m in matches],
                }
            )

        # Ordena por data (mais recente primeiro).
        preview_items.sort(key=lambda i: i["date"], reverse=True)

        summary = {
            "total": len(preview_items),
            "new": sum(1 for i in preview_items if i["preview_status"] == "new"),
            "repeated": sum(1 for i in preview_items if i["preview_status"] == "repeated"),
            "manual_match": sum(1 for i in preview_items if i["preview_status"] == "manual_match"),
            "csv_match": sum(1 for i in preview_items if i["preview_status"] == "csv_match"),
        }

        return {
            "account": account,
            "items": preview_items,
            "summary": summary,
        }

    def _ensure_demo_categories(self, user_id: int) -> dict[TransactionType, int]:
        """Garante (criando se necessário) as categorias de importação demo.

        Feito ANTES do loop de criação de lançamentos, para que uma corrida
        entre duas sessões na criação da categoria não deixe lançamentos
        meio-gravados. Em caso de constraint única (duas sessões criam a mesma
        categoria), faz rollback e re-consulta a categoria da outra sessão.
        """
        ids: dict[TransactionType, int] = {}
        for transaction_type in (TransactionType.INCOME, TransactionType.EXPENSE):
            label = (
                "Importação Demo (Receita)"
                if transaction_type == TransactionType.INCOME
                else "Importação Demo (Despesa)"
            )
            cat = (
                self.db.query(Category)
                .filter(
                    Category.user_id == user_id,
                    Category.name == label,
                )
                .first()
            )
            if cat:
                ids[transaction_type] = cat.id
                continue
            cat = Category(
                user_id=user_id,
                name=label,
                transaction_type=transaction_type,
                is_system=False,
            )
            self.db.add(cat)
            try:
                self.db.flush()  # atribui id
            except IntegrityError:
                # Outra sessão criou a mesma categoria primeiro.
                self.db.rollback()
                cat = (
                    self.db.query(Category)
                    .filter(
                        Category.user_id == user_id,
                        Category.name == label,
                    )
                    .first()
                )
                if not cat:
                    raise
            ids[transaction_type] = cat.id
        return ids

    def confirm_demo_import(
        self,
        user_id: int,
        account_id: str,
        start_date: date,
        end_date: date,
        selected_external_ids: list[str],
        destination_account_id: int,
    ) -> dict[str, Any]:
        """Confirma importação demo para uma conta de destino real.

        Validação toda feita no servidor (nunca confia no dcc.Store):
        - usuário resolvido via auth (chamada externa);
        - conta de destino pertence ao usuário (anti-IDOR);
        - dados recarregados da fonte demo (IDs do store são apenas referência);
        - apenas itens "new" com status PAID entram na confirmação;
        - pendentes, canceladas, IDs repetidos e coincidências ficam de fora;
        - duplicidade verificada por (user_id, external_id) — identidade
          externa durável já garantida por unique constraint no banco;
        - commit atômico único: ou tudo grava ou nada grava (sem consistência
          parcial de saldo/extrato).
        """
        # 1. Conta de destino pertence ao usuário (servidor).
        dest_account = AccountService(self.db).get_account_by_id(
            destination_account_id, user_id
        )
        if not dest_account:
            raise ValueError("Conta de destino não encontrada para este usuário.")

        # Garante as categorias demo antes de criar lançamentos (evita corrida
        # na criação da categoria entre sessões concorrentes).
        category_ids = self._ensure_demo_categories(user_id)

        # 2. Recarrega fonte demo (não confia nos dados do store).
        preview = self.preview_demo_import(user_id, account_id, start_date, end_date)
        items_by_id = {i["external_id"]: i for i in preview["items"]}
        selected_ids = list(dict.fromkeys(selected_external_ids or []))
        selected = [items_by_id[eid] for eid in selected_ids if eid in items_by_id]

        imported = 0
        skipped: list[dict[str, str]] = []

        for item in selected:
            # Apenas itens "new" e efetivadas (PAID) entram na confirmação.
            if item["preview_status"] != "new":
                skipped.append(
                    {
                        "external_id": item["external_id"],
                        "reason": f"não é nova (prévia: {item['preview_status']})",
                    }
                )
                continue
            if item["status"] != TransactionStatus.PAID.value:
                skipped.append(
                    {
                        "external_id": item["external_id"],
                        "reason": f"não está efetivada (status: {item['status']})",
                    }
                )
                continue

            # 3. Duplicidade: identidade externa durável (user_id, external_id).
            exists = (
                self.db.query(Transaction)
                .filter(
                    Transaction.user_id == user_id,
                    Transaction.external_id == item["external_id"],
                )
                .first()
            )
            if exists:
                skipped.append(
                    {
                        "external_id": item["external_id"],
                        "reason": "já importada anteriormente (external_id duplicado)",
                    }
                )
                continue

            # 4. Cria transação (sem commit intermediário).
            amount = abs(_money(item["amount"]))
            category_id = category_ids[TransactionType(item["transaction_type"])]
            tx = Transaction(
                user_id=user_id,
                description=item["description"],
                base_amount=amount,
                transaction_type=TransactionType(item["transaction_type"]),
                category_id=category_id,
                account_id=destination_account_id,
                purchase_date=item["date"],
                due_date=item["date"],
                paid_date=item["date"],
                status=TransactionStatus.PAID,
                import_hash=None,
                external_id=item["external_id"],
                categorization_source="demo",
                notes="Importação demo",
            )
            self.db.add(tx)
            imported += 1

        # 5. Commit atômico único (ou tudo, ou nada). Sem consistência parcial.
        if imported > 0:
            try:
                # Flush explícito: a sessão opera com autoflush=False; sem isto
                # a soma do saldo não enxerga as transações pendentes e
                # persistiria um cache de saldo errado.
                self.db.flush()
                BalanceService(self.db).recalculate_and_persist(
                    destination_account_id, user_id, commit=False
                )
                self.db.commit()
            except (IntegrityError, OperationalError):
                # Duplicidade em corrida (duas sessões confirmam o mesmo
                # external_id ao mesmo tempo) ou banco travado por concorrência.
                # Uma grava; a outra recebe IntegrityError na constraint única
                # (user_id, external_id) ou OperationalError de lock. Tratada
                # como "já importada / conflito" — sem erro 500.
                self.db.rollback()
                # Reavalia quais itens agora existem para este usuário.
                now_exists = {
                    t.external_id
                    for t in self.db.query(Transaction.external_id).filter(
                        Transaction.user_id == user_id,
                        Transaction.external_id.in_(
                            [i["external_id"] for i in selected]
                        ),
                    )
                }
                for item in selected:
                    if item["external_id"] in now_exists:
                        skipped.append(
                            {
                                "external_id": item["external_id"],
                                "reason": "já importada anteriormente (external_id duplicado)",
                            }
                        )
                    else:
                        skipped.append(
                            {
                                "external_id": item["external_id"],
                                "reason": "não pôde ser importada (conflito na gravação)",
                            }
                        )
                imported = 0
            except Exception:
                # Qualquer outra falha: rollback total (sem consistência parcial).
                self.db.rollback()
                raise

        balance_after = BalanceService(self.db).get_account_balance(
            destination_account_id, user_id
        )

        return {
            "imported": imported,
            "skipped": len(skipped),
            "skipped_details": skipped,
            "destination_account": {
                "id": dest_account.id,
                "name": dest_account.name,
                "balance": balance_after,
            },
        }

    @staticmethod
    def paginate(items: list[dict[str, Any]], page: int, page_size: int = PAGE_SIZE):
        """Pagina itens sem omissões (total de páginas calculado do total)."""
        if page < 1:
            page = 1
        total = len(items)
        total_pages = max(1, (total + page_size - 1) // page_size)
        if page > total_pages:
            page = total_pages
        start = (page - 1) * page_size
        page_items = items[start : start + page_size]
        return page_items, {
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
            "has_prev": page > 1,
            "has_next": page < total_pages,
        }
