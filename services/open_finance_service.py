"""Sincronização de transações de um agregador de Open Finance (PoC — ADR-006).

Segurança / propriedade
-----------------------
- ``user_id`` é fornecido pelo **chamador autenticado** (JWT resolvido antes de
  chegar aqui). Este módulo NÃO chama ``resolve_user()`` de propósito: não há
  leitura de token/sessão aqui, evitando confundir a identidade autenticada com
  dados do agregador. Toda consulta é filtrada por ``user_id`` (anti-IDOR).
- Tokens, CPF, números de conta e payload cru nunca são persistidos: o cliente
  guarda o token só em memória; este serviço devolve apenas contadores/relatório.
- Revogação: ``client.revoke_consent()`` apenas interrompe o sync. Transações
  já importadas ficam intactas (sem estorno, sem exclusão) — ver ADR-006/LGPD.

Fluxo de ``sync``
-----------------
1. Valida consentimento (expiração) e as contas possuídas pelo usuário.
2. Busca transações (cliente mockado nos testes; nenhuma chamada real na PoC).
3. Converte via ``to_import_rows`` (chaves/ datas/ tipos canônicos).
4. Para cada linha: dedup por external_id/import_hash (com promoção a PAID de
   pendente liquidado), colisão com lançamento manual, e criação via
   ``FinanceService.create_transaction`` ou ``TransferService.transfer``.
5. Recalcula saldos **somente** com ``BalanceService`` (nunca com saldo do
   agregador). Divergências são apenas reportadas; nenhum ajuste é criado.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from config.logging_config import app_logger
from config.settings import settings
from database.enums import AccountType, TransactionStatus, TransactionType
from database.models.account import Account
from database.models.category import Category
from database.models.transaction import Transaction
from schemas.transaction_schema import TransactionCreate
from services.balance_service import BalanceService
from services.finance_service import FinanceService
from services.import_service import ImportService
from services.open_finance_adapter import to_import_rows
from services.transfer_service import TransferService
from utils.money import to_money2


class OpenFinanceError(ValueError):
    """Erro de configuração/entrada do sync (sem dados sensíveis na mensagem)."""


class OpenFinanceService:
    """Importa transações do agregador respeitando as invariantes da ADR-002."""

    def __init__(self, db: Session, client: Any, *, today: date | None = None) -> None:
        self.db = db
        self.client = client
        self.today = today or date.today()
        self.imports = ImportService(db)
        self.finance = FinanceService(db)
        self.transfers = TransferService(db)
        self.balances = BalanceService(db)

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------
    def sync(
        self,
        user_id: int,
        connection: dict[str, Any],
        *,
        from_date: date | None = None,
        today: date | None = None,
    ) -> dict[str, Any]:
        """Sincroniza uma conexão. Nunca lê token/sessão; ``user_id`` é do chamador.

        ``connection`` = {"provider", "consent_id", "account_map": {extId: id},
        "consent_expires_at"}. O ``consent_id`` é usado apenas pelo cliente (quando
        construído); aqui ele não é logado nem gravado.
        """
        today = today or self.today
        result: dict[str, Any] = {
            "imported": 0,
            "skipped": 0,
            "promoted": 0,
            "unresolved": [],
            "balance_divergences": [],
            "errors": [],
        }

        provider = str(connection.get("provider") or settings.OPEN_FINANCE_PROVIDER).strip()
        account_map = connection.get("account_map") or {}
        if not isinstance(account_map, dict) or not account_map:
            result["errors"].append({"error": "account_map vazio ou inválido"})
            return result

        if self._consent_expired(connection.get("consent_expires_at"), today):
            result["errors"].append({"error": "consent_expired"})
            app_logger.info("[OpenFinance] Consentimento expirado — sync abortado.")
            return result

        # --- busca e validação das contas ---------------------------------
        fetched: list[tuple[str, dict[str, Any], Account]] = []
        account_currencies: dict[str, str] = {}
        for external_id, local_id in account_map.items():
            try:
                account = self._owned_account(user_id, local_id)
            except (LookupError, ValueError) as exc:
                result["errors"].append({"accountExternalId": external_id, "error": str(exc)})
                continue
            account_currencies[external_id] = account.currency

            try:
                raw = self.client.list_transactions(external_id, from_date=from_date) or {}
            except Exception as exc:  # noqa: BLE001 - provider externo
                result["errors"].append(
                    {"accountExternalId": external_id, "error": f"list_transactions: {exc}"}
                )
                continue
            payload = dict(raw) if isinstance(raw, dict) else {}
            account_info = dict(payload.get("account") or {})
            account_info.setdefault("externalId", external_id)
            # Defesa: se o agregador não informar o tipo, usa o tipo local para
            # que contas de cartão sejam ignoradas pelo adaptador.
            if account.account_type == AccountType.CREDIT_CARD:
                account_info.setdefault("type", "CREDIT_CARD")
            payload["account"] = account_info
            fetched.append((external_id, payload, account))

        if not fetched:
            return result

        merged = self._merge_payloads(fetched)

        # --- transformação pura -------------------------------------------
        adapter_result = to_import_rows(
            merged,
            provider=provider,
            user_id=user_id,
            account_map=account_map,
            account_currencies=account_currencies,
            today=today,
        )
        result["unresolved"].extend(adapter_result["unresolved"])

        # Divergência de saldo é avaliada DEPOIS do sync (ver fim deste método).
        balance_candidates = adapter_result["balance_divergences"]

        # --- dedup / criação ----------------------------------------------
        rows = adapter_result["rows"]
        existing_keys = self.imports._find_existing_keys(
            user_id=user_id,
            external_ids=[row["external_id"] for row in rows],
            import_hashes=[row["import_hash"] for row in rows],
        )
        existing_by_external = self._find_existing_transactions(
            user_id, [row["external_id"] for row in rows]
        )
        consumed_manual_ids: set[int] = set()
        touched_accounts: set[int] = set()

        for index, row in enumerate(rows):
            tx_id = row["transaction_id"]
            try:
                if (
                    row["external_id"] in existing_keys["external_ids"]
                    or row["import_hash"] in existing_keys["import_hashes"]
                ):
                    existing = existing_by_external.get(row["external_id"])
                    if self._promote_if_settled(existing, row, user_id, today):
                        result["promoted"] += 1
                    else:
                        result["skipped"] += 1
                    continue

                collision = self.imports._find_manual_collision(
                    user_id=user_id,
                    account_id=row["account_id"],
                    transaction_date=date.fromisoformat(row["date"]),
                    amount=to_money2(row["amount"], where="ofb.collision"),
                    description=row["description"],
                    transaction_type=TransactionType(row["transaction_type"]),
                    consumed_manual_ids=consumed_manual_ids,
                )
                if collision is not None:
                    consumed_manual_ids.add(collision.id)
                    result["skipped"] += 1
                    continue

                if row.get("is_transfer"):
                    created = self._create_transfer(user_id, row)
                else:
                    created = self._create_income_expense(user_id, row)

                result["imported"] += 1
                touched_accounts.add(created.account_id)
                if created.destination_account_id:
                    touched_accounts.add(created.destination_account_id)
                existing_keys["external_ids"].add(row["external_id"])
                existing_keys["import_hashes"].add(row["import_hash"])

            except Exception as exc:  # noqa: BLE001 - linha inválida não derruba o sync
                self.db.rollback()
                result["errors"].append({"transactionId": tx_id, "error": str(exc)})
                app_logger.warning(f"[OpenFinance] Erro na linha {index + 1}: {exc}")

        # --- saldos sempre recalculados pela fonte canônica ----------------
        for account_id in touched_accounts:
            self.balances.recalculate_and_persist(account_id, user_id, commit=True)

        # --- divergência de saldo (somente leitura; sem ajuste contábil) ----
        # Compara o saldo do agregador com o saldo JÁ recalculado neste sync.
        for candidate in balance_candidates:
            try:
                account = self._owned_account(user_id, candidate["account_id"])
            except (LookupError, ValueError):
                continue
            aggregator_currency = str(candidate.get("currency") or "").strip().upper()
            local_currency = str(account.currency or "").strip().upper()
            if aggregator_currency and aggregator_currency != local_currency:
                continue
            try:
                aggregator_balance = to_money2(
                    candidate["aggregator_balance"], where="ofb.balance.compare"
                )
                computed_balance = self.balances.get_account_balance(account.id, user_id)
                delta = to_money2(computed_balance - aggregator_balance, where="ofb.balance.delta")
            except (TypeError, ValueError):
                continue
            if abs(delta) > Decimal("0.01"):
                result["balance_divergences"].append(
                    {
                        "accountExternalId": candidate["accountExternalId"],
                        "account_id": account.id,
                        "currency": local_currency,
                        "aggregator_balance": str(aggregator_balance),
                        "computed_balance": str(computed_balance),
                        "delta": str(delta),
                    }
                )

        app_logger.info(
            f"[OpenFinance] sync concluído: {result['imported']} importadas, "
            f"{result['skipped']} ignoradas, {result['promoted']} promovidas, "
            f"{len(result['errors'])} erros."
        )
        return result

    # ------------------------------------------------------------------
    # Criação
    # ------------------------------------------------------------------
    def _create_income_expense(self, user_id: int, row: dict[str, Any]) -> Transaction:
        category_id = self.imports._resolve_category(
            row=row, category_id=row.get("suggested_category_id"), user_id=user_id
        )
        payload = TransactionCreate(
            description=row["description"],
            base_amount=to_money2(row["amount"], where="ofb.create"),
            transaction_type=TransactionType(row["transaction_type"]),
            category_id=category_id,
            account_id=row["account_id"],
            purchase_date=date.fromisoformat(row["date"]),
            due_date=date.fromisoformat(row["due_date"]),
            paid_date=date.fromisoformat(row["paid_date"]) if row["paid_date"] else None,
            notes=row["notes"],
        )
        return self.finance.create_transaction(
            user_id,
            payload,
            import_hash=row["import_hash"],
            external_id=row["external_id"],
            categorization_source="ofb",
        )

    def _create_transfer(self, user_id: int, row: dict[str, Any]) -> Transaction:
        created = self.transfers.transfer(
            user_id=user_id,
            from_account_id=row["from_account_id"],
            to_account_id=row["destination_account_id"],
            amount=to_money2(row["amount"], where="ofb.transfer"),
            due_date=date.fromisoformat(row["due_date"]),
            paid_date=date.fromisoformat(row["paid_date"]) if row["paid_date"] else None,
            description=row["description"],
            category_id=self._transfer_category_id(user_id),
            client_transfer_id=row["client_transfer_id"],
        )
        # TransferService não conhece metadados de importação: aplica-os depois.
        created.external_id = row["external_id"]
        created.import_hash = row["import_hash"]
        created.categorization_source = "ofb"
        created.notes = row["notes"]
        self.db.commit()
        self.db.refresh(created)
        return created

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _owned_account(self, user_id: int, account_id: Any) -> Account:
        account = (
            self.db.query(Account)
            .filter(
                Account.id == account_id,
                Account.user_id == user_id,
                Account.is_deleted.is_(False),
            )
            .first()
        )
        if not account:
            raise LookupError("Conta não encontrada para este usuário.")
        if not account.is_active:
            raise ValueError("Conta inativa.")
        return account

    @staticmethod
    def _merge_payloads(
        fetched: list[tuple[str, dict[str, Any], Account]],
    ) -> dict[str, Any]:
        """Une respostas por conta em um payload único (permite ver transferId compartilhado)."""
        accounts: list[dict[str, Any]] = []
        transactions: list[dict[str, Any]] = []
        for external_id, payload, _account in fetched:
            raw_accounts = payload.get("accounts")
            if isinstance(raw_accounts, list):
                accounts.extend(a for a in raw_accounts if isinstance(a, dict))
            elif isinstance(payload.get("account"), dict):
                accounts.append(payload["account"])

            raw_transactions = payload.get("transactions")
            if not isinstance(raw_transactions, list):
                continue
            for tx in raw_transactions:
                if not isinstance(tx, dict):
                    continue
                item = dict(tx)
                if not any(
                    item.get(key)
                    for key in ("accountExternalId", "accountExternalID", "externalAccountId")
                ) and not isinstance(item.get("account"), dict):
                    item["accountExternalId"] = external_id
                transactions.append(item)
        return {"accounts": accounts, "transactions": transactions}

    @staticmethod
    def _consent_expired(value: Any, today: date) -> bool:
        if value is None:
            return False
        if isinstance(value, datetime):
            return value.date() < today
        if isinstance(value, date):
            return value < today
        try:
            expiry = date.fromisoformat(str(value).strip()[:10])
        except ValueError:
            return False
        return expiry < today

    def _find_existing_transactions(
        self, user_id: int, external_ids: list[str]
    ) -> dict[str, Transaction]:
        valid = [external_id for external_id in external_ids if external_id]
        if not valid:
            return {}
        found = (
            self.db.query(Transaction)
            .filter(Transaction.user_id == user_id, Transaction.external_id.in_(valid))
            .all()
        )
        return {tx.external_id: tx for tx in found if tx.external_id}

    def _promote_if_settled(
        self, existing: Transaction | None, row: dict[str, Any], user_id: int, today: date
    ) -> bool:
        """Promove PENDING com external_id já conhecido quando a liquidação chegou."""
        effective = row.get("effective_date")
        if (
            existing is None
            or existing.paid_date is not None
            or existing.status == TransactionStatus.CANCELLED
            or not effective
        ):
            return False
        paid_date = date.fromisoformat(effective)
        if paid_date > today:
            return False
        self.finance.mark_as_paid(existing.id, user_id, paid_date=paid_date)
        return True

    def _transfer_category_id(self, user_id: int) -> int:
        """Categoria TRANSFER do usuário (ou do sistema), criada se não houver."""
        category = (
            self.db.query(Category)
            .filter(
                or_(Category.user_id == user_id, Category.is_system.is_(True)),
                Category.transaction_type == TransactionType.TRANSFER,
            )
            .order_by(Category.user_id.desc())
            .first()
        )
        if category:
            return category.id
        category = Category(
            user_id=user_id,
            name="Transferências (Open Finance)",
            transaction_type=TransactionType.TRANSFER,
            icon="🔁",
            color="#95a5a6",
            is_system=False,
        )
        self.db.add(category)
        self.db.flush()
        return category.id
