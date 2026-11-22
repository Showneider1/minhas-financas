"""Exportação completa dos dados do titular (LGPD — art. 18, portabilidade).

Somente leitura: nenhum registro é alterado ou excluído. Segredos de autenticação
(hash de senha, hashes de token) nunca saem do banco.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from database.models.account import Account
from database.models.asset_price import AssetPrice
from database.models.budget import Budget
from database.models.category import Category
from database.models.credit_card import CreditCard
from database.models.goal import Goal
from database.models.investment import Asset, InvestmentOperation
from database.models.password_reset_token import PasswordResetToken
from database.models.refresh_token import RefreshToken
from database.models.scheduled_bill import ScheduledBill
from database.models.transaction import Transaction
from database.models.user import User
from database.models.vault import Vault

SENSITIVE_FIELDS = {"password_hash", "token_hash", "secret_key", "jti_hash"}


def _serialize(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, bytes):
        return value.hex()
    return value


class UserDataExportService:
    """Monta um snapshot JSON-serializável de todos os dados de um usuário."""

    def __init__(self, db: Session):
        self.db = db

    def _rows(self, model, user_id: int, *, user_column: str = "user_id") -> list[dict]:
        query = self.db.query(model).filter(getattr(model, user_column) == user_id)
        return [self._row(row) for row in query.all()]

    def _row(self, row) -> dict:
        mapper = inspect(row).mapper
        return {
            column.key: _serialize(getattr(row, column.key))
            for column in mapper.column_attrs
            if column.key not in SENSITIVE_FIELDS
        }

    def build_export(self, user_id: int) -> dict[str, Any]:
        data: dict[str, Any] = {
            "formato": "financeos-lgpd-export-v1",
            "usuario": self._rows(User, user_id, user_column="id"),
            "contas": self._rows(Account, user_id),
            "categorias": self._rows(Category, user_id),
            "transacoes": self._rows(Transaction, user_id),
            "cartoes": self._rows(CreditCard, user_id),
            "ativos": self._rows(Asset, user_id),
            "operacoes_investimento": [],
            "cotacoes": [],
            "orcamentos": self._rows(Budget, user_id),
            "metas": self._rows(Goal, user_id),
            "contas_agendadas": self._rows(ScheduledBill, user_id),
            "caixinhas": self._rows(Vault, user_id),
            "sessoes_refresh": self._rows(RefreshToken, user_id),
            "tokens_reset": self._rows(PasswordResetToken, user_id),
        }

        # Ativos e operações/cotações são filtrados via join (não têm user_id).
        asset_ids = [asset["id"] for asset in data["ativos"]]
        if asset_ids:
            data["operacoes_investimento"] = [
                self._row(row)
                for row in self.db.query(InvestmentOperation)
                .filter(InvestmentOperation.asset_id.in_(asset_ids))
                .all()
            ]
            data["cotacoes"] = [
                self._row(row)
                for row in self.db.query(AssetPrice)
                .filter(AssetPrice.asset_id.in_(asset_ids))
                .all()
            ]

        # login_attempts é criada em runtime pelo rate limiter (pode não existir).
        bind = self.db.get_bind()
        if inspect(bind).has_table("login_attempts"):
            from middleware.rate_limiter import LoginAttempt

            tentativas = (
                self.db.query(LoginAttempt)
                .filter(LoginAttempt.email.in_([u["email"] for u in data["usuario"]]))
                .all()
            )
            data["tentativas_login"] = [self._row(row) for row in tentativas]

        return data
